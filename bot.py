#!/usr/bin/env python3
"""Harborlight Steady Equity - live bot for predicted-stocks-week-01.

Paper US equities on predicted.gg, scored by MPPM with gamma=10, which
punishes drawdown hard. So this bot is deliberately boring:

  * Total target exposure is only ~10% of equity, split across four of
    the most liquid US names: SPY 4%, AAPL 2.5%, MSFT 2%, NVDA 1.5%.
  * Deployment is staged: at most one tranche (~1% of equity) per
    symbol per tick, with a 30-minute gap between tranches of the same
    symbol, so the book is built gradually instead of in one print.
    That staging also produces >=10 fills naturally inside the first
    two NYSE sessions (4+3+2+2 tranches to reach target).
  * A simple momentum filter (short vs long EMA of prices the bot
    itself observed and persisted) pauses new tranches into a sharp
    downtrend.
  * Per-position stop-loss at -2.5% from average entry (sell all,
    cool down for the rest of the session) and a partial take-profit
    at +3% (sell half, once per entry).
  * On the final session (30 Dec 2026) after midday ET it stops buying
    and trims exposure toward ~5% instead of flattening outright.
  * Orders are only sent while the NYSE session is open
    (09:30-16:00 ET, 24 Dec early close 13:00 ET, 25 Dec closed).

Every order carries client_order_id "mf1.<commit8>.<n>" where <n> is a
monotonic counter persisted to the state file *before* the order is
sent, so a crash/restart can never reuse or reset a tag.

predicted.gg serves no quotes, so prices come from free keyless feeds:
Stooq CSV first, Yahoo chart JSON as fallback. Buys are notional-sized
so the scheduled tranches still run if both feeds are down; sells use
the position quantity and mark_price from the API, so risk exits do
not depend on the external feed either.

Stdlib only. The API key is read from CT_API_KEY and never printed.
"""
import csv
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

# Target exposure per symbol, as a fraction of equity. Sums to 10%.
TARGETS = {"SPY": 0.04, "AAPL": 0.025, "MSFT": 0.02, "NVDA": 0.015}
TRANCHE_FRAC = 0.01          # ~1% of equity per tranche
TRANCHE_GAP_SEC = 30 * 60    # min seconds between tranches of one symbol
STOP_LOSS_FRAC = -0.025      # -2.5% from average entry -> exit all
TAKE_PROFIT_FRAC = 0.03      # +3% from average entry -> sell half
FINAL_DAY = "2026-12-30"     # last session of the race window
FINAL_TRIM_FRAC = 0.05       # trim toward ~5% exposure that afternoon
MIN_NOTIONAL = 1.0           # skip dust orders below $1
HISTORY_CAP = 200            # persisted price observations per symbol

# NYSE calendar exceptions inside/around the race window.
CLOSED_DATES = {"2026-12-25", "2027-01-01"}
EARLY_CLOSE = {"2026-12-24": dtime(13, 0), "2026-12-31": dtime(13, 0)}
SESSION_OPEN = dtime(9, 30)
SESSION_CLOSE = dtime(16, 0)


def log(msg: str) -> None:
    stamp = datetime.now(ET).strftime("%Y-%m-%d %H:%M:%S ET")
    print(f"[{stamp}] {msg}", flush=True)


# ---------------------------------------------------------------- session

def session_close_time(day) -> dtime:
    return EARLY_CLOSE.get(day.isoformat(), SESSION_CLOSE)


def is_market_open(now_et: datetime) -> bool:
    """True during NYSE regular hours on a trading day."""
    if now_et.weekday() >= 5:  # Saturday / Sunday
        return False
    if now_et.date().isoformat() in CLOSED_DATES:
        return False
    return SESSION_OPEN <= now_et.time() < session_close_time(now_et.date())


# ------------------------------------------------------------------- state

def default_state() -> dict:
    return {
        "counter": 0,
        "entries": {},        # sym -> {avg_price, cost}
        "history": {},        # sym -> [observed prices]
        "cooldowns": {},      # sym -> ISO date the stop-loss fired
        "last_tranche": {},   # sym -> ISO timestamp of last buy tranche
        "tp_done": {},        # sym -> ISO date take-profit already taken
        "sessions": [],       # ISO dates the bot deployed in
    }


def load_state(path: Path) -> dict:
    state = default_state()
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return state
    if isinstance(raw, dict):
        for key in state:
            if key in raw:
                state[key] = raw[key]
    return state


def save_state(path: Path, state: dict) -> None:
    """Atomic-ish persist: write temp file in same dir, then replace."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(path)


def next_client_order_id(state: dict, commit8: str, persist) -> str:
    """Increment the monotonic counter, persist it, then return the tag.

    Persisting before the caller sends the order guarantees the counter
    never resets or duplicates across restarts, even on a crash mid-POST.
    """
    state["counter"] = int(state.get("counter", 0)) + 1
    persist()
    return f"mf1.{commit8}.{state['counter']}"


# ------------------------------------------------------------------ prices

def parse_stooq_csv(text: str):
    """Parse Stooq daily/intraday CSV; return Close as float or None."""
    try:
        rows = list(csv.DictReader(io.StringIO(text)))
    except Exception:
        return None
    for row in rows:
        try:
            close = float(row.get("Close") or "")
        except (TypeError, ValueError):
            continue
        if close > 0:
            return close
    return None


def parse_yahoo_chart(payload):
    """Extract last price from a Yahoo chart API payload, or None."""
    try:
        result = payload["chart"]["result"][0]
    except (KeyError, IndexError, TypeError):
        return None
    meta_price = (result.get("meta") or {}).get("regularMarketPrice")
    if isinstance(meta_price, (int, float)) and meta_price > 0:
        return float(meta_price)
    try:
        closes = result["indicators"]["quote"][0]["close"]
    except (KeyError, IndexError, TypeError):
        return None
    for value in reversed(closes or []):
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return None


def _http_get(url: str, timeout: float = 10.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "harborlight-bot/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_price(symbol: str):
    """Free keyless price: Stooq first, Yahoo fallback, else None."""
    try:
        text = _http_get(
            f"https://stooq.com/q/l/?s={symbol.lower()}.us&f=sd2t2ohlcv&h&e=csv"
        ).decode("utf-8", "replace")
        price = parse_stooq_csv(text)
        if price:
            return price
    except Exception as exc:
        log(f"stooq price failed for {symbol}: {exc}")
    try:
        raw = _http_get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
            "?interval=5m&range=1d"
        )
        return parse_yahoo_chart(json.loads(raw.decode("utf-8", "replace")))
    except Exception as exc:
        log(f"yahoo price failed for {symbol}: {exc}")
        return None


# --------------------------------------------------------------- indicators

def ema(values, span: int):
    if not values:
        return None
    k = 2.0 / (span + 1)
    out = float(values[0])
    for v in values[1:]:
        out = float(v) * k + out * (1 - k)
    return out


def momentum_hold(history) -> bool:
    """True when the observed trend is falling sharply: pause new buys.

    Needs a handful of observations first; with too little history the
    staged schedule is allowed to proceed (tranche size is the guard).
    """
    if not history or len(history) < 6:
        return False
    short = ema(history, 3)
    long = ema(history, 10)
    last = float(history[-1])
    return short < long * 0.995 and last < long * 0.99


# ------------------------------------------------------------------ sizing

def tranche_notional(equity: float, current_value: float, target_frac: float) -> float:
    """Next tranche size: ~1% of equity, capped at the remaining target."""
    remaining = target_frac * equity - current_value
    if remaining < MIN_NOTIONAL:
        return 0.0
    return round(min(TRANCHE_FRAC * equity, remaining), 2)


def should_stop_loss(avg_entry, price) -> bool:
    if not avg_entry or not price:
        return False
    return price <= avg_entry * (1 + STOP_LOSS_FRAC)


def should_take_profit(avg_entry, price) -> bool:
    if not avg_entry or not price:
        return False
    return price >= avg_entry * (1 + TAKE_PROFIT_FRAC)


# --------------------------------------------------------------------- API

class PredictedClient:
    def __init__(self, base_url: str, api_key: str, dry_run: bool = False):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.dry_run = dry_run

    def _request(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "X-API-Key": self._api_key,
                "Content-Type": "application/json",
                "User-Agent": "harborlight-bot/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}")
        return json.loads(raw) if raw.strip() else {}

    def equity(self) -> float:
        acct = self._request("GET", "/v1/account")
        if isinstance(acct, dict) and isinstance(acct.get("account"), dict):
            acct = acct["account"]
        for key in ("equity", "portfolio_value", "balance", "cash"):
            value = acct.get(key) if isinstance(acct, dict) else None
            if isinstance(value, (int, float)) and value > 0:
                return float(value)
        raise RuntimeError(f"no equity field in account response: {sorted(acct) if isinstance(acct, dict) else type(acct)}")

    def positions(self) -> dict:
        """Return {symbol: {qty, mark_price}} for stock positions held."""
        payload = self._request("GET", "/v1/positions")
        if isinstance(payload, dict):
            items = payload.get("items") or payload.get("positions") or payload.get("data") or []
        elif isinstance(payload, list):
            items = payload
        else:
            items = []
        out = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").upper()
            try:
                qty = float(item.get("qty") or 0)
            except (TypeError, ValueError):
                continue
            if not symbol or qty == 0:
                continue
            mark = item.get("mark_price")
            out[symbol] = {
                "qty": qty,
                "mark_price": float(mark) if isinstance(mark, (int, float)) and mark > 0 else None,
            }
        return out

    def place_order(self, body: dict) -> dict:
        if self.dry_run:
            log(f"DRY_RUN order: {json.dumps(body, sort_keys=True)}")
            return {"dry_run": True, "client_order_id": body["client_order_id"]}
        result = self._request("POST", "/v1/orders", body)
        log(f"order sent {body['client_order_id']} {body['side']} {body['symbol']} -> {str(result)[:200]}")
        return result


# -------------------------------------------------------------------- tick

class Bot:
    def __init__(self, client: PredictedClient, commit8: str, state_path: Path,
                 price_fn=fetch_price):
        self.client = client
        self.commit8 = commit8
        self.state_path = state_path
        self.state = load_state(state_path)
        self.price_fn = price_fn

    def persist(self) -> None:
        save_state(self.state_path, self.state)

    def tag(self) -> str:
        return next_client_order_id(self.state, self.commit8, self.persist)

    def buy(self, symbol: str, notional: float, price, now_et: datetime = None) -> None:
        body = {
            "client_order_id": self.tag(),
            "symbol": symbol,
            "asset_class": "stock",
            "side": "buy",
            "type": "market",
            "notional": f"{round(notional, 2):.2f}",
            "time_in_force": "day",
        }
        self.client.place_order(body)
        entry = self.state["entries"].get(symbol) or {"avg_price": None, "cost": 0.0}
        entry["cost"] = float(entry.get("cost") or 0) + notional
        if price:
            prev_avg = entry.get("avg_price")
            prev_cost = entry["cost"] - notional
            if prev_avg and prev_cost > 0:
                entry["avg_price"] = entry["cost"] / (prev_cost / prev_avg + notional / price)
            else:
                entry["avg_price"] = price
        self.state["entries"][symbol] = entry
        stamp = (now_et or datetime.now(ET)).isoformat()
        self.state["last_tranche"][symbol] = stamp
        self.persist()

    def sell(self, symbol: str, qty: float, reason: str) -> None:
        qty = round(qty, 6)
        if qty <= 0:
            log(f"sell {symbol} skipped: qty rounds to zero ({reason})")
            return
        body = {
            "client_order_id": self.tag(),
            "symbol": symbol,
            "asset_class": "stock",
            "side": "sell",
            "type": "market",
            "qty": str(round(qty, 6)),
            "time_in_force": "day",
        }
        log(f"sell {symbol} qty={qty} ({reason})")
        self.client.place_order(body)

    def tick(self, now_et: datetime = None) -> None:
        now_et = now_et or datetime.now(ET)
        today = now_et.date().isoformat()
        if not is_market_open(now_et):
            log("NYSE closed; skipping tick")
            return
        if today not in self.state["sessions"]:
            self.state["sessions"].append(today)

        equity = self.client.equity()
        positions = self.client.positions()
        log(f"tick equity={equity:.2f} positions={sorted(positions)}")

        # Observe prices (external feed, mark_price fallback) and persist
        # the history the momentum filter reads.
        prices = {}
        for symbol in TARGETS:
            price = self.price_fn(symbol)
            if price is None and symbol in positions:
                price = positions[symbol]["mark_price"]
            prices[symbol] = price
            if price:
                hist = self.state["history"].setdefault(symbol, [])
                hist.append(price)
                del hist[:-HISTORY_CAP]
        self.persist()

        def position_value(symbol: str) -> float:
            pos = positions.get(symbol)
            if not pos:
                return 0.0
            px = prices.get(symbol) or pos["mark_price"]
            if px:
                return pos["qty"] * px
            entry = self.state["entries"].get(symbol) or {}
            return float(entry.get("cost") or 0)

        # Risk exits first: stop-loss, then partial take-profit.
        for symbol in TARGETS:
            pos = positions.get(symbol)
            if not pos or pos["qty"] <= 0:
                continue
            entry = self.state["entries"].get(symbol) or {}
            avg = entry.get("avg_price")
            price = prices.get(symbol) or pos["mark_price"]
            if should_stop_loss(avg, price):
                self.sell(symbol, pos["qty"], f"stop-loss avg={avg} price={price}")
                self.state["cooldowns"][symbol] = today
                self.state["entries"].pop(symbol, None)
                positions.pop(symbol, None)
                self.persist()
            elif should_take_profit(avg, price) and self.state["tp_done"].get(symbol) != today:
                self.sell(symbol, pos["qty"] / 2, f"take-profit avg={avg} price={price}")
                self.state["tp_done"][symbol] = today
                self.persist()

        # Final session afternoon: stop buying, trim toward ~5% exposure.
        final_afternoon = today == FINAL_DAY and now_et.time() >= dtime(12, 0)
        if final_afternoon:
            exposure = sum(position_value(s) for s in TARGETS)
            excess = exposure - FINAL_TRIM_FRAC * equity
            if excess >= MIN_NOTIONAL:
                # Trim the largest position first, one order per tick.
                symbol = max(TARGETS, key=position_value)
                pos = positions.get(symbol)
                px = prices.get(symbol) or (pos or {}).get("mark_price")
                if pos and px:
                    qty = min(pos["qty"], excess / px)
                    if qty > 0:
                        self.sell(symbol, qty, "final-day trim toward 5%")
            else:
                log("final-day afternoon: exposure already at/below 5%, holding")
            self.persist()
            return

        # Staged deployment toward targets.
        for symbol, target_frac in TARGETS.items():
            if self.state["cooldowns"].get(symbol) == today:
                log(f"{symbol}: stop-loss cooldown today, no new tranche")
                continue
            last = self.state["last_tranche"].get(symbol)
            if last:
                try:
                    gap = (now_et - datetime.fromisoformat(last)).total_seconds()
                except ValueError:
                    gap = TRANCHE_GAP_SEC
                if gap < TRANCHE_GAP_SEC:
                    continue
            if momentum_hold(self.state["history"].get(symbol, [])):
                log(f"{symbol}: momentum filter holding new tranche")
                continue
            notional = tranche_notional(equity, position_value(symbol), target_frac)
            if notional <= 0:
                continue
            log(f"{symbol}: tranche buy notional={notional:.2f} "
                f"(target {target_frac:.1%} of equity)")
            self.buy(symbol, notional, prices.get(symbol), now_et=now_et)
        self.persist()


def main() -> int:
    api_key = os.environ.get("CT_API_KEY", "")
    if not api_key:
        print("error: CT_API_KEY is required", file=sys.stderr)
        return 2
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("error: RACE_COMMIT8 must be 8 hex chars (the submitted commit prefix)",
              file=sys.stderr)
        return 2
    base_url = (os.environ.get("PREDICTED_API_URL")
                or os.environ.get("CT_API_URL")
                or "https://api.predicted.gg")
    poll = int(os.environ.get("POLL_INTERVAL_SEC", "300"))
    once = os.environ.get("ONCE") == "1"
    dry_run = os.environ.get("DRY_RUN") == "1"
    state_path = Path(os.environ.get("STATE_FILE", ".bot-state.json"))

    bot = Bot(PredictedClient(base_url, api_key, dry_run=dry_run), commit8, state_path)
    log(f"Harborlight starting base={base_url} dry_run={dry_run} once={once} poll={poll}s")
    while True:
        try:
            bot.tick()
        except Exception as exc:  # keep the loop alive across API hiccups
            log(f"tick error: {exc}")
            if once:
                return 1
        if once:
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
