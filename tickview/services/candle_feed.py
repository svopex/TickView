"""Svíčky symbolu držené v paměti pro scanner: přepočet nečeká na síť ani na databázi.

Nová řada se naplní hned z databáze (load_cached), když v ní chybí nejvýš
rozpracovaná svíčka; jinak se historie stáhne na pozadí (fetch_recent). Dál ji
CandleFeed udržuje:

* zdroj s hromadným streamem (DataProvider.mass_stream – cTrader, Binance)
  posílá změny sám; po zavření svíčky se její hodnoty ověří v historii zdroje,
* ostatní zdroje se dotazují na konec historie jednou za REFRESH_S.

Dotazy na síť běží na pozadí a stahují jen konec řady od poslední ověřené
svíčky. Stejně (jednou za REFRESH_S) se kontroluje i stream, který mlčí –
zavřený trh, nebo spojení, které skončilo bez ohlášení.
"""

import asyncio
import logging
import time
from enum import Enum, auto
from typing import Optional

from tickview.i18n import tr
from tickview.logic.cache import KlineCache, cached_recent, fetch_history, fetch_recent
from tickview.providers.base import (
    MONTH_TIMEFRAMES,
    TIMEFRAME_MS,
    Candle,
    StreamStatus,
    is_closed,
    merge_candle,
    merge_candles,
    utc_now_ms,
)

logger = logging.getLogger(__name__)

# Jak často se stahuje konec historie u zdroje bez hromadného streamu a u mlčícího
# streamu (s); stejný odstup mají i další pokusy po chybě
REFRESH_S = 60.0
# Za jak dlouho po zavření svíčky se její hodnoty ze streamu ověří v historii (s) –
# zdroj ji do historie nemusí zapsat hned; stejně dlouho se po načtení z databáze
# čeká na rozpracovanou svíčku ze streamu
VERIFY_DELAY_S = 5.0


class FeedState(Enum):
    """Úplnost řady svíček v paměti."""

    # Databáze se ještě nezkusila (viz load_cached)
    NEW = auto()
    # V databázi řada úplná není, čeká se na stažení
    MISSING = auto()
    # Načtená z databáze, jen rozpracovaná svíčka zatím chybí
    PROVISIONAL = auto()
    COMPLETE = auto()


class CandleFeed:
    """Poslední svíčky jednoho symbolu a timeframu udržované v paměti.

    Atributy:
        candles: svíčky vzestupně včetně rozpracované (při změně se nahradí celý
            seznam, dřív předaný je proto bezpečný i pro jiné vlákno).
        version: zvýší se s každou změnou svíček (přepočet pozná, že není co počítat).
        needed: kolik svíček potřebuje výpočet.
        state: úplnost řady (FeedState).
        error: proč svíčky nejsou k dispozici nebo se neaktualizují ("" = v pořádku).

    Parametry:
        provider: zdroj dat.
        cache: úložiště svíček.
        symbol, timeframe: co se udržuje.
        slots: omezení souběžných stahování společné všem řadám služby.
    """

    def __init__(self, provider, cache: KlineCache, symbol: str, timeframe: str, slots: asyncio.Semaphore) -> None:
        self.provider = provider
        self.symbol = symbol
        self.timeframe = timeframe
        self.candles: list[Candle] = []
        self.version = 0
        self.needed = 0
        self.state = FeedState.NEW
        self.error = ""
        self._cache = cache
        self._slots = slots
        self._step_ms = TIMEFRAME_MS[timeframe]
        # Otevření poslední svíčky ověřené v historii zdroje (odtud se stahuje konec řady)
        self._verified_open = 0
        # Poslední svíčka ze streamu
        self._live: Optional[Candle] = None
        # Časy (time.time – po uspání počítače jsou data hned zastaralá): poslední
        # zpráva zdroje o stavu dat a naplánované stažení (ověření zavřené svíčky,
        # obnovení spojení, další pokus po chybě; None = rozhoduje stáří dat)
        self._checked_at = 0.0
        self._refresh_at: Optional[float] = None
        self._streaming = False
        self._stream_task: Optional[asyncio.Task] = None
        self._refresh_task: Optional[asyncio.Task] = None

    # ---------- stav ----------

    def require(self, needed: int) -> None:
        """Nastaví potřebnou délku historie; delší než dosud načtená se načte znovu."""
        if needed > self.needed:
            self.needed = needed
            self.state = FeedState.NEW
            self.error = ""
            self._refresh_at = None

    @property
    def loaded(self) -> bool:
        """Zda jsou v paměti všechny uzavřené svíčky."""
        return self.state in (FeedState.PROVISIONAL, FeedState.COMPLETE)

    @property
    def ready(self) -> bool:
        """Zda je řada úplná včetně rozpracované svíčky, nebo je známá chyba."""
        return bool(self.error) or self.state is FeedState.COMPLETE

    def snapshot(self) -> list[Candle]:
        """Svíčky pro výpočet; chybějící rozpracovanou zastoupí svíčka bez pohybu ceny.

        Uzavřené svíčky tak mají správný index hned po načtení z databáze a na
        rozpracované svíčce není žádný signál, dokud ji nepošle stream.
        """
        if self.state is not FeedState.PROVISIONAL:
            return self.candles
        last = self.candles[-1]
        return [*self.candles, Candle(last.open_time + self._step_ms, last.close, last.close, last.close, last.close, 0.0)]

    def is_fresh(self, max_age_s: float = REFRESH_S) -> bool:
        """Zda data odpovídají zdroji nejvýš před max_age_s.

        Připojený stream hlásí změny sám, jeho mlčení proto znamená beze změny
        (až do REFRESH_S, kdy se ověří stažením).
        """
        now = time.time()
        if self.state is not FeedState.COMPLETE or self.error:
            return False
        if self._refresh_at is not None and now >= self._refresh_at:
            return False
        limit = REFRESH_S if self._streaming else min(max_age_s, REFRESH_S)
        return now - self._checked_at < limit

    # ---------- načtení a stahování ----------

    def adopt_cached(self, candles: Optional[list[Candle]], now_ms: int) -> None:
        """Naplní řadu z databáze, když v ní chybí jen rozpracovaná svíčka; jinak ji nechá stáhnout.

        Měsíce nemají pevnou délku, chybějící svíčka se u nich nepozná – vždy se stahují.

        Parametry:
            candles: posledních needed uložených svíček vzestupně (cached_recent), None = v databázi nejsou.
            now_ms: aktuální čas (ms UTC).
        """
        # Mezitím mohlo doběhnout stahování
        if self.loaded:
            return
        self.state = FeedState.MISSING
        if not candles or self.timeframe in MONTH_TIMEFRAMES:
            return
        last_open = candles[-1].open_time
        if not self._step_ms <= now_ms - last_open < 2 * self._step_ms:
            return
        self.candles = candles
        self.version += 1
        self.state = FeedState.PROVISIONAL
        self._verified_open = last_open
        # Rozpracovanou svíčku pošle stream; bez něj (nebo když mlčí) se stáhne z historie
        self._refresh_at = time.time() + (VERIFY_DELAY_S if self.provider.mass_stream else 0.0)

    async def ensure(self, max_age_s: float) -> None:
        """Počká na data ne starší než max_age_s (před alertem)."""
        if self.is_fresh(max_age_s):
            return
        await self._start_refresh()
        # Běžící stahování mohlo být ještě na kratší historii (viz require)
        while not self.ready:
            await self._start_refresh()

    def refresh_in_background(self) -> None:
        """Spustí stream a stažení řady nebo jejího konce, pokud je na něj čas; výsledek použije další přepočet."""
        self._open_stream()
        # Naplánovaný termín má přednost před stářím dat (odstup po chybě, čekání na stream)
        due = time.time() >= self._refresh_at if self._refresh_at is not None else not self.is_fresh()
        if due:
            self._start_refresh()

    def _start_refresh(self) -> asyncio.Task:
        """Úloha stahování; souběžní zájemci sdílí jednu."""
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(self._refresh())
        return self._refresh_task

    async def _refresh(self) -> None:
        """Stáhne celou historii (poprvé), nebo jen konec řady; chybu uloží do self.error."""
        if self.provider.mass_stream:
            # Zdroj unese desítky symbolů naráz a dotazy si řadí sám ve svém omezovači
            await self._fetch()
            return
        async with self._slots:
            await self._fetch()

    async def _fetch(self) -> None:
        """Tělo _refresh: stažení a sloučení se svíčkami v paměti a ze streamu."""
        self._refresh_at = None
        # Stream běží už během stahování, aby mezi historií a streamem nevznikla mezera
        self._open_stream()
        # Stream mlčel: změna nalezená ve stažených datech znamená, že je mrtvý
        silent = self._streaming and time.time() - self._checked_at >= REFRESH_S
        live_before, needed, only_tail = self._live, self.needed, self.loaded
        now_ms = utc_now_ms()
        try:
            if only_tail:
                fetched = await fetch_history(self.provider, self._cache, self.symbol, self.timeframe,
                                              self._verified_open or self.candles[0].open_time, now_ms)
                # Svíčky ze streamu, které historie zdroje ještě nemá, zůstanou
                candles = merge_candles(self.candles, fetched)
            else:
                candles = fetched = await fetch_recent(self.provider, self._cache, self.symbol, self.timeframe,
                                                       now_ms, min_count=needed, window_bars=needed)
                if not candles:
                    raise LookupError(tr("Žádná data."))
        except Exception as exc:
            logger.warning("Svíčky %s:%s %s nelze stáhnout: %s", self.provider.id, self.symbol, self.timeframe, exc)
            # Úplnou řadu dál udržuje živý stream – chybí jen ověření, řádek zůstává
            if self.state is not FeedState.COMPLETE or not self._streaming or silent:
                self.error = str(exc) or type(exc).__name__
            self._refresh_at = time.time() + REFRESH_S
            return
        self.error = ""
        self._checked_at = time.time()
        closed = [candle.open_time for candle in fetched if is_closed(candle, self._step_ms, now_ms)]
        if closed:
            self._verified_open = closed[-1]
        # Svíčka ze streamu přijatá během stahování je novější než stažená
        live = self._live
        if live and (live is not live_before or live.open_time > candles[-1].open_time):
            merge_candle(candles, live)
        candles = candles[-max(self.needed, 1):]
        if candles != self.candles or self.state is FeedState.PROVISIONAL:
            self.candles = candles
            self.version += 1
            if silent:
                self._restart_stream()
        if not only_tail:
            # Mezitím mohl přibýt výpočet s delší historií – načte se znovu
            self.state = FeedState.COMPLETE if needed == self.needed else FeedState.MISSING
        elif self.state is FeedState.PROVISIONAL:
            self.state = FeedState.COMPLETE

    # ---------- stream ----------

    def _open_stream(self) -> None:
        """Otevře stream zdroje s hromadným streamem (jednou)."""
        if self.provider.mass_stream and self._stream_task is None:
            self._stream_task = asyncio.create_task(self._consume_stream())

    async def _consume_stream(self, previous: Optional[asyncio.Task] = None) -> None:
        """Promítá živé svíčky do řady; ukončený stream po odstupu otevře znovu.

        Parametry:
            previous: rušený předchozí stream – nejdřív musí doběhnout jeho
                odhlášení, jinak by zrušilo i nový odběr.
        """
        if previous is not None:
            await asyncio.gather(previous, return_exceptions=True)
        reported = ""
        while True:
            try:
                async for item in self.provider.stream(self.symbol, self.timeframe):
                    if isinstance(item, StreamStatus):
                        # Po výpadku mohou chybět svíčky – po obnovení se konec řady
                        # stáhne hned, bez odstupu po chybě
                        self._streaming = False
                        if item.connected:
                            self._refresh_at = time.time()
                    else:
                        self._apply_live(item)
            except Exception as exc:
                # Stejná chyba se při opakování nezapisuje znovu
                if str(exc) != reported:
                    reported = str(exc)
                    logger.warning("Stream %s:%s %s selhal: %s", self.provider.id, self.symbol, self.timeframe, exc)
            self._streaming = False
            await asyncio.sleep(REFRESH_S)

    def _apply_live(self, candle: Candle) -> None:
        """Zařadí svíčku ze streamu; nová svíčka naplánuje ověření té právě zavřené."""
        self._live = candle
        self._streaming = True
        self._checked_at = time.time()
        # Před načtením historie (nebo po její chybě) není řada, do které by svíčka patřila
        if not self.loaded or self.error:
            return
        last = self.candles[-1]
        gap = candle.open_time > last.open_time + self._step_ms
        if self.state is FeedState.PROVISIONAL:
            if candle.open_time <= last.open_time:
                # Zavřený trh posílá naposledy uzavřenou svíčku, rozpracovaná není
                return
            self._refresh_at = None
            if gap:
                # Mezitím se zavřela další svíčka – řada se stáhne celá
                self.state = FeedState.MISSING
                return
            # Chyběla jen tahle svíčka
            self.state = FeedState.COMPLETE
        elif candle.open_time > last.open_time:
            # Mezera v řadě (výpadek, víkend) se ověří hned, jinak až zdroj zavřenou svíčku zapíše
            verify_at = self._checked_at + (0.0 if gap else VERIFY_DELAY_S)
            self._refresh_at = verify_at if self._refresh_at is None else min(self._refresh_at, verify_at)
        if candle == last or candle.open_time < last.open_time or candle.open_time <= self._verified_open:
            return
        # Nový seznam: výpočet ve vlákně může číst předchozí
        candles = list(self.candles)
        merge_candle(candles, candle)
        self.candles = candles[-max(self.needed, 1):]
        self.version += 1

    def _restart_stream(self) -> None:
        # Mrtvý stream (např. po změně údajů zdroje v Settings) nahradí nový
        self._streaming = False
        previous = self._stream_task
        if previous is not None:
            previous.cancel()
        self._stream_task = asyncio.create_task(self._consume_stream(previous))

    def close(self) -> None:
        """Zruší stream i stahování (symbol už žádná úloha nepotřebuje, konec aplikace).

        Na odhlášení odběru u zdroje se nečeká – doběhne v rušené úloze.
        """
        for task in (self._stream_task, self._refresh_task):
            if task is not None:
                task.cancel()
        self._stream_task = self._refresh_task = None


async def load_cached(cache: KlineCache, feeds: list[CandleFeed]) -> None:
    """Nové řady naplní z databáze jedním čtením (viz CandleFeed.adopt_cached)."""
    new = [feed for feed in feeds if feed.state is FeedState.NEW]
    stored = await cached_recent(cache, [(feed.provider, feed.symbol, feed.timeframe, feed.needed) for feed in new])
    now_ms = utc_now_ms()
    for feed, candles in zip(new, stored):
        feed.adopt_cached(candles, now_ms)
