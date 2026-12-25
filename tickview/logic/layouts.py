"""Rozložení více grafů v okně (Layout setup jako v TradingView) a synchronizace mezi nimi.

Rozložení určuje počet grafů a jejich uspořádání (vzhled řeší CSS třída
„layout-<id>“ v style.css). Uložená konfigurace drží rozložení, volby
synchronizace, aktivní graf a stav každého grafu (symbol, timeframe, typ
grafu, indikátory, časové pásmo, seance a ceny ADJ / TRD). Modul obsahuje jen čisté funkce – ukládání řeší UI.
"""

import json

from tickview.i18n import N_
from tickview.indicators.compute import new_indicator, normalize_indicators
from tickview.logic.dividends import DIVIDENDS_ADJUSTED, DIVIDENDS_TRADED
from tickview.logic.sessions import DEFAULT_TIMEZONE, SESSION_RTH, SESSIONS, normalize_timezone
from tickview.logic.styles import TIMEFRAMES, normalize_chart_type

# Rozložení po řádcích nabídky podle počtu grafů: (počet, [(id, popis)]);
# id je zároveň přípona CSS třídy layout-<id>
LAYOUT_SECTIONS: list[tuple[int, list[tuple[str, str]]]] = [
    (1, [("1", N_("1 graf"))]),
    (2, [("2v", N_("2 vedle sebe")), ("2h", N_("2 pod sebou"))]),
    (
        3,
        [
            ("3v", N_("3 vedle sebe")),
            ("3h", N_("3 pod sebou")),
            ("3l", N_("1 vlevo, 2 vpravo")),
            ("3r", N_("2 vlevo, 1 vpravo")),
            ("3t", N_("1 nahoře, 2 dole")),
            ("3b", N_("2 nahoře, 1 dole")),
        ],
    ),
    (
        4,
        [
            ("4", "2 × 2"),
            ("4v", N_("4 vedle sebe")),
            ("4h", N_("4 pod sebou")),
            ("4l", N_("1 vlevo, 3 vpravo")),
            ("4r", N_("3 vlevo, 1 vpravo")),
            ("4t", N_("1 nahoře, 3 dole")),
            ("4b", N_("3 nahoře, 1 dole")),
        ],
    ),
    (
        5,
        [
            ("5t", N_("2 nahoře, 3 dole")),
            ("5b", N_("3 nahoře, 2 dole")),
            ("5l", N_("1 vlevo, 4 vpravo")),
            ("5v", N_("5 vedle sebe")),
        ],
    ),
    (6, [("6", "3 × 2"), ("6r", "2 × 3"), ("6v", N_("6 vedle sebe"))]),
    (7, [("7", N_("3 nahoře, 4 dole"))]),
    (8, [("8", "4 × 2"), ("8r", "2 × 4")]),
    (9, [("9", "3 × 3")]),
    (10, [("10", "5 × 2")]),
    (12, [("12", "4 × 3"), ("12r", "3 × 4")]),
    (14, [("14", "7 × 2")]),
    (16, [("16", "4 × 4")]),
]
# Rozložení → počet grafů
LAYOUTS: dict[str, int] = {layout_id: count for count, items in LAYOUT_SECTIONS for layout_id, _ in items}
DEFAULT_LAYOUT = "1"

# Volby synchronizace (jako „Sync in layout“ v TradingView) s popisky a nápovědou
SYNC_OPTIONS: dict[str, tuple[str, str]] = {
    "symbol": ("Symbol", N_("Změna symbolu v aktivním grafu se projeví ve všech grafech rozložení.")),
    "interval": ("Interval", N_("Změna timeframu v aktivním grafu se projeví ve všech grafech rozložení.")),
    "crosshair": ("Crosshair", N_("Crosshair se ukazuje ve stejném čase ve všech grafech.")),
    "time": ("Time", N_("Posun grafu v čase posune ostatní grafy na stejné místo (pravý okraj).")),
    "date_range": ("Date range", N_("Ostatní grafy převezmou celý viditelný časový rozsah (posun i přiblížení).")),
}

# Klíč nastavení s konfigurací rozložení (JSON)
LAYOUT_SETTINGS_KEY = "layout"

# Výchozí symbol a timeframe grafu bez uložené konfigurace
DEFAULT_SYMBOL = "binance:BTCUSDT"
DEFAULT_TIMEFRAME = "1h"

# Zobrazení grafu ze stavové lišty: časové pásmo, obchodní seance a ceny
# upravené o dividendy; výchozí hodnoty = nový graf bez uložené konfigurace
DEFAULT_VIEW: dict[str, str] = {
    "timezone": DEFAULT_TIMEZONE, "session": SESSION_RTH, "dividends": DIVIDENDS_TRADED,
}
# Synchronizace rozložení: volby nabídky Layout setup a volby stavové lišty
# („Použít na všechny grafy“ v nabídce času, seance a dividend)
DEFAULT_SYNC: dict[str, bool] = {key: False for key in (*SYNC_OPTIONS, *DEFAULT_VIEW)}


def normalize_view(data: dict) -> dict:
    """Zobrazení grafu ze stavu grafu (klíče DEFAULT_VIEW); chybějící a neplatné hodnoty = výchozí."""
    source = {**DEFAULT_VIEW, **data}
    return {
        "timezone": normalize_timezone(source["timezone"]),
        "session": source["session"] if source["session"] in SESSIONS else DEFAULT_VIEW["session"],
        "dividends": DIVIDENDS_ADJUSTED if source["dividends"] == DIVIDENDS_ADJUSTED else DIVIDENDS_TRADED,
    }


def apply_page_view(layouts: list[dict], view: dict) -> None:
    """Nastaví zobrazení všem grafům rozložení.

    Jednorázová migrace: časové pásmo a seance bývaly nastavením celé
    stránky, teď patří ke grafu.

    Parametry:
        layouts: normalizované konfigurace rozložení (mění se).
        view: dosavadní nastavení stránky {"timezone", "session"} (může být neúplné).
    """
    for layout in layouts:
        for pane in layout["panes"]:
            pane.update(normalize_view({**pane, **view}))


def normalize_pane(data, fallback: dict | None = None) -> dict:
    """Stav jednoho grafu rozložení s doplněnými výchozími hodnotami.

    Parametry:
        data: {"symbol": "zdroj:symbol", "timeframe", "chart_type", "indicators": [...],
            "timezone", "session", "dividends"} – může být neúplný nebo poškozený.
        fallback: hodnoty, které se použijí místo chybějících (typicky aktivní
            graf při přidání nového grafu do rozložení).
    """
    source = data if isinstance(data, dict) else {}
    base = fallback or {}
    symbol = source.get("symbol")
    if not (isinstance(symbol, str) and ":" in symbol):
        symbol = base.get("symbol") or DEFAULT_SYMBOL
    timeframe = source.get("timeframe")
    if timeframe not in TIMEFRAMES:
        timeframe = base.get("timeframe") if base.get("timeframe") in TIMEFRAMES else DEFAULT_TIMEFRAME
    chart_type = normalize_chart_type(source.get("chart_type") or base.get("chart_type"))
    # Indikátory projdou stejnou kontrolou jako uložené indikátory jednoho grafu
    raw_indicators = source.get("indicators") if isinstance(source.get("indicators"), list) else base.get("indicators")
    indicators = normalize_indicators(raw_indicators)
    return {
        "symbol": symbol, "timeframe": timeframe, "chart_type": chart_type, "indicators": indicators,
        **normalize_view({**base, **source}),
    }


def normalize_layout(data, legacy: dict | None = None) -> dict:
    """Konfigurace rozložení s platným id, synchronizací, aktivním grafem a grafy.

    Počet grafů vždy odpovídá rozložení: chybějící se doplní kopií prvního
    grafu, přebývající se zahodí.

    Parametry:
        data: uložená konfigurace {"layout", "sync", "active", "panes"} (může být None).
        legacy: stav jediného grafu ze starších nastavení (poslední symbol,
            timeframe, typ grafu, indikátory) pro první spuštění s rozložením.
    """
    source = data if isinstance(data, dict) else {}
    layout_id = source.get("layout") if source.get("layout") in LAYOUTS else DEFAULT_LAYOUT
    count = LAYOUTS[layout_id]
    raw_sync = source.get("sync") if isinstance(source.get("sync"), dict) else {}
    sync = {key: bool(raw_sync.get(key, default)) for key, default in DEFAULT_SYNC.items()}
    raw_panes = source.get("panes") if isinstance(source.get("panes"), list) else []
    first = normalize_pane(raw_panes[0] if raw_panes else legacy)
    panes = [first] + [normalize_pane(raw_panes[index] if index < len(raw_panes) else None, first) for index in range(1, count)]
    active = source.get("active")
    # bool je podtřída int – True/False jako index nepřijmeme
    if not isinstance(active, int) or isinstance(active, bool) or not 0 <= active < count:
        active = 0
    return {"layout": layout_id, "sync": sync, "active": active, "panes": panes}


def load_layout(raw: str | None, legacy: dict | None = None) -> dict:
    """Načte konfiguraci rozložení z JSON nastavení (viz normalize_layout)."""
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        data = None
    return normalize_layout(data, legacy)


def add_volume_indicator(layout: dict) -> bool:
    """Přidá indikátor Volume na začátek indikátorů grafů rozložení, které ho nemají.

    Jednorázová migrace: objem býval nastavením grafu (show_volume), teď je
    to indikátor. Vrací True, když se rozložení změnilo (je potřeba ho uložit).
    """
    changed = False
    for pane in layout["panes"]:
        if not any(spec["kind"] == "volume" for spec in pane["indicators"]):
            pane["indicators"].insert(0, new_indicator("volume"))
            changed = True
    return changed


def resize_panes(panes: list[dict], layout_id: str, active: int) -> list[dict]:
    """Grafy pro nové rozložení: stávající zůstanou, nové převezmou stav aktivního grafu.

    Parametry:
        panes: dosavadní stavy grafů.
        layout_id: nové rozložení (neznámé = jeden graf).
        active: index aktivního grafu (vzor pro nově přidané grafy).
    """
    count = LAYOUTS.get(layout_id, 1)
    template = panes[active] if 0 <= active < len(panes) else (panes[0] if panes else normalize_pane(None))
    kept = [dict(pane) for pane in panes[:count]]
    # Nový graf je kopie aktivního bez indikátorů (jako v TradingView –
    # indikátory patří ke konkrétnímu grafu)
    extra = {**normalize_pane(template), "indicators": []}
    return kept + [dict(extra) for _ in range(count - len(kept))]
