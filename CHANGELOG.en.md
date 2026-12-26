# Changelog

TickView changes by version, newest first. In the app: About → Changelog.

## 0.19.0

- Switching timeframes and symbols is almost instant: once a chart loads, the other favourite timeframes and
  the watchlist symbols are downloaded in the background, and stored candles appear at once even if there are
  only a few of them (young symbols).
- The watchlist shows the last known prices immediately and fetches new ones from each source separately, so a
  slow TWS does not hold up the others; a price not confirmed by its source for over 5 minutes is dimmed and
  shows its time on hover.
- The progress bar, the line at the top and the dimming of the chart while loading are gone; progress is shown
  only in the status bar.

## 0.18.0

- The chart shows a progress bar while loading; as long as it still contains candles of the previous symbol
  or timeframe, it is dimmed with a label saying what is being loaded.
- A weekly or longer timeframe that has not been downloaded yet appears immediately, built from stored daily
  candles, and is replaced with the real data once the source responds.
- When TWS does not respond (e.g. an IBKR historical data server outage), the chart reports it after 20 s
  including the server name; previously it waited up to 80 s and then claimed no data was available.

## 0.17.0

- Sessions in the status bar match TradingView: Regular (RTH), Extended (ETH), 23 hours (23H – including the
  exchanges' night session 21:00–4:00 New York) and 24 hours (24H – including off-exchange overnight trading
  from 20:00). 23 and 24 hours are available for US stocks from Alpaca and IBKR; other sources have no night data.
- Extended for Alpaca and IBKR shows only 4:00–20:00 New York again (since 6 December 2026 it also contained the
  exchanges' night session). Existing ETH replays were switched to 23 hours, so their results don't change.

## 0.16.3

- The About dialog is a clearer window: links as buttons with coloured icons, application and computer
  details in two boxes, Changelog and Copy information at the bottom (handy for bug reports).

## 0.16.2

- The About dialog has a new look: logo and version at the top, tiles below (changelog, website, source
  code, bug report); technical details are collapsed, author and license are in the footer.
- The status bar is 20% taller with 20% larger text.

## 0.16.1

- “Apply to all charts” for the time zone, session and dividends is a checkbox: when on, the choice stays
  the same in all charts of the layout; when off, each chart keeps its own. It is saved with the layout.

## 0.16.0

- The time zone and the RTH / ETH session in the status bar belong to the chart (previously to the whole
  page) and are saved with the layout; “Apply to all charts” sets them for all charts at once. All charts
  take over the previous choice.
- Prices of stocks and ETFs from Yahoo, Alpaca and IBKR can be adjusted for dividends (ADJ / TRD in the
  status bar), so payouts no longer look like price drops. Alerts, scanner and replay keep using actual prices.
- The active chart can be maximized over the whole layout with a status bar button or ⌥ + Enter (Alt + Enter).
- A replay remembers the session it was created with, so results don't depend on the chart's choice when opened.

## 0.15.0

- A scanner recalculation takes milliseconds instead of tens of seconds and the table refreshes every 5 s
  (previously once a minute): candles are kept in memory and updated live from cTrader and Binance.
  Yahoo, Alpaca and IBKR are still queried once a minute.
- The first scanner calculation after startup or after adding the indicator uses candles from the database,
  so the table is there immediately; symbols with anything missing are filled in as they download.
- Clicking a ticker in the scanner table switches the chart to the symbol and to the scanner timeframe.
- The countdown to the next recalculation is gone from the scanner table.
- Empty stretches of cTrader history (weekends) are no longer downloaded again on every load.

## 0.14.1

- `run.sh` recreates the virtual environment when the Python it was built on is gone from the system
  (e.g. after a Homebrew upgrade); previously the launch ended with an error.

## 0.14.0

- The scanner table shows progress on later recalculations too (“calculating… 12/37”) and clicking
  the countdown starts a recalculation right away.

## 0.13.0

- The scanner table in the chart shows a countdown to the next recalculation below its rows; the recalculation
  runs exactly at the time shown (previously up to 15 s later).

## 0.12.2

- The scanner table row for the symbol shown in the chart is recalculated together with the chart, so a signal
  on the running candle in the table matches the chart (the table used to refresh only once a minute).

## 0.12.1

- The alert dialog fits the window even with a long condition source name (no horizontal scrollbar).

## 0.12.0

- Alpaca downloads history from the consolidated SIP feed (prices and volume from all US exchanges)
  instead of the IEX exchange alone; the free account gets SIP with a 15-minute delay, so IEX
  fills in the last minutes. Cached Alpaca candles are downloaded again once.

## 0.11.0

- Yahoo Finance shows pre-market and after-hours (4:00–20:00 ET) for US stocks and ETFs;
  the RTH / ETH session switch works for them. Cached Yahoo intraday candles are downloaded again once.

## 0.10.0

- A new alert pre-fills the Webhook URL (and whether it is on) from the last saved alert.
- The indicator alert dialog describes the condition source more clearly: current
  settings from the chart, or settings saved in the alert (same as chart / differs from chart).

## 0.9.2

- The custom indicator Svopex TTW is renamed to Svopex Levels (new id `svopex_levels`);
  it has to be added again to saved charts.

## 0.9.1

- Long / Short position shows its labels (P&L, Qty, Risk/reward, Target, Stop)
  only on hover or when selected; otherwise just the colored zones as in TradingView.

## 0.9.0

- The Text group in the toolbar offers annotations as in TradingView: note, price
  note, pin (text on hover), table, callout, comment, price label, signpost and
  flag mark; text is typed right in the chart.

## 0.8.1

- Bigger emoji picker and bigger emoji in it.
- Text Settings look as in TradingView (bigger rounded controls, taller text field
  selected on open); tabs in Settings dialogs with a bar; default font size 14.

## 0.8.0

- Text is typed right in the chart as in TradingView (click with the Text tool,
  type, click outside inserts the text).
- The zoom-out magnifier returns the chart to the default view as after start;
  it is shown only when the chart is not in the default view.
- The ruler from its own button no longer switches the Forecasts group.
- The trash is last in the toolbar, separated by a line; emoji is centered in its frame.

## 0.7.0

- Emoji has its own toolbar button with a picker as in TradingView (categories,
  recently used, hundreds of emoji); the chosen one is drawn right away by a click in the chart.
- Emoji is bigger and its size changes by dragging the corners of its frame.
- Cmd+Z / Ctrl+Z undoes the last drawing change (add, delete, move, size).
- The brush stays active after finishing a stroke, so more strokes can be drawn.
- The toolbar has separate Measure and Zoom in (drag to select a range) buttons
  and sections divided by a line.
- Right-clicking a tool in the favorites panel also offers Settings… with the default
  look of new drawings; the star button toggles the panel instantly.
- New brush and parallel channel icons.

## 0.6.0

- The brush draws a smooth curve without steps between bars (as in TradingView).
- Brush: Settings as in TradingView – line, arrow at the stroke start / end
  and background; Brushes and Shapes sections in the menu and a new brush icon.

## 0.5.4

- Selecting a drawing tool (toolbar, menu, favorites panel) responds instantly
  and the click is no longer lost while the app is loading data.

## 0.5.3

- Drawing starts on mouse button press: a drawing can be stretched by dragging
  and releasing (as in TradingView), click – click still works.

## 0.5.2

- Yahoo: weekly and monthly candles are built from daily ones, so the fake vertical
  lines disappear (e.g. VWRL.L 2013–2017 in holiday weeks, where Yahoo sent a price
  in another currency). Old Yahoo 1W–12M data is downloaded again once.

## 0.5.1

- Saved layouts keep their own drawings: a channel on US500 in one layout no longer
  shows up in another layout with US500. Copying a layout copies its drawings, deleting
  it deletes them; every layout starts with the existing drawings.

## 0.5.0

- Parallel channel like in TradingView: a dashed middle line and more levels
  (−0.25 to 1.25) with their own color and line, extend, background color and a
  Coordinates tab (first line points and the second line's price offset).

## 0.4.1

- Yahoo: weekly candles always start on Monday – they used to be built from the
  request's start day and had bogus tall wicks (e.g. VWRL.L); bad Yahoo wicks are
  also clipped by the same filter as IBKR.

## 0.4.0

- More timeframes like in TradingView: seconds (1s–45s, Binance), 3m, 30m, 45m,
  2h, 3h and months 1M, 3M, 6M, 12M; the menu shows only those the chart's source supports.

## 0.3.0

- Saved layouts like in TradingView: multiple named chart layouts (each with its own
  charts, symbols, timeframes and indicators), quick switching, Autosave, copy
  (also into an existing layout), rename and an Open layout list.

## 0.2.2

- IBKR: erroneous stock trades (e.g. VWCE at 3.00 instead of 168 EUR) are clipped
  in the chart like the bad wicks of forex, metals and CFDs.

## 0.2.1

- IBKR: foreign stocks and ETFs from search (e.g. VWCE on Xetra) now load – the
  symbol carries exchange and currency (`VWCE@IBIS2.EUR`), time and regular session by exchange.

## 0.2.0

- Fibonacci retracement and extension Settings like in TradingView: trend line,
  24 levels with custom value and colour, extend, background, Reverse, prices
  and level labels (values / percents, placement) and a Coordinates tab (price, bar).

## 0.1.0 (development version)

#### New and changed

- Changelog in the About dialog.
- Svopex TTW scanner: Russell 2000 (ETF `IWM`) now comes from Yahoo by default
  instead of IBKR, so it works without a running TWS.
- Yahoo hourly candles are built from 15m on full hours (native Yahoo candles start at :30).
- Faster symbol switch: the chart shows cached data at once and fills in the latest candles.
- Scanner alert before candle close only when the configured threshold is crossed.
- TPO indicator (Market Profile), FRVP drawing tool and chart snapshot (Download / Copy image).
- cTrader data source (forex, metals and CFDs with tick volume).
- Watchlist with sections and colour flags, dark / light / system theme.

#### First version contents

- Charts (11 types, timeframes 1m–1W) and layouts of 1–16 synchronised charts.
- Data sources Binance, Yahoo, Alpaca, Interactive Brokers and cTrader.
- 29 built-in indicators, COT report and custom indicators in Python.
- TradingView-like drawing tools, alerts (Telegram, webhook), scanner and replay.
- Czech and English interface.
