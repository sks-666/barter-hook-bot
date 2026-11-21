"""Telegram alerts when a watched coin's support / resistance plan turns tradeable (arbbot/levels_alerts.py)."""
import tempfile
import unittest
from pathlib import Path

from arbbot.levels_alerts import MAX_COINS, LevelsAlerts, message


def plan(side="short", entry=59_314.4):
    return {"status": "ok", "side": side, "entry": entry, "stop": entry + 300, "tp1": entry - 700, "tp2": None,
            "rr": 2.02, "rr2": None, "fee_share": 0.12, "fill": "fills only if price rallies +0.60% to 59314.4",
            "zone": {"name": "R1", "lo": entry, "hi": entry + 86, "score": 2.4},
            "edge": {"held": 70, "plain": 55, "n": 40}, "flags": ["counter-trend: 1d RSI 17.5 oversold against this short"]}


class Alerts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now, self.sent = [1000.0], []
        self.frames = {"BTCUSDT": [{"tf": "1h", "lean": "short", "rsi": 35.0, "plan": {"status": "chop"}}]}
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "la.json"

    def tearDown(self):
        self.tmp.cleanup()

    def make(self):
        async def view(sym):
            if sym not in self.frames:
                raise ValueError("unknown coin")
            return {"frames": self.frames[sym]}
        return LevelsAlerts(self.sent.append, self.path, clock=lambda: self.now[0], view=view)

    def set_plan(self, p):
        self.frames["BTCUSDT"][0]["plan"] = p

    async def test_switch_on_is_quiet_then_a_new_plan_is_sent_once(self):
        a = self.make()
        await a.set_symbol("btcusdt", True)
        self.assertEqual(a.symbols, ["BTCUSDT"])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("No tradeable plan right now", self.sent[0])
        self.set_plan(plan())
        await a.step()
        self.assertEqual(len(self.sent), 2)
        m = self.sent[1]
        for bit in ("S/R PLAN · 1h · ▼ SHORT BTCUSDT", "Limit 59,314.4 at R1", "fills only if price rallies",
                    "net R:R 2.02", "⚠ counter-trend", "Not advice"):
            self.assertIn(bit, m)
        await a.step()                                           # still ok: no repeat
        self.assertEqual(len(self.sent), 2)

    async def test_already_ok_at_switch_on_is_listed_not_sent(self):
        self.set_plan(plan())
        a = self.make()
        now = await a.set_symbol("BTCUSDT", True)
        self.assertEqual([f["tf"] for f in now], ["1h"])
        self.assertIn("Plans now: 1h ▼", self.sent[0])
        await a.step()
        self.assertEqual(len(self.sent), 1)

    async def test_flicker_within_a_candle_is_not_repeated(self):
        a = self.make()
        await a.set_symbol("BTCUSDT", True)
        self.set_plan(plan()); await a.step()
        self.set_plan({"status": "chop"}); await a.step()
        self.now[0] += 600
        self.set_plan(plan()); await a.step()                    # back within the hour: quiet
        self.assertEqual(len(self.sent), 2)
        self.set_plan({"status": "wait"}); await a.step()
        self.now[0] += 3600
        self.set_plan(plan()); await a.step()                    # left ok, a candle later: sent again
        self.assertEqual(len(self.sent), 3)

    async def test_a_side_flip_is_a_new_plan(self):
        a = self.make()
        await a.set_symbol("BTCUSDT", True)
        self.set_plan(plan()); await a.step()
        self.set_plan(plan("long", 58_000.0)); await a.step()
        self.assertEqual(len(self.sent), 3)
        self.assertIn("▲ LONG", self.sent[2])

    async def test_no_edge_and_other_statuses_are_not_sent(self):
        a = self.make()
        await a.set_symbol("BTCUSDT", True)
        for st in ("no edge", "skip-fees", "wait", "chop"):
            self.set_plan(dict(plan(), status=st)); await a.step()
        self.assertEqual(len(self.sent), 1)

    async def test_saved_off_and_limits(self):
        a = self.make()
        await a.set_symbol("BTCUSDT", True)
        self.assertEqual(self.make().symbols, ["BTCUSDT"])       # remembered
        await a.set_symbol("BTCUSDT", False)
        self.assertEqual(self.make().symbols, [])
        self.assertIn("OFF", self.sent[-1])
        with self.assertRaises(ValueError):
            await a.set_symbol("NOPEUSDT", True)                 # its levels cannot be read: not saved
        self.assertEqual(a.symbols, [])
        with self.assertRaises(ValueError):
            await a.set_symbol("BTCUSDT", "yes")
        for i in range(MAX_COINS):
            self.frames[f"C{i}USDT"] = []
            await a.set_symbol(f"C{i}USDT", True)
        with self.assertRaisesRegex(ValueError, "at most"):
            await a.set_symbol("BTCUSDT", True)

    def test_message_with_two_targets(self):
        p = dict(plan(), tp2=58_000.0, rr2=3.1)
        m = message("BTCUSDT", {"tf": "4h", "lean": "short", "rsi": 24.6, "plan": p}, "REAL MONEY bot")
        self.assertIn("TP2 58,000.0", m)
        self.assertIn("net R:R 2.02 / 3.1", m)
        self.assertIn("REAL MONEY bot", m)


if __name__ == "__main__":
    unittest.main()


class Routes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from types import SimpleNamespace

        from aiohttp.test_utils import TestClient, TestServer

        from arbbot.server import Dashboard

        class Market:
            def check_symbol(self, s):
                if not s.endswith("USDT"):
                    raise ValueError("symbol must look like BTCUSDT")
                return s
        self.sent = []

        async def view(sym):
            return {"frames": []}
        self.la = LevelsAlerts(self.sent.append, None, view=view)
        cfg = SimpleNamespace(server=SimpleNamespace(host="127.0.0.1", port=1), feed=SimpleNamespace(interval_s=1.0))
        self.dash = Dashboard(SimpleNamespace(swing=None), cfg, Path("web"), market=Market(), levels_alerts=self.la)
        self.la.view_fn = view                                    # the dashboard's own levels need Binance
        server = TestServer(self.dash.make_app())
        await server.start_server()
        self.dash.allowed_hosts.add(f"127.0.0.1:{server.port}")
        self.client = TestClient(server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_switch_needs_the_token_and_a_coin(self):
        r = await self.client.post("/api/levels-alerts", json={"symbol": "BTCUSDT", "on": True})
        self.assertEqual(r.status, 403)
        h = {"X-Token": self.dash.token}
        r = await self.client.post("/api/levels-alerts", json={"symbol": "BTC", "on": True}, headers=h)
        self.assertEqual(r.status, 400)
        r = await self.client.post("/api/levels-alerts", json={"symbol": "BTCUSDT", "on": True}, headers=h)
        self.assertEqual((r.status, (await r.json())["symbols"]), (200, ["BTCUSDT"]))
        self.assertEqual((await (await self.client.get("/api/levels-alerts")).json())["symbols"], ["BTCUSDT"])
