"""Testy seancí 23 a 24 hours: nabídka seancí, noční doplněk zdroje, živý stream a migrace replayů."""

import asyncio
import unittest
from functools import partial
from unittest import mock

from tests.test_dividends import NEW_YORK, at
from tests.test_logic import CacheTestCase
from tickview.logic.cache import fetch_history
from tickview.logic.sessions import available_sessions, effective_session, filter_session, session_source
from tickview.providers.all_hours import AllHoursProvider, is_exchange_pause, is_overnight
from tickview.providers.alpaca import SIP_DELAY_MS, SIP_FULL, AlpacaProvider
from tickview.providers.base import TIMEFRAME_MS, Candle, DataProvider, StreamStatus
from tickview.providers.ibkr import IbkrProvider
from tickview.providers.yahoo import YahooProvider

# Newyorský čas "RRRR-MM-DDTHH:MM" jako ms UTC
ny_ms = partial(at, tz_name=NEW_YORK)


def candle(text: str, price: float, volume: float = 1.0) -> Candle:
    """Svíčka s jednou cenou otevřená v newyorském čase."""
    return Candle(ny_ms(text), price, price, price, price, volume)


class FakeStocks(DataProvider):
    """Akciový zdroj: hodinové svíčky burz (cena 100) a noci mimo burzy (cena 50) zadané testem."""

    id = "fake"
    name = "Fake"
    supports_stream = True
    timeframes = {"1h": "1h", "4h": "4h", "1D": "1D"}

    def __init__(self, exchange: list[Candle], night: list[Candle]) -> None:
        self.exchange, self.night = exchange, night
        # Kolikrát se zdroj ptal na (svíčky burz, noční svíčky)
        self.calls = [0, 0]
        self.live: asyncio.Queue = asyncio.Queue()

    async def search(self, query: str, limit: int = 30):
        return []

    async def history(self, symbol: str, timeframe: str, start_ms: int, end_ms: int):
        self.calls[0] += 1
        return [c for c in self.exchange if start_ms <= c.open_time <= end_ms]

    async def overnight_history(self, symbol: str, timeframe: str, start_ms: int, end_ms: int):
        self.calls[1] += 1
        return [c for c in self.night if start_ms <= c.open_time <= end_ms]

    def has_overnight(self, symbol: str) -> bool:
        return True

    async def stream(self, symbol: str, timeframe: str):
        while True:
            item = await self.live.get()
            if isinstance(item, Exception):
                raise item
            yield item


class SessionChoiceTest(unittest.TestCase):
    """Které seance instrument nabízí a co znamenají."""

    def test_sessions_by_source(self) -> None:
        # Noční data mají jen americké akcie z Alpaca a IBKR
        for provider, symbol in ((AlpacaProvider(), "MSFT"), (IbkrProvider(), "MSFT")):
            self.assertEqual(available_sessions(provider, symbol), ("rth", "eth", "23h", "24h"))
            self.assertEqual(effective_session(provider, symbol, "24h"), "24h")
        for provider, symbol in (
            (YahooProvider(), "MSFT"), (IbkrProvider(), "VWCE@IBIS2.EUR"), (IbkrProvider(), "EUR.USD"),
        ):
            self.assertEqual(available_sessions(provider, symbol), ("rth", "eth"))
            self.assertEqual(effective_session(provider, symbol, "23h"), "eth")
            self.assertEqual(session_source(provider, symbol, "24h"), (provider, None))

    def test_session_filter(self) -> None:
        provider = AlpacaProvider()
        # Pondělí 21. 12. 2026: noční seance, pre-market, hlavní hodiny, after-hours a další noc
        times = ["03:00", "04:00", "09:30", "15:30", "16:00", "19:30", "21:00"]
        candles = [candle(f"2026-12-21T{time}", 1.0) for time in times]
        for value, expected in (("rth", times[2:4]), ("eth", times[1:6]), ("23h", times), ("24h", times)):
            source, hours = session_source(provider, "MSFT", value)
            self.assertEqual(isinstance(source, AllHoursProvider), value == "24h")
            kept = filter_session(candles, "30m", hours)
            self.assertEqual([c.open_time for c in kept], [ny_ms(f"2026-12-21T{time}") for time in expected])
        # Yahoo noc neposílá – Extended se nefiltruje a graf odpovídá scanneru
        self.assertIsNone(session_source(YahooProvider(), "MSFT", "eth")[1])

    def test_overnight_hours(self) -> None:
        # Noc patří k následujícímu obchodnímu dni: od neděle 20:00 do pátku 4:00
        for text in ("2026-12-20T20:00", "2026-12-21T03:59", "2026-12-24T23:00", "2026-12-25T03:00"):
            self.assertTrue(is_overnight(ny_ms(text)), text)
        for text in ("2026-12-20T19:59", "2026-12-21T04:00", "2026-12-25T20:00", "2026-12-26T01:00", "2026-12-26T21:00"):
            self.assertFalse(is_overnight(ny_ms(text)), text)
        # Burzy nestojí ani v letním čase jindy než 20:00–21:00
        self.assertTrue(is_exchange_pause(ny_ms("2026-07-01T20:30")))
        self.assertFalse(is_exchange_pause(ny_ms("2026-07-01T21:00")))
        self.assertFalse(is_exchange_pause(ny_ms("2026-12-25T20:30")))


class AllHoursTest(CacheTestCase):
    """Sloučení svíček burz a noci mimo burzy."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.main = FakeStocks(
            [candle("2026-12-21T19:00", 100.0), candle("2026-12-21T21:00", 101.0), candle("2026-12-21T22:00", 102.0)],
            [candle("2026-12-19T12:00", 1.0), candle("2026-12-21T20:00", 50.0), candle("2026-12-21T21:00", 51.0)],
        )
        self.provider, _hours = session_source(self.main, "MSFT", "24h")
        self.span = (ny_ms("2026-12-19T00:00"), ny_ms("2026-12-22T00:00"))

    async def test_history(self) -> None:
        # Víkend se vynechá, svíčka burz má před noční přednost
        candles = await self.provider.history("MSFT", "1h", *self.span)
        self.assertEqual([c.close for c in candles], [100.0, 50.0, 101.0, 102.0])
        # Denní svíčky seance nemění
        self.assertEqual(await self.provider.history("MSFT", "1D", *self.span), self.main.exchange)

    async def test_cache_keeps_night_apart(self) -> None:
        load = partial(fetch_history, cache=self.cache, symbol="MSFT", timeframe="1h",
                       start_ms=self.span[0], end_ms=self.span[1])
        # Svíčky burz stažené pro jinou seanci se znovu nestahují a noc se mezi ně nedostane
        await load(self.main)
        for _ in range(2):
            self.assertEqual([c.close for c in await load(self.provider)], [100.0, 50.0, 101.0, 102.0])
        self.assertEqual(self.main.calls, [1, 1])
        self.assertEqual([c.close for c in await load(self.main)], [100.0, 101.0, 102.0])
        self.assertEqual([c.close for c in await load(self.provider, cache_only=True)], [100.0, 50.0, 101.0, 102.0])

    async def test_missing_exchange_data_are_retried(self) -> None:
        # Burzy nevrátily nic (odmítnutý dotaz TWS), noc ano – díra se nesmí do cache zapsat jako stažená
        candles, self.main.exchange = self.main.exchange, []
        await fetch_history(self.provider, self.cache, "MSFT", "1h", *self.span)
        self.main.exchange = candles
        result = await fetch_history(self.provider, self.cache, "MSFT", "1h", *self.span)
        self.assertEqual([c.close for c in result], [100.0, 50.0, 101.0, 102.0])

    async def test_night_timeout_keeps_exchange_candles(self) -> None:
        # Zdroj na noc neodpověděl – graf ukáže aspoň burzy; bez odpovědi na burzy se chyba ohlásí
        self.main.overnight_history = mock.AsyncMock(side_effect=TimeoutError("noc"))
        with self.assertLogs("tickview.providers.all_hours", "WARNING"):
            candles = await fetch_history(self.provider, self.cache, "MSFT", "1h", *self.span)
        self.assertEqual([c.close for c in candles], [100.0, 101.0, 102.0])
        self.main.history = mock.AsyncMock(side_effect=TimeoutError("burzy"))
        with self.assertLogs("tickview.providers.all_hours", "WARNING"), self.assertRaisesRegex(TimeoutError, "burzy"):
            await self.provider.history("MSFT", "1h", *self.span)

    async def test_daytime_needs_no_night_request(self) -> None:
        await self.provider.history("MSFT", "1h", ny_ms("2026-12-21T04:00"), ny_ms("2026-12-21T19:59"))
        await self.provider.history("MSFT", "1h", ny_ms("2026-12-18T20:00"), ny_ms("2026-12-20T19:59"))
        self.assertEqual(self.main.calls, [2, 0])
        await self.provider.history("MSFT", "1h", ny_ms("2026-12-21T19:30"), ny_ms("2026-12-21T20:00"))
        self.assertEqual(self.main.calls, [3, 1])

    async def test_crossing_timeframe_is_composed(self) -> None:
        # 4h svíčka 19:00–23:00: noční hodina je uprostřed, otevření i závěr jsou z burz
        candles = await self.provider.history("MSFT", "4h", *self.span)
        self.assertEqual([c.open_time for c in candles], [ny_ms("2026-12-21T19:00")])
        only = candles[0]
        self.assertEqual((only.open, only.high, only.low, only.close, only.volume), (100.0, 102.0, 50.0, 102.0, 4.0))

    async def test_stream_joins_both_sources(self) -> None:
        # V přestávce burz přijde noční svíčka, opožděná starší se po otevření burz zahodí
        with mock.patch("tickview.providers.all_hours.utc_now_ms", return_value=ny_ms("2026-12-21T20:30")):
            stream = self.provider.stream("MSFT", "1h")
            self.assertEqual((await asyncio.wait_for(anext(stream), 2)).close, 50.0)
            status = StreamStatus(True, "ok")
            for item in (candle("2026-12-21T19:00", 99.0), status, candle("2026-12-21T21:00", 101.0)):
                self.main.live.put_nowait(item)
            self.assertIs(await asyncio.wait_for(anext(stream), 2), status)
            self.assertEqual((await asyncio.wait_for(anext(stream), 2)).close, 101.0)
            # Chyba zdroje se nesmí ztratit v úloze na pozadí
            self.main.live.put_nowait(RuntimeError("offline"))
            with self.assertRaisesRegex(RuntimeError, "offline"):
                await asyncio.wait_for(anext(stream), 2)


class SourcesTest(unittest.IsolatedAsyncioTestCase):
    """Noční data jednotlivých zdrojů."""

    async def test_alpaca_respects_delay(self) -> None:
        provider = AlpacaProvider()
        now = ny_ms("2026-12-21T20:30")
        with mock.patch("tickview.providers.alpaca.utc_now_ms", return_value=now), \
                mock.patch.object(provider, "_fetch_bars", new_callable=mock.AsyncMock, return_value=[]) as fetch:
            # Bezplatný účet: jen data starší než zpoždění, celý úsek uvnitř zpoždění bez dotazu
            await provider.overnight_history("MSFT", "1m", now - TIMEFRAME_MS["1h"], now)
            fetch.assert_awaited_once_with("MSFT", "1m", now - TIMEFRAME_MS["1h"], now - SIP_DELAY_MS, "boats")
            self.assertEqual(await provider.overnight_history("MSFT", "1m", now - 60_000, now), [])
            provider._sip_access = SIP_FULL
            await provider.overnight_history("MSFT", "1m", now - 60_000, now)
            fetch.assert_awaited_with("MSFT", "1m", now - 60_000, now, "boats")

    async def test_ibkr_uses_overnight_exchange(self) -> None:
        provider = IbkrProvider()
        listed = provider._contract("MSFT")
        listed.conId = 272093
        ib = mock.Mock(reqHistoricalDataAsync=mock.AsyncMock(return_value=[]))
        with mock.patch.object(provider, "_ensure_connected", new=mock.AsyncMock(return_value=ib)), \
                mock.patch.object(provider, "_qualified", new=mock.AsyncMock(return_value=listed)):
            span = (ny_ms("2026-12-21T20:00"), ny_ms("2026-12-21T21:00"))
            # Prázdná odpověď = akcie v noci neobchoduje; kontrakt je stejný, jen na jiné burze
            self.assertEqual(await provider.overnight_history("MSFT", "5m", *span), [])
            contract = ib.reqHistoricalDataAsync.call_args.args[0]
            self.assertEqual((contract.conId, contract.exchange), (272093, "OVERNIGHT"))
            self.assertEqual(listed.exchange, "SMART")


class ReplayMigrationTest(CacheTestCase):
    """Replaye s ETH vzniklé nad nočními daty si je ponechají jako 23 hours."""

    async def reopen(self) -> dict[str, str]:
        """Znovu otevře databázi (spustí migrace); vrátí {název replaye: seance}."""
        await self.cache.close()
        await self.cache.init()
        return {row["name"]: row["trading_session"] for row in await self.cache.replay_sessions()}

    async def test_old_extended_replays_keep_night_data(self) -> None:
        for source, session in (("alpaca", "eth"), ("ibkr", "rth"), ("yahoo", "eth")):
            await self.cache.create_replay_session(source, source, "MSFT", "1h", 0, {}, session)
        await self.cache._run(self.cache._execute_sync, "PRAGMA user_version = 6", ())
        self.assertEqual(await self.reopen(), {"alpaca": "23h", "ibkr": "rth", "yahoo": "eth"})
        # Migrace je jednorázová – nově zvolené Extended zůstane
        await self.cache.create_replay_session("new", "alpaca", "AAPL", "1h", 0, {}, "eth")
        self.assertEqual((await self.reopen())["new"], "eth")


if __name__ == "__main__":
    unittest.main()
