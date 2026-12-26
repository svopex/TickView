"""Přednačítání historie na pozadí a poslední známé ceny watchlistu."""

import asyncio
import json
import time
import unittest
from unittest import mock

from tests.test_logic import CacheTestCase
from tickview.logic.cache import fetch_history
from tickview.logic.sessions import SESSION_24H
from tickview.providers.base import TIMEFRAME_MS, Candle, DataProvider, _background_requests, utc_now_ms
from tickview.services.prefetch import CONCURRENCY, FAILURE_RETRY_S, MAX_FAILURES, ChartView, HistoryPrefetch
from tickview.services.quotes import QUOTES_KEY, STALE_AFTER_MS, QuoteBoard, is_stale, load_quotes


class FakeProvider(DataProvider):
    """Zdroj zapisující dotazy; symboly z failing končí chybou."""

    name = "Fake"
    timeframes = {"1h": "1h", "1D": "1D"}

    def __init__(self, provider_id: str = "fake", failing: tuple[str, ...] = ()) -> None:
        self.id = provider_id
        self.failing = failing
        self.requested: list[tuple[str, str]] = []
        self.background: list[bool] = []
        # Délky dotazů na historii (ms)
        self.spans: list[int] = []
        self.quotes: dict[str, dict] = {}
        self.release = asyncio.Event()
        self.release.set()

    async def search(self, query: str, limit: int = 30):
        return []

    async def history(self, symbol: str, timeframe: str, start_ms: int, end_ms: int) -> list[Candle]:
        self.requested.append((symbol, timeframe))
        self.spans.append(end_ms - start_ms)
        self.background.append(_background_requests.get())
        await self.release.wait()
        if symbol in self.failing:
            raise TimeoutError("bez odpovědi")
        step = TIMEFRAME_MS[timeframe]
        last = utc_now_ms() // step * step
        return [Candle(last - index * step, 5, 6, 4, 5, 1.0) for index in range(200, -1, -1)]

    async def tickers(self, symbols: list[str]) -> dict[str, dict]:
        self.requested.extend((symbol, "") for symbol in symbols)
        self.background.append(_background_requests.get())
        await self.release.wait()
        return self.quotes


def view(provider: DataProvider, symbol: str, timeframe: str = "1D") -> ChartView:
    return ChartView(provider, symbol, timeframe, SESSION_24H, 150)


class HistoryPrefetchTest(CacheTestCase):
    """Fronty přednačítání podle zdroje."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.prefetch = HistoryPrefetch(self.cache)
        self.provider = FakeProvider()

    async def finish(self) -> None:
        """Počká na dokončení front všech zdrojů."""
        async with asyncio.timeout(5):
            while tasks := [task for running in self.prefetch._tasks.values() for task in running]:
                await asyncio.gather(*tasks)

    async def test_wanted_views_are_cached_in_background(self) -> None:
        shown = view(self.provider, "TSLA")
        self.prefetch.request(shown, [shown, view(self.provider, "TSLA", "1h"), view(self.provider, "AMD")])
        await self.finish()
        # Zobrazené se nestahuje, ostatní s nižší prioritou
        self.assertCountEqual(self.provider.requested, [("TSLA", "1h"), ("AMD", "1D")])
        self.assertTrue(all(self.provider.background))
        self.assertGreater(len(await self.cache.fetched_ranges("fake", "AMD", "1D")), 0)
        # Čerstvé zobrazení se znovu nestahuje
        self.prefetch.request(shown, [view(self.provider, "AMD")])
        await self.finish()
        self.assertEqual(len(self.provider.requested), 2)

    async def test_newer_request_goes_first(self) -> None:
        self.provider.release.clear()
        first = [view(self.provider, f"S{index}") for index in range(CONCURRENCY + 2)]
        self.prefetch.request(view(self.provider, "TSLA"), first)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.provider.requested), CONCURRENCY)
        # Čekají poslední dvě; novější žádost jde před ně a opakované zobrazení se nezdvojí
        self.prefetch.request(view(self.provider, "AMD"), [view(self.provider, "NEW"), first[-1]])
        self.assertEqual(
            [waiting.symbol for waiting in self.prefetch._queues["fake"]],
            ["NEW", first[-1].symbol, first[-2].symbol],
        )
        self.provider.release.set()
        await self.finish()
        self.assertEqual(len(self.provider.requested), CONCURRENCY + 3)

    async def test_unavailable_source_drops_only_its_queue(self) -> None:
        symbols = [f"S{index}" for index in range(12)]
        broken = FakeProvider("broken", failing=tuple(symbols))
        self.prefetch.request(
            view(self.provider, "TSLA"),
            [view(broken, symbol) for symbol in symbols] + [view(self.provider, "AMD"), view(self.provider, "QQQ")],
        )
        await self.finish()
        self.assertLess(len({symbol for symbol, _timeframe in broken.requested}), MAX_FAILURES + CONCURRENCY)
        self.assertEqual(len(self.provider.requested), 2)

    async def test_stored_history_is_not_downloaded_again(self) -> None:
        self.prefetch.request(view(self.provider, "TSLA"), [view(self.provider, "AMD")])
        await self.finish()
        # Po restartu aplikace cache stačí; delší historii (náročný indikátor) už stáhne
        self.prefetch = HistoryPrefetch(self.cache)
        self.prefetch.request(view(self.provider, "TSLA"), [view(self.provider, "AMD")])
        await self.finish()
        self.assertEqual(len(self.provider.requested), 1)
        longer = ChartView(self.provider, "AMD", "1D", SESSION_24H, 400)
        self.prefetch.request(view(self.provider, "TSLA"), [longer])
        await self.finish()
        self.assertGreater(len(self.provider.requested), 1)

    async def test_failed_view_is_retried_sooner_than_downloaded(self) -> None:
        broken = FakeProvider("broken", failing=("BAD",))
        wanted = [view(broken, "BAD"), view(broken, "GOOD")]
        self.prefetch.request(view(self.provider, "TSLA"), wanted)
        await self.finish()
        later = time.monotonic() + FAILURE_RETRY_S + 1
        broken.requested.clear()
        with mock.patch("tickview.services.prefetch.time", mock.Mock(monotonic=mock.Mock(return_value=later))):
            self.prefetch.request(view(self.provider, "TSLA"), wanted)
            await self.finish()
        self.assertEqual({symbol for symbol, _timeframe in broken.requested}, {"BAD"})

    async def test_switch_joins_running_download(self) -> None:
        # Graf přepnutý na právě přednačítané zobrazení počká a celé okno nestahuje podruhé
        self.provider.release.clear()
        self.prefetch.request(view(self.provider, "TSLA"), [view(self.provider, "AMD")])
        async with asyncio.timeout(5):
            while not self.provider.requested:
                await asyncio.sleep(0.01)
        end_ms = utc_now_ms()
        start_ms = end_ms - 150 * TIMEFRAME_MS["1D"]
        chart = asyncio.create_task(fetch_history(self.provider, self.cache, "AMD", "1D", start_ms, end_ms))
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.provider.requested), 1)
        self.provider.release.set()
        self.assertGreaterEqual(len(await chart), 150)
        # Druhý dotaz je jen na konec s rozpracovanou svíčkou
        self.assertLess(self.provider.spans[-1], 3 * TIMEFRAME_MS["1D"])

    async def test_stop_cancels_running_download(self) -> None:
        self.provider.release.clear()
        wanted = [view(self.provider, f"S{index}") for index in range(CONCURRENCY + 2)]
        self.prefetch.request(view(self.provider, "TSLA"), wanted)
        await asyncio.sleep(0.05)
        async with asyncio.timeout(5):
            await self.prefetch.stop()
        self.assertEqual(len(self.provider.requested), CONCURRENCY)


class QuoteBoardTest(CacheTestCase):
    """Poslední známé ceny watchlistu."""

    async def test_quotes_survive_restart_and_outage(self) -> None:
        provider = FakeProvider()
        provider.quotes = {"TSLA": {"price": 110.0, "change_pct": 10.0}}
        board = QuoteBoard(self.cache)
        await board.refresh(provider, ["TSLA"])
        self.assertTrue(all(provider.background))
        # Po restartu platí uložená cena, prázdná odpověď ji nesmaže
        restarted = QuoteBoard(self.cache)
        await restarted.load()
        self.assertEqual(restarted.quotes, board.quotes)
        provider.quotes = {}
        await restarted.refresh(provider, ["TSLA"])
        self.assertEqual(restarted.quotes["fake:TSLA"]["price"], 110.0)

    async def test_running_refresh_is_not_doubled(self) -> None:
        slow, quick = FakeProvider("slow"), FakeProvider("quick")
        slow.release.clear()
        quick.quotes = {"BTC": {"price": 1.0, "change_pct": 0.0}}
        board = QuoteBoard(self.cache)
        running = asyncio.create_task(board.refresh(slow, ["TSLA"]))
        await asyncio.sleep(0)
        # Pomalý zdroj nezdrží jiný zdroj a sám se znovu neptá
        await board.refresh(slow, ["TSLA"])
        await board.refresh(quick, ["BTC"])
        self.assertEqual(len(slow.requested), 1)
        self.assertIn("quick:BTC", board.quotes)
        slow.release.set()
        await running

    async def test_failed_refresh_can_be_repeated(self) -> None:
        provider = FakeProvider()
        board = QuoteBoard(self.cache)
        with mock.patch.object(provider, "tickers", side_effect=OSError("výpadek")), self.assertRaises(OSError):
            await board.refresh(provider, ["TSLA"])
        provider.quotes = {"TSLA": {"price": 1.0, "change_pct": 0.0}}
        await board.refresh(provider, ["TSLA"])
        self.assertIn("fake:TSLA", board.quotes)

    async def test_damaged_items_are_skipped(self) -> None:
        good = {"price": 1.5, "change_pct": -2.0, "at": 1000}
        stored = {"a:A": good, "a:B": {"price": "x"}, "a:C": 5, "a:D": {**good, "price": float("nan")}}
        await self.cache.set_setting(QUOTES_KEY, json.dumps(stored))
        board = QuoteBoard(self.cache)
        await board.load()
        self.assertEqual(board.quotes, {"a:A": good})
        for raw in (None, "", "{", "[1]"):
            self.assertEqual(load_quotes(raw), {})

    def test_stale_quote(self) -> None:
        quote = {"price": 1.0, "change_pct": 0.0, "at": 1000}
        self.assertFalse(is_stale(quote, 1000 + STALE_AFTER_MS))
        self.assertTrue(is_stale(quote, 1001 + STALE_AFTER_MS))


if __name__ == "__main__":
    unittest.main()
