"""Datový zdroj Binance (spot): veřejné REST API bez klíče, živá data websocketem."""

import asyncio
import json
import time as time_module
from typing import Any, AsyncIterator, Optional

import httpx
import websockets

from tickview.i18n import tr
from tickview.providers.base import (
    Candle,
    DataProvider,
    FailureLatch,
    RateLimiter,
    StreamItem,
    SymbolInfo,
)

REST_BASE_URL = "https://api.binance.com"
WS_BASE_URL = "wss://stream.binance.com:9443/ws"
# Seznam symbolů se nemění často; stačí ho načítat jednou za den
EXCHANGE_INFO_TTL_S = 24 * 3600
# Maximální počet svíček na jeden REST dotaz (limit Binance)
KLINES_PAGE_LIMIT = 1000
# Pojistka proti nekonečnému stahování při velkých mezerách v datech
MAX_KLINES_PAGES = 100
# Horní mez čekání mezi pokusy o znovupřipojení websocketu
WS_MAX_BACKOFF_S = 30.0


# Kotované měny Binance pro odhad měny páru, než se načte seznam párů
# (delší přípony první – FDUSD před USD)
QUOTE_SUFFIXES = ("FDUSD", "USDT", "USDC", "BUSD", "TUSD", "EUR", "TRY", "BRL", "BTC", "ETH", "BNB", "USD")

class BinanceProvider(DataProvider):
    """Kryptoburza Binance – historie přes veřejné REST, živá data přes websocket."""

    id = "binance"
    name = "Binance"
    supports_stream = True
    # Websocket = skutečně živá data (štítek „živě“)
    is_live = True
    mass_stream = True

    def __init__(self) -> None:
        # Mapování kanonických timeframeů na intervaly Binance; timeframy, které
        # Binance nemá (hodnota None), se skládají z kratších svíček (self.aggregated)
        self.timeframes = {
            "1s": "1s",
            "5s": None,
            "10s": None,
            "15s": None,
            "30s": None,
            "45s": None,
            "1m": "1m",
            "2m": None,
            "3m": "3m",
            "5m": "5m",
            "10m": None,
            "15m": "15m",
            "30m": "30m",
            "45m": None,
            "1h": "1h",
            "2h": "2h",
            "3h": None,
            "4h": "4h",
            "1D": "1d",
            "1W": "1w",
            "1M": "1M",
            "3M": None,
            "6M": None,
            "12M": None,
        }
        self.aggregated = {
            "5s": "1s", "10s": "1s", "15s": "1s", "30s": "1s", "45s": "1s",
            "2m": "1m", "10m": "5m", "45m": "15m", "3h": "1h",
            "3M": "1M", "6M": "1M", "12M": "1M",
        }
        self._client: Optional[httpx.AsyncClient] = None
        self._limiter = RateLimiter(min_interval=0.15)
        self._symbols: list[SymbolInfo] = []
        self._symbols_loaded_at = 0.0
        self._pairs: dict[str, tuple] = {}

    async def _get_client(self) -> httpx.AsyncClient:
        # Lazy klient – vytvoří se až u prvního dotazu v běžící smyčce
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=REST_BASE_URL, timeout=15.0)
        return self._client

    async def close(self) -> None:
        """Zavře HTTP klienta (při ukončení aplikace)."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(self, method: str, path: str, params: dict[str, Any] | None = None) -> Any:
        """REST dotaz s omezovačem, backoffem po 429 a opakováním při 5xx."""
        client = await self._get_client()
        server_errors = 0
        while True:
            await self._limiter.acquire()
            response = await client.request(method, path, params=params)
            if response.status_code == 429:
                # Příliš mnoho dotazů: exponenciální čekání (respektujeme Retry-After) a opakujeme
                retry_after = response.headers.get("Retry-After")
                self._limiter.penalize(float(retry_after) if retry_after else None)
                continue
            if response.status_code >= 500:
                # Dočasná chyba serveru: pár opakování s rostoucím čekáním
                server_errors += 1
                if server_errors > 3:
                    response.raise_for_status()
                self._limiter.penalize()
                continue
            response.raise_for_status()
            self._limiter.clear_backoff()
            return response.json()

    async def _ensure_symbols(self) -> None:
        # Načte seznam aktivních spot symbolů; ukládá se v paměti na 24 h
        now = time_module.monotonic()
        if self._symbols and now - self._symbols_loaded_at < EXCHANGE_INFO_TTL_S:
            return
        data = await self._request("GET", "/api/v3/exchangeInfo")
        # Základní a kótovaná měna páru pro nadpis grafu ("BTC / USDT")
        self._pairs = {s["symbol"]: (s.get("baseAsset"), s.get("quoteAsset")) for s in data["symbols"]}
        # Jen aktivní symboly; burza neposkytuje hezké názvy, stačí base/quote
        self._symbols = [
            SymbolInfo(
                provider_id=self.id,
                symbol=s["symbol"],
                label=s["symbol"],
                description=f"{s.get('baseAsset')} / {s.get('quoteAsset')}",
                kind="crypto",
                exchange=self.name,
            )
            for s in data["symbols"]
            if s.get("status") == "TRADING"
        ]
        self._symbols.sort(key=lambda si: si.symbol)
        self._symbols_loaded_at = now

    def symbol_kind(self, symbol: str) -> str:
        """Binance obchoduje jen kryptoměny."""
        return "crypto"

    def currencies(self, symbol: str) -> tuple[Optional[str], str]:
        """Kotovaná měna páru (BTCUSDT → USDT); krypto pár se jako forex nepřevádí (základ None)."""
        pair = self._pairs.get(symbol)
        if pair and pair[1]:
            return None, pair[1]
        # Páry ještě nejsou načtené – kotovanou měnu odhadneme podle známých přípon
        for quote in QUOTE_SUFFIXES:
            if symbol.endswith(quote) and len(symbol) > len(quote):
                return None, quote
        return None, "USDT"

    async def describe(self, symbol: str) -> dict:
        """Nadpis grafu: pár jako "BTC / USDT" na burze Binance."""
        await self._ensure_symbols()
        base, quote = self._pairs.get(symbol) or (None, None)
        name = f"{base} / {quote}" if base and quote else symbol
        return {"name": name, "exchange": self.name}

    async def search(self, query: str, limit: int = 30) -> list[SymbolInfo]:
        """Vyhledá páry podle dotazu; hledá prefix i výskyt uvnitř symbolu."""
        await self._ensure_symbols()
        q = query.strip().upper()
        if not q:
            # Prázdný dotaz: pár oblíbených párů pro rychlý start
            popular = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"]
            available = {si.symbol: si for si in self._symbols}
            return [available[p] for p in popular if p in available]
        # Symboly začínající dotazem mají přednost před ostatními výskyty;
        # v rámci skupiny dáváme dopředu páry na USDT (nejčastější volba)
        def rank(symbol_info: SymbolInfo) -> tuple[int, str]:
            return (0 if symbol_info.symbol.endswith("USDT") else 1, symbol_info.symbol)

        prefix = sorted((si for si in self._symbols if si.symbol.startswith(q)), key=rank)
        contains = sorted(
            (si for si in self._symbols if q in si.symbol and not si.symbol.startswith(q)), key=rank
        )
        return (prefix + contains)[:limit]

    async def history(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Candle]:
        """Stáhne svíčky po stránkách (max 1000 na dotaz) přes veřejný REST."""
        if timeframe in self.aggregated:
            return await self._aggregated_history(symbol, timeframe, start_ms, end_ms)
        interval = self.timeframes[timeframe]
        candles: list[Candle] = []
        cursor = start_ms
        pages = 0
        while cursor <= end_ms:
            pages += 1
            if pages > MAX_KLINES_PAGES:
                # Pojistka: příliš velký rozsah ukončíme a vrátíme, co se stáhlo
                break
            data = await self._request(
                "GET",
                "/api/v3/klines",
                params={
                    "symbol": symbol,
                    "interval": interval,
                    "startTime": cursor,
                    "endTime": end_ms,
                    "limit": KLINES_PAGE_LIMIT,
                },
            )
            if not data:
                break
            for row in data:
                candles.append(
                    Candle(
                        open_time=int(row[0]),
                        open=float(row[1]),
                        high=float(row[2]),
                        low=float(row[3]),
                        close=float(row[4]),
                        volume=float(row[5]),
                    )
                )
            # API vrátilo méně než limit → v intervalu už další data nejsou
            if len(data) < KLINES_PAGE_LIMIT:
                break
            # Další stránka od následující milisekundy (měsíce nemají pevnou délku)
            cursor = int(data[-1][0]) + 1
        return candles

    async def tickers(self, symbols: list[str]) -> dict[str, dict]:
        """Vrátí poslední cenu a denní změnu (%) pro seznam symbolů (1 REST dotaz)."""
        if not symbols:
            return {}
        # Binance vyžaduje JSON pole bez mezer (např. ["BTCUSDT","ETHUSDT"])
        data = await self._request(
            "GET",
            "/api/v3/ticker/24hr",
            params={"symbols": json.dumps(symbols, separators=(",", ":"))},
        )
        return {
            row["symbol"]: {
                "price": float(row["lastPrice"]),
                "change_pct": float(row["priceChangePercent"]),
            }
            for row in data
        }

    def stream(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Živé svíčky přes websocket; složené timeframy (2m, 10m, 3M…) se skládají
        z websocketu základního timeframu."""
        if timeframe in self.aggregated:
            return self._aggregated_stream(symbol, timeframe)
        return self._kline_stream(symbol, timeframe)

    async def _kline_stream(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Živé svíčky přes websocket kline stream s automatickým znovupřipojením.

        Po výpadku spojení pošle StreamStatus(connected=False), čeká exponenciálně
        (1→30 s) a napojuje se znovu; po obnovení pošle StreamStatus(connected=True).
        Generátor běží, dokud ho konzument nezruší (CancelledError).
        """
        interval = self.timeframes[timeframe]
        url = f"{WS_BASE_URL}/{symbol.lower()}@kline_{interval}"
        backoff = 1.0
        latch = FailureLatch()
        while True:
            try:
                async with websockets.connect(url) as ws:
                    backoff = 1.0
                    if status := latch.ok(tr("websocket Binance znovu připojen")):
                        yield status
                    async for raw in ws:
                        message = json.loads(raw)
                        # Zajímají nás jen kline eventy; ostatní zprávy ignorujeme
                        if message.get("e") != "kline":
                            continue
                        k = message["k"]
                        yield Candle(
                            open_time=int(k["t"]),
                            open=float(k["o"]),
                            high=float(k["h"]),
                            low=float(k["l"]),
                            close=float(k["c"]),
                            volume=float(k["v"]),
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Výpadek spojení: ohlásíme (jednou), exponenciálně čekáme a připojíme znovu
                if status := latch.fail(tr("websocket Binance odpojen: {error}").format(error=exc)):
                    yield status
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, WS_MAX_BACKOFF_S)
            else:
                # Čisté uzavření spojení serverem: krátká pauza a znovu
                await asyncio.sleep(0.5)
