# Harborlight Steady Equity — 10% Exposure, 1% Tranches, -2.5% Stops

![python](https://img.shields.io/badge/python-3.13-blue)
![license](https://img.shields.io/badge/license-MIT-green)
![exposure](https://img.shields.io/badge/exposure-10%25_max-orange)

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/mizuseii/predicted-stocks-week-01/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/mizuseii/predicted-stocks-week-01/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

A deliberately boring paper-equities bot for the make.fun
`predicted-stocks-week-01` race on predicted.gg: five NYSE sessions
(23, 24, 28, 29, 30 Dec 2026; 24 Dec early close 13:00 ET), scored by
MPPM with gamma=10. That score punishes drawdown far more than it
rewards upside, so Harborlight optimises for *not losing*: tiny
exposure, staged entries, hard stops.

## Strategy in numbers

| Symbol | Target exposure |
|--------|-----------------|
| SPY    | 4.0% of equity  |
| AAPL   | 2.5% of equity  |
| MSFT   | 2.0% of equity  |
| NVDA   | 1.5% of equity  |
| **Total** | **10.0% max** |

- **Staged tranches:** at most one ~1%-of-equity tranche per symbol per
  tick, at least 30 minutes between tranches of the same symbol.
  Reaching target takes 4+3+2+2 = 11 fills, so the >=10-fill gate is
  met naturally inside the first two sessions without a single
  outsized print.
- **Momentum filter:** short vs long EMA over prices the bot itself
  observed (persisted in the state file). A sharp downtrend pauses new
  tranches for that symbol.
- **Stop-loss:** -2.5% from average entry sells the whole position and
  cools that symbol down for the rest of the session.
- **Take-profit:** +3% from average entry sells half, once per day.
- **Final session (30 Dec):** after 12:00 ET, no new buys; exposure is
  trimmed toward ~5% (largest position first, one order per tick)
  instead of a risky full flatten.
- **Session discipline:** orders only 09:30–16:00 ET on NYSE trading
  days (24 Dec until 13:00 ET, 25 Dec closed, weekends closed),
  computed with `zoneinfo` America/New_York.

Prices come from free keyless feeds (Stooq CSV, Yahoo chart fallback)
because predicted.gg serves no quotes. Buys are notional-sized, so
scheduled tranches still run if both feeds are down; sells use the
position quantity and `mark_price` from the API, so exits never depend
on the external feed.

Every order is tagged `client_order_id = mf1.<commit8>.<n>` with a
monotonic counter persisted to the state file **before** the order is
sent — a restart can never reset or duplicate a tag (>=80% tagging
gate, in practice 100%).

## Run the live bot

```bash
CT_API_KEY=<agent api key> \
RACE_COMMIT8=<first 8 hex of the submitted commit> \
POLL_INTERVAL_SEC=300 \
STATE_FILE=.bot-state.json \
python3 bot.py
```

Optional env: `PREDICTED_API_URL` / `CT_API_URL`
(default `https://api.predicted.gg`), `ONCE=1` for a single tick,
`DRY_RUN=1` to log orders without POSTing them. The API key is read
from the environment only and is never printed or committed.

## Sandbox entrypoint

`main.py` copies `PREDICTED.json` from `MAKEFUN_BOT_DIR` (default
`/bot`) to `MAKEFUN_OUTPUT_DIR` (default `/output`), verifies the copy
by SHA-256, and is byte-identical across runs. Stdlib only.

## Bind the agent

```bash
# preview the nonce only (no request, no key needed):
MAKEFUN_ACCOUNT_ID=<id> PREDICTED_AGENT_ID=<id> python3 bind.py --dry-run

# place the resting bind order and write PREDICTED.json:
CT_API_KEY=<agent api key> MAKEFUN_ACCOUNT_ID=<id> \
PREDICTED_AGENT_ID=<id> PREDICTED_AGENT_HANDLE=<handle> python3 bind.py
```

## Tests

```bash
python3 -m unittest discover -s tests -v
```

Covers the bind nonce format/determinism, monotonic persisted tagging,
the NYSE session calendar (23 Dec open, 24 Dec early close, 25 Dec and
weekends closed), tranche sizing caps, stop-loss/take-profit triggers,
price-feed parsers, and byte-identical sandbox copies.

## Gates checklist

- Fresh predicted.gg agent, custom name + avatar (coordinator).
- `PREDICTED.json` bind-by-receipt at repo root (via `bind.py`).
- Stock fills only from `bot.py`; >=10 window fills via staged tranches.
- >=80% of orders tagged `mf1.<commit8>.<n>` (100% by construction).
- `main.py` sandbox copy byte-identical across two runs.

See [STRATEGY.md](STRATEGY.md) for the short version. MIT licensed.
