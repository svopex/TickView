# Šablony souborů vlastního indikátoru

Šablony ukazují jednoduchý indikátor (čára + signály křížení). `<id>`,
`<Třída>`, `<Název>` nahraď; nepotřebné části (signály, scanner) vynech.

## Obsah

1. `__init__.py`
2. `indicator.py`
3. `locales.py`
4. `tests/__init__.py` a `tests/test_<id>.py`
5. `README.md`

## 1. `__init__.py`

```python
"""Indikátor <Název> (indicator.py), jeho překlady (locales.py), testy (tests/) a zdrojový kód originálu (source/)."""
```

## 2. `indicator.py`

```python
"""<Název> – <jedna věta, co indikátor dělá>.

<Odkud pochází: převod Pine skriptu source/<soubor>.pine / MQL5 source/<soubor>.mq5,
nebo vlastní návrh. Zvláštnosti převodu a co se nepřevedlo.>
"""

import numpy as np
import pandas as pd

from tickview.indicators.api import N_, Context, Indicator, Line, Param, Result, Signal, tr

from .locales import EN

# Skupina parametrů (sekce dialogu nastavení); texty se překládají při zobrazení
G_CALC = N_("Výpočet")


class <Třída>(Indicator):
    """<Název>: <popis pro vývojáře>."""

    id = "<id>"
    title = "<Zkratka>"
    name = "<Název>"
    description = N_("<Krátký popis do nabídky indikátorů.>")
    overlay = True
    has_signals = True
    translations = EN

    params = [
        Param.int("length", 20, N_("Perioda"), min=1, max=500, group=G_CALC),
    ]

    def required_bars(self, params: dict) -> int:
        # Průměr potřebuje aspoň periodu svíček (plus rezerva na první signál)
        return params["length"] + 2

    def compute(self, df: pd.DataFrame, params: dict, ctx: Context) -> Result:
        """Vrátí klouzavý průměr a signály křížení ceny s průměrem.

        Parametry:
            df: svíčky vzestupně (time v s UTC, open, high, low, close, volume).
            params: normalizované parametry.
            ctx: informace o instrumentu a výpočtu.
        """
        close = df["close"]
        average = close.rolling(params["length"]).mean()

        # Křížení zdola nahoru = long, shora dolů = short (jako ta.crossover / ta.crossunder)
        above = (close > average).to_numpy()
        previous = np.roll(above, 1)
        previous[0] = False
        valid = average.notna().to_numpy()
        cross_up = above & ~previous & valid
        cross_down = ~above & previous & valid

        # Pozice svíček se signálem; scanner potřebuje jen posledních
        # ctx.signal_bars svíček (None = celý graf), starší se ani nesestaví
        positions = np.flatnonzero(cross_up | cross_down)
        last = len(df) - 1
        if ctx.signal_bars is not None:
            positions = positions[positions > last - ctx.signal_bars]
        times = df["time"].to_numpy()
        label = tr("Křížení")
        signals = [
            Signal(int(times[i]), "long" if cross_up[i] else "short", int(last - i), label)
            for i in positions
        ]

        # color=None = barva instance; uživatel ji mění v záložce Style
        line = Line(tr("Průměr"), average.to_numpy())
        return Result(lines=[line], signals=signals)


INDICATOR = <Třída>()
```

Poznámky:
- Pozice v numpy polích = pozice svíčky (0 = nejstarší, `len(df) - 1` = rozpracovaná).
- Indikátor se scannerem: na konec `params` přidej
  `*scanner_params(DEFAULT_SCAN_SYMBOLS, timeframe="1h", alert=False)` a import
  `scanner_params`; výchozí symboly ve tvaru `"zdroj:SYMBOL"` (např.
  `"ctrader:EURUSD"`, `"yahoo:AAPL"`, `"binance:BTCUSDT"`).
- Úsečky: `has_lines = True` a `Result(segments=[Segment(...)])`.
- `title_params = ()` = v legendě jen název (u indikátorů s mnoha parametry).

## 3. `locales.py`

```python
"""Anglické překlady indikátoru <Název> (český text => překlad).

Slovník EN předává indikátor TickView v atributu translations; klíč musí přesně
odpovídat českému textu v indicator.py včetně zástupných symbolů {jmeno}.
"""

EN = {
    # Popis indikátoru, skupiny a popisky parametrů
    "<Krátký popis do nabídky indikátorů.>": "<Short description for the indicator menu.>",
    "Výpočet": "Calculation",
    "Perioda": "Period",
    # Texty sestavené při výpočtu (série, signály)
    "Průměr": "Average",
    "Křížení": "Cross",
}
```

## 4. `tests/__init__.py` a `tests/test_<id>.py`

`tests/__init__.py` obsahuje jen docstring: `"""Testy indikátoru <Název>."""`

```python
"""Testy indikátoru <Název> (spuštění: python -m unittest z kořene projektu)."""

import random
import unittest
from dataclasses import replace

import pandas as pd

from tickview.indicators.api import Context

# Relativní importy: testy patří k indikátoru a fungují i po přejmenování jeho adresáře
from ..indicator import INDICATOR

HOUR_S = 3600
# Kontext 1h grafu; tick odpovídá cenám na 5 desetinných míst z random_candles
CONTEXT = Context(symbol="X", source="yahoo", timeframe="1h", step_ms=HOUR_S * 1000, tick=0.00001)


def random_candles(seed: int, count: int = 500, volatility: float = 0.0012) -> pd.DataFrame:
    """Náhodná procházka 1h svíček ve tvaru vstupu Indicator.compute.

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


class <Třída>Test(unittest.TestCase):
    """Výpočet a signály pro scanner."""

    def test_compute(self) -> None:
        candles = random_candles(1)
        result = INDICATOR.compute(candles, INDICATOR.defaults(), CONTEXT)
        self.assertEqual(len(result.lines[0].values), len(candles))
        # Data musí signály opravdu obsahovat (jinak by test nic neověřil)
        self.assertTrue(result.signals)

    def test_signal_bars_limits_signals(self) -> None:
        # Scanner (signal_bars) dostane stejné signály posledních svíček jako plný výpočet
        candles = random_candles(3)
        params = INDICATOR.defaults()
        full = INDICATOR.compute(candles, params, CONTEXT)
        scan = INDICATOR.compute(candles, params, replace(CONTEXT, signal_bars=50))
        self.assertEqual(scan.signals, [s for s in full.signals if s.bars_ago < 50])
```

Poznámky:
- Jiné než výchozí parametry připrav přes `INDICATOR.normalize_params({"length": 5})`
  – doplní chybějící hodnoty, ověří rozsahy a zavolá `validate()`.
- Indikátor s externími daty (`data_requirements`) je dostane v kontextu:
  `replace(CONTEXT, data={"<klíč>": <DataFrame>})`.
- Doslovný přepis originálu (`<id>_reference.py`) bere stejný `DataFrame`;
  řádky od nejnovější svíčky dá `list(candles.itertuples(index=False))[::-1]`.

K tomu testy konkrétní logiky (viz SKILL.md, krok 5).

## 5. `README.md`

Nejvýš 500 řádků, česky, pro člověka. Sekce bez obsahu vynech.

```markdown
# <Název>

Vlastní indikátor TickView (`id = "<id>"`, kategorie Vlastní). <Původ: převod
Pine skriptu `source/<soubor>.pine` / MQL5 `source/<soubor>.mq5`, nebo vlastní
návrh.> Obecná pravidla vlastních indikátorů popisuje hlavní `README.md` projektu.

## Co dělá

- <Co kreslí: čáry, úsečky, značky, tabulka; v hlavním grafu / ve vlastním panelu.>
- <Co vrací: signály LONG / SHORT a jejich štítek.>
- <Hlavní parametry a výchozí hodnoty, požadovaná délka historie.>

## Rozdíly proti originálu

- <Co se nepřevedlo nebo funguje jinak a proč.>

## Scanner a alerty

<Jen indikátor se signály: alert na signál, scanner, výchozí symboly.>

## Soubory

- `indicator.py` – indikátor (třída `<Třída>`, proměnná `INDICATOR`)
- `locales.py` – anglické překlady textů indikátoru (slovník `EN`, předává ho
  atribut `translations`)
- `source/` – zdrojový kód originálu (TickView ho nenačítá)
- `tests/` – testy indikátoru
```
