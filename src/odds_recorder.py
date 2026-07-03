"""Sportsbook odds recorder (fair-value benchmark side of the study).

Pulls WNBA moneyline (h2h) odds from The Odds API and appends snapshots
to the same SQLite DB the Kalshi recorder writes to.

Setup:
    1. Get a free key at https://the-odds-api.com (free tier ~500
       credits/month; each region+market combo per request costs credits).
    2. export ODDS_API_KEY=...
    3. python src/odds_recorder.py --once          # cron-friendly
       python src/odds_recorder.py --interval 1800 # every 30 min

Budgeting the free tier: one h2h/us request costs 1 credit, so polling
every 30 minutes ~= 1,440 credits/month -- slightly over budget. Either
poll hourly (720/mo), poll only on game days, or spend $30/mo for the
20k tier once you're hooked. Denser sampling near tip-off matters more
than uniform sampling, so a good free-tier pattern is: hourly baseline
via cron, plus a 5-minute loop you start manually 2h before games.

Why moneyline (h2h): it maps 1:1 onto Kalshi's "Team X wins" binary
contract, so no-vig h2h implied probability is directly comparable to
the Kalshi YES price.
"""

from __future__ import annotations

import argparse
import logging
import os
import time

import requests

from db import get_conn, now_utc

log = logging.getLogger("odds_recorder")

API_KEY = os.environ.get("ODDS_API_KEY", "")
SPORT_KEY = "basketball_wnba"
BASE_URL = f"https://api.the-odds-api.com/v4/sports/{SPORT_KEY}/odds"

# Which books to store. Pinnacle is the classic "sharp" benchmark but sits
# in the eu region on The Odds API; us books give you a consensus fallback.
REGIONS = os.environ.get("ODDS_REGIONS", "us,eu")


def fetch_h2h() -> list[dict]:
    if not API_KEY:
        raise SystemExit("Set ODDS_API_KEY (free key at the-odds-api.com)")
    resp = requests.get(
        BASE_URL,
        params={
            "apiKey": API_KEY,
            "regions": REGIONS,
            "markets": "h2h",
            "oddsFormat": "decimal",
        },
        timeout=20,
    )
    resp.raise_for_status()
    remaining = resp.headers.get("x-requests-remaining")
    if remaining is not None:
        log.info("odds api credits remaining: %s", remaining)
    return resp.json()


def snapshot_once(conn) -> int:
    ts = now_utc()
    events = fetch_h2h()
    n_rows = 0
    for ev in events:
        for bk in ev.get("bookmakers", []):
            for mkt in bk.get("markets", []):
                if mkt.get("key") != "h2h":
                    continue
                for outcome in mkt.get("outcomes", []):
                    conn.execute(
                        """INSERT INTO sportsbook_odds_snapshots
                           (ts_utc, provider_event_id, commence_time,
                            home_team, away_team, bookmaker, market,
                            outcome_name, price_decimal)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (
                            ts, ev.get("id"), ev.get("commence_time"),
                            ev.get("home_team"), ev.get("away_team"),
                            bk.get("key"), "h2h",
                            outcome.get("name"), outcome.get("price"),
                        ),
                    )
                    n_rows += 1
    conn.commit()
    return n_rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--interval", type=int, default=1800)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    conn = get_conn()

    while True:
        started = time.time()
        try:
            n = snapshot_once(conn)
            log.info("stored %d odds rows", n)
        except Exception:
            log.exception("odds snapshot failed; retrying next cycle")
        if args.once:
            break
        time.sleep(max(0, args.interval - (time.time() - started)))


if __name__ == "__main__":
    main()
