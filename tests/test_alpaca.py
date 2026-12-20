"""Testy zdroje Alpaca: historie z feedu SIP, doplnění posledních minut z IEX."""

import unittest
from unittest import mock

import httpx

from tickview.providers.alpaca import (
    SIP_DELAY_MS,
    SIP_DELAYED,
    SIP_FULL,
    SIP_UNKNOWN,
    AlpacaProvider,
    SipNotPermitted,
)
from tickview.providers.base import TIMEFRAME_MS

# Pevná „současnost“ zarovnaná na celou hodinu (UTC ms)
NOW_MS = 1796072400_000
MINUTE_MS = TIMEFRAME_MS["1m"]
# Objem rozlišuje feed, ze kterého svíčka přišla
SIP_VOLUME = 100.0
IEX_VOLUME = 1.0

SUBSCRIPTION_ERROR = '{"code":42210000,"message":"subscription does not permit querying recent SIP data"}'


# Název timeframu Alpaca (1Min, 1Hour…) -> délka svíčky v ms (zdroj bez čtení config.yaml)
with mock.patch("tickview.providers.alpaca.load_config", return_value={}):
    _ALPACA_STEP_MS = {name: TIMEFRAME_MS[timeframe] for timeframe, name in AlpacaProvider().timeframes.items()}


class FakeBarsServer:
    """Napodobí endpoint /v2/stocks/bars: svíčka na každý krok intervalu, kontrola předplatného.

    Parametry:
        sip_limit_ms: nejnovější konec dotazu, který smí účet dotazovat ze SIP;
            None = SIP bez omezení (předplatné), -1 = SIP vůbec ne.
        error_text: text chyby, kterou server vrátí u nepovoleného SIP.
    """

    def __init__(self, sip_limit_ms, error_text=SUBSCRIPTION_ERROR):
        self.sip_limit_ms = sip_limit_ms
        self.error_text = error_text
        # Odeslané dotazy: (feed, start_ms, end_ms)
        self.calls: list[tuple[str, int, int]] = []

    async def request(self, url, params=None):
        feed = params["feed"]
        start_ms = AlpacaProvider._parse_time(params["start"])
        end_ms = AlpacaProvider._parse_time(params["end"])
        self.calls.append((feed, start_ms, end_ms))
        # Nepovolený SIP: odpověď 403 se zprávou o chybějícím předplatném
        if feed == "sip" and self.sip_limit_ms is not None and end_ms > self.sip_limit_ms:
            request = httpx.Request("GET", url)
            response = httpx.Response(403, text=self.error_text, request=request)
            raise httpx.HTTPStatusError("forbidden", request=request, response=response)
        step_ms = _ALPACA_STEP_MS[params["timeframe"]]
        # Svíčky od prvního celého kroku v intervalu, nejvýš do současnosti
        first = -(-start_ms // step_ms) * step_ms
        volume = SIP_VOLUME if feed == "sip" else IEX_VOLUME
        bars = [
            {"t": AlpacaProvider._iso(open_time), "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": volume}
            for open_time in range(first, min(end_ms, NOW_MS) + 1, step_ms)
        ]
        return {"bars": {params["symbols"]: bars}, "next_page_token": None}


def make_provider(server: FakeBarsServer) -> AlpacaProvider:
    """Zdroj Alpaca bez konfigurace se síťovými dotazy přesměrovanými na falešný server."""
    with mock.patch("tickview.providers.alpaca.load_config", return_value={}):
        provider = AlpacaProvider()
    provider._request = server.request
    return provider


class AlpacaHistoryTest(unittest.IsolatedAsyncioTestCase):
    """Výběr feedu historie podle předplatného účtu."""

    def setUp(self) -> None:
        patcher = mock.patch("tickview.providers.alpaca.utc_now_ms", return_value=NOW_MS)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_free_account_sip_with_recent_iex(self) -> None:
        # Bezplatný účet: SIP jen do doby před 15 min, poslední minuty z IEX
        server = FakeBarsServer(sip_limit_ms=NOW_MS - 15 * MINUTE_MS)
        provider = make_provider(server)
        candles = await provider.history("AAPL", "1m", NOW_MS - 60 * MINUTE_MS, NOW_MS)
        boundary = NOW_MS - SIP_DELAY_MS
        self.assertEqual(provider._sip_access, SIP_DELAYED)
        self.assertEqual(provider.data_delay_ms, SIP_DELAY_MS)
        # Minutové svíčky souvisle bez duplicit, starší ze SIP, novější z IEX
        self.assertEqual([c.open_time for c in candles], list(range(NOW_MS - 60 * MINUTE_MS, NOW_MS + 1, MINUTE_MS)))
        for candle in candles:
            expected = SIP_VOLUME if candle.open_time + MINUTE_MS <= boundary else IEX_VOLUME
            self.assertEqual(candle.volume, expected, candle.open_time)
        # Další dotaz už celý SIP nezkouší
        server.calls.clear()
        await provider.history("AAPL", "1m", NOW_MS - 60 * MINUTE_MS, NOW_MS)
        self.assertEqual([feed for feed, _, _ in server.calls], ["sip", "iex"])

    async def test_unfinished_candle_from_iex(self) -> None:
        # Hodinová svíčka přesahující hranici SIP by byla 15 min stará – přijde z IEX
        server = FakeBarsServer(sip_limit_ms=NOW_MS - 15 * MINUTE_MS)
        provider = make_provider(server)
        hour_ms = TIMEFRAME_MS["1h"]
        candles = await provider.history("AAPL", "1h", NOW_MS - 3 * hour_ms, NOW_MS - 1)
        self.assertEqual([c.open_time for c in candles], [NOW_MS - 3 * hour_ms, NOW_MS - 2 * hour_ms, NOW_MS - hour_ms])
        self.assertEqual([c.volume for c in candles], [SIP_VOLUME, SIP_VOLUME, IEX_VOLUME])

    async def test_subscription_full_sip(self) -> None:
        # Předplatné: celý interval jediným dotazem ze SIP, bez zpoždění cache
        server = FakeBarsServer(sip_limit_ms=None)
        provider = make_provider(server)
        candles = await provider.history("AAPL", "1m", NOW_MS - 30 * MINUTE_MS, NOW_MS)
        self.assertEqual(server.calls, [("sip", NOW_MS - 30 * MINUTE_MS, NOW_MS)])
        self.assertEqual({c.volume for c in candles}, {SIP_VOLUME})
        self.assertEqual(provider._sip_access, SIP_FULL)
        self.assertEqual(provider.data_delay_ms, 0)

    async def test_polling_only_from_iex(self) -> None:
        # Polling vyšších timeframů bez předplatného jen jedním dotazem na IEX
        server = FakeBarsServer(sip_limit_ms=NOW_MS - 15 * MINUTE_MS)
        provider = make_provider(server)
        provider._sip_access = SIP_DELAYED
        stream = provider.stream("AAPL", "1h")
        latest = await anext(stream)
        await stream.aclose()
        self.assertEqual([feed for feed, _, _ in server.calls], ["iex"])
        self.assertEqual(latest.volume, IEX_VOLUME)

    async def test_old_range_does_not_decide_access(self) -> None:
        # Interval starší než 15 min projde ze SIP i bez předplatného – přístup zůstane nezjištěný
        server = FakeBarsServer(sip_limit_ms=NOW_MS - 15 * MINUTE_MS)
        provider = make_provider(server)
        await provider.history("AAPL", "1m", NOW_MS - 120 * MINUTE_MS, NOW_MS - 60 * MINUTE_MS)
        self.assertEqual([feed for feed, _, _ in server.calls], ["sip"])
        self.assertEqual(provider.data_delay_ms, SIP_DELAY_MS)
        self.assertEqual(provider._sip_access, SIP_UNKNOWN)

    async def test_errors_propagate(self) -> None:
        # Jiná chyba než chybějící předplatné (např. neplatné klíče) propadne beze změny
        server = FakeBarsServer(sip_limit_ms=-1, error_text='{"message":"forbidden."}')
        provider = make_provider(server)
        with self.assertRaises(httpx.HTTPStatusError):
            await provider.history("AAPL", "1m", NOW_MS - 60 * MINUTE_MS, NOW_MS)
        # Účet, který nesmí ani zpožděný SIP, dostane chybu (na IEX se tiše nepřepíná)
        provider = make_provider(FakeBarsServer(sip_limit_ms=-1))
        with self.assertRaises(SipNotPermitted):
            await provider.history("AAPL", "1m", NOW_MS - 60 * MINUTE_MS, NOW_MS)


if __name__ == "__main__":
    unittest.main()
