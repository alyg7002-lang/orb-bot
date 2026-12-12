"""Export everything the "Paper Trading Bots" dashboard in Claude shows, in one go.

    python scripts/export_dashboard.py OUT_DIR

Writes two files into OUT_DIR:
    paper_trades.json   every paper trade: the four original bots (strategy orb / rsi2 / nr7 / vol_breakout)
                        plus the capped copy bots (strategy copy_each / copy_all, see orb/copies.py)
    trade_candles.csv   1-minute regular-session candles for each saved chart in data/charts
                        (columns k = SYMBOL_YYYY-MM-DD, t = HH:MM ET, o, h, l, c, v)
Only Python's standard library is needed.
"""
import csv
import json
import sqlite3
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "reports"
out_dir.mkdir(parents=True, exist_ok=True)
c = sqlite3.connect(root / "data" / "journal.db")
c.row_factory = sqlite3.Row

# (journal mode, strategy key on the page, label)
BOTS = [("paper", "orb", "ORB"), ("paper_rsi2", "rsi2", "RSI(2)"),
        ("paper_nr7", "nr7", "NR7"), ("paper_vol_breakout", "vol_breakout", "Vol Breakout")]
for g, glabel in (("each", "own cap"), ("all", "shared cap")):
    for key, label in (("orb", "ORB"), ("nr7", "NR7"), ("vol_breakout", "Vol Breakout")):
        BOTS.append((f"copy_{g}_{key}", f"copy_{g}", f"{label} copy ({glabel})"))


def stamp(s):
    return f"{s[5:7]}/{s[8:10]} {s[11:16]}" if s else ""


rows = []
for mode, key, label in BOTS:
    for i, r in enumerate(c.execute("SELECT * FROM trades WHERE mode=? ORDER BY entry_time", (mode,))):
        rows.append({
            "trade": f"{label} #{i + 1}", "strategy": key, "bot": label,
            "session_date": r["session_date"], "symbol": r["symbol"], "direction": r["direction"],
            "entry_time": stamp(r["entry_time"]), "exit_time": stamp(r["exit_time"]),
            "sort_time": r["exit_time"] or r["entry_time"],
            "entry": round(r["entry"], 2), "stop": round(r["stop"], 2) if r["stop"] is not None else None,
            "target": round(r["target"], 2) if r["target"] is not None else None,
            "exit": round(r["exit"], 2) if r["exit"] is not None else None,
            "exit_reason": r["exit_reason"], "qty": r["qty"], "pnl": r["pnl"], "r_multiple": r["r_multiple"],
            "status": "closed" if r["exit"] is not None else "open",
        })
(out_dir / "paper_trades.json").write_text(json.dumps(rows, indent=1))

n_bars = 0
with open(out_dir / "trade_candles.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["k", "t", "o", "h", "l", "c", "v"])
    for p in sorted((root / "data" / "charts").glob("*_*.csv")):
        with open(p, newline="") as src:
            for b in csv.DictReader(src):
                hm = b["ts"][11:16]
                if "09:30" <= hm < "16:00":
                    w.writerow([p.stem, hm, b["open"], b["high"], b["low"], b["close"], b["volume"]])
                    n_bars += 1
print(f"{len(rows)} trades -> {out_dir / 'paper_trades.json'}\n{n_bars} candles -> {out_dir / 'trade_candles.csv'}")
