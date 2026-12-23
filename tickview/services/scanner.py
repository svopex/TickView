"""Scanner na pozadí serveru: signály indikátoru přes symboly z jeho vstupů a alert před zavřením svíčky.

Úlohy scanneru jsou instance indikátorů se vstupy scanneru (scanner_params)
v rozložení grafů (viz logic.scanner.make_job). ScannerService každou úlohu
přepočítá jednou za SCAN_INTERVAL_S (novou úlohu hned). Svíčky symbolů drží
v paměti a aktualizují se samy (services/candle_feed), přepočet proto nečeká
na síť a počítá jen symboly, kterým se svíčky změnily. Nová úloha ukáže hned
symboly s úplnou historií v databázi, ostatní doplňuje, jak se stahují; na
stažení se čeká jen před alertem. Výsledek ohlásí otevřeným
stránkám (tabulka v grafu); řádek symbolu zobrazeného v grafu průběžně
překrývá přepočet grafu (update_from_chart). Každých CHECK_INTERVAL_S kontroluje alert před
zavřením svíčky; před odesláním si výsledky obnoví, aby zpráva odpovídala
aktuálním datům. Zpráva odejde přes aktivní alerty na indikátor úlohy
s podmínkou alert_call (jako „Any alert() function call“ v TradingView),
které určují i notifikace. Běží i bez otevřené stránky.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Callable, Optional, Union

from tickview.i18n import tr
from tickview.indicators.compute import history_bars, run_indicator
from tickview.indicators.registry import get_indicator
from tickview.logic.cache import KlineCache
from tickview.logic.layouts import LAYOUT_SETTINGS_KEY, load_layout, normalize_layout
from tickview.logic.scanner import (
    CloseAlertWindow,
    alert_message,
    bar_hits,
    chart_row_applies,
    current_bar_close,
    error_row,
    layout_jobs,
    make_job,
    overview_payload,
    overlay_rows,
    symbol_row,
    waiting_row,
)
from tickview.providers import get_provider
from tickview.providers.base import TIMEFRAME_MS, background_requests, utc_now_ms
from tickview.services import datafeeds
from tickview.services.candle_feed import CandleFeed, load_cached
from tickview.services.listeners import Listeners

logger = logging.getLogger(__name__)

# Jak často se úloha přepočítá (s): běžně a dokud se svíčky některých symbolů načítají
SCAN_INTERVAL_S = 5.0
LOADING_INTERVAL_S = 1.0
# Jak často se kontroluje alert (s)
CHECK_INTERVAL_S = 15.0
# Svíčky starší než tato doba (s) se před odesláním alertu stáhnou znovu
FRESH_RESULTS_S = 20.0
# Kolik symbolů zdrojů bez hromadného streamu se stahuje souběžně
SCAN_CONCURRENCY = 4


def _failed_row(source: str, symbol: str, exc: Exception) -> dict:
    """Řádek symbolu, jehož výpočet selhal; chybu zapíše i do logu."""
    logger.warning("Scanner %s:%s selhal: %s", source, symbol, exc)
    return error_row(source, symbol, str(exc) or type(exc).__name__)


@dataclass
class _JobState:
    """Stav jedné úlohy scanneru.

    Atributy:
        results: poslední výsledek {"rows", "scanned_at", "progress"} (None = ještě nepočítáno);
            progress = průběh načítání (symboly s úplnými svíčkami, všechny), None = všechno je načtené.
        window: stav alertu před zavřením svíčky.
        rescanned_close: zavření svíčky, po kterém už proběhl přepočet (při
            zavřeném trhu se nepřepočítává dokola).
        chart_rows: řádky přepočtené v grafech se symbolem úlohy (klíč řádku ->
            řádek); jen pro tabulku, alert počítá z results; přepočet nad
            novějšími svíčkami symbolu řádek smaže.
        computed: naposledy spočítané řádky (klíč řádku -> (verze svíček, řádek,
            zda řádek platí do další změny svíček – s externími daty neplatí)).
    """

    results: Optional[dict] = None
    window: CloseAlertWindow = field(default_factory=CloseAlertWindow)
    rescanned_close: Optional[int] = None
    chart_rows: dict[str, dict] = field(default_factory=dict)
    computed: dict[str, tuple[int, dict, bool]] = field(default_factory=dict)


class ScannerService(Listeners):
    """Scanner signálů indikátorů přes symboly z jejich vstupů s alertem před zavřením svíčky.

    Parametry:
        cache: úložiště svíček a nastavení (rozložení grafů).
        alert_engine: engine alertů (alerty scanneru, odesílání notifikací a log).
        provider_lookup: funkce id zdroje -> zdroj (testy dosadí vlastní).
    """

    def __init__(self, cache: KlineCache, alert_engine, provider_lookup: Callable = get_provider) -> None:
        super().__init__()
        self._cache = cache
        self._alert_engine = alert_engine
        self._provider_lookup = provider_lookup
        # Úlohy podle klíče, jejich stav a klíč úlohy tabulky každého grafu rozložení
        self.jobs: dict[str, dict] = {}
        self._states: dict[str, _JobState] = {}
        self._tables: list[Optional[str]] = []
        self._wake = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._scan_lock = asyncio.Lock()
        # Svíčky v paměti (zdroj, symbol, timeframe) sdílené úlohami a omezení jejich stahování
        self._feeds: dict[tuple[str, str, str], CandleFeed] = {}
        self._slots = asyncio.Semaphore(SCAN_CONCURRENCY)

    # ---------- životní cyklus a úlohy ----------

    async def start(self) -> None:
        """Načte úlohy z uloženého rozložení a spustí smyčku scanneru."""
        self.set_layout(load_layout(await self._cache.get_setting(LAYOUT_SETTINGS_KEY)))
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        """Ukončí smyčku scanneru i streamy svíček (při ukončení aplikace)."""
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._close_feeds(set())

    def set_layout(self, layout: dict) -> None:
        """Úlohy z rozložení grafů (volá UI po jeho uložení): nové se hned
        přepočítají, odebrané zahodí výsledek i stav alertu.

        Parametry:
            layout: konfigurace rozložení {"panes": [{"symbol", "indicators"}, …]}.
        """
        jobs, self._tables = layout_jobs(normalize_layout(layout))
        if jobs.keys() == self.jobs.keys():
            return
        self.jobs = jobs
        self._states = {key: self._states.get(key) or _JobState() for key in jobs}
        self._wake.set()

    def result(self, key: str) -> Optional[dict]:
        """Poslední výsledek úlohy (viz _JobState.results; None = ještě nepočítáno)."""
        state = self._states.get(key)
        return state.results if state else None

    def table(self, pane_index: int) -> Optional[dict]:
        """Data tabulky scanneru pro graf rozložení (pořadí v rozložení); None = bez tabulky."""
        key = self._tables[pane_index] if pane_index < len(self._tables) else None
        if key is None:
            return None
        state = self._states[key]
        results = state.results
        if results and state.chart_rows:
            # Řádky symbolů zobrazených v grafech podle jejich průběžného přepočtu
            results = {**results, "rows": overlay_rows(results["rows"], state.chart_rows)}
        return overview_payload(self.jobs[key], results)

    @staticmethod
    def _next_scan_at(state: _JobState) -> Optional[int]:
        """Termín dalšího přepočtu úlohy (ms UTC); None = ještě nepočítáno."""
        if not state.results:
            return None
        interval_s = LOADING_INTERVAL_S if state.results["progress"] else SCAN_INTERVAL_S
        return state.results["scanned_at"] + int(interval_s * 1000)

    def update_from_chart(self, source: str, symbol: str, timeframe: str, instances: list[tuple[dict, list]],
                          last_open_ms: int) -> bool:
        """Řádek symbolu v tabulce podle signálů spočítaných v grafu (graf se přepočítává
        průběžně a u zdroje bez streamu má novější svíčky – tabulka tak odpovídá grafu).

        Platí jen pro instance, které jsou úlohou scanneru s timeframem scanu
        shodným s timeframem grafu a se symbolem grafu mezi symboly úlohy.
        Řádek z grafu jen překrývá výsledek v tabulce; alert dál počítá
        z vlastního přepočtu scanneru.

        Parametry:
            source, symbol, timeframe: symbol a timeframe grafu.
            instances: [(instance indikátoru grafu {"kind", "params", …}, její signály)].
            last_open_ms: otevření poslední svíčky grafu (ms UTC).

        Vrací True, když se některý řádek tabulky změnil (stránky dostanou událost).
        """
        changed = False
        for spec, signals in instances:
            job, _table = make_job(spec, source, timeframe)
            state = self._states.get(job["key"]) if job else None
            if state is None or state.results is None or job["config"]["timeframe"] != timeframe:
                continue
            row = symbol_row(source, symbol, signals, job["config"]["bars"], last_open_ms)
            if not chart_row_applies(state.results["rows"], row) or state.chart_rows.get(row["key"]) == row:
                continue
            state.chart_rows[row["key"]] = row
            changed = True
        if changed:
            self._emit({"type": "scanner_updated"})
        return changed

    # ---------- smyčka ----------

    def _wake_timeout_s(self) -> float:
        """Jak dlouho (s) smyčka čeká: do nejbližšího termínu přepočtu, nejdéle CHECK_INTERVAL_S.

        Termín už uplynulý (přepočet selhal) se nezapočítá – zkusí se znovu při
        další kontrole, smyčka se tak nezacyklí.
        """
        now_ms = utc_now_ms()
        timeout = CHECK_INTERVAL_S
        for state in self._states.values():
            due_ms = self._next_scan_at(state)
            if due_ms is not None and due_ms > now_ms:
                timeout = min(timeout, (due_ms - now_ms) / 1000)
        return timeout

    async def _loop(self) -> None:
        while True:
            # Čeká na nové úlohy, nejdéle do nejbližšího přepočtu nebo kontroly alertu
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self._wake_timeout_s())
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            self._close_feeds({feed_key for job in self.jobs.values() for feed_key in self._feed_keys(job)})
            for key, job in list(self.jobs.items()):
                if key not in self.jobs:
                    continue
                try:
                    # Přepočet v termínu
                    due_ms = self._next_scan_at(self._states[key])
                    if due_ms is None or utc_now_ms() >= due_ms:
                        await self.scan(job)
                    await self._check_alert(job)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Scanner %s selhal", job["title"])

    # ---------- svíčky v paměti ----------

    @staticmethod
    def _feed_keys(job: dict) -> list[tuple[str, str, str]]:
        """Klíče svíček (zdroj, symbol, timeframe), které úloha používá."""
        return [(source, symbol, job["config"]["timeframe"]) for source, symbol in job["config"]["symbols"]]

    def _close_feeds(self, keep: set[tuple[str, str, str]]) -> None:
        """Ukončí aktualizaci svíček, které už žádná úloha nepoužívá.

        Parametry:
            keep: klíče svíček, které zůstanou.
        """
        for key in [key for key in self._feeds if key not in keep]:
            self._feeds.pop(key).close()

    def _open_feed(self, source: str, symbol: str, timeframe: str, needed: int) -> Union[CandleFeed, str]:
        """Svíčky symbolu v paměti (poprvé se založí); text chyby, když je zdroj nemá.

        Parametry:
            needed: kolik svíček historie výpočet potřebuje (history_bars).
        """
        key = (source, symbol, timeframe)
        feed = self._feeds.get(key)
        if feed is None:
            try:
                provider = self._provider_lookup(source)
            except KeyError:
                return tr("Neznámý zdroj {source}.").format(source=source)
            if timeframe not in provider.timeframes:
                return tr("Zdroj {source} nemá timeframe {timeframe}.").format(
                    source=provider.name, timeframe=timeframe,
                )
            feed = self._feeds[key] = CandleFeed(provider, self._cache, symbol, timeframe, self._slots)
        feed.require(needed)
        return feed

    # ---------- přepočet ----------

    async def scan(self, job: dict, max_age_s: Optional[float] = None) -> Optional[dict]:
        """Přepočítá symboly úlohy a ohlásí výsledek stránkám; vrací výsledek
        (None = úloha byla mezitím odebrána).

        Parametry:
            max_age_s: počkat na svíčky ne starší než tato doba (alert);
                None = počítat hned ze svíček v paměti.
        """
        async with self._scan_lock:
            state = self._states.get(job["key"])
            if state is None:
                return None
            # Stahování scanneru ustoupí dotazům grafu (přepnutí symbolu nečeká na frontu scanneru)
            with background_requests():
                rows, progress = await self._scan_rows(job, state, max_age_s)
            # Mezitím odebraná úloha – výsledek zahodíme
            if self._states.get(job["key"]) is not state:
                return None
            state.results = {"rows": rows, "scanned_at": utc_now_ms(), "progress": progress}
            self._emit({"type": "scanner_updated"})
            return state.results

    async def _scan_rows(self, job: dict, state: _JobState,
                         max_age_s: Optional[float]) -> tuple[list[dict], Optional[tuple[int, int]]]:
        """Řádky scanneru pro všechny symboly úlohy (nenačtený indikátor = chyba u každého)
        a průběh načítání (viz _JobState).

        Parametry:
            state: stav úlohy (naposledy spočítané řádky).
            max_age_s: viz scan.
        """
        symbols = job["config"]["symbols"]
        indicator = get_indicator(job["kind"])
        if indicator is None:
            message = tr("Indikátor {kind} se nenačetl.").format(kind=job["kind"])
            return [error_row(source, symbol, message) for source, symbol in symbols], None
        needed = history_bars(indicator, job["params"])
        timeframe = job["config"]["timeframe"]

        feeds = [self._open_feed(source, symbol, timeframe, needed) for source, symbol in symbols]
        opened = [feed for feed in feeds if isinstance(feed, CandleFeed)]
        await load_cached(self._cache, opened)
        if max_age_s is None:
            for feed in opened:
                feed.refresh_in_background()
        else:
            await asyncio.gather(*(feed.ensure(max_age_s) for feed in opened))
        rows = await self._compute_rows(indicator, job, state, feeds)
        waiting = sum(not feed.ready for feed in opened)
        return rows, (len(symbols) - waiting, len(symbols)) if waiting else None

    async def _compute_rows(self, indicator, job: dict, state: _JobState,
                            feeds: list[Union[CandleFeed, str]]) -> list[dict]:
        """Řádky ze svíček v paměti; indikátor se počítá jen u symbolů se změněnými svíčkami.

        Chyba symbolu se promítne do jeho řádku (ostatní symboly pokračují).

        Parametry:
            feeds: svíčky v pořadí symbolů úlohy, nebo text chyby (viz _open_feed).
        """
        config, params = job["config"], job["params"]
        rows: list[Optional[dict]] = []
        pending: list[tuple[int, int, list, object]] = []
        for index, ((source, symbol), feed) in enumerate(zip(config["symbols"], feeds)):
            error = feed if isinstance(feed, str) else feed.error
            if error:
                rows.append(error_row(source, symbol, error))
                continue
            if not feed.loaded:
                rows.append(waiting_row(source, symbol))
                continue
            key = f"{source}:{symbol}"
            known_version, row, reusable = state.computed.get(key, (None, None, False))
            if reusable and known_version == feed.version:
                rows.append(row)
                continue
            # Verze a svíčky patří k sobě – stream může řadu během čekání změnit
            version, candles = feed.version, feed.snapshot()
            try:
                # Kontext s externími daty indikátoru (COT report)
                ctx = await datafeeds.context_with_data(feed.provider, symbol, config["timeframe"], candles,
                                                        [(indicator, params)], signal_bars=config["bars"])
            except Exception as exc:
                rows.append(_failed_row(source, symbol, exc))
                continue
            pending.append((index, version, candles, ctx))
            rows.append(None)
        if not pending:
            return rows

        def compute() -> list[dict]:
            computed = []
            for index, _version, candles, ctx in pending:
                source, symbol = config["symbols"][index]
                try:
                    signals = run_indicator(indicator, params, candles, ctx).signals
                    computed.append(symbol_row(source, symbol, signals, config["bars"], candles[-1].open_time))
                except Exception as exc:
                    computed.append(_failed_row(source, symbol, exc))
            return computed

        # Všechny symboly v jednom vlákně najednou (jeden výpočet trvá zlomek milisekundy)
        for (index, version, _candles, ctx), row in zip(pending, await asyncio.to_thread(compute)):
            rows[index], key = row, row["key"]
            # Řádek z grafu nahradí přepočet nad novějšími svíčkami (graf ho dál obnovuje)
            if key not in state.computed or state.computed[key][0] != version:
                state.chart_rows.pop(key, None)
            # Výsledek s externími daty (COT) závisí i na nich, příště se počítá znovu
            state.computed[key] = (version, row, not datafeeds.requirements([(indicator, params)], ctx))
        return rows

    # ---------- alert před zavřením svíčky ----------

    async def _check_alert(self, job: dict) -> None:
        """Zkontroluje alert úlohy před zavřením svíčky (případně si výsledky obnoví)."""
        config = job["config"]
        alert = config["alert"]
        state = self._states.get(job["key"])
        if state is None or state.results is None:
            return
        # Bez zapnutého alertu a aktivního alertu scanneru na indikátor úlohy není kam zprávu poslat
        channels = self._alert_engine.alert_call_alerts(job["kind"])
        active = alert["enabled"] and bool(channels)
        results = state.results
        step_ms = TIMEFRAME_MS[config["timeframe"]]
        now_ms = utc_now_ms()
        bar_close = current_bar_close(results["rows"], step_ms, now_ms)
        if active and bar_close <= now_ms and bar_close != state.rescanned_close:
            # Začala nová svíčka, výsledky jsou z předchozí – přepočet (jednou;
            # při zavřeném trhu nová svíčka nepřibude a přepočítává běžný interval)
            state.rescanned_close = bar_close
            results = await self.scan(job, max_age_s=0.0)
            if results is None:
                return
            bar_close = current_bar_close(results["rows"], step_ms, now_ms)
        # Okno sleduje čas i bez aktivního alertu, aby po zapnutí neodešel už uplynulý
        # práh; práh se spotřebuje i bez signálu (pozdější signál zprávu mimo čas nepošle)
        due = state.window.check(bar_close, (bar_close - now_ms) / 60_000, alert["minutes1"], alert["minutes2"])
        if not active or due is None:
            return
        # Před odesláním čerstvá data (signál na běžící svíčce se mohl změnit)
        results = await self.scan(job, max_age_s=FRESH_RESULTS_S)
        if results is None:
            return
        hits = bar_hits(results["rows"], config["strip_prefix"])
        if not hits:
            return
        # Souhrnná zpráva přes každý aktivní alert scanneru (každý má vlastní notifikace)
        message = alert_message(job["title"], config["timeframe"], due, hits)
        for alert_spec in channels:
            await self._alert_engine.fire_message(alert_spec, message, symbol=f"Scanner {tr(job['title'])}",
                                                  timeframe=config["timeframe"])
