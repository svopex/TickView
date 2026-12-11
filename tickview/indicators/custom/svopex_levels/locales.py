"""Anglické překlady indikátoru Svopex Levels (český text => překlad).

Slovník EN načítá tickview.i18n spolu se slovníky z tickview/locales; klíč musí
přesně odpovídat českému textu v indicator.py včetně zástupných symbolů {jmeno}.
"""

EN = {
    # Volby časového pásma půlnoční svíčky, skupiny parametrů, popis indikátoru a parametry
    "Praha (Europe/Prague)": "Prague (Europe/Prague)",
    "Pásmo burzy symbolu": "Symbol exchange time zone",
    "Londýn (Europe/London)": "London (Europe/London)",
    "Detekce signálu": "Signal detection",
    "Rozsah zpracování": "Processing range",
    "Swingy": "Swings",
    "Tolerance": "Tolerance",
    "Půlnoční svíčky": "Midnight candles",
    "Zobrazení": "Display",
    "Trendové linky, šablony a double bottom/top u formací ONE / ENG / STAR (převod z Pine).": (
        "Trend lines, templates and double bottom/top at ONE / ENG / STAR formations (port from Pine)."
    ),
    "Minimální délka svíčky (poměr k průměrné)": "Minimum candle length (ratio to average)",
    "Maximální délka svíčky (poměr k průměrné)": "Maximum candle length (ratio to average)",
    "ENG/STAR: uzavření nad high předchozí svíčky": "ENG/STAR: close above the previous candle's high",
    "STAR: poměr velikosti 1. a 3. svíčky ku 2.": "STAR: size ratio of the 1st and 3rd candle to the 2nd",
    "Brát signály pouze zdola (long) / shora (short)": "Take signals only from the bottom (long) / top (short)",
    "Koeficient pro „brát zdola“": "Coefficient for “from the bottom”",
    "Počet svíček pro test „brát zdola“": "Number of candles for the “from the bottom” test",
    "Zobrazovat i shorty": "Show shorts too",
    "Počet svíček, které se zpracovávají": "Number of candles to process",
    "Zároveň perioda průměrné velikosti svíčky – graf musí mít aspoň tolik svíček.": (
        "Also the period of the average candle size – the chart must have at least this many candles."
    ),
    "Maximální délka signálu (svíčky)": "Maximum signal length (candles)",
    "Minimální délka formace (svíčky)": "Minimum formation length (candles)",
    "Minimální mezera mezi doteky": "Minimum gap between touches",
    "Maximální počet úseček pro jeden signál": "Maximum number of segments per signal",
    "Počet svíček pro minor swing": "Number of candles for minor swing",
    "Násobek průměrné výšky svíčky pro swing": "Average candle height multiplier for swing",
    "Použít major swing indikátor pro startovní svíčku": "Use major swing indicator for the starting candle",
    "Šířka major swingu": "Major swing width",
    "Šířka minor swingu": "Minor swing width",
    "Maximální míra nedosednutí na trendlinku": "Maximum trend line miss ratio",
    "Povolené protnutí úsečky svíčkou": "Allowed segment crossing by a candle",
    "Maximální odchylka u double bottom": "Maximum double bottom deviation",
    "Minimální délka formace double bottom": "Minimum double bottom formation length",
    "První dva doteky na knotech": "First two touches on wicks",
    "Poslední dotek na knotech": "Last touch on wicks",
    "Vynechat půlnoční svíčky": "Skip midnight candles",
    "Na timeframu od H2 výš se půlnoční svíčky neřeší.": "Midnight candles are ignored on timeframes from H2 up.",
    "Hodina půlnoční svíčky": "Midnight candle hour",
    "Časové pásmo hodiny": "Hour time zone",
    "V Pine se hodina počítá v pásmu burzy symbolu. Zvolte pásmo, ve kterém má "
    "půlnoční (rolloverová) svíčka nastavenou hodinu – jinak se vynechají jiné svíčky "
    "než v TradingView.": (
        "In Pine, the hour is computed in the symbol's exchange time zone. Choose the time zone in which the "
        "midnight (rollover) candle has the set hour – otherwise different candles are skipped than in TradingView."
    ),
    "Zobraz trendlinku": "Show trend line",
    "Zobraz šablonu": "Show template",
    "Zobraz double top / double bottom": "Show double top / double bottom",
    "Dvoubarevná linka signálu": "Two-color signal line",
    "Tloušťka čar": "Line width",
    "Barva trendline long": "Trend line long color",
    "Barva trendline short": "Trend line short color",
    "Barva double bottom": "Double bottom color",
    "Barva double top": "Double top color",
    "Barva prostřední části dvoubarevné linky": "Two-color line middle part color",
}
