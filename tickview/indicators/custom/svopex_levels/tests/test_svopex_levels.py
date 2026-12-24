"""Testy indikátoru Svopex Levels (spuštění: python -m unittest z kořene projektu).

Testy pracují s indikátorem jen přes jeho rozhraní (tickview.indicators.api):
svíčky jako DataFrame, Context a INDICATOR.compute. Napojení na aplikaci
(registr, překlady, výstup pro graf) testuje tests/test_custom_indicators.py.
"""

import random
import unittest
from dataclasses import replace

import pandas as pd

from tickview.indicators.api import Context

# Relativní importy: testy patří k indikátoru a fungují i po přejmenování jeho adresáře
from ..indicator import INDICATOR, pine_range
from .levels_reference import reference

HOUR_S = 3600
# Kontext 1h grafu; tick odpovídá cenám na 5 desetinných míst z random_candles
CONTEXT = Context(symbol="X", source="yahoo", timeframe="1h", step_ms=HOUR_S * 1000, tick=0.00001)


def random_candles(seed: int, count: int = 700, volatility: float = 0.0012) -> pd.DataFrame:
    """Náhodná procházka 1h svíček (forexové ceny na 5 míst) ve tvaru vstupu Indicator.compute.

    Parametry:
        seed: seed generátoru (stejný seed = stejné svíčky).
        count: počet svíček.
        volatility: směrodatná odchylka změny ceny za svíčku.
    """
    rnd = random.Random(seed)
    rows, price = [], 1.1
    start = 1_700_000_000 - 1_700_000_000 % HOUR_S
    for i in range(count):
        open_ = price
        close = open_ + rnd.gauss(0, volatility)
        high = max(open_, close) + abs(rnd.gauss(0, volatility * 0.6))
        low = min(open_, close) - abs(rnd.gauss(0, volatility * 0.6))
        rows.append((start + i * HOUR_S, round(open_, 5), round(high, 5), round(low, 5), round(close, 5), 0.0))
        price = close
    return pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "volume"])


# Varianty parametrů pro porovnání s doslovným přepisem Pine (změny proti výchozím)
VARIANTS = [
    {},
    {"from_extreme": False, "min_candle_length": 5},
    {"first_touches_on_wicks": False, "last_touch_on_wicks": False, "from_extreme": False},
    {"use_major_swing": False, "eng_close_beyond_previous": False, "two_color_line": True, "from_extreme": False},
    {"midnight_timezone": "UTC", "midnight_hour": 0, "bars_to_process": 200, "max_signal_length": 60},
]


class SvopexLevelsTest(unittest.TestCase):
    """Převod Pine → Python: shoda s doslovným přepisem, signály, výchozí parametry."""

    def test_pine_range(self) -> None:
        self.assertEqual(list(pine_range(1, 3)), [1, 2, 3])
        self.assertEqual(list(pine_range(3, 1)), [3, 2, 1])
        self.assertEqual(list(pine_range(2, 2)), [2])

    def test_matches_literal_pine_port(self) -> None:
        # Optimalizovaný převod (cache, předčasné ukončení smyček) musí dát
        # stejné úsečky i signály jako doslovný přepis Pine
        checked_segments = 0
        for seed in range(4):
            candles = random_candles(seed)
            # Časy od nejnovější svíčky – reference vrací indexy jako Pine (0 = poslední)
            times = candles["time"].tolist()[::-1]
            for kind in ("forex", "stock"):
                ctx = replace(CONTEXT, kind=kind)
                for variant in VARIANTS:
                    params = INDICATOR.normalize_params(variant)
                    result = INDICATOR.compute(candles, params, ctx)
                    ref_segments, ref_hits = reference(candles, params, ctx)
                    expected = [(times[s], round(p1, 10), times[e], round(p2, 10)) for s, p1, e, p2, _ in ref_segments]
                    actual = [(seg.time1, round(seg.price1, 10), seg.time2, round(seg.price2, 10))
                              for seg in result.segments]
                    self.assertEqual(actual, expected, f"seed {seed}, {kind}, {variant}")
                    signals = {(sig.bars_ago, 0 if sig.direction == "long" else 1) for sig in result.signals}
                    self.assertEqual(signals, set(ref_hits), f"seed {seed}, {kind}, {variant}")
                    checked_segments += len(actual)
        # Data musí signály opravdu obsahovat (jinak by test nic neověřil)
        self.assertGreater(checked_segments, 50)

    def test_signal_bars_limits_signals(self) -> None:
        # Scanner (signal_bars) dostane stejné signály posledních svíček jako plný výpočet
        params = INDICATOR.defaults()
        for seed in range(6):
            candles = random_candles(seed + 10, volatility=0.002)
            full = INDICATOR.compute(candles, params, CONTEXT)
            scan = INDICATOR.compute(candles, params, replace(CONTEXT, signal_bars=5))
            self.assertEqual(
                [(s.bars_ago, s.direction) for s in scan.signals],
                [(s.bars_ago, s.direction) for s in full.signals if s.bars_ago < 5],
            )

    def test_short_history_draws_nothing(self) -> None:
        # Méně svíček než perioda průměrné velikosti = nic (jako ta.sma = na v Pine)
        result = INDICATOR.compute(random_candles(1, count=300), INDICATOR.defaults(), CONTEXT)
        self.assertEqual((result.segments, result.signals), ([], []))

    def test_draws_only_segments(self) -> None:
        # Indikátor kreslí úsečky přes hlavní graf, žádné čáry
        result = INDICATOR.compute(random_candles(2), INDICATOR.defaults(), CONTEXT)
        self.assertTrue(result.segments)
        self.assertEqual(result.lines, [])

    def test_required_bars(self) -> None:
        self.assertGreaterEqual(INDICATOR.required_bars(INDICATOR.defaults()), 360)

    def test_scanner_defaults(self) -> None:
        # Alert scanneru před zavřením svíčky je ve výchozím stavu zapnutý
        self.assertTrue(INDICATOR.has_scanner)
        self.assertTrue(INDICATOR.defaults()["scan_alert"])
