"""Instance indikátorů v grafu a jejich výpočet do payloadu pro JS graf.

Instance je slovník {"id", "kind", "params", "visible", "color"?} – ukládá
se do nastavení, rozložení a šablon. Instance indikátoru, který se
nenačetl (např. chyba v souboru vlastního indikátoru), se nezahazuje:
zůstane v legendě s poznámkou a s původními parametry, takže po opravě
indikátoru nastavení nezmizí.
"""

import json
import logging
import math
import random
import uuid
from dataclasses import asdict
from typing import Optional

import numpy as np
import pandas as pd

from tickview.i18n import tr
from tickview.indicators.api import (
    DOWN_COLOR,
    LINE_DASHED,
    LINE_DOTTED,
    LINE_SOLID,
    PALETTE,
    UP_COLOR,
    Context,
    Indicator,
    Line,
    Profile,
    ProfileLevel,
    Result,
    Table,
)
from tickview.indicators.registry import get_indicator
from tickview.logic.styles import (
    PLOT_TYPES,
    PLOT_WIDTHS,
    normalize_color,
    normalize_indicator_style,
    normalize_visibility,
    timeframe_visible,
)
from tickview.providers.base import TIMEFRAME_MS, Candle

logger = logging.getLogger(__name__)

# Nejmenší počet svíček historie pro výpočet mimo graf (scanner, alert na signál)
MIN_HISTORY_BARS = 300

# Kolik posledních bodů každé série posílá živý přepočet (předchozí svíčka se
# mohla uzavřít, poslední je rozpracovaná; starší hodnoty se nemění)
TAIL_POINTS = 3

# Styl čáry v API (LINE_*) <-> styl výstupu v záložce Style
LINE_STYLE_NAMES = {LINE_SOLID: "solid", LINE_DOTTED: "dotted", LINE_DASHED: "dashed"}
LINE_STYLE_VALUES = {name: value for value, name in LINE_STYLE_NAMES.items()}
# Druh série Lightweight Charts podle druhu vykreslení (ostatní druhy = "line");
# JS podle něj sérii vytvoří
PLOT_SERIES = {"histogram": "histogram", "columns": "histogram", "area": "area", "areabr": "area"}
# Druhy, které mezery bez hodnoty přemostí: lineárně (čára, plocha), nebo
# předchozí hodnotou (schodovitá čára); schodovité čáry a druhy s body
LINEAR_BRIDGED_PLOT_TYPES = ("line", "area")
STEP_BRIDGED_PLOT_TYPES = ("step", "stepdiamond")
STEP_PLOT_TYPES = ("step", "stepbr", "stepdiamond")
POINT_PLOT_TYPES = ("circles", "stepdiamond")
# Počet umělých svíček, nad kterými se zjišťují výstupy indikátoru pro záložku Style
SAMPLE_BARS = 1200


# ---------- instance ----------


def indicator_color(spec: dict, index: int) -> str:
    """Barva instance indikátoru: vlastní, jinak z palety podle pořadí."""
    return spec.get("color") or PALETTE[index % len(PALETTE)]


def move_indicator(indicators: list[dict], indicator_id, before_id) -> list[dict]:
    """Pořadí instancí po přesunu indikátoru (přetažení panelu myší).

    Pořadí panelů v grafu odpovídá pořadí instancí, takže stačí instanci
    vložit těsně před instanci before_id. Barvy z palety podle pořadí se
    zafixují do "color", aby se po přesunu instancím nezměnily.

    Parametry:
        indicators: instance v dosavadním pořadí.
        indicator_id: id přesouvané instance.
        before_id: id instance, před kterou se vloží (None = na konec).

    Vrací nový seznam; neznámé id nebo přesun na stejné místo = původní seznam.
    """
    ids = [spec["id"] for spec in indicators]
    if indicator_id not in ids or indicator_id == before_id:
        return indicators
    specs = [{**spec, "color": indicator_color(spec, index)} for index, spec in enumerate(indicators)]
    moving = specs.pop(ids.index(indicator_id))
    # Neznámá cílová instance (už odebraná) = na konec
    position = next((index for index, spec in enumerate(specs) if spec["id"] == before_id), len(specs))
    specs.insert(position, moving)
    if [spec["id"] for spec in specs] == ids:
        return indicators
    return specs


def indicator_title(spec: dict, style: Optional[dict] = None) -> str:
    """Krátký název instance pro legendu (např. "SMA 20"); nenačtený indikátor = jeho id.

    Bez „Inputs in status line“ (záložka Style) jen název bez hodnot vstupů.

    Parametry:
        spec: instance indikátoru.
        style: už normalizovaný styl instance (None = spočítá se ze spec).
    """
    indicator = get_indicator(spec["kind"])
    if indicator is None:
        return tr("{kind} (nenačten)").format(kind=spec["kind"])
    style = style or normalize_indicator_style(spec.get("style"))
    return indicator.legend_title(spec["params"], with_inputs=style["inputs_in_status"])


def normalize_params(kind: str, values: dict) -> dict:
    """Ověří parametry instance podle schématu indikátoru.

    Parametry:
        kind: id indikátoru.
        values: hodnoty parametrů {název: hodnota nebo None}.

    Vrací normalizované parametry; neznámý indikátor nebo neplatná hodnota
    vyhodí ValueError se zprávou pro uživatele v jazyce rozhraní.
    """
    indicator = get_indicator(kind)
    if indicator is None:
        raise ValueError(tr("Neznámý indikátor: {kind}").format(kind=kind))
    return indicator.normalize_params(values)


def new_indicator(kind: str, params: Optional[dict] = None) -> dict:
    """Vytvoří novou instanci indikátoru s výchozími (nebo zadanými) parametry."""
    return {
        "id": uuid.uuid4().hex[:8],
        "kind": kind,
        "params": normalize_params(kind, params or {}),
        "visible": True,
    }


def load_saved_indicators(raw: Optional[str]) -> list[dict]:
    """Načte instance uložené v nastavení (JSON); poškozené položky vynechá."""
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return []
    return normalize_indicators(items)


def instance_params(kind: str, raw) -> dict:
    """Parametry uložené instance (indikátor v grafu, scanner) bez vyhazování chyb.

    Nenačtený indikátor si parametry ponechá beze změny (po opravě se znovu
    ověří), neplatné parametry se nahradí výchozími – změněné schéma
    indikátoru nesmí uložené nastavení zahodit.
    """
    params = raw if isinstance(raw, dict) else {}
    indicator = get_indicator(kind)
    if indicator is None:
        return dict(params)
    try:
        return indicator.normalize_params(params)
    except ValueError:
        return indicator.defaults()


def instance_options(source: dict) -> dict:
    """Volby záložek Style (grafické objekty, vstupy v legendě) a Visibility (timeframy) instance.

    Vrací jen volby změněné proti výchozímu stavu (vše zapnuto / viditelné
    všude) – výchozí se do rozložení a šablon neukládají.

    Parametry:
        source: instance nebo hodnoty dialogu s klíči "style"? a "visibility"?.
    """
    options = {}
    for key, normalize in (("style", normalize_indicator_style), ("visibility", normalize_visibility)):
        value = normalize(source.get(key))
        if value != normalize(None):
            options[key] = value
    return options


def normalize_indicators(items) -> list[dict]:
    """Zkontroluje seznam instancí (rozložení, šablona, nastavení).

    Položka bez typu se vynechá. Instance nenačteného indikátoru se zachová
    s původními parametry; instance s neplatnými parametry dostane výchozí
    (změněné schéma indikátoru nesmí instanci zahodit).

    Parametry:
        items: seznam [{"id", "kind", "params", "visible"?, "color"?, "style"?, "visibility"?}]
            (jiný typ = prázdný seznam).
    """
    indicators: list[dict] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str) or not item["kind"]:
            continue
        spec = {
            "id": str(item.get("id") or uuid.uuid4().hex[:8]),
            "kind": item["kind"],
            "params": instance_params(item["kind"], item.get("params")),
            "visible": item.get("visible", True) is not False,
        }
        spec.update(instance_options(item))
        # Vlastní barva jen ve tvaru #rrggbb (jinak výchozí z palety)
        if color := normalize_color(item.get("color")):
            spec["color"] = color
        indicators.append(spec)
    return indicators


# ---------- kontext a svíčky ----------


def detect_tick(candles: list[Candle]) -> float:
    """Nejmenší změna ceny odhadnutá z dat (90. percentil počtu desetinných míst OHLC, 2–8).

    Stejný postup jako přesnost cen v JS grafu: forex 0.00001, akcie 0.01.
    """
    prices = np.array([(candle.open, candle.high, candle.low, candle.close) for candle in candles[-300:]], dtype=float)
    if not prices.size:
        return 0.01
    # Ceny v jednotkách 8. desetinného místa; cena má nejvýš d míst, když je
    # dělitelná 10^(8−d) – hledá se nejmenší d, které stačí 90 % cen
    units = np.rint(prices.ravel() * 1e8).astype("int64")
    enough = int((units.size - 1) * 0.9) + 1
    for decimals in range(2, 8):
        if np.count_nonzero(units % 10 ** (8 - decimals) == 0) >= enough:
            return 10.0 ** -decimals
    return 1e-8


def make_context(
    source: str,
    symbol: str,
    timeframe: str,
    candles: list[Candle],
    *,
    kind: str = "",
    exchange_timezone: str = "UTC",
    tick: Optional[float] = None,
    live: bool = False,
    signal_bars: Optional[int] = None,
) -> Context:
    """Sestaví Context výpočtu z údajů o instrumentu a svíček (tick None = odhad z dat)."""
    return Context(
        symbol=symbol,
        source=source,
        timeframe=timeframe,
        step_ms=TIMEFRAME_MS.get(timeframe, 0),
        kind=kind,
        tick=tick or detect_tick(candles),
        exchange_timezone=exchange_timezone,
        live=live,
        signal_bars=signal_bars,
    )


def context_for(provider, symbol: str, timeframe: str, candles: list[Candle], *, live: bool = False,
                signal_bars: Optional[int] = None) -> Context:
    """Context výpočtu pro symbol zdroje: druh instrumentu, tick a pásmo burzy podává zdroj.

    Parametry:
        provider: zdroj dat (DataProvider) nebo None (neznámý zdroj = prázdné údaje).
        symbol, timeframe, candles: co se počítá.
        live, signal_bars: viz Context.
    """
    if provider is None:
        return make_context("", symbol, timeframe, candles, live=live, signal_bars=signal_bars)
    return make_context(
        provider.id, symbol, timeframe, candles,
        kind=provider.symbol_kind(symbol),
        exchange_timezone=provider.exchange_timezone(symbol),
        tick=provider.price_tick(symbol, candles[-1].close) if candles else None,
        live=live,
        signal_bars=signal_bars,
    )


def candles_frame(candles: list[Candle]) -> pd.DataFrame:
    """Svíčky jako DataFrame pro indikátory (time v sekundách UTC, OHLCV)."""
    # Hotová pole numpy: pandas by typ každého seznamu odvozoval po prvcích
    return pd.DataFrame(
        {
            "time": np.array([candle.open_time // 1000 for candle in candles], dtype="int64"),
            "open": np.array([candle.open for candle in candles], dtype=float),
            "high": np.array([candle.high for candle in candles], dtype=float),
            "low": np.array([candle.low for candle in candles], dtype=float),
            "close": np.array([candle.close for candle in candles], dtype=float),
            "volume": np.array([candle.volume for candle in candles], dtype=float),
        },
        copy=False,
    )


def history_bars(indicator: Indicator, params: dict) -> int:
    """Kolik svíček historie stáhnout pro výpočet mimo graf (aspoň MIN_HISTORY_BARS)."""
    return max(indicator.required_bars(params), MIN_HISTORY_BARS)


def run_indicator(indicator: Indicator, params: dict, candles: list[Candle], ctx: Context) -> Result:
    """Spočítá jeden indikátor nad svíčkami (scanner, testy); chyby propouští volajícímu."""
    return indicator.compute(candles_frame(candles), params, ctx)


# ---------- payload pro JS graf ----------


def _points(times, values) -> list[dict]:
    """Spojí časy s hodnotami; NaN nahradí prázdným bodem jen s časem.

    Lightweight Charts NaN neumí; prázdný bod (whitespace) ale zachová stejný
    počet bodů jako mají svíčky, takže panely indikátorů sedí na hlavní graf
    i při synchronizaci podle logického indexu.
    """
    return [
        {"time": int(time)} if pd.isna(value) else {"time": int(time), "value": float(value)}
        for time, value in zip(times, values)
    ]


def plot_defaults(line: Line, color: str) -> dict:
    """Výchozí vzhled výstupu indikátoru (řádek záložky Style) podle jeho deklarace.

    Parametry:
        line: výstup indikátoru (Line).
        color: barva instance (pro výstup bez vlastní barvy).

    Vrací {"visible", "color", "width", "lineStyle", "type", "priceLine"};
    histogram bez vlastní barvy má color None (barví se podle znaménka).
    """
    options = line.options or {}
    plot_type = line.type if line.type in PLOT_TYPES else "line"
    width = options.get("lineWidth", 1)
    return {
        "visible": True,
        "color": line.color if PLOT_SERIES.get(plot_type) == "histogram" else line.color or color,
        "width": width if width in PLOT_WIDTHS else 1,
        "lineStyle": LINE_STYLE_NAMES.get(options.get("lineStyle", LINE_SOLID), "solid"),
        "type": plot_type,
        "priceLine": False,
    }


def resolve_plot(line: Line, color: str, changes: Optional[dict]) -> dict:
    """Vzhled výstupu: výchozí podle deklarace (plot_defaults) + změny ze záložky Style.

    Parametry:
        line: výstup indikátoru.
        color: barva instance.
        changes: uložené změny výstupu (normalize_plot_style) nebo None.
    """
    return {**plot_defaults(line, color), **(changes or {})}


def _plot_values(values, plot_type: str):
    """Hodnoty výstupu podle druhu vykreslení: mezery uvnitř řady přemostí čára a plocha
    (lineárně) i schodovitá čára (předchozí hodnotou); začátek a konec bez hodnot zůstane prázdný.
    """
    if plot_type not in LINEAR_BRIDGED_PLOT_TYPES + STEP_BRIDGED_PLOT_TYPES:
        return values
    series = pd.Series(values, dtype="float64")
    # Řada bez mezer (běžný případ při živém přepočtu) se nepřepočítává
    if not series.isna().any():
        return series
    if plot_type in LINEAR_BRIDGED_PLOT_TYPES:
        return series.interpolate(limit_area="inside")
    # Předchozí hodnota jen do poslední platné hodnoty (konec řady zůstane prázdný)
    return series.ffill().where(series.bfill().notna())


def _series_payload(line: Line, plot: dict, instance_color: str, times, labels_on_scale: bool) -> dict:
    """Jedna série pro JS graf podle vzhledu výstupu (záložka Style).

    Parametry:
        line: výstup indikátoru.
        plot: vzhled výstupu (plot_defaults + změny uživatele).
        instance_color: barva instance (výstup bez barvy, který není histogram).
        times: časy svíček v s UTC.
        labels_on_scale: popisek poslední hodnoty na cenové ose (Labels on price scale).

    Vrací {"name", "color", "type", "series", "visible", "options", "data"};
    name je přeložený název do legendy (klíčem vzhledu v záložce Style zůstává
    původní line.name), series je druh série Lightweight Charts ("line", "area",
    "histogram"), options její volby pro daný druh vykreslení.
    """
    plot_type = plot["type"]
    series_kind = PLOT_SERIES.get(plot_type, "line")
    bars = series_kind == "histogram"
    color = plot["color"] or (None if bars else instance_color)
    points = _points(times, _plot_values(line.values, plot_type))
    # Volby z deklarace výstupu (vlastní cenová osa, formát objemu, …); vzhled
    # ze záložky Style se nastaví nad nimi
    options: dict = {"priceLineVisible": plot["priceLine"], "lastValueVisible": labels_on_scale, **line.options}
    line_style = LINE_STYLE_VALUES[plot["lineStyle"]]
    if bars:
        if color:
            options["color"] = color
        else:
            # Barvy sloupců z deklarace (objem podle směru svíčky), jinak podle
            # znaménka; body jsou zarovnané se svíčkami, prázdné zůstanou bez barvy
            colors = line.colors
            if colors is None:
                colors = [UP_COLOR if point.get("value", 0) >= 0 else DOWN_COLOR for point in points]
            points = [
                {**point, "color": bar_color} if "value" in point else point
                for point, bar_color in zip(points, colors)
            ]
    elif series_kind == "area":
        # Plocha: čára s výplní k dolnímu okraji (výplň z barvy čáry dopočítá JS graf)
        options.update(lineColor=color, lineWidth=plot["width"], lineStyle=line_style)
    else:
        # Čáry a body: volby z deklarace výstupu, nad nimi vzhled ze záložky Style –
        # schodovitá čára (lineType 1), body bez čáry, kosočtverce schodovité čáry
        # jako body na čáře (Lightweight Charts kreslí body kulaté)
        options.update(
            color=color,
            lineWidth=plot["width"],
            lineStyle=line_style,
            lineType=1 if plot_type in STEP_PLOT_TYPES else 0,
            lineVisible=plot_type != "circles",
            pointMarkersVisible=plot_type in POINT_PLOT_TYPES,
            pointMarkersRadius=plot["width"] + (0.5 if plot_type == "circles" else 1.5),
        )
    return {
        "name": tr(line.name),
        "color": color,
        "type": plot_type,
        "series": series_kind,
        "visible": plot["visible"],
        "options": options,
        "data": points,
    }


def sample_candles(indicator: Indicator, params: dict) -> list[Candle]:
    """Umělé 1h svíčky pro výpočet indikátoru bez dat ze zdroje (záložka Style, testy).

    Parametry:
        indicator: indikátor.
        params: parametry instance (počet svíček se řídí i required_bars).
    """
    count = max(SAMPLE_BARS, indicator.required_bars(params) + 100)
    # Náhodná procházka s pevným semínkem (stejné výstupy při každém otevření)
    rng = random.Random(7)
    price = 100.0
    candles = []
    for index in range(count):
        open_price = price
        price = max(1.0, price * (1 + rng.gauss(0, 0.01)))
        high = max(open_price, price) * (1 + abs(rng.gauss(0, 0.003)))
        low = min(open_price, price) * (1 - abs(rng.gauss(0, 0.003)))
        candles.append(Candle(index * 3_600_000, open_price, high, low, price, rng.uniform(100, 1000)))
    return candles


def sample_lines(indicator: Indicator, params: dict) -> list[Line]:
    """Výstupy indikátoru pro záložku Style – výpočet nad umělými svíčkami.

    Záložka Style potřebuje znát výstupy (názvy, barvy, druhy) i na timeframu,
    kde se indikátor nepočítá; chyba výpočtu = žádné výstupy.

    Parametry:
        indicator: indikátor.
        params: parametry instance.
    """
    candles = sample_candles(indicator, params)
    try:
        return list(indicator.compute(candles_frame(candles), params, make_context("", "", "1h", candles)).lines)
    except Exception:
        logger.exception("Výstupy indikátoru %s pro záložku Style nelze zjistit", indicator.id)
        return []


def _table_payload(table: Table, group: str, pane_id: Optional[str]) -> dict:
    """Tabulka indikátoru pro JS graf (pane None = hlavní graf).

    Texty tabulky (nadpis, řádky, poznámky) se překládají až zde: pevné texty
    označené v indikátoru N_ se přeloží, ostatní (čísla, názvy trhů, texty
    sestavené už přeložené přes tr) projdou beze změny.
    """
    return {
        "group": group, "pane": pane_id, "title": tr(table.title),
        "rows": [[tr(str(label)), tr(str(value))] for label, value in table.rows],
        "position": table.position, "size": table.size, "color": normalize_color(table.color),
        "notes": [tr(str(note)) for note in table.notes] if table.notes_mode != "off" else [],
        "notesTitle": tr(table.notes_title), "notesMode": table.notes_mode,
    }


def _background_payload(times, colors) -> list[dict]:
    """Pozadí panelu jako body sloupcové série přes celou výšku (bez barvy = prázdný bod)."""
    return [
        {"time": int(time), "value": 1, "color": color} if color else {"time": int(time)}
        for time, color in zip(times, colors)
    ]


# Platné číslice cen a objemů profilů TPO v payloadu (kratší JSON bez ztráty přesnosti grafu)
PROFILE_DIGITS = 10


def _round(value: float, digits: int = PROFILE_DIGITS) -> float:
    """Číslo zaokrouhlené na digits platných číslic (68.52000000000001 → 68.52)."""
    return float(f"{value:.{digits}g}")


def _profile_payload(profile: Profile, group: str) -> dict:
    """Profil TPO pro JS graf (popisky úrovní se překládají až zde)."""

    def level(item: ProfileLevel) -> dict:
        return {"price": _round(item.price), "color": item.color, "label": tr(item.label), "end": item.end,
                "style": item.style}

    return {
        "group": group, "start": int(profile.start), "end": int(profile.end),
        "rowLow": _round(profile.row_low), "rowHeight": _round(profile.row_height),
        "blockRows": [list(rows) for rows in profile.block_rows],
        "blockTimes": profile.block_times, "blockSeconds": profile.block_seconds,
        "colors": profile.block_colors,
        "valueArea": list(profile.value_area), "poc": profile.poc,
        "levels": [level(item) for item in profile.levels],
        "zones": [{"low": _round(zone.low), "high": _round(zone.high), "color": zone.color, "end": zone.end}
                  for zone in profile.zones],
        "initialBalance": [_round(price) for price in profile.initial_balance] if profile.initial_balance else None,
        "volumes": [_round(volume, 4) for volume in profile.volumes] if profile.volumes else None,
        "volumeValueArea": list(profile.volume_value_area) if profile.volume_value_area else None,
        "volumeLevels": [level(item) for item in profile.volume_levels],
    }


def _finite(*values: float) -> bool:
    return all(isinstance(value, (int, float)) and math.isfinite(value) for value in values)


def compute_indicators(indicators: list[dict], candles: list[Candle], ctx: Optional[Context] = None,
                       signals: Optional[dict] = None) -> dict:
    """Spočítá aktivní instance indikátorů; vrací payload pro JS graf.

    overlays = čáry přes hlavní graf, panes = samostatné panely s úrovněmi
    (a pozadím background), segments / markers = úsečky a značky indikátorů
    v hlavním grafu, profiles = profily TPO v hlavním grafu (vzhled ve skupině
    jako profileStyle), tables = tabulky indikátorů (v panelu nebo v hlavním grafu),
    groups = jedna položka na instanci pro legendu (název, viditelnost,
    panel, signals = lze nastavit alert na signál). Instance bez dat, nenačteného indikátoru, s chybou výpočtu
    nebo skrytá na timeframu grafu (záložka Visibility, ctx.timeframe) v legendě zůstane, jen bez čar;
    úsečky se vynechají při vypnutých Lines, tabulky při vypnutých Tables (záložka Style).

    Parametry:
        indicators: instance [{"id", "kind", "params", "visible"?, "color"?}].
        candles: svíčky vzestupně podle času.
        ctx: informace o instrumentu (None = prázdný kontext).
        signals: slovník, do kterého se doplní signály spočítaných instancí
            {id instance: [Signal]} (graf je předává scanneru); None = nesbírat.
    """
    overlays: list[dict] = []
    panes: list[dict] = []
    groups: list[dict] = []
    segments: list[dict] = []
    markers: list[dict] = []
    tables: list[dict] = []
    profiles: list[dict] = []
    ctx = ctx or Context()
    df = candles_frame(candles)

    for index, spec in enumerate(indicators):
        indicator = get_indicator(spec["kind"])
        color = indicator_color(spec, index)
        style = normalize_indicator_style(spec.get("style"))
        title = indicator_title(spec, style)
        # Skupina pro legendu: přesnost a zobrazení hodnot podle Output values (záložka Style)
        group = {"id": spec["id"], "title": title, "visible": spec.get("visible", True) is not False, "pane": None,
                 "signals": bool(indicator and indicator.has_signals), "precision": style["precision"],
                 "values": style["values_in_status"]}
        groups.append(group)
        if indicator is None or not candles or not timeframe_visible(spec.get("visibility"), ctx.timeframe):
            continue
        try:
            result = indicator.compute(df, spec["params"], ctx)
        except Exception:
            # Chyba výpočtu jedné instance (degenerovaná data, chyba v indikátoru)
            # nesmí shodit načtení grafu – instance zůstane v legendě bez čar
            logger.exception("Výpočet indikátoru %s selhal", spec["kind"])
            group["title"] = tr("{title} (chyba výpočtu)").format(title=title)
            continue
        if signals is not None:
            signals[spec["id"]] = list(result.signals)
        # Vzhled každého výstupu: výchozí podle deklarace + změny ze záložky Style
        payloads = [
            _series_payload(line, resolve_plot(line, color, style["plots"].get(line.name)), color, df["time"],
                            style["labels_on_scale"])
            for line in result.lines
        ]
        pane_id = None
        if payloads and not indicator.overlay:
            pane_id = f"pane-{spec['id']}"
            group["pane"] = pane_id
            pane = {"paneId": pane_id, "group": spec["id"], "kind": spec["kind"], "title": title,
                    "series": payloads, "levels": list(result.levels), "precision": style["precision"]}
            # Pozadí panelu (bgcolor) jen se stejným počtem hodnot jako svíčky
            if result.background is not None and len(result.background) == len(df):
                pane["background"] = _background_payload(df["time"], result.background)
            panes.append(pane)
        else:
            overlays.extend({**payload, "group": spec["id"]} for payload in payloads)
        # Tabulky jen se zapnutými Tables (záložka Style)
        if style["tables"]:
            tables.extend(_table_payload(table, spec["id"], pane_id) for table in result.tables)
        # Úsečky jen se zapnutými Lines (záložka Style) a s platnými souřadnicemi
        if style["lines"]:
            segments.extend(
                {"group": spec["id"], "time1": int(seg.time1), "price1": float(seg.price1),
                 "time2": int(seg.time2), "price2": float(seg.price2),
                 "color": seg.color, "width": seg.width, "style": seg.style}
                for seg in result.segments
                if _finite(seg.time1, seg.price1, seg.time2, seg.price2)
            )
        markers.extend(
            {"group": spec["id"], "time": int(marker.time), "position": marker.position,
             "shape": marker.shape, "color": marker.color, "text": marker.text}
            for marker in result.markers
        )
        # Profily TPO v hlavním grafu, jejich společný vzhled ve skupině instance
        if result.profiles:
            group["profileStyle"] = asdict(result.profile_style)
            profiles.extend(_profile_payload(profile, spec["id"]) for profile in result.profiles)

    return {"overlays": overlays, "panes": panes, "groups": groups, "segments": segments, "markers": markers,
            "tables": tables, "profiles": profiles}


def tail_payload(payload: dict, points: int = TAIL_POINTS) -> dict:
    """Zkrátí payload na poslední body sérií (příznak "tail" pro JS graf).

    Úsečky, značky, tabulky a profily TPO se posílají celé – po každém
    přepočtu se mohou změnit i starší (nový signál, protnutá úroveň, jiná
    Auto výška řádků).
    """
    return {
        "tail": True,
        "overlays": [{**overlay, "data": overlay["data"][-points:]} for overlay in payload["overlays"]],
        "panes": [
            {**pane, "series": [{**series, "data": series["data"][-points:]} for series in pane["series"]],
             **({"background": pane["background"][-points:]} if "background" in pane else {})}
            for pane in payload["panes"]
        ],
        "segments": payload["segments"],
        "markers": payload["markers"],
        "tables": payload["tables"],
        "profiles": payload["profiles"],
    }
