"""Capped copy bots: copies of the ORB, NR7 and Volatility Breakout bots that can re-enter all day
and stop for the day once they are up $200. Journal-only paper, started 12/09/2026.

What is different from the originals (everything else is the same rules engine and settings):
  * MANY TRADES A DAY. The originals take one trade per ticker per day. A copy re-arms after
    every exit and takes the next setup on that ticker, until that bot's own entry cutoff:
        ORB copy           a fresh breakout + FVG retest after each exit, until 11:30 ET.
                           A setup a filter blocks (EMA trend) no longer ends the day either.
        NR7 copy           the PDH+1c / PDL-1c stop orders stay working after each exit, until 12:00.
        Vol Breakout copy  the open +/- 50% of yesterday's range stop orders stay working, until 15:00.
  * +$200 A DAY, THEN STOP. Checked every minute on closed + open P&L. When it is reached the copy
    closes what is open at that minute's close (exit reason "daily_cap") and takes nothing else
    that day. There is NO daily loss limit (Elijah's choice, 12/08/2026): a red day keeps trading
    until the entry cutoff.
  * TWO VERSIONS run side by side, so the cap rules can be compared:
        "each" group  every copy has its own +$200 cap   (modes copy_each_<bot>)
        "all"  group  the three copies share ONE +$200 cap (modes copy_all_<bot>)

How a "trade" happens: like the NR7 / Vol Breakout bots (orb/pdhl_bot.py), each finished session is
replayed bar by bar on full SIP 1-min data the next morning (catch-up at the close-out). No orders
are sent: the original ORB bot already trades these tickers on the same Alpaca account and the
positions would collide. So an ORB copy fills at candle closes like the backtest, while the
original ORB bot gets real Alpaca paper fills. Trades show up the morning after they happen.

Sizing: each copy has its own $10,000 account and risks 1% of (10,000 + its closed P&L), set once
each morning. Position value cap $25,000 (ORB copy: scaled like the ORB bot). $0.01/share slippage
on entry and exit. The $200 cap is a flat dollar amount, it does not scale with the account.
"""
from __future__ import annotations

import tomllib
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from . import news, panel, pdhl
from .backtest import _atr
from .config import ROOT
from .daily import DailyGuard
from .risk import pnl, position_size
from .sessions import levels_for, opening_volume, split_days
from .strategy import Bar, Trade
from .strategy_fvg import ORBFVG

START = date(2026, 12, 9)          # first session the copies trade (rules frozen the evening before)
STARTING_EQUITY, RISK_PCT = 10_000.0, 1.0
PDHL_MAX_POSITION = 25_000.0
SLIP = 0.01
FULL_DAY_LAST_BAR = time(15, 45)
BOTS = ("orb", "nr7", "vol_breakout")
LABELS = {"orb": "ORB", "nr7": "NR7", "vol_breakout": "Vol Breakout"}
GROUPS = ("each", "all")


def mode_for(group: str, bot: str) -> str:
    return f"copy_{group}_{bot}"


def settings() -> dict:
    raw = tomllib.loads((ROOT / "config.toml").read_text()).get("copies", {})
    return {"daily_cap": float(raw.get("daily_cap", 200.0)),
            "bots": [b for b in raw.get("bots", list(BOTS)) if b in BOTS]}


# ------------------------------------------------------------------ ORB copy: re-arming engine
class RepeatORBFVG(ORBFVG):
    """The live ORB + FVG engine, except that after every exit (and after a filtered setup) it goes
    back to waiting for a fresh breakout instead of stopping for the day."""

    def _rearm(self, bar: Bar) -> None:
        self.phase = self.WAIT_BREAKOUT
        self.direction = None
        self.fvg, self.touched, self.retest_low, self.pending = None, False, None, None
        self.entry_fvg = None
        self.recent.clear()
        self.recent.append(bar)

    def _manage_trade(self, bar: Bar):
        sigs = super()._manage_trade(bar)
        if sigs and self.phase == self.DONE and self._bar_end(bar) < self.p.entry_cutoff:
            self._note(bar, "Copy: re-armed, watching for the next setup")
            self._rearm(bar)
        return sigs

    def _enter(self, bar: Bar):
        why = self._blocked(bar)
        if why:
            self._note(bar, f"Setup skipped: {why} (copy keeps watching)")
            self.fvg, self.touched, self.retest_low, self.pending = None, False, None, None
            return []
        return super()._enter(bar)


@dataclass
class Cand:
    """One trade a copy WOULD take with no cap. The cap walk decides which ones happen."""
    bot: str
    symbol: str
    side: str
    entry: float
    stop: float
    target: float | None
    entry_time: datetime            # minute the position is open from
    exit: float
    exit_time: datetime             # minute the exit happens in
    reason: str
    label: str
    or_high: float | None = None
    or_low: float | None = None
    breakout_time: datetime | None = None
    qty: int = 0
    state: str = ""                 # "", "open", "closed", "skipped"
    final_exit: float | None = None
    final_time: datetime | None = None
    final_reason: str = ""
    pnl: float = 0.0
    extra: dict = field(default_factory=dict)


def orb_cands(sym, day, rth, pre, prev_rth, atr_now, or_avg, params) -> tuple[list[Cand], object]:
    lv = levels_for(prev_rth, pre)
    lv.or_volume_avg, lv.atr = or_avg, atr_now
    e = RepeatORBFVG(sym, day, lv, params)
    for b in rth:
        e.on_bar(b)
    e.finish(rth[-1])
    out = []
    for t in e.trades:
        if t.exit is None:
            continue
        out.append(Cand("orb", sym, t.direction, t.entry, t.initial_stop, t.target, t.entry_time,
                        t.exit, t.exit_time, t.exit_reason, t.target_label, t.or_high, t.or_low, t.breakout_time))
    return out, e


def pdhl_cands(key, sym, day, rth, prev) -> list[Cand]:
    """NR7 / Vol Breakout with the stop orders left working after each exit (same levels, same stop)."""
    if len(prev) < 20 or not rth or rth[-1].ts.time() < FULL_DAY_LAST_BAR:
        return []
    y, o, a = prev[-1], rth[0].open, pdhl.atr(prev)
    if key == "nr7":
        if len(prev) < 7 or (y.high - y.low) > min(d.high - d.low for d in prev[-7:-1]):
            return []
        up, dn, until = y.high + 0.01, y.low - 0.01, time(12, 0)
        mid = (y.high + y.low) / 2
        stop_fn = lambda k, f: mid  # noqa: E731
    else:
        rng = y.high - y.low
        up, dn, until = o + 0.5 * rng, o - 0.5 * rng, time(15, 0)
        stop_fn = lambda k, f: o  # noqa: E731
    name = pdhl.STRATEGIES[key][0]
    index = {b.ts: i for i, b in enumerate(rth)}
    out, i = [], 0
    while i < len(rth):
        j = None
        for k in range(i, len(rth)):
            b = rth[k]
            if b.ts.time() >= until:
                break
            if b.high >= up or b.low <= dn:
                j = k
                break
        if j is None or (rth[j].high >= up and rth[j].low <= dn):   # both levels in one candle: done
            break
        side = "long" if rth[j].high >= up else "short"
        r = pdhl._stop_order(key, sym, day, rth, side, up if side == "long" else dn, until, a, stop_fn, start=j)
        if r is None:
            break
        out.append(Cand(key, sym, r.side, r.entry, r.stop, r.target, r.entry_time, r.exit, r.exit_time,
                        r.exit_reason, f"{name} copy (journal-only paper)"))
        if r.exit_reason in ("time", "eod"):
            break
        i = index[r.exit_time] + 1
    return out


# ------------------------------------------------------------------ the cap walk
def walk(cands: list[Cand], closes: dict[str, dict], key_of, cap: float, slip: float = SLIP) -> dict:
    """Play the day minute by minute. key_of(cand) names the cap a trade counts toward.
    Returns {cap key: DailyGuard}. Fills in each cand's state / final exit / pnl."""
    guards: dict = {}
    for c in cands:
        guards.setdefault(key_of(c), DailyGuard(profit_target=cap))
    minutes = sorted({ts for s in closes.values() for ts in s} | {c.entry_time for c in cands}
                     | {c.exit_time for c in cands})
    last = {}
    open_now: list[Cand] = []

    def close(c, px, when, reason):
        c.state, c.final_exit, c.final_time, c.final_reason = "closed", px, when, reason
        c.pnl = pnl(c.side, c.entry, px, c.qty, slip)
        guards[key_of(c)].add(c.pnl)
        open_now.remove(c)

    for ts in minutes:
        for sym, s in closes.items():
            if ts in s:
                last[sym] = s[ts]
        for c in cands:                                   # entries this minute
            if c.state or c.entry_time > ts:
                continue
            if c.qty <= 0:
                c.state = "size_zero"
                continue
            if guards[key_of(c)].halted:
                c.state = "skipped"
                continue
            c.state = "open"
            open_now.append(c)
        for c in list(open_now):                          # exits this minute (stop / target / time)
            if c.exit_time <= ts:
                close(c, c.exit, c.exit_time, c.reason)
        for k, g in guards.items():                       # closed + open P&L vs the cap
            if g.halted:
                continue
            mine = [c for c in open_now if key_of(c) == k]
            unreal = sum(pnl(c.side, c.entry, last.get(c.symbol, c.entry), c.qty, 0) for c in mine)
            if g.check(unreal) == "profit_target":
                for c in mine:
                    close(c, last.get(c.symbol, c.entry), ts, "daily_cap")
    for c in list(open_now):                              # data ended with something open
        close(c, last.get(c.symbol, c.entry), c.exit_time, c.reason)
    for c in cands:
        if not c.state:
            c.state = "skipped"
    return guards


# ------------------------------------------------------------------ the bot
def _size(bot: str, c: Cand, equity: float) -> int:
    risk = equity * RISK_PCT / 100
    max_pos = PDHL_MAX_POSITION if bot != "orb" else 25_000.0 * risk / 100.0
    return position_size(c.entry, c.stop, risk, max_pos)


def run(cfg, journal, data=None, today: date | None = None, say=print, start: date = START,
        groups=GROUPS) -> int:
    """Journal every finished, not-yet-handled session since `start`. Returns trades added."""
    from .pdhl_bot import ET, AlpacaBars
    s = settings()
    bots, cap = s["bots"], s["daily_cap"]
    if not bots:
        say("Copy bots: none switched on in config.toml [copies] bots")
        return 0
    today = today or datetime.now(ET).date()
    if today <= start:
        say(f"Copy bots: first session to trade is {start}; nothing finished yet")
        return 0
    done = {g: {r["session_date"] for b in bots for r in journal.sessions(mode_for(g, b))} for g in groups}
    data = data or AlpacaBars(cfg)
    bars = data.minute_bars(cfg.symbols, start - timedelta(days=60), today)
    news_tbl = news.load()
    p = cfg.strategy

    # per symbol: every day's parts + rolling inputs the ORB rules need (prior day, ATR, opening volume)
    per_sym = {}
    for sym in cfg.symbols:
        parts = split_days(bars.get(sym, []))
        rth_days = {d: x["rth"] for d, x in parts.items() if x["rth"]}
        info, prev_rth = {}, None
        recent_vol, recent_days = deque(maxlen=p.rvol_days), deque(maxlen=15)
        for d, x in parts.items():
            rth = x["rth"]
            avg = (sum(recent_vol) / len(recent_vol)) if len(recent_vol) >= 5 else None
            info[d] = {"rth": rth, "pre": x["pre"], "prev_rth": prev_rth, "atr": _atr(recent_days), "or_avg": avg}
            if rth and rth[-1].ts.time() >= FULL_DAY_LAST_BAR:
                recent_vol.append(opening_volume(rth, p.range_minutes))
                recent_days.append((max(b.high for b in rth), min(b.low for b in rth), rth[-1].close))
            prev_rth = rth or prev_rth
        per_sym[sym] = (info, panel.daily_bars(rth_days))

    new_days = sorted({d.day for _, dl in per_sym.values() for d in dl if start <= d.day < today})
    if not new_days:
        say("Copy bots: no finished sessions to journal yet")
        return 0
    added = 0
    for day in new_days:
        todo = [g for g in groups if day.isoformat() not in done[g]]
        if not todo:
            continue
        # 1. every trade each copy would take today with no cap
        cands: list[Cand] = []
        notes: dict = {}                                    # (bot, sym) -> (outcome, log, or_high, or_low)
        closes = {}
        for sym in cfg.symbols:
            info, daily = per_sym[sym]
            x = info.get(day)
            idx = next((i for i, d in enumerate(daily) if d.day == day), None)
            if x is None or idx is None or not x["rth"]:
                continue
            rth = x["rth"]
            closes[sym] = {b.ts: b.close for b in rth}
            event = news.event_for(sym, day, news_tbl) if p.skip_news else None
            for bot in bots:
                if rth[-1].ts.time() < FULL_DAY_LAST_BAR:
                    notes[(bot, sym)] = ("half_day", ["short session, skipped"], None, None)
                    continue
                if event:
                    notes[(bot, sym)] = ("news", [f"news day ({event}), skipped"], None, None)
                    continue
                if bot == "orb":
                    cs, e = orb_cands(sym, day, rth, x["pre"], x["prev_rth"], x["atr"], x["or_avg"], p)
                    notes[(bot, sym)] = (e.outcome, list(e.log), e.or_high, e.or_low)
                else:
                    cs = pdhl_cands(bot, sym, day, rth, daily[max(0, idx - 30):idx])
                    notes[(bot, sym)] = ("no_setup", [], None, None)
                cands += cs
        cands.sort(key=lambda c: (c.entry_time, c.symbol, c.bot))

        # 2. each group plays the day with its own cap rule and its own accounts
        for g in todo:
            mine = [Cand(**{k: v for k, v in c.__dict__.items() if k != "extra"}) for c in cands]
            equity = {b: STARTING_EQUITY + sum(t["pnl"] for t in journal.trades(mode_for(g, b), closed_only=True))
                      for b in bots}
            for c in mine:
                c.qty = _size(c.bot, c, equity[c.bot])
            key_of = (lambda c: c.bot) if g == "each" else (lambda c: "all")
            guards = walk(mine, closes, key_of, cap)
            for c in mine:
                if c.state != "closed":
                    continue
                mode = mode_for(g, c.bot)
                tr = Trade(symbol=c.symbol, session_date=day, direction=c.side, or_high=c.or_high, or_low=c.or_low,
                           breakout_time=c.breakout_time or c.entry_time, entry_time=c.entry_time, entry=c.entry,
                           stop=c.stop, target=c.target, target_label=c.label)
                tid = journal.open_trade(mode, mode, tr, c.qty)
                risk = abs(c.entry - c.stop)
                sgn = 1 if c.side == "long" else -1
                r = (sgn * (c.final_exit - c.entry) - 2 * SLIP) / risk if risk else 0.0
                journal.close_trade(tid, c.final_time, c.final_exit, c.final_reason, c.pnl, r=r)
                added += 1
            for bot in bots:
                mode = mode_for(g, bot)
                gkey = bot if g == "each" else "all"
                gd = guards.get(gkey)
                for sym in cfg.symbols:
                    if (bot, sym) not in notes:
                        continue
                    outcome, log, oh, ol = notes[(bot, sym)]
                    taken = [c for c in mine if c.bot == bot and c.symbol == sym and c.state == "closed"]
                    skipped = [c for c in mine if c.bot == bot and c.symbol == sym and c.state == "skipped"]
                    lines = list(log)
                    for c in taken:
                        lines.append(f"{c.side} {c.qty} sh @ {c.entry:.2f} {c.entry_time:%H:%M}, stop {c.stop:.2f}, exit "
                                     f"{c.final_exit:.2f} {c.final_time:%H:%M} ({c.final_reason}) P&L ${c.pnl:+.2f}")
                    if skipped:
                        lines.append(f"{len(skipped)} later setup(s) not taken: daily +${cap:,.0f} cap reached")
                    if taken:
                        outcome = "traded"
                    elif skipped:
                        outcome = "capped"
                    journal.save_session(mode, mode, sym, day, outcome, oh, ol, lines)
                pl = round(sum(c.pnl for c in mine if c.bot == bot and c.state == "closed"), 2) + 0.0
                n = sum(1 for c in mine if c.bot == bot and c.state == "closed")
                hit = " | cap hit, stopped for the day" if gd and gd.halted else ""
                say(f"Copy {LABELS[bot]} ({'own' if g == 'each' else 'shared'} cap) {day}: {n} trades, ${pl:+.2f}{hit}")
            if g == "all":
                gd = guards.get("all")
                say(f"Copies sharing one cap {day}: ${gd.realized if gd else 0:+.2f} total"
                    + (" | cap hit" if gd and gd.halted else ""))
    return added
