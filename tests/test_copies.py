"""Capped copy bots (orb/copies.py): re-entries and the daily cap, on hand-built candles (no network)."""
import unittest
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from orb import config, copies
from orb.copies import Cand, RepeatORBFVG, pdhl_cands, walk
from orb.journal import Journal
from orb.strategy import Levels
from tests.test_fvg import LONG_SETUP, RANGE, D, P, bars
from tests.test_pdhl import FakeBars, flat_day, prev_days, session

ET = ZoneInfo("America/New_York")


class TestReentries(unittest.TestCase):
    def test_orb_copy_takes_a_second_setup_after_a_target(self):
        rows = RANGE + LONG_SETUP + [(101.7, 103.5, 101.6, 103.4),      # 9:50 target
                                     (103.4, 103.4, 100.5, 100.6)]      # 9:51 back inside the range
        rows += LONG_SETUP + [(101.7, 103.5, 101.6, 103.4)]             # same setup again -> 2nd trade
        e = RepeatORBFVG("TEST", D, Levels(), P())
        seq = bars(rows)
        for b in seq:
            e.on_bar(b)
        e.finish(seq[-1])
        self.assertEqual(len(e.trades), 2)
        self.assertEqual([t.exit_reason for t in e.trades], ["target", "target"])
        self.assertLess(e.trades[0].exit_time, e.trades[1].entry_time)

    def test_original_engine_still_takes_one(self):
        from orb.strategy_fvg import ORBFVG
        rows = RANGE + LONG_SETUP + [(101.7, 103.5, 101.6, 103.4), (103.4, 103.4, 100.5, 100.6)]
        rows += LONG_SETUP + [(101.7, 103.5, 101.6, 103.4)]
        e = ORBFVG("TEST", D, Levels(), P())
        for b in bars(rows):
            e.on_bar(b)
        self.assertEqual(len(e.trades), 1)

    def test_vol_breakout_copy_reenters_after_a_stop(self):
        # open 100, prior range 2 -> buy stop 101 / sell stop 99, stop = open 100
        rth = session([100.0, 100.6, 101.1, 100.5, 99.9, 100.4, 101.2, 101.5])
        cs = pdhl_cands("vol_breakout", "SPY", D, rth, prev_days())
        self.assertEqual([(c.side, c.entry, c.reason) for c in cs],
                         [("long", 101.0, "stop"), ("long", 101.0, "time")])


def cand(bot, sym, side, entry, stop, t_in, exit_, t_out, reason="time", qty=100):
    c = Cand(bot, sym, side, entry, stop, None, t_in, exit_, t_out, reason, "test")
    c.qty = qty
    return c


def minute(h, m):
    return datetime(2026, 12, 9, h, m, tzinfo=ET)


class TestCap(unittest.TestCase):
    def closes(self, path):
        """path: {(h, m): price} -> a close every minute 9:30-16:00, holding the last price."""
        out, px, t = {}, 100.0, minute(9, 30)
        while t.time() < time(16, 0):
            px = path.get((t.hour, t.minute), px)
            out[t] = px
            t += timedelta(minutes=1)
        return out

    def test_cap_closes_open_trade_and_blocks_later_ones(self):
        closes = {"SPY": self.closes({(10, 0): 101.0, (10, 30): 102.5, (11, 0): 103.0})}
        a = cand("orb", "SPY", "long", 100.0, 99.0, minute(9, 50), 103.0, minute(15, 55))
        b = cand("orb", "SPY", "long", 102.6, 101.6, minute(11, 0), 103.0, minute(15, 55))
        g = walk([a, b], closes, lambda c: c.bot, 200.0)
        self.assertEqual((a.state, a.final_reason, a.final_time), ("closed", "daily_cap", minute(10, 30)))
        self.assertAlmostEqual(a.pnl, 250.0 - 2.0)                    # $0.01 x 100 sh in and out
        self.assertEqual(b.state, "skipped")
        self.assertEqual(g["orb"].halted, "profit_target")

    def test_no_loss_limit(self):
        closes = {"SPY": self.closes({})}
        trades = [cand("orb", "SPY", "long", 100.0, 99.0, minute(9, 40 + i), 99.0, minute(9, 41 + i), "stop")
                  for i in range(5)]
        walk(trades, closes, lambda c: c.bot, 200.0)
        self.assertTrue(all(t.state == "closed" for t in trades))     # five losers in a row, all taken

    def test_shared_cap_vs_own_caps(self):
        def day():
            closes = {"SPY": self.closes({(10, 0): 101.5}), "QQQ": self.closes({(10, 0): 101.5})}
            return closes, [cand("orb", "SPY", "long", 100.0, 99.0, minute(9, 50), 101.5, minute(15, 55)),
                            cand("nr7", "QQQ", "long", 100.0, 99.0, minute(9, 50), 101.5, minute(15, 55))]
        closes, cs = day()
        own = walk(cs, closes, lambda c: c.bot, 200.0)                  # +148 each: under its own cap
        self.assertFalse(any(g.halted for g in own.values()))
        self.assertEqual({c.final_reason for c in cs}, {"time"})
        closes, cs = day()
        shared = walk(cs, closes, lambda c: "all", 200.0)               # +296 together: over the shared cap
        self.assertEqual(shared["all"].halted, "profit_target")
        self.assertEqual({c.final_reason for c in cs}, {"daily_cap"})


class TestBot(unittest.TestCase):
    DAY = date(2026, 12, 14)
    def setUp(self):
        self.cfg = config.load()
        self.cfg.symbols = ["SPY"]
        self.j = Journal(":memory:")
        days, d = {}, self.DAY - timedelta(days=40)
        while d < self.DAY:
            if d.weekday() < 5:
                days[d] = flat_day(d)
            d += timedelta(days=1)
        last = max(days)
        days[last] = flat_day(last, hi=103.0, lo=99.0)                 # prior range 4 -> vol stops at open +/- 2
        days[self.DAY] = session([100.0, 101.0, 102.1, 101.0, 99.9, 101.0, 102.2, 102.5], self.DAY)
        self.data = FakeBars(days)

    def test_journals_both_groups_once(self):
        out = []
        n = copies.run(self.cfg, self.j, data=self.data, start=self.DAY, today=self.DAY + timedelta(days=1), say=out.append)
        self.assertGreater(n, 0)
        for g in copies.GROUPS:
            vb = self.j.trades(copies.mode_for(g, "vol_breakout"))
            self.assertEqual(len(vb), 2, g)                             # stopped once, re-entered once
            self.assertTrue(self.j.sessions(copies.mode_for(g, "orb")))
        self.assertEqual(self.j.trades("paper_vol_breakout"), [])      # the originals' journal is untouched
        n2 = copies.run(self.cfg, self.j, data=self.data, start=self.DAY, today=self.DAY + timedelta(days=1), say=out.append)
        self.assertEqual(n2, 0)

    def test_nothing_before_start(self):
        self.assertEqual(copies.run(self.cfg, self.j, data=self.data, start=self.DAY, today=self.DAY, say=lambda m: None), 0)


if __name__ == "__main__":
    unittest.main()
