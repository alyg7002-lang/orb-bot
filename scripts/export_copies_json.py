"""Export every capped copy bot trade (orb/copies.py) to JSON for the "Capped Copy Bots" page in Claude.

Also exports one row per copy bot per session day, so the page can show days that hit the +$200 cap
and days with no trades. Output: {"trades": [...], "days": [...]}.
"""
import json, sqlite3, sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
out = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "reports" / "copy_trades.json"
c = sqlite3.connect(root / "data" / "journal.db")
c.row_factory = sqlite3.Row
BOTS = [("orb", "ORB"), ("nr7", "NR7"), ("vol_breakout", "Vol Breakout")]
GROUPS = [("each", "Own $200 cap"), ("all", "Shared $200 cap")]


def stamp(s):
    return f"{s[5:7]}/{s[8:10]} {s[11:16]}" if s else ""


trades, days = [], []
for g, glabel in GROUPS:
    for key, label in BOTS:
        mode = f"copy_{g}_{key}"
        for i, r in enumerate(c.execute("SELECT * FROM trades WHERE mode=? ORDER BY entry_time", (mode,))):
            trades.append({
                "trade": f"{label} copy ({'own' if g == 'each' else 'shared'} cap) #{i + 1}",
                "group": glabel, "bot": label, "strategy": key,
                "session_date": r["session_date"], "symbol": r["symbol"], "direction": r["direction"],
                "entry_time": stamp(r["entry_time"]), "exit_time": stamp(r["exit_time"]),
                "sort_time": r["exit_time"] or r["entry_time"],
                "entry": round(r["entry"], 2), "stop": round(r["stop"], 2) if r["stop"] is not None else None,
                "exit": round(r["exit"], 2) if r["exit"] is not None else None,
                "exit_reason": r["exit_reason"], "qty": r["qty"], "pnl": r["pnl"], "r_multiple": r["r_multiple"],
                "status": "closed" if r["exit"] is not None else "open",
            })
        per_day = {}
        for s in c.execute("SELECT session_date, outcome FROM sessions WHERE mode=?", (mode,)):
            per_day.setdefault(s["session_date"], []).append(s["outcome"])
        for d, outcomes in sorted(per_day.items()):
            day_trades = [t for t in trades if t["strategy"] == key and t["group"] == glabel and t["session_date"] == d]
            days.append({"group": glabel, "bot": label, "session_date": d, "trades": len(day_trades),
                         "pnl": round(sum(t["pnl"] or 0 for t in day_trades), 2),
                         "cap_hit": any(t["exit_reason"] == "daily_cap" for t in day_trades) or "capped" in outcomes,
                         "skipped_news": all(o in ("news", "half_day") for o in outcomes)})
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps({"trades": trades, "days": days}, indent=1))
print(f"{len(trades)} copy trades, {len(days)} bot-days -> {out}")
