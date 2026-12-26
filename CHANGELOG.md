# Seznam změn

Změny TickView podle verzí, nejnovější nahoře. V aplikaci: O aplikaci → Historie změn.

## 0.19.0

- Přepnutí timeframu a symbolu je téměř okamžité: po načtení grafu se na pozadí stáhnou i ostatní oblíbené
  timeframy a symboly watchlistu a uložené svíčky se ukážou hned, i když je jich jen pár (mladé symboly).
- Watchlist ukáže hned poslední známé ceny a nové stahuje z každého zdroje zvlášť, pomalá TWS nezdrží ostatní;
  cena, kterou zdroj přes 5 minut nepotvrdil, je ztlumená a po najetí myší ukáže svůj čas.
- Progressbar, pruh nahoře a ztlumení grafu při načítání jsou pryč; průběh ukazuje jen stavová lišta.

## 0.18.0

- Graf při načítání ukazuje progressbar; dokud v něm jsou svíčky předchozího symbolu nebo timeframu, je
  ztlumený s popiskem, co se načítá.
- Týdenní a delší timeframe, který ještě není stažený, se ukáže hned složený z uložených denních svíček
  a po odpovědi zdroje se nahradí skutečnými daty.
- Když TWS neodpoví (např. výpadek serveru historie IBKR), graf to ohlásí po 20 s i s názvem serveru;
  dřív čekal až 80 s a pak tvrdil, že data nejsou dostupná.

## 0.17.0

- Seance ve stavové liště jsou jako v TradingView: Regular (RTH), Extended (ETH), 23 hours (23H – i noční
  seance burz 21:00–4:00 New York) a 24 hours (24H – i noční obchodování mimo burzy od 20:00).
  23 a 24 hours mají americké akcie z Alpaca a IBKR, ostatní zdroje noční data neposílají.
- Extended ukazuje u Alpaca a IBKR zase jen 4:00–20:00 New York (od 6. 12. 2026 v něm byla i noční
  seance burz). Dosavadní replaye s ETH přešly na 23 hours, jejich výsledky se nemění.

## 0.16.3

- Dialog O aplikaci je přehlednější okno: odkazy jako tlačítka s barevnými ikonami, údaje o aplikaci
  a počítači ve dvou boxech, dole Historie změn a Kopírovat informace (hodí se do hlášení chyby).

## 0.16.2

- Dialog O aplikaci má nový vzhled: nahoře logo a verze, pod nimi dlaždice (seznam změn, web, zdrojový
  kód, nahlášení chyby); technické údaje jsou sbalené, autor a licence v patičce.
- Stavová lišta je o 20 % vyšší a má o 20 % větší písmo.

## 0.16.1

- „Použít na všechny grafy“ u časového pásma, seance a dividend je zaškrtávátko: zapnuté drží volbu
  stejnou ve všech grafech rozložení, vypnuté nechá každému grafu vlastní. Ukládá se s rozložením.

## 0.16.0

- Časové pásmo a seance RTH / ETH ve stavové liště patří ke grafu (dřív platily pro celou stránku)
  a ukládají se s rozložením; „Použít na všechny grafy“ je nastaví všem najednou. Dosavadní volbu
  převezmou všechny grafy.
- Ceny akcií a ETF z Yahoo, Alpaca a IBKR lze upravit o dividendy (ADJ / TRD ve stavové liště),
  výplaty pak v grafu nevypadají jako propad. Alerty, scanner a replay počítají dál se skutečnými cenami.
- Aktivní graf lze zvětšit přes celé rozložení tlačítkem ve stavové liště nebo ⌥ + Enter (Alt + Enter).
- Replay si pamatuje seanci, se kterou vznikl, takže výsledky nezávisí na volbě grafu při otevření.

## 0.15.0

- Přepočet scanneru trvá milisekundy místo desítek sekund a tabulka se obnovuje každých 5 s
  (dřív jednou za minutu): svíčky drží v paměti a z cTrader a Binance je aktualizuje živě.
  Yahoo, Alpaca a IBKR se dál dotazují jednou za minutu.
- První výpočet scanneru po startu nebo přidání indikátoru vychází ze svíček v databázi, tabulka
  je proto hned; symboly, kterým v ní něco chybí, se doplňují průběžně.
- Klik na ticker v tabulce scanneru přepne graf na symbol i na timeframe scanneru.
- Z tabulky scanneru zmizel odpočet do dalšího přepočtu.
- Prázdné úseky historie cTrader (víkend) se už nestahují znovu při každém načtení.

## 0.14.1

- `run.sh` vytvoří virtuální prostředí znovu, když ze systému zmizel Python, nad kterým vzniklo
  (např. po upgradu přes Homebrew); dřív spuštění skončilo chybou.

## 0.14.0

- Tabulka scanneru ukazuje průběh i u dalších přepočtů („počítám… 12/37“) a klik na odpočet
  spustí přepočet hned.

## 0.13.0

- Tabulka scanneru v grafu ukazuje pod řádky odpočet do dalšího přepočtu; přepočet proběhne
  přesně v ukázaném čase (dřív až o 15 s později).

## 0.12.2

- Řádek tabulky scanneru pro symbol zobrazený v grafu se přepočítává spolu s grafem, takže signál
  na běžící svíčce v tabulce odpovídá grafu (dřív se tabulka obnovovala jen jednou za minutu).

## 0.12.1

- Dialog alertu se vejde do okna i s dlouhým názvem zdroje podmínky (bez vodorovného posuvníku).

## 0.12.0

- Alpaca stahuje historii z konsolidovaného feedu SIP (ceny a objem ze všech burz USA)
  místo samotné burzy IEX; bezplatný účet má SIP se zpožděním 15 min, poslední minuty
  proto doplní IEX. Svíčky Alpaca v cache se jednou stáhnou znovu.

## 0.11.0

- Yahoo Finance ukazuje u amerických akcií a ETF i pre-market a after-hours (4:00–20:00 ET);
  přepínač seance RTH / ETH u nich funguje. Intraday svíčky Yahoo v cache se jednou stáhnou znovu.

## 0.10.0

- Nový alert předvyplní Webhook URL (a její zapnutí) z naposledy uloženého alertu.
- Dialog alertu na indikátor srozumitelněji popisuje zdroj podmínky: aktuální
  nastavení z grafu, nebo nastavení uložené v alertu (shodné s grafem / liší se od grafu).

## 0.9.2

- Vlastní indikátor Svopex TTW se jmenuje Svopex Levels (nové id `svopex_levels`);
  v uložených grafech ho je potřeba přidat znovu.

## 0.9.1

- Long / Short position ukazuje štítky (P&L, Qty, Risk/reward, Target, Stop)
  jen po najetí myší nebo při výběru; jinak jen barevné zóny jako v TradingView.

## 0.9.0

- Skupina Text v liště nabízí anotace jako v TradingView: poznámku, cenovou
  poznámku, špendlík (text po najetí myší), tabulku, bublinu s odkazem, komentář,
  cenový štítek, rozcestník a vlaječku; text se píše přímo v grafu.

## 0.8.1

- Větší výběr emoji i emoji v něm.
- Settings textu vzhledem jako v TradingView (větší zaoblené prvky, vyšší pole
  textu označené po otevření); záložky v dialozích Settings s proužkem; výchozí písmo 14.

## 0.8.0

- Text se píše přímo v grafu jako v TradingView (klik nástrojem Text, psaní,
  klik mimo vloží text).
- Lupa s mínusem vrátí graf do výchozího zobrazení jako po startu; vidět je,
  jen když graf ve výchozím zobrazení není.
- Pravítko ze samostatného tlačítka už nepřepíná skupinu Prognózy.
- Koš je v liště poslední, oddělený čarou; emoji je vystředěné v rámečku.

## 0.7.0

- Emoji má v liště vlastní tlačítko s výběrem jako v TradingView (kategorie,
  naposledy použité, stovky emoji); vybrané se klikem do grafu rovnou zakreslí.
- Emoji je větší a jeho velikost se mění tažením rohů rámečku.
- Cmd+Z / Ctrl+Z vrátí poslední úpravu kreseb (přidání, smazání, posun, velikost).
- Štětec zůstává po dokončení tahu aktivní, lze kreslit další tahy.
- Lišta má samostatná tlačítka Měřič a Přiblížit oblast (výběr úseku tažením)
  a sekce oddělené čarou.
- Pravý klik na nástroj v panelu oblíbených nabízí i Settings… s výchozím
  vzhledem nových kreseb; panel se tlačítkem hvězdy přepíná okamžitě.
- Nové ikony štětce a paralelního kanálu.

## 0.6.0

- Štětec kreslí plynulou křivku bez schodů po barech (jako v TradingView).
- Štětec: Settings jako v TradingView – čára, šipka na začátku / konci tahu
  a pozadí; v nabídce sekce Štětce a Tvary a nová ikona štětce.

## 0.5.4

- Výběr kreslicího nástroje (lišta, nabídka, panel oblíbených) reaguje okamžitě
  a kliknutí se už neztratí, když aplikace zrovna načítá data.

## 0.5.3

- Kreslení začíná už stiskem tlačítka myši: kresbu lze natáhnout tažením
  a puštěním (jako v TradingView), dál funguje i klik – klik.

## 0.5.2

- Yahoo: týdenní a měsíční svíčky se skládají z denních – zmizí falešné svislé
  čáry (např. VWRL.L 2013–2017 v týdnech se svátkem, kde Yahoo posílalo cenu
  v jiné měně). Stará data 1W–12M z Yahoo se jednou stáhnou znovu.

## 0.5.1

- Uložená rozložení mají kresby samostatně: kanál na US500 v jednom rozložení se
  v jiném rozložení s US500 neukáže. Kopie rozložení převezme i kresby, smazání
  je smaže; dosavadní kresby dostane každé rozložení jako výchozí stav.

## 0.5.0

- Paralelní kanál jako v TradingView: přerušovaná středová čára a další úrovně
  (−0,25 až 1,25) s vlastní barvou a čárou, prodloužení, barva pozadí a záložka
  Coordinates (body první čáry a cenový posun druhé).

## 0.4.1

- Yahoo: týdenní svíčky začínají vždy v pondělí – dřív se skládaly od dne začátku
  dotazu a měly chybné vysoké knoty (např. VWRL.L); chybné knoty Yahoo se navíc
  zastřihují stejným filtrem jako u IBKR.

## 0.4.0

- Další timeframy jako v TradingView: sekundy (1s–45s, Binance), 3m, 30m, 45m,
  2h, 3h a měsíce 1M, 3M, 6M, 12M; nabídka ukazuje jen ty, které zdroj grafu umí.

## 0.3.0

- Uložená rozložení jako v TradingView: více pojmenovaných rozložení grafů (každé
  s vlastními grafy, symboly, timeframy a indikátory), rychlé přepínání, Autosave,
  kopie (i do existujícího rozložení), přejmenování a seznam Open layout.

## 0.2.2

- IBKR: chybné obchody akcií (např. VWCE za 3,00 místo 168 EUR) se v grafu
  zastřihují stejně jako chybné knoty forexu, kovů a CFD.

## 0.2.1

- IBKR: zahraniční akcie a ETF z hledání (např. VWCE na Xetře) se načtou – symbol
  nese burzu a měnu (`VWCE@IBIS2.EUR`), čas a hlavní seance podle burzy.

## 0.2.0

- Settings Fibonacci retracement a extension jako v TradingView: trendová čára,
  24 úrovní s vlastní hodnotou a barvou, prodloužení, pozadí, Reverse, ceny
  a popisky úrovní (hodnoty / procenta, umístění) a záložka Coordinates (cena, bar).

## 0.1.0 (vývojová verze)

#### Novinky a změny

- Seznam změn v dialogu O aplikaci.
- Scanner Svopex TTW: Russell 2000 (ETF `IWM`) se ve výchozím stavu bere z Yahoo
  místo IBKR, takže funguje i bez spuštěné TWS.
- Hodinové svíčky Yahoo se skládají z 15m na celé hodiny (Yahoo nativně začíná v :30).
- Rychlejší přepnutí symbolu: graf ukáže hned data z cache a nejnovější svíčky doplní.
- Alert scanneru před zavřením svíčky jen při překročení nastaveného prahu.
- Indikátor TPO (Market Profile), kreslicí nástroj FRVP a snímek grafu (Download / Copy image).
- Zdroj dat cTrader (forex, kovy a CFD s tick volume).
- Watchlist se sekcemi a barevnými vlaječkami, motiv tmavý / světlý / podle systému.

#### Obsah první verze

- Grafy (11 typů, timeframy 1m–1W) a rozložení 1–16 grafů se synchronizací.
- Zdroje dat Binance, Yahoo, Alpaca, Interactive Brokers a cTrader.
- 29 vestavěných indikátorů, COT report a vlastní indikátory v Pythonu.
- Kreslicí nástroje jako v TradingView, alerty (Telegram, webhook), scanner a replay.
- Rozhraní česky i anglicky.
