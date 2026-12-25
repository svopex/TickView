"""Úprava cen o dividendy (ADJ / TRD jako v TradingView).

ADJ (adjusted for dividends) = ceny před každým ex-datem snížené tak, aby
výplata dividendy nevypadala jako propad; TRD (as traded) = skutečné
obchodované ceny. Cache drží vždy skutečné ceny a úprava se počítá až pro
zobrazení grafu – alerty, scanner i replay tak pracují s cenami trhu.

Zdroj dodá denní závěry skutečné a upravené (DataProvider.dividend_closes);
z jejich poměru se zde odvodí kroky: [(ex-datum, faktor cen před ním)].
"""

from bisect import bisect_right
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from tickview.indicators.compute import detect_tick
from tickview.logic.replay import round_price
from tickview.providers.base import DAY_MS, TIMEFRAME_MS, Candle, period_start

# Hodnoty nastavení grafu (jako štítky TradingView)
DIVIDENDS_ADJUSTED = "adj"
DIVIDENDS_TRADED = "trd"

# Kroky úpravy vzestupně podle data: (ex-datum "RRRR-MM-DD", faktor cen před ním)
DividendSteps = list[tuple[str, float]]

# Nejvíc desetinných míst, na která se posuzuje přesnost závěrů zdroje
MAX_DECIMALS = 6
# Relativní šum poměru závěrů mimo zaokrouhlení cen (ceny Yahoo přichází ve float32)
RATIO_NOISE = 2e-6


def _decimals(values: list[float]) -> int:
    """Počet desetinných míst, na která jsou ceny zapsané (nejvýš MAX_DECIMALS)."""
    longest = 0
    for value in values:
        text = f"{value:.{MAX_DECIMALS}f}".rstrip("0")
        longest = max(longest, len(text) - text.index(".") - 1)
    return longest


def dividend_steps(closes: list[tuple[str, float, float]]) -> DividendSteps:
    """Odvodí kroky úpravy z denních závěrů skutečných a upravených o dividendy.

    Poměr upraveného a skutečného závěru je mezi dvěma ex-daty konstantní,
    ceny jsou ale zaokrouhlené a poměr kolem té hodnoty kolísá. Dny se proto
    od nejnovějšího spojují do úseku, dokud mají v mezích zaokrouhlení
    společný faktor; den, který se nevejde, začíná starší úsek (= ex-datum).

    Parametry:
        closes: (den "RRRR-MM-DD", skutečný závěr, upravený závěr) vzestupně, jen uzavřené dny.
    """
    days = [item for item in closes if item[1] > 0 and item[2] > 0]
    if not days:
        return []
    # Největší chyba jedné ceny zaokrouhlením podle přesnosti obou řad
    raw_error = 0.5 * 10 ** -_decimals([item[1] for item in days])
    adjusted_error = 0.5 * 10 ** -_decimals([item[2] for item in days])
    # Úseky od nejnovějšího: [první den úseku, dolní mez faktoru, horní mez faktoru]
    segments: list[list] = []
    for day, close, adjusted in reversed(days):
        ratio = adjusted / close
        error = (adjusted_error + raw_error * ratio) / close + RATIO_NOISE
        low, high = ratio - error, ratio + error
        if segments and low <= segments[-1][2] and high >= segments[-1][1]:
            current = segments[-1]
            segments[-1] = [day, max(low, current[1]), min(high, current[2])]
        else:
            segments.append([day, low, high])
    steps = [
        (newer[0], (low + high) / 2) for newer, (_day, low, high) in zip(segments, segments[1:])
    ]
    # Už nejnovější závěr je upravený = ex-datum následuje hned po něm (dnešní, ještě neuzavřený den)
    _first_day, low, high = segments[0]
    if high < 1:
        ex_day = date.fromisoformat(days[-1][0]) + timedelta(days=1)
        steps.insert(0, (ex_day.isoformat(), (low + high) / 2))
    return steps[::-1]


def _ex_time(day: str, timeframe: str, tz_name: str) -> int:
    """Ex-datum jako čas v ms UTC: u intraday půlnoc burzy, u denních a delších svíček půlnoc UTC."""
    zone = timezone.utc if TIMEFRAME_MS[timeframe] >= DAY_MS else ZoneInfo(tz_name)
    return int(datetime.combine(date.fromisoformat(day), datetime.min.time(), tzinfo=zone).timestamp() * 1000)


def adjust_candles(candles: list[Candle], timeframe: str, steps: DividendSteps, tz_name: str) -> list[Candle]:
    """Svíčky s cenami upravenými o dividendy (nové objekty; vstup se nemění, objem zůstává).

    Týden a měsíc může ex-datum obsahovat: otevření je pak před ním, závěr po
    něm. Závěr (a s ním high a low) dostane faktor konce období, takže
    poslední svíčka vždy končí skutečnou cenou.

    Parametry:
        candles: svíčky se skutečnými cenami vzestupně.
        timeframe: kanonický timeframe svíček.
        steps: kroky úpravy (dividend_steps); prázdné = beze změny.
        tz_name: IANA pásmo burzy (den obchodování intraday svíček).
    """
    # Po posledním ex-datu platí skutečné ceny (běžný případ živé svíčky)
    if not steps or not candles or candles[0].open_time >= _ex_time(steps[-1][0], timeframe, tz_name):
        return candles
    boundaries = [_ex_time(day, timeframe, tz_name) for day, _factor in steps]
    # Faktor podle počtu ex-dat, která už nastala; po posledním = 1
    factors = [factor for _day, factor in steps] + [1.0]
    # Denní a kratší svíčka leží celá v jednom dni obchodování
    spans_days = TIMEFRAME_MS[timeframe] > DAY_MS
    # Upravené ceny mají stejnou přesnost jako skutečné (graf podle ní volí počet desetinných míst)
    tick = detect_tick(candles)
    result = []
    for candle in candles:
        opening = factors[bisect_right(boundaries, candle.open_time)]
        closing = opening
        if spans_days:
            next_start = period_start(candle.open_time + TIMEFRAME_MS[timeframe], timeframe)
            closing = factors[bisect_right(boundaries, next_start - 1)]
        if opening == closing == 1.0:
            result.append(candle)
            continue
        open_price, close_price = round_price(candle.open * opening, tick), round_price(candle.close * closing, tick)
        result.append(replace(
            candle, open=open_price, close=close_price,
            high=max(round_price(candle.high * closing, tick), open_price, close_price),
            low=min(round_price(candle.low * closing, tick), open_price, close_price),
        ))
    return result
