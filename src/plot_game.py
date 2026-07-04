"""Plot a game's Kalshi price path: bid/ask band + mid, minute by minute,
with sportsbook no-vig fair value as reference lines.

Usage:
    python src/plot_game.py --date 26JUL03            # all markets that day
    python src/plot_game.py --ticker-like 26JUL03NYLMIN

Output: plots/<ticker>.png

Design notes:
- Reads best bid/ask from kalshi_orderbook_snapshots (executable prices,
  not last-trade). The mid is plotted thin; the bid/ask BAND is the star,
  because this project's recurring lesson is that mids flatter and only
  crossable prices count.
- Coverage gaps (recorder asleep) are masked, not interpolated: any gap
  > GAP_MASK_MINUTES breaks the line so sleep periods read as missing
  data instead of fake straight lines.
- Sportsbook reference: no-vig probability per bookmaker snapshot for the
  matching team, drawn as step lines (they update only when polled).
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from db import DB_PATH

GAP_MASK_MINUTES = 3          # break plotted lines across gaps longer than this
PLOTS_DIR = Path(__file__).resolve().parent.parent / "plots"

# Kalshi ticker suffix -> sportsbook team-name fragment. This doubles as
# the project's team map; extend if Kalshi's abbreviations differ.
ABBREV_TO_NAME = {
    "ATL": "Atlanta Dream",      "CHI": "Chicago Sky",
    "CONN": "Connecticut Sun",   "CON": "Connecticut Sun",
    "DAL": "Dallas Wings",       "GS": "Golden State Valkyries",
    "GSV": "Golden State Valkyries",
    "IND": "Indiana Fever",      "LVA": "Las Vegas Aces",
    "LV": "Las Vegas Aces",      "LA": "Los Angeles Sparks",
    "LAS": "Los Angeles Sparks", "MIN": "Minnesota Lynx",
    "NY": "New York Liberty",    "NYL": "New York Liberty",
    "PHX": "Phoenix Mercury",    "PDX": "Portland Fire",
    "POR": "Portland Fire",      "SEA": "Seattle Storm",
    "TOR": "Toronto Tempo",      "WAS": "Washington Mystics",
}


def load_books(conn, ticker_like: str) -> pd.DataFrame:
    df = pd.read_sql(
        """SELECT ts_utc, ticker, best_yes_bid, best_yes_ask
           FROM kalshi_orderbook_snapshots
           WHERE ticker LIKE ? ORDER BY ts_utc""",
        conn, params=(f"%{ticker_like}%",), parse_dates=["ts_utc"],
    )
    df["mid"] = (df.best_yes_bid + df.best_yes_ask) / 2
    return df


def load_fair(conn, team_like: str) -> pd.DataFrame:
    """No-vig prob per (bookmaker, snapshot) for a team name pattern."""
    odds = pd.read_sql(
        """SELECT ts_utc, bookmaker, outcome_name, price_decimal,
                  home_team, away_team
           FROM sportsbook_odds_snapshots
           WHERE home_team LIKE ? OR away_team LIKE ?
           ORDER BY ts_utc""",
        conn, params=(f"%{team_like}%", f"%{team_like}%"),
        parse_dates=["ts_utc"],
    )
    rows = []
    for (bk, ts), grp in odds.groupby(["bookmaker", "ts_utc"]):
        grp = grp.drop_duplicates("outcome_name")
        if len(grp) != 2:
            continue
        raw = 1.0 / grp.price_decimal.values
        fair = raw / raw.sum()
        for name, p in zip(grp.outcome_name.values, fair):
            rows.append({"bookmaker": bk, "ts_utc": ts,
                         "team": name, "fair_prob": p})
    return pd.DataFrame(rows)


def masked(series: pd.Series, ts: pd.Series) -> np.ndarray:
    """NaN-out points that follow a coverage gap so lines break there."""
    vals = series.to_numpy(dtype=float).copy()
    gaps = ts.diff() > pd.Timedelta(minutes=GAP_MASK_MINUTES)
    vals[gaps.to_numpy()] = np.nan
    return vals


def plot_ticker(books: pd.DataFrame, conn, ticker: str) -> Path:
    df = books[books.ticker == ticker]
    fig, ax = plt.subplots(figsize=(12, 6))

    t = df.ts_utc
    ax.fill_between(t, masked(df.best_yes_bid, t), masked(df.best_yes_ask, t),
                    alpha=0.3, label="Kalshi bid/ask", step="post")
    ax.plot(t, masked(df.mid, t), lw=1, label="Kalshi mid")

    # Resolve which team this contract pays on, from the ticker suffix,
    # and pull fair value for that team only, clipped to the game window.
    suffix = ticker.rsplit("-", 1)[-1].upper()
    team = ABBREV_TO_NAME.get(suffix)
    if team:
        fair = load_fair(conn, team)
        if not fair.empty:
            side = fair[(fair.team == team)
                        & (fair.ts_utc >= t.min() - pd.Timedelta("6h"))
                        & (fair.ts_utc <= t.max())]
            if not side.empty:
                # Consensus: median across books at each snapshot time.
                cons = (side.groupby("ts_utc").fair_prob.median()
                        .reset_index())
                ax.step(cons.ts_utc, cons.fair_prob * 100, where="post",
                        lw=1.6, ls="--", color="black",
                        label=f"book consensus ({side.bookmaker.nunique()} books)")
                pinn = side[side.bookmaker == "pinnacle"]
                if not pinn.empty:
                    ax.step(pinn.ts_utc, pinn.fair_prob * 100, where="post",
                            lw=1.4, ls=":", color="crimson",
                            label="pinnacle no-vig")
    else:
        print(f"  note: no team mapping for suffix '{suffix}'; "
              f"fair-value lines omitted")

    ax.set_ylim(0, 100)
    ax.set_ylabel("YES price / implied probability (¢ / %)")
    ax.set_title(ticker + (f"  ({team})" if team else ""))
    ax.legend(loc="best", fontsize=9)
    ax.grid(alpha=0.25)
    fig.autofmt_xdate()

    PLOTS_DIR.mkdir(exist_ok=True)
    out = PLOTS_DIR / f"{ticker}.png"
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticker-like", default=None,
                    help="substring of Kalshi ticker, e.g. 26JUL03NYLMIN")
    ap.add_argument("--date", default=None,
                    help="date fragment, e.g. 26JUL03 (plots all markets)")
    args = ap.parse_args()
    pattern = args.ticker_like or args.date
    if not pattern:
        raise SystemExit("Provide --ticker-like or --date")

    conn = sqlite3.connect(DB_PATH)
    books = load_books(conn, pattern)
    if books.empty:
        raise SystemExit(f"No orderbook rows match '{pattern}'")

    for ticker in sorted(books.ticker.unique()):
        out = plot_ticker(books, conn, ticker)
        n = (books.ticker == ticker).sum()
        print(f"{out}  ({n} snapshots)")


if __name__ == "__main__":
    main()
