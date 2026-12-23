"""Testy svíček v paměti pro scanner a přepočtu bez čekání na síť (spuštění: python -m unittest)."""

import asyncio
import unittest
from unittest.mock import patch

from tests.test_logic import CacheTestCase, FakeProvider, make_candle
from tests.test_scanner import FakeAlertEngine, FakeSignals, fake_lookup, register_fake_signals
from tickview.logic.cache import cached_recent, fetch_history
from tickview.providers.base import DAY_MS, TIMEFRAME_MS, Candle, StreamStatus, period_start, utc_now_ms
from tickview.services import candle_feed
from tickview.services.candle_feed import CandleFeed, FeedState, load_cached
from tickview.services.scanner import ScannerService

HOUR_MS = TIMEFRAME_MS["1h"]


def running_open() -> int:
    """Otevření právě rozpracované hodinové svíčky (ms UTC)."""
    return period_start(utc_now_ms(), "1h")


class StreamProvider(FakeProvider):
    """Testovací zdroj s hromadným streamem; svíčky do streamu posílá test metodou push.

    Atributy:
        fail: další dotazy na historii skončí chybou.
        streams: počet otevřených streamů od začátku.
    """

    mass_stream = True

    def __init__(self) -> None:
        super().__init__()
        self.fail = False
        self.streams = 0
        self.queues: dict[str, asyncio.Queue] = {}

    async def history(self, symbol, timeframe, start_ms, end_ms):
        if self.fail:
            raise ConnectionError("výpadek")
        return await super().history(symbol, timeframe, start_ms, end_ms)

    async def stream(self, symbol, timeframe):
        self.streams += 1
        queue = self.queues[symbol] = asyncio.Queue()
        while True:
            yield await queue.get()

    async def push(self, symbol: str, item) -> None:
        """Pošle položku do streamu a nechá ji zpracovat."""
        self.queues[symbol].put_nowait(item)
        await asyncio.sleep(0.01)


class StoredHistoryTestCase(CacheTestCase):
    """Základ testů s historií v databázi."""

    async def store_history(self, symbol: str, count: int, last_open: int) -> None:
        """Uloží do databáze staženou historii symbolu testovacího zdroje.

        Parametry:
            count: počet uzavřených svíček.
            last_open: otevření poslední z nich (ms UTC).
        """
        first_open = last_open - (count - 1) * HOUR_MS
        candles = [make_candle(first_open + index * HOUR_MS, close=20.0) for index in range(count)]
        await self.cache.store("fake", symbol, "1h", candles)
        await self.cache.add_fetched_range("fake", symbol, "1h", first_open, last_open)


class CandleFeedTest(CacheTestCase):
    """Řada svíček udržovaná streamem nebo dotazy na konec historie."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.provider = StreamProvider()
        self.feed = CandleFeed(self.provider, self.cache, "X", "1h", asyncio.Semaphore(4))
        self.feed.require(50)

    async def asyncTearDown(self) -> None:
        self.feed.close()
        await super().asyncTearDown()

    async def _refresh_in_background(self) -> None:
        # Stažení na pozadí a počkání na jeho konec
        self.feed.refresh_in_background()
        await self.feed._refresh_task

    def _age(self, seconds: float) -> None:
        # Posune poslední zprávu o stavu dat i naplánované stažení do minulosti
        self.feed._checked_at -= seconds
        if self.feed._refresh_at is not None:
            self.feed._refresh_at -= seconds

    async def test_stream_updates_without_requests(self) -> None:
        await self.feed.ensure(60)
        self.assertEqual(len(self.feed.candles), 50)
        calls, version, last = len(self.provider.calls), self.feed.version, self.feed.candles[-1]
        # Změna běžící svíčky ze streamu je v paměti hned, bez dotazu na historii
        await self.provider.push("X", make_candle(last.open_time, close=99.0))
        self.assertEqual((self.feed.candles[-1].close, self.feed.version), (99.0, version + 1))
        # Stejná svíčka verzi nemění (není co přepočítávat)
        await self.provider.push("X", make_candle(last.open_time, close=99.0))
        self.assertEqual(self.feed.version, version + 1)
        self.feed.refresh_in_background()
        await self.feed.ensure(0)
        self.assertEqual(len(self.provider.calls), calls)

    async def test_closed_bar_is_verified(self) -> None:
        await self.feed.ensure(60)
        calls, last = len(self.provider.calls), self.feed.candles[-1]
        # Nová svíčka posune řadu hned, zavřená se po VERIFY_DELAY_S ověří v historii
        await self.provider.push("X", make_candle(last.open_time, close=99.0))
        await self.provider.push("X", make_candle(last.open_time + HOUR_MS, close=100.0))
        self.assertEqual([c.close for c in self.feed.candles[-2:]], [99.0, 100.0])
        self.assertEqual(len(self.feed.candles), 50)
        self.assertTrue(self.feed.is_fresh())
        self.feed._refresh_at -= candle_feed.VERIFY_DELAY_S
        self.assertFalse(self.feed.is_fresh())
        with patch.object(candle_feed, "utc_now_ms", return_value=last.open_time + HOUR_MS + 1):
            await self._refresh_in_background()
        # Stáhl se jen konec řady; svíčka, kterou historie ještě nemá, zůstala ze streamu
        self.assertEqual(len(self.provider.calls), calls + 1)
        self.assertGreater(self.provider.calls[-1][0], last.open_time - 2 * HOUR_MS)
        self.assertNotEqual(self.feed.candles[-2].close, 99.0)
        self.assertEqual(self.feed.candles[-1].close, 100.0)

    async def test_live_candle_wins_over_running_download(self) -> None:
        # Svíčka ze streamu přijatá během stahování je novější než stažená
        original = self.provider.history

        async def slow_history(symbol, timeframe, start_ms, end_ms):
            candles = await original(symbol, timeframe, start_ms, end_ms)
            await asyncio.sleep(0)
            await self.provider.push("X", make_candle(candles[-1].open_time, close=77.0))
            return candles

        with patch.object(self.provider, "history", slow_history):
            await self.feed.ensure(60)
        self.assertEqual(self.feed.candles[-1].close, 77.0)

    async def test_reconnect_downloads_tail(self) -> None:
        await self.feed.ensure(60)
        await self.provider.push("X", make_candle(self.feed.candles[-1].open_time, close=9.0))
        calls = len(self.provider.calls)
        await self.provider.push("X", StreamStatus(False, "výpadek"))
        await self.provider.push("X", StreamStatus(True, "obnoveno"))
        self.assertFalse(self.feed.is_fresh())
        await self._refresh_in_background()
        self.assertEqual(len(self.provider.calls), calls + 1)

    async def test_silent_stream(self) -> None:
        await self.feed.ensure(60)
        await self.provider.push("X", make_candle(self.feed.candles[-1].open_time, close=9.0))
        # Mlčící stream a novější data v historii = mrtvé spojení, otevře se nové
        self._age(candle_feed.REFRESH_S)
        await self._refresh_in_background()
        await asyncio.sleep(0.01)
        self.assertEqual(self.provider.streams, 2)
        # Mlčící stream a nedostupná historie: data už nejsou aktuální, řádek hlásí chybu
        await self.provider.push("X", make_candle(self.feed.candles[-1].open_time, close=10.0))
        self._age(candle_feed.REFRESH_S)
        self.provider.fail = True
        await self._refresh_in_background()
        self.assertEqual(self.feed.error, "výpadek")

    async def test_failed_verification_keeps_live_series(self) -> None:
        await self.feed.ensure(60)
        last = self.feed.candles[-1]
        await self.provider.push("X", make_candle(last.open_time + HOUR_MS, close=100.0))
        self.feed._refresh_at -= candle_feed.VERIFY_DELAY_S
        self.provider.fail = True
        await self._refresh_in_background()
        # Stream běží dál – řada platí a ověření se zopakuje až po odstupu
        self.assertEqual((self.feed.error, self.feed.is_fresh()), ("", True))

    async def test_polled_provider(self) -> None:
        self.provider.mass_stream = False
        await self.feed.ensure(60)
        self.assertEqual(self.provider.streams, 0)
        calls = len(self.provider.calls)
        # Bez streamu se konec řady stahuje jednou za REFRESH_S, na žádost hned
        self.feed.refresh_in_background()
        self.assertEqual(len(self.provider.calls), calls)
        await self.feed.ensure(0)
        self.assertEqual(len(self.provider.calls), calls + 1)
        self._age(candle_feed.REFRESH_S)
        await self._refresh_in_background()
        self.assertEqual(len(self.provider.calls), calls + 2)

    async def test_error_is_retried_after_pause(self) -> None:
        self.provider.fail = True
        await self.feed.ensure(60)
        self.assertEqual((self.feed.error, self.feed.ready, self.feed.loaded), ("výpadek", True, False))
        self.provider.fail = False
        task = self.feed._refresh_task
        self.feed.refresh_in_background()
        self.assertIs(self.feed._refresh_task, task)
        self._age(candle_feed.REFRESH_S)
        await self._refresh_in_background()
        self.assertEqual((self.feed.error, len(self.feed.candles)), ("", 50))

    async def test_longer_history(self) -> None:
        await self.feed.ensure(60)
        self.feed.require(80)
        await self.feed.ensure(60)
        self.assertEqual(len(self.feed.candles), 80)


class CachedFeedTest(StoredHistoryTestCase):
    """První načtení řady z databáze bez čekání na síť."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.provider = StreamProvider()
        self.feeds: list[CandleFeed] = []

    async def asyncTearDown(self) -> None:
        for feed in self.feeds:
            feed.close()
        await super().asyncTearDown()

    async def _load(self, symbol: str = "X", timeframe: str = "1h") -> CandleFeed:
        # Nová řada po pokusu o načtení z databáze a spuštění streamu
        feed = CandleFeed(self.provider, self.cache, symbol, timeframe, asyncio.Semaphore(4))
        self.feeds.append(feed)
        feed.require(50)
        await load_cached(self.cache, [feed])
        feed.refresh_in_background()
        await asyncio.sleep(0.01)
        return feed

    async def test_current_database_needs_no_request(self) -> None:
        last_open = running_open() - HOUR_MS
        await self.store_history("X", 60, last_open)
        feed = await self._load()
        self.assertEqual((feed.loaded, feed.ready, len(feed.candles)), (True, False, 50))
        # Rozpracovanou svíčku do příchodu ze streamu zastoupí svíčka bez pohybu ceny
        running = feed.snapshot()[-1]
        self.assertEqual((running.open_time, running.open, running.high, running.low, running.close),
                         (last_open + HOUR_MS, 20.0, 20.0, 20.0, 20.0))
        # Zavřený trh posílá naposledy uzavřenou svíčku – ta uloženou historii nemění
        await self.provider.push("X", make_candle(last_open, close=5.0))
        self.assertEqual((feed.ready, feed.candles[-1].close), (False, 20.0))
        await self.provider.push("X", make_candle(last_open + HOUR_MS, close=21.0))
        self.assertEqual((feed.ready, len(feed.candles), feed.snapshot()[-1].close), (True, 50, 21.0))
        self.assertTrue(feed.is_fresh())
        self.assertEqual(self.provider.calls, [])

    async def test_silent_stream_downloads_running_bar(self) -> None:
        await self.store_history("X", 60, running_open() - HOUR_MS)
        feed = await self._load()
        feed._refresh_at -= candle_feed.VERIFY_DELAY_S
        feed.refresh_in_background()
        await feed._refresh_task
        # Stáhl se jen konec řady
        self.assertEqual((feed.ready, len(self.provider.calls)), (True, 1))
        self.assertGreater(self.provider.calls[0][0], running_open() - 3 * HOUR_MS)

    async def test_bar_closed_before_first_live_candle(self) -> None:
        last_open = running_open() - HOUR_MS
        await self.store_history("X", 60, last_open)
        feed = await self._load()
        # Mezi databází a první živou svíčkou chybí jedna zavřená – řada se stáhne celá
        await self.provider.push("X", make_candle(last_open + 2 * HOUR_MS, close=21.0))
        self.assertFalse(feed.loaded)
        await feed.ensure(60)
        self.assertEqual([c.open_time - last_open for c in feed.candles[-3:]], [0, HOUR_MS, 2 * HOUR_MS])

    async def test_incomplete_database_is_not_used(self) -> None:
        last_open = running_open() - HOUR_MS
        # Málo svíček, chybějící poslední zavřená a díra uvnitř okna
        await self.store_history("SHORT", 20, last_open)
        await self.store_history("OLD", 60, last_open - HOUR_MS)
        await self.store_history("HOLE", 30, last_open - 40 * HOUR_MS)
        await self.store_history("HOLE", 30, last_open)
        for symbol in ("SHORT", "OLD", "HOLE", "EMPTY"):
            with self.subTest(symbol=symbol):
                feed = await self._load(symbol)
                await feed.ensure(60)
                self.assertEqual((feed.state, len(feed.candles)), (FeedState.COMPLETE, 50))
                self.assertEqual(feed.candles[-1].open_time, running_open())
                times = [candle.open_time for candle in feed.candles]
                self.assertEqual(times, list(range(times[0], times[0] + 50 * HOUR_MS, HOUR_MS)))
                self.assertGreater(len(self.provider.calls), 0)
                self.provider.calls.clear()

    async def test_polled_provider_downloads_running_bar_at_once(self) -> None:
        self.provider.mass_stream = False
        await self.store_history("X", 60, running_open() - HOUR_MS)
        feed = await self._load()
        await feed._refresh_task
        self.assertEqual((feed.ready, feed.candles[-1].open_time, len(self.provider.calls)), (True, running_open(), 1))

    async def test_healthy_stream_survives_recovery(self) -> None:
        # Po delším výpadku se řada stáhne znovu, funkční stream se ale nerestartuje
        feed = await self._load()
        await feed.ensure(60)
        self.provider.fail = True
        feed.refresh_in_background()
        await self.provider.push("X", StreamStatus(False, "výpadek"))
        await feed._start_refresh()
        self.assertEqual(feed.error, "výpadek")
        self.provider.fail = False
        await self.provider.push("X", StreamStatus(True, "obnoveno"))
        await self.provider.push("X", make_candle(running_open(), close=33.0))
        feed.refresh_in_background()
        await feed._refresh_task
        self.assertEqual((feed.error, self.provider.streams), ("", 1))


class CachedRecentTest(StoredHistoryTestCase):
    """Hromadné čtení konce historie více symbolů z databáze."""

    async def test_last_candles_of_each_symbol(self) -> None:
        provider, last_open = FakeProvider(), running_open() - HOUR_MS
        await self.store_history("A", 5, last_open)
        await self.store_history("B", 2, last_open)
        wanted = [(provider, "A", "1h", 3), (provider, "B", "1h", 3), (provider, "B", "1h", 1), (provider, "NONE", "1h", 1)]
        stored = await cached_recent(self.cache, wanted)
        # Kratší historie než požadovaná se nevrací
        self.assertEqual([candles and [(last_open - c.open_time) // HOUR_MS for c in candles] for candles in stored],
                         [[2, 1, 0], None, [0], None])
        # Objem přebíraný z jiného zdroje v databázi u svíček není
        with patch("tickview.logic.cache.volume_source", return_value=provider):
            self.assertEqual(await cached_recent(self.cache, wanted[:1]), [None])

    async def test_spikes_are_clipped_like_in_history(self) -> None:
        provider, last_open = FakeProvider(), running_open() - HOUR_MS
        first_open = last_open - 9 * HOUR_MS
        quiet = [Candle(first_open + i * HOUR_MS, 1.1, 1.1002, 1.0998, 1.1, 0) for i in range(9)]
        await self.cache.store("fake", "X", "1h", quiet + [Candle(last_open, 1.1, 1.2, 1.0998, 1.1, 0)])
        await self.cache.add_fetched_range("fake", "X", "1h", first_open, last_open)
        provider.has_price_spikes = lambda symbol: True
        # Filtr srovnává i se svíčkami před oknem
        stored = await cached_recent(self.cache, [(provider, "X", "1h", 1)])
        self.assertEqual([candle.high for candle in stored[0]], [1.1])


class EmptyHistoryTest(CacheTestCase):
    """Prázdný úsek (víkend) se u zdroje, který chyby vyhazuje, znovu nestahuje."""

    async def test_empty_range_is_remembered(self) -> None:
        provider = FakeProvider()
        now = utc_now_ms()

        async def empty(symbol, timeframe, start_ms, end_ms):
            provider.calls.append((start_ms, end_ms))
            return []

        provider.history = empty
        for final, end_ms, expected in (
            # Zdroj, u kterého prázdná odpověď může být chyba
            (False, now - 5 * DAY_MS, 2),
            # Čerstvý úsek – zdroj svíčky ještě nemusel zapsat
            (True, now, 2),
            (True, now - 5 * DAY_MS, 1),
        ):
            with self.subTest(final=final, expected=expected):
                provider.calls.clear()
                provider.empty_history_final = final
                for _ in range(2):
                    await fetch_history(provider, self.cache, "X", "1h", end_ms - 2 * DAY_MS, end_ms)
                self.assertEqual(len(provider.calls), expected)


class ScanFromMemoryTest(StoredHistoryTestCase):
    """Přepočet scanneru ze svíček v paměti."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        register_fake_signals(self)
        self.provider = StreamProvider()
        self.scanner = ScannerService(self.cache, FakeAlertEngine(), provider_lookup=fake_lookup(self.provider))
        params = FakeSignals().normalize_params({"scan_alert": False})
        self.spec = {"id": "i1", "kind": FakeSignals.id, "params": params, "visible": True}
        self.scanner.set_layout({"panes": [{"symbol": "fake:EURUSD", "timeframe": "1h", "indicators": [self.spec]}]})
        self.job = next(iter(self.scanner.jobs.values()))

    async def asyncTearDown(self) -> None:
        await self.scanner.stop()
        await super().asyncTearDown()

    async def test_only_changed_symbols_are_computed(self) -> None:
        first = await self.scanner.scan(self.job, max_age_s=60)
        calls = len(self.provider.calls)
        with patch("tickview.services.scanner.run_indicator", side_effect=RuntimeError("počítá se")) as run:
            # Beze změny svíček se nic nepočítá ani nestahuje
            self.assertEqual((await self.scanner.scan(self.job))["rows"], first["rows"])
            self.assertEqual(run.call_count, 0)
            # Změněný symbol se přepočítá jako jediný; jeho chyba ostatní řádky neovlivní
            last_open = first["rows"][1]["last_open"]
            await self.provider.push("MISS", make_candle(last_open, close=50.0))
            rows = (await self.scanner.scan(self.job))["rows"]
            self.assertEqual(run.call_count, 1)
        self.assertEqual((rows[0], rows[1]["error"]), (first["rows"][0], "počítá se"))
        self.assertEqual(len(self.provider.calls), calls)

    async def test_chart_row_survives_until_new_candles(self) -> None:
        result = await self.scanner.scan(self.job, max_age_s=60)
        last_open = result["rows"][0]["last_open"]
        self.assertTrue(self.scanner.update_from_chart("fake", "HIT", "1h", [(self.spec, [])], last_open))
        # Přepočet nad stejnými svíčkami řádek z grafu nepřepíše starším výsledkem
        await self.scanner.scan(self.job)
        self.assertNotIn("HIT", [row["symbol"] for row in self.scanner.table(0)["rows"]])
        await self.provider.push("HIT", make_candle(last_open, close=50.0))
        await self.scanner.scan(self.job)
        self.assertIn("HIT", [row["symbol"] for row in self.scanner.table(0)["rows"]])

    async def test_first_scan_uses_database(self) -> None:
        # Symbol s aktuální databází má řádek hned v prvním přepočtu, chybějící se dotáhne
        await self.store_history("HIT", 700, running_open() - HOUR_MS)

        async def endless(*_args):
            await asyncio.sleep(3600)

        with patch.object(self.provider, "history", endless):
            rows = {row["symbol"]: row for row in (await self.scanner.scan(self.job))["rows"]}
            self.assertEqual((rows["HIT"]["long"], rows["HIT"]["short"]), (0, 1))
            self.assertEqual((rows["HIT"].get("waiting"), rows["MISS"].get("waiting")), (None, True))
            self.assertEqual(self.scanner.table(0)["progress"], "počítám… 1/3")
            await asyncio.sleep(0.01)
            # Živá svíčka doplní symbol z databáze, na chybějící se nečeká
            await self.provider.push("HIT", make_candle(running_open(), close=50.0))
            await self.scanner.scan(self.job)
            self.assertEqual(self.scanner.table(0)["progress"], "počítám… 2/3")

    async def test_unused_feeds_are_closed(self) -> None:
        await self.scanner.scan(self.job, max_age_s=60)
        feed = self.scanner._feeds[("fake", "HIT", "1h")]
        stream = feed._stream_task
        self.scanner._close_feeds({("fake", "MISS", "1h")})
        await asyncio.sleep(0.01)
        self.assertEqual(list(self.scanner._feeds), [("fake", "MISS", "1h")])
        self.assertTrue(stream.cancelled())


if __name__ == "__main__":
    unittest.main()
