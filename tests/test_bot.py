import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bind
import bot
import main as sandbox_main


def et(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=bot.ET)


class TestBindNonce(unittest.TestCase):
    def test_format(self):
        nonce = bind.bind_nonce("predicted-stocks-week-01", "acct-1", "agent-1")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")

    def test_deterministic_and_sensitive(self):
        a = bind.bind_nonce("predicted-stocks-week-01", "acct-1", "agent-1")
        b = bind.bind_nonce("predicted-stocks-week-01", "acct-1", "agent-1")
        c = bind.bind_nonce("predicted-stocks-week-01", "acct-1", "agent-2")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)


class TestTagging(unittest.TestCase):
    def test_monotonic_and_persisted(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "state.json"
            state = bot.default_state()
            tags = [
                bot.next_client_order_id(state, "abcd1234",
                                         lambda: bot.save_state(path, state))
                for _ in range(3)
            ]
            self.assertEqual(tags, ["mf1.abcd1234.1", "mf1.abcd1234.2",
                                    "mf1.abcd1234.3"])
            # Reload from disk: counter must continue, never reset.
            reloaded = bot.load_state(path)
            nxt = bot.next_client_order_id(
                reloaded, "abcd1234", lambda: bot.save_state(path, reloaded))
            self.assertEqual(nxt, "mf1.abcd1234.4")


class TestSessionCalendar(unittest.TestCase):
    def test_race_sessions(self):
        self.assertTrue(bot.is_market_open(et(2026, 12, 23, 10)))    # Wed open
        self.assertFalse(bot.is_market_open(et(2026, 12, 23, 9, 29)))
        self.assertTrue(bot.is_market_open(et(2026, 12, 24, 12, 59)))  # early close day
        self.assertFalse(bot.is_market_open(et(2026, 12, 24, 13, 0)))
        self.assertFalse(bot.is_market_open(et(2026, 12, 25, 11)))    # Christmas
        self.assertFalse(bot.is_market_open(et(2026, 12, 26, 11)))    # Saturday
        self.assertFalse(bot.is_market_open(et(2026, 12, 27, 11)))    # Sunday
        self.assertTrue(bot.is_market_open(et(2026, 12, 28, 15, 59)))
        self.assertFalse(bot.is_market_open(et(2026, 12, 30, 16, 0)))


class TestSizingAndRisk(unittest.TestCase):
    def test_tranche_cap(self):
        # 1% of 10k equity, capped by remaining target.
        self.assertEqual(bot.tranche_notional(10_000, 0, 0.04), 100.0)
        self.assertEqual(bot.tranche_notional(10_000, 350, 0.04), 50.0)
        self.assertEqual(bot.tranche_notional(10_000, 400, 0.04), 0.0)
        self.assertEqual(bot.tranche_notional(10_000, 399.5, 0.04), 0.0)

    def test_targets_sum_to_ten_percent(self):
        self.assertAlmostEqual(sum(bot.TARGETS.values()), 0.10)

    def test_stop_loss_and_take_profit(self):
        self.assertTrue(bot.should_stop_loss(100.0, 97.5))
        self.assertTrue(bot.should_stop_loss(100.0, 97.0))
        self.assertFalse(bot.should_stop_loss(100.0, 98.0))
        self.assertFalse(bot.should_stop_loss(None, 50.0))
        self.assertTrue(bot.should_take_profit(100.0, 103.0))
        self.assertFalse(bot.should_take_profit(100.0, 102.0))

    def test_momentum_hold(self):
        falling = [100, 100, 99, 98, 97, 96, 95, 94, 93, 92]
        flat = [100] * 10
        self.assertTrue(bot.momentum_hold(falling))
        self.assertFalse(bot.momentum_hold(flat))
        self.assertFalse(bot.momentum_hold([100, 90]))  # too little history


class TestPriceParsers(unittest.TestCase):
    def test_stooq(self):
        text = ("Symbol,Date,Time,Open,High,Low,Close,Volume\n"
                "SPY.US,2026-12-23,15:00:00,600,605,599,603.25,12345\n")
        self.assertEqual(bot.parse_stooq_csv(text), 603.25)
        self.assertIsNone(bot.parse_stooq_csv("Symbol,Close\nSPY.US,N/D\n"))
        self.assertIsNone(bot.parse_stooq_csv("garbage"))

    def test_yahoo(self):
        payload = {"chart": {"result": [{
            "meta": {"regularMarketPrice": 210.5},
            "indicators": {"quote": [{"close": [200.0, None, 210.5]}]},
        }]}}
        self.assertEqual(bot.parse_yahoo_chart(payload), 210.5)
        payload2 = {"chart": {"result": [{
            "meta": {},
            "indicators": {"quote": [{"close": [200.0, None]}]},
        }]}}
        self.assertEqual(bot.parse_yahoo_chart(payload2), 200.0)
        self.assertIsNone(bot.parse_yahoo_chart({"chart": {"result": None}}))


class FakeClient:
    def __init__(self, equity=10_000, positions=None):
        self._equity = equity
        self._positions = positions or {}
        self.orders = []

    def equity(self):
        return self._equity

    def positions(self):
        return dict(self._positions)

    def place_order(self, body):
        self.orders.append(body)
        return {"ok": True}


class TestTick(unittest.TestCase):
    def make_bot(self, td, client, price=100.0):
        return bot.Bot(client, "abcd1234", Path(td) / "state.json",
                       price_fn=lambda sym: price)

    def test_first_tick_buys_one_tranche_per_symbol_tagged(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeClient()
            b = self.make_bot(td, client)
            b.tick(et(2026, 12, 23, 10))
            self.assertEqual(len(client.orders), 4)
            for i, order in enumerate(client.orders, start=1):
                self.assertEqual(order["client_order_id"], f"mf1.abcd1234.{i}")
                self.assertEqual(order["asset_class"], "stock")
                self.assertEqual(order["side"], "buy")
                self.assertEqual(order["notional"], "100.00")  # 1% of 10k, decimal string
            # Immediate second tick: tranche gap blocks re-buys.
            b.tick(et(2026, 12, 23, 10, 5))
            self.assertEqual(len(client.orders), 4)

    def test_closed_session_no_orders(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeClient()
            self.make_bot(td, client).tick(et(2026, 12, 25, 11))
            self.assertEqual(client.orders, [])

    def test_stop_loss_sells_all_and_cools_down(self):
        with tempfile.TemporaryDirectory() as td:
            client = FakeClient(positions={
                "SPY": {"qty": 2.0, "mark_price": 97.0}})
            b = self.make_bot(td, client, price=97.0)
            b.state["entries"]["SPY"] = {"avg_price": 100.0, "cost": 200.0}
            b.tick(et(2026, 12, 23, 10))
            sells = [o for o in client.orders if o["side"] == "sell"]
            self.assertEqual(len(sells), 1)
            self.assertEqual(sells[0]["symbol"], "SPY")
            self.assertEqual(sells[0]["qty"], "2.0")
            buys = [o["symbol"] for o in client.orders if o["side"] == "buy"]
            self.assertNotIn("SPY", buys)  # cooldown rest of session


class TestSandboxCopy(unittest.TestCase):
    def test_byte_identical_two_runs(self):
        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "bot"
            out_dir = Path(td) / "output"
            src_dir.mkdir()
            payload = b'{"handle": "x", "order": "mf1:abc", "receipt": {}}\n'
            (src_dir / "PREDICTED.json").write_bytes(payload)
            first = sandbox_main.copy_predicted(src_dir, out_dir).read_bytes()
            second = sandbox_main.copy_predicted(src_dir, out_dir).read_bytes()
            self.assertEqual(first, payload)
            self.assertEqual(first, second)


class TestBindDryRunCli(unittest.TestCase):
    def test_dry_run_prints_nonce_only(self):
        env = dict(os.environ, MAKEFUN_ACCOUNT_ID="acct-1",
                   PREDICTED_AGENT_ID="agent-1")
        env.pop("CT_API_KEY", None)
        proc = subprocess.run(
            [sys.executable, str(ROOT / "bind.py"), "--dry-run"],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertRegex(proc.stdout.strip(), r"^mf1:[a-z2-7]{40}$")


if __name__ == "__main__":
    unittest.main()
