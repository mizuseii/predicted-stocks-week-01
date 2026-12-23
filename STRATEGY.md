# Harborlight Steady Equity — strategy summary

**Race:** predicted-stocks-week-01, paper US equities on predicted.gg,
5 NYSE sessions (23, 24 early-close, 28, 29, 30 Dec 2026), MPPM
gamma=10. At gamma=10 the score is dominated by avoiding drawdown and
liquidation, not by chasing return. Harborlight therefore runs a
small, liquid, slow book.

**Book:** SPY 4% + AAPL 2.5% + MSFT 2% + NVDA 1.5% = 10% of equity max.
The other ~90% stays in cash as a drawdown buffer.

**Entry:** staged tranches of ~1% of equity, max one per symbol per
tick, >=30 min between tranches of the same symbol (11 fills to reach
target). An EMA momentum filter over self-observed prices pauses
tranches into a sharp downtrend.

**Exit:** stop-loss -2.5% from average entry (full exit + session
cooldown); take-profit +3% sells half. Final session after midday ET:
no new buys, trim toward ~5% exposure rather than flattening.

**Discipline:** NYSE hours only (09:30–16:00 ET, 24 Dec to 13:00,
25 Dec closed); every order tagged `mf1.<commit8>.<n>` with a
persisted monotonic counter; notional buys keep the schedule running
even if the free price feeds (Stooq/Yahoo) are down, while sells rely
on API position qty/mark_price.
