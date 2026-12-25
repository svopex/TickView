"""Uložená rozložení (Save layout / Open layout jako v TradingView).

Uložené rozložení je pojmenovaná kopie celé konfigurace rozložení grafů
(rozložení, synchronizace, aktivní graf a stav každého grafu – symbol,
timeframe, typ grafu, indikátory, zobrazení). Rozložení lze rychle přepínat; jedno je
vždy aktivní. Se zapnutým automatickým ukládáním (Autosave) se do aktivního
rozložení průběžně ukládá každá změna, jinak až příkazem Save layout.

Každé rozložení má stálé id (přejmenování ho nemění), ke kterému patří kresby
v databázi – kresby jednoho symbolu jsou tak v každém rozložení samostatné.

Úložiště je JSON {"active": název, "autosave": bool, "items": [...]} v nastavení
pod klíčem SAVED_LAYOUTS_KEY. Modul obsahuje jen čisté funkce – funkce měnící
úložiště vrací nový slovník a vstup nemění.
"""

import json
import re
import uuid

from tickview.i18n import N_, plural, tr
from tickview.logic.layouts import normalize_layout
from tickview.logic.styles import clean_name

# Klíč nastavení s uloženými rozloženími
SAVED_LAYOUTS_KEY = "saved_layouts"
# Kolik naposledy použitých rozložení ukazuje nabídka
RECENT_LAYOUTS = 8
# Platné id rozložení (hex z new_layout_id; jiné hodnoty se nahradí novým id)
_LAYOUT_ID_PATTERN = re.compile(r"^[0-9a-f]{8,32}$")


def new_layout_id() -> str:
    """Nové náhodné id rozložení (12 hex znaků)."""
    return uuid.uuid4().hex[:12]


def _used_at(value) -> int:
    """Čas posledního použití v ms (neplatná hodnota = 0); bool jako čas nepřijmeme."""
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _same_name(first: str, second: str | None) -> bool:
    """Názvy rozložení se porovnávají bez ohledu na velikost písmen."""
    return first.lower() == (second or "").lower()


def _normalize_saved_layout(data) -> dict | None:
    """Zkontroluje jedno uložené rozložení; neplatné (bez názvu) vrátí jako None.

    Parametry:
        data: {"name", "config": konfigurace rozložení, "used_at"?, "id"?}
            (chybějící nebo neplatné id = nové id).
    """
    if not isinstance(data, dict):
        return None
    name = clean_name(data.get("name"))
    if not name:
        return None
    layout_id = data.get("id")
    if not isinstance(layout_id, str) or not _LAYOUT_ID_PATTERN.match(layout_id):
        layout_id = new_layout_id()
    return {
        "name": name, "config": normalize_layout(data.get("config")), "used_at": _used_at(data.get("used_at")),
        "id": layout_id,
    }


def load_saved_layouts(raw: str | None, current: dict, now_ms: int = 0) -> dict:
    """Načte uložená rozložení z JSON nastavení.

    Bez uložených rozložení (první spuštění) vznikne jedno výchozí s aktuální
    konfigurací. Neplatný název aktivního rozložení nahradí naposledy použité.

    Parametry:
        raw: JSON z nastavení (může být None nebo poškozený).
        current: aktuální konfigurace rozložení (normalize_layout).
        now_ms: čas vytvoření výchozího rozložení.
    """
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    # Rozložení se stejným názvem se nezdvojí – platí první výskyt
    items: list[dict] = []
    seen_ids: set[str] = set()
    for item in data.get("items") if isinstance(data.get("items"), list) else []:
        layout = _normalize_saved_layout(item)
        # Stejný název ani stejné id se nezdvojí (kopie by sdílela kresby)
        if layout and not find_saved_layout(items, layout["name"]) and layout["id"] not in seen_ids:
            items.append(layout)
            seen_ids.add(layout["id"])
    if not items:
        items = [{"name": tr("Výchozí"), "config": normalize_layout(current), "used_at": now_ms, "id": new_layout_id()}]
    active = find_saved_layout(items, data.get("active")) or recent_saved_layouts(items, 1)[0]
    return {"active": active["name"], "autosave": bool(data.get("autosave", True)), "items": items}


def dump_saved_layouts(store: dict) -> str:
    """JSON úložiště rozložení k zápisu do nastavení."""
    return json.dumps(store)


def find_saved_layout(items: list[dict], name: str | None) -> dict | None:
    """Uložené rozložení daného názvu (bez ohledu na velikost písmen), nebo None."""
    return next((item for item in items if _same_name(item["name"], name)), None)


def active_saved_layout(store: dict) -> dict:
    """Aktivní uložené rozložení (load_saved_layouts zaručuje, že existuje)."""
    return find_saved_layout(store["items"], store["active"]) or store["items"][0]


def store_layout_config(store: dict, config: dict) -> dict:
    """Uloží konfiguraci do aktivního rozložení (Save layout, Autosave)."""
    items = [
        {**item, "config": normalize_layout(config)} if _same_name(item["name"], store["active"]) else item
        for item in store["items"]
    ]
    return {**store, "items": items}


def add_saved_layout(store: dict, name: str, config: dict, now_ms: int, overwrite: bool = False) -> dict:
    """Přidá rozložení (Create new layout, Make a copy) a udělá ho aktivním.

    Parametry:
        store: dosavadní úložiště.
        name: název (očistí se přes clean_name; neplatný vyhodí ValueError).
        config: konfigurace rozložení.
        now_ms: čas vytvoření (řazení naposledy použitých).
        overwrite: obsazený název přepíše existující rozložení (kopie do
            existujícího rozložení); bez něj obsazený název vyhodí ValueError.
    """
    clean = clean_name(name)
    if not clean:
        raise ValueError(tr("Neplatný název rozložení."))
    existing = find_saved_layout(store["items"], clean)
    if existing and not overwrite:
        raise ValueError(tr("Rozložení „{name}“ už existuje.").format(name=clean))
    # Přepsané rozložení si ponechá svůj název (velikost písmen), id i místo v seznamu
    layout = {
        "name": existing["name"] if existing else clean, "config": normalize_layout(config), "used_at": now_ms,
        "id": existing["id"] if existing else new_layout_id(),
    }
    if existing:
        items = [layout if item is existing else item for item in store["items"]]
    else:
        items = [*store["items"], layout]
    return {**store, "items": items, "active": layout["name"]}


def rename_saved_layout(store: dict, old_name: str, new_name: str) -> dict:
    """Přejmenuje rozložení; neplatný nebo obsazený nový název vyhodí ValueError.

    Změna jen velikosti písmen téhož rozložení je povolená.
    """
    clean = clean_name(new_name)
    if not clean:
        raise ValueError(tr("Neplatný název rozložení."))
    existing = find_saved_layout(store["items"], clean)
    if existing and not _same_name(existing["name"], old_name):
        raise ValueError(tr("Rozložení „{name}“ už existuje.").format(name=clean))
    items = [{**item, "name": clean} if _same_name(item["name"], old_name) else item for item in store["items"]]
    active = clean if _same_name(store["active"], old_name) else store["active"]
    return {**store, "items": items, "active": active}


def delete_saved_layout(store: dict, name: str) -> dict:
    """Smaže rozložení; aktivní rozložení smazat nelze (vyhodí ValueError)."""
    if _same_name(store["active"], name):
        raise ValueError(tr("Aktivní rozložení nelze smazat."))
    return {**store, "items": [item for item in store["items"] if not _same_name(item["name"], name)]}


def activate_saved_layout(store: dict, name: str, now_ms: int) -> dict:
    """Udělá rozložení aktivním a zapíše čas použití; neznámý název vyhodí ValueError."""
    target = find_saved_layout(store["items"], name)
    if not target:
        raise ValueError(tr("Rozložení „{name}“ neexistuje.").format(name=name))
    items = [{**item, "used_at": now_ms} if item is target else item for item in store["items"]]
    return {**store, "items": items, "active": target["name"]}


def recent_saved_layouts(items: list[dict], limit: int = RECENT_LAYOUTS) -> list[dict]:
    """Naposledy použitá rozložení, nejnovější první (stejný čas = podle názvu)."""
    return sorted(items, key=lambda item: (-item["used_at"], item["name"].lower()))[:limit]


def describe_saved_layout(layout: dict) -> str:
    """Popis rozložení do nabídky: symbol a timeframe aktivního grafu, počet grafů.

    Např. „BTCUSDT, 1h“ nebo „BTCUSDT, 1h · 4 grafy“.
    """
    config = layout["config"]
    pane = config["panes"][config["active"]]
    # Symbol bez zdroje (zdroj:symbol) – jako v TradingView
    text = f"{pane['symbol'].partition(':')[2]}, {pane['timeframe']}"
    count = len(config["panes"])
    if count == 1:
        return text
    return text + " · " + plural(count, N_("graf"), N_("grafy"), N_("grafů"))
