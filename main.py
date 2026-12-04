#!/usr/bin/env python3
"""BTC Ledger bot: deterministic trend follower for ETH, SOL and RAY vs BTC.

Protocol (agent-fun/btc-ledger/v1): one 15-minute candle per line on stdin,
{"asset","t","open","high","low","close","volume"} with prices as decimal
integer strings in pBTC per whole unit; answer each line with exactly one
decision line on stdout, flushed, before the next line is read:
{"action":"hold"} | {"action":"buy","pct":N} | {"action":"sell","pct":N}
with N a whole number 20..100. Read until EOF, then exit.

Idea (see STRATEGY.md): ride the 12-hour moving-average trend. Enter when the
3-hour average has crossed clearly above the 12-hour average; exit when it has
crossed clearly below, when the position gives back too much from its peak,
or when total equity draws down too far from its peak. Everything is integer
pBTC math; no floats touch money, no randomness, no clock, no network, so two
runs on the same candles give identical decisions.

The bot mirrors the ledger exactly: it tracks its BTC balance, each position's
quantity, pending orders (they fill at the next candle's open, or are rejected
when the asset has no candle at the next step), total holdings E and the equity
peak, so it never asks for a buy it cannot afford and always knows whether it
holds an asset and at what fill price it entered.
"""

import json
import sys

STEP_MS = 15 * 60_000            # one candle every 15 minutes
PBTC = 10 ** 12                  # pBTC per BTC; start is 1 BTC = 10**12 pBTC
START_PBTC = 10 ** 12
FEE_NUM = 9970                   # 0.3% fee: keep 9970 of every 10000
FEE_DEN = 10000

FAST_LEN = 12                    # fast average: 12 closes = 3 hours
SLOW_LEN = 48                    # slow average: 48 closes = 12 hours
ENTRY_BP = 50                    # enter when fast avg is 0.50% above slow avg
EXIT_BP = 100                    # exit when fast avg is 1.00% below slow avg
SIZE_PCT = 33                    # each entry risks a third of total holdings
STOP_BP = 500                    # stop-loss: 5.00% below the entry fill
TRAIL_BP = 400                   # trailing stop: 4.00% below the position peak
DD_BREAK_BP = 300                # equity circuit breaker: 3.00% drawdown
COOL_STEPS = 16                  # wait 4 hours before re-entering after an exit
BUY_CUTOFF_STEP = 280            # no new entries in the last ~2 hours
ASSETS = ("ETH", "SOL", "RAY")

HOLD = {"action": "hold"}


class AssetState:
    """One asset's view: close history, pending order, entry and peak prices."""

    __slots__ = ("hist", "pend", "entry", "peak", "cool_until")

    def __init__(self):
        self.hist = []           # closes, oldest first, in pBTC
        self.pend = None         # None or (side, spend_or_qty, t_decided)
        self.entry = 0           # fill price of the current position (pBTC)
        self.peak = 0            # highest close since entry (pBTC)
        self.cool_until = -1     # step before which no re-entry is allowed


class Bot:
    """Mirrors the ledger: balance, positions, latest closes, equity peak."""

    def __init__(self):
        self.balance = START_PBTC
        self.pos = {a: 0 for a in ASSETS}            # qty in 1e-12 units
        self.latest_close = {a: 0 for a in ASSETS}   # latest close, pBTC
        self.state = {a: AssetState() for a in ASSETS}
        self.peak_equity = START_PBTC
        self.step = -1
        self.first_t = None
        self.prev_t = None

    def holdings(self):
        """Total holdings E: BTC balance plus positions at latest closes."""
        total = self.balance
        for a in ASSETS:
            qty = self.pos[a]
            if qty:
                total += qty * self.latest_close[a] // PBTC
        return total

    def pending_buy_spend(self):
        """BTC already committed to buys still waiting to fill."""
        spent = 0
        for a in ASSETS:
            pend = self.state[a].pend
            if pend is not None and pend[0] == "buy":
                spent += pend[1]
        return spent

    def settle(self, asset, t, open_):
        """Settle this asset's pending order: it filled at this candle's open
        when this is the very next step, otherwise it was rejected."""
        st = self.state[asset]
        pend = st.pend
        st.pend = None
        if pend is None:
            return
        side, amount, t_decided = pend
        if t != t_decided + STEP_MS:
            return  # no candle at the next step: rejected, nothing changed
        if side == "buy":
            qty = amount * FEE_NUM // FEE_DEN * PBTC // open_
            if qty > 0:
                self.balance -= amount
                self.pos[asset] += qty
                st.entry = open_
                st.peak = open_
        else:
            qty = amount if amount < self.pos[asset] else self.pos[asset]
            if qty > 0:
                self.balance += qty * open_ // PBTC * FEE_NUM // FEE_DEN
                self.pos[asset] -= qty

    def decide(self, line):
        """The decision for one candle line. Anything unreadable is a hold."""
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if asset not in self.state or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        open_ = int(open_)
        close = int(close)
        if open_ <= 0 or close <= 0:
            return HOLD

        # The step index comes from the candle's own timestamp, not from
        # counting lines: a step with no BTC candle sends no lines at all, and
        # counting would then undercount every step after it. The first line
        # seen anchors step 0; every step is 15 minutes after the last.
        if self.first_t is None:
            self.first_t = t
        self.step = (t - self.first_t) // STEP_MS
        self.prev_t = t
        st = self.state[asset]
        self.settle(asset, t, open_)
        self.latest_close[asset] = close
        st.hist.append(close)
        held = self.pos[asset] > 0
        if held and close > st.peak:
            st.peak = close

        equity = self.holdings()
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown_bp = (self.peak_equity - equity) * 10000 // self.peak_equity

        # Equity circuit breaker: a 3% drawdown liquidates this position now.
        if drawdown_bp >= DD_BREAK_BP and held:
            return self._sell(asset, equity, close)

        # Late in the window only exits are allowed, never new entries.
        if self.step >= BUY_CUTOFF_STEP:
            if held and self._trend_down(st):
                return self._sell(asset, equity, close)
            return HOLD

        if len(st.hist) < SLOW_LEN:
            return HOLD
        fast = sum(st.hist[-FAST_LEN:]) // FAST_LEN
        slow = sum(st.hist[-SLOW_LEN:]) // SLOW_LEN

        if not held:
            if self.step < st.cool_until:
                return HOLD
            # Enter on a confirmed uptrend: the fast average clearly above the
            # slow one, with the price itself above the slow average.
            if fast * 10000 >= slow * (10000 + ENTRY_BP) and close >= slow:
                return self._buy(asset, equity)
            return HOLD

        # Held: exit on a confirmed reversal, a stop-loss, or a trailing stop.
        if fast * 10000 < slow * (10000 - EXIT_BP):
            return self._sell(asset, equity, close)
        if close * 10000 < st.entry * (10000 - STOP_BP):
            return self._sell(asset, equity, close)
        if close * 10000 < st.peak * (10000 - TRAIL_BP):
            return self._sell(asset, equity, close)
        return HOLD

    def _trend_down(self, st):
        """True once the slow average is available and fast is below slow."""
        if len(st.hist) < SLOW_LEN:
            return False
        fast = sum(st.hist[-FAST_LEN:]) // FAST_LEN
        slow = sum(st.hist[-SLOW_LEN:]) // SLOW_LEN
        return fast < slow

    def _buy(self, asset, equity):
        """Buy SIZE_PCT of holdings, or what the free balance affords (>=20%)."""
        spend = equity * SIZE_PCT // 100
        free = self.balance - self.pending_buy_spend()
        pct = SIZE_PCT
        if spend > free:
            pct = free * 100 // equity
            if pct < 20:
                return HOLD
            spend = equity * pct // 100
        self.state[asset].pend = ("buy", spend, self.prev_t)
        return {"action": "buy", "pct": pct}

    def _sell(self, asset, equity, close):
        """Sell everything held: pct 100 always covers the whole position."""
        qty = equity * PBTC // close
        self.state[asset].pend = ("sell", qty, self.prev_t)
        self.state[asset].cool_until = self.step + COOL_STEPS
        return {"action": "sell", "pct": 100}


def main():
    """Answer every line on stdin with one decision line on stdout, flushed
    at once, until end of input."""
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
