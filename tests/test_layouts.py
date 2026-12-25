"""Testy rozložení více grafů, viditelnosti kreseb, stylu textu a šablon indikátorů."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from tests import STATIC_CSS
from tickview.logic.cache import KlineCache
from tickview.logic.indicator_templates import (
    delete_indicator_template,
    describe_indicator_template,
    favorite_indicator_templates,
    find_indicator_template,
    load_indicator_templates,
    recent_indicator_templates,
    save_indicator_template,
    template_indicators,
    update_indicator_template,
)
from tickview.indicators.compute import new_indicator
from tickview.logic.layouts import (
    DEFAULT_SYNC,
    DEFAULT_VIEW,
    LAYOUT_SECTIONS,
    LAYOUTS,
    add_volume_indicator,
    apply_page_view,
    load_layout,
    normalize_layout,
    resize_panes,
)
from tickview.logic.saved_layouts import (
    activate_saved_layout,
    active_saved_layout,
    add_saved_layout,
    delete_saved_layout,
    describe_saved_layout,
    dump_saved_layouts,
    load_saved_layouts,
    recent_saved_layouts,
    rename_saved_layout,
    store_layout_config,
)
from tickview.logic.styles import (
    TIMEFRAMES,
    drawing_visible,
    next_theme,
    normalize_drawing_style,
    normalize_text_options,
    normalize_theme,
    normalize_visibility,
    timeframe_unit,
)


class SavedLayoutsTest(unittest.TestCase):
    """Uložená rozložení: výchozí rozložení, přidání, přejmenování, smazání, přepnutí."""

    def setUp(self) -> None:
        self.current = normalize_layout({"layout": "2v", "panes": [{"symbol": "yahoo:AAPL", "timeframe": "1D"}]})
        self.store = load_saved_layouts(None, self.current, now_ms=5)

    def test_default_layout_from_current(self) -> None:
        # První spuštění: jedno aktivní rozložení s aktuální konfigurací, Autosave zapnutý
        self.assertEqual(len(self.store["items"]), 1)
        self.assertTrue(self.store["autosave"])
        self.assertEqual(active_saved_layout(self.store)["config"], self.current)
        # Poškozený JSON se chová jako žádné uložené rozložení
        self.assertEqual(load_saved_layouts("{", self.current)["items"][0]["config"], self.current)

    def test_round_trip_and_duplicates(self) -> None:
        # Uložení a načtení zachová obsah; duplicitní název (jiná velikost písmen) se zahodí
        store = add_saved_layout(self.store, "Forex", self.current, now_ms=10)
        raw = json.loads(dump_saved_layouts(store))
        raw["items"].append({"name": "forex", "config": None})
        raw["active"] = "neexistuje"
        loaded = load_saved_layouts(json.dumps(raw), self.current)
        self.assertEqual([item["name"] for item in loaded["items"]], [self.store["active"], "Forex"])
        # Neplatný aktivní název nahradí naposledy použité rozložení
        self.assertEqual(loaded["active"], "Forex")

    def test_add_rename_delete(self) -> None:
        store = add_saved_layout(self.store, "  Akcie  US ", self.current, now_ms=10)
        self.assertEqual(store["active"], "Akcie US")
        with self.assertRaises(ValueError):
            add_saved_layout(store, "akcie us", self.current, now_ms=11)
        with self.assertRaises(ValueError):
            add_saved_layout(store, "   ", self.current, now_ms=11)
        # Kopie do existujícího rozložení (overwrite) ho přepíše a udělá aktivním;
        # název i místo v seznamu zůstanou
        copied = add_saved_layout(store, self.store["active"].upper(), normalize_layout(None), now_ms=12, overwrite=True)
        self.assertEqual(copied["active"], self.store["active"])
        self.assertEqual([item["name"] for item in copied["items"]], [self.store["active"], "Akcie US"])
        self.assertEqual(active_saved_layout(copied)["config"], normalize_layout(None))
        # Přejmenování aktivního rozložení přejmenuje i aktivní; jen velikost písmen je povolená
        store = rename_saved_layout(store, "Akcie US", "akcie us")
        self.assertEqual(store["active"], "akcie us")
        with self.assertRaises(ValueError):
            rename_saved_layout(store, "akcie us", self.store["active"])
        # Aktivní rozložení smazat nelze, jiné ano
        with self.assertRaises(ValueError):
            delete_saved_layout(store, "AKCIE US")
        store = delete_saved_layout(store, self.store["active"])
        self.assertEqual([item["name"] for item in store["items"]], ["akcie us"])

    def test_layout_ids(self) -> None:
        # Každé rozložení má stálé id: zachová ho uložení, přejmenování i přepsání kopií
        store = add_saved_layout(self.store, "Akcie", self.current, now_ms=10)
        ids = [item["id"] for item in store["items"]]
        self.assertEqual(len(set(ids)), 2)
        loaded = load_saved_layouts(dump_saved_layouts(store), self.current)
        self.assertEqual([item["id"] for item in loaded["items"]], ids)
        self.assertEqual(rename_saved_layout(store, "Akcie", "US")["items"][1]["id"], ids[1])
        copied = add_saved_layout(store, "akcie", normalize_layout(None), now_ms=11, overwrite=True)
        self.assertEqual(copied["items"][1]["id"], ids[1])
        # Starší úložiště bez id (nebo s neplatným) dostane nové id; stejné id se nezdvojí
        raw = json.loads(dump_saved_layouts(store))
        raw["items"][0].pop("id")
        raw["items"][1]["id"] = "zz"
        raw["items"].append({"name": "Kopie", "config": None, "id": raw["items"][0].get("id", "abcdef12")})
        raw["items"].append({"name": "Dvojče", "config": None, "id": "abcdef12"})
        raw["items"].append({"name": "Trojče", "config": None, "id": "abcdef12"})
        migrated = load_saved_layouts(json.dumps(raw), self.current)["items"]
        self.assertEqual(len({item["id"] for item in migrated}), len(migrated))
        self.assertNotIn("Trojče", [item["name"] for item in migrated])

    def test_activate_store_and_recent(self) -> None:
        store = add_saved_layout(self.store, "Krypto", normalize_layout(None), now_ms=10)
        # Uložení konfigurace mění jen aktivní rozložení
        changed = normalize_layout({"layout": "4", "panes": [{"symbol": "binance:ETHUSDT"}]})
        store = store_layout_config(store, changed)
        self.assertEqual(active_saved_layout(store)["config"], changed)
        self.assertEqual(store["items"][0]["config"], self.current)
        # Přepnutí zapíše čas použití – rozložení je první v naposledy použitých
        store = activate_saved_layout(store, self.store["active"].upper(), now_ms=20)
        self.assertEqual(store["active"], self.store["active"])
        self.assertEqual([item["name"] for item in recent_saved_layouts(store["items"])], [self.store["active"], "Krypto"])
        with self.assertRaises(ValueError):
            activate_saved_layout(store, "neexistuje", now_ms=30)
        # Vstupní úložiště se nemění
        self.assertEqual(len(self.store["items"]), 1)

    def test_describe(self) -> None:
        # Symbol bez zdroje a timeframe aktivního grafu, počet grafů jen u více grafů
        layout = active_saved_layout(self.store)
        self.assertTrue(describe_saved_layout(layout).startswith("AAPL, 1D · 2 "))
        single = {"config": normalize_layout({"panes": [{"symbol": "yahoo:MSFT", "timeframe": "1h"}]})}
        self.assertEqual(describe_saved_layout(single), "MSFT, 1h")


class LayoutTest(unittest.TestCase):
    """Konfigurace rozložení: kontrola, doplnění grafů, změna počtu grafů."""

    def test_layout_ids_have_css(self) -> None:
        # Každé rozložení má v style.css svou třídu mřížky (jinak by se grafy nerozložily)
        css = STATIC_CSS.read_text()
        for layout_id in LAYOUTS:
            self.assertIn(f".layout-{layout_id} ", css.replace(",", " ").replace("{", " {"), layout_id)
        # Počty v sekcích nabídky odpovídají rozložením
        for count, items in LAYOUT_SECTIONS:
            for layout_id, _ in items:
                self.assertEqual(LAYOUTS[layout_id], count)
        self.assertEqual(max(LAYOUTS.values()), 16)

    def test_normalize_layout_from_legacy(self) -> None:
        # Bez uložené konfigurace: jeden graf ze starších nastavení
        legacy = {"symbol": "yahoo:AAPL", "timeframe": "5m", "chart_type": "line", "indicators": [new_indicator("rsi")]}
        layout = load_layout(None, legacy)
        self.assertEqual(layout["layout"], "1")
        self.assertEqual(len(layout["panes"]), 1)
        self.assertEqual(layout["panes"][0]["symbol"], "yahoo:AAPL")
        self.assertEqual(layout["panes"][0]["timeframe"], "5m")
        self.assertEqual(layout["panes"][0]["chart_type"], "line")
        self.assertEqual(layout["panes"][0]["indicators"][0]["kind"], "rsi")
        self.assertEqual(layout["sync"], DEFAULT_SYNC)
        self.assertFalse(any(layout["sync"].values()))

    def test_add_volume_indicator(self) -> None:
        # Migrace objemu: Volume na začátek indikátorů grafů, které ho nemají;
        # druhé volání už rozložení nemění
        layout = load_layout(None, {"symbol": "yahoo:AAPL", "indicators": [new_indicator("rsi")]})
        self.assertTrue(add_volume_indicator(layout))
        self.assertEqual([spec["kind"] for spec in layout["panes"][0]["indicators"]], ["volume", "rsi"])
        self.assertFalse(add_volume_indicator(layout))
        self.assertEqual(len(layout["panes"][0]["indicators"]), 2)

    def test_normalize_layout_fills_and_trims(self) -> None:
        raw = {
            "layout": "4",
            "sync": {"symbol": 1, "crosshair": True, "session": True, "bogus": True},
            "active": 7,
            "panes": [
                {"symbol": "binance:ETHUSDT", "timeframe": "15m", "chart_type": "nope"},
                {"symbol": "bad", "timeframe": "7m"},
            ],
        }
        layout = normalize_layout(raw)
        self.assertEqual(len(layout["panes"]), 4)
        # Neplatný symbol / timeframe převezme první graf, chybějící grafy jsou jeho kopie
        self.assertEqual([pane["symbol"] for pane in layout["panes"]], ["binance:ETHUSDT"] * 4)
        self.assertEqual(layout["panes"][1]["timeframe"], "15m")
        self.assertEqual(layout["panes"][0]["chart_type"], "candles")
        self.assertTrue(layout["sync"]["symbol"])
        self.assertTrue(layout["sync"]["crosshair"])
        # „Použít na všechny grafy“ ze stavové lišty je také synchronizace rozložení
        self.assertTrue(layout["sync"]["session"])
        self.assertFalse(layout["sync"]["dividends"])
        self.assertNotIn("bogus", layout["sync"])
        # Aktivní graf mimo rozsah = první
        self.assertEqual(layout["active"], 0)
        # Neznámé rozložení = jeden graf; poškozený JSON nevadí
        self.assertEqual(normalize_layout({"layout": "99"})["layout"], "1")
        self.assertEqual(load_layout("{x", None)["layout"], "1")
        self.assertEqual(normalize_layout({"layout": "2v", "active": True})["active"], 0)

    def test_view_of_pane(self) -> None:
        # Chybějící graf je kopie prvního včetně zobrazení, neplatné hodnoty nahradí výchozí
        view = {"timezone": "UTC", "session": "eth", "dividends": "adj"}
        raw = {"layout": "3v", "panes": [view, {"timezone": "Mars/Base", "session": "x", "dividends": 5}]}
        views = [{key: pane[key] for key in DEFAULT_VIEW} for pane in normalize_layout(raw)["panes"]]
        self.assertEqual(views, [view, DEFAULT_VIEW, view])

    def test_view_migrates_from_page_settings(self) -> None:
        # Čas a seance bývaly nastavením stránky: převezmou je všechny grafy, chybějící nastavení výchozí
        layouts = [normalize_layout({"layout": "2v"}), normalize_layout(None)]
        apply_page_view(layouts, {"timezone": "Europe/Prague", "session": "eth"})
        for layout in layouts:
            for pane in layout["panes"]:
                self.assertEqual(
                    {key: pane[key] for key in DEFAULT_VIEW},
                    {"timezone": "Europe/Prague", "session": "eth", "dividends": "trd"},
                )
        apply_page_view(layouts, {})
        self.assertEqual(layouts[0]["panes"][0]["session"], "eth")

    def test_resize_panes(self) -> None:
        panes = [
            {"symbol": "binance:BTCUSDT", "timeframe": "1h", "chart_type": "candles", "indicators": [new_indicator("sma")]},
            {"symbol": "yahoo:MSFT", "timeframe": "1D", "chart_type": "line", "indicators": []},
        ]
        # Zvětšení: nové grafy převezmou symbol, timeframe a typ aktivního grafu, bez indikátorů
        grown = resize_panes(panes, "4", active=1)
        self.assertEqual(len(grown), 4)
        self.assertEqual(grown[0]["symbol"], "binance:BTCUSDT")
        self.assertEqual(
            grown[2],
            {"symbol": "yahoo:MSFT", "timeframe": "1D", "chart_type": "line", "indicators": [], **DEFAULT_VIEW},
        )
        # Nový graf převezme i zobrazení aktivního (čas, seance, ADJ)
        view = {"timezone": "UTC", "session": "eth", "dividends": "adj"}
        self.assertEqual({key: resize_panes([{**panes[0], **view}], "2v", 0)[1][key] for key in view}, view)
        # Zmenšení: zůstanou první grafy
        shrunk = resize_panes(grown, "1", active=3)
        self.assertEqual(len(shrunk), 1)
        self.assertEqual(shrunk[0]["indicators"][0]["kind"], "sma")


class VisibilityTest(unittest.TestCase):
    """Viditelnost kreseb podle timeframu (záložka Visibility)."""

    def test_every_timeframe_has_unit(self) -> None:
        for timeframe in TIMEFRAMES:
            self.assertIsNotNone(timeframe_unit(timeframe), timeframe)
        self.assertEqual(timeframe_unit("15m"), ("minutes", 15))
        self.assertEqual(timeframe_unit("4h"), ("hours", 4))
        self.assertEqual(timeframe_unit("3M"), ("months", 3))
        self.assertIsNone(timeframe_unit("3X"))

    def test_default_visible_everywhere(self) -> None:
        for timeframe in TIMEFRAMES:
            self.assertTrue(drawing_visible({}, timeframe))
            self.assertTrue(drawing_visible({"visibility": {}}, timeframe))
            self.assertTrue(drawing_visible(None, timeframe))

    def test_unit_disabled_and_ranges(self) -> None:
        options = {"visibility": {"hours": {"enabled": False}, "minutes": {"from": 5, "to": 15}}}
        self.assertFalse(drawing_visible(options, "1h"))
        self.assertFalse(drawing_visible(options, "4h"))
        self.assertFalse(drawing_visible(options, "1m"))
        self.assertFalse(drawing_visible(options, "2m"))
        self.assertTrue(drawing_visible(options, "5m"))
        self.assertTrue(drawing_visible(options, "15m"))
        self.assertTrue(drawing_visible(options, "1D"))
        self.assertTrue(drawing_visible(options, "1W"))
        # Jednotka bez pravidla a neznámý timeframe = viditelná
        self.assertTrue(drawing_visible(options, "3M"))
        self.assertTrue(drawing_visible(options, "3X"))

    def test_normalize_visibility(self) -> None:
        # Meze se omezí na rozsah jednotky a prohozené se srovnají
        values = normalize_visibility({"minutes": {"from": 99, "to": "3"}, "days": {"from": "x", "to": -5}})
        self.assertEqual(values["minutes"], {"enabled": True, "from": 3, "to": 59})
        self.assertEqual(values["days"], {"enabled": True, "from": 1, "to": 1})
        self.assertEqual(values["weeks"], {"enabled": True, "from": 1, "to": 52})
        # Styl kresby nese normalizovanou viditelnost
        style = normalize_drawing_style({"options": {"visibility": {"hours": {"enabled": False}}}}, "trend")
        self.assertFalse(style["options"]["visibility"]["hours"]["enabled"])

    def test_sticker_size(self) -> None:
        # Velikost emoji stickeru: výchozí, omezení rozsahu a jen u stickeru
        self.assertEqual(normalize_drawing_style({}, "sticker")["options"]["size"], 48)
        self.assertEqual(normalize_drawing_style({"options": {"size": "100"}}, "sticker")["options"]["size"], 100)
        self.assertEqual(normalize_drawing_style({"options": {"size": 5}}, "sticker")["options"]["size"], 16)
        self.assertEqual(normalize_drawing_style({"options": {"size": "x"}}, "sticker")["options"]["size"], 48)
        self.assertNotIn("size", normalize_drawing_style({"options": {"size": 100}}, "trend")["options"])


class TextStyleTest(unittest.TestCase):
    """Vzhled textové kresby (dialog Text jako v TradingView)."""

    def test_text_options(self) -> None:
        options = normalize_text_options(
            {"bold": 1, "italic": False, "background": True, "backgroundColor": "nope", "borderColor": "#ABCDEF", "wrap": "yes"}
        )
        self.assertTrue(options["bold"])
        self.assertFalse(options["italic"])
        self.assertTrue(options["background"])
        # Neplatná barva = výchozí, platná se sjednotí
        self.assertEqual(options["backgroundColor"], "rgba(41, 98, 255, 0.25)")
        self.assertEqual(options["borderColor"], "#abcdef")
        self.assertFalse(options["border"])
        self.assertTrue(options["wrap"])

    def test_text_style_only_for_text(self) -> None:
        text = normalize_drawing_style({"options": {"bold": True, "fontSize": 20}}, "text")
        self.assertTrue(text["options"]["bold"])
        self.assertEqual(text["options"]["fontSize"], 20)
        # Kresba bez textu i popisku (pozice) vzhled písma nemá
        self.assertNotIn("bold", normalize_drawing_style({"options": {"bold": True}}, "long")["options"])

    def test_annotation_defaults(self) -> None:
        # Anotace: výchozí bílý text na plném pozadí, tabulka s mřížkou, prostý text bez pozadí
        callout = normalize_drawing_style({}, "callout")
        self.assertEqual(callout["color"], "#ffffff")
        self.assertTrue(callout["options"]["background"])
        self.assertEqual(callout["options"]["backgroundColor"], "#2962ff")
        table = normalize_drawing_style({}, "table")["options"]
        self.assertTrue(table["background"] and table["border"])
        self.assertFalse(normalize_drawing_style({}, "text")["options"]["background"])
        # Uložené vypnuté pozadí zůstane vypnuté
        self.assertFalse(normalize_drawing_style({"options": {"background": False}}, "note")["options"]["background"])

    def test_label_style_for_lines(self) -> None:
        # Popisek čáry: barva textu výchozí podle čáry, neplatné zarovnání = výchozí
        line = normalize_drawing_style({"color": "#ff0000", "options": {"textVAlign": "x", "textHAlign": "right"}}, "trend")
        self.assertEqual(line["options"]["textColor"], "#ff0000")
        self.assertEqual(line["options"]["textVAlign"], "top")
        self.assertEqual(line["options"]["textHAlign"], "right")
        self.assertIn("textColor", normalize_drawing_style({}, "channel")["options"])
        self.assertNotIn("textColor", normalize_drawing_style({}, "long")["options"])

    def test_rect_extend_only_for_rect(self) -> None:
        # Prodloužení obdélníku se převede na bool a jiné kresby ho nemají
        rect = normalize_drawing_style({"options": {"extendRight": 1}}, "rect")
        self.assertTrue(rect["options"]["extendRight"])
        self.assertFalse(rect["options"]["extendLeft"])
        self.assertNotIn("extendRight", normalize_drawing_style({"options": {"extendRight": True}}, "trend")["options"])

    def test_theme_cycle(self) -> None:
        # Tlačítko motivu: tmavý → světlý → Auto → tmavý; neznámý motiv = Auto
        self.assertEqual(next_theme("dark"), "light")
        self.assertEqual(next_theme("light"), "auto")
        self.assertEqual(next_theme("auto"), "dark")
        self.assertEqual(normalize_theme("blue"), "auto")
        self.assertEqual(next_theme(None), "dark")

    def test_frvp_options(self) -> None:
        # FRVP: meze čísel, neplatné volby a barvy = výchozí, čáry s doplněnými hodnotami
        options = normalize_drawing_style(
            {"options": {"rowSize": "150", "valueArea": 0, "profileWidth": 250, "volumeMode": "x",
                         "rowsLayout": "ticks", "upColor": "red", "poc": {"color": "#ABCDEF", "width": True, "visible": "yes"}}},
            "frvp",
        )["options"]
        self.assertEqual(options["rowSize"], 150)
        self.assertEqual(options["valueArea"], 1)
        self.assertEqual(options["profileWidth"], 100)
        self.assertEqual(options["volumeMode"], "updown")
        self.assertEqual(options["rowsLayout"], "ticks")
        self.assertEqual(options["upColor"], "rgba(21, 146, 230, 0.3)")
        self.assertEqual(options["poc"], {"visible": True, "color": "#abcdef", "width": 1, "lineStyle": "solid"})
        self.assertFalse(options["devPoc"]["visible"])
        self.assertTrue(options["profile"])
        # Jiné kresby volby profilu nemají
        self.assertNotIn("rowSize", normalize_drawing_style({"options": {"rowSize": 10}}, "rect")["options"])


class IndicatorTemplatesTest(unittest.TestCase):
    """Šablony indikátorů: uložení, přepsání, oblíbené, naposledy použité."""

    def test_save_load_and_describe(self) -> None:
        indicators = [new_indicator("ema", {"length": 50}), new_indicator("rsi")]
        templates = save_indicator_template([], "  Moje   sada ", indicators, symbol="binance:BTCUSDT", timeframe="1h", now_ms=10)
        self.assertEqual(templates[0]["name"], "Moje sada")
        self.assertEqual(describe_indicator_template(templates[0]), "EMA 50, RSI 14 · BTCUSDT · 1h")
        # Uložení a načtení přes JSON zachová obsah
        loaded = load_indicator_templates(json.dumps(templates))
        self.assertEqual(loaded, templates)
        # Neplatné položky se vynechají
        self.assertEqual(load_indicator_templates('[{"name": ""}, 5, {"name": "A", "symbol": "x", "timeframe": "9m"}]')[0]["symbol"], None)
        self.assertEqual(load_indicator_templates("{"), [])
        with self.assertRaises(ValueError):
            save_indicator_template([], "  ", indicators)

    def test_overwrite_favorite_recent_delete(self) -> None:
        templates = save_indicator_template([], "Alfa", [new_indicator("sma")], now_ms=1)
        templates = save_indicator_template(templates, "beta", [], now_ms=2)
        templates = update_indicator_template(templates, "ALFA", favorite=True)
        # Přepsání stejného názvu (bez ohledu na velikost písmen) zachová hvězdičku
        templates = save_indicator_template(templates, "alfa", [new_indicator("rsi")], now_ms=3)
        self.assertEqual(len(templates), 2)
        alfa = find_indicator_template(templates, "Alfa")
        self.assertTrue(alfa["favorite"])
        self.assertEqual(alfa["indicators"][0]["kind"], "rsi")
        self.assertEqual([t["name"] for t in favorite_indicator_templates(templates)], ["alfa"])
        self.assertEqual([t["name"] for t in recent_indicator_templates(templates)], ["alfa", "beta"])
        self.assertEqual(describe_indicator_template(find_indicator_template(templates, "beta")), "Bez indikátorů")
        # Použití šablony dá indikátorům nová id
        copies = template_indicators(alfa)
        self.assertNotEqual(copies[0]["id"], alfa["indicators"][0]["id"])
        self.assertEqual(copies[0]["params"], alfa["indicators"][0]["params"])
        self.assertEqual([t["name"] for t in delete_indicator_template(templates, "ALFA")], ["beta"])


class DrawingsPerSymbolTest(unittest.TestCase):
    """Kresby patří k symbolu (všechny timeframy), ne k jednomu timeframu."""

    def test_drawings_across_timeframes(self) -> None:
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as folder:
                cache = KlineCache(Path(folder) / "t.db")
                await cache.init()
                first = await cache.add_drawing("binance", "BTCUSDT", "1h", "hline", [{"time": 1, "price": 2.0}])
                await cache.add_drawing("binance", "BTCUSDT", "5m", "text", [{"time": 3, "price": 4.0}], "#ffffff", "Ahoj")
                await cache.add_drawing("binance", "ETHUSDT", "1h", "hline", [{"time": 1, "price": 9.0}])
                drawings = await cache.load_drawings("binance", "BTCUSDT")
                self.assertEqual([d["kind"] for d in drawings], ["hline", "text"])
                # Úprava a smazání fungují bez ohledu na timeframe zobrazení
                await cache.update_drawing("binance", "BTCUSDT", first, [{"time": 5, "price": 6.0}])
                await cache.update_drawing_style("binance", "BTCUSDT", first, "#ff0000", None, {"visibility": {"hours": {"enabled": False}}})
                drawings = await cache.load_drawings("binance", "BTCUSDT")
                self.assertEqual(drawings[0]["points"], [{"time": 5, "price": 6.0}])
                self.assertFalse(drawing_visible(drawings[0]["options"], "1h"))
                # Kresbu jiného symbolu id s cizím symbolem nesmaže
                await cache.delete_drawing("binance", "ETHUSDT", first)
                self.assertEqual(len(await cache.load_drawings("binance", "BTCUSDT")), 2)
                await cache.delete_drawing("binance", "BTCUSDT", first)
                self.assertEqual(len(await cache.load_drawings("binance", "BTCUSDT")), 1)
                await cache.close()

        asyncio.run(scenario())

    def test_drawings_per_layout(self) -> None:
        # Kresby téhož symbolu jsou v každém rozložení samostatné; kopie a smazání rozložení
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as folder:
                cache = KlineCache(Path(folder) / "t.db")
                await cache.init()
                # Starší kresby (bez rozložení) a kresba replaye
                legacy = await cache.add_drawing("binance", "US500", "1h", "channel", [{"time": 1, "price": 2.0}])
                await cache.add_drawing("replay-1", "US500", "1h", "hline", [{"time": 1, "price": 3.0}])
                await cache.adopt_legacy_drawings("aaaaaaaa", ["bbbbbbbb"])
                first = await cache.load_drawings("binance", "US500", "aaaaaaaa")
                second = await cache.load_drawings("binance", "US500", "bbbbbbbb")
                # Originál (id kvůli alertům) má aktivní rozložení, ostatní kopii
                self.assertEqual([d["id"] for d in first], [legacy])
                self.assertEqual(len(second), 1)
                self.assertNotEqual(second[0]["id"], legacy)
                self.assertEqual(len(await cache.load_drawings("replay-1", "US500")), 1)
                # Druhé převzetí nic nezdvojí
                await cache.adopt_legacy_drawings("aaaaaaaa", ["bbbbbbbb"])
                self.assertEqual(len(await cache.load_drawings("binance", "US500", "bbbbbbbb")), 1)
                # Nová kresba v jednom rozložení se v druhém neukáže
                await cache.add_drawing("binance", "US500", "1h", "hline", [{"time": 5, "price": 1.0}], layout="aaaaaaaa")
                self.assertEqual(len(await cache.load_drawings("binance", "US500", "aaaaaaaa")), 2)
                self.assertEqual(len(await cache.load_drawings("binance", "US500", "bbbbbbbb")), 1)
                # Kopie rozložení nahradí kresby cíle, smazání rozložení smaže jeho kresby
                await cache.copy_layout_drawings("aaaaaaaa", "bbbbbbbb")
                self.assertEqual(len(await cache.load_drawings("binance", "US500", "bbbbbbbb")), 2)
                await cache.delete_layout_drawings("bbbbbbbb")
                self.assertEqual(await cache.load_drawings("binance", "US500", "bbbbbbbb"), [])
                self.assertEqual(len(await cache.load_drawings("binance", "US500", "aaaaaaaa")), 2)
                await cache.close()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
