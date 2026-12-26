"""Logická vrstva: SQLite cache svíček a nastavení, skládání historie.

Blokující operace sqlite3 běží přes asyncio.to_thread, aby nikdy nezdržely UI.
"""

import asyncio
import json
import logging
import sqlite3
from typing import Callable, Optional
from weakref import WeakValueDictionary

from tickview.i18n import tr
from tickview.logic.volume import VOLUME_TIMEFRAMES, merge_volume, volume_fetch_span
from tickview.providers.all_hours import AllHoursProvider
from tickview.providers.base import (
    DAY_MS,
    SPIKE_NEIGHBORS,
    TIMEFRAME_MS,
    Candle,
    DataProvider,
    clean_float32_price,
    clip_spikes,
    is_closed,
    merge_candles,
    utc_now_ms,
)

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS klines (
    source     TEXT    NOT NULL,
    symbol     TEXT    NOT NULL,
    timeframe  TEXT    NOT NULL,
    open_time  INTEGER NOT NULL,
    open       REAL    NOT NULL,
    high       REAL    NOT NULL,
    low        REAL    NOT NULL,
    close      REAL    NOT NULL,
    volume     REAL    NOT NULL,
    PRIMARY KEY (source, symbol, timeframe, open_time)
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drawings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    source     TEXT    NOT NULL,
    symbol     TEXT    NOT NULL,
    timeframe  TEXT    NOT NULL,
    kind       TEXT    NOT NULL,
    points     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drawings
    ON drawings (source, symbol, timeframe);
CREATE TABLE IF NOT EXISTS watchlist (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    source  TEXT    NOT NULL,
    symbol  TEXT    NOT NULL,
    added_at TEXT   NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source, symbol)
);
-- Pojmenované seznamy symbolů (více watchlistů jako v TradingView)
CREATE TABLE IF NOT EXISTS watchlists (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name  TEXT    NOT NULL
);
-- Symboly seznamů; stejný symbol může být ve více seznamech
CREATE TABLE IF NOT EXISTS watchlist_items (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id  INTEGER NOT NULL,
    source   TEXT    NOT NULL,
    symbol   TEXT    NOT NULL,
    UNIQUE (list_id, source, symbol)
);
-- Sekce seznamu symbolů (skupiny se záhlavím, sbalitelné jako v TradingView)
CREATE TABLE IF NOT EXISTS watchlist_sections (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id    INTEGER NOT NULL,
    name       TEXT    NOT NULL,
    position   INTEGER NOT NULL DEFAULT 0,
    collapsed  INTEGER NOT NULL DEFAULT 0
);
-- Vlaječky symbolů (barevné značky jako v TradingView): platí pro symbol
-- ve všech seznamech, color = klíč z tickview.logic.watchlists.FLAG_COLORS
CREATE TABLE IF NOT EXISTS symbol_flags (
    source  TEXT NOT NULL,
    symbol  TEXT NOT NULL,
    color   TEXT NOT NULL,
    PRIMARY KEY (source, symbol)
);
-- Intervaly (UTC ms), které už byly stažené ze sítě a jsou v cache kompletní;
-- mezery mezi svíčkami uvnitř nich jsou skutečné (noc, víkend), ne díry
CREATE TABLE IF NOT EXISTS fetched_ranges (
    source     TEXT    NOT NULL,
    symbol     TEXT    NOT NULL,
    timeframe  TEXT    NOT NULL,
    start_ms   INTEGER NOT NULL,
    end_ms     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fetched_ranges
    ON fetched_ranges (source, symbol, timeframe);
-- Alerty (jako v TradingView): stav ve sloupcích, definice (podmínka, cíl,
-- trigger, expirace, zpráva, notifikace) jako JSON ve sloupci spec
CREATE TABLE IF NOT EXISTS alerts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT    NOT NULL,
    symbol        TEXT    NOT NULL,
    timeframe     TEXT    NOT NULL,
    spec          TEXT    NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    status        TEXT    NOT NULL DEFAULT 'active',
    created_at    INTEGER NOT NULL,
    last_fired_at INTEGER,
    fire_count    INTEGER NOT NULL DEFAULT 0
);
-- Historie spuštěných alertů (log) včetně výsledku odeslání notifikací
CREATE TABLE IF NOT EXISTS alert_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id   INTEGER NOT NULL,
    fired_at   INTEGER NOT NULL,
    source     TEXT    NOT NULL,
    symbol     TEXT    NOT NULL,
    timeframe  TEXT    NOT NULL,
    price      REAL    NOT NULL,
    message    TEXT    NOT NULL,
    delivery   TEXT,
    seen       INTEGER NOT NULL DEFAULT 0
);
-- Session replaye (backtest ručních obchodů jako ve FX Replay): symbol,
-- základní timeframe, začátek a kurzor (ms UTC), nastavení účtu (JSON),
-- příkazy uživatele s časem zadání (JSON; stav účtu se z nich přepočítá),
-- poznámky a štítky obchodů (JSON), souhrn pro seznam sessions (JSON) a
-- indikátory grafů v session podle pořadí grafu v rozložení (JSON) – oddělené
-- od živých grafů i od ostatních sessions; trading_session = obchodní seance
-- (logic/sessions.py), se kterou se replay počítá
CREATE TABLE IF NOT EXISTS replay_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    source      TEXT    NOT NULL,
    symbol      TEXT    NOT NULL,
    base_tf     TEXT    NOT NULL,
    start_ms    INTEGER NOT NULL,
    cursor_ms   INTEGER NOT NULL,
    settings    TEXT    NOT NULL,
    commands    TEXT    NOT NULL DEFAULT '[]',
    annotations TEXT    NOT NULL DEFAULT '{}',
    summary     TEXT    NOT NULL DEFAULT '{}',
    indicators  TEXT    NOT NULL DEFAULT '{}',
    trading_session TEXT NOT NULL DEFAULT 'rth',
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);
-- COT report CFTC: řádky API jednoho trhu (JSON) a čas posledního stažení (ms UTC)
CREATE TABLE IF NOT EXISTS cot_reports (
    market     TEXT    PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    rows       TEXT    NOT NULL
);
-- Úprava cen o dividendy (ADJ): kroky [[ex-datum, faktor cen před ním], …] (JSON)
-- a čas posledního stažení (ms UTC); svíčky v klines zůstávají ve skutečných cenách
CREATE TABLE IF NOT EXISTS dividend_steps (
    source     TEXT    NOT NULL,
    symbol     TEXT    NOT NULL,
    fetched_at INTEGER NOT NULL,
    steps      TEXT    NOT NULL,
    PRIMARY KEY (source, symbol)
);
"""

# Název seznamu, který vznikne při prvním spuštění (a do kterého se převede
# původní jediný watchlist)
DEFAULT_WATCHLIST_NAME = "Watchlist"

# Migrace pro starší databáze: sloupce color, text a options (JSON se šířkou
# a stylem čáry) v tabulce drawings, indicators v replay_sessions a sekce
# s vlastním pořadím (section_id, position ve watchlist_items, free_position
# = pořadí skupiny symbolů bez sekce ve watchlists), layout v drawings
# (id uloženého rozložení, ke kterému kresba patří) – přidané
# dodatečně, CREATE TABLE IF NOT EXISTS je do existující tabulky nepřidá
_MIGRATIONS = """
ALTER TABLE drawings ADD COLUMN color TEXT;
ALTER TABLE drawings ADD COLUMN text TEXT;
ALTER TABLE drawings ADD COLUMN options TEXT;
ALTER TABLE replay_sessions ADD COLUMN indicators TEXT NOT NULL DEFAULT '{}';
ALTER TABLE watchlist_items ADD COLUMN section_id INTEGER;
ALTER TABLE watchlist_items ADD COLUMN position INTEGER;
ALTER TABLE watchlists ADD COLUMN free_position INTEGER NOT NULL DEFAULT 0;
ALTER TABLE drawings ADD COLUMN layout TEXT NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS idx_drawings_layout ON drawings (layout);
"""


# Předpona zdroje (sloupec source) kreseb session replaye
REPLAY_SOURCE_PREFIX = "replay-"

# Jednorázové mazání svíček z cache: (verze schématu, zdroj, podmínka SQL na timeframe,
# None = všechny timeframy zdroje).
# Seznamy timeframů jsou pevné – migrace musí dělat totéž i po budoucích změnách konstant.
#   2: Yahoo 1h svíčky byly nativní (u akcií z USA od :30), teď se skládají z 15m na celé hodiny
#   3: Yahoo týdny začínaly dnem začátku dotazu (chybná maxima), teď od pondělí
#   4: Yahoo týdny a měsíce byly nativní (chybné ceny v týdnech se svátkem), teď z 1D
#   5: Yahoo intraday svíčky byly jen z hlavní seance, teď i s pre-market a after-hours
#   6: Alpaca historie byla jen z burzy IEX, teď konsolidovaná SIP (všechny burzy)
_CACHE_DROPS = (
    (2, "yahoo", "timeframe = '1h'"),
    (3, "yahoo", "timeframe = '1W'"),
    (4, "yahoo", "timeframe IN ('1W', '1M', '3M', '6M', '12M')"),
    (5, "yahoo", "timeframe NOT IN ('1D', '1W', '1M', '3M', '6M', '12M')"),
    (6, "alpaca", None),
)
# Verze dat databáze (PRAGMA user_version) po všech jednorázových úpravách v _migrate_sync
_DATA_VERSION = 7


def replay_drawing_source(session_id: int) -> str:
    """Zdroj (sloupec source) kreseb session replaye – kresby replaye jsou oddělené od živých."""
    return f"{REPLAY_SOURCE_PREFIX}{session_id}"


class KlineCache:
    """Ukládá svíčky a nastavení do SQLite; operace jsou serializované zámkem."""

    def __init__(self, db_path):
        self._db_path = str(db_path)
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = asyncio.Lock()
        # Zámky stahování řad (download_lock); nepoužívaný zámek sám zmizí
        self._download_locks: WeakValueDictionary[tuple[str, str, str], asyncio.Lock] = WeakValueDictionary()
        # True = init() databázi teprve založil (první spuštění po instalaci)
        self.created = False

    def download_lock(self, source: str, symbol: str, timeframe: str) -> asyncio.Lock:
        """Zámek stahování jedné řady svíček: kdo chce totéž, počká a stáhne jen to, co v cache ještě chybí."""
        return self._download_locks.setdefault((source, symbol, timeframe), asyncio.Lock())

    async def init(self) -> None:
        """Otevře databázi a vytvoří schéma (volá se při startu aplikace)."""
        async with self._lock:
            # check_same_thread=False: operace posíláme do to_thread, vždy pod zámkem
            self._conn = await asyncio.to_thread(
                sqlite3.connect, self._db_path, check_same_thread=False
            )
            # Databáze bez tabulky settings je nová = první spuštění po instalaci
            # (aktualizace aplikace složku data/ zachová)
            self.created = not await asyncio.to_thread(self._table_exists_sync, "settings")
            # WAL a synchronous=NORMAL: commit bez čekání na fsync celé databáze
            # (zápisy cache při načítání grafu, scanneru a alertů jsou rychlejší);
            # při pádu systému se ztratí nanejvýš poslední transakce, ne integrita
            await asyncio.to_thread(self._conn.execute, "PRAGMA journal_mode=WAL")
            await asyncio.to_thread(self._conn.execute, "PRAGMA synchronous=NORMAL")
            await asyncio.to_thread(self._conn.executescript, _SCHEMA)
            await asyncio.to_thread(self._migrate_sync)

    async def close(self) -> None:
        """Zavře databázi (při ukončení aplikace)."""
        async with self._lock:
            if self._conn is not None:
                await asyncio.to_thread(self._conn.close)
                self._conn = None

    def _table_exists_sync(self, name: str) -> bool:
        """Zjistí, zda databáze obsahuje tabulku daného jména."""
        cur = self._conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,))
        return cur.fetchone() is not None

    def _migrate_sync(self) -> None:
        """Spustí migrace, které musí odolat už existujícímu schématu."""
        # Každý ALTER zvlášť – už existující sloupec nesmí přeskočit zbytek
        for statement in _MIGRATIONS.strip().split(";"):
            if not statement.strip():
                continue
            try:
                self._conn.execute(statement)
            except sqlite3.OperationalError:
                # Sloupce už existují – migrace se přeskočí
                pass
        # Příznak přečtení záznamů logu: při přidání sloupce do starší databáze
        # označíme dosavadní záznamy jako přečtené (odznak Log jinak naskočí
        # na počet celé historie); nové záznamy začínají nepřečtené
        try:
            self._conn.execute("ALTER TABLE alert_log ADD COLUMN seen INTEGER NOT NULL DEFAULT 0")
            self._conn.execute("UPDATE alert_log SET seen = 1")
        except sqlite3.OperationalError:
            # Sloupec už existuje
            pass
        # Obchodní seance replaye bývala společným nastavením stránky (session):
        # dosavadní replaye se počítaly s ním, tak si ho převezmou
        try:
            self._conn.execute("ALTER TABLE replay_sessions ADD COLUMN trading_session TEXT NOT NULL DEFAULT 'rth'")
            self._conn.execute(
                "UPDATE replay_sessions SET trading_session = 'eth' "
                "WHERE EXISTS (SELECT 1 FROM settings WHERE key = 'session' AND value = 'eth')"
            )
        except sqlite3.OperationalError:
            # Sloupec už existuje
            pass
        # Jednorázově (verze schématu 1): svíčky Yahoo uložené dřív se šumem
        # převodu z float32 (23.11000061) očistíme stejně jako nově stažené;
        # další jednorázové úpravy dat zvyšují _DATA_VERSION
        schema_version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if schema_version < 1:
            self._conn.create_function("clean_float32_price", 1, clean_float32_price, deterministic=True)
            self._conn.execute(
                "UPDATE klines SET open = clean_float32_price(open), high = clean_float32_price(high), "
                "low = clean_float32_price(low), close = clean_float32_price(close) WHERE source = 'yahoo'"
            )
        # Jednorázově (verze 2–6): svíčky stažené dřív jinak se zahodí
        # i se záznamy o stažených úsecích a stáhnou se znovu (viz _CACHE_DROPS)
        for version, source, condition in _CACHE_DROPS:
            if schema_version < version:
                where = f"source = ? AND {condition}" if condition else "source = ?"
                for table in ("klines", "fetched_ranges"):
                    self._conn.execute(f"DELETE FROM {table} WHERE {where}", (source,))
        # Verze 7: ETH u Alpaca a IBKR ukazovalo i noční seanci burz, teď je to
        # volba 23h – dosavadní replaye si ji převezmou, aby se jejich výsledky nezměnily
        if schema_version < 7:
            self._conn.execute(
                "UPDATE replay_sessions SET trading_session = '23h' "
                "WHERE trading_session = 'eth' AND source IN ('alpaca', 'ibkr')"
            )
        if schema_version < _DATA_VERSION:
            self._conn.execute(f"PRAGMA user_version = {_DATA_VERSION}")
        # Bez seznamů (první spuštění nebo databáze s jediným watchlistem):
        # vytvoříme výchozí seznam a převedeme do něj symboly původní tabulky
        if self._conn.execute("SELECT COUNT(*) FROM watchlists").fetchone()[0] == 0:
            cur = self._conn.execute("INSERT INTO watchlists (name) VALUES (?)", (DEFAULT_WATCHLIST_NAME,))
            self._conn.execute(
                "INSERT OR IGNORE INTO watchlist_items (list_id, source, symbol) "
                "SELECT ?, source, symbol FROM watchlist ORDER BY id",
                (cur.lastrowid,),
            )
        # Symboly bez vlastního pořadí (ze starší verze) seřadíme podle přidání
        self._conn.execute("UPDATE watchlist_items SET position = id WHERE position IS NULL")
        self._conn.commit()

    async def load(
        self,
        source: str,
        symbol: str,
        timeframe: str,
        start_ms: Optional[int] = None,
        end_ms: Optional[int] = None,
    ) -> list[Candle]:
        """Vrátí svíčky z cache vzestupně podle času, volitelně omezené intervalem."""
        async with self._lock:
            rows = await asyncio.to_thread(
                self._load_sync, source, symbol, timeframe, start_ms, end_ms
            )
        return [Candle(*row) for row in rows]

    def _load_sync(
        self,
        source: str,
        symbol: str,
        timeframe: str,
        start_ms: Optional[int],
        end_ms: Optional[int],
    ) -> list[tuple]:
        cur = self._conn.execute(
            """
            SELECT open_time, open, high, low, close, volume
            FROM klines
            WHERE source = ? AND symbol = ? AND timeframe = ?
              AND (? IS NULL OR open_time >= ?)
              AND (? IS NULL OR open_time <= ?)
            ORDER BY open_time
            """,
            (source, symbol, timeframe, start_ms, start_ms, end_ms, end_ms),
        )
        return cur.fetchall()

    async def load_recent(
        self, keys: list[tuple[str, str, str]], end_ms: int, count: int
    ) -> list[tuple[list[Candle], list[tuple[int, int]]]]:
        """Posledních count svíček před end_ms a stažené intervaly pro mnoho symbolů jedním voláním.

        Parametry:
            keys: trojice (zdroj, symbol, timeframe); výsledky jsou ve stejném pořadí.
        """
        async with self._lock:
            return await asyncio.to_thread(self._load_recent_sync, keys, end_ms, count)

    def _load_recent_sync(
        self, keys: list[tuple[str, str, str]], end_ms: int, count: int
    ) -> list[tuple[list[Candle], list[tuple[int, int]]]]:
        result = []
        for key in keys:
            before, _after = self._neighbors_sync(*key, end_ms, end_ms, count)
            result.append(([Candle(*row) for row in reversed(before)], self._fetched_ranges_sync(*key)))
        return result

    async def neighbors(
        self, source: str, symbol: str, timeframe: str, start_ms: int, end_ms: int, count: int
    ) -> tuple[list[Candle], list[Candle]]:
        """Až count svíček z cache těsně před start_ms a těsně po end_ms (obojí vzestupně).

        Počítá se podle počtu svíček, ne času – přes víkend nebo noc tak
        okolí nechybí (filtr chybných knotů na okraji načteného úseku).
        """
        async with self._lock:
            before, after = await asyncio.to_thread(
                self._neighbors_sync, source, symbol, timeframe, start_ms, end_ms, count
            )
        return [Candle(*row) for row in reversed(before)], [Candle(*row) for row in after]

    def _neighbors_sync(
        self, source: str, symbol: str, timeframe: str, start_ms: int, end_ms: int, count: int
    ) -> tuple[list[tuple], list[tuple]]:
        # Dva dotazy přes primární klíč: nejbližší starší (sestupně) a novější svíčky
        query = """
            SELECT open_time, open, high, low, close, volume
            FROM klines
            WHERE source = ? AND symbol = ? AND timeframe = ? AND open_time {op} ?
            ORDER BY open_time {order} LIMIT ?
        """
        key = (source, symbol, timeframe)
        before = self._conn.execute(query.format(op="<", order="DESC"), (*key, start_ms, count)).fetchall()
        after = self._conn.execute(query.format(op=">", order="ASC"), (*key, end_ms, count)).fetchall()
        return before, after

    async def store(self, source: str, symbol: str, timeframe: str, candles: list[Candle]) -> None:
        """Uloží svíčky do cache (přepíše duplikáty se stejným open_time)."""
        if not candles:
            return
        async with self._lock:
            await asyncio.to_thread(
                self._store_sync, source, symbol, timeframe, candles
            )

    def _store_sync(
        self, source: str, symbol: str, timeframe: str, candles: list[Candle]
    ) -> None:
        self._conn.executemany(
            """
            INSERT OR REPLACE INTO klines
              (source, symbol, timeframe, open_time, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    source,
                    symbol,
                    timeframe,
                    c.open_time,
                    c.open,
                    c.high,
                    c.low,
                    c.close,
                    c.volume,
                )
                for c in candles
            ],
        )
        self._conn.commit()

    async def fetched_ranges(
        self, source: str, symbol: str, timeframe: str
    ) -> list[tuple[int, int]]:
        """Vrátí stažené (kompletní) intervaly seřazené podle začátku."""
        async with self._lock:
            return await asyncio.to_thread(
                self._fetched_ranges_sync, source, symbol, timeframe
            )

    def _fetched_ranges_sync(self, source: str, symbol: str, timeframe: str) -> list[tuple[int, int]]:
        cur = self._conn.execute(
            """
            SELECT start_ms, end_ms FROM fetched_ranges
            WHERE source = ? AND symbol = ? AND timeframe = ?
            ORDER BY start_ms
            """,
            (source, symbol, timeframe),
        )
        return [(row[0], row[1]) for row in cur.fetchall()]

    async def add_fetched_range(
        self, source: str, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> None:
        """Zaznamená stažený interval; překrývající se a navazující intervaly sloučí."""
        async with self._lock:
            await asyncio.to_thread(
                self._add_fetched_range_sync, source, symbol, timeframe, start_ms, end_ms
            )

    def _add_fetched_range_sync(
        self, source: str, symbol: str, timeframe: str, start_ms: int, end_ms: int
    ) -> None:
        # Sloučení v Pythonu: intervaly seřadíme a spojíme ty, které se
        # překrývají nebo na sebe přímo navazují (konec + 1 ms = začátek)
        ranges = sorted(self._fetched_ranges_sync(source, symbol, timeframe) + [(start_ms, end_ms)])
        merged: list[list[int]] = []
        for range_start, range_end in ranges:
            if merged and range_start <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], range_end)
            else:
                merged.append([range_start, range_end])
        # Výměna intervalů klíče v jedné transakci
        with self._conn:
            self._conn.execute(
                "DELETE FROM fetched_ranges WHERE source = ? AND symbol = ? AND timeframe = ?",
                (source, symbol, timeframe),
            )
            self._conn.executemany(
                """
                INSERT INTO fetched_ranges (source, symbol, timeframe, start_ms, end_ms)
                VALUES (?, ?, ?, ?, ?)
                """,
                [(source, symbol, timeframe, a, b) for a, b in merged],
            )

    async def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        """Vrátí uložené nastavení podle klíče."""
        async with self._lock:
            row = await asyncio.to_thread(self._get_setting_sync, key)
        return row[0] if row else default

    def _get_setting_sync(self, key: str):
        cur = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        return cur.fetchone()

    async def get_settings_prefix(self, prefix: str) -> dict[str, str]:
        """Vrátí všechna nastavení, jejichž klíč začíná prefixem (jedním dotazem)."""
        async with self._lock:
            rows = await asyncio.to_thread(self._get_settings_prefix_sync, prefix)
        return dict(rows)

    def _get_settings_prefix_sync(self, prefix: str):
        # substr místo LIKE – prefix může obsahovat znaky _ a %, které LIKE bere jako zástupné
        return self._conn.execute(
            "SELECT key, value FROM settings WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)
        ).fetchall()

    async def set_setting(self, key: str, value: str) -> None:
        """Uloží nastavení (key/value) do SQLite."""
        async with self._lock:
            await asyncio.to_thread(self._set_setting_sync, key, value)

    def _set_setting_sync(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value)
        )
        self._conn.commit()

    # ---------- kreslení ----------

    # Kresby patří k symbolu v rámci uloženého rozložení (jako v TradingView)
    # a jsou vidět na všech timeframech podle své viditelnosti; sloupec
    # timeframe drží jen timeframe, na kterém kresba vznikla, sloupec layout
    # id rozložení ('' = kresby replaye, které patří k session)

    async def load_drawings(self, source: str, symbol: str, layout: str = "") -> list[dict]:
        """Vrátí kresby uložené k symbolu v rozložení layout (všechny timeframy), seřazené podle id."""
        rows = await self._run(self._load_drawings_sync, source, symbol, layout)
        # body kresby jsou uložené jako JSON (čas v sekundách UTC + cena)
        return [
            {
                "id": row[0],
                "kind": row[1],
                "points": json.loads(row[2]),
                "color": row[3],
                "text": row[4],
                # Vzhled kresby (šířka, styl čáry); starší kresby ho nemají
                "options": json.loads(row[5]) if row[5] else {},
            }
            for row in rows
        ]

    def _load_drawings_sync(self, source: str, symbol: str, layout: str):
        cur = self._conn.execute(
            """
            SELECT id, kind, points, color, text, options FROM drawings
            WHERE source = ? AND symbol = ? AND layout = ?
            ORDER BY id
            """,
            (source, symbol, layout),
        )
        return cur.fetchall()

    async def add_drawing(
        self,
        source: str,
        symbol: str,
        timeframe: str,
        kind: str,
        points: list[dict],
        color: Optional[str] = None,
        text: Optional[str] = None,
        options: Optional[dict] = None,
        layout: str = "",
    ) -> int:
        """Uloží jednu kresbu (typ + body + barva + volitelný text a volby); vrátí její id.

        Parametry:
            timeframe: timeframe, na kterém kresba vznikla (zobrazení řídí viditelnost v options).
            layout: id uloženého rozložení kresby ('' = kresba replaye).
        """
        async with self._lock:
            return await asyncio.to_thread(
                self._add_drawing_sync, source, symbol, timeframe, kind, points, color, text, options, layout
            )

    def _add_drawing_sync(
        self,
        source: str,
        symbol: str,
        timeframe: str,
        kind: str,
        points: list[dict],
        color: Optional[str],
        text: Optional[str],
        options: Optional[dict],
        layout: str,
    ) -> int:
        # Volby (šířka, styl čáry, písmo, viditelnost) jako JSON; bez voleb NULL jako u starších kreseb
        cur = self._conn.execute(
            """
            INSERT INTO drawings (source, symbol, timeframe, kind, points, color, text, options, layout)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (source, symbol, timeframe, kind, json.dumps(points), color, text,
             json.dumps(options) if options else None, layout),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    async def update_drawing(
        self,
        source: str,
        symbol: str,
        drawing_id: int,
        points: list[dict],
        text: Optional[str] = None,
        options: Optional[dict] = None,
    ) -> None:
        """Aktualizuje body (a volitelně text) existující kresby symbolu po jejím tažení.

        options: nové volby kresby (velikost stickeru po tažení rohu); None = beze změny.
        """
        # Volby bez změny: COALESCE ponechá uložené (parametr NULL)
        await self._run(
            self._execute_sync,
            """
            UPDATE drawings SET points = ?, text = ?, options = COALESCE(?, options)
            WHERE id = ? AND source = ? AND symbol = ?
            """,
            (json.dumps(points), text, None if options is None else json.dumps(options), drawing_id, source, symbol),
        )

    async def update_drawing_style(
        self,
        source: str,
        symbol: str,
        drawing_id: int,
        color: Optional[str],
        text: Optional[str],
        options: dict,
    ) -> None:
        """Uloží nastavení kresby z dialogu Settings (barva, text, styl čáry, písmo, viditelnost)."""
        await self._run(
            self._execute_sync,
            """
            UPDATE drawings SET color = ?, text = ?, options = ?
            WHERE id = ? AND source = ? AND symbol = ?
            """,
            (color, text, json.dumps(options), drawing_id, source, symbol),
        )

    async def delete_drawing(self, source: str, symbol: str, drawing_id: int) -> None:
        """Smaže jednu kresbu symbolu podle id (pravý klik, Del, koš)."""
        await self._run(
            self._execute_sync,
            "DELETE FROM drawings WHERE id = ? AND source = ? AND symbol = ?",
            (drawing_id, source, symbol),
        )

    def _copy_layout_drawings_sync(self, source_layout: str, target_layout: str) -> None:
        # Kopie všech kreseb rozložení (nová id) – v jedné transakci s voláním
        self._conn.execute(
            """
            INSERT INTO drawings (source, symbol, timeframe, kind, points, color, text, options, layout)
            SELECT source, symbol, timeframe, kind, points, color, text, options, ? FROM drawings
            WHERE layout = ?
            """,
            (target_layout, source_layout),
        )

    async def copy_layout_drawings(self, source_layout: str, target_layout: str) -> None:
        """Nahradí kresby rozložení target_layout kopiemi kreseb rozložení source_layout
        (Make a copy, kopie do existujícího rozložení)."""

        def copy_sync() -> None:
            with self._conn:
                self._delete_layout_drawings_sync(target_layout)
                self._copy_layout_drawings_sync(source_layout, target_layout)

        await self._run(copy_sync)

    def _delete_layout_drawings_sync(self, layout: str) -> None:
        self._conn.execute("DELETE FROM drawings WHERE layout = ?", (layout,))

    async def delete_layout_drawings(self, layout: str) -> None:
        """Smaže všechny kresby smazaného rozložení."""

        def delete_sync() -> None:
            with self._conn:
                self._delete_layout_drawings_sync(layout)

        await self._run(delete_sync)

    async def adopt_legacy_drawings(self, active_layout: str, other_layouts: list[str]) -> None:
        """Přiřadí kresby z doby před oddělením rozložení (layout '') rozložením.

        Původní kresby (a s nimi alerty na ně) dostane aktivní rozložení,
        ostatní rozložení jejich kopie – každé rozložení tak ukazuje totéž co
        dřív a dál se mění samostatně. Kresby replaye (zdroj replay-…) patří
        k session a zůstanou beze změny.
        """

        def adopt_sync() -> None:
            with self._conn:
                cur = self._conn.execute(
                    "UPDATE drawings SET layout = ? WHERE layout = '' AND source NOT LIKE ?",
                    (active_layout, REPLAY_SOURCE_PREFIX + "%"),
                )
                # Bez starých kreseb se nic nekopíruje (kopie by zdvojila kresby rozložení)
                if cur.rowcount:
                    for layout in other_layouts:
                        self._copy_layout_drawings_sync(active_layout, layout)

        await self._run(adopt_sync)

    async def get_drawing(self, drawing_id: int) -> Optional[dict]:
        """Vrátí kresbu podle id {"id", "source", "symbol", "timeframe", "kind", "points"}, nebo None."""
        row = await self._run(
            lambda: self._conn.execute(
                "SELECT id, source, symbol, timeframe, kind, points FROM drawings WHERE id = ?", (drawing_id,)
            ).fetchone()
        )
        if not row:
            return None
        return {
            "id": row[0],
            "source": row[1],
            "symbol": row[2],
            "timeframe": row[3],
            "kind": row[4],
            "points": json.loads(row[5]),
        }

    # ---------- COT report ----------

    async def load_cot(self, market: str) -> Optional[tuple[int, list[dict]]]:
        """Uložené řádky COT reportu trhu: (čas stažení v ms, řádky API), nebo None."""

        def load() -> Optional[tuple[int, list[dict]]]:
            # Čtení i rozbor JSON ve vlákně (řádky celé historie trhu mají stovky kB)
            row = self._conn.execute("SELECT fetched_at, rows FROM cot_reports WHERE market = ?", (market,)).fetchone()
            if row is None:
                return None
            try:
                return int(row[0]), json.loads(row[1])
            except ValueError:
                # Poškozený záznam = jako by nebyl (stáhne se znovu)
                return None

        return await self._run(load)

    async def save_cot(self, market: str, fetched_at: int, rows: list[dict]) -> None:
        """Uloží řádky COT reportu trhu (nahradí předchozí) a čas stažení."""

        def save() -> None:
            with self._conn:
                self._conn.execute(
                    "INSERT OR REPLACE INTO cot_reports (market, fetched_at, rows) VALUES (?, ?, ?)",
                    (market, fetched_at, json.dumps(rows, separators=(",", ":"))),
                )

        await self._run(save)

    # ---------- úprava cen o dividendy ----------

    async def load_dividend_steps(self, source: str, symbol: str) -> Optional[tuple[int, list[tuple[str, float]]]]:
        """Uložené kroky úpravy o dividendy: (čas stažení v ms, [(ex-datum, faktor)]), nebo None."""
        row = await self._run(
            lambda: self._conn.execute(
                "SELECT fetched_at, steps FROM dividend_steps WHERE source = ? AND symbol = ?", (source, symbol)
            ).fetchone()
        )
        if row is None:
            return None
        return int(row[0]), [(str(day), float(factor)) for day, factor in json.loads(row[1])]

    async def save_dividend_steps(
        self, source: str, symbol: str, fetched_at: int, steps: list[tuple[str, float]]
    ) -> None:
        """Uloží kroky úpravy o dividendy (nahradí předchozí) a čas stažení."""
        await self._run(
            self._execute_sync,
            "INSERT OR REPLACE INTO dividend_steps (source, symbol, fetched_at, steps) VALUES (?, ?, ?, ?)",
            (source, symbol, fetched_at, json.dumps(steps)),
        )

    # ---------- watchlisty (pojmenované seznamy symbolů) ----------

    async def _run(self, func, *args):
        # Synchronní operace nad databází ve vlákně, pod zámkem
        async with self._lock:
            return await asyncio.to_thread(func, *args)

    async def watchlists(self) -> list[dict]:
        """Vrátí seznamy symbolů [{"id", "name", "count", "free_position"}] v pořadí vytvoření.

        free_position = pořadí skupiny symbolů bez sekce mezi sekcemi.
        """
        rows = await self._run(self._watchlists_sync)
        return [{"id": row[0], "name": row[1], "count": row[2], "free_position": row[3]} for row in rows]

    def _watchlists_sync(self):
        # Počet symbolů každého seznamu jedním dotazem (LEFT JOIN – i prázdné seznamy)
        return self._conn.execute(
            """
            SELECT w.id, w.name, COUNT(i.id), w.free_position
            FROM watchlists w LEFT JOIN watchlist_items i ON i.list_id = w.id
            GROUP BY w.id ORDER BY w.id
            """
        ).fetchall()

    async def watchlist_create(self, name: str, copy_from: Optional[int] = None) -> int:
        """Vytvoří seznam; s copy_from do něj zkopíruje symboly jiného seznamu. Vrátí id."""
        return await self._run(self._watchlist_create_sync, name, copy_from)

    def _watchlist_create_sync(self, name: str, copy_from: Optional[int]) -> int:
        cur = self._conn.execute("INSERT INTO watchlists (name) VALUES (?)", (name,))
        list_id = int(cur.lastrowid)
        if copy_from is not None:
            self._conn.execute(
                "UPDATE watchlists SET free_position = (SELECT free_position FROM watchlists WHERE id = ?) WHERE id = ?",
                (copy_from, list_id),
            )
            # Kopie převezme sekce (nová id) a symboly i s jejich sekcí a pořadím
            section_map = {}
            for section_id, section_name, position, collapsed in self._conn.execute(
                "SELECT id, name, position, collapsed FROM watchlist_sections WHERE list_id = ?",
                (copy_from,),
            ).fetchall():
                section_map[section_id] = self._conn.execute(
                    "INSERT INTO watchlist_sections (list_id, name, position, collapsed) VALUES (?, ?, ?, ?)",
                    (list_id, section_name, position, collapsed),
                ).lastrowid
            self._conn.executemany(
                "INSERT INTO watchlist_items (list_id, source, symbol, section_id, position) VALUES (?, ?, ?, ?, ?)",
                [
                    (list_id, source, symbol, section_map.get(section_id), position)
                    for source, symbol, section_id, position in self._conn.execute(
                        "SELECT source, symbol, section_id, position FROM watchlist_items WHERE list_id = ?",
                        (copy_from,),
                    ).fetchall()
                ],
            )
        self._conn.commit()
        return list_id

    async def watchlist_rename(self, list_id: int, name: str) -> None:
        """Přejmenuje seznam."""
        await self._run(self._execute_sync, "UPDATE watchlists SET name = ? WHERE id = ?", (name, list_id))

    async def watchlist_clear(self, list_id: int) -> None:
        """Odebere ze seznamu všechny symboly i sekce."""
        await self._run(self._watchlist_delete_sync, list_id, False)

    async def watchlist_delete(self, list_id: int) -> None:
        """Smaže seznam i s jeho symboly a sekcemi."""
        await self._run(self._watchlist_delete_sync, list_id, True)

    def _watchlist_delete_sync(self, list_id: int, delete_list: bool) -> None:
        # Obsah seznamu (symboly a sekce), s delete_list i seznam samotný
        self._conn.execute("DELETE FROM watchlist_items WHERE list_id = ?", (list_id,))
        self._conn.execute("DELETE FROM watchlist_sections WHERE list_id = ?", (list_id,))
        if delete_list:
            self._conn.execute("DELETE FROM watchlists WHERE id = ?", (list_id,))
        self._conn.commit()

    def _execute_sync(self, sql: str, params: tuple) -> None:
        # Jeden zápisový příkaz s potvrzením
        self._conn.execute(sql, params)
        self._conn.commit()

    async def watchlist_list(self, list_id: int) -> list[dict]:
        """Vrátí symboly seznamu [{"source", "symbol", "section_id", "flag"}] ve vlastním pořadí.

        flag = barva vlaječky symbolu, None = bez vlaječky.
        """
        rows = await self._run(self._watchlist_list_sync, list_id)
        return [{"source": row[0], "symbol": row[1], "section_id": row[2], "flag": row[3]} for row in rows]

    def _watchlist_list_sync(self, list_id: int):
        # Vlaječka je společná pro všechny seznamy – připojí se podle zdroje a symbolu
        return self._conn.execute(
            "SELECT i.source, i.symbol, i.section_id, f.color FROM watchlist_items i "
            "LEFT JOIN symbol_flags f ON f.source = i.source AND f.symbol = i.symbol "
            "WHERE i.list_id = ? ORDER BY i.position, i.id",
            (list_id,),
        ).fetchall()

    async def watchlist_add(self, list_id: int, source: str, symbol: str, section_id: Optional[int] = None) -> None:
        """Přidá symbol na konec sekce (None = bez sekce); duplicita v seznamu se ignoruje."""
        # Pořadí za všemi symboly seznamu – v rámci sekce tedy na konec
        await self._run(
            self._execute_sync,
            "INSERT OR IGNORE INTO watchlist_items (list_id, source, symbol, section_id, position) "
            "SELECT ?, ?, ?, ?, COALESCE(MAX(position), 0) + 1 FROM watchlist_items WHERE list_id = ?",
            (list_id, source, symbol, section_id, list_id),
        )

    async def watchlist_remove(self, list_id: int, source: str, symbol: str) -> None:
        """Odebere symbol ze seznamu."""
        await self._run(
            self._execute_sync,
            "DELETE FROM watchlist_items WHERE list_id = ? AND source = ? AND symbol = ?",
            (list_id, source, symbol),
        )

    async def symbol_flag_set(self, source: str, symbol: str, color: Optional[str]) -> None:
        """Nastaví vlaječku symbolu (ve všech seznamech); color None vlaječku odebere."""
        if color is None:
            await self._run(
                self._execute_sync, "DELETE FROM symbol_flags WHERE source = ? AND symbol = ?", (source, symbol)
            )
        else:
            await self._run(
                self._execute_sync,
                "INSERT OR REPLACE INTO symbol_flags (source, symbol, color) VALUES (?, ?, ?)",
                (source, symbol, color),
            )

    # ---------- sekce seznamů symbolů ----------

    async def watchlist_sections(self, list_id: int) -> list[dict]:
        """Vrátí sekce seznamu [{"id", "name", "position", "collapsed"}] v pořadí zobrazení."""
        rows = await self._run(
            lambda: self._conn.execute(
                "SELECT id, name, position, collapsed FROM watchlist_sections WHERE list_id = ? ORDER BY position, id",
                (list_id,),
            ).fetchall()
        )
        return [{"id": row[0], "name": row[1], "position": row[2], "collapsed": bool(row[3])} for row in rows]

    async def watchlist_section_create(self, list_id: int, name: str) -> int:
        """Vytvoří sekci na konci seznamu a vrátí její id."""
        return await self._run(self._watchlist_section_create_sync, list_id, name)

    def _watchlist_section_create_sync(self, list_id: int, name: str) -> int:
        cur = self._conn.execute(
            "INSERT INTO watchlist_sections (list_id, name, position) "
            "SELECT ?, ?, COALESCE(MAX(position), 0) + 1 FROM watchlist_sections WHERE list_id = ?",
            (list_id, name, list_id),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    async def watchlist_section_rename(self, section_id: int, name: str) -> None:
        """Přejmenuje sekci."""
        await self._run(self._execute_sync, "UPDATE watchlist_sections SET name = ? WHERE id = ?", (name, section_id))

    async def watchlist_section_collapse(self, section_id: int, collapsed: bool) -> None:
        """Uloží sbalení / rozbalení sekce."""
        await self._run(
            self._execute_sync, "UPDATE watchlist_sections SET collapsed = ? WHERE id = ?", (int(collapsed), section_id)
        )

    async def watchlist_save_layout(
        self, list_id: int, groups: list[tuple[Optional[int], list[str]]], delete_section: Optional[int] = None
    ) -> None:
        """Uloží pořadí sekcí a symbolů a příslušnost symbolů k sekcím (po přesunu myší).

        Parametry:
            list_id: seznam symbolů.
            groups: skupiny [(id sekce nebo None = bez sekce, [klíče "zdroj:SYMBOL"])]
                v pořadí zobrazení (tickview.logic.watchlists.build_groups).
            delete_section: sekce, která se zároveň smaže (její symboly už jsou
                v groups přeřazené jinam).
        """
        await self._run(self._watchlist_save_layout_sync, list_id, groups, delete_section)

    def _watchlist_save_layout_sync(self, list_id, groups, delete_section) -> None:
        # Pořadí skupin (sekcí i skupiny bez sekce) a symbolů = index v rámci
        # celého seznamu; vše v jedné transakci
        positions = {section_id: position for position, (section_id, _keys) in enumerate(groups)}
        self._conn.execute("UPDATE watchlists SET free_position = ? WHERE id = ?", (positions.pop(None, 0), list_id))
        self._conn.executemany(
            "UPDATE watchlist_sections SET position = ? WHERE id = ?",
            [(position, section_id) for section_id, position in positions.items()],
        )
        items = []
        for section_id, keys in groups:
            for key in keys:
                source, _, symbol = key.partition(":")
                items.append((section_id, len(items), list_id, source, symbol))
        self._conn.executemany(
            "UPDATE watchlist_items SET section_id = ?, position = ? WHERE list_id = ? AND source = ? AND symbol = ?",
            items,
        )
        if delete_section is not None:
            self._conn.execute("DELETE FROM watchlist_sections WHERE id = ?", (delete_section,))
        self._conn.commit()

    # ---------- alerty ----------

    # Sloupce tabulky alerts v pořadí, v jakém je čte _alert_from_row
    _ALERT_COLUMNS = "id, source, symbol, timeframe, spec, active, status, created_at, last_fired_at, fire_count"

    @staticmethod
    def _alert_from_row(row) -> dict:
        # Řádek tabulky alerts → slovník alertu (definice ze sloupce spec + stav)
        alert = json.loads(row[4])
        alert.update(
            {
                "id": row[0],
                "source": row[1],
                "symbol": row[2],
                "timeframe": row[3],
                "active": bool(row[5]),
                "status": row[6],
                "created_at": row[7],
                "last_fired_at": row[8],
                "fire_count": row[9],
            }
        )
        return alert

    async def alerts(self, active_only: bool = False) -> list[dict]:
        """Vrátí alerty (nejnovější první); active_only = jen aktivní (pro vyhodnocení)."""
        where = "WHERE active = 1" if active_only else ""
        rows = await self._run(
            lambda: self._conn.execute(f"SELECT {self._ALERT_COLUMNS} FROM alerts {where} ORDER BY id DESC").fetchall()
        )
        return [self._alert_from_row(row) for row in rows]

    async def get_alert(self, alert_id: int) -> Optional[dict]:
        """Vrátí alert podle id, nebo None."""
        row = await self._run(
            lambda: self._conn.execute(f"SELECT {self._ALERT_COLUMNS} FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        )
        return self._alert_from_row(row) if row else None

    async def save_alert(self, spec: dict, alert_id: Optional[int] = None, now_ms: Optional[int] = None) -> int:
        """Uloží definici alertu (normalize_alert); nový alert i upravený se (znovu) aktivuje.

        Parametry:
            spec: definice alertu včetně source, symbol a timeframe.
            alert_id: id upravovaného alertu (None = nový).
            now_ms: čas vytvoření (výchozí aktuální čas).
        """
        definition = {key: value for key, value in spec.items() if key not in ("source", "symbol", "timeframe")}
        payload = json.dumps(definition)
        created_at = now_ms if now_ms is not None else utc_now_ms()

        def save_sync() -> int:
            if alert_id is None:
                cur = self._conn.execute(
                    "INSERT INTO alerts (source, symbol, timeframe, spec, created_at) VALUES (?, ?, ?, ?, ?)",
                    (spec["source"], spec["symbol"], spec["timeframe"], payload, created_at),
                )
                new_id = int(cur.lastrowid)
            else:
                # Úprava alert znovu zapne (jako v TradingView po uložení změn)
                self._conn.execute(
                    "UPDATE alerts SET source = ?, symbol = ?, timeframe = ?, spec = ?, active = 1, status = 'active' "
                    "WHERE id = ?",
                    (spec["source"], spec["symbol"], spec["timeframe"], payload, alert_id),
                )
                new_id = alert_id
            self._conn.commit()
            return new_id

        return await self._run(save_sync)

    async def set_alert_state(
        self,
        alert_id: int,
        active: bool,
        status: str,
        fired_at: Optional[int] = None,
    ) -> None:
        """Změní stav alertu; s fired_at zaznamená i spuštění (čas a počet)."""
        if fired_at is None:
            sql = "UPDATE alerts SET active = ?, status = ? WHERE id = ?"
            params: tuple = (int(active), status, alert_id)
        else:
            sql = "UPDATE alerts SET active = ?, status = ?, last_fired_at = ?, fire_count = fire_count + 1 WHERE id = ?"
            params = (int(active), status, fired_at, alert_id)
        await self._run(self._execute_sync, sql, params)

    async def delete_alert(self, alert_id: int) -> None:
        """Smaže alert (záznamy v logu zůstanou)."""
        await self._run(self._execute_sync, "DELETE FROM alerts WHERE id = ?", (alert_id,))

    async def bulk_alerts(self, action: str) -> int:
        """Hromadná akce nad alerty jedním příkazem; vrátí počet dotčených alertů.

        Parametry:
            action: restart_inactive (spustí neaktivní), stop_all (pozastaví
                aktivní), remove_inactive (smaže neaktivní) nebo remove_all.
        """
        statements = {
            "restart_inactive": "UPDATE alerts SET active = 1, status = 'active' WHERE active = 0",
            "stop_all": "UPDATE alerts SET active = 0, status = 'paused' WHERE active = 1",
            "remove_inactive": "DELETE FROM alerts WHERE active = 0",
            "remove_all": "DELETE FROM alerts",
        }
        if action not in statements:
            raise ValueError(tr("Neznámá hromadná akce alertů: {action}").format(action=action))

        def bulk_sync() -> int:
            count = self._conn.execute(statements[action]).rowcount
            self._conn.commit()
            return count

        return await self._run(bulk_sync)

    async def add_alert_log(self, entry: dict) -> None:
        """Zapíše spuštění alertu do logu.

        Parametry:
            entry: {"alert_id", "fired_at", "source", "symbol", "timeframe",
                "price", "message", "delivery"} – delivery je seznam výsledků
                odeslání notifikací (uloží se jako JSON).
        """
        await self._run(
            self._execute_sync,
            "INSERT INTO alert_log (alert_id, fired_at, source, symbol, timeframe, price, message, delivery) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry["alert_id"],
                entry["fired_at"],
                entry["source"],
                entry["symbol"],
                entry["timeframe"],
                entry["price"],
                entry["message"],
                json.dumps(entry.get("delivery") or []),
            ),
        )

    async def alert_log(self, limit: int = 200) -> list[dict]:
        """Vrátí posledních limit spuštění alertů (nejnovější první).

        Záznam nese id (pro označení přečtení) a seen (uživatel ho v logu
        rozklikl).
        """
        rows = await self._run(
            lambda: self._conn.execute(
                "SELECT alert_id, fired_at, source, symbol, timeframe, price, message, delivery, id, seen "
                "FROM alert_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        )
        return [
            {
                "alert_id": row[0],
                "fired_at": row[1],
                "source": row[2],
                "symbol": row[3],
                "timeframe": row[4],
                "price": row[5],
                "message": row[6],
                "delivery": json.loads(row[7] or "[]"),
                "id": row[8],
                "seen": bool(row[9]),
            }
            for row in rows
        ]

    async def unseen_alert_log_count(self, limit: int = 200) -> int:
        """Počet nepřečtených záznamů mezi posledními limit spuštěními
        (stejné okno jako alert_log(), aby počet odpovídal zobrazenému logu).
        """
        # Vnitřní dotaz vybere posledních limit záznamů, vnější spočítá nepřečtené
        row = await self._run(
            lambda: self._conn.execute(
                "SELECT COUNT(*) FROM (SELECT seen FROM alert_log ORDER BY id DESC LIMIT ?) WHERE seen = 0",
                (limit,),
            ).fetchone()
        )
        return row[0]

    async def mark_alert_log_seen(self, entry_id: int) -> None:
        """Označí záznam logu jako přečtený (klik na řádek v logu).

        Parametry:
            entry_id: id záznamu z alert_log().
        """
        await self._run(self._execute_sync, "UPDATE alert_log SET seen = 1 WHERE id = ?", (entry_id,))

    async def clear_alert_log(self) -> None:
        """Vymaže log spuštěných alertů."""
        await self._run(self._execute_sync, "DELETE FROM alert_log", ())


    # ---------- session replaye ----------

    # Sloupce tabulky replay_sessions v pořadí, v jakém je čte _replay_from_row
    _REPLAY_COLUMNS = (
        "id, name, source, symbol, base_tf, start_ms, cursor_ms, settings, commands, annotations, summary, "
        "created_at, updated_at, indicators, trading_session"
    )

    @staticmethod
    def _replay_from_row(row) -> dict:
        # Řádek replay_sessions → slovník session (JSON sloupce rozbalené;
        # poškozený JSON = prázdná hodnota, session se dá aspoň smazat)
        def parse(raw: str, default):
            try:
                value = json.loads(raw)
            except (TypeError, ValueError):
                return default
            return value if isinstance(value, type(default)) else default

        return {
            "id": row[0],
            "name": row[1],
            "source": row[2],
            "symbol": row[3],
            "base_tf": row[4],
            "start_ms": row[5],
            "cursor_ms": row[6],
            "settings": parse(row[7], {}),
            "commands": parse(row[8], []),
            "annotations": parse(row[9], {}),
            "summary": parse(row[10], {}),
            "created_at": row[11],
            "updated_at": row[12],
            "indicators": parse(row[13], {}),
            "trading_session": row[14],
        }

    async def replay_sessions(self) -> list[dict]:
        """Vrátí session replaye (naposledy použitá první)."""
        rows = await self._run(
            lambda: self._conn.execute(
                f"SELECT {self._REPLAY_COLUMNS} FROM replay_sessions ORDER BY updated_at DESC, id DESC"
            ).fetchall()
        )
        return [self._replay_from_row(row) for row in rows]

    async def get_replay_session(self, session_id: int) -> Optional[dict]:
        """Vrátí session replaye podle id, nebo None."""
        row = await self._run(
            lambda: self._conn.execute(
                f"SELECT {self._REPLAY_COLUMNS} FROM replay_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        )
        return self._replay_from_row(row) if row else None

    async def create_replay_session(
        self, name: str, source: str, symbol: str, base_tf: str, start_ms: int, settings: dict,
        trading_session: str = "rth",
    ) -> int:
        """Založí session replaye s kurzorem na začátku; vrátí její id.

        trading_session = obchodní seance (jedna ze sessions.SESSIONS), se kterou se replay počítá.
        """
        now_ms = utc_now_ms()

        def create_sync() -> int:
            cur = self._conn.execute(
                "INSERT INTO replay_sessions (name, source, symbol, base_tf, start_ms, cursor_ms, settings, "
                "trading_session, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (name, source, symbol, base_tf, start_ms, start_ms, json.dumps(settings), trading_session,
                 now_ms, now_ms),
            )
            self._conn.commit()
            return int(cur.lastrowid)

        return await self._run(create_sync)

    async def update_replay_session(self, session_id: int, **fields) -> None:
        """Uloží změněné části session (name, cursor_ms, settings, commands, annotations, summary, indicators).

        JSON sloupce se serializují; čas poslední změny se aktualizuje vždy.
        """
        json_columns = ("settings", "commands", "annotations", "summary", "indicators")
        columns = [key for key in ("name", "cursor_ms", *json_columns) if key in fields]
        values = [json.dumps(fields[key]) if key in json_columns else fields[key] for key in columns]
        # Názvy sloupců pocházejí z pevného výčtu výše (žádný vstup uživatele v SQL)
        assignments = ", ".join(f"{key} = ?" for key in [*columns, "updated_at"])
        await self._run(
            self._execute_sync,
            f"UPDATE replay_sessions SET {assignments} WHERE id = ?",
            (*values, utc_now_ms(), session_id),
        )

    async def delete_replay_session(self, session_id: int) -> None:
        """Smaže session replaye i kresby, které k ní patří (zdroj kreseb "replay-<id>")."""

        def delete_sync() -> None:
            with self._conn:
                self._conn.execute("DELETE FROM replay_sessions WHERE id = ?", (session_id,))
                self._conn.execute("DELETE FROM drawings WHERE source = ?", (replay_drawing_source(session_id),))

        await self._run(delete_sync)


def uncovered_ranges(
    start_ms: int, end_ms: int, ranges: list[tuple[int, int]], step_ms: int
) -> list[tuple[int, int]]:
    """Vrátí části intervalu [start_ms, end_ms], které nepokrývají stažené intervaly.

    Mezeru na levém okraji kratší než jeden bar vynecháme: začátek požadavku
    obvykle neleží přesně na otevření svíčky a stahovali bychom prázdný proužek
    při každém načtení (nanejvýš jedna svíčka na okraji se doplní při posunu doleva).

    Parametry:
        start_ms, end_ms: požadovaný interval (UTC ms, včetně).
        ranges: stažené intervaly seřazené podle začátku.
        step_ms: délka baru timeframu v ms.
    """
    gaps: list[tuple[int, int]] = []
    cursor = start_ms
    for range_start, range_end in ranges:
        if range_end < cursor:
            continue
        if range_start > end_ms:
            break
        if range_start > cursor:
            gaps.append((cursor, range_start - 1))
        cursor = max(cursor, range_end + 1)
    if cursor <= end_ms:
        gaps.append((cursor, end_ms))
    if gaps and gaps[0][0] == start_ms and gaps[0][1] - gaps[0][0] + 1 < step_ms and gaps[0][1] < end_ms:
        gaps.pop(0)
    return gaps


async def fetch_history(
    provider: DataProvider,
    cache: KlineCache,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    *,
    cache_only: bool = False,
) -> list[Candle]:
    """Vrátí svíčky pro zobrazení; ze sítě stáhne jen úseky chybějící v cache.

    Chybějící úseky = části požadovaného intervalu mimo už stažené intervaly
    (tabulka fetched_ranges), takže se doplní i díry uprostřed cache (výpadek
    streamu, starší verze aplikace). Do cache ukládáme jen uzavřené svíčky –
    rozpracovaná (poslední) svíčka by v ní jinak zůstala v neúplné podobě.
    Za stažený se interval zaznamená jen tehdy, když zdroj něco vrátil
    (prázdná odpověď může být i chyba zdroje, např. yfinance chyby polyká;
    u zdroje s empty_history_final platí i prázdná odpověď o starším úseku),
    a bez úseku před současností, ve kterém zpožděný zdroj ještě nemusí mít
    všechna data (provider.data_delay_ms).

    Instrumenty bez objemu (IBKR forex, kovy, CFD) dostanou objem z cTrader;
    jeho bary se stahují souběžně se svíčkami (jiný zdroj, jiný omezovač dotazů).

    Parametry:
        provider, cache, symbol, timeframe: co a odkud se načítá.
        start_ms, end_ms: interval otevření svíček (UTC ms, včetně).
        cache_only: True = jen z cache, bez sítě (okamžitý náhled grafu
            před stažením nejnovějších svíček).
    """
    if isinstance(provider, AllHoursProvider):
        # Seance 24 hours: burzy a noc mají v cache každá svou řadu, sloučí se až tady
        return await provider.merged_history(
            lambda part, *span: fetch_history(part, cache, *span, cache_only=cache_only),
            symbol, timeframe, start_ms, end_ms,
        )
    source = volume_source(provider, symbol, timeframe)
    # Úloha objemu chyby nevyhazuje (vrací prázdný seznam) – když se svíčky
    # nenačtou, může doběhnout na pozadí bez čekání
    volume_task = (
        asyncio.create_task(volume_bars(source, cache, symbol, timeframe, start_ms, end_ms, cache_only))
        if source is not None
        else None
    )
    result = await _history_candles(provider, cache, symbol, timeframe, start_ms, end_ms, cache_only)
    # Bez svíček se na objem nečeká
    if volume_task is None or not result:
        return result
    return merge_volume(result, await volume_task, timeframe)


async def _history_candles(
    provider: DataProvider,
    cache: KlineCache,
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    cache_only: bool,
) -> list[Candle]:
    """Svíčky intervalu z cache doplněné o chybějící úseky ze sítě (bez objemu z jiného zdroje).

    Parametry jako fetch_history.
    """
    step_ms = TIMEFRAME_MS[timeframe]
    now_ms = utc_now_ms()
    # Rozpracované svíčky ze sítě – jen do výsledku, ne do cache
    open_candles: list[Candle] = []
    # Režim jen z cache chybějící úseky nestahuje. Zámek: graf přepnutý na řadu, kterou
    # právě stahuje někdo jiný (přednačítání, druhý graf), se zdroje neptá na totéž znovu
    if not cache_only:
        async with cache.download_lock(provider.id, symbol, timeframe):
            ranges = await cache.fetched_ranges(provider.id, symbol, timeframe)
            # Jak staré svíčky už zdroj určitě zapsal
            settle_ms = step_ms + provider.data_delay_ms
            for missing_start, missing_end in uncovered_ranges(start_ms, end_ms, ranges, step_ms):
                candles = await provider.history(symbol, timeframe, missing_start, missing_end)
                closed = [c for c in candles if is_closed(c, step_ms, now_ms)]
                open_candles += [c for c in candles if not is_closed(c, step_ms, now_ms)]
                await cache.store(provider.id, symbol, timeframe, closed)
                # Prázdná odpověď platí jen u zdroje, který chyby vyhazuje, a u části starší
                # než den (díra přes víkend) – poslední svíčky může zapsat se zpožděním
                verified_end = min(missing_end, now_ms - (settle_ms if candles else max(settle_ms, DAY_MS)))
                if (candles or provider.empty_history_final) and verified_end >= missing_start:
                    await cache.add_fetched_range(provider.id, symbol, timeframe, missing_start, verified_end)
    result = await cache.load(provider.id, symbol, timeframe, start_ms, end_ms)
    if open_candles:
        # Rozpracované svíčky z požadovaného intervalu doplníme do výsledku
        # (přepíší případný starší záznam z cache)
        result = merge_candles(result, [c for c in open_candles if start_ms <= c.open_time <= end_ms])
    # Chybné knoty (střed bid/ask, chybné obchody) se zastřihují až při čtení – cache
    # drží surová data; okolí z cache i za okraji úseku, aby filtr měl s čím
    # srovnávat i u krátkých úseků a na začátku týdne
    if provider.has_price_spikes(symbol) and result:
        before, after = await cache.neighbors(
            provider.id, symbol, timeframe, result[0].open_time, result[-1].open_time, SPIKE_NEIGHBORS
        )
        clip_spikes(before + result + after)
    return result


# Nejdelší čekání na objem ze zdroje objemu – pomalý cTrader nesmí zdržet graf
VOLUME_TIMEOUT_S = 10.0
def volume_source(provider: DataProvider, symbol: str, timeframe: str) -> Optional[DataProvider]:
    """Zapnutý zdroj objemu (cTrader) pro instrument bez objemu, jinak None.

    Registr zdrojů se importuje až zde: jeho import sestaví všechny zdroje
    (čte config.yaml) a samotné čtení cache ho nepotřebuje.
    """
    if timeframe not in VOLUME_TIMEFRAMES or not provider.lacks_volume(symbol):
        return None
    from tickview.providers import PROVIDERS

    return next((source for source in PROVIDERS if source.id == "ctrader"), None)


async def volume_bars(
    source: DataProvider,
    cache: "KlineCache",
    symbol: str,
    timeframe: str,
    start_ms: int,
    end_ms: int,
    cache_only: bool,
) -> list[Candle]:
    """Bary zdroje objemu pro svíčky intervalu (pro merge_volume).

    Při chybě, neznámém instrumentu nebo vypršení VOLUME_TIMEOUT_S vrací
    prázdný seznam (svíčky zůstanou bez objemu).

    Parametry:
        source: zdroj objemu (volume_source).
        symbol, timeframe: instrument grafu (bez vlastního objemu).
        start_ms, end_ms: interval otevření svíček grafu (UTC ms, včetně).
        cache_only: True = bary jen z cache a jen už zjištěný symbol zdroje
            (náhled grafu nečeká na seznam symbolů cTrader).
    """

    async def load_bars() -> list[Candle]:
        name = source.cached_volume_symbol(symbol) if cache_only else await source.volume_symbol(symbol)
        if name is None:
            return []
        # Interval barů podle požadovaného intervalu (svíčky ještě nejsou známé)
        start, end = volume_fetch_span(start_ms, end_ms, timeframe)
        return await fetch_history(
            source, cache, name, VOLUME_TIMEFRAMES[timeframe], start, end, cache_only=cache_only
        )

    try:
        return await asyncio.wait_for(load_bars(), VOLUME_TIMEOUT_S)
    except Exception as exc:
        # Výpadek cTrader nesmí zablokovat graf – svíčky zůstanou bez objemu
        log.warning("Objem z %s pro %s %s: %s", source.id, symbol, timeframe, exc)
        return []


# Mezera mezi začátkem okna a první svíčkou, od které se historie bere jako
# začínající později (mladý symbol); kratší mezera je jen víkend nebo svátek
HISTORY_START_GAP_MS = 4 * 86_400_000


async def fetch_recent(
    provider: DataProvider,
    cache: KlineCache,
    symbol: str,
    timeframe: str,
    end_ms: int,
    *,
    min_count: int,
    window_bars: int,
    attempts: int = 4,
    transform: Optional[Callable[[list[Candle]], list[Candle]]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    cache_only: bool = False,
) -> list[Candle]:
    """Aspoň min_count posledních svíček končících v end_ms (graf, scanner).

    Začne oknem window_bars svíček; dokud jich je méně než min_count, stáhne
    i úsek před ním a okno zdvojnásobí (nejvýš attempts oken) – noc, víkend
    nebo filtr seance jinak vrátí málo. Stažený úsek se znovu nestahuje.
    Přestane i tehdy, když data začínají později než okno (mladý symbol) nebo
    když should_stop vrátí True.

    Parametry:
        provider, cache, symbol, timeframe: co a odkud se stahuje.
        end_ms: konec intervalu (ms UTC, včetně).
        min_count: kolik svíček (po transform) stačí.
        window_bars: délka prvního okna ve svíčkách.
        attempts: nejvyšší počet oken.
        transform: úprava úseku (např. filtr hlavní seance), None = beze změny.
        should_stop: přerušení (např. mezitím začalo jiné načtení grafu).
        cache_only: True = jen z cache, bez sítě (náhled grafu).
    """
    span_ms = window_bars * TIMEFRAME_MS[timeframe]
    candles: list[Candle] = []
    for _ in range(attempts):
        start_ms = end_ms - span_ms
        chunk = await fetch_history(provider, cache, symbol, timeframe, start_ms, end_ms, cache_only=cache_only)
        filtered = transform(chunk) if transform else chunk
        # Starší úsek jde před dosud stažené svíčky (úseky se nepřekrývají)
        candles = filtered + candles
        if len(candles) >= min_count or (should_stop and should_stop()):
            break
        # Úsek bez odfiltrovaných svíček začínající dlouho po začátku okna =
        # data dřív nezačínají; další (prázdné, necachované) dotazy by byly zbytečné
        if chunk and len(filtered) == len(chunk) and chunk[0].open_time - start_ms > HISTORY_START_GAP_MS:
            break
        # Další pokus končí těsně před začátkem staženého úseku (interval je
        # včetně obou mezí, svíčka by se zdvojila)
        end_ms = start_ms - 1
        span_ms *= 2
    return candles


async def cached_daily(provider: DataProvider, cache: KlineCache, symbol: str) -> list[Candle]:
    """Denní svíčky z posledního souvisle staženého úseku cache, bez sítě (podklad delších timeframů).

    Svíčky mimo něj se vynechají – týden s chybějícími dny by měl chybné ceny.

    Parametry:
        provider, cache, symbol: co a odkud se čte.
    """
    ranges = await cache.fetched_ranges(provider.id, symbol, "1D")
    if not ranges:
        return []
    return await fetch_history(provider, cache, symbol, "1D", *ranges[-1], cache_only=True)


async def cached_recent(
    cache: KlineCache, wanted: list[tuple[DataProvider, str, str, int]]
) -> list[Optional[list[Candle]]]:
    """Poslední uložené svíčky mnoha symbolů jedním čtením z cache, bez sítě (start scanneru).

    Svíčky jsou upravené jako z fetch_history. None = v cache okno celé není
    (málo svíček, nestažený úsek), nebo mu chybí objem z jiného zdroje.

    Parametry:
        wanted: (zdroj, symbol, timeframe, počet svíček); výsledky jsou ve stejném pořadí.
    """
    if not wanted:
        return []
    keys = [(provider.id, symbol, timeframe) for provider, symbol, timeframe, _count in wanted]
    # Svíčky navíc před oknem potřebuje filtr chybných knotů
    longest = max(count for *_key, count in wanted) + SPIKE_NEIGHBORS
    result: list[Optional[list[Candle]]] = []
    for (provider, symbol, timeframe, count), (candles, ranges) in zip(
        wanted, await cache.load_recent(keys, utc_now_ms(), longest)
    ):
        window = candles[-count:]
        if (
            len(window) < count
            or uncovered_ranges(window[0].open_time, window[-1].open_time, ranges, TIMEFRAME_MS[timeframe])
            or volume_source(provider, symbol, timeframe)
        ):
            result.append(None)
            continue
        # Upraví i svíčky okna (jsou to tytéž objekty)
        if provider.has_price_spikes(symbol):
            clip_spikes(candles)
        result.append(window)
    return result
