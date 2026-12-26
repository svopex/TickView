"""Zdroj pro seanci „24 hours“: data burz doplněná o noční obchodování mimo burzy.

Americké burzy obchodují od 6. 12. 2026 od 21:00 do 20:00 newyorského času (23 hodin);
zbylou hodinu (a u starší historie celou noc 20:00–4:00) pokrývají alternativní
trhy, které zdroj posílá zvlášť (DataProvider.overnight_history). Svíčky burz a noci
mají v cache každé svou řadu a slučují se až při čtení (logic/cache.py: fetch_history),
takže ostatní seance dál pracují jen s daty burz.
"""

import asyncio
import logging
from datetime import datetime, time
from typing import AsyncIterator, Awaitable, Callable
from zoneinfo import ZoneInfo

from tickview.providers.base import (
    TIMEFRAME_MS,
    US_EXTENDED_SESSION,
    Candle,
    DataProvider,
    StreamItem,
    SymbolInfo,
    aggregate_candles,
    merge_candles,
    period_start,
    poll_latest_candles,
    utc_now_ms,
)

log = logging.getLogger(__name__)

_NEW_YORK = ZoneInfo(US_EXTENDED_SESSION[0])
# Noc vyplňuje čas mimo rozšířené hodiny; od EXCHANGE_OPEN_HOUR už obchodují i burzy
NIGHT_END_HOUR, NIGHT_START_HOUR = (time.fromisoformat(text).hour for text in US_EXTENDED_SESSION[1:])
EXCHANGE_OPEN_HOUR = 21
# Timeframy, jejichž svíčky přesahují hranice noci (celé hodiny): skládají se z kratších,
# aby se části z burz a z noci sloučily ve správném pořadí
_CROSSING_TIMEFRAMES = {"45m": "15m", "2h": "1h", "3h": "1h", "4h": "1h"}
# Interval dotazování nočních svíček (sekundy) – šetrný k limitu historických dotazů TWS
NIGHT_POLL_SECONDS = 60.0

# Načtení svíček jednoho zdroje: (zdroj, symbol, timeframe, od, do)
CandleLoader = Callable[[DataProvider, str, str, int, int], Awaitable[list[Candle]]]


def is_overnight(time_ms: int) -> bool:
    """True, když čas (UTC ms) patří do noci před obchodním dnem: neděle až čtvrtek 20:00 – 4:00 New York.

    Víkendové obchodování (IBKR ho posílá také) do seance nepatří.
    """
    local = datetime.fromtimestamp(time_ms / 1000, tz=_NEW_YORK)
    if local.hour >= NIGHT_START_HOUR:
        # Večer pátku a soboty žádný obchodní den nezačíná
        return local.weekday() not in (4, 5)
    return local.hour < NIGHT_END_HOUR and local.weekday() < 5


def is_exchange_pause(time_ms: int) -> bool:
    """True v noční hodině, kdy burzy stojí a obchoduje se jen mimo ně (20:00–21:00 New York)."""
    hour = datetime.fromtimestamp(time_ms / 1000, tz=_NEW_YORK).hour
    return NIGHT_START_HOUR <= hour < EXCHANGE_OPEN_HOUR and is_overnight(time_ms)


async def _load_direct(source: DataProvider, symbol: str, timeframe: str, start_ms: int, end_ms: int) -> list[Candle]:
    """CandleLoader bez cache – rovnou ze zdroje."""
    return await source.history(symbol, timeframe, start_ms, end_ms)


class _DerivedProvider(DataProvider):
    """Společný základ zdrojů odvozených od jiného zdroje: jen svíčky, vlastnosti instrumentu zná původní.

    Parametry:
        main: původní zdroj.
        suffix: přípona id (vlastní řada svíček v cache).
    """

    def __init__(self, main: DataProvider, suffix: str) -> None:
        self.main = main
        self.id = f"{main.id}-{suffix}"
        self.name = main.name
        self.timeframes = main.timeframes

    @property
    def data_delay_ms(self) -> int:
        """Zpoždění původního zdroje (u Alpaca se zjistí až prvním dotazem)."""
        return self.main.data_delay_ms

    def has_price_spikes(self, symbol: str) -> bool:
        """Chybné knoty jako u původního zdroje."""
        return self.main.has_price_spikes(symbol)

    async def search(self, query: str, limit: int = 30) -> list[SymbolInfo]:
        """Vyhledávání původního zdroje."""
        return await self.main.search(query, limit)


class NightProvider(_DerivedProvider):
    """Jen noční svíčky mimo burzy (overnight_history původního zdroje bez víkendů)."""

    def __init__(self, main: DataProvider) -> None:
        super().__init__(main, "night")

    async def history(self, symbol: str, timeframe: str, start_ms: int, end_ms: int) -> list[Candle]:
        """Noční svíčky intervalu; interval bez noci se zdroje neptá."""
        # Noc trvá osm hodin, krok po hodině ji tedy nemůže přeskočit
        moments = range(start_ms, end_ms, TIMEFRAME_MS["1h"])
        if not is_overnight(end_ms) and not any(is_overnight(moment) for moment in moments):
            return []
        candles = await self.main.overnight_history(symbol, timeframe, start_ms, end_ms)
        return [candle for candle in candles if is_overnight(candle.open_time)]


class AllHoursProvider(_DerivedProvider):
    """Svíčky burz doplněné o noční obchodování mimo burzy (historie a živá data).

    Parametry:
        main: zdroj s daty burz a metodou overnight_history.
    """

    def __init__(self, main: DataProvider) -> None:
        super().__init__(main, "24h")
        self.night = NightProvider(main)
        self.supports_stream = main.supports_stream
        self.aggregated = {**main.aggregated, **_CROSSING_TIMEFRAMES}

    def is_live_for(self, timeframe: str) -> bool:
        """Živost dat určuje původní zdroj."""
        return self.main.is_live_for(timeframe)

    async def history(self, symbol: str, timeframe: str, start_ms: int, end_ms: int) -> list[Candle]:
        """Sloučené svíčky přímo ze zdrojů, bez cache."""
        return await self.merged_history(_load_direct, symbol, timeframe, start_ms, end_ms)

    async def merged_history(
        self, load: CandleLoader, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Candle]:
        """Svíčky burz s doplněnou nocí; denní a delší svíčky seance nemění.

        Parametry:
            load: jak načíst svíčky jednotlivých zdrojů (přes cache nebo přímo).
            symbol, timeframe, start_ms, end_ms: jako history.
        """
        step_ms = TIMEFRAME_MS[timeframe]
        if step_ms >= TIMEFRAME_MS["1D"]:
            return await load(self.main, symbol, timeframe, start_ms, end_ms)
        base = self.aggregated.get(timeframe, timeframe)
        first, last = start_ms, end_ms
        if base != timeframe:
            # Složená svíčka potřebuje všechny své části, načítají se tedy celá období
            first = period_start(start_ms, timeframe)
            last = max(end_ms, min(period_start(end_ms, timeframe) + step_ms - 1, utc_now_ms()))

        async def load_night() -> list[Candle]:
            # Nedostupná noc nesmí shodit graf se svíčkami burz; doplní ji další načtení
            try:
                return await load(self.night, symbol, base, first, last)
            except TimeoutError as exc:
                log.warning("Noční svíčky %s %s: %s", symbol, base, exc)
                return []

        exchange, night = await asyncio.gather(load(self.main, symbol, base, first, last), load_night())
        # Svíčka burz má přednost: konsolidovaná data už obchody mimo burzy obsahují
        candles = merge_candles(night, exchange)
        if base != timeframe:
            candles = aggregate_candles(candles, timeframe)
        return [candle for candle in candles if start_ms <= candle.open_time <= end_ms]

    def stream(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Živý stream burz, v jejich noční přestávce doplněný dotazováním nočních svíček."""
        if TIMEFRAME_MS[timeframe] >= TIMEFRAME_MS["1D"]:
            return self.main.stream(symbol, timeframe)
        if timeframe in self.aggregated:
            return self._aggregated_stream(symbol, timeframe)
        return self._merged_stream(symbol, timeframe)

    async def _merged_stream(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Sloučí stream burz a nočních svíček do jednoho; svíčky jdou vzestupně podle času."""
        queue: asyncio.Queue[StreamItem | Exception] = asyncio.Queue()

        async def pump(source: AsyncIterator[StreamItem]) -> None:
            # Chyba zdroje se předá konzumentovi, jinak by na další svíčku čekal navždy
            try:
                async for item in source:
                    queue.put_nowait(item)
            except Exception as exc:
                queue.put_nowait(exc)

        sources = (self.main.stream(symbol, timeframe), self._night_updates(symbol, timeframe))
        tasks = [asyncio.create_task(pump(source)) for source in sources]
        last_open = 0
        try:
            while True:
                item = await queue.get()
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, Candle):
                    # Opožděná noční svíčka po otevření burz – doplní ji příští načtení historie
                    if item.open_time < last_open:
                        continue
                    last_open = item.open_time
                yield item
        finally:
            for task in tasks:
                task.cancel()
            # Odhlášení odběru u zdroje musí doběhnout, než se graf přihlásí znovu
            await asyncio.gather(*tasks, return_exceptions=True)

    def _night_updates(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Poslední noční svíčky pollingem, jen během noční přestávky burz."""
        span_ms = 3 * TIMEFRAME_MS[timeframe]

        async def fetch_latest() -> list[Candle]:
            # Zpožděný zdroj vrací přestávku burz až o data_delay_ms později
            available_ms = utc_now_ms() - self.data_delay_ms
            if not is_exchange_pause(available_ms):
                return []
            return await self.night.history(symbol, timeframe, available_ms - span_ms, available_ms)

        return poll_latest_candles(fetch_latest, NIGHT_POLL_SECONDS)
