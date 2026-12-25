"""Kroky úpravy cen o dividendy (ADJ) pro grafy: databáze, jinak zdroj symbolu.

Zdroj se ptá jednou za DIVIDENDS_TTL_MS na symbol; více grafů se stejným
symbolem sdílí jedno stažení a po chybě se to chvíli nezkouší znovu. Výpočet
kroků a úprava svíček: logic/dividends.py.
"""

import asyncio
import time
from typing import Optional

from tickview.i18n import tr
from tickview.logic.cache import KlineCache
from tickview.logic.dividends import DividendSteps, dividend_steps
from tickview.providers.base import DataProvider, utc_day, utc_now_ms

# Jak dlouho platí stažené kroky: ex-datum se v datech zdroje objeví až během
# dne, proto se kontroluje několikrát denně
DIVIDENDS_TTL_MS = 6 * 3_600_000
# Nejdelší čekání na zdroj (TWS vyřizuje dotazy více grafů postupně)
FETCH_TIMEOUT_S = 90.0
# Jak dlouho po chybě se zdroj znovu nezkouší (přepínání timeframů by na něj pokaždé čekalo)
FAILURE_RETRY_S = 120.0

# Probíhající stahování a poslední chyby: (zdroj, symbol) -> úloha / (monotonic čas, zpráva)
_loading: dict[tuple[str, str], asyncio.Task] = {}
_failures: dict[tuple[str, str], tuple[float, str]] = {}


async def stored_steps(
    cache: KlineCache, provider: DataProvider, symbol: str
) -> tuple[Optional[DividendSteps], bool]:
    """Uložené kroky úpravy bez sítě: (kroky, zda ještě platí); (None, False) = zatím nestažené."""
    stored = await cache.load_dividend_steps(provider.id, symbol)
    if stored is None:
        return None, False
    fetched_at, steps = stored
    return steps, utc_now_ms() - fetched_at < DIVIDENDS_TTL_MS


async def download_steps(cache: KlineCache, provider: DataProvider, symbol: str) -> DividendSteps:
    """Stáhne kroky úpravy ze zdroje a uloží je; chybu zdroje vyhodí jako RuntimeError."""
    key = (provider.id, symbol)
    failed_at, message = _failures.get(key, (None, ""))
    if failed_at is not None and time.monotonic() - failed_at < FAILURE_RETRY_S:
        raise RuntimeError(message)
    task = _loading.get(key)
    if task is None:
        task = _loading[key] = asyncio.create_task(_download(cache, provider, symbol))
        task.add_done_callback(lambda _task: _loading.pop(key, None))
    # shield: zrušené načtení jednoho grafu nesmí zrušit stahování pro ostatní
    return await asyncio.shield(task)


async def _download(cache: KlineCache, provider: DataProvider, symbol: str) -> DividendSteps:
    # Denní závěry → kroky → databáze (i prázdné = bez dividend)
    key = (provider.id, symbol)
    try:
        closes = await asyncio.wait_for(provider.dividend_closes(symbol), FETCH_TIMEOUT_S)
        # Závěr dnešního dne ještě není konečný: řady stažené po sobě by se lišily i bez dividendy
        today = utc_day(utc_now_ms())
        closes = [item for item in closes if item[0] < today]
        if not closes:
            raise LookupError(tr("zdroj pro symbol denní ceny nemá"))
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        _failures[key] = (time.monotonic(), message)
        raise RuntimeError(message) from exc
    _failures.pop(key, None)
    steps = await asyncio.to_thread(dividend_steps, closes)
    await cache.save_dividend_steps(provider.id, symbol, utc_now_ms(), steps)
    return steps
