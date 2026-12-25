"""Datový zdroj Alpaca (americké akcie/ETF): REST data API + websocket IEX.

Historie se stahuje z konsolidovaného feedu SIP (všechny burzy USA). Bezplatný
účet (Basic) smí SIP jen se zpožděním 15 min, poslední minuty proto doplní IEX.

Zdroj je volitelný: aktivuje se jen když jsou v config.yaml (sekce "alpaca")
uložené klíče (api_key + secret). Aplikace je read-only, obchodní API
(paper-api) se používá jen pro seznam instrumentů.
"""

import asyncio
import json
import time as time_module
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Optional

import httpx
import websockets

from tickview.config import load_config
from tickview.i18n import tr
from tickview.providers.base import (
    TIMEFRAME_MS,
    US_EQUITY_SESSION,
    Candle,
    DataProvider,
    FailureLatch,
    RateLimiter,
    StreamItem,
    SymbolInfo,
    pair_closes,
    poll_latest_candles,
    poll_seconds_for,
    utc_now_ms,
)

# Výchozí Trading API endpoint (papírový účet)
DEFAULT_ENDPOINT = "https://paper-api.alpaca.markets/v2"
DATA_BASE_URL = "https://data.alpaca.markets"
WS_BASE_URL = "wss://stream.data.alpaca.markets/v2/iex"
# Seznam instrumentů se mění zřídka – v paměti na 24 h
ASSETS_TTL_S = 24 * 3600
# Stránkování historie (nejvíc, co Alpaca na stránku dovolí)
BARS_PAGE_LIMIT = 10_000
# Horní mez čekání mezi pokusy o znovupřipojení websocketu
WS_MAX_BACKOFF_S = 30.0
# Bezplatný účet smí SIP jen s koncem dotazu aspoň 15 min starým (s rezervou)
SIP_DELAY_MS = 16 * 60_000
# Začátek historie Alpaca (1. 1. 2016) – denní závěry pro úpravu o dividendy
HISTORY_START_MS = 1_451_606_400_000
# Stav přístupu k historii SIP: zatím nezjištěno / celý (předplatné) /
# se zpožděním 15 min (bezplatný účet Basic)
SIP_UNKNOWN, SIP_FULL, SIP_DELAYED = "unknown", "full", "delayed"


class SipNotPermitted(Exception):
    """Účet nesmí dotazovat data SIP z požadovaného intervalu (chybí předplatné)."""


class AlpacaProvider(DataProvider):
    """Alpaca – americké akcie a ETF; historie ze SIP, živá data přes IEX websocket (zdarma)."""

    id = "alpaca"
    name = "Alpaca"
    supports_stream = True
    # IEX feed je v reálném čase (bez 15min zpoždění jako u některých zdrojů)
    is_live = True

    def __init__(self) -> None:
        # Alpaca umí i 4h svíčky (na rozdíl od Yahoo)
        self.timeframes = {
            "1m": "1Min",
            "2m": "2Min",
            "3m": "3Min",
            "5m": "5Min",
            "10m": "10Min",
            "15m": "15Min",
            "30m": "30Min",
            "45m": "45Min",
            "1h": "1Hour",
            "2h": "2Hour",
            "3h": "3Hour",
            "4h": "4Hour",
            "1D": "1Day",
            "1W": "1Week",
            "1M": "1Month",
            "3M": "3Month",
            "6M": "6Month",
            "12M": "12Month",
        }
        # Historie 2m a 3m je nativní (REST), živá svíčka se ale skládá z minutových
        # barů websocketu, aby byla skutečně živá
        self.aggregated = {"2m": "1m", "3m": "1m"}
        config = load_config().get("alpaca", {})
        self._key = config.get("api_key") or ""
        self._secret = config.get("secret") or ""
        # Trading API endpoint z konfigurace (paper-api pro papírový účet)
        self._endpoint = (config.get("endpoint") or DEFAULT_ENDPOINT).rstrip("/")
        self._client: Optional[httpx.AsyncClient] = None
        self._limiter = RateLimiter(min_interval=0.2)
        self._assets: list[SymbolInfo] = []
        self._assets_loaded_at = 0.0
        # Jedno sdílené websocket spojení pro všechny 1m streamy (limit účtu)
        self._hub = _BarHub(self._key, self._secret)
        # Přístup k historii SIP se zjistí prvním dotazem sahajícím do současnosti
        self._sip_access = SIP_UNKNOWN

    @property
    def data_delay_ms(self) -> int:
        """Posledních 15 min je u bezplatného účtu z IEX – cache je pak stáhne znovu ze SIP."""
        return 0 if self._sip_access == SIP_FULL else SIP_DELAY_MS

    @property
    def configured(self) -> bool:
        """Zdroj je použitelný jen s oběma klíči."""
        return bool(self._key and self._secret)

    def _headers(self) -> dict[str, str]:
        # Alpaca vyžaduje hlavičku APCA-API-SECRET-KEY (s „-KEY“ na konci);
        # s hlavičkou APCA-API-SECRET dle novějších docs vrací 401 unauthorized
        return {
            "APCA-API-KEY-ID": self._key,
            "APCA-API-SECRET-KEY": self._secret,
        }

    async def close(self) -> None:
        """Zavře websocket i HTTP klienta (při ukončení aplikace)."""
        self._hub.stop()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get_client(self) -> httpx.AsyncClient:
        # Lazy klient – vytvoří se až u prvního dotazu v běžící smyčce
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=15.0)
        return self._client

    async def _request(
        self, url: str, params: Optional[dict[str, Any]] = None
    ) -> Any:
        """GET dotaz s klíči, omezovačem a backoffem po 429."""
        client = await self._get_client()
        server_errors = 0
        while True:
            await self._limiter.acquire()
            response = await client.get(url, params=params, headers=self._headers())
            if response.status_code == 429:
                # Příliš mnoho dotazů: exponenciální čekání a opakování
                retry_after = response.headers.get("Retry-After")
                self._limiter.penalize(float(retry_after) if retry_after else None)
                continue
            if response.status_code >= 500:
                server_errors += 1
                if server_errors > 3:
                    response.raise_for_status()
                self._limiter.penalize()
                continue
            response.raise_for_status()
            self._limiter.clear_backoff()
            return response.json()

    async def _ensure_assets(self) -> None:
        # Načte aktivní americké akcie/ETF; v paměti na 24 h
        now = time_module.monotonic()
        if self._assets and now - self._assets_loaded_at < ASSETS_TTL_S:
            return
        data = await self._request(
            f"{self._endpoint}/assets",
            params={"status": "active", "asset_class": "us_equity"},
        )
        # Název a burza instrumentů pro nadpis grafu
        self._asset_meta = {
            item["symbol"]: {"name": item.get("name") or item["symbol"], "exchange": item.get("exchange") or self.name}
            for item in data
            if item.get("symbol")
        }
        # Popisek: symbol – název (burza); třídíme podle symbolu
        self._assets = sorted(
            (
                SymbolInfo(
                    provider_id=self.id,
                    symbol=item["symbol"],
                    label=f"{item['symbol']} – {item.get('name') or '?'}",
                    description=item.get("name") or "",
                    kind="stock",
                    exchange=item.get("exchange") or "",
                )
                for item in data
                if item.get("tradable", True) and item.get("symbol")
            ),
            key=lambda info: info.symbol,
        )
        self._assets_loaded_at = now

    def symbol_kind(self, symbol: str) -> str:
        """Alpaca poskytuje jen americké akcie."""
        return "stock"

    def exchange_timezone(self, symbol: str) -> str:
        """Americké akcie – newyorský čas."""
        return US_EQUITY_SESSION[0]

    def regular_session(self, symbol: str) -> Optional[tuple[str, str, str]]:
        """Bary Alpaca obsahují i obchodování mimo hlavní hodiny; RTH 9:30–16:00 New York."""
        return US_EQUITY_SESSION

    def has_overnight(self, symbol: str) -> bool:
        """SIP obsahuje i noční seanci burz (21:00–4:00 New York, od 6. 12. 2026)."""
        return True

    def has_dividends(self, symbol: str) -> bool:
        """Alpaca poskytuje jen americké akcie a ETF."""
        return True

    async def dividend_closes(self, symbol: str) -> list[tuple[str, float, float]]:
        """Denní svíčky ze SIP bez úprav a upravené jen o dividendy (splity zůstávají v obou)."""
        # Bezplatný účet nesmí do posledních 15 minut SIP – pro ex-data nejsou potřeba
        end_ms = utc_now_ms() - SIP_DELAY_MS
        raw, adjusted = await asyncio.gather(*(
            self._fetch_bars(symbol, "1D", HISTORY_START_MS, end_ms, "sip", adjustment)
            for adjustment in ("raw", "dividend")
        ))
        return pair_closes(raw, adjusted)

    async def describe(self, symbol: str) -> dict:
        """Název firmy a burza ze seznamu instrumentů Alpaca."""
        await self._ensure_assets()
        return self._asset_meta.get(symbol) or await super().describe(symbol)

    async def search(self, query: str, limit: int = 30) -> list[SymbolInfo]:
        """Vyhledá akcie/ETF podle dotazu v seznamu instrumentů Alpaca."""
        q = query.strip().upper()
        await self._ensure_assets()
        if not q:
            # Prázdný dotaz: oblíbené tickery pro rychlý start
            popular = ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "SPY"]
            available = {info.symbol: info for info in self._assets}
            return [available[symbol] for symbol in popular if symbol in available]
        prefix = [info for info in self._assets if info.symbol.startswith(q)]
        contains = [
            info for info in self._assets if q in info.symbol and not info.symbol.startswith(q)
        ]
        return (prefix + contains)[:limit]

    @staticmethod
    def _iso(timestamp_ms: int) -> str:
        # Alpaca očekává RFC3339 v UTC (např. 2026-11-01T00:00:00Z)
        return (
            datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )

    @staticmethod
    def _parse_time(value: str) -> int:
        # Čas baru z Alpaca (RFC3339) na UTC milisekundy
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return int(parsed.timestamp() * 1000)

    async def tickers(self, symbols: list[str]) -> dict[str, dict]:
        """Vrátí poslední cenu a denní změnu (%) ze snapshots (feed IEX)."""
        if not symbols:
            return {}
        data = await self._request(
            f"{DATA_BASE_URL}/v2/stocks/snapshots",
            params={"symbols": ",".join(symbols), "feed": "iex"},
        )
        result: dict[str, dict] = {}
        for symbol, snapshot in (data or {}).items():
            latest_trade = snapshot.get("latestTrade") or {}
            daily_bar = snapshot.get("dailyBar") or {}
            previous_bar = snapshot.get("prevDailyBar") or {}
            price = latest_trade.get("p") or daily_bar.get("c")
            previous_close = previous_bar.get("c")
            if price is None:
                continue
            # Denní změna proti předchozímu uzavření
            change_pct = ((price / previous_close) - 1.0) * 100.0 if previous_close else 0.0
            result[symbol] = {"price": float(price), "change_pct": change_pct}
        return result

    async def history(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Candle]:
        """Stáhne historii svíček: ze SIP, poslední minuty bez předplatného z IEX.

        Bez předplatného (Algo Trader Plus) Alpaca vrací SIP jen do doby před
        15 minutami; svíčky, které do té doby neskončily (rozpracovaná denní,
        hodinová…), a zbytek intervalu doplní IEX, aby graf nezaostával.
        """
        recent_start = utc_now_ms() - SIP_DELAY_MS
        # Neznámý přístup: interval sahající do posledních 15 min zkusíme celý
        # ze SIP – projde jen s předplatným (to se pak už nezkouší znovu)
        if self._sip_access == SIP_FULL or (self._sip_access == SIP_UNKNOWN and end_ms > recent_start):
            try:
                candles = await self._fetch_bars(symbol, timeframe, start_ms, end_ms, "sip")
                self._sip_access = SIP_FULL
                return candles
            except SipNotPermitted:
                self._sip_access = SIP_DELAYED
        # Bezplatný účet: ze SIP jen svíčky uzavřené před hranicí 15 min
        # (otevření nejpozději krok před ní), od další svíčky z IEX
        sip_end = min(end_ms, recent_start - TIMEFRAME_MS[timeframe])
        requests = []
        if sip_end >= start_ms:
            requests.append(self._fetch_bars(symbol, timeframe, start_ms, sip_end, "sip"))
        iex_start = max(start_ms, sip_end + 1)
        if iex_start <= end_ms:
            requests.append(self._fetch_bars(symbol, timeframe, iex_start, end_ms, "iex"))
        # Oba úseky na sobě nezávisí – stahují se souběžně, výsledek je seřazený
        parts = await asyncio.gather(*requests)
        return [candle for part in parts for candle in part]

    async def overnight_history(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> list[Candle]:
        """Noční obchodování na Blue Ocean ATS (feed BOATS); bezplatný účet ho má se zpožděním jako SIP."""
        available_end = min(end_ms, utc_now_ms() - self.data_delay_ms)
        if available_end < start_ms:
            return []
        return await self._fetch_bars(symbol, timeframe, start_ms, available_end, "boats")

    def _poll_history(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Živé svíčky vyšších timeframů pollingem; bez předplatného rovnou z IEX.

        Polling potřebuje jen poslední svíčky, které by ze SIP byly 15 min staré;
        uzavřené svíčky z IEX při příštím načtení historie nahradí SIP.
        """
        if self._sip_access == SIP_FULL:
            return super()._poll_history(symbol, timeframe)
        step_ms = TIMEFRAME_MS[timeframe]

        async def fetch_latest() -> list[Candle]:
            # Poslední tři svíčky stačí pro detekci nové/rozpracované svíčky
            now_ms = utc_now_ms()
            return await self._fetch_bars(symbol, timeframe, now_ms - 3 * step_ms, now_ms, "iex")

        return poll_latest_candles(fetch_latest, poll_seconds_for(timeframe))

    async def _fetch_bars(
        self, symbol: str, timeframe: str, start_ms: int, end_ms: int, feed: str, adjustment: str = "raw"
    ) -> list[Candle]:
        """Stáhne svíčky intervalu z jednoho feedu po stránkách.

        Parametry:
            symbol, timeframe: instrument a timeframe (kanonický název).
            start_ms, end_ms: interval otevření svíček (UTC ms, včetně).
            feed: "sip" (všechny burzy), "iex" (jen burza IEX) nebo "boats" (noc na Blue Ocean ATS).
            adjustment: "raw" = neadjustované ceny (bez úprav o splity a
                dividendy), "dividend" = upravené jen o dividendy.

        Vyhazuje SipNotPermitted, když účet nesmí SIP z tohoto intervalu.
        """
        candles: list[Candle] = []
        page_token: Optional[str] = None
        for _ in range(200):
            params = {
                "symbols": symbol,
                "timeframe": self.timeframes[timeframe],
                "start": self._iso(start_ms),
                "end": self._iso(end_ms),
                "limit": BARS_PAGE_LIMIT,
                "adjustment": adjustment,
                # Bez výslovného feedu vrací bezplatný účet jen IEX
                "feed": feed,
            }
            if page_token:
                params["page_token"] = page_token
            try:
                data = await self._request(f"{DATA_BASE_URL}/v2/stocks/bars", params=params)
            except httpx.HTTPStatusError as exc:
                # Chybějící předplatné SIP hlásí Alpaca zprávou „subscription does
                # not permit querying recent SIP data“; jiné chyby (např. neplatné
                # klíče) propadnou dál
                if feed == "sip" and "subscription" in exc.response.text.lower():
                    raise SipNotPermitted(exc.response.text) from exc
                raise
            for bar in (data.get("bars") or {}).get(symbol, []):
                candles.append(
                    Candle(
                        open_time=self._parse_time(bar["t"]),
                        open=float(bar["o"]),
                        high=float(bar["h"]),
                        low=float(bar["l"]),
                        close=float(bar["c"]),
                        volume=float(bar["v"]),
                    )
                )
            page_token = data.get("next_page_token")
            if not page_token:
                break
        return candles

    def stream(self, symbol: str, timeframe: str) -> AsyncIterator[StreamItem]:
        """Živé svíčky: pro 1m websocket IEX, pro delší timeframy polling REST.

        Websocket Alpaca posílá jen minutové bary; kdyby šly do grafu 1h/1D,
        vznikly by v něm (i v cache) falešné minutové svíčky. Delší timeframy
        proto dotazujeme v intervalu přes REST historii.
        """
        if timeframe == "1m":
            return self._stream_minute_bars(symbol)
        if timeframe in self.aggregated:
            return self._aggregated_stream(symbol, timeframe)
        return self._poll_history(symbol, timeframe)

    def is_live_for(self, timeframe: str) -> bool:
        """Živě (websocket) jen 1m a z něj složené 2m; delší timeframy pollingem."""
        return timeframe == "1m" or self.aggregated.get(timeframe) == "1m"

    async def _stream_minute_bars(self, symbol: str) -> AsyncIterator[StreamItem]:
        """Minutové bary (a stavové zprávy) ze sdíleného websocket spojení IEX.

        Generátor běží, dokud ho konzument nezruší; při ukončení se odhlásí
        z odběru (poslední odběratel zavře i spojení).
        """
        queue = self._hub.add(symbol)
        try:
            while True:
                yield await queue.get()
        finally:
            self._hub.remove(symbol, queue)


class _BarHub:
    """Sdílené websocket spojení IEX pro všechny odběry minutových barů.

    Bezplatný účet Alpaca povoluje jen jedno websocket spojení; všechny streamy
    (záložky prohlížeče, symboly) proto sdílí jedno připojení a bary se
    rozdělují do front odběratelů podle symbolu. Spojení se otevře s prvním
    odběratelem, po výpadku se znovu připojí a zavře se s posledním odběratelem.

    Parametry:
        key: API key Alpaca.
        secret: API secret Alpaca.
    """

    def __init__(self, key: str, secret: str) -> None:
        self._key = key
        self._secret = secret
        # symbol -> fronty odběratelů (každý stream má vlastní frontu)
        self._queues: dict[str, set[asyncio.Queue]] = {}
        self._ws: Any = None
        self._task: Optional[asyncio.Task] = None

    def add(self, symbol: str) -> asyncio.Queue:
        """Zaregistruje odběratele symbolu a vrátí jeho frontu."""
        queue: asyncio.Queue = asyncio.Queue()
        is_new_symbol = symbol not in self._queues
        self._queues.setdefault(symbol, set()).add(queue)
        if self._task is None or self._task.done():
            # První odběratel: spojení otevřeme (odběry se přihlásí po autentizaci)
            self._task = asyncio.create_task(self._run())
        elif is_new_symbol:
            self._send({"action": "subscribe", "bars": [symbol]})
        return queue

    def remove(self, symbol: str, queue: asyncio.Queue) -> None:
        """Odhlásí odběratele; poslední odběratel symbolu ruší odběr na serveru."""
        subscribers = self._queues.get(symbol)
        if subscribers is None:
            return
        subscribers.discard(queue)
        if subscribers:
            return
        del self._queues[symbol]
        if not self._queues:
            # Nikdo už nic neodebírá – spojení zavřeme
            self.stop()
        else:
            self._send({"action": "unsubscribe", "bars": [symbol]})

    def stop(self) -> None:
        """Zavře spojení (zrušením obslužného tasku)."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._ws = None

    def _send(self, message: dict) -> None:
        # Odeslání na pozadí; bez spojení nic neposíláme – po (znovu)připojení
        # _run přihlásí všechny aktuální odběry najednou
        if self._ws is not None:
            asyncio.create_task(self._safe_send(self._ws, message))

    @staticmethod
    async def _safe_send(ws: Any, message: dict) -> None:
        try:
            await ws.send(json.dumps(message))
        except Exception:
            # Spojení právě padá – _run se znovu připojí a odběry obnoví
            pass

    def _broadcast(self, item: StreamItem, symbol: Optional[str] = None) -> None:
        # Bar jde odběratelům daného symbolu, stavová zpráva všem
        if symbol is not None:
            targets = list(self._queues.get(symbol, ()))
        else:
            targets = [queue for queues in self._queues.values() for queue in queues]
        for queue in targets:
            queue.put_nowait(item)

    async def _run(self) -> None:
        """Obsluha spojení: autentizace, odběry, rozdělování barů, znovupřipojení."""
        backoff = 1.0
        latch = FailureLatch()
        while True:
            try:
                async with websockets.connect(WS_BASE_URL) as ws:
                    await ws.send(
                        json.dumps({"action": "auth", "key": self._key, "secret": self._secret})
                    )
                    # Od teď smí add()/remove() posílat (un)subscribe; seznam
                    # odběrů se sestaví až po autentizaci, aby žádný nechyběl
                    self._ws = ws
                    await ws.send(json.dumps({"action": "subscribe", "bars": list(self._queues)}))
                    backoff = 1.0
                    if status := latch.ok(tr("websocket Alpaca znovu připojen")):
                        self._broadcast(status)
                    async for raw in ws:
                        for message in json.loads(raw):
                            kind = message.get("T")
                            if kind == "error":
                                # Např. neplatné klíče nebo limit spojení: ukončí spojení,
                                # níže se ohlásí výpadek a čeká se s backoffem
                                raise RuntimeError(message.get("msg", tr("chyba websocketu Alpaca")))
                            if kind != "b":
                                # success/subscription/... ignorujeme
                                continue
                            # Čas "t" je začátek minutového baru
                            self._broadcast(
                                Candle(
                                    open_time=AlpacaProvider._parse_time(message["t"]),
                                    open=float(message["o"]),
                                    high=float(message["h"]),
                                    low=float(message["l"]),
                                    close=float(message["c"]),
                                    volume=float(message["v"]),
                                ),
                                message.get("S"),
                            )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._ws = None
                # Výpadek spojení nebo chyba autentizace: ohlásíme (jednou) a zkusíme znovu
                if status := latch.fail(tr("websocket Alpaca odpojen: {error}").format(error=exc)):
                    self._broadcast(status)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, WS_MAX_BACKOFF_S)
            else:
                self._ws = None
                await asyncio.sleep(0.5)
