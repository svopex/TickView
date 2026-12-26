# TickView

Bezplatná open-source alternativa k TradingView – desktopová a webová aplikace
v Pythonu pro svíčkové grafy akcií, ETF, forexu, futures a kryptoměn. Běží
lokálně na Windows, macOS i Linuxu; zdarma, bez registrace a bez reklam.

**Web projektu: https://svopex.github.io/TickView/** (English:
https://svopex.github.io/TickView/en/) – funkce, srovnání s TradingView,
časté otázky a instalace.

*Free, open-source TradingView alternative written in Python – local stock,
forex and crypto charts for Windows, macOS and Linux.*

![TickView – svíčkový graf BTCUSDT s indikátory EMA, SMA a RSI a watchlistem](site/img/tickview-alternativa-k-tradingview-graf-btcusdt.webp)

TickView je nezávislý projekt a není spojen se společností TradingView, Inc.;
grafy vykresluje open-source knihovna Lightweight Charts™ od TradingView
(Apache 2.0). TradingView je ochranná známka společnosti TradingView, Inc.

## Funkce

- **Grafy** – 11 typů (svíčky, Heikin Ashi, Line, Area, Baseline…), timeframy
  1s–12M podle zdroje, motiv tmavý / světlý / podle systému, donačítání historie při
  posunu doleva, snímek grafu (Download / Copy image).
- **Stavová lišta** – volby aktivního grafu: časové pásmo, seance (Regular, Extended, 23 hours,
  24 hours), ceny upravené o dividendy (ADJ) nebo skutečné (TRD); zaškrtnuté „Použít na všechny
  grafy“ drží volbu stejnou v celém rozložení.
- **Více grafů** – rozložení 1–16 grafů se synchronizací symbolu, intervalu, crosshairu
  a času; zvětšení aktivního grafu (⌥ / Alt + Enter); pojmenovaná rozložení
  (Save / Open layout, Autosave) s vlastními kresbami.
- **Indikátory** – 29 vestavěných (SMA, EMA, VWAP, Bollinger, RSI, MACD, Volume,
  TPO – profily sbalit / rozložit pravým tlačítkem…), COT report a vlastní v Pythonu;
  Settings (Inputs / Style / Visibility) s živým náhledem v grafu, šablony.
- **Kreslení** – nástroje jako v TradingView (čáry, kanály, Fibonacci, pitchfork, obdélník,
  štětec, text a anotace psané v grafu – poznámka, štítek, špendlík, tabulka…, emoji po kategoriích, Long / Short position, FRVP, měřič, přiblížení oblasti)
  klikem i tažením, magnet, šablony, Settings s náhledem, viditelnost podle timeframu, Cmd/Ctrl+Z.
- **Watchlist** – více seznamů, sekce, barevné vlaječky, řazení, živé ceny
  (ztlumená = poslední známá, zdroj ji přes 5 minut nepotvrdil).
- **Alerty** – na cenu, čáru kresby nebo signál indikátoru; Telegram, webhook,
  toast a zvuk (poslední Webhook URL se předvyplní u dalšího alertu); vyhodnocuje
  je server i bez otevřené stránky.
- **Scanner** – indikátor se signály projde až 40 symbolů a výsledek ukáže
  tabulkou v grafu každých 5 s (cTrader a Binance živě, ostatní zdroje se stahují
  jednou za minutu; klik na ticker přepne graf na symbol a timeframe scanneru)
  nebo alertem jen v nastavený čas před zavřením svíčky.
- **Replay** – backtest ručních obchodů v historii: příkazy s SL / TP, spread,
  skluz, komise, statistiky a export do CSV.

Rozhraní je česky i anglicky (přepínač CS / EN). Aplikace data jen zobrazuje –
brokerovi žádné příkazy neposílá.

## Instalace a spuštění

Vyžadován Python 3.12 nebo 3.13 (3.14 zatím nepodporuje `numba` z `pandas-ta`).

Stažení bez gitu – macOS / Linux, resp. Windows 10/11:

    curl -L https://github.com/svopex/TickView/archive/refs/heads/main.tar.gz | tar xz
    curl.exe -L -o TickView.zip https://github.com/svopex/TickView/archive/refs/heads/main.zip && tar -xf TickView.zip

S gitem: `git clone https://github.com/svopex/TickView.git`. Aktualizace =
stejné příkazy znovu (nebo `git pull`); `data/` ani `config.yaml` se nepřepíšou.

- **macOS / Linux:** `./run.sh` – najde vhodný Python (chybí-li, stáhne ho do
  `.python/`), vytvoří `.venv`, doinstaluje závislosti a spustí aplikaci.
- **Windows:** dvojklik na `run-windows.bat` – navíc chybějící Python
  nainstaluje (bez administrátorských práv) a otevře prohlížeč.
- **Ručně:** `python3 -m venv .venv`, aktivace, `pip install -r requirements.txt`, `python main.py`.

Aplikace běží na http://localhost:8095. Parametry (předávají je i skripty): `--port 8090`,
`--open` (otevře prohlížeč), `--native` (nativní okno; na Linuxu GTK nebo Qt). Testy: `python -m unittest`.

Cache svíček, kresby, alerty a nastavení jsou v `data/tickview.db` (SQLite,
jinou složku určí `TICKVIEW_DATA_DIR`); symbol z cache se ukáže hned (chybějící týdny
a měsíce se zatím složí z denních svíček) a nejnovější svíčky se doplní ze zdroje. Po načtení
grafu se na pozadí stáhnou i ostatní oblíbené timeframy a symboly watchlistu, takže přepnutí
na ně nečeká na síť. API klíče jsou v `config.yaml` (necommituje se, šablona
`config.example.yaml`); upravit je lze i v aplikaci přes ozubené kolečko → Settings.

## Zdroje dat

Přehled zdrojů: Settings → Přehled zdrojů dat; hledání nabízí jen připojené zdroje.

| Zdroj | Trhy | Živá data | Potřebuje |
|---|---|---|---|
| Binance | krypto | websocket | nic |
| Yahoo Finance | akcie, ETF, indexy, forex, futures | polling | nic |
| Alpaca | americké akcie (historie SIP) | websocket 1m (IEX), jinak polling | API klíče (Basic zdarma) |
| Interactive Brokers | akcie, forex, kovy, CFD, futures | podle předplatného | běžící TWS / IB Gateway |
| cTrader | forex, kovy, CFD s tick volume | WebSocket | registrace Open API |
| CFTC | COT report (týdně) | – | nic (app token volitelně) |

- **Yahoo** – zpoždění ~15 min, intraday historie ~60 dní, u akcií z USA i pre-market a after-hours (RTH / ETH); 1h z 15m, týdny a měsíce z denních svíček, chybné knoty zastřižené.
- **Alpaca** – klíče v Settings → Alpaca nebo v sekci `alpaca` v `config.yaml`,
  platí po restartu; bez klíčů se zdroj nepřidá. Historie (neadjustovaná) je
  z konsolidovaného feedu SIP (všechny burzy USA); bezplatný účet ho má se
  zpožděním 15 min, poslední minuty a živé 1m svíčky jsou proto z IEX
  a při dalším načtení se nahradí daty ze SIP.
- **Interactive Brokers** – výchozí `127.0.0.1:7497`, clientId 30 (obsazený →
  zkusí další). Forex `EUR.USD`, kovy a CFD (`XAUUSD`, `IBDE40`…), zahraniční akcie
  s burzou a měnou (`VWCE@IBIS2.EUR`), futures `ES1!` nebo `KOŘEN1!@BURZA` (bez
  cenové úpravy, roll před expirací). Chybné knoty (MIDPOINT, obchody akcií) se
  zastřihují. Předplatná dat: Settings → Interactive Brokers → „Jak na předplatné dat“.
- **cTrader** – účet u brokera není potřeba, stačí registrace na
  https://openapi.ctrader.com. Tam založit aplikaci, Client ID, Secret, Access
  a Refresh token vložit do Settings → cTrader; token se obnovuje sám. Dodává
  i objem pro forex, kovy a CFD z IBKR (ruční mapování `ctrader.symbols`).
- **Seance** – americké akcie v čase New York: Regular 9:30–16:00, Extended 4:00–20:00,
  23 hours 21:00–20:00 (i noční seance burz, od 6. 12. 2026), 24 hours 20:00–20:00 (i noční
  obchodování mimo burzy: Alpaca z Blue Ocean, IBKR z burzy OVERNIGHT). 23 a 24 hours jen
  u Alpaca a IBKR. Alerty a scanner počítají se všemi svíčkami burz (23 hours).
- **Dividendy (ADJ)** – akcie a ETF z Yahoo, Alpaca a IBKR; každý zdroj počítá z vlastních
  upravených závěrů. Platí jen pro zobrazení: alerty, scanner, replay i kresby drží skutečné ceny.
- **COT** – trh se odvodí ze symbolu (futures, forex, kovy, indexy, krypto),
  jinak se zadá kód CFTC; report platí v grafu až od zveřejnění (pátek 15:30 NY).

## Vlastní indikátory

Každý indikátor má adresář `tickview/indicators/custom/<název>/` se souborem
`indicator.py` (třída odvozená od `Indicator` z `tickview/indicators/api.py`
a proměnná `INDICATOR`), překlady v `locales.py` (slovník `EN`, předává
ho atribut `translations`), `README.md` a testy v `tests/` (s `__init__.py`;
`python -m unittest` je najde). Je zcela samostatný: importuje jen
`tickview.indicators.api` a pandas / numpy (i v testech), dostane svíčky, parametry
a `Context` a vrací `Result` – čáry, úsečky, značky, signály pro scanner
a alerty, tabulky, pozadí panelu a profily TPO. Externí data (COT) si vyžádá
v `data_requirements`. Nový indikátor = nový adresář; chyba importu nebo jiná
`API_VERSION` se ukáže v kategorii Vlastní a ostatní indikátory fungují dál.
Zdrojový kód originálu (Pine, MQL) patří do `source/`. Nový indikátor podle
popisu nebo převodem ze `source/` vytvoří v Claude Code skill `new-custom-indikator`.

## Struktura projektu

- `main.py` – vstupní bod (CLI parametry, spuštění UI); `run.sh`,
  `run-windows.bat` a `tools/` – spouštění, kontrola verze Pythonu a překladů
- `tickview/providers/` – zdroje dat za rozhraním `DataProvider` (`base.py`);
  nový zdroj = modul + řádek v `__init__.py`
- `tickview/logic/` – logika bez UI: cache SQLite, alerty, scanner, replay,
  COT, objem, styly a šablony, watchlisty, rozložení, seance
- `tickview/services/` – služby na pozadí: alerty, scanner, replay,
  připomínky, notifikace (Telegram, webhook), COT a objem, ceny watchlistu,
  přednačítání historie
- `tickview/indicators/` – rozhraní (`api.py`), vestavěné (`builtin.py`), COT,
  registr a výpočet; vlastní indikátory v `custom/`
- `tickview/ui/` – NiceGUI stránka (`main_window.py`), graf (`chart_pane.py`,
  `lightweight_chart.py`), dialogy a `static/` (JS grafu, CSS, vendored
  Lightweight Charts 4.2.3)
- `tickview/i18n.py` + `tickview/locales/` – překlady: české texty jsou klíče;
  nové texty vždy přes `tr()` / `N_()`, v JS `tvTr()` se slovníkem `js.py`
  (úplnost hlídá `tools/i18n_check.py`)
- `tests/` – unit testy; `CHANGELOG.md` (+ `.en.md`) – změny podle verzí (O aplikaci);
  commit s viditelnou změnou zvýší `__version__` (oprava = patch, funkce = minor) a zapíše ji do obou changelogů
- `index.html`, `en/`, `site/` – web projektu (aplikace ho nepoužívá)

## Web projektu (GitHub Pages)

Statický web `index.html` (cs) a `en/index.html` (en) se sdílenými assety
v `site/`; obsah obou verzí udržujeme 1:1. Nasazení: Settings → Pages →
větev `main`, složka `/ (root)`. Náhled: `python3 -m http.server`. Při úpravách:

- změna souborů v `site/` → zvýšit `?v=` u odkazů na CSS a JS v obou HTML;
- změna FAQ → text na stránce i v JSON-LD `FAQPage`;
- nová verze aplikace → `softwareVersion` v JSON-LD;
- změna obsahu → `lastmod` v `sitemap.xml`.

E-mail je v `data-email` obrácený a v base64 (skládá ho `site/script.js`);
`llms.txt` je popis pro jazykové modely, `632709df….txt` klíč IndexNow.

## Licence

Copyright 2026 Svopex. Projekt je licencovaný pod [Apache License 2.0](LICENSE).
Vendored knihovna Lightweight Charts v `tickview/ui/static/` má vlastní licenci
Apache-2.0 (Copyright TradingView, Inc.).
