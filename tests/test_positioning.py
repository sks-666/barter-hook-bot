"""arbbot/positioning.py: real or fake moves from open interest, crowding from the long / short ratios and funding."""
import unittest

from arbbot.positioning import analyse, view

P = 300_000                                 # 5 minutes in ms


def series(prices, ois, crowd=60.0, top=60.0, taker=1.0, live_price=None, live_oi=None):
    """trading_data rows (newest first) and klines for the given price / OI paths (oldest first); the last price / OI
    is the live one (as the panel reads them)."""
    n = len(prices) - 1
    rows, kl = [], []
    for i in range(n):
        ts = 1_000 * P + i * P
        c = crowd[i] if isinstance(crowd, list) else crowd
        rows.append(dict(ts=ts, oi=ois[i], oi_usd=ois[i] * prices[i], long_pct=c, top_pos_long_pct=top,
                         taker_ratio=taker[i] if isinstance(taker, list) else taker))
        kl.append([ts, prices[i], prices[i], prices[i], prices[i], 1, 1, 1])
    return rows[::-1], kl, (live_price or prices[-1]), (live_oi or ois[-1])


def flat(n=18, p=100.0, oi=1000.0, wiggle=0.001):
    """A history swinging +-wiggle in blocks of 6 periods: the usual 6-period move is about 2 x wiggle."""
    return [p * (1 + wiggle * (-1) ** (i // 6)) for i in range(n)], [oi * (1 + wiggle * (-1) ** (i // 6)) for i in range(n)]


def run(prices, ois, funding=0.0001, **kw):
    rows, kl, px, oi = series(prices, ois, **kw)
    return analyse(rows, kl, px, oi, funding, "5m")


def tail(p0, oi0, dp, doi, n=7):
    """n points moving the price by dp% and the OI by doi% in total."""
    return [p0 * (1 + dp / 100 * (i + 1) / n) for i in range(n)], [oi0 * (1 + doi / 100 * (i + 1) / n) for i in range(n)]


class Quadrants(unittest.TestCase):
    def case(self, dp, doi, **kw):
        hp, ho = flat()
        hp, ho = [110.0, 90.0] + hp, [1000.0, 1000.0] + ho          # an older high and low: no new extreme here
        tp, to = tail(hp[-1], ho[-1], dp, doi)
        return run(hp + tp, ho + to, **kw)

    def test_new_longs_are_real_up(self):
        d = self.case(+2, +3)
        self.assertEqual((d["quadrant"], d["verdict"]["tag"]), ("new_longs", "REAL UP"))

    def test_shorts_closing_is_fake_up(self):
        d = self.case(+2, -3)
        self.assertEqual((d["quadrant"], d["verdict"]["tag"], d["verdict"]["tone"]), ("short_cover", "FAKE UP?", "warn"))
        self.assertIn("shorts", d["verdict"]["why"])

    def test_new_shorts_are_real_down(self):
        d = self.case(-2, +3)
        self.assertEqual((d["quadrant"], d["verdict"]["tag"]), ("new_shorts", "REAL DOWN"))

    def test_longs_closing_is_fake_down(self):
        d = self.case(-2, -3)
        self.assertEqual((d["quadrant"], d["verdict"]["tag"]), ("long_exit", "FAKE DOWN?"))

    def test_flat_price_with_oi_rising_is_loading(self):
        self.assertEqual(self.case(0, +3)["verdict"]["tag"], "LOADING")

    def test_noise_is_quiet(self):
        self.assertEqual(self.case(0.05, 0.05)["verdict"]["tag"], "QUIET")

    def test_a_move_must_beat_the_usual_move(self):
        """On a wild coin (5% swings each period) a 2% move with OI +3% is noise."""
        hp, ho = flat(wiggle=0.05)
        tp, to = tail(hp[-1], ho[-1], 2, 3)
        self.assertEqual(run(hp + tp, ho + to)["quadrant"], "quiet")


class FakeMoves(unittest.TestCase):
    def test_new_high_with_oi_falling_is_a_fake_breakout(self):
        hp, ho = flat()
        tp, to = tail(hp[-1], ho[-1], 3, -3)
        d = run(hp + tp, ho + to)
        self.assertTrue(d["new_high"])
        self.assertEqual(d["verdict"]["tag"], "FAKE BREAKOUT?")
        self.assertTrue(any(c["ok"] is False and "breakout" in c["text"] for c in d["checks"]))

    def test_new_low_with_oi_falling_is_a_fake_breakdown(self):
        hp, ho = flat()
        tp, to = tail(hp[-1], ho[-1], -3, -3)
        self.assertEqual(run(hp + tp, ho + to)["verdict"]["tag"], "FAKE BREAKDOWN?")

    def test_new_high_with_oi_rising_is_confirmed(self):
        hp, ho = flat()
        tp, to = tail(hp[-1], ho[-1], 3, 3)
        d = run(hp + tp, ho + to)
        self.assertEqual(d["verdict"]["tag"], "REAL UP")
        self.assertTrue(any(c["ok"] is True and "breakout with new positions" in c["text"] for c in d["checks"]))

    def test_sellers_hitting_a_rising_price_is_absorption(self):
        hp, ho = flat()
        tp, to = tail(hp[-1], ho[-1], 2, 3)
        d = run(hp + tp, ho + to, taker=0.8)
        self.assertTrue(any(c["ok"] is False and "absorbing" in c["text"] for c in d["checks"]))


class Crowding(unittest.TestCase):
    def quiet(self, **kw):
        hp, ho = flat()
        return run(hp + [hp[-1]] * 7, ho + [ho[-1]] * 7, **kw)

    def test_crowded_longs_with_big_money_against_them_is_a_long_trap(self):
        d = self.quiet(crowd=75.0, top=60.0)
        self.assertEqual(d["verdict"]["tag"], "LONG TRAP RISK")
        self.assertEqual(d["gap"], -15.0)

    def test_retail_long_as_usual_is_not_a_trap(self):
        """70%+ long with the top traders close by: normal on BTC, no trap."""
        self.assertEqual(self.quiet(crowd=72.0, top=66.0)["verdict"]["tag"], "QUIET")

    def test_high_funding_is_a_long_trap(self):
        self.assertEqual(self.quiet(funding=0.0005, crowd=60.0, top=58.0)["verdict"]["tag"], "LONG TRAP RISK")

    def test_crowded_shorts_with_big_money_long_is_a_squeeze_risk(self):
        self.assertEqual(self.quiet(crowd=35.0, top=50.0)["verdict"]["tag"], "SHORT SQUEEZE RISK")

    def test_negative_funding_is_flagged(self):
        d = self.quiet(funding=-0.0003)
        self.assertTrue(any(c["ok"] is False and "shorts pay" in c["text"] for c in d["checks"]))
        self.assertAlmostEqual(d["funding_pct"], -0.03)

    def test_the_crowd_buying_the_dip_is_flagged(self):
        hp, ho = flat()
        tp, to = tail(hp[-1], ho[-1], -2, 3)
        crowd = [60.0] * (len(hp) + 6)
        crowd[-6:] = [61, 62, 63, 64, 65, 66]
        d = run(hp + tp, ho + to, crowd=crowd)
        self.assertTrue(any("buying the dip" in c["text"] for c in d["checks"]))


class Shape(unittest.TestCase):
    def test_too_little_history(self):
        d = run([100, 101, 102], [10, 11, 12])
        self.assertEqual(d["verdict"]["tag"], "NO DATA")

    def test_series_for_the_sparklines(self):
        hp, ho = flat()
        d = run(hp + hp[:7], ho + ho[:7])
        self.assertEqual(len(d["series"]["price"]), len(hp) + 7)            # history + the live point
        self.assertEqual(d["series"]["ts"][-1], None)
        self.assertEqual(d["window_label"], "30 min")


class FakeMarket:
    def check_symbol(self, s):
        return s.upper()

    async def trading_data(self, sym, period):
        self.period = period
        rows, _, _, _ = series(*flat(), crowd=60.0, top=60.0)
        return {"rows": rows}

    async def klines(self, sym, period):
        return series(*flat())[1]

    async def info(self, sym):
        return {"last": 100.0, "open_interest": 1000.0, "open_interest_usd": 1e5, "funding_rate": 0.0001,
                "next_funding": 123}


class View(unittest.IsolatedAsyncioTestCase):
    async def test_the_chart_timeframe_picks_binances_period(self):
        m = FakeMarket()
        d = await view(m, "btcusdt", "1m")
        self.assertEqual((m.period, d["period"], d["symbol"], d["next_funding"]), ("5m", "5m", "BTCUSDT", 123))
        self.assertIn("not advice", d["note"])
        with self.assertRaises(ValueError):
            await view(m, "BTCUSDT", "3m")


class Routes(unittest.IsolatedAsyncioTestCase):
    """GET /api/market/positioning and the guide page /heatmap/guide."""
    async def asyncSetUp(self):
        from pathlib import Path
        from types import SimpleNamespace

        from aiohttp.test_utils import TestClient, TestServer

        from arbbot.server import Dashboard
        cfg = SimpleNamespace(server=SimpleNamespace(host="127.0.0.1", port=1), feed=SimpleNamespace(interval_s=1.0))
        self.dash = Dashboard(SimpleNamespace(swing=None), cfg, Path("web"), market=FakeMarket())
        server = TestServer(self.dash.make_app())
        await server.start_server()
        self.dash.allowed_hosts.add(f"127.0.0.1:{server.port}")
        self.client = TestClient(server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_positioning(self):
        r = await self.client.get("/api/market/positioning?symbol=BTCUSDT&interval=1h")
        self.assertEqual(r.status, 200)
        self.assertEqual((await r.json())["period"], "1h")
        r = await self.client.get("/api/market/positioning?symbol=BTCUSDT&interval=3m")
        self.assertEqual(r.status, 400)

    async def test_the_guide_page(self):
        r = await self.client.get("/heatmap/guide")
        self.assertEqual(r.status, 200)
        html = await r.text()
        self.assertIn("How to read the Crowd panel", html)
        self.assertIn("Not advice", html)


if __name__ == "__main__":
    unittest.main()
