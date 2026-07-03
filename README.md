# Are Prediction Markets Efficient? Kalshi WNBA vs. Sharp Sportsbook Benchmarks

A market-efficiency study of Kalshi's WNBA game markets. The core question:
do Kalshi prices deviate from no-vig sportsbook implied probabilities by
more than trading fees — i.e., is there executable edge in a thin
prediction market, and if not, where does it die?

WNBA was chosen deliberately: it is among Kalshi's lower-volume major
sports (roughly $150k on top game markets vs. tens of millions on
top soccer/NBA markets), making it a plausible candidate for slow or
lazy pricing — while still having a sharp external benchmark
(sportsbook moneylines) to measure against.

## Architecture

```
src/
  db.py               SQLite schema (append-only, point-in-time snapshots)
  kalshi_recorder.py  Polls Kalshi public API: prices + order books
  odds_recorder.py    Polls The Odds API: WNBA moneylines (fair-value side)
  analysis.py         De-vig, timestamp alignment, fee-adjusted dislocations
data/
  market_data.db      Created on first run (gitignored)
```

Both recorders write append-only rows stamped with observation time.
Nothing is ever updated in place, so every analysis is point-in-time by
construction — the backtest cannot accidentally peek at the future.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install requests pandas

# Kalshi side needs no key (public market-data endpoints)
python src/kalshi_recorder.py --once          # smoke test
python src/kalshi_recorder.py --interval 60   # long-running

# Odds side: free key from https://the-odds-api.com
export ODDS_API_KEY=yourkey
python src/odds_recorder.py --once
```

Run both under `tmux`, `systemd`, or cron on any always-on box. Free-tier
odds budget: poll hourly baseline, denser (manually) near tip-off.

If `KXWNBAGAME` stops returning markets (new season, renamed series):

```bash
python -c "import sys; sys.path.insert(0,'src'); from kalshi_recorder import discover_series; discover_series('wnba')"
```

## Methodology commitments (read before touching analysis.py)

1. **Alignment is backward-only.** A Kalshi snapshot at time T is compared
   to the latest sportsbook snapshot at or before T (`merge_asof`,
   `direction="backward"`). Anything else is lookahead bias.
2. **Edges are net of fees and at executable prices.** Buy-YES edge is
   measured against the ask, minus Kalshi's taker fee (~0.07·P·(1−P) per
   contract — worst exactly at the 50¢ range where game markets live).
   Mid-price "edges" are not edges.
3. **Capacity is reported, not ignored.** Order-book depth at the touch is
   recorded, so any claimed edge comes with "and you could have gotten
   $X on at that price."
4. **No PnL claims from small samples.** A season of WNBA games is a few
   hundred observations; the writeup reports calibration and dislocation
   statistics with uncertainty, not a money-printer narrative.

## 4-week plan

- **Week 1** — recorders running continuously; build `team_map.csv`
  (Kalshi ticker ↔ Odds API event/team); verify data quality daily.
- **Week 2** — dislocation analysis: size, frequency, persistence,
  fee-survival rate. Calibration of Kalshi prices vs. outcomes
  (longshot-bias check).
- **Week 3** — simple model (Elo/logistic on team stats, strict
  point-in-time features) evaluated *against the market*, not raw
  accuracy. Fee-adjusted backtest with fills at the touch.
- **Week 4** — live paper-trading loop logging hypothetical trades;
  3–5 page writeup: question, method, results, limitations.

## Honest limitations (also the interview answers)

- Sportsbook "fair value" is itself an estimate; de-vig method choice
  (multiplicative vs. power) shifts implied probs by ~1% on longshots.
- Thin books mean measured edges may not be fillable at size.
- One partial season ≈ too few independent games to distinguish a real
  2–3% edge from variance; that is a sample-size statement, not a hedge.
