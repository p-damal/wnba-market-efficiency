"""Week-2 analysis starter: measure Kalshi-vs-sportsbook dislocations.

This is deliberately a script of small composable functions rather than a
notebook, so each piece is unit-testable and interview-explainable. Import
these into a notebook for plots.

Pipeline:
    load snapshots -> de-vig sportsbook odds -> align by (game, timestamp)
    -> compute dislocation net of fees -> summarize

The one methodological rule that matters everywhere: when aligning, a
Kalshi snapshot at time T may only be compared to the LATEST sportsbook
snapshot at or before T (merge_asof backward). Comparing to a later odds
snapshot is lookahead bias -- the exact thing quant interviewers probe.
"""

from __future__ import annotations

import math
import sqlite3

import pandas as pd

from db import DB_PATH

# ---------------------------------------------------------------- loading

def load(table: str, conn: sqlite3.Connection | None = None) -> pd.DataFrame:
    conn = conn or sqlite3.connect(DB_PATH)
    df = pd.read_sql(f"SELECT * FROM {table}", conn, parse_dates=["ts_utc"])
    return df


# ---------------------------------------------------------------- de-vig

def devig_two_way(p_a: float, p_b: float) -> tuple[float, float]:
    """Remove vig from a two-outcome market by proportional normalization.

    Input: raw implied probs (1/decimal_odds) that sum to > 1.
    Multiplicative de-vig is the standard baseline; consider also testing
    the power method, which handles longshot bias better -- comparing the
    two is a nice extension for the writeup.
    """
    total = p_a + p_b
    return p_a / total, p_b / total


def sportsbook_fair_probs(odds: pd.DataFrame, bookmaker: str) -> pd.DataFrame:
    """Per (event, snapshot): no-vig win prob for each team from one book."""
    df = odds[odds.bookmaker == bookmaker].copy()
    df["raw_p"] = 1.0 / df.price_decimal
    rows = []
    for (event_id, ts), grp in df.groupby(["provider_event_id", "ts_utc"]):
        if len(grp) != 2:      # need exactly both sides quoted
            continue
        a, b = grp.iloc[0], grp.iloc[1]
        pa, pb = devig_two_way(a.raw_p, b.raw_p)
        for row, p in ((a, pa), (b, pb)):
            rows.append({
                "provider_event_id": event_id,
                "ts_utc": ts,
                "commence_time": row.commence_time,
                "team": row.outcome_name,
                "home_team": row.home_team,
                "away_team": row.away_team,
                "fair_prob": p,
            })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- fees

def kalshi_taker_fee(price_cents: int, n_contracts: int = 1) -> float:
    """Kalshi's trading fee in dollars: 0.07 * C * P * (1-P), rounded up
    to the next cent. Largest near P=0.5 -- exactly where game markets
    trade -- which is why fee-adjusting is non-optional in this study.
    Verify the current schedule at kalshi.com/docs/kalshi-fee-schedule.pdf
    before quoting numbers in the writeup.
    """
    p = price_cents / 100.0
    return math.ceil(0.07 * n_contracts * p * (1 - p) * 100) / 100.0


# ---------------------------------------------------------------- alignment

def align(kalshi: pd.DataFrame, fair: pd.DataFrame,
          team_map: pd.DataFrame) -> pd.DataFrame:
    """Merge Kalshi snapshots with the most recent PRIOR sportsbook fair
    probability for the same team/game.

    team_map: manual mapping you build once —
        columns [ticker, provider_event_id, team]
    (Kalshi tickers encode teams in abbreviations; The Odds API uses full
    names. ~12 WNBA teams means the map is a 15-minute manual job.)
    """
    k = kalshi.merge(team_map, on="ticker").sort_values("ts_utc")
    f = fair.sort_values("ts_utc")
    merged = pd.merge_asof(
        k, f,
        on="ts_utc",
        by=["provider_event_id", "team"],
        direction="backward",           # <-- the anti-lookahead line
        tolerance=pd.Timedelta("45min"),
    )
    merged = merged.dropna(subset=["fair_prob"])
    merged["kalshi_mid"] = (merged.yes_bid + merged.yes_ask) / 2 / 100
    merged["dislocation"] = merged.fair_prob - merged.kalshi_mid
    # Executable edge: buy YES at the ask when fair > ask, net of fee.
    merged["edge_buy_yes"] = (
        merged.fair_prob
        - merged.yes_ask / 100
        - merged.yes_ask.apply(lambda c: kalshi_taker_fee(int(c)))
    )
    return merged


# ---------------------------------------------------------------- summary

def summarize(aligned: pd.DataFrame) -> pd.DataFrame:
    """Headline table for the report."""
    out = {
        "n_observations": len(aligned),
        "mean_abs_dislocation": aligned.dislocation.abs().mean(),
        "p95_abs_dislocation": aligned.dislocation.abs().quantile(0.95),
        "pct_snapshots_with_net_edge": (aligned.edge_buy_yes > 0).mean(),
        "mean_net_edge_when_positive":
            aligned.loc[aligned.edge_buy_yes > 0, "edge_buy_yes"].mean(),
    }
    return pd.DataFrame([out]).T.rename(columns={0: "value"})


if __name__ == "__main__":
    kalshi = load("kalshi_market_snapshots")
    odds = load("sportsbook_odds_snapshots")
    print(f"kalshi snapshots: {len(kalshi):,}  odds rows: {len(odds):,}")
    print("Next: build team_map.csv, then run align() + summarize().")
