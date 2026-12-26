"""Ceny watchlistu: poslední známé hodnoty hned, nové ze zdrojů na pozadí.

Ceny jsou společné všem stránkám a ukládají se do databáze, takže je watchlist
ukáže i hned po startu a při výpadku zdroje (zastaralé označí stránka).
"""

import json
import logging
import math
import time
from typing import Optional

from tickview.logic.cache import KlineCache
from tickview.providers.base import DataProvider, background_requests, utc_now_ms

log = logging.getLogger(__name__)

# Klíč nastavení s posledními cenami: {"zdroj:symbol": {"price", "change_pct", "at"}}
QUOTES_KEY = "watchlist_quotes"
# Jak často nejvýš se ceny zapisují do databáze (sekundy)
SAVE_INTERVAL_S = 60.0
# Od jakého stáří je cena zastaralá (zdroj ji mezitím nepotvrdil)
STALE_AFTER_MS = 5 * 60_000


def load_quotes(raw: Optional[str]) -> dict[str, dict]:
    """Ceny z uloženého JSON; poškozené položky se vynechají."""
    try:
        stored = json.loads(raw or "{}")
    except ValueError:
        return {}
    if not isinstance(stored, dict):
        return {}
    result = {}
    for key, quote in stored.items():
        try:
            price, change_pct, at = float(quote["price"]), float(quote["change_pct"]), int(quote["at"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(price) and math.isfinite(change_pct):
            result[key] = {"price": price, "change_pct": change_pct, "at": at}
    return result


def is_stale(quote: dict, now_ms: int) -> bool:
    """True, když zdroj cenu delší dobu nepotvrdil."""
    return now_ms - quote["at"] > STALE_AFTER_MS


class QuoteBoard:
    """Poslední známé ceny symbolů watchlistů.

    Atributy:
        quotes: {"zdroj:symbol": {"price", "change_pct", "at" (ms UTC potvrzení zdrojem)}}.

    Parametry:
        cache: databáze, do které se ceny ukládají.
    """

    def __init__(self, cache: KlineCache) -> None:
        self.quotes: dict[str, dict] = {}
        self._cache = cache
        self._running: set[str] = set()
        self._saved_at = 0.0

    async def load(self) -> None:
        """Načte ceny uložené při minulém běhu aplikace."""
        self.quotes = load_quotes(await self._cache.get_setting(QUOTES_KEY))

    async def refresh(self, provider: DataProvider, symbols: list[str]) -> None:
        """Stáhne ceny symbolů zdroje; běžící stahování téhož zdroje se nezdvojuje. Chybu zdroje vyhodí."""
        if provider.id in self._running:
            return
        self._running.add(provider.id)
        try:
            # Ceny na pozadí ustoupí dotazům grafu (společný omezovač dotazů zdroje)
            with background_requests():
                tickers = await provider.tickers(symbols)
        finally:
            self._running.discard(provider.id)
        now_ms = utc_now_ms()
        for symbol, quote in tickers.items():
            self.quotes[f"{provider.id}:{symbol}"] = {**quote, "at": now_ms}
        if tickers and time.monotonic() - self._saved_at >= SAVE_INTERVAL_S:
            self._saved_at = time.monotonic()
            await self.save()

    async def save(self) -> None:
        """Uloží ceny do databáze."""
        await self._cache.set_setting(QUOTES_KEY, json.dumps(self.quotes))
