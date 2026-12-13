"""Tweak search for the ORB 5-min FVG copy (12/13/2026).

Each variant changes some of orb/fvg5.Params. Selection rules were fixed BEFORE any run:
  PICK on period A only (Oct 16 2023 - Oct 16 2025): win rate >= 60%, avg R > 0, >= 30 trades.
  CONFIRM on period B (Oct 17 2025 - yesterday), checked once: win rate >= 60%, avg R > 0, >= 15 trades.
  A variant "passes" only if it is picked on A and confirmed on B.
Variants come from data/fvg5_variants.json: {"round": n, "variants": [{"name": ..., "params": {...}}, ...]}.

    python scripts/fvg5_search.py     -> data/fvg5_search_round<n>.txt and .json
"""
from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from fvg5_lab import A_START, B_START, ET, FETCH_START, fetch_robust, score  # noqa: E402
from orb import config, fvg5, news  # noqa: E402
from orb.sessions import split_days  # noqa: E402

DAYS = None  # filled in each worker: list of (period, symbol, day, pre, rth)


def _load():
    global DAYS
    cfg = config.load()
    end = datetime.now(ET).date()
    bars = fetch_robust(cfg, FETCH_START, end, say=lambda m: None)
    tbl = news.load()
    out = []
    split = {sym: split_days(bars[sym]) for sym in cfg.symbols}
    spy = {d: p["rth"] for d, p in split.get("SPY", {}).items()}
    for sym in cfg.symbols:
        hist = []                                     # (close, true range) of earlier full days
        for day, parts in sorted(split[sym].items()):
            rth = parts["rth"]
            full = bool(rth) and rth[-1].ts.time() >= time(15, 45)
            ctx = {}
            if len(hist) >= 20:
                ctx = {"atr14": sum(tr for _, tr in hist[-14:]) / 14, "sma20": sum(c for c, _ in hist[-20:]) / 20,
                       "prev_close": hist[-1][0], "spy_rth": spy.get(day, [])}
            if full:
                hi_, lo_ = max(b.high for b in rth), min(b.low for b in rth)
                pc = hist[-1][0] if hist else rth[0].open
                hist.append((rth[-1].close, max(hi_ - lo_, abs(hi_ - pc), abs(lo_ - pc))))
            if day < A_START or day >= end or not full:
                continue
            if news.event_for(sym, day, tbl):
                continue
            out.append(("A" if day < B_START else "B", sym, day, parts["pre"], rth, ctx))
    DAYS = out


def evaluate(v):
    if DAYS is None:
        _load()
    params = dict(v["params"])
    if "entry_cutoff" in params:
        params["entry_cutoff"] = time.fromisoformat(params["entry_cutoff"])
    p = fvg5.Params(**params)
    res = {"A": [], "B": []}
    reasons = {"A": {}, "B": {}}
    for per, sym, day, pre, rth, ctx in DAYS:
        for t in fvg5.run_day(sym, day, pre, rth, p, ctx=ctx):
            res[per].append((t.entry_time, t.r))
            reasons[per][t.exit_reason] = reasons[per].get(t.exit_reason, 0) + 1
    out = {"name": v["name"], "params": params}
    for per in "AB":
        out[per] = score([r for _, r in sorted(res[per])])
        out[per]["exits"] = reasons[per]
    a, b = out["A"], out["B"]
    out["picked_on_A"] = a.get("trades", 0) >= 30 and a["win_rate"] >= 0.60 and a["avg_r"] > 0
    out["confirmed_on_B"] = out["picked_on_A"] and b.get("trades", 0) >= 15 and b["win_rate"] >= 0.60 and b["avg_r"] > 0
    return out


def fmt(m):
    if not m.get("trades"):
        return f"{0:4d}       -        -      -"
    return f"{m['trades']:4d}  {m['win_rate']:6.1%}  {m['avg_r']:+7.3f}  {m['pf']:5.2f}"


def main():
    spec = json.loads((ROOT / "data" / "fvg5_variants.json").read_text())
    rnd, variants = spec["round"], spec["variants"]
    _load()                                    # downloads/caches once before the workers fork
    with ProcessPoolExecutor(max_workers=os.cpu_count() or 2) as ex:
        results = list(ex.map(evaluate, variants, chunksize=4))
    results.sort(key=lambda r: (not r["picked_on_A"], -(r["A"].get("win_rate", 0) if r["A"].get("avg_r", -1) > 0 else 0),
                                -r["A"].get("avg_r", -9)))
    L = [f"ORB 5-min FVG tweak search, round {rnd}, run {datetime.now(ET):%Y-%m-%d %H:%M} ET, {len(variants)} variants",
         "Pick on A (win >= 60%, avg R > 0, >= 30 trades); confirm once on B (win >= 60%, avg R > 0, >= 15 trades).",
         "", f"{'variant':58s} | {'A: n    win%    avgR     PF':30s} | {'B: n    win%    avgR     PF':30s} | result"]
    for r in results:
        tag = "PASS" if r["confirmed_on_B"] else ("picked on A, failed B" if r["picked_on_A"] else "")
        L.append(f"{r['name'][:58]:58s} | {fmt(r['A']):30s} | {fmt(r['B']) if r['picked_on_A'] else '(not checked)':30s} | {tag}")
    passed = [r for r in results if r["confirmed_on_B"]]
    L += ["", f"PASSED (picked on A and confirmed on B): {len(passed)}"]
    for r in passed:
        L.append(f"  {r['name']}: {json.dumps(r['params'])}")
        L.append(f"    exits A {r['A']['exits']} | B {r['B']['exits']}")
    text = "\n".join(L)
    print(text)
    (ROOT / "data" / f"fvg5_search_round{rnd}.txt").write_text(text + "\n")
    for r in results:                          # period B stays unseen for anything not picked on A
        if not r["picked_on_A"]:
            r["B"] = "not checked"
    (ROOT / "data" / f"fvg5_search_round{rnd}.json").write_text(json.dumps(results, default=str))


if __name__ == "__main__":
    main()
