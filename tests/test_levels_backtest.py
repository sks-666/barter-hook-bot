import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import levels_backtest as B      # noqa: E402

F0 = {"maker": 0.0, "taker": 0.0}


def K(h, lo, c=None):
    return [0, 0, h, lo, c if c is not None else (h + lo) / 2, 1, 1, 0]


class Simulate(unittest.TestCase):
    def setUp(self):
        self.p = {"side": "long", "entry": 100.0, "stop": 98.0, "tp1": 103.0, "tp2": 106.0}

    def test_no_fill(self):
        self.assertFalse(B.simulate(self.p, [K(105, 101)] * 5, 3, 10, F0)["filled"])

    def test_stop_is_minus_one_r_and_mae_capped_at_the_stop(self):
        t = B.simulate(self.p, [K(101, 99.5), K(100, 90)], 5, 10, F0)
        self.assertEqual(t["exit"], "stop")
        self.assertAlmostEqual(t["r"], -1.0)
        self.assertAlmostEqual(t["mae_r"], 1.0)

    def test_half_at_tp1_rest_at_tp2(self):
        t = B.simulate(self.p, [K(101, 99.5), K(103.5, 100.5), K(106.5, 103)], 5, 10, F0)
        self.assertEqual(t["exit"], "target")
        self.assertAlmostEqual(t["r"], (0.5 * 3 + 0.5 * 6) / 2)
        self.assertAlmostEqual(t["mae_r"], 0.25)

    def test_both_in_one_candle_is_the_stop(self):
        t = B.simulate(self.p, [K(101, 99.5), K(107, 97)], 5, 10, F0)
        self.assertEqual(t["exit"], "stop")

    def test_fees_make_a_stop_exactly_minus_one(self):
        t = B.simulate(self.p, [K(101, 99.5), K(100, 97)], 5, 10, {"maker": 0.0002, "taker": 0.0005})
        self.assertAlmostEqual(t["r"], -1.0)

    def test_time_exit_at_the_close(self):
        t = B.simulate(dict(self.p, tp2=None), [K(101, 99.5)] + [K(101, 99.5, 101)] * 3, 5, 3, F0)
        self.assertEqual(t["exit"], "time")
        self.assertAlmostEqual(t["r"], 0.5)

    def test_short_mirror(self):
        p = {"side": "short", "entry": 100.0, "stop": 102.0, "tp1": 97.0, "tp2": None}
        t = B.simulate(p, [K(100.5, 99), K(99, 96.5)], 5, 10, F0)
        self.assertAlmostEqual(t["r"], 1.5)


class Summary(unittest.TestCase):
    def test_rates(self):
        s = B.summary([{"filled": False}, {"filled": True, "r": 1.0, "mae_r": 0.5, "mae_pct": 0.2, "exit": "target"},
                       {"filled": True, "r": -1.0, "mae_r": 1.0, "mae_pct": 0.4, "exit": "stop"}])
        self.assertAlmostEqual(s["fill_rate"], 200 / 3)
        self.assertEqual((s["win_rate"], s["avg_r"], s["mae_max_r"]), (50.0, 0.0, 1.0))


if __name__ == "__main__":
    unittest.main()
