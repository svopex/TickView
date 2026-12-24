---
name: new-custom-indikator
description: Vytvoří nový vlastní indikátor TickView v tickview/indicators/custom/<id>/ – indicator.py, locales.py (anglické překlady), README.md, testy – podle popisu v zadání nebo zdrojového kódu originálu v custom/<id>/source/ (Pine Script, MetaTrader MQL4/MQL5). Použij vždy, když uživatel chce nový indikátor, převést / portovat Pine nebo MQL indikátor do TickView, „udělat indikátor z pine“, přidat vlastní indikátor nebo doplnit chybějící soubory (README, překlady, testy) vlastního indikátoru – i když slovo „skill“ ani „custom“ nezazní.
---

# Nový vlastní indikátor TickView

Vlastní indikátor je **zcela samostatný adresář** `tickview/indicators/custom/<id>/`:
loader (`tickview/indicators/registry.py`) ho najde podle `indicator.py`, převezme
jeho překlady (`translations`) a `python -m unittest` najde jeho testy. Mimo tento
adresář se při přidání indikátoru nic neupravuje (kromě changelogu a verze, viz
krok 7) – díky tomu jde indikátor zkopírovat do jiné instalace TickView jako celek.

## Výsledná struktura

```
tickview/indicators/custom/<id>/
├── __init__.py        # jen docstring (adresář je balíček – kvůli importům a testům)
├── indicator.py       # třída indikátoru + INDICATOR = Třída()
├── locales.py         # EN = {český text: anglický překlad} pro všechny texty indikátoru
├── README.md          # popis pro člověka (nejvýš 500 řádků)
├── source/            # zdrojový kód originálu (.pine, .mq4, .mq5, .mqh), pokud existuje;
│                      # TickView ho nenačítá a skill ho nemění
└── tests/
    ├── __init__.py    # bez něj by discovery testy potichu přeskočila
    └── test_<id>.py
```

Šablony všech souborů jsou v `references/templates.md`.

## Postup

### 1. Zjisti zadání a id

- **id** = název adresáře = `Indicator.id`: malými písmeny, snake_case, anglicky
  nebo podle názvu originálu (např. `svopex_levels`, `ema_cross`). Ukládá se do nastavení grafů, takže
  ho později neměň.
- Zdroj popisu (v tomto pořadí, může jich být víc najednou):
  1. text zadání skillu (co má indikátor dělat, parametry, vzhled),
  2. zdrojový kód originálu v `custom/<id>/source/` – jazyk podle přípony:
     `.pine` = Pine Script (TradingView), `.mq4` / `.mq5` / `.mqh` = MetaTrader;
     víc verzí téhož skriptu = převáděj nejnovější (podle čísla verze v názvu
     nebo data), starší nech jako historii.
- Zdroj originálu patří vždy do `source/`, žádné jiné názvy (`pine/`, `MT/`…),
  aby měly všechny indikátory stejnou strukturu. Když uživatel dodá kód jinde
  (cesta, vložený text), ulož ho do `custom/<id>/source/` a teprve pak převáděj.
- Když adresář `source/` existuje, ber kód jako závazný a zadání jako
  doplnění (např. „bez tabulky“, „jen long signály“). Když není zdroj ani
  srozumitelný popis, zeptej se – hádat logiku indikátoru nemá smysl.
- Když v adresáři už je `indicator.py`, nevytvářej nový – doplň jen chybějící
  soubory (README, locales, testy) a uživateli řekni, co jsi přidal.

### 2. Nastuduj rozhraní a vzor

- Přečti celé `tickview/indicators/api.py` – je to **jediný modul TickView,
  který indikátor i jeho testy smí importovat** (navíc standardní knihovna,
  pandas, numpy a relativně vlastní moduly adresáře indikátoru).
  Obsahuje `Indicator`, `Param`, `Context`, `Result`, `Line`, `Segment`,
  `Marker`, `Signal`, `Table`, `scanner_params`, `N_`, `tr`.
  Obsahuje také barvy (`PALETTE`, `UP_COLOR`, `DOWN_COLOR`, `with_alpha`),
  styly čar (`LINE_*`) a hodnoty tabulek (`TABLE_POSITIONS`, `TABLE_SIZES`).
- Vzor složitějšího převodu z Pine je `custom/svopex_levels/`. Je velký – čti jen
  to, co potřebuješ: `README.md`, začátek `indicator.py` (parametry, třída)
  a místa, na která odkazuje `references/pine-mt.md`.
- Při převodu z Pine nebo MQL si přečti `references/pine-mt.md` (mapování
  funkcí, indexování svíček, NaN, časová pásma, co TickView nepodporuje).

### 3. Napiš indicator.py

- Třída odvozená od `Indicator` s `id`, `title` (zkratka do legendy), `name`,
  `category = "custom"`, `description`, `overlay` (True = přes hlavní graf),
  `params` a metodou `compute(df, params, ctx) -> Result`. Na konci modulu
  `INDICATOR = Třída()`.
- `df` má svíčky vzestupně (sloupce `time` v s UTC, `open`, `high`, `low`,
  `close`, `volume`); poslední řádek je rozpracovaná svíčka.
- Příznaky podle výstupu: `has_signals` (vrací `Result.signals` – alert na
  signál, scanner), `has_lines` (vrací `Result.segments`), `has_tables`;
  scanner přes symboly viz poznámky k šabloně.
- Barvu čar (`Line`) nedávej do parametrů – nastavuje se v záložce Style
  (`color=None` = barva instance). Parametr barvy má smysl jen u úseček,
  značek a pozadí.
- `required_bars()` vrať, když výpočet potřebuje delší historii (dlouhé
  periody) – graf i scanner pak načtou dost svíček. `validate()` pro vztahy
  mezi parametry (rychlá < pomalá).
- **Názvy parametrů (`Param.name`) se ukládají** – volené pečlivě, anglicky,
  snake_case; popisky česky.
- Pravidla kódu projektu: identifikátory anglicky, komentáře česky nad každým
  netriviálním blokem, docstring s účelem a parametry u tříd a funkcí.

### 4. Texty a překlady (locales.py)

- Každý text pro uživatele je česky a označený `N_("…")` v deklaraci
  (název, popis, popisky a nápovědy parametrů, skupiny, popisky voleb);
  text sestavený při výpočtu (popisek signálu, řádek tabulky) přelož `tr("…")`
  – s hodnotami `tr("Signál {name}").format(name=…)`, nikdy f-string.
- Do `locales.py` dej slovník `EN` se **všemi** klíči indikátoru, i když stejný
  text už je přeložený jinde v TickView – indikátor má mít překlady u sebe.
  Takový text přelož stejně jako aplikace (`tickview/locales/`, např.
  „Perioda“ = „Period“), různé překlady téhož textu kontrola odmítne.
  Texty bez diakritiky a vlastní jména („Svopex Levels“, „UTC“) se neoznačují.
- Slovník předej atributem třídy `translations = EN` (`from .locales import EN`
  v `indicator.py`). Samotný soubor `locales.py` TickView nečte, bez atributu
  zůstane indikátor v angličtině nepřeložený; chyba v `locales.py` zablokuje
  načtení celého indikátoru.
- Úplnost hlídá `tools/i18n_check.py` (i jako součást `python -m unittest`):
  nepřeložené české texty, klíče chybějící ve vlastních `translations`, shodné
  zástupné symboly `{x}` a konflikty překladů.

### 5. Testy

`tests/test_<id>.py` podle šablony testuje vlastní logiku indikátoru (výpočet,
signály, krátká historie, `validate()`). Testy používají jen rozhraní `api` jako
sám indikátor: svíčky jsou `DataFrame`, údaje o instrumentu `Context` (varianty
přes `dataclasses.replace`) a volá se přímo `INDICATOR.compute(...)` – ne
`compute`, `registry`, `i18n` ani `providers` z TickView.

Napojení na aplikaci v testech indikátoru neopakuj. Pro všechny vlastní indikátory
ho hlídá `tests/test_custom_indicators.py` (načtení z registru, shoda id s adresářem,
povinné soubory, limit README, importy jen z `api` včetně `tests/`, výpočet pro
graf bez chyby) a překlady `tools/i18n_check.py`.

U převodu s netriviální logikou (smyčky, stav, formace) přidej doslovný
přepis originálu do `tests/<id>_reference.py` a porovnej s ním výsledky
(3–4 seedy, několik variant parametrů, do ~700 svíček – referenční přepis je
pomalý) – optimalizace převodu pak nemůže potichu změnit chování (vzor
`svopex_levels/tests/levels_reference.py`). U jednoduchých indikátorů stačí ručně
spočítané hodnoty na malém vstupu.

Během ladění spouštěj jen testy indikátoru:
`.venv/bin/python -m unittest tickview.indicators.custom.<id>.tests.test_<id>`.

### 6. README.md indikátoru

Podle šablony v `references/templates.md`, česky a stručně pro člověka,
nejvýš 500 řádků. Detailní popis algoritmu nepatří do README, ale do
komentářů v kódu.

### 7. Ověření a projektové soubory

1. `.venv/bin/python -m unittest` – celá sada projektu (včetně kontroly
   překladů a struktury vlastních indikátorů) musí projít.
2. Nový indikátor je nová funkce: verzi, changelogy a web uprav podle sekce
   „Číslo verze“ a „Dokumentace“ v `CLAUDE.md` projektu. Hlavní `README.md`
   měň jen tehdy, když se mění obecná pravidla vlastních indikátorů – seznam
   konkrétních indikátorů tam není.
3. Na konci shrň, co indikátor dělá, které soubory vznikly, co se
   z originálu nepřevedlo a výsledek testů.
