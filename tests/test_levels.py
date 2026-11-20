import asyncio
import math
import random
import struct
import unittest

from arbbot import levels as L

H = 3_600_000


def candles(n=300, p=100.0, drift=0.0, seed=1, t0=1_700_000_000_000, step=H):
    random.seed(seed)
    out = []
    for i in range(n):
        o = p
        p *= math.exp(random.gauss(drift, 0.004))
        h, lo = max(o, p) * (1 + abs(random.gauss(0, 0.002))), min(o, p) * (1 - abs(random.gauss(0, 0.002)))
        v = random.uniform(50, 150)
        out.append([t0 + i * step, o, h, lo, p, v, v * p, v * p / 2])
    return out


class Indicators(unittest.TestCase):
    def test_rsi_extremes(self):
        self.assertEqual(L.rsi([float(i) for i in range(30)])[-1], 100.0)
        self.assertLess(L.rsi([float(30 - i) for i in range(30)])[-1], 1.0)
        self.assertIsNone(L.rsi([1.0] * 10)[5])

    def test_vwap_resets_each_utc_day(self):
        k = [[0, 1, 11, 9, 10, 1, 10, 5], [3_600_000, 1, 21, 19, 20, 1, 20, 10], [86_400_000, 1, 31, 29, 30, 1, 30, 15]]
        vw, sd = L.vwap(k, "1h")
        self.assertAlmostEqual(vw[1], 15.0)
        self.assertAlmostEqual(sd[1], 5.0)
        self.assertAlmostEqual(vw[2], 30.0)              # the new day starts over

    def test_session_anchors(self):
        t = 1_700_000_000_000                             # 2023-11-14 (a Tuesday) 22:13 UTC
        self.assertEqual(L.session_start(t, "1h"), 1_699_920_000_000)
        self.assertEqual(L.session_start(t, "4h"), 1_699_833_600_000)    # Monday 2023-11-13
        self.assertEqual(L.session_start(t, "1d"), 1_698_796_800_000)    # 2023-11-01

    def test_profile_poc_at_the_busy_price(self):
        k = [[i, 100, 101, 99, 100, 1, 1000.0, 0] for i in range(50)]
        k += [[i, 120, 121, 119, 120, 1, 10.0, 0] for i in range(50, 60)]
        vp = L.profile(k)
        self.assertLess(abs(vp["poc"] - 100), 1.0)
        self.assertTrue(vp["val"] <= 100 <= vp["vah"])

    def test_pivots(self):
        k = [[i, 0, h, h - 1, h - 0.5, 1, 1, 0] for i, h in enumerate([1, 2, 3, 9, 3, 2, 1, 2, 3])]
        self.assertIn((3, 9, "high"), L.pivots(k))

    def test_round_levels(self):
        r = L.round_levels(59_466.0, 2000)
        self.assertIn(59_000.0, r)
        self.assertIn(60_000.0, r)


class Zones(unittest.TestCase):
    def test_merge_near_candidates_and_cap_one_source(self):
        c = [(100.0, "pivot", 1.0, "swing low"), (100.1, "ema50", 0.9, "EMA 50"), (105.0, "pivot", 1.0, "swing high")]
        c += [(100.05, "wall", 2.0, "heatmap wall", 5e6)] * 5          # five walls: their score is capped
        zs = L.zones(c, 102.0, 1.0)
        self.assertEqual(len(zs), 2)
        z = zs[0]
        self.assertAlmostEqual(z["score"], 1.0 + 0.9 + L.CAP)
        self.assertEqual(z["wall_usd"], 25_000_000)
        self.assertTrue(any(w.startswith("heatmap wall ×5 ($25.0M)") for w in z["why"]))

    def test_zone_width_is_capped(self):
        c = [(100.0 + 0.25 * i, "pivot", 1.0, "swing low") for i in range(10)]   # a chain, each step under the merge gap
        for z in L.zones(c, 110.0, 1.0):
            self.assertLessEqual(z["hi"] - z["lo"], L.MAX_ZONE_ATR + 2 * L.MIN_HALF_ATR + 1e-9)

    def test_split_supports_below_resistances_above(self):
        zs = L.zones([(95.0, "poc", 3.0, "POC"), (105.0, "poc", 3.0, "POC")], 100.0, 1.0)
        sup, res = L.split(zs, 100.0)
        self.assertEqual([round(z["mid"]) for z in sup], [95])
        self.assertEqual([round(z["mid"]) for z in res], [105])


class Plans(unittest.TestCase):
    def setUp(self):
        z = lambda lo, hi, s=70: {"lo": lo, "hi": hi, "mid": (lo + hi) / 2, "strength": s, "why": ["x"]}   # noqa: E731
        self.sup, self.res = [z(98, 99), z(95, 96)], [z(103, 104), z(108, 109)]

    def test_long_limit_at_support_stop_under_targets_at_resistances(self):
        p = L.plan("long", 100.0, self.sup, self.res, 2.0)
        self.assertEqual((p["type"], p["entry"], p["stop"], p["tp1"], p["tp2"]), ("limit", 99, 98 - 0.5, 103, 108))
        self.assertAlmostEqual(p["rr"], 4 / 1.5, places=2)
        self.assertTrue(p["ok"])

    def test_short_mirror(self):
        p = L.plan("short", 100.0, self.sup, self.res, 2.0)
        self.assertEqual((p["entry"], p["stop"], p["tp1"], p["tp2"]), (103, 104.5, 99, 96))

    def test_low_reward_is_wait(self):
        p = L.plan("long", 100.0, self.sup, [{"lo": 100.2, "hi": 100.5, "mid": 100.3, "strength": 50, "why": []}], 2.0)
        self.assertFalse(p["ok"])
        self.assertIn("wait", p["why"])

    def test_inside_a_zone_long_only_in_its_lower_half(self):
        z = {"lo": 99, "hi": 101, "mid": 100, "strength": 80, "why": ["x"]}
        lo = L.plan("long", 99.5, [z, self.sup[1]], self.res, 1.0)
        self.assertEqual((lo["type"], lo["entry"]), ("market", 99.5))
        hi = L.plan("long", 100.6, [z, self.sup[1]], self.res, 1.0)
        self.assertEqual((hi["type"], hi["entry"]), ("limit", 96))      # the upper half: the next support instead

    def test_no_zone(self):
        self.assertFalse(L.plan("long", 100.0, [], self.res, 1.0)["ok"])


class Book(unittest.TestCase):
    def test_top_walls_each_side(self):
        bands = {float(p): (1e6, 1.0) for p in range(90, 111)}
        bands[95.0], bands[107.0], bands[108.0] = (9e6, 1.0), (20e6, 0.2), (8e6, 1.0)
        w = L.book_candidates(bands, "5m", "heatmap wall", 100.0)
        self.assertEqual(sorted(x[0] for x in w), [95.0, 107.0, 108.0])
        held, pulled = next(x for x in w if x[0] == 108.0), next(x for x in w if x[0] == 107.0)
        self.assertGreater(held[2] / math.log(8, L.WALL_X), pulled[2] / min(math.log(20, L.WALL_X), 2.5))

    def test_recorded_bands_average_and_persistence(self):
        class Rec:
            step = 10.0
            cols = []
        vals = [1.0] * 20
        for t in range(4):
            v = list(vals)
            v[5] = 50.0 if t < 3 else 1.0                                   # a wall 3 columns out of 4
            Rec.cols.append((1000.0 + t, 100, struct.pack("<20e", *v), 0.0))
        b = L.recorded_bands(Rec, 60, 1004.0)
        u, held = b[1055.0]
        self.assertAlmostEqual(held, 0.75)
        self.assertAlmostEqual(u, (50 * 3 + 1) / 4 * 1000)


class ReadAndCheck(unittest.TestCase):
    def test_read_tf_shape(self):
        kl = candles()
        f = L.read_tf("1h", kl, kl[-1][4], [], 0.3)
        for k in ("supports", "resistances", "long", "short", "rsi", "bias", "lean", "check", "vwap", "atr"):
            self.assertIn(k, f)
        self.assertTrue(all(z["lo"] <= f["price"] for z in f["supports"]))
        self.assertTrue(all(z["hi"] >= f["price"] for z in f["resistances"]))
        if f["plan"]:
            self.assertTrue(f["plan"]["ok"])

    def test_candidates_never_see_the_future(self):
        kl = candles()
        a = L.kline_candidates(kl, "1h", 200)
        b = L.kline_candidates(kl[:200] + [[0, 1, 1e9, 1e-9, 1, 1e9, 1e9, 0]] * 100, "1h", 200)
        self.assertEqual(a, b)

    def test_check_counts(self):
        c = L.check(candles(300, seed=3), "1h")
        self.assertGreater(c["support_n"] + c["resistance_n"], 0)
        for k in ("support_held", "resistance_held", "plain_support_held", "plain_resistance_held"):
            self.assertTrue(c[k] is None or 0 <= c[k] <= 100)


class FakeMarket:
    def __init__(self):
        self.calls = 0

    def check_symbol(self, s):
        if not s.endswith("USDT"):
            raise ValueError("symbol must look like BTCUSDT")
        return s

    async def klines(self, sym, tf):
        self.calls += 1
        return candles(300, step=L.TF_S[tf] * 1000, seed=len(tf))

    async def depth(self, sym, limit):
        return {"bids": [[99.9 - i * 0.01, 5.0] for i in range(200)], "asks": [[100.1 + i * 0.01, 5.0] for i in range(200)]}


class View(unittest.TestCase):
    def test_view_all_timeframes_and_cache(self):
        m = FakeMarket()
        lv = L.Levels(m, clock=lambda: 1000.0)
        v = asyncio.run(lv.view("BTCUSDT"))
        self.assertEqual([f["tf"] for f in v["frames"]], list(L.TIMEFRAMES))
        self.assertEqual(v["book"], "snapshot")
        n = m.calls
        asyncio.run(lv.view("BTCUSDT"))
        self.assertEqual(m.calls, n)                                        # cached

    def test_bad_symbol(self):
        with self.assertRaises(ValueError):
            asyncio.run(L.Levels(FakeMarket()).view("BTC"))


if __name__ == "__main__":
    unittest.main()
