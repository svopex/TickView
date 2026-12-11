# Převod z Pine Script a MetaTrader (MQL4/MQL5) do TickView

Cíl převodu: stejné hodnoty, úsečky a signály jako v TradingView / MetaTraderu
na stejných svíčkách. Zvláštnosti originálu (i zjevné chyby) zachovej a označ
komentářem, protože uživatel výsledky porovnává s originálem – opravu nabídni
zvlášť.

## 1. Indexování svíček a chybějící hodnoty

- `df` je vzestupně (index 0 = nejstarší). Pine `close[1]` a MQL `Close[1]`
  (se `ArraySetAsSeries`) indexují od konce: 0 = poslední (rozpracovaná) svíčka.
- Pro vektorové výpočty použij pandas/numpy (`df["close"].rolling(n).mean()`,
  `.shift(1)` = `close[1]`). Pro smyčkovou logiku převeď řady na obrácené
  seznamy s rezervou NaN za nejstarší svíčkou, aby kód mohl indexovat jako
  originál (vzor `svopex_levels/indicator.py`, `_Computation.__init__`).
- `na` / `EMPTY_VALUE` = `math.nan`. Porovnání s NaN je v Pythonu nepravdivé
  stejně jako s `na` v Pine; `math.min/max` v Pine ale vrací `na`, když je
  argument `na` – Pythonové `min/max` ne (vzor `_min`, `_max` ve svopex_levels).
- Pine `for i = a to b` zahrnuje `b` a při `a > b` jde sestupně – použij
  pomocnou funkci (`pine_range` ve svopex_levels), ne `range(a, b)`.
- Série v `Line.values` musí mít stejnou délku jako `df`; začátek bez hodnoty = NaN.

## 2. Pine → TickView

| Pine | TickView |
|---|---|
| `indicator(title, shorttitle, overlay)` | `name`, `title`, `overlay` |
| `input.int/float/bool/color/string` | `Param.int/float/bool/color/string` (`minval`→`min`, `maxval`→`max`, `step`, `group`, `tooltip`) |
| `input.string(options=[…])` | `Param.select(..., options=[(hodnota, N_("popisek"))])` |
| `input.timeframe`, `input.symbol` | `Param.timeframe`, `Param.symbol` |
| `input.source` | `Param.select` s volbami `close/open/high/low/hl2/hlc3/ohlc4` a výpočet sloupce |
| `plot(series, color, style)` | `Line(name, values, color, type="line"/"histogram"/"linebr"/"circles"/"step"/"area"/"columns")` |
| `hline(price)` | `Result.levels` (jen indikátor ve vlastním panelu) |
| `line.new` / `line.set_*` | `Segment(time1, price1, time2, price2, color, width, style)` – čas v s UTC svíčky |
| `plotshape` / `plotchar` / `label.new` u svíčky | `Marker(time, "above"/"below", "arrowUp"/"arrowDown"/"circle"/"square", color, text)` |
| `alertcondition` / `alert()` při signálu | `Signal(time, "long"/"short", bars_ago, label)` + `has_signals = True` |
| `table.new` + `table.cell` | `Table(title, rows=[(popisek, hodnota)], position, size)` + `has_tables = True` |
| `bgcolor` | `Result.background` (seznam barev / None po svíčkách; jen vlastní panel) |
| `ta.sma/ema/rma/wma` | pandas `rolling().mean()`, `ewm(span=n, adjust=False)`, RMA = `ewm(alpha=1/n, adjust=False)` |
| `ta.atr`, `ta.tr` | true range z `high/low/close.shift(1)`, ATR = RMA true range |
| `ta.highest/lowest(n)` | `rolling(n).max()/min()` |
| `ta.crossover(a, b)` | `(a > b) & (a.shift(1) <= b.shift(1))` |
| `ta.pivothigh/pivotlow(l, r)` | ruční test okna; pivot je znám až `r` svíček po vzniku |
| `syminfo.mintick` | `ctx.tick` |
| `syminfo.timezone` | `ctx.exchange_timezone` |
| `timeframe.period` / `timeframe.in_seconds()` | `ctx.timeframe` / `ctx.step_ms // 1000` |
| `barstate.isconfirmed` | rozpracovaná je poslední svíčka (`bars_ago == 0`); `ctx.live` = živý přepočet |
| `var` / `varip` proměnné | stav ve smyčce přes svíčky (výpočet běží vždy nad celou historií) |
| `max_lines_count`, `max_labels_count` | omez počet výstupů stejně, má-li se shodovat kreslení |

Pine počítá výpočet svíčku po svíčce; TickView volá `compute` nad celou
historií najednou (a znovu při každé nové / rozpracované svíčce). Logiku
závislou na pořadí převeď na smyčku přes svíčky od nejstarší.

Smyčka v čistém Pythonu nad celou historií je drahá, protože běží při každé
rozpracované svíčce a ve scanneru pro každý symbol. Využij zkratky z `Context`:
při `ctx.signal_bars` testuj formace jen na posledních N svíčkách a nekresli
(vzor `test_count = min(..., ctx.signal_bars)` v `svopex_levels/indicator.py`),
při `ctx.live` smíš výpočet zkrátit.

## 3. MQL4/MQL5 → TickView

| MQL | TickView |
|---|---|
| `#property indicator_chart_window` / `separate_window` | `overlay = True / False` |
| `input` / `extern` proměnné | `Param.*` |
| indikátorové buffery (`SetIndexBuffer`, `PlotIndexSetInteger`) | `Line` (DRAW_LINE → `"line"`, DRAW_HISTOGRAM → `"histogram"`, DRAW_ARROW → `Marker` nebo `"circles"`) |
| `ObjectCreate(OBJ_TREND)` | `Segment` |
| `ObjectCreate(OBJ_ARROW…)`, `OBJ_TEXT` | `Marker` |
| `OBJ_HLINE` | `Result.levels` nebo `Segment` přes rozsah |
| `Alert()`, `SendNotification()` při signálu | `Signal` + `has_signals = True` |
| `iMA`, `iATR`, `iRSI`, … | vlastní výpočet pandas (stejné metody průměrování jako MQL: `MODE_SMMA` = RMA) |
| `iCustom` | převeď i volaný indikátor (jako pomocnou funkci v `indicator.py`) |
| `Point`, `_Point`, `Digits` | `ctx.tick`, počet desetinných míst z `ctx.tick` |
| `Period()` | `ctx.timeframe`, `ctx.step_ms` |
| `OnCalculate(rates_total, prev_calculated, …)` | výpočet vždy od nejstarší svíčky (inkrementální `prev_calculated` neřeš) |
| `iTime/iHigh(_, PERIOD_X, …)` jiného timeframu | nepodporováno přímo – viz kap. 5 |

MetaTrader čas svíčky je v pásmu serveru brokera; v TickView je `time` UTC.
Hodinové podmínky (např. „půlnoční svíčka“, seance) převeď přes parametr
s časovým pásmem (vzor `midnight_timezone` ve svopex_levels).

## 4. Čas a časová pásma

- `df["time"]` a všechny časy výstupů jsou sekundy UTC (začátek svíčky).
- Hodinu / den v pásmu získáš přes `datetime.fromtimestamp(t, ZoneInfo(tz))`.
- Pine `hour`, `dayofweek` jsou v pásmu burzy (`ctx.exchange_timezone`), ale
  u forexu / CFD se pásmo zdroje dat v TickView může lišit od TradingView –
  dej uživateli parametr pásma, má-li na tom logika záviset.

## 5. Co TickView nepodporuje (a náhrada)

- `request.security` jiného symbolu přes seznam (scanner v Pine) →
  `scanner_params(default_symbols, timeframe, alert)`; TickView sám počítá
  indikátor přes symboly a ukazuje tabulku a alert před zavřením svíčky.
- `request.security` vyššího timeframu pro hodnoty → přepočítej svíčky
  resamplováním `df` (`df.set_index(pd.to_datetime(df.time, unit="s")).resample(...)`)
  a hodnoty uzavřených vyšších svíček zarovnej zpět bez nahlížení do budoucna.
- Externí data (COT) → `data_requirements()` a `ctx.data` (vzor `tickview/indicators/cot.py`).
- Časové upozornění bez vazby na data (noční upozornění) → obecné Časové
  připomínky TickView.
- Obchodní funkce MQL (`OrderSend`, …) a strategie Pine → nepřevádí se;
  indikátor může vrátit `Signal`.

Všechno, co se nepřevedlo, uveď v README v sekci „Rozdíly proti originálu“.
