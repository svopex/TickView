"""Přednačítání historie na pozadí: přepnutí timeframu nebo symbolu pak nečeká na síť.

Po načtení grafu se do cache postupně stáhnou další pravděpodobná zobrazení
(oblíbené timeframy symbolu, symboly watchlistu). Graf je při přepnutí ukáže hned
z databáze a ze zdroje si doplní jen nejnovější svíčky. Dotazy mají nižší prioritu
než dotazy grafů (background_requests).
"""

import asyncio
import logging
import time
from dataclasses import dataclass

from tickview.logic.cache import KlineCache
from tickview.logic.chart_history import session_history
from tickview.logic.sessions import session_source
from tickview.providers.base import TIMEFRAME_MS, DataProvider, background_requests, utc_now_ms

log = logging.getLogger(__name__)

# Jak dlouho se přednačtené zobrazení znovu nestahuje (sekundy) – chybějící konec
# si graf při přepnutí doplní sám
FRESH_S = 1800.0
# Za jak dlouho se smí zkusit znovu zobrazení, které zdroj nedodal (sekundy)
FAILURE_RETRY_S = 120.0
# Kolik zobrazení jednoho zdroje se stahuje souběžně – TWS občas odpovídá i 10 s
# a jeden pomalý dotaz nesmí zdržet celou frontu
CONCURRENCY = 3
# Nejvyšší počet čekajících zobrazení jednoho zdroje (nejstarší se zahodí)
MAX_QUEUE = 60
# Po kolika chybách za sebou se zdroj považuje za nedostupný a fronta se zahodí
MAX_FAILURES = 2


@dataclass(frozen=True)
class ChartView:
    """Zobrazení grafu, jehož historie se přednačítá.

    Atributy:
        provider, symbol, timeframe: co graf ukazuje.
        session: platná obchodní seance (effective_session) – kratší potřebuje delší historii.
        min_count: kolik svíček graf potřebuje (ChartPane.required_bars).
    """

    provider: DataProvider
    symbol: str
    timeframe: str
    session: str
    min_count: int


class HistoryPrefetch:
    """Fronty přednačítání podle zdroje, společné všem grafům a stránkám.

    Parametry:
        cache: úložiště svíček, do kterého se stahuje.
    """

    def __init__(self, cache: KlineCache) -> None:
        self._cache = cache
        # Podle id zdroje (pomalý zdroj nezdrží ostatní): čekající zobrazení, běžící
        # úlohy a počet chyb za sebou
        self._queues: dict[str, list[ChartView]] = {}
        self._tasks: dict[str, set[asyncio.Task]] = {}
        self._failures: dict[str, int] = {}
        # Do kdy se zobrazení znovu nestahuje (monotonic čas)
        self._skip_until: dict[ChartView, float] = {}

    def request(self, shown: ChartView, wanted: list[ChartView]) -> None:
        """Zařadí zobrazení do fronty před dosud čekající a spustí stahování.

        Parametry:
            shown: právě načtené zobrazení grafu (stahovat se nemusí).
            wanted: zobrazení k přednačtení od nejpravděpodobnějšího.
        """
        now = time.monotonic()
        self._skip_until[shown] = now + FRESH_S
        by_provider: dict[str, list[ChartView]] = {}
        for view in wanted:
            by_provider.setdefault(view.provider.id, []).append(view)
        for provider_id, views in by_provider.items():
            # dict.fromkeys odstraní opakovaná zobrazení a zachová pořadí
            queue = dict.fromkeys(views + self._queues.get(provider_id, []))
            waiting = [view for view in queue if self._skip_until.get(view, 0.0) <= now][:MAX_QUEUE]
            self._queues[provider_id] = waiting
            tasks = self._tasks.setdefault(provider_id, set())
            running = sum(not task.done() for task in tasks)
            # Úlohy zdědí příznak dotazů na pozadí
            with background_requests():
                for _ in range(min(CONCURRENCY - running, len(waiting))):
                    task = asyncio.create_task(self._run(provider_id))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)

    async def stop(self) -> None:
        """Ukončí stahování (konec aplikace)."""
        tasks = [task for running in self._tasks.values() for task in running]
        self._queues.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, provider_id: str) -> None:
        """Jedna z úloh zdroje: stahuje zobrazení z fronty, dokud není prázdná."""
        while queue := self._queues.get(provider_id):
            view = queue.pop(0)
            # Už před stažením: totéž zobrazení se mezitím do fronty nevrátí
            self._skip_until[view] = time.monotonic() + FRESH_S
            try:
                await self._download(view)
                self._failures[provider_id] = 0
            except Exception as exc:
                log.info("Přednačtení %s %s %s: %s", provider_id, view.symbol, view.timeframe, exc)
                self._skip_until[view] = time.monotonic() + FAILURE_RETRY_S
                self._failures[provider_id] = self._failures.get(provider_id, 0) + 1
                # Výpadek zdroje: frontu naplní znovu příští načtení grafu
                if self._failures[provider_id] >= MAX_FAILURES:
                    self._queues.pop(provider_id, None)

    async def _download(self, view: ChartView) -> None:
        """Stáhne do cache historii zobrazení; má-li ji cache dost dlouhou a čerstvou, zdroje se neptá."""
        feed, hours = session_source(view.provider, view.symbol, view.session)
        now_ms = utc_now_ms()
        wanted = (feed, self._cache, view.symbol, view.timeframe, now_ms, hours)
        cached = await session_history(*wanted, min_count=view.min_count, cache_only=True)
        # Poslední uzavřená svíčka začíná až dvě délky timeframu před současností
        max_age_ms = max(FRESH_S * 1000, 2 * TIMEFRAME_MS[view.timeframe])
        if len(cached) < view.min_count or now_ms - cached[-1].open_time > max_age_ms:
            await session_history(*wanted, min_count=view.min_count)
