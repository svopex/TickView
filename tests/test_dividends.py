"""Testy úpravy cen o dividendy (ADJ): kroky ze závěrů, svíčky, ukládání, graf a seance replaye."""

import asyncio
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from tickview.logic.cache import KlineCache
from tickview.logic.dividends import adjust_candles, dividend_steps
from tickview.logic.layouts import DEFAULT_VIEW
from tickview.providers.base import Candle, DataProvider
from tickview.services import dividends
from tickview.services.replay import ReplayController
from tickview.ui.chart_pane import ChartPane

NEW_YORK = "America/New_York"


def at(text: str, tz_name: str = "UTC") -> int:
    """Čas "RRRR-MM-DD[THH:MM]" v pásmu na ms UTC."""
    return int(datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(tz_name)).timestamp() * 1000)


def flat(open_time: int, price: float) -> Candle:
    """Svíčka s jedinou cenou."""
    return Candle(open_time, price, price, price, price, 10.0)


class StepsTest(unittest.TestCase):
    """Odvození ex-dat a faktorů z denních závěrů."""

    def test_finds_ex_dates_despite_rounding(self) -> None:
        # Dvě dividendy; upravené závěry zaokrouhlené na centy jako u IBKR a Alpaca
        days = [f"2026-03-{day:02d}" for day in range(2, 28)]
        closes = [100 + (index * 7 % 11) * 0.37 for index in range(len(days))]
        first, second = days.index("2026-03-10"), days.index("2026-03-20")
        late = 1 - 0.8 / closes[second - 1]
        early = late * (1 - 1.1 / closes[first - 1])
        rows = [
            (day, round(close, 2), round(close * (early if index < first else late if index < second else 1.0), 2))
            for index, (day, close) in enumerate(zip(days, closes))
        ]
        steps = dividend_steps(rows)
        self.assertEqual([day for day, _factor in steps], ["2026-03-10", "2026-03-20"])
        self.assertAlmostEqual(steps[0][1], early, places=4)
        self.assertAlmostEqual(steps[1][1], late, places=4)

    def test_ex_date_after_last_close(self) -> None:
        # Ráno v den ex-data je už poslední (včerejší) závěr upravený, dnešní ještě není
        steps = dividend_steps([("2026-03-18", 100.0, 99.0), ("2026-03-19", 100.0, 99.0)])
        self.assertEqual([day for day, _factor in steps], ["2026-03-20"])
        self.assertAlmostEqual(steps[0][1], 0.99, places=3)

    def test_without_dividends(self) -> None:
        self.assertEqual(dividend_steps([]), [])
        self.assertEqual(dividend_steps([("2026-03-02", 10.0, 10.0), ("2026-03-03", 11.0, 11.0)]), [])


class AdjustTest(unittest.TestCase):
    """Úprava svíček podle kroků."""

    STEPS = [("2026-03-10", 0.8), ("2026-03-20", 0.9)]

    def test_intraday_uses_exchange_day(self) -> None:
        # Večer před ex-datem (v UTC už den ex-data) je ještě s dividendou, pre-market ex-data už bez ní
        before, after = at("2026-03-19T19:00", NEW_YORK), at("2026-03-20T04:00", NEW_YORK)
        source = [flat(at("2026-03-09T10:00", NEW_YORK), 100.0), flat(before, 100.0), flat(after, 100.0)]
        result = adjust_candles(source, "1h", self.STEPS, NEW_YORK)
        self.assertEqual([candle.close for candle in result], [80.0, 90.0, 100.0])
        # Objem zůstává, vstup (svíčky pro cache) se nemění
        self.assertEqual(result[0].volume, 10.0)
        self.assertEqual(source[0].close, 100.0)

    def test_daily_uses_candle_date(self) -> None:
        # Denní svíčky v 00:00 UTC i v půlnoci New Yorku (Alpaca) patří svému datu
        source = [flat(at("2026-03-19"), 100.0), flat(at("2026-03-20"), 100.0), flat(at("2026-03-20T04:00"), 100.0)]
        self.assertEqual([c.close for c in adjust_candles(source, "1D", self.STEPS, NEW_YORK)], [90.0, 100.0, 100.0])

    def test_week_with_ex_date_closes_at_real_price(self) -> None:
        # Týden 16.–20. 3.: otevření před ex-datem, závěr po něm = skutečná cena
        week = Candle(at("2026-03-16"), 100.0, 110.0, 95.0, 99.0, 1.0)
        result = adjust_candles([week], "1W", self.STEPS, NEW_YORK)[0]
        self.assertEqual((result.open, result.close), (90.0, 99.0))
        self.assertLessEqual(result.low, 90.0)
        # Měsíc bez pozdějších dividend končí skutečnou cenou, předchozí měsíc je celý upravený
        months = adjust_candles([flat(at("2026-02-01"), 100.0), flat(at("2026-03-01"), 100.0)], "1M", self.STEPS, NEW_YORK)
        self.assertEqual([candle.close for candle in months], [80.0, 100.0])


class FakeProvider(DataProvider):
    """Zdroj akcií s jednou dividendou 20. 3. 2026 (faktor 0,9)."""

    id = "fake"
    name = "Fake"
    timeframes = {"1D": "1D"}
    supports_stream = False

    def __init__(self) -> None:
        self.calls = 0
        self.error: Exception | None = None

    async def dividend_closes(self, symbol: str):
        self.calls += 1
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        return [("2026-03-19", 100.0, 90.0), ("2026-03-20", 100.0, 100.0)]

    async def search(self, query: str, limit: int = 30):
        return []

    async def history(self, symbol: str, timeframe: str, start_ms: int, end_ms: int):
        # Hodinové svíčky celý den – RTH z nich vybere jen hlavní seanci
        hour = 3_600_000
        first = -(-start_ms // hour)
        return [flat(index * hour, 100.0) for index in range(first, end_ms // hour + 1)]

    def has_dividends(self, symbol: str) -> bool:
        return True

    def regular_session(self, symbol: str):
        return (NEW_YORK, "09:30", "16:00")

    def exchange_timezone(self, symbol: str) -> str:
        return NEW_YORK


class ServiceTest(unittest.IsolatedAsyncioTestCase):
    """Ukládání kroků, sdílené stažení a výpadek zdroje."""

    async def asyncSetUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.cache = KlineCache(Path(self.folder.name) / "test.db")
        await self.cache.init()
        self.provider = FakeProvider()
        dividends._failures.clear()

    async def asyncTearDown(self) -> None:
        await self.cache.close()
        self.folder.cleanup()

    async def test_downloads_once(self) -> None:
        self.assertEqual(await dividends.stored_steps(self.cache, self.provider, "AAPL"), (None, False))
        # Dva grafy se stejným symbolem sdílí jeden dotaz
        first, second = await asyncio.gather(
            *(dividends.download_steps(self.cache, self.provider, "AAPL") for _ in range(2))
        )
        self.assertEqual(self.provider.calls, 1)
        self.assertEqual(first, second)
        self.assertEqual(first[0][0], "2026-03-20")
        self.assertAlmostEqual(first[0][1], 0.9, places=2)
        # Uložené kroky platí, po čase jsou zastaralé (ale pořád použitelné)
        self.assertEqual(await dividends.stored_steps(self.cache, self.provider, "AAPL"), (first, True))
        await self.cache.save_dividend_steps("fake", "AAPL", 0, first)
        self.assertEqual(await dividends.stored_steps(self.cache, self.provider, "AAPL"), (first, False))

    async def test_failure_is_not_retried_immediately(self) -> None:
        self.provider.error = RuntimeError("offline")
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                await dividends.download_steps(self.cache, self.provider, "MSFT")
        self.assertEqual(self.provider.calls, 1)

    async def test_unfinished_day_is_skipped(self) -> None:
        # Dnešní závěry stažené po sobě se liší i bez dividendy – nesmí vzniknout falešné ex-datum
        rows = [("2026-03-19", 100.0, 100.0), ("2026-03-20", 103.05, 103.08)]
        self.provider.dividend_closes = mock.AsyncMock(return_value=rows)
        with mock.patch("tickview.services.dividends.utc_now_ms", return_value=at("2026-03-20T15:00")):
            self.assertEqual(await dividends.download_steps(self.cache, self.provider, "SPY"), [])

    async def test_replay_keeps_its_session(self) -> None:
        # Seance patří k session replaye: při otevření nerozhoduje, co má zvolené graf
        self.provider.timeframes = {"1h": "1h"}
        controller = ReplayController(self.cache, mock.AsyncMock(), mock.Mock(), mock.Mock())
        with mock.patch("tickview.services.replay.get_provider", return_value=self.provider):
            for session in ("eth", "rth"):
                start = at("2026-03-18T12:00", NEW_YORK)
                session_id = await controller.create("A", "fake:AAPL", start, {}, session, "1h")
                self.assertTrue(await controller.open(session_id))
                self.assertEqual(controller.trading_session, session)
                self.assertEqual(controller.feed.session is None, session == "eth")
            await controller.close()

    async def test_old_replays_take_page_session(self) -> None:
        # Databáze starší verze: sloupec se seancí chybí, platilo společné nastavení stránky
        await self.cache.create_replay_session("A", "fake", "AAPL", "1h", 0, {})
        await self.cache.set_setting("session", "eth")
        await self.cache._run(self.cache._execute_sync, "ALTER TABLE replay_sessions DROP COLUMN trading_session", ())
        await self.cache.close()
        await self.cache.init()
        self.assertEqual([row["trading_session"] for row in await self.cache.replay_sessions()], ["eth"])


class PaneTest(unittest.IsolatedAsyncioTestCase):
    """Graf: volby zobrazení, skutečné ceny v cache a hlášení nedostupných dividend."""

    async def asyncSetUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.cache = KlineCache(Path(self.folder.name) / "test.db")
        await self.cache.init()
        self.provider = FakeProvider()
        dividends._failures.clear()
        self.messages: list[tuple[str, bool]] = []
        self.replay = SimpleNamespace(active=False, key="fake:AAPL", trading_session="eth", session_id=1)
        page = SimpleNamespace(
            cache=self.cache, state={"theme": "dark", "chart_style": {}}, replay=self.replay,
            show_status=lambda _pane, message, error: self.messages.append((message, error)),
            badge_changed=mock.Mock(), view_changed=mock.Mock(), drawing_layout=lambda: "",
        )
        config = {"symbol": "fake:AAPL", "timeframe": "1D", "chart_type": "candles", "indicators": [],
                  **DEFAULT_VIEW, "dividends": "adj"}
        with mock.patch("tickview.ui.chart_pane.LightweightChart") as chart_class:
            chart_class.return_value = mock.MagicMock(
                set_candles=mock.AsyncMock(), set_drawings=mock.AsyncMock(), set_indicators=mock.AsyncMock()
            )
            self.pane = ChartPane(page, config, None)
        self.pane.provider, self.pane.provider_id, self.pane.symbol = self.provider, "fake", "AAPL"
        source = [flat(at("2026-03-19"), 100.0), flat(at("2026-03-20"), 100.0)]
        self.pane.fetch_session_history = mock.AsyncMock(return_value=source)

    async def asyncTearDown(self) -> None:
        await self.cache.close()
        self.folder.cleanup()

    async def test_adjusted_chart(self) -> None:
        await self.pane.reload_chart()
        self.assertAlmostEqual(self.pane.candles[0].close, 90.0, delta=0.1)
        self.assertEqual(self.pane.candles[1].close, 100.0)
        self.assertTrue(self.pane.dividends_shown())
        # Volby se ukládají ke grafu
        self.assertEqual(self.pane.config()["dividends"], "adj")

    async def test_new_dividend_reloads_chart(self) -> None:
        # Zastaralé uložené kroky (bez poslední dividendy) platí hned, obnova na pozadí graf přenačte
        await self.cache.save_dividend_steps("fake", "AAPL", 0, [])
        with mock.patch("tickview.ui.chart_pane.background_tasks.create") as create:
            await self.pane.reload_chart()
            self.assertEqual(self.pane.candles[0].close, 100.0)
            self.assertEqual(self.provider.calls, 0)
            refresh = create.call_args.args[0]
            await refresh
            self.assertAlmostEqual(self.pane.candles[0].close, 90.0, delta=0.1)
        # Přenačtený graf má čerstvé kroky – další obnova se nespouští
        create.assert_called_once()

    async def test_unavailable_dividends_show_traded_prices(self) -> None:
        self.provider.error = RuntimeError("offline")
        await self.pane.reload_chart()
        self.assertEqual([candle.close for candle in self.pane.candles], [100.0, 100.0])
        # Graf se nesmí tvářit jako upravený a chyba zůstane ve stavové liště
        self.assertFalse(self.pane.dividends_shown())
        self.pane.page.view_changed.assert_called_with(self.pane)
        self.assertTrue(self.messages[-1][1])
        self.assertIn("offline", self.messages[-1][0])

    async def test_replay_uses_own_session_and_traded_prices(self) -> None:
        self.assertEqual(self.pane.session, "rth")
        self.assertIsNotNone(self.pane.active_session())
        self.replay.active = True
        self.assertEqual(self.pane.session, "eth")
        self.assertIsNone(self.pane.active_session())
        self.assertFalse(self.pane.wants_dividends())
        # Vlastní volba grafu zůstane uložená
        self.assertEqual(self.pane.config()["session"], "rth")


if __name__ == "__main__":
    unittest.main()
