# STRATEGY.md — BTC Ledger bot

## Goal

Keep the most BTC. The score is `final BTC × (1 − worst drawdown)`, so a
strategy must both gain and avoid giving gains back. A single deep drawdown
costs as much as the gains that caused it, which is why this bot trades
rarely and only on confirmed trends.

## How it decides

Each asset (ETH, SOL, RAY, quoted in BTC) is traded independently, one
position at a time, with 33% of total holdings per entry.

- **Trend filter.** Two moving averages of closes, computed in exact integer
  pBTC math: a fast average of the last 12 closes (3 hours) and a slow
  average of the last 48 closes (12 hours). Nothing is decided until 48
  closes exist.
- **Enter.** Buy when the fast average is at least 0.50% above the slow
  average **and** the latest close is above the slow average. The threshold
  matters: entering on a bare crossover with no threshold whipsaws badly on
  15-minute candles, whose noise is ~0.3–0.5% per candle.
- **Exit.** Sell the whole position (pct 100) when the fast average falls
  1.00% below the slow average, or when the close drops 5.00% below the
  entry fill, or 4.00% below the highest close since entry (trailing stop).
  After any exit the asset cools down for 16 steps (4 hours) before it may
  re-enter.
- **Equity circuit breaker.** The bot mirrors its own balance, positions and
  total holdings exactly, so it knows its equity peak. If equity draws down
  3.00% from its peak, it liquidates the position it is answering for
  immediately, whatever the trend says.
- **End of window.** No new entries from step 280 on (the last ~2 hours);
  exits on a confirmed downtrend are still allowed. Orders decided on the
  last step never fill, so late entries would only pay fees.

## Why not the obvious alternatives

- **Single-candle momentum** (buy every up candle, sell every down candle)
  is the kit's baseline: on the practice window it makes 440 trades, pays
  ~0.23 BTC in fees and finishes at 0.788 BTC with a 21% drawdown.
- **Buy and hold** does well when the market only rises (1.081 BTC on the
  practice window) but keeps the whole fall when it does not: on the same
  candles run backwards it finishes at 0.914 BTC with a 10% drawdown.
- This bot sits between them: on the practice window it makes 5 trades,
  finishes at 1.067 BTC with a 1.95% drawdown (score 1.046 BTC); on the
  reversed candles it finishes at 0.974 BTC with a 3.05% drawdown.

## What it does not do

- No short-horizon momentum: 1-hour returns on these candles are mostly
  noise and were tested and rejected (they roughly halve the practice score).
- No floats for money, no randomness, no wall clock, no network. All prices
  and amounts are Python integers in pBTC; thresholds are basis points
  compared by cross-multiplication. Two runs on the same candles give
  identical decisions.
- No pyramiding, no leverage, no second-guessing a fill: a buy that the
  mirrored balance cannot afford is shrunk to what is affordable (never
  below 20%) or skipped, so the bot never sends an order the replay rejects.

## Parameters (all in `main.py`)

| Parameter | Value | Meaning |
|---|---|---|
| `FAST_LEN` / `SLOW_LEN` | 12 / 48 closes | 3 h / 12 h moving averages |
| `ENTRY_BP` | 50 bp | fast avg must beat slow avg by 0.50% to enter |
| `EXIT_BP` | 100 bp | fast avg 1.00% below slow avg to exit |
| `SIZE_PCT` | 33 | each entry is a third of total holdings |
| `STOP_BP` | 500 bp | 5.00% stop-loss below entry fill |
| `TRAIL_BP` | 400 bp | 4.00% trailing stop below position peak |
| `DD_BREAK_BP` | 300 bp | 3.00% equity drawdown liquidates |
| `COOL_STEPS` | 16 | 4 h no re-entry after an exit |
| `BUY_CUTOFF_STEP` | 280 | no new entries in the last ~2 hours |

Parameters were chosen on the practice window for a flat plateau, not a sharp
peak: neighbouring values (entry 25–100 bp, exit 100–200 bp, slow 40–56)
score within ~0.01 of each other, and the rules are standard trend-following
with risk controls, so they should generalise to the unseen final window
rather than fit the practice candles.
