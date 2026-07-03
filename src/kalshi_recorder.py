"""Kalshi WNBA market recorder.

Polls Kalshi's PUBLIC market-data endpoints (no API key needed) and appends
point-in-time snapshots to SQLite. Run it as a long-lived process:

    python src/kalshi_recorder.py            # poll every 60s
    python src/kalshi_recorder.py --interval 20 --once

Endpoints used (all public, no auth):
    GET /trade-api/v2/markets?series_ticker=...&status=open
    GET /trade-api/v2/markets/{ticker}/orderbook

Kalshi prices are integers in cents: 62 = 62% implied probability.
The order book only shows bids: a YES bid at p implies a NO ask at 100-p,
so best_yes_ask = 100 - best_no_bid.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import time

import requests

from db import get_conn, now_utc

log = logging.getLogger("kalshi_recorder")

# Production hosts per docs.kalshi.com: external-api.kalshi.com and
# api.elections.kalshi.com (both serve ALL markets despite the name).
# Override with KALSHI_BASE_URL if Kalshi moves hosts again.
BASE_URL = os.environ.get(
    "KALSHI_BASE_URL", "https://external-api.kalshi.com/trade-api/v2"
)

# Series we care about. KXWNBAGAME = individual game winners (the study's
# focus); KXWNBA = championship futures (nice-to-have context). If Kalshi
# renames these next season, run discover_series() to find the new ones.
SERIES_TICKERS = [s.strip() for s in os.environ.get(
    "KALSHI_SERIES", "KXWNBAGAME,KXWNBA"
).split(",") if s.strip()]

SESSION = requests.Session()
SESSION.headers["User-Agent"] = "wnba-efficiency-research/0.1"


def _get(path: str, params: dict | None = None) -> dict:
    """GET with basic retry/backoff. Public endpoints, so no signing."""
    url = f"{BASE_URL}{path}"
    for attempt in range(4):
        try:
            resp = SESSION.get(url, params=params, timeout=15)
            if resp.status_code == 429:  # rate limited: back off harder
                time.sleep(2 ** attempt * 2)
                continue
            resp.raise_for_status()
            return resp.json()
        except requests.RequestException as exc:
            log.warning("GET %s failed (attempt %d): %s", path, attempt + 1, exc)
            time.sleep(2 ** attempt)
    raise RuntimeError(f"GET {path} failed after retries")


def discover_series(keyword: str = "wnba") -> list[dict]:
    """Utility: list series whose ticker/title mentions the keyword.

    Run manually if the hardcoded series tickers stop returning markets:
        python -c "from kalshi_recorder import discover_series as d; d()"
    """
    found, cursor = [], None
    while True:
        params = {"limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = _get("/series", params=params)
        for s in data.get("series", []):
            blob = json.dumps(s).lower()
            if keyword in blob:
                found.append(s)
                print(s.get("ticker"), "-", s.get("title"))
        cursor = data.get("cursor")
        if not cursor:
            break
    return found


def fetch_open_markets(series_ticker: str) -> list[dict]:
    """All open markets for a series, following cursor pagination."""
    markets, cursor = [], None
    while True:
        params = {"series_ticker": series_ticker, "status": "open", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        data = _get("/markets", params=params)
        markets.extend(data.get("markets", []))
        cursor = data.get("cursor")
        if not cursor:
            break
    return markets


def fetch_orderbook(ticker: str) -> dict:
    data = _get(f"/markets/{ticker}/orderbook")
    return data.get("orderbook", data)


def _levels_cents(book: dict, side: str) -> list[int]:
    """Extract bid price levels in integer cents, handling both formats:

    legacy:  {"yes": [[62, 100], ...]}                  (integer cents)
    fp:      {"yes_dollars": [["0.6200", "100"], ...]}  (dollar strings)
    """
    legacy = book.get(side) or []
    if legacy:
        return [int(lvl[0]) for lvl in legacy]
    fp = book.get(f"{side}_dollars") or []
    return [round(float(lvl[0]) * 100) for lvl in fp]


def best_prices(book: dict) -> tuple[int | None, int | None]:
    """(best_yes_bid, best_yes_ask) in cents from a Kalshi book.

    Both sides are BIDS. A NO bid at p is equivalent to a YES ask at 100-p.
    Responses may nest the fp book under 'orderbook_fp'.
    """
    if "orderbook_fp" in book and not book.get("yes"):
        book = book["orderbook_fp"]
    yes_bids = _levels_cents(book, "yes")
    no_bids = _levels_cents(book, "no")
    best_yes_bid = max(yes_bids, default=None)
    best_no_bid = max(no_bids, default=None)
    best_yes_ask = 100 - best_no_bid if best_no_bid is not None else None
    return best_yes_bid, best_yes_ask


def _cents(m: dict, field: str) -> int | None:
    """Price in integer cents from either legacy or fp market fields.

    Prefers legacy integer field (e.g. 'yes_bid'); falls back to the
    dollar-string variant (e.g. 'yes_bid_dollars' = "0.6200").
    """
    v = m.get(field)
    if v is not None:
        return int(v)
    d = m.get(f"{field}_dollars")
    if d is not None:
        return round(float(d) * 100)
    return None


def _qty(m: dict, field: str) -> float | None:
    """Quantity from either legacy int field or '_fp' fixed-point string."""
    v = m.get(field)
    if v is not None:
        return v
    fp = m.get(f"{field}_fp")
    if fp is not None:
        return float(fp)
    return None


def snapshot_once(conn) -> int:
    """One full pass: fetch markets + books for every series; insert rows."""
    ts = now_utc()
    n_markets = 0
    for series in SERIES_TICKERS:
        try:
            markets = fetch_open_markets(series)
        except RuntimeError as exc:
            log.error("series %s: %s", series, exc)
            continue
        for m in markets:
            conn.execute(
                """INSERT INTO kalshi_market_snapshots
                   (ts_utc, ticker, event_ticker, series_ticker, title, status,
                    yes_bid, yes_ask, last_price, volume, open_interest,
                    liquidity, close_time, result)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    ts, m.get("ticker"), m.get("event_ticker"), series,
                    m.get("title"), m.get("status"),
                    _cents(m, "yes_bid"), _cents(m, "yes_ask"),
                    _cents(m, "last_price"),
                    _qty(m, "volume"), _qty(m, "open_interest"),
                    _qty(m, "liquidity"), m.get("close_time"),
                    m.get("result", ""),
                ),
            )
            # Order book: small extra request per market; WNBA has few
            # open game markets at a time so this stays well under limits.
            try:
                book = fetch_orderbook(m["ticker"])
                bid, ask = best_prices(book)
                conn.execute(
                    """INSERT INTO kalshi_orderbook_snapshots
                       (ts_utc, ticker, best_yes_bid, best_yes_ask, book_json)
                       VALUES (?,?,?,?,?)""",
                    (ts, m["ticker"], bid, ask, json.dumps(book)),
                )
            except RuntimeError as exc:
                log.warning("orderbook %s: %s", m.get("ticker"), exc)
            n_markets += 1
            time.sleep(0.15)  # stay politely under public rate limits
    conn.commit()
    return n_markets


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--interval", type=int, default=60,
                    help="seconds between polls (default 60)")
    ap.add_argument("--once", action="store_true",
                    help="single snapshot then exit (for cron/testing)")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    conn = get_conn()
    log.info("recording series %s -> SQLite", SERIES_TICKERS)

    while True:
        started = time.time()
        try:
            n = snapshot_once(conn)
            log.info("snapshot complete: %d markets", n)
        except Exception:
            log.exception("snapshot failed; will retry next cycle")
        if args.once:
            break
        time.sleep(max(0, args.interval - (time.time() - started)))


if __name__ == "__main__":
    main()
