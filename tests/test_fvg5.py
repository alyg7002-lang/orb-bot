"""ORB 5-min FVG (orb/fvg5.py): every rule on small hand-made days."""
import unittest
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from orb import fvg5
from orb.strategy import Bar

ET = ZoneInfo("America/New_York")
D = date(2026, 10, 15)


def day(rows, start=(9, 30)):
    """rows: (open, high, low, close, volume)."""
    t = datetime(D.year, D.month, D.day, *start, tzinfo=ET)
    out = []
    for o, h, l, c, v in rows:
        out.append(Bar(t, o, h, l, c, v))
        t += timedelta(minutes=1)
    return out


# 5-min range 99-102 (width 3 -> breakout candle needs >= 1.0)
RANGE = [(100, 102, 99, 101, 1000)] + [(101, 101.5, 100.5, 101, 1000)] * 4
# A rising premarket so the 9/20 EMA points up
PRE = day([(95 + i * 0.05, 95.1 + i * 0.05, 94.9 + i * 0.05, 95.05 + i * 0.05, 100) for i in range(60)], start=(8, 30))
QUIET = (101, 101.3, 100.8, 101.1, 1000)


def long_day(engulf=True, fail=False, retest=True, weak=False, tail=None):
    rows = list(RANGE) + [QUIET, QUIET]
    # c1 high 101.3 ; breakout candle (strong, big volume) ; c3 low 102.0 -> gap 101.3-102.0 overlaps range high 102
    rows.append((101.2, 101.3 if not weak else 101.3, 101.0, 101.2, 900))                   # candle 1
    rows.append((101.2, 103.2, 101.1, 103.0, 5000 if not weak else 500))                       # breakout candle
    rows.append((103.0, 103.6, 102.0, 103.4, 2000))                                            # candle 3
    rows.append((103.4, 103.8, 103.1, 103.5, 1500))                                            # keeps going
    if fail:
        rows.append((103.5, 103.5, 100.9, 101.0, 3000))                                         # closes below gap bottom 101.3
    elif retest:
        rows.append((103.5, 103.5, 101.6, 101.7, 2000))                                         # down candle, 50%+ into gap (mid 101.65)
        if engulf:
            rows.append((101.7, 103.9, 101.6, 103.8, 4000))                                     # up candle covering 103.5->101.7, close > 102
        else:
            rows.append((101.7, 102.6, 101.6, 102.4, 1500))                                     # up but doesn't cover the body
    rows += tail if tail is not None else [(103.8, 104.0, 103.6, 103.9, 1000)] * 200
    return day(rows)


class TestFVG5(unittest.TestCase):
    def run_day(self, rth, **kw):
        log = []
        trades = fvg5.run_day("SPY", D, PRE, rth, fvg5.Params(**kw), log)
        return trades, log

    def test_full_long_setup_enters_on_engulfing_close(self):
        trades, log = self.run_day(long_day())
        self.assertEqual(len(trades), 1, log)
        t = trades[0]
        self.assertEqual(t.side, "long")
        self.assertAlmostEqual(t.entry, 103.8)
        self.assertAlmostEqual(t.stop, 101.1)                   # breakout candle's low
        self.assertAlmostEqual(t.target, 103.8 + 2 * 2.7)       # 2R
        self.assertEqual(t.fvg, (101.3, 102.0))
        self.assertTrue(any("engulfing" in w for w in t.why_entry))

    def test_no_engulfing_no_trade(self):
        trades, log = self.run_day(long_day(engulf=False))
        self.assertEqual(trades, [], log)

    def test_failed_fvg_no_trade(self):
        trades, log = self.run_day(long_day(fail=True))
        self.assertEqual(trades, [])
        self.assertTrue(any("failed" in l for l in log))

    def test_weak_breakout_volume_rejected(self):
        trades, log = self.run_day(long_day(weak=True))
        self.assertEqual(trades, [])
        self.assertTrue(any("weak" in l for l in log), log)

    def test_ema_filter_blocks_against_trend(self):
        falling = day([(130 - i * 0.3, 130.1 - i * 0.3, 129.9 - i * 0.3, 129.95 - i * 0.3, 100) for i in range(60)], start=(8, 30))
        log = []
        self.assertEqual(fvg5.run_day("SPY", D, falling, long_day(), fvg5.Params(), log), [])
        self.assertEqual(len(fvg5.run_day("SPY", D, falling, long_day(), fvg5.Params(ema_filter=False))), 1)

    def test_target_hit(self):
        tail = [(103.9, 104.5, 103.7, 104.4, 1000)] * 5 + [(104.4, 109.5, 104.3, 109.0, 1000)] + [(109, 109, 108, 108.5, 1000)] * 100
        trades, _ = self.run_day(long_day(tail=tail))
        self.assertEqual(trades[0].exit_reason, "target")
        self.assertAlmostEqual(trades[0].exit, 109.2)
        self.assertGreater(trades[0].r, 1.95)

    def test_stop_hit(self):
        tail = [(103.8, 103.9, 101.0, 101.2, 1000)] + [(101.2, 101.3, 101.0, 101.1, 1000)] * 100
        trades, _ = self.run_day(long_day(tail=tail))
        self.assertEqual(trades[0].exit_reason, "stop")
        self.assertLess(trades[0].r, -0.99)

    def test_two_hour_rule_profit(self):
        tail = [(103.85, 104.0, 103.7, 103.9, 1000)] * 200       # drifts slightly up, never hits stop/target
        trades, _ = self.run_day(long_day(tail=tail))
        t = trades[0]
        self.assertEqual(t.exit_reason, "2h_profit")
        self.assertEqual(t.exit_time - t.entry_time, timedelta(hours=2))

    def test_two_hour_rule_losing_waits_for_breakeven(self):
        tail = [(103.5, 103.6, 103.3, 103.4, 1000)] * 130 + [(103.4, 103.85, 103.3, 103.8, 1000)] + [(103.8, 103.9, 103.7, 103.8, 1000)] * 50
        trades, _ = self.run_day(long_day(tail=tail))
        t = trades[0]
        self.assertEqual(t.exit_reason, "2h_breakeven")
        self.assertAlmostEqual(t.exit, 103.8)

    def test_losing_never_recovers_closes_at_1555(self):
        tail = [(103.5, 103.6, 103.3, 103.4, 1000)] * 400
        trades, _ = self.run_day(long_day(tail=tail))
        self.assertEqual(trades[0].exit_reason, "time")

    def test_short_mirror(self):
        m = lambda r: tuple(200 - x for x in (r[0], r[2], r[1], r[3])) + (r[4],)      # mirror prices around 100
        rth = day([m((o, h, l, c, v)) for o, h, l, c, v in [(b.open, b.high, b.low, b.close, b.volume) for b in long_day()]])
        pre = day([(105 - i * 0.05, 105.1 - i * 0.05, 104.9 - i * 0.05, 104.95 - i * 0.05, 100) for i in range(60)], start=(8, 30))
        pre = day([(200 - b.open, 200 - b.low, 200 - b.high, 200 - b.close, b.volume) for b in PRE], start=(8, 30))
        trades = fvg5.run_day("SPY", D, pre, rth, fvg5.Params())
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0].side, "short")
        self.assertAlmostEqual(trades[0].entry, 96.2)
        self.assertAlmostEqual(trades[0].stop, 98.9)

    def test_no_entry_after_cutoff(self):
        rows = list(RANGE) + [QUIET] * 116                     # pushes the setup past 11:30
        rth = day(rows + [(b.open, b.high, b.low, b.close, b.volume) for b in long_day()[7:]])
        self.assertEqual(fvg5.run_day("SPY", D, PRE, rth, fvg5.Params()), [])


if __name__ == "__main__":
    unittest.main()
