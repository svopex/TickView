"""Načtení grafu: náhled z cache a z denních svíček, timeout a ceny watchlistu z TWS."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from ib_async import Stock

from tests.test_logic import CacheTestCase
from tickview.logic.cache import cached_daily
from tickview.logic.layouts import DEFAULT_VIEW
from tickview.providers.base import DAY_MS, TIMEFRAME_MS, Candle, DataProvider, daily_to_longer, period_start, utc_now_ms
from tickview.providers.ibkr import IbkrProvider
from tickview.ui.chart_pane import ChartPane


def daily(count: int, end_day: int, offset_ms: int = 0) -> list[Candle]:
    """Denní svíčky posledních count dní po den end_day (dny od epochy); závěr = číslo dne."""
    return [
        Candle(day * DAY_MS + offset_ms, day, day + 1, day - 1, day, 1.0)
        for day in range(end_day - count + 1, end_day + 1)
    ]


class DailyToLongerTest(unittest.TestCase):
    """Skládání týdnů a měsíců z denních svíček různých zdrojů."""

    # Pondělí 7. 12. 2026 (dny od epochy)
    MONDAY = 20794

    def test_day_start_of_source_does_not_matter(self) -> None:
        # Půlnoc UTC (IBKR), večer předchozího dne (cTrader) i ráno (Alpaca) dají stejné týdny
        for offset_ms in (0, -2 * 3_600_000, 5 * 3_600_000):
            weeks = daily_to_longer(daily(14, self.MONDAY + 6, offset_ms), "1W")
            # První týden se vynechá, druhý začíná pondělím a má všech 7 dní
            self.assertEqual([week.open_time for week in weeks], [self.MONDAY * DAY_MS])
            self.assertEqual((weeks[0].open, weeks[0].close, weeks[0].volume), (self.MONDAY, self.MONDAY + 6, 7.0))

    def test_input_is_not_changed(self) -> None:
        candles = daily(14, self.MONDAY + 6, 5 * 3_600_000)
        daily_to_longer(candles, "1M")
        self.assertEqual(candles, daily(14, self.MONDAY + 6, 5 * 3_600_000))


class FakeProvider(DataProvider):
    """Zdroj, jehož historie čeká na povolení testu a pak vrátí svíčky nebo chybu."""

    id = "fake"
    name = "Fake"
    timeframes = {"1D": "1D", "1W": "1W"}
    supports_stream = True

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.result: list[Candle] | Exception = []
        self.calls = 0

    async def search(self, query: str, limit: int = 30):
        return []

    async def history(self, symbol: str, timeframe: str, start_ms: int, end_ms: int) -> list[Candle]:
        self.calls += 1
        await self.release.wait()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class PaneLoadingTest(CacheTestCase):
    """Přepnutí na timeframe, který v cache není."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.provider = FakeProvider()
        self.messages: list[tuple[str, bool]] = []
        page = SimpleNamespace(
            cache=self.cache, state={"theme": "dark", "chart_style": {}},
            show_status=lambda _pane, message, error: self.messages.append((message, error)),
            badge_changed=mock.Mock(), view_changed=mock.Mock(), drawing_layout=lambda: "",
        )
        config = {"symbol": "fake:TSLA", "timeframe": "1W", "chart_type": "candles", "indicators": [], **DEFAULT_VIEW}
        with mock.patch("tickview.ui.chart_pane.LightweightChart") as chart_class:
            chart_class.return_value = mock.MagicMock(
                set_candles=mock.AsyncMock(), set_drawings=mock.AsyncMock(), set_indicators=mock.AsyncMock(),
                update_candles=mock.AsyncMock(), prepend_candles=mock.AsyncMock(),
            )
            self.pane = ChartPane(page, config, None)
        self.pane.provider, self.pane.provider_id, self.pane.symbol = self.provider, "fake", "TSLA"
        self.pane.start_stream = mock.Mock()

    async def store_daily(self, count: int, days_ago: int = 1) -> None:
        """Uloží do cache count denních svíček končících před days_ago dny jako jeden stažený úsek."""
        candles = daily(count, utc_now_ms() // DAY_MS - days_ago)
        await self.cache.store("fake", "TSLA", "1D", candles)
        await self.cache.add_fetched_range("fake", "TSLA", "1D", candles[0].open_time, candles[-1].open_time)

    async def start_loading(self, preview: bool = False) -> asyncio.Task:
        """Spustí načtení a počká na dotaz zdroje, s preview=True i na vykreslený náhled."""
        task = asyncio.create_task(self.pane.reload_chart())
        async with asyncio.timeout(5):
            while not self.provider.calls or (preview and not self.pane.chart.set_drawings.await_count):
                await asyncio.sleep(0.01)
        return task

    async def store_weeks(self, count: int) -> list[Candle]:
        """Uloží do cache count týdenních svíček končících tímto týdnem a vrátí je."""
        week = TIMEFRAME_MS["1W"]
        first = period_start(utc_now_ms(), "1W") - (count - 1) * week
        candles = [Candle(first + index * week, 5, 6, 4, 5, 1.0) for index in range(count)]
        await self.cache.store("fake", "TSLA", "1W", candles)
        return candles

    async def test_weeks_from_daily_candles_before_source_answers(self) -> None:
        await self.store_daily(420)
        task = await self.start_loading(preview=True)
        # Zdroj ještě neodpověděl a graf už ukazuje týdny
        self.assertGreater(len(self.pane.candles), 50)
        self.assertTrue(all(c.open_time == period_start(c.open_time, "1W") for c in self.pane.candles))
        self.pane.start_stream.assert_not_called()
        # O starší svíčky se zdroj zvlášť neptá
        await self.pane.load_older(self.pane.candles[0].open_time // 1000)
        self.pane.chart.prepend_candles.assert_awaited_once_with([], exhausted=False)
        self.assertEqual(self.provider.calls, 1)
        # Skutečná data náhled nahradí a spustí se stream
        week = TIMEFRAME_MS["1W"]
        last = period_start(utc_now_ms(), "1W") - week + 4 * DAY_MS
        self.provider.result = [Candle(last - index * week, 5, 6, 4, 5, 1.0) for index in range(200, -1, -1)]
        self.provider.release.set()
        await task
        self.assertEqual(len(self.pane.candles), 201)
        self.assertFalse(self.pane.derived)
        self.pane.start_stream.assert_called_once()

    async def test_source_failure_keeps_derived_preview(self) -> None:
        await self.store_daily(420)
        self.provider.result = TimeoutError("bez odpovědi")
        self.provider.release.set()
        await self.pane.reload_chart()
        self.assertGreater(len(self.pane.candles), 50)
        self.assertTrue(self.messages[-1][1])
        self.assertIn("bez odpovědi", self.messages[-1][0])

    async def test_few_cached_candles_are_shown_at_once(self) -> None:
        # Mladý symbol má jen pár týdnů – na zdroj se s nimi nečeká
        weeks = await self.store_weeks(5)
        task = await self.start_loading(preview=True)
        self.assertEqual(self.pane.candles, weeks)
        self.pane.start_stream.assert_called_once()
        # Starší svíčky dodá běžící stažení, zdroj se zvlášť neptá
        await self.pane.load_older(weeks[0].open_time // 1000)
        self.pane.chart.prepend_candles.assert_awaited_once_with([], exhausted=False)
        self.assertEqual(self.provider.calls, 1)
        # Po výpadku zdroje náhled zůstane a starší svíčky jde zase žádat
        self.provider.result = TimeoutError("bez odpovědi")
        self.provider.release.set()
        await task
        self.assertEqual(self.pane.candles, weeks)
        self.assertTrue(self.messages[-1][1])
        self.assertFalse(self.pane.loading)

    async def test_prefetch_starts_after_successful_loading(self) -> None:
        self.pane.page.prefetch = mock.Mock()
        self.provider.release.set()
        self.provider.result = TimeoutError("bez odpovědi")
        await self.pane.reload_chart()
        self.pane.page.prefetch.assert_not_called()
        self.provider.result = await self.store_weeks(200)
        await self.pane.reload_chart()
        self.pane.page.prefetch.assert_called_once_with(self.pane)

    async def test_replay_clears_interrupted_loading(self) -> None:
        # Replay spuštěný během načítání: příznaky živého grafu nesmí zablokovat starší svíčky
        await self.store_daily(420)
        task = await self.start_loading(preview=True)
        self.pane.page.replay = SimpleNamespace(trading_session=self.pane.session, session_id=None)
        self.pane.replay_covers = lambda: True
        self.pane.reload_replay_chart = mock.AsyncMock()
        await self.pane.reload_chart()
        self.assertFalse(self.pane.derived or self.pane.loading)
        self.provider.release.set()
        await task

    async def test_daily_candles_behind_gap_are_ignored(self) -> None:
        await self.store_daily(30)
        await self.store_daily(30, days_ago=200)
        self.assertEqual(len(await cached_daily(self.provider, self.cache, "TSLA")), 30)

    async def test_switch_during_preview_does_not_mark_new_loading(self) -> None:
        # Přepnutí, zatímco se náhled skládá: staré načtení nesmí označit data nového za složená
        await self.store_daily(420)
        self.provider.release.set()

        async def switched(*_args) -> list[Candle]:
            self.pane.load_seq += 1
            return daily(60, 20000)

        self.pane.derived_preview = switched
        await self.pane.reload_chart()
        self.assertFalse(self.pane.derived)
        self.pane.chart.set_candles.assert_not_awaited()


class TwsTimeoutTest(unittest.IsolatedAsyncioTestCase):
    """Vypršení dotazu TWS je chyba, ne prázdná historie."""

    def setUp(self) -> None:
        self.provider = IbkrProvider()
        self.contract = Stock("TSLA", "SMART", "USD", conId=1)

    async def request(self, elapsed_s: float, **kwargs):
        """Dotaz na bary, na který TWS vrátí prázdnou odpověď po elapsed_s sekundách."""
        ib = mock.Mock(reqHistoricalDataAsync=mock.AsyncMock(return_value=[]))
        clock = SimpleNamespace(monotonic=mock.Mock(side_effect=[100.0, 100.0 + elapsed_s]))
        self.provider._limiter = mock.AsyncMock()
        with mock.patch("tickview.providers.ibkr.time_module", clock):
            return await self.provider._request_bars(ib, self.contract, "TSLA", "1W", "", "1 Y", **kwargs)

    async def test_timeout_raises_with_broken_farm(self) -> None:
        with self.assertRaisesRegex(TimeoutError, r"do 20 s\.$"):
            await self.request(20.0)
        self.provider._track_history_farm(-1, 2105, "HMDS data farm connection is broken:ushmds", None)
        with self.assertRaisesRegex(TimeoutError, "ushmds"):
            await self.request(20.0)
        # Nečinný server se připojí dotazem – výpadek skončil
        self.provider._track_history_farm(
            -1, 2107, "HMDS data farm connection is inactive but should be available upon demand.ushmds", None
        )
        self.assertEqual(self.provider._broken_farms, set())

    async def test_quick_empty_answer_is_no_data(self) -> None:
        self.assertEqual(await self.request(0.3), [])

    async def test_stream_subscription_is_not_failed(self) -> None:
        # Odmítnutý průběžný odběr řeší stream sám (přejde na dotazování)
        self.assertEqual(await self.request(20.0, keep_up_to_date=True), [])


class TwsTickersTest(unittest.IsolatedAsyncioTestCase):
    """Ceny watchlistu z TWS: souběžné dotazy, chyba jednoho symbolu neblokuje ostatní."""

    def setUp(self) -> None:
        self.provider = IbkrProvider()
        self.provider._ensure_connected = mock.AsyncMock()
        self.provider._qualified = mock.AsyncMock()

    async def test_symbols_are_requested_at_once(self) -> None:
        waiting = asyncio.Barrier(3)

        async def request(_ib, _contract, symbol, *_args):
            # Dotazy po jednom by se na bariéře nikdy nesešly
            await waiting.wait()
            if symbol == "BAD":
                raise TimeoutError("bez odpovědi")
            return [SimpleNamespace(close=100.0), SimpleNamespace(close=110.0)]

        self.provider._request_bars = mock.AsyncMock(side_effect=request)
        async with asyncio.timeout(5):
            quotes = await self.provider.tickers(["TSLA", "BAD", "AMD"])
        self.assertEqual(sorted(quotes), ["AMD", "TSLA"])
        self.assertEqual(quotes["TSLA"]["price"], 110.0)
        self.assertAlmostEqual(quotes["TSLA"]["change_pct"], 10.0)
        # Neúspěch se pamatuje stejně jako cena, TWS se hned znovu neptá
        self.assertEqual(await self.provider.tickers(["TSLA", "BAD", "AMD"]), quotes)
        self.assertEqual(self.provider._request_bars.await_count, 3)


if __name__ == "__main__":
    unittest.main()
