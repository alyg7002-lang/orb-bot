"""3-year backtest of the new "ORB 5-min FVG" copy (orb/fvg5.py), side by side with the original ORB bot.

Period A: Oct 16 2023 - Oct 16 2025. Period B: Oct 17 2025 - yesterday. Same rules, unchanged, in both.
Both bots: same 5 tickers, same 1-min SIP candles, news days skipped, half days skipped,
$0.01/share each way, stop checked before target when one candle touches both.

    python scripts/fvg5_lab.py        (needs Alpaca keys the first time; caches 1-min bars in data/cache)
Writes data/fvg5_lab.txt (the report) and data/fvg5_lab.json (every trade with its reasons).
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from orb import config, fvg5, news
from orb.data import CACHE, fetch_bars, load_cache, save_cache
from orb.sessions import split_days

ET = ZoneInfo("America/New_York")
A_START, B_START = date(2023, 10, 16), date(2025, 10, 17)
FETCH_START = date(2023, 9, 1)


def fetch_robust(cfg, start_day, end_day, say=print):
    """1-min bars downloaded one month at a time, each month cached on its own and retried up to
    8 times (Alpaca's data server dropped connections mid-download on 12/12). A rerun resumes."""
    import time as _t
    out = {}
    chunk_dir = CACHE / "months"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    for sym in cfg.symbols:
        bars, m = [], date(start_day.year, start_day.month, 1)
        while m <= end_day:
            nxt = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
            last_full = nxt <= end_day                           # finished months are cached for good
            path = chunk_dir / f"{sym}_1m_{m:%Y%m}.csv.gz"
            got = load_cache(sym, 1, path) if (path.exists() and last_full) else None
            if got is None:
                a = datetime.combine(m, time(0), ET)
                b = datetime.combine(min(nxt, end_day), time(0), ET)
                for attempt in range(8):
                    try:
                        got = fetch_bars(cfg, [sym], a, b, cfg.backtest_feed, 1)[sym]
                        break
                    except Exception as e:
                        wait = min(15 * 2 ** attempt, 180)
                        say(f"  {sym} {m:%Y-%m}: download failed ({type(e).__name__}), retry {attempt + 1}/8 in {wait}s")
                        _t.sleep(wait)
                else:
                    raise SystemExit(f"{sym} {m:%Y-%m}: Alpaca data server unreachable after 8 tries")
                if last_full:
                    save_cache(sym, 1, got, path)
            bars += got
            m = nxt
        say(f"  {sym}: {len(bars):,} bars")
        out[sym] = bars
    return out


def score(rs):
    n = len(rs)
    if not n:
        return {"trades": 0}
    wins, loss = [r for r in rs if r > 0], [r for r in rs if r <= 0]
    eq = peak = dd = 0.0
    streak = worst = 0
    for r in rs:
        eq += r; peak = max(peak, eq); dd = max(dd, peak - eq)
        streak = streak + 1 if r <= 0 else 0
        worst = max(worst, streak)
    return {"trades": n, "win_rate": len(wins) / n, "avg_r": sum(rs) / n, "total_r": sum(rs),
            "avg_win": sum(wins) / len(wins) if wins else 0.0, "avg_loss": sum(loss) / len(loss) if loss else 0.0,
            "pf": sum(wins) / -sum(loss) if loss and sum(loss) < 0 else 99.0, "max_dd_r": dd, "lose_streak": worst}


def row(name, per, m, months):
    if not m["trades"]:
        return f"{name:22s} {per:3s}      0"
    return (f"{name:22s} {per:3s} {m['trades']:6d} {m['trades'] / months:7.1f} {m['win_rate']:6.1%} {m['avg_r']:+7.3f} "
            f"{m['avg_win']:+7.2f} {m['avg_loss']:+7.2f} {m['pf']:5.2f} {m['total_r']:+7.1f} {m['total_r'] * 100:+8.0f} "
            f"{m['max_dd_r']:7.1f} {m['lose_streak']:6d}")


def original_orb(cfg, bars, end):
    """The unchanged original ORB bot through its own backtest engine. Returns {period: [(day, sym, r)]}."""
    from orb.backtest import run_backtest
    from orb.journal import Journal
    tmp = ROOT / "data" / "cache" / "fvg5_lab_original.db"
    tmp.unlink(missing_ok=True)
    j = Journal(tmp)
    run_backtest(bars, cfg, j, mode="backtest", label="fvg5-lab-original", first_day=A_START)
    c = sqlite3.connect(tmp)
    out = {"A": [], "B": []}
    for d, sym, r in c.execute("SELECT session_date, symbol, r_multiple FROM trades WHERE mode='backtest' AND r_multiple IS NOT NULL ORDER BY entry_time"):
        day = date.fromisoformat(d)
        if A_START <= day < end:
            out["A" if day < B_START else "B"].append((day, sym, r))
    return out


def main():
    cfg = config.load()
    end = datetime.now(ET).date()
    print(f"Loading 1-min bars {FETCH_START} to {end}...")
    bars = fetch_robust(cfg, FETCH_START, end)
    news_tbl = news.load()

    trades = {"A": [], "B": []}
    days_seen = {"A": 0, "B": 0}
    why_no_trade = {"A": Counter(), "B": Counter()}
    for sym in cfg.symbols:
        for day, parts in split_days(bars[sym]).items():
            rth = parts["rth"]
            if day < A_START or day >= end or not rth or rth[-1].ts.time() < time(15, 45):
                continue
            per = "A" if day < B_START else "B"
            if news.event_for(sym, day, news_tbl):
                continue
            days_seen[per] += 1
            log = []
            ts = fvg5.run_day(sym, day, parts["pre"], rth, fvg5.Params(), log)
            trades[per] += ts
            if not ts:
                text = " ".join(log)
                reason = ("failed FVG" if "failed" in text else
                          "no engulfing / EMA disagreed after retest" if "Retest" in text else
                          "FVG never retested 50%" if "waiting for a 50% retest" in text else
                          "FVG didn't overlap range" if "doesn't overlap" in text else
                          "strong breakout but no FVG" if "no fair value gap" in text else
                          "breakout candles too weak" if "weak" in text else "never closed outside the range")
                why_no_trade[per][reason] += 1

    months = {"A": (B_START - A_START).days / 30.44, "B": max((end - B_START).days / 30.44, 1)}
    orig = {"A": [], "B": []}
    orig_err = None
    try:
        orig = original_orb(cfg, bars, end)
    except Exception as e:                          # the comparison must never stop the new bot's results
        orig_err = repr(e)

    hdr = f"{'bot':22s} {'per':3s} {'trades':>6s} {'/month':>7s} {'win%':>6s} {'avgR':>7s} {'avgWin':>7s} {'avgLoss':>7s} {'PF':>5s} {'totalR':>7s} {'$@100':>8s} {'maxDD_R':>7s} {'streak':>6s}"
    L = [f"ORB 5-min FVG vs original ORB, 3-year backtest, run {datetime.now(ET):%Y-%m-%d %H:%M} ET",
         f"Tickers: {', '.join(cfg.symbols)} | A = {A_START} to {B_START - timedelta(days=1)} | B = {B_START} to {end - timedelta(days=1)}",
         "1-min SIP candles. News days and half days skipped. $0.01/share each way. Stop checked before target.",
         "$ column = total at $100 risk per trade (no compounding).", "", hdr]
    summary = {}
    for name, src in (("ORB 5-min FVG (new)", {p: [t.r for t in sorted(trades[p], key=lambda t: t.entry_time)] for p in "AB"}),
                      ("Original ORB", {p: [r for _, _, r in orig[p]] for p in "AB"})):
        summary[name] = {}
        for per in "AB":
            m = score(src[per]); summary[name][per] = m
            L.append(row(name, per, m, months[per]))
    if orig_err:
        L.append(f"(original ORB comparison failed: {orig_err})")

    L += ["", "New bot: how trades ended (A | B)"]
    for reason in ("target", "stop", "2h_profit", "2h_breakeven", "time", "eod"):
        a = [t.r for t in trades["A"] if t.exit_reason == reason]
        b = [t.r for t in trades["B"] if t.exit_reason == reason]
        if a or b:
            L.append(f"  {reason:13s} {len(a):5d} trades avg {sum(a) / len(a) if a else 0:+.2f}R | {len(b):5d} trades avg {sum(b) / len(b) if b else 0:+.2f}R")
    L += ["", "New bot: avg R by side and ticker, A | B (info only, not for tuning)"]
    for label, f in [("long", lambda t: t.side == "long"), ("short", lambda t: t.side == "short")] + \
                    [(s, (lambda s: lambda t: t.symbol == s)(s)) for s in cfg.symbols]:
        a = [t.r for t in trades["A"] if f(t)]
        b = [t.r for t in trades["B"] if f(t)]
        L.append(f"  {label:6s} {(f'{sum(a) / len(a):+.3f}R ({len(a)})' if a else '-'):>16s} | {(f'{sum(b) / len(b):+.3f}R ({len(b)})' if b else '-'):>16s}")
    L += ["", "New bot: stock-days checked and why most had no trade (A | B)"]
    L.append(f"  stock-days checked: {days_seen['A']} | {days_seen['B']}; with a trade: "
             f"{len({(t.symbol, t.day) for t in trades['A']})} | {len({(t.symbol, t.day) for t in trades['B']})}")
    for reason in sorted(set(why_no_trade["A"]) | set(why_no_trade["B"]), key=lambda r: -why_no_trade["A"][r]):
        L.append(f"  {reason:42s} {why_no_trade['A'][reason]:5d} | {why_no_trade['B'][reason]:5d}")

    passed = all(summary["ORB 5-min FVG (new)"][p].get("trades", 0) >= 30 and summary["ORB 5-min FVG (new)"][p]["avg_r"] > 0 for p in "AB")
    L += ["", "Check written before the test: avg R > 0 in BOTH periods with >= 30 trades each.",
          f"RESULT: {'PASSES' if passed else 'DOES NOT PASS'}"]
    text = "\n".join(L)
    print(text)
    (ROOT / "data" / "fvg5_lab.txt").write_text(text + "\n")
    (ROOT / "data" / "fvg5_lab.json").write_text(json.dumps(
        {"summary": summary, "passed": passed, "trades": {p: [t.as_dict() for t in trades[p]] for p in "AB"}}, default=str))


if __name__ == "__main__":
    main()
