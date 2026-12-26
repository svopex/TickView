"""Společné rozhraní datových zdrojů (poskytovatelů tržních dat)."""

import asyncio
import statistics
import time as time_module
from abc import ABC, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import AsyncIterator, Awaitable, Callable, Optional, Union

import numpy as np

from tickview.i18n import tr

DAY_MS = 86_400_000

# Měsíční timeframy a počet měsíců jejich období (svíčky se zarovnávají na
# kalendářní měsíce, ne na pevnou délku od epochy – viz period_start)
MONTH_TIMEFRAMES = {"1M": 1, "3M": 3, "6M": 6, "12M": 12}

# Délka timeframeu v milisekundách (UTC), klíč = kanonický timeframe.
# Měsíce mají horní odhad 31 dní na měsíc: svíčka se tak nikdy nepovažuje
# za uzavřenou dřív, než období skutečně skončí (is_closed, cache)
TIMEFRAME_MS = {
    "1s": 1_000,
    "5s": 5_000,
    "10s": 10_000,
    "15s": 15_000,
    "30s": 30_000,
    "45s": 45_000,
    "1m": 60_000,
    "2m": 120_000,
    "3m": 180_000,
    "5m": 300_000,
    "10m": 600_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "45m": 2_700_000,
    "1h": 3_600_000,
    "2h": 7_200_000,
    "3h": 10_800_000,
    "4h": 14_400_000,
    "1D": DAY_MS,
    "1W": 7 * DAY_MS,
    **{timeframe: months * 31 * DAY_MS for timeframe, months in MONTH_TIMEFRAMES.items()},
}

# Kanonické timeframy aplikace (od nejkratšího); každý zdroj si je mapuje na vlastní API hodnoty
CANONICAL_TIMEFRAMES = tuple(TIMEFRAME_MS)

# Měsíční bary zdrojů začínají až o několik hodin dřív (půlnoc v pásmu burzy
# nebo brokera východně od UTC, nejvýš +14 h) nebo o pár dní později (první
# obchodní den); při zařazení do kalendářního měsíce se proto čas posune o tuto
# rezervu – kratší než den, aby denní svíčky (Yahoo v 00:00 UTC) zůstaly ve svém dni
MONTH_BAR_TOLERANCE_MS = 20 * 3_600_000

# Týdny začínají v pondělí (jako u burz a Binance); 1. 1. 1970 (epocha) byl
# čtvrtek, pondělí je tedy o 4 dny posunuté od epochy
WEEK_ORIGIN_MS = 4 * DAY_MS

# Hlavní obchodní seance amerických akcií (RTH): pásmo, otevření, zavření
US_EQUITY_SESSION = ("America/New_York", "09:30", "16:00")
# Rozšířené hodiny amerických akcií: od začátku pre-market do konce after-hours
US_EXTENDED_SESSION = ("America/New_York", "04:00", "20:00")

# Interval dotazování (polling) živých dat v sekundách: intraday vs. denní/týdenní
POLL_SECONDS_INTRADAY = 15.0
POLL_SECONDS_DAILY = 60.0


def utc_now_ms() -> int:
    """Aktuální čas v milisekundách UTC."""
    return int(time_module.time() * 1000)


def utc_day(time_ms: int) -> str:
    """Datum UTC "RRRR-MM-DD" okamžiku v ms (den denní svíčky podle jejího otevření)."""
    return datetime.fromtimestamp(time_ms / 1000, tz=timezone.utc).date().isoformat()


def pair_closes(traded: list["Candle"], adjusted: list["Candle"]) -> list[tuple[str, float, float]]:
    """Spojí denní svíčky se skutečnými a upravenými cenami podle dne: (den, skutečný závěr, upravený).

    Výsledek pro DataProvider.dividend_closes; dny jen v jedné řadě se vynechají.
    """
    adjusted_closes = {utc_day(candle.open_time): candle.close for candle in adjusted}
    return [
        (day, candle.close, adjusted_closes[day])
        for candle in traded if (day := utc_day(candle.open_time)) in adjusted_closes
    ]


def is_closed(candle: "Candle", step_ms: int, now_ms: int) -> bool:
    """True, když období svíčky už uplynulo (svíčka se nezmění a smí do cache)."""
    return candle.open_time + step_ms <= now_ms


class FailureLatch:
    """Hlídá stav spojení streamu: výpadek i obnovení ohlásí vždy jen jednou.

    Metody vrací StreamStatus k odeslání, nebo None, když se stav nezměnil.
    """

    def __init__(self) -> None:
        self.failing = False

    def fail(self, message: str) -> Optional["StreamStatus"]:
        """Výpadek: zpráva jen při přechodu z funkčního stavu."""
        if self.failing:
            return None
        self.failing = True
        return StreamStatus(False, message)

    def ok(self, message: str) -> Optional["StreamStatus"]:
        """Spojení funguje: zpráva jen při obnovení po výpadku."""
        if not self.failing:
            return None
        self.failing = False
        return StreamStatus(True, message)

    def reset(self) -> None:
        """Spojení funguje a obnovení ohlásí volající sám (bez zprávy z latche)."""
        self.failing = False


class FreshCandles:
    """Vybírá svíčky k odeslání ve živém streamu z posledních známých svíček.

    Poprvé vybere jen poslední svíčku, dál všechny od té naposledy vybrané
    (tedy i konečnou podobu předchozí svíčky, když mezitím začala nová), a to
    jen pokud jsou nové nebo se změnily.
    """

    def __init__(self) -> None:
        # Kopie naposledy vybrané svíčky (konzument může původní objekt měnit)
        self.last: Optional["Candle"] = None

    def take(self, candles: list["Candle"]) -> list["Candle"]:
        """Vrátí nové/změněné svíčky; candles musí být vzestupně podle času."""
        if self.last is None:
            candidates = candles[-1:]
        else:
            candidates = [c for c in candles if c.open_time >= self.last.open_time]
        fresh = [c for c in candidates if c != self.last]
        if fresh:
            self.last = replace(fresh[-1])
        return fresh


def merge_candle(candles: list["Candle"], candle: "Candle") -> None:
    """Promítne živou svíčku do seznamu (vzestupně): stejná se nahradí, novější připojí, starší ignoruje."""
    if candles and candle.open_time == candles[-1].open_time:
        candles[-1] = candle
    elif not candles or candle.open_time > candles[-1].open_time:
        candles.append(candle)


def merge_candles(candles: list["Candle"], newer: list["Candle"]) -> list["Candle"]:
    """Sloučí dvě řady svíček podle času otevření (vzestupně); při shodě platí svíčka z newer."""
    merged = {candle.open_time: candle for candle in candles}
    merged.update((candle.open_time, candle) for candle in newer)
    return [merged[open_time] for open_time in sorted(merged)]


def fresh_tail(shown: list["Candle"], fresh: list["Candle"]) -> Optional[list["Candle"]]:
    """Konec čerstvě stažených svíček, který stačí doplnit do zobrazených; None = vyměnit celý dataset.

    Doplnění (series.update) stačí, když čerstvé svíčky navazují na
    zobrazené: začínají nejpozději poslední zobrazenou a v překryvu před ní
    se se zobrazenými shodují (časy i hodnoty). Vrací svíčky od času poslední
    zobrazené dál, které jsou nové nebo změněné (prázdný seznam = beze změny).

    Parametry:
        shown: svíčky v grafu vzestupně (např. náhled z cache).
        fresh: stažené svíčky vzestupně.
    """
    if not shown or not fresh or fresh[0].open_time > shown[-1].open_time:
        return None
    last = shown[-1]
    # Překryv před poslední zobrazenou se musí shodovat svíčku po svíčce
    older = [candle for candle in fresh if candle.open_time < last.open_time]
    overlap = [candle for candle in shown[:-1] if candle.open_time >= fresh[0].open_time]
    if older != overlap:
        return None
    return [
        candle for candle in fresh
        if candle.open_time > last.open_time or (candle.open_time == last.open_time and candle != last)
    ]


def fixed_period_start(time_ms: int, step_ms: int) -> int:
    """Začátek období pevné délky step_ms s časem time_ms; týden začíná v pondělí."""
    origin = WEEK_ORIGIN_MS if step_ms == TIMEFRAME_MS["1W"] else 0
    return time_ms - (time_ms - origin) % step_ms


def period_start(time_ms: int, timeframe: str) -> int:
    """Začátek období timeframu, do kterého patří čas time_ms (UTC ms).

    Pevné timeframy se zarovnávají na svou délku od epochy (UTC), týden na
    pondělí (fixed_period_start). Měsíční
    timeframy na kalendářní měsíce UTC (3M = čtvrtletí, 6M = pololetí,
    12M = rok); čas se nejdřív posune o MONTH_BAR_TOLERANCE_MS, aby měsíční
    bar zdroje otevřený pár hodin před půlnocí UTC 1. dne (pásmo burzy)
    patřil do správného měsíce. Denní svíčky v 00:00 UTC rezerva neposune,
    kratší svíčky z posledních hodin měsíce ano.

    Parametry:
        time_ms: čas v ms UTC (typicky otevření svíčky).
        timeframe: kanonický timeframe cílového období.
    """
    months = MONTH_TIMEFRAMES.get(timeframe)
    if months is None:
        return fixed_period_start(time_ms, TIMEFRAME_MS[timeframe])
    # Pořadové číslo měsíce od roku 0 zaokrouhlené dolů na násobek délky období
    shifted = datetime.fromtimestamp((time_ms + MONTH_BAR_TOLERANCE_MS) / 1000, tz=timezone.utc)
    month_index = shifted.year * 12 + shifted.month - 1
    month_index -= month_index % months
    start = datetime(month_index // 12, month_index % 12 + 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp() * 1000)


def aggregate_candles(candles: list["Candle"], timeframe: str) -> list["Candle"]:
    """Sloučí kratší svíčky do delšího timeframu (např. 1m → 2m, 1M → 3M).

    Svíčky se seskupí podle začátku období (period_start); open = první,
    close = poslední, high/low = extrémy, objem = součet.

    Parametry:
        candles: svíčky kratšího timeframu (pořadí nevadí).
        timeframe: kanonický cílový timeframe.
    """
    merged: list[Candle] = []
    # Pevný timeframe stačí zarovnat na délku (bez volání period_start pro každou svíčku)
    step_ms = None if timeframe in MONTH_TIMEFRAMES else TIMEFRAME_MS[timeframe]
    for candle in sorted(candles, key=lambda item: item.open_time):
        if step_ms is None:
            bucket = period_start(candle.open_time, timeframe)
        else:
            bucket = fixed_period_start(candle.open_time, step_ms)
        if merged and merged[-1].open_time == bucket:
            last = merged[-1]
            last.high = max(last.high, candle.high)
            last.low = min(last.low, candle.low)
            last.close = candle.close
            last.volume += candle.volume
        else:
            merged.append(
                Candle(bucket, candle.open, candle.high, candle.low, candle.close, candle.volume)
            )
    return merged


def daily_to_longer(candles: list["Candle"], timeframe: str) -> list["Candle"]:
    """Složí denní svíčky do týdenního nebo delšího timeframu (náhled grafu bez sítě).

    Zdroje otevírají den v různou dobu (cTrader večer předchozího dne, Alpaca
    ráno UTC), čas se proto zaokrouhlí na nejbližší půlnoc UTC, tedy na obchodní
    den. První období se vynechá – denní svíčky mohou začínat uprostřed něj.

    Parametry:
        candles: denní svíčky vzestupně podle času.
        timeframe: kanonický timeframe delší než den.
    """
    days = [
        replace(candle, open_time=fixed_period_start(candle.open_time + DAY_MS // 2, DAY_MS)) for candle in candles
    ]
    return aggregate_candles(days, timeframe)[1:]


def period_fetch_start(time_ms: int, timeframe: str) -> int:
    """Od kdy stahovat základní svíčky období s časem time_ms (měsíce s rezervou
    na bary otevřené před půlnocí UTC, viz MONTH_BAR_TOLERANCE_MS)."""
    start = period_start(time_ms, timeframe)
    return start - MONTH_BAR_TOLERANCE_MS if timeframe in MONTH_TIMEFRAMES else start


# Filtr chybných knotů (clip_spikes): knot je chybný, když je delší než
# SPIKE_WICK_FACTOR × medián rozsahu okolních svíček a zároveň než SPIKE_MIN_PCT
# procent ceny; okolí = až SPIKE_NEIGHBORS svíček na každou stranu, nejméně
# SPIKE_MIN_NEIGHBORS (jinak se svíčka nehodnotí)
SPIKE_WICK_FACTOR = 10.0
SPIKE_MIN_PCT = 0.5
SPIKE_NEIGHBORS = 10
SPIKE_MIN_NEIGHBORS = 4


def clip_spikes(candles: list["Candle"]) -> None:
    """Zastřihne chybné knoty na tělo svíčky (upravuje svíčky na místě).

    Určeno pro data ze středu bid/ask (MIDPOINT) a obchody akcií (TRADES).
    U MIDPOINT při otevření trhu po víkendu nebo bez likvidity jedna strana
    kotace na okamžik ulétne (např. ask stříbra 59,51 místo 48,6) a střed
    udělá knot, za kterým není žádný obchod; u TRADES jde o chybný obchod
    (např. VWCE za 3,00 místo 168 EUR v souhrnu burz SMART). Prahy jsou
    volené tak, aby skutečné zprávové pohyby (např. výplatnice v USA,
    10× nebo 0,5 %) zůstaly.

    Parametry:
        candles: svíčky jednoho timeframu vzestupně podle času.
    """
    ranges = [candle.high - candle.low for candle in candles]
    for index, candle in enumerate(candles):
        top, bottom = max(candle.open, candle.close), min(candle.open, candle.close)
        # Knoty do minimálního podílu ceny jsou vždy v pořádku – medián okolí
        # se tak počítá jen u podezřelých svíček
        wick = max(candle.high - top, bottom - candle.low)
        if wick <= top * SPIKE_MIN_PCT / 100:
            continue
        nearby = ranges[max(0, index - SPIKE_NEIGHBORS):index] + ranges[index + 1:index + 1 + SPIKE_NEIGHBORS]
        if len(nearby) < SPIKE_MIN_NEIGHBORS:
            continue
        # Práh: násobek typického rozsahu okolí, ale nejméně daný podíl ceny
        limit = max(SPIKE_WICK_FACTOR * statistics.median(nearby), top * SPIKE_MIN_PCT / 100)
        if candle.high - top > limit:
            candle.high = top
        if bottom - candle.low > limit:
            candle.low = bottom


def poll_seconds_for(timeframe: str) -> float:
    """Vrátí interval pollingu pro timeframe (denní/týdenní data stačí obnovovat řidčeji)."""
    return POLL_SECONDS_DAILY if TIMEFRAME_MS[timeframe] >= DAY_MS else POLL_SECONDS_INTRADAY


def clean_float32_price(value: float) -> float:
    """Odstraní šum převodu z float32 (23.110000610351562 → 23.11).

    Yahoo Finance posílá ceny ve float32; po převodu na float64 mají až osm
    „falešných“ desetinných míst, podle kterých by se špatně určila přesnost
    ceny. Hodnota přesně reprezentovatelná ve float32 se nahradí nejkratším
    desetinným zápisem, který dá stejný float32; ostatní hodnoty se nemění.

    Parametry:
        value: cena (float64).
    """
    # str(np.float32) dává nejkratší zápis, který se vrátí na stejný float32;
    # srovnání ve float64 (mimo rozsah float32 vyjde inf a hodnota se nemění)
    with np.errstate(over="ignore"):
        as_float32 = np.float32(value)
    return float(str(as_float32)) if float(as_float32) == value else value


async def poll_latest_candles(
    fetch: Callable[[], Awaitable[list["Candle"]]], poll_seconds: float
) -> AsyncIterator["StreamItem"]:
    """Společná smyčka pollingu: v intervalu volá fetch a posílá nové svíčky.

    Při prvním dotazu pošle jen poslední svíčku, dál všechny svíčky od té
    naposledy poslané (tedy i konečnou podobu předchozí svíčky, když mezitím
    začala nová), a to jen pokud jsou nové nebo změněné (FreshCandles).
    Výpadek zdroje ohlásí jednou jako StreamStatus(connected=False) a zkusí to
    znovu v dalším kole; po obnovení pošle StreamStatus(connected=True).
    Generátor běží, dokud ho konzument nezruší (CancelledError).

    Parametry:
        fetch: async funkce vracející posledních pár svíček vzestupně podle času.
        poll_seconds: pauza mezi dotazy v sekundách.
    """
    fresh_candles = FreshCandles()
    latch = FailureLatch()
    while True:
        try:
            candles = await fetch()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Výpadek zdroje hlásíme jen jednou, dokud se neobnoví
            if status := latch.fail(tr("zdroj neodpovídá: {error}").format(error=exc)):
                yield status
        else:
            if status := latch.ok(tr("zdroj opět odpovídá")):
                yield status
            for candle in fresh_candles.take(candles):
                yield candle
        await asyncio.sleep(poll_seconds)


# Příznak dotazů na pozadí (scanner, alerty): v omezovači dotazů dostanou
# přednost dotazy grafu; asyncio úlohy vytvořené uvnitř příznak zdědí
_background_requests: ContextVar[bool] = ContextVar("tickview_background_requests", default=False)


@contextmanager
def background_requests():
    """Dotazy na zdroje uvnitř bloku jsou dotazy na pozadí (ustoupí dotazům grafu v RateLimiter)."""
    token = _background_requests.set(True)
    try:
        yield
    finally:
        _background_requests.reset(token)


class RateLimiter:
    """Omezovač dotazů: minimální mezera mezi požadavky + exponenciální čekání po 429.

    Dotazy grafu si slot rezervují hned při volání (souběžné dostanou sloty
    po sobě). Dotazy na pozadí (background_requests) si slot dopředu
    nerezervují – čekají, až je slot volný právě teď, takže je každý dotaz
    grafu předběhne a čeká nejvýš jeden min_interval.

    Parametry:
        min_interval: minimální mezera mezi požadavky v sekundách.
        max_backoff: horní mez exponenciálního čekání v sekundách.
    """

    def __init__(self, min_interval: float = 0.15, max_backoff: float = 60.0):
        self._min_interval = min_interval
        self._max_backoff = max_backoff
        self._next_slot = 0.0
        self._backoff = 0.0

    async def acquire(self) -> None:
        """Zablokuje, dokud není povolen další požadavek."""
        if _background_requests.get():
            await self._acquire_background()
            return
        now = time_module.monotonic()
        # Čekáme max(minimální slot, aktuální backoff po 429)
        wait_until = max(self._next_slot, now + self._backoff)
        # Slot rezervujeme ještě před čekáním, aby souběžná volání nevyrazila
        # ve stejný okamžik (každé další dostane slot o min_interval později)
        self._next_slot = wait_until + self._min_interval
        delay = wait_until - now
        if delay > 0:
            await asyncio.sleep(delay)

    async def _acquire_background(self) -> None:
        """Slot pro dotaz na pozadí: čeká, dokud není volný slot hned (po všech rezervacích grafu)."""
        started = time_module.monotonic()
        while True:
            now = time_module.monotonic()
            # Backoff po 429 se počítá od zavolání jako u dotazů grafu
            wait_until = max(self._next_slot, started + self._backoff)
            if wait_until <= now:
                # Mezi kontrolou a rezervací není await – souběžný čekatel
                # po probuzení uvidí posunutý slot a čeká dál
                self._next_slot = now + self._min_interval
                return
            await asyncio.sleep(wait_until - now)

    def penalize(self, retry_after: Optional[float] = None) -> None:
        """Zvyšuje čekání po chybě 429/5xx; hlavička Retry-After má přednost."""
        self._backoff = min(max(self._backoff * 2, 1.0), self._max_backoff)
        if retry_after:
            self._backoff = max(self._backoff, min(retry_after, self._max_backoff))

    def clear_backoff(self) -> None:
        """Po úspěšném dotazu vrátí backoff na nulu."""
        self._backoff = 0.0


@dataclass(slots=True)
class Candle:
    """Jedna svíčka; open_time je UTC v milisekundách (otevření svíčky)."""

    open_time: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(slots=True)
class StreamStatus:
    """Stavová zpráva živého streamu (výpadek / obnovení spojení se zdrojem).

    Atributy:
        connected: True = spojení obnoveno, False = výpadek (čeká se na znovupřipojení).
        message: popis pro stavovou lištu.
        live: True/False = zdroj upřesňuje, zda posílá živá data (např. IBKR
              podle předplatného); None = platí DataProvider.is_live_for.
    """

    connected: bool
    message: str
    live: Optional[bool] = None


# Položka živého streamu: nová/aktualizovaná svíčka nebo změna stavu spojení
StreamItem = Union[Candle, StreamStatus]


# Druhy instrumentů pro kategorie vyhledávání (jako v TradingView)
SYMBOL_KINDS = ("stock", "fund", "futures", "forex", "crypto", "index", "commodity")


def split_symbol(text: str) -> tuple[str, str]:
    """Rozloží "zdroj:SYMBOL" na (zdroj, symbol); bez prefixu je zdroj prázdný.

    Zdroj se převede na malá písmena, symbol na velká (tak symboly vedou
    všechny zdroje), okolní mezery se zahodí.
    """
    source, colon, symbol = text.strip().partition(":")
    if not colon:
        return "", text.strip().upper()
    return source.strip().lower(), symbol.strip().upper()


@dataclass(slots=True)
class SymbolInfo:
    """Výsledek vyhledání symbolu u zdroje.

    Atributy:
        provider_id: id zdroje.
        symbol: symbol zdroje (např. "BTCUSDT", "EUR.USD").
        label: krátký popisek „symbol – název“.
        description: celý název instrumentu (firma, pár) pro vyhledávací dialog.
        kind: druh instrumentu (viz SYMBOL_KINDS; prázdný = neznámý).
        exchange: burza / trh (prázdný = název zdroje).
    """

    provider_id: str
    symbol: str
    label: str
    description: str = ""
    kind: str = ""
    exchange: str = ""


class DataProvider(ABC):
    """Rozhraní zdroje dat: vyhledání symbolů, historie a živý stream.

    Atributy:
        id: krátký identifikátor zdroje (např. "binance"), používá se v UI i cache.
        name: zobrazený název zdroje.
        supports_stream: zda zdroj umí živá data (websocket nebo polling).
        timeframes: mapování kanonický timeframe -> API hodnota zdroje;
                    obsahuje jen timeframy, které zdroj podporuje.
    """

    id: str = ""
    name: str = ""
    supports_stream: bool = False
    # True = živý stream (websocket), False = polling/zpožděná data (štítek v UI)
    is_live: bool = False
    # True = stream posílá změny sám (push) a zdroj unese odběr desítek symbolů
    # naráz; scanner z něj drží svíčky v paměti. Zdroje s pollingem nebo s limitem
    # odběrů (Yahoo, Alpaca, IBKR) scanner místo toho dotazuje jednou za minutu
    mass_stream: bool = False
    # True = zdroj chyby historie vyhazuje, prázdná odpověď tedy znamená, že v úseku
    # svíčky nejsou (víkend); cache pak takový starší úsek znovu nestahuje
    empty_history_final: bool = False
    # Úsek před současností (ms), jehož svíčky se u zdroje ještě mohou změnit
    # (zpožděná data, u Alpaca IEX nahrazovaný SIP); cache ho nepovažuje
    # za kompletně stažený
    data_delay_ms: int = 0
    timeframes: dict[str, str] = {}
    # Timeframy, které zdroj nemá nativně a skládají se z kratších:
    # kanonický timeframe -> základní timeframe (musí být v self.timeframes)
    aggregated: dict[str, str] = {}

    async def _aggregated_history(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Candle]:
        """Historie složeného timeframu: stáhne základní svíčky a sloučí je.

        Základní data se stahují od začátku období, do kterého spadá start_ms,
        do konce období s end_ms (nejvýš do současnosti), takže každá vrácená
        svíčka je složená ze všech svých částí a smí do cache. Svíčka, která
        začíná před start_ms, se nevrací (patří do předchozího úseku).
        """
        base_timeframe = self.aggregated[timeframe]
        fetch_start = period_fetch_start(start_ms, timeframe)
        fetch_end = min(period_start(end_ms, timeframe) + TIMEFRAME_MS[timeframe] - 1, utc_now_ms())
        base = await self.history(symbol, base_timeframe, fetch_start, max(fetch_end, start_ms))
        return [c for c in aggregate_candles(base, timeframe) if start_ms <= c.open_time <= end_ms]

    async def _aggregated_stream(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Živý stream složeného timeframu nad streamem základního timeframu.

        Rozpracovanou svíčku skládá z částí; když stream začne uprostřed
        období (nebo začne nové období a chybí jeho první části), doplní
        chybějící části z historie, aby open a objem odpovídaly skutečnosti.
        Stavové zprávy (výpadek / obnovení) předává beze změny.
        """
        base_timeframe = self.aggregated[timeframe]
        bucket: Optional[int] = None
        parts: dict[int, Candle] = {}
        async for item in self.stream(symbol, base_timeframe):
            if isinstance(item, StreamStatus):
                yield item
                continue
            item_bucket = period_start(item.open_time, timeframe)
            if bucket is not None and item_bucket < bucket:
                # Opožděná část už uzavřeného období – ignorujeme
                continue
            if bucket is None or item_bucket > bucket:
                bucket = item_bucket
                parts = {}
                fetch_start = period_fetch_start(item.open_time, timeframe)
                if item.open_time > fetch_start:
                    # Chybí začátek období → doplníme z historie základního timeframu
                    try:
                        seed = await self.history(symbol, base_timeframe, fetch_start, item.open_time - 1)
                    except Exception:
                        seed = []
                    parts.update({
                        c.open_time: c for c in seed
                        if c.open_time < item.open_time and period_start(c.open_time, timeframe) == bucket
                    })
            parts[item.open_time] = item
            yield aggregate_candles(list(parts.values()), timeframe)[0]

    def is_live_for(self, timeframe: str) -> bool:
        """Zda jsou živá data pro daný timeframe skutečně živá (štítek „živě“)."""
        return self.is_live

    def _poll_history(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Živá data pollingem REST historie: v intervalu stáhne poslední tři svíčky."""
        step_ms = TIMEFRAME_MS[timeframe]

        async def fetch_latest() -> list[Candle]:
            # Poslední tři svíčky stačí pro detekci nové/rozpracované svíčky
            now_ms = utc_now_ms()
            return await self.history(symbol, timeframe, now_ms - 3 * step_ms, now_ms)

        return poll_latest_candles(fetch_latest, poll_seconds_for(timeframe))

    async def available(self) -> bool:
        """Zda je zdroj připojený a smí se nabízet v hledání symbolu.

        Zdroje bez trvalého spojení (Binance, Yahoo, Alpaca přes REST) jsou
        dostupné vždy; zdroje se spojením (IBKR, cTrader) metodu přepisují.
        """
        return True

    @abstractmethod
    async def search(self, query: str, limit: int = 30) -> list[SymbolInfo]:
        """Vyhledá symboly podle dotazu (prázdný dotaz = nabídka na začátek)."""

    @abstractmethod
    async def history(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Candle]:
        """Vrátí svíčky pro symbol a timeframe v daném intervalu (UTC ms)."""

    def stream(
        self, symbol: str, timeframe: str
    ) -> AsyncIterator[StreamItem]:
        """Živý stream svíček a stavových zpráv; zdroje bez podpory streamu ho nemají."""
        raise NotImplementedError(tr("Zdroj {source} nepodporuje živá data.").format(source=self.id))

    async def close(self) -> None:
        """Uvolní síťové prostředky zdroje (volá se při ukončení aplikace)."""

    def exchange_timezone(self, symbol: str) -> str:
        """IANA časové pásmo burzy instrumentu (volba „Exchange“ u času grafu)."""
        return "UTC"

    def reload_config(self) -> None:
        """Znovu načte svou sekci config.yaml po uložení Settings (výchozí: změna až po restartu)."""

    def symbol_kind(self, symbol: str) -> str:
        """Druh instrumentu (viz SYMBOL_KINDS) pro indikátory; prázdný = neznámý."""
        return ""

    def currencies(self, symbol: str) -> tuple[Optional[str], str]:
        """Měny instrumentu pro převod P&L v replayi: (základní měna forexového páru, měna ceny).

        Základní měna je None u instrumentů, které nejsou forexový pár;
        výchozí implementace bere cenu v dolarech.
        """
        return None, "USD"

    def price_tick(self, symbol: str, price: float) -> Optional[float]:
        """Nejmenší změna ceny instrumentu pro indikátory; None = odhadne se z dat.

        Parametry:
            symbol: symbol zdroje.
            price: poslední cena (u forexu odliší JPY páry).
        """
        return None

    def has_price_spikes(self, symbol: str) -> bool:
        """Zda data instrumentu mohou mít chybné knoty (střed bid/ask, chybné
        obchody); True = fetch_history (a stream zdroje) je zastřihne (clip_spikes)."""
        return False

    def lacks_volume(self, symbol: str) -> bool:
        """Zda zdroj u instrumentu neposílá objem; True = fetch_history doplní
        objem ze zdroje objemu (cTrader), pokud je zapnutý."""
        return False

    def contract_size(self, symbol: str) -> Optional[float]:
        """Velikost kontraktu (hodnota bodu u futures) pro replay; None = výchozí podle druhu instrumentu."""
        return None

    def regular_session(self, symbol: str) -> Optional[tuple[str, str, str]]:
        """Hlavní obchodní seance pro filtr RTH: (pásmo, "HH:MM" od, "HH:MM" do).

        None = zdroj rozšířené hodiny neposílá nebo instrument žádné nemá
        (krypto, forex) – volba seance pak nemá vliv.
        """
        return None

    def has_overnight(self, symbol: str) -> bool:
        """Zda zdroj posílá i noční seanci burz (americké akcie) a umí overnight_history;
        False = data končí rozšířenými hodinami a seance 23 a 24 hours se nenabízejí."""
        return False

    async def overnight_history(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Candle]:
        """Svíčky nočního obchodování mimo burzy (20:00–4:00 New York) pro seanci 24 hours.

        Volá se jen u instrumentů s has_overnight a s timeframy nejvýš 1h.
        """
        return []

    def has_dividends(self, symbol: str) -> bool:
        """Zda instrument může vyplácet dividendy a zdroj umí ceny o ně upravit
        (dividend_closes); False = přepínač ADJ/TRD nemá vliv."""
        return False

    async def dividend_closes(self, symbol: str) -> list[tuple[str, float, float]]:
        """Denní závěry pro úpravu cen o dividendy: (den "RRRR-MM-DD", skutečný, upravený) vzestupně.

        Obě řady musí mít stejně zohledněné splity, aby se lišily jen o
        dividendy. Chyba zdroje se vyhazuje, prázdný seznam = zdroj symbol nemá.
        """
        return []

    async def describe(self, symbol: str) -> dict:
        """Název instrumentu a burza pro nadpis grafu: {"name", "exchange"}.

        Výchozí implementace vrací jen symbol a název zdroje; zdroje s
        metadaty (název firmy, burza) ji přepisují.
        """
        return {"name": symbol, "exchange": self.name}

    async def tickers(self, symbols: list[str]) -> dict[str, dict]:
        """Poslední cena a denní změna pro watchlist: {symbol: {"price", "change_pct"}}.

        Výchozí implementace nic nevrací (zdroj bez podpory cen watchlistu).
        """
        return {}
