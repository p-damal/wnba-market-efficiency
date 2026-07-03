"""SQLite schema + helpers for the WNBA market-efficiency recorder.

Design notes
------------
- One append-only snapshot table per data source. We never UPDATE rows;
  every poll inserts new rows stamped with ts_utc. This makes the data
  point-in-time by construction, which is what protects the eventual
  backtest from lookahead bias.
- WAL mode so the two recorder processes (Kalshi + sportsbook odds) can
  write to the same file concurrently.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "market_data.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS kalshi_market_snapshots (
    id              INTEGER PRIMARY KEY,
    ts_utc          TEXT NOT NULL,          -- ISO8601, when WE observed it
    ticker          TEXT NOT NULL,          -- e.g. KXWNBAGAME-26JUL03LVANY-LVA
    event_ticker    TEXT,
    series_ticker   TEXT,
    title           TEXT,
    status          TEXT,                   -- open / closed / settled
    yes_bid         INTEGER,                -- cents (1-99)
    yes_ask         INTEGER,
    last_price      INTEGER,
    volume          INTEGER,
    open_interest   INTEGER,
    liquidity       INTEGER,
    close_time      TEXT,                   -- Kalshi's scheduled close (ISO8601)
    result          TEXT                    -- '' until settled, then yes/no
);
CREATE INDEX IF NOT EXISTS idx_kms_ticker_ts
    ON kalshi_market_snapshots (ticker, ts_utc);

CREATE TABLE IF NOT EXISTS kalshi_orderbook_snapshots (
    id              INTEGER PRIMARY KEY,
    ts_utc          TEXT NOT NULL,
    ticker          TEXT NOT NULL,
    best_yes_bid    INTEGER,
    best_yes_ask    INTEGER,                -- derived: 100 - best NO bid
    book_json       TEXT NOT NULL           -- full raw book for later research
);
CREATE INDEX IF NOT EXISTS idx_kob_ticker_ts
    ON kalshi_orderbook_snapshots (ticker, ts_utc);

CREATE TABLE IF NOT EXISTS sportsbook_odds_snapshots (
    id              INTEGER PRIMARY KEY,
    ts_utc          TEXT NOT NULL,
    provider_event_id TEXT NOT NULL,        -- The Odds API event id
    commence_time   TEXT,
    home_team       TEXT,
    away_team       TEXT,
    bookmaker       TEXT NOT NULL,          -- e.g. pinnacle, fanduel
    market          TEXT NOT NULL,          -- h2h for moneyline
    outcome_name    TEXT NOT NULL,          -- team name
    price_decimal   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sos_event_ts
    ON sportsbook_odds_snapshots (provider_event_id, ts_utc);

-- Filled in manually or by a settlement script after games resolve.
CREATE TABLE IF NOT EXISTS outcomes (
    provider_event_id TEXT PRIMARY KEY,
    home_team       TEXT,
    away_team       TEXT,
    winner          TEXT,
    final_score     TEXT,
    settled_ts_utc  TEXT
);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_conn(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(SCHEMA)
    return conn
