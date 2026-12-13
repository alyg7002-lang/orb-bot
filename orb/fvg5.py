"""ORB 5-min FVG: Elijah's second ORB version (12/12/2026). A separate copy; the original ORB bot
(orb/strategy_fvg.py) is not changed.

Rules (long shown; a short is the exact mirror):
 1. RANGE      High/low of the first 5-minute candle, 9:30-9:35 ET, wicks included.
 2. BREAKOUT   From 9:35, a 1-min candle CLOSES above the range high and is
               - an up candle (close > open),
               - at least 1/3 of the range tall (high - low),
               - taller than the average of the previous 3 one-minute candles,
               - on volume above the average of the previous 5 one-minute candles.
               The first breakout candle that passes these sets the day's direction for good.
 3. FVG        The breakout candle is the middle of 3: candle 1's high < candle 3's low.
               That gap must overlap the 5-min range (its bottom is below the range high).
 4. RETEST     A later candle trades at least 50% into the gap (its low reaches the gap's middle).
 5. ENTRY      After the retest: a DOWN candle, then the next candle is an UP candle whose body
               fully covers the down candle's body (bullish engulfing) and that closes above the top
               of the gap. Enter at its close. The 9/20 EMA (1-min, from 4:00 premarket) must agree.
               No entries from 11:30. No trading on news days (orb/news_days.csv).
 6. FAILED     A candle that closes below the bottom of the gap kills the setup; the bot then waits
               for a fresh breakout candle + FVG in the SAME direction.
 7. EXITS      Stop at the breakout candle's low. Target 2R. Checked every 1-min candle, stop first.
               2-hour rule: after 2 hours in the trade, if a candle closes in profit, exit at that
               close; if it's losing, wait until price gets back to the entry (break-even) and exit
               there. Anything still open is closed at 15:55.
 8. After an exit the bot may take another trade (same direction rules) until 11:30.
Costs: $0.01/share each way, charged inside R. Journal-only (no broker orders).

Every decision is written to `log` so each trade (and each day without one) can be explained.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time, timedelta

from .strategy import Bar

SLIP = 0.01


@dataclass
class Params:
    range_end: time = time(9, 35)
    min_break_frac: float = 1 / 3        # breakout candle height vs 5-min range
    size_lookback: int = 3               # breakout candle taller than the avg of this many prior candles
    vol_lookback: int = 5                # breakout volume above the avg of this many prior candles
    retest_depth: float = 0.5            # how far into the gap price must come back
    target_r: float = 2.0
    entry_cutoff: time = time(11, 30)
    flat_time: time = time(15, 55)
    two_hour: timedelta = timedelta(hours=2)
    ema_filter: bool = True
    # --- switches for the 12/13 tweak search (defaults = Elijah's rules) -------------------------
    require_overlap: bool = True         # FVG must overlap the 5-min range
    volume_filter: bool = True           # breakout volume above the last-N average
    entry_mode: str = "engulf"           # engulf | close_beyond (any candle closing past the gap) | reclaim (close back past the range edge)
    stop_mode: str = "breakout"          # breakout (breakout candle) | fvg (far side of the gap) | range (far side of the 5-min range) | range_mid
    be_at_r: float | None = None         # move the stop to the entry once price is this many R in profit
    two_hour_rule: bool = True
    vwap_filter: bool = False            # long only above session VWAP, short only below
    drive_filter: bool = False           # trade only in the direction the 9:30-9:35 candle closed
    max_trades: int = 99                 # per stock per day
    max_range_atr: float | None = None   # skip the day if the 5-min range is wider than this x 14-day ATR
    trend_filter: bool = False           # long only if yesterday's close > 20-day average close (short: below)
    spy_filter: bool = False             # at entry, SPY must be on the same side of its own VWAP
    gap_filter: bool = False             # long only if the stock opened above yesterday's close (short: below)


@dataclass
class Trade:
    symbol: str
    day: date
    side: str
    or_high: float
    or_low: float
    breakout_time: object
    fvg: tuple
    entry_time: object
    entry: float
    stop: float
    target: float
    exit_time: object = None
    exit: float | None = None
    exit_reason: str = ""
    r: float = 0.0
    why_entry: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: (str(v) if not isinstance(v, (int, float, str, list, tuple, type(None))) else v)
                for k, v in self.__dict__.items()}


def _ema_series(bars: list[Bar]):
    k9, k20 = 2 / 10, 2 / 21
    e9 = e20 = None
    out = []
    for b in bars:
        e9 = b.close if e9 is None else b.close * k9 + e9 * (1 - k9)
        e20 = b.close if e20 is None else b.close * k20 + e20 * (1 - k20)
        out.append((e9, e20))
    return out


def _manage(t: Trade, bars: list[Bar], i: int, p: Params) -> int:
    """Walk the trade from candle i+1. Fills in the exit; returns the index of the exit candle."""
    long = t.side == "long"
    s = 1 if long else -1
    risk = abs(t.entry - t.stop)
    be_mode = False
    moved = False
    for k in range(i + 1, len(bars)):
        b = bars[k]
        px = reason = None
        if b.ts.time() >= p.flat_time:
            px, reason = b.open, "time"
        elif (long and b.low <= t.stop) or (not long and b.high >= t.stop):
            px, reason = (min(b.open, t.stop) if long else max(b.open, t.stop)), "stop"
        elif (long and b.high >= t.target) or (not long and b.low <= t.target):
            px, reason = (max(b.open, t.target) if long else min(b.open, t.target)), "target"
        elif be_mode and ((long and b.high >= t.entry) or (not long and b.low <= t.entry)):
            px, reason = (max(b.open, t.entry) if long else min(b.open, t.entry)), "2h_breakeven"
        elif p.two_hour_rule and b.ts + timedelta(minutes=1) - t.entry_time >= p.two_hour and not be_mode:
            if s * (b.close - t.entry) > 0:
                px, reason = b.close, "2h_profit"
            else:
                be_mode = True       # losing at the 2-hour mark: hold for break-even (or stop / 15:55)
        if px is None and p.be_at_r and not moved and s * ((b.high if long else b.low) - t.entry) >= p.be_at_r * risk:
            t.stop, moved = t.entry, True      # from the next candle on, the stop sits at break-even
        if px is not None:
            if reason == "stop" and moved:
                reason = "breakeven_stop"
            t.exit, t.exit_reason, t.exit_time = round(px, 4), reason, b.ts + timedelta(minutes=1)
            t.r = (s * (px - t.entry) - 2 * SLIP) / risk
            return k
    b = bars[-1]
    t.exit, t.exit_reason, t.exit_time = round(b.close, 4), "eod", b.ts
    t.r = (s * (b.close - t.entry) - 2 * SLIP) / risk
    return len(bars) - 1


def run_day(symbol: str, day: date, pre: list[Bar], rth: list[Bar], p: Params | None = None,
            log: list | None = None, ctx: dict | None = None) -> list[Trade]:
    """ctx (optional, for the daily filters): atr14, sma20, prev_close, spy_rth (SPY's 1-min bars today)."""
    """Run one stock's day. Returns its trades; appends every decision to `log`."""
    p = p or Params()
    log = log if log is not None else []
    say = lambda b, m: log.append(f"{b.ts:%H:%M} {m}")
    rng = [b for b in rth if b.ts.time() < p.range_end]
    if not rng:
        return []
    hi, lo = max(b.high for b in rng), min(b.low for b in rng)
    width = hi - lo
    log.append(f"5-min range {lo:.2f} - {hi:.2f} (width {width:.2f}; breakout candle needs >= {width * p.min_break_frac:.2f})")
    if width <= 0:
        return []
    ctx = ctx or {}
    if p.max_range_atr and ctx.get("atr14") and width > p.max_range_atr * ctx["atr14"]:
        log.append(f"Range {width:.2f} is wider than {p.max_range_atr:g} x ATR {ctx['atr14']:.2f}: no trades today")
        return []
    allowed = {"long", "short"}
    if p.trend_filter and ctx.get("sma20") and ctx.get("prev_close"):
        allowed &= {"long"} if ctx["prev_close"] > ctx["sma20"] else {"short"}
    if p.gap_filter and ctx.get("prev_close"):
        allowed &= {"long"} if rth[0].open > ctx["prev_close"] else {"short"}
    spy_vwap = {}
    if p.spy_filter and ctx.get("spy_rth"):
        pv = v = 0.0
        for x in ctx["spy_rth"]:
            pv += (x.high + x.low + x.close) / 3 * x.volume; v += x.volume
            spy_vwap[x.ts] = (x.close, pv / v if v else x.close)
    all_bars = list(pre) + list(rth)
    emas = _ema_series(all_bars)
    off = len(pre)
    vw, cum_pv, cum_v = [], 0.0, 0.0
    for x in rth:
        cum_pv += (x.high + x.low + x.close) / 3 * x.volume
        cum_v += x.volume
        vw.append(cum_pv / cum_v if cum_v else x.close)
    drive = "long" if rng[-1].close > rng[0].open else "short" if rng[-1].close < rng[0].open else None

    trades: list[Trade] = []
    direction = None
    setup = None            # dict(brk=index, c1=index, bottom, top, retested)
    i = next(n for n, b in enumerate(rth) if b.ts.time() >= p.range_end)
    while i < len(rth):
        b = rth[i]
        if b.ts.time() >= p.entry_cutoff:
            say(b, "11:30 cutoff, no more entries")
            break
        up, down = b.close > b.open, b.close < b.open

        # --- active setup: watch for a failure, the retest, then the engulfing entry --------
        if setup:
            long = direction == "long"
            bottom, top = setup["bottom"], setup["top"]
            if (long and b.close < bottom) or (not long and b.close > top):
                say(b, f"FVG {bottom:.2f}-{top:.2f} failed: closed through it at {b.close:.2f}")
                setup = None
                i += 1
                continue
            mid_px = top - p.retest_depth * (top - bottom) if long else bottom + p.retest_depth * (top - bottom)
            prev = rth[i - 1]
            if setup["retested"]:
                if p.entry_mode == "engulf":
                    trig = (up and prev.close < prev.open and b.open <= prev.close and b.close >= prev.open) if long else \
                           (down and prev.close > prev.open and b.open >= prev.close and b.close <= prev.open)
                    trig = trig and (b.close > top if long else b.close < bottom)
                elif p.entry_mode == "close_beyond":
                    trig = (up and b.close > top) if long else (down and b.close < bottom)
                else:  # reclaim
                    trig = (up and b.close > hi) if long else (down and b.close < lo)
                if trig:
                    e9, e20 = emas[off + i]
                    spy = spy_vwap.get(b.ts)
                    if p.spy_filter and spy and ((spy[0] > spy[1]) != long):
                        say(b, f"Entry candle, but SPY ({spy[0]:.2f}) is on the wrong side of its VWAP {spy[1]:.2f}: skipped")
                    elif p.vwap_filter and ((b.close > vw[i]) != long):
                        say(b, f"Entry candle, but price is on the wrong side of VWAP {vw[i]:.2f}: skipped")
                    elif p.ema_filter and (e9 > e20) != long:
                        say(b, f"Engulfing candle, but 9 EMA {e9:.2f} is {'below' if long else 'above'} 20 EMA {e20:.2f}: skipped")
                    else:
                        brk = rth[setup["brk"]]
                        stop = {"breakout": brk.low if long else brk.high,
                                "fvg": bottom - 0.01 if long else top + 0.01,
                                "range": lo if long else hi,
                                "range_mid": (hi + lo) / 2}[p.stop_mode]
                        entry = b.close
                        risk = abs(entry - stop)
                        if risk <= 0 or (long and stop >= entry) or (not long and stop <= entry):
                            say(b, "Engulfing entry, but the stop isn't on the right side of the entry: skipped")
                        else:
                            target = entry + p.target_r * risk if long else entry - p.target_r * risk
                            why = [*setup["why"],
                                   f"{b.ts:%H:%M} retest reached {p.retest_depth:.0%} into the gap, then a "
                                   f"{'bullish' if long else 'bearish'} engulfing candle (body {b.open:.2f}->{b.close:.2f} covers "
                                   f"{prev.open:.2f}->{prev.close:.2f}) closed {'above' if long else 'below'} the gap",
                                   f"9 EMA {e9:.2f} vs 20 EMA {e20:.2f}: agrees" if p.ema_filter else "EMA filter off",
                                   f"Entry {entry:.2f}, stop {stop:.2f} (breakout candle {'low' if long else 'high'}), "
                                   f"target {target:.2f} ({p.target_r:g}R), risk {risk:.2f}/share"]
                            if len(trades) >= p.max_trades:
                                say(b, "Max trades for the day reached")
                                break
                            t = Trade(symbol, day, direction, hi, lo, brk.ts, (round(bottom, 4), round(top, 4)),
                                      b.ts + timedelta(minutes=1), entry, stop, target, why_entry=why)
                            say(b, f"ENTRY {direction} @ {entry:.2f} stop {stop:.2f} target {target:.2f}")
                            k = _manage(t, rth, i, p)
                            log.append(f"{t.exit_time:%H:%M} EXIT {t.exit_reason} @ {t.exit:.2f} ({t.r:+.2f}R)")
                            trades.append(t)
                            setup = None
                            i = k + 1
                            continue
            if not setup["retested"] and ((long and b.low <= mid_px) or (not long and b.high >= mid_px)):
                setup["retested"] = True
                say(b, f"Retest: price reached {p.retest_depth:.0%} into the gap ({mid_px:.2f})")
            i += 1
            continue

        # --- no setup: look for a breakout candle (i) whose next candle (i+1) completes an FVG ---
        if i + 1 >= len(rth) or i < 1:
            i += 1
            continue
        for side in ("long", "short"):
            if direction and side != direction:
                continue
            if p.drive_filter and drive != side:
                continue
            if side not in allowed:
                continue
            long = side == "long"
            if not ((long and b.close > hi and up) or (not long and b.close < lo and down)):
                continue
            h = b.high - b.low
            look = rth[max(0, i - p.size_lookback):i]
            vlook = rth[max(0, i - p.vol_lookback):i]
            avg_h = sum(x.high - x.low for x in look) / len(look)
            avg_v = sum(x.volume for x in vlook) / len(vlook)
            fails = []
            if h < p.min_break_frac * width:
                fails.append(f"too small ({h:.2f} < 1/3 of range)")
            if h <= avg_h:
                fails.append(f"not taller than the last {p.size_lookback} candles ({h:.2f} vs avg {avg_h:.2f})")
            if p.volume_filter and b.volume <= avg_v:
                fails.append(f"volume {b.volume:,.0f} not above the last {p.vol_lookback} avg {avg_v:,.0f}")
            if fails:
                say(b, f"Close {'above' if long else 'below'} the range, but the candle is weak: " + "; ".join(fails))
                continue
            if direction is None:
                direction = side
                say(b, f"First strong breakout: direction is {side} for the rest of the day")
            c1, c3 = rth[i - 1], rth[i + 1]
            bottom, top = (c1.high, c3.low) if long else (c3.high, c1.low)
            if top <= bottom:
                say(rth[i + 1], f"Strong breakout candle at {b.ts:%H:%M}, but no fair value gap with the candles around it")
                continue
            if p.require_overlap and not (bottom < hi and top > lo):
                say(rth[i + 1], f"FVG {bottom:.2f}-{top:.2f} doesn't overlap the 5-min range: ignored")
                continue
            setup = {"brk": i, "bottom": bottom, "top": top, "retested": False,
                     "why": [f"5-min range {lo:.2f}-{hi:.2f}",
                             f"{b.ts:%H:%M} strong breakout candle closed {b.close:.2f} {'above' if long else 'below'} the range: "
                             f"height {h:.2f} (>= {width * p.min_break_frac:.2f}, avg of last {p.size_lookback} {avg_h:.2f}), "
                             f"volume {b.volume:,.0f} (avg of last {p.vol_lookback} {avg_v:,.0f})",
                             f"FVG {bottom:.2f}-{top:.2f} between the candles before and after it, overlapping the range"]}
            say(rth[i + 1], f"FVG {bottom:.2f}-{top:.2f} formed around the {b.ts:%H:%M} breakout candle; waiting for a 50% retest")
            i += 1          # candle 3 can't be the retest (its low is the gap top), skip it
            break
        i += 1
    return trades
