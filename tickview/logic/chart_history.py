"""Historie svíček pro graf: kolik se jí načítá a filtr zvolené seance.

Stejně ji čte graf (ui/chart_pane.py) i přednačítání na pozadí (services/prefetch.py),
takže přednačtená data grafu při přepnutí stačí.
"""

from typing import Callable, Optional

from tickview.logic.cache import KlineCache, fetch_recent
from tickview.logic.sessions import filter_session
from tickview.providers.base import Candle, DataProvider

# Kolik svíček historie se načte pro jedno zobrazení (a uloží do cache)
DEFAULT_BARS = 600
# Kolik posledních svíček je vidět po načtení grafu
VISIBLE_BARS = 150
# Kolik oken historie se nejvýš stáhne, když první nemá dost svíček (víkend,
# noc u akcií, RTH před otevřením trhu); každé další je dvojnásobné a starší,
# pak se historie považuje za vyčerpanou
OLDER_LOAD_ATTEMPTS = 4


async def session_history(
    provider: DataProvider,
    cache: KlineCache,
    symbol: str,
    timeframe: str,
    end_ms: int,
    hours: Optional[tuple[str, str, str]],
    *,
    min_count: int,
    should_stop: Optional[Callable[[], bool]] = None,
    cache_only: bool = False,
) -> list[Candle]:
    """Svíčky končící v end_ms, odfiltrované na hodiny seance (viz fetch_recent); začne oknem DEFAULT_BARS.

    Parametry:
        provider, hours: zdroj svíček a hodiny seance (session_source).
        cache, symbol, timeframe: co a odkud se načítá.
        end_ms: konec intervalu (ms UTC, včetně).
        min_count: kolik svíček po filtru seance stačí.
        should_stop: přerušení (např. mezitím začalo jiné načtení grafu).
        cache_only: True = jen z cache, bez sítě (náhled grafu).
    """
    return await fetch_recent(
        provider, cache, symbol, timeframe, end_ms,
        min_count=min_count,
        window_bars=DEFAULT_BARS,
        attempts=OLDER_LOAD_ATTEMPTS,
        transform=lambda chunk: filter_session(chunk, timeframe, hours),
        should_stop=should_stop,
        cache_only=cache_only,
    )
