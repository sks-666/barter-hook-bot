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


def Z(lo, hi, s=70, score=3.0):
    return {"lo": lo, "hi": hi, "mid": (lo + hi) / 2, "strength": s, "score": score, "why": ["x"]}


class Plans(unittest.TestCase):
    def setUp(self):
        self.sup, self.res = [Z(98, 99), Z(95, 96)], [Z(103, 104), Z(108, 109)]

    def test_long_limit_at_support_stop_under_targets_at_resistances(self):
        p = L.plan("long", 100.0, self.sup, self.res, 2.0)
        self.assertEqual((p["status"], p["type"], p["entry"], p["stop"], p["tp1"], p["tp2"]), ("ok", "limit", 99, 98 - 0.5, 103, 108))
        self.assertAlmostEqual(p["rr"], L.net_rr(99, 97.5, 103, L.FEES), places=2)      # net of fees, under the gross 2.67
        self.assertLess(p["rr"], p["rr_gross"])
        self.assertTrue(p["ok"])

    def test_short_mirror(self):
        p = L.plan("short", 100.0, self.sup, self.res, 2.0)
        self.assertEqual((p["entry"], p["stop"], p["tp1"], p["tp2"]), (103, 104.5, 99, 96))

    def test_low_reward_is_wait(self):
        p = L.plan("long", 100.0, self.sup, [Z(100.2, 100.5, 50)], 2.0)
        self.assertFalse(p["ok"])
        self.assertEqual(p["status"], "wait")

    def test_inside_a_zone_is_chop_never_a_market_order(self):
        z = Z(99, 101, 80)
        for side in ("long", "short"):
            p = L.plan(side, 99.5, [z, self.sup[1]], [z] + self.res, 1.0)
            self.assertEqual(p["status"], "chop")
            self.assertNotIn("entry", p)

    def test_no_zone(self):
        self.assertFalse(L.plan("long", 100.0, [], self.res, 1.0)["ok"])

    def test_net_rr_fees(self):
        # maker in 0.02%, maker out at the TP, taker 0.05% at the stop
        self.assertAlmostEqual(L.net_rr(100, 99, 102, {"maker": 0, "taker": 0}), 2.0)
        self.assertAlmostEqual(L.net_rr(100, 99, 102, L.FEES), (2 - 0.02 - 0.0204) / (1 + 0.02 + 0.0495))


P = 58_962.1                                                   # the snapshot's price


class Issue1MinStopAndFees(unittest.TestCase):
    def test_5m_stop_widened_to_half_a_15m_candle_then_skip_fees(self):
        # 5m short: R1 58,975-59,014.5, ATR 50 -> the zone stop would be 52 pts (0.09%); half a 15m candle is 118
        res = [Z(58_975.0, 59_014.5)]
        sup = [Z(58_700.0, 58_750.0), Z(58_300.0, 58_350.0)]
        self.assertAlmostEqual(L.plan("short", P, sup, res, 50.0)["risk_pts"], 52.0)
        ms = L.min_stop(50.0, 236.0)
        self.assertEqual(ms, 118.0)                                 # max(1 x ATR 50, 0.5 x 236)
        p = L.plan("short", P, sup, res, 50.0, ms)
        self.assertAlmostEqual(p["risk_pts"], 118.0)
        fee = 58_975.0 * 0.0002 + (58_975.0 + 118) * 0.0005         # 41.3 pts = 35% of the risk
        self.assertAlmostEqual(p["fee_share"], round(fee / 118, 3))
        self.assertEqual(p["status"], "skip-fees")
        self.assertIsNone(p["entry"])
        self.assertFalse(p["ok"])

    def test_min_stop_from_the_atr_when_bigger(self):
        self.assertEqual(L.min_stop(300.0, 400.0), 300.0)
        self.assertEqual(L.min_stop(300.0, None), 300.0)

    def test_typical_range_skips_the_forming_candle(self):
        kl = [[i, 0, 10 + i % 2, 0, 0, 0, 0, 0] for i in range(10)] + [[99, 0, 1e9, 0, 0, 0, 0, 0]]
        self.assertIn(L.typical_range(kl, 10), (10, 11))

    def test_1h_min_stop_and_tp_under_net_1_5_dropped(self):
        res = [Z(59_314.4, 59_400.0)]
        sup = [Z(58_500.0, 58_600.0), Z(58_000.0, 58_100.0)]
        p = L.plan("short", P, sup, res, 300.0, L.min_stop(300.0, 900.0))
        self.assertAlmostEqual(p["stop"], 59_314.4 + 450)           # min stop 450 beats the zone's 59,475
        self.assertEqual(p["status"], "ok")
        self.assertEqual(p["tp1"], 58_100.0)                        # 58,600 is only 1.40 net: dropped
        self.assertEqual([round(d["rr"], 2) for d in p["tps_dropped"]], [1.40])
        self.assertGreaterEqual(p["rr"], L.MIN_RR)
        self.assertIsNone(p["tp2"])


class Issue2Chop(unittest.TestCase):
    def test_15m_same_zone_both_sides_is_chop(self):
        z = Z(58_808.8, 59_013.3)
        lp, sp = L.plan("long", P, [z], [z], 120.0), L.plan("short", P, [z], [z], 120.0)
        self.assertEqual((lp["status"], sp["status"]), ("chop", "chop"))
        v = L.verdict(P, [z], [z], lp, sp, sp, None)               # the lean said short: still no trade
        self.assertEqual(v["status"], "chop")
        self.assertIn("chop / no trade", v["why"])
        self.assertNotIn("entry", v)

    def test_overlapping_support_and_resistance_is_chop(self):
        s, r = Z(58_800.0, 58_970.0), Z(58_960.0, 59_050.0)
        v = L.verdict(P, [s], [r], {"status": "ok"}, {"status": "ok"}, {"side": "short", "status": "ok"}, None)
        self.assertEqual(v["status"], "chop")


class Issue3StopAndTargets(unittest.TestCase):
    def test_15m_stop_6_pts_before_r2_moves_past_r2(self):
        res = [Z(58_975.0, 59_040.0), Z(59_089.0, 59_150.0)]
        sup = [Z(57_800.0, 57_900.0)]
        p = L.plan("short", P, sup, res, 173.2, 100.0)             # the zone stop: 59,040 + 43.3 = 59,083.3
        self.assertAlmostEqual(p["stop"], 59_150.0 + 43.3)
        self.assertEqual(p["stop_moved_past"], ["R2"])

    def test_stop_clear_of_the_next_zone_stays(self):
        res = [Z(58_975.0, 59_040.0), Z(59_300.0, 59_350.0)]
        p = L.plan("short", P, [Z(57_800.0, 57_900.0)], res, 173.2, 100.0, {"maker": 0.0, "taker": 0.0})
        self.assertAlmostEqual(p["stop"], 59_083.3)
        self.assertEqual(p["stop_moved_past"], [])

    def test_targets_before_the_opposing_level(self):
        p = L.plan("long", 100.0, [Z(98, 99)], [Z(103, 104), Z(108, 109)], 2.0)
        self.assertEqual((p["tp1"], p["tp2"]), (103, 108))          # the near (lower) edge of each resistance


def CHK(sh=None, ps=None, sn=0, psn=0, rh=None, pr=None, rn=0, prn=0):
    return {"support_held": sh, "plain_support_held": ps, "support_n": sn, "plain_support_n": psn,
            "resistance_held": rh, "plain_resistance_held": pr, "resistance_n": rn, "plain_resistance_n": prn}


class Issue5EdgeGate(unittest.TestCase):
    def setUp(self):
        self.lp = L.plan("long", 100.0, [Z(98, 99)], [Z(103, 104), Z(108, 109)], 2.0)

    def v(self, chk):
        return L.verdict(100.0, [Z(98, 99)], [Z(103, 104)], self.lp, {"status": "wait"}, self.lp, chk)

    def test_15m_support_50_vs_70_no_edge(self):
        v = self.v(CHK(50, 70, 12, 20))
        self.assertEqual(v["status"], "no edge")
        self.assertFalse(v["ok"])
        self.assertTrue(any("no edge" in f for f in v["flags"]))
        self.assertTrue(any("12 touches" in f for f in v["flags"]))      # < 30: unreliable

    def test_1h_support_59_vs_72_no_edge(self):
        self.assertEqual(self.v(CHK(59, 72, 40, 45))["status"], "no edge")

    def test_needs_5_points(self):
        self.assertEqual(self.v(CHK(54, 50, 40, 40))["status"], "no edge")
        v = self.v(CHK(55, 50, 40, 40))
        self.assertEqual((v["status"], v["flags"]), ("ok", []))
        self.assertEqual((v["edge"]["n"], v["edge"]["plain_n"]), (40, 40))

    def test_no_baseline_no_edge(self):
        self.assertEqual(self.v(CHK(80, None, 40, 0))["status"], "no edge")


class Issue6Transparency(unittest.TestCase):
    def test_1h_entry_zone_distance_and_fill(self):
        p = L.plan("short", P, [Z(58_500.0, 58_600.0), Z(58_000.0, 58_100.0)], [Z(59_314.4, 59_400.0, 66, 2.4)], 300.0, 300.0)
        z = p["zone"]
        self.assertEqual((z["name"], z["lo"], z["hi"], z["score"], z["strength"]), ("R1", 59_314.4, 59_400.0, 2.4, 66))
        self.assertTrue(z["lo"] <= p["entry"] <= z["hi"])
        self.assertAlmostEqual(p["dist_pts"], 352.3, places=1)
        self.assertAlmostEqual(p["dist_pct"], 0.598, places=3)
        self.assertEqual(p["fill"], "fills only if price rallies +0.60% to 59314.4")


def snapshot_frames():
    """The 2026-11-21 snapshot's five timeframes at 58,962.1, rebuilt from its numbers."""
    fr = []
    # 5m: the lean is short; the stop is widened to half a 15m candle -> the fees are 35% of the risk
    sup5, res5 = [Z(58_700.0, 58_750.0)], [Z(58_975.0, 59_014.5)]
    lp, sp = L.plan("long", P, sup5, res5, 50.0, 118.0), L.plan("short", P, sup5, res5, 50.0, 118.0)
    fr.append({"tf": "5m", "rsi": 41.0, "divergence": 0, "plan": L.verdict(P, sup5, res5, lp, sp, sp, None)})
    # 15m: support and resistance are the same zone, the price inside it
    z = Z(58_808.8, 59_013.3)
    lp, sp = L.plan("long", P, [z], [z], 120.0, 236.0), L.plan("short", P, [z], [z], 120.0, 236.0)
    fr.append({"tf": "15m", "rsi": 38.0, "divergence": 0, "plan": L.verdict(P, [z], [z], lp, sp, sp, None)})
    # 1h: a short limit at R1, the stop at least 1 ATR (300)
    sup1, res1 = [Z(58_500.0, 58_600.0), Z(58_000.0, 58_100.0)], [Z(59_314.4, 59_400.0)]
    sp = L.plan("short", P, sup1, res1, 300.0, 300.0)
    fr.append({"tf": "1h", "rsi": 35.0, "divergence": 0,
               "plan": L.verdict(P, sup1, res1, {"status": "wait"}, sp, sp, CHK(rh=70, pr=55, rn=40, prn=40))})
    # 4h: RSI 24.6 with a bullish divergence; its short entry 59,732.9 is above the 1h stop
    sup4, res4 = [Z(57_000.0, 57_400.0)], [Z(59_732.9, 59_900.0)]
    sp = L.plan("short", P, sup4, res4, 700.0, 900.0)
    fr.append({"tf": "4h", "rsi": 24.6, "divergence": 1,
               "plan": L.verdict(P, sup4, res4, {"status": "wait"}, sp, sp, CHK(rh=62, pr=50, rn=35, prn=35))})
    # 1d: RSI 17.5, no lean
    fr.append({"tf": "1d", "rsi": 17.5, "divergence": 0,
               "plan": L.verdict(P, [Z(55_000.0, 56_000.0)], [Z(61_000.0, 62_000.0)], {"status": "wait"}, {"status": "wait"}, None, None)})
    return fr


class Issue4CrossTimeframe(unittest.TestCase):
    def test_sequence_conflict_counter_trend_and_one_position(self):
        fr = snapshot_frames()
        head = L.cross_check(fr)
        h1, h4 = fr[2]["plan"], fr[3]["plan"]
        self.assertAlmostEqual(h1["stop"], 59_614.4)
        self.assertTrue(any(f.startswith("sequence conflict") and "4h entry 59732.9" in f for f in h1["flags"]))
        self.assertTrue(any(f.startswith("sequence conflict") and "1h plan is stopped" in f for f in h4["flags"]))
        ct4 = [f for f in h4["flags"] if f.startswith("counter-trend")]
        self.assertEqual(ct4, ["counter-trend: 1d RSI 17.5 oversold against this short"])
        ct1 = next(f for f in h1["flags"] if f.startswith("counter-trend"))
        for bit in ("4h RSI 24.6 oversold", "4h bull divergence", "1d RSI 17.5 oversold"):
            self.assertIn(bit, ct1)
        self.assertEqual(len(head), 1)
        worst = h1["risk_pct"] + h4["risk_pct"]
        self.assertTrue(head[0].startswith("2 plans short (1h, 4h) = one position; combined worst-case loss = "
                                           f"{worst:.2f}%"))

    def test_no_line_for_a_single_plan(self):
        fr = snapshot_frames()[:3]
        self.assertEqual(L.cross_check(fr), [])


class Acceptance(unittest.TestCase):
    def test_snapshot_verdicts(self):
        fr = snapshot_frames()
        L.cross_check(fr)
        st = {f["tf"]: f["plan"] for f in fr}
        self.assertEqual(st["5m"]["status"], "skip-fees")
        self.assertIsNone(st["5m"]["entry"])
        self.assertEqual(st["15m"]["status"], "chop")
        self.assertEqual((st["1h"]["status"], st["1h"]["type"]), ("ok", "limit"))
        self.assertEqual(st["1h"]["zone"]["name"], "R1")
        self.assertIn("fills only if price rallies", st["1h"]["fill"])
        self.assertTrue(any(f.startswith("counter-trend") for f in st["4h"]["flags"]))
        self.assertTrue(any(f.startswith("sequence conflict") for f in st["4h"]["flags"]))
        self.assertEqual(st["1d"]["status"], "wait")
        for f in fr:                                                 # never a market order
            self.assertNotEqual(f["plan"].get("type"), "market")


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
        self.assertIn(f["plan"]["status"], ("ok", "no edge", "chop", "skip-fees", "wait"))
        self.assertGreaterEqual(f["min_sl"], f["atr"])
        if f["plan"]["status"] == "ok":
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
        self.assertIn("warnings", v)
        self.assertIn("not advice", v["note"])
        n = m.calls
        asyncio.run(lv.view("BTCUSDT"))
        self.assertEqual(m.calls, n)                                        # cached

    def test_bad_symbol(self):
        with self.assertRaises(ValueError):
            asyncio.run(L.Levels(FakeMarket()).view("BTC"))


if __name__ == "__main__":
    unittest.main()
