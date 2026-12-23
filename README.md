# ORB Retest Bot

> **Runs in the cloud on GitHub Actions** (free, public repo). Every weekday:
> - **Morning run (from ~8:07 ET):** waits for the open, takes entries until 11:35 ET, then exits. Alpaca keeps each trade's stop and target working on its own servers.
> - **Close-out run (from ~14:47 ET):** waits until 15:55 ET, records stop/target fills and closes anything still open at 15:55 ET.
> - After each run the trade journal (`data/journal.db`), log (`data/live_log.txt`) and dashboard (`reports/dashboard.html`) are committed back to the repo.
>
> Your laptop doesn't need to be on. Alpaca keys live in **Settings → Secrets and variables → Actions** as `ALPACA_API_KEY` and `ALPACA_SECRET_KEY` (never in the code).
> To run a job by hand: **Actions → ORB paper bot → Run workflow**. To pause the bot: **Actions → ORB paper bot → ⋯ → Disable workflow**.
> **Half days** (early close, e.g. 12/24): the morning run stays on until the close and flattens at close − 5 min; there's no close-out run.
> **Dashboard:** `python scripts/export_dashboard.py OUT_DIR` writes the trades (all bots + capped copies) and candles for the "Paper Trading Bots" page in Claude, refreshed by a Claude scheduled task after each run.
> GitHub's scheduler often starts runs late (25 min on 10/21, 2h40m on 10/26), so each run has several backup triggers; the first one inside its time window runs and the rest skip. A run also skips if today's run is already saved (`scripts/already_ran.sh`), and a run that broke is saved as "... ET (failed)". A morning run that starts after 11:20 ET is skipped for the day.

Paper-trades your opening range breakout + retest strategy on SPY, QQQ, NVDA, TSLA and AAPL
(the five tickers with the most options volume). It backtests on real history, paper trades
live on an Alpaca paper account, and keeps every trade and every day's setup in its own
journal with a stats dashboard.

**No real money. Ever.** The bot refuses to run if `paper = false`.

---

## How it works (the 30-second version)

```
Alpaca 5-min candles ──▶ strategy.py (the rules) ──▶ journal.db ──▶ dashboard.html
                              ▲                          ▲
        backtest.py (history) ┘    live.py (today) ──────┘──▶ bracket orders on Alpaca paper
```

The key design choice: **the backtest and live bot share one rules engine** (`orb/strategy.py`).
It eats one candle at a time and doesn't know whether that candle is from last March or from
five seconds ago. So if live results drift from backtest results, the cause is the market
(or fills), not two different versions of your rules.

### The rules (all adjustable in `config.toml`)
1. **Range**: high/low of 9:30–9:45 ET.
2. **Breakout**: a 5-min candle *closes* outside the range. Wicks don't count.
3. **Retest**: price comes back to the range edge (within 10% of the range width).
4. **Confirm**: a candle closes back in the breakout direction *and* is the right color
   (green for longs, red for shorts). Entry = that close.
5. **Stop**: back inside the range. Midpoint by default. Set `stop_mode = "opposite"` for the far side.
6. **Target**: nearest key level at least 1R away. Candidates are prior day high/low and
   premarket high/low. If none qualifies, the target is 2R.
7. **Exit**: stop, target, or flat at 15:55. One trade per ticker per day, and no entries after 11:30.

If the stop and target both get hit in the same candle, the backtest assumes the **stop hit first**.
That makes results slightly worse than reality on purpose. Backtests lie optimistically, so this
one leans the other way.

### "Compliance" table
Every day, every ticker gets an outcome: `traded`, `no_retest` (broke out and ran without you),
`invalidated` (fake breakout), or `no_breakout`. That table answers your real question:
*which of these five actually respect the pattern, and how often?*

---

## Setup on your Windows laptop (about 15 minutes)

**1. Install Python 3.12+** from python.org. On the first installer screen, check
**"Add python.exe to PATH"**. Then, in a terminal inside this folder:
```
pip install -r requirements.txt
```

**2. Get free Alpaca paper keys.** Sign up at alpaca.markets, switch to **Paper Trading**,
and generate API keys. Save them as environment variables (not in the code):
```
setx ALPACA_API_KEY "your key"
setx ALPACA_SECRET_KEY "your secret"
```
Close and reopen the terminal afterward. Never paste these into chat or commit them to GitHub.

**3. Smoke test with fake data** (no keys needed):
```
python -m orb demo
python -m unittest discover -s tests -t .
```
The demo should show roughly zero or negative results, because it's a random walk.
If it ever shows a big edge on fake data, something is broken.

**4. Backtest on real history:**
```
python -m orb backtest              # last 365 days, all 5 tickers
python -m orb backtest --days 90 --symbols SPY QQQ
```

**5. Paper trade live.** Start it before 9:45 ET:
```
python -m orb live                  # sends bracket orders to Alpaca paper
python -m orb live --no-broker      # just watches and simulates, no orders
```
Leave the window open. It stops itself after the close. Each trade is a **bracket order**, so
Alpaca holds your stop and target server-side. If your laptop sleeps, the trade is still protected.
The bot won't take a stale signal it missed while offline.

**6. Run it automatically every weekday:** Task Scheduler → Create Basic Task → Daily, 9:20 AM →
Start a program → `run_live.bat` in this folder. Then edit the task's trigger and select weekdays only.
Set your laptop to stay awake while plugged in.

**7. Look at results anytime:**
```
python -m orb report                # opens reports/dashboard.html
python -m orb export                # reports/trade_log_paper.csv, your written trade log
```

---

## Honest limits

- **IEX data (free live feed) is about 2–3% of total volume.** The candle shapes are close to
  the real tape but not identical, so a live setup can occasionally differ from what TradingView
  shows. Backtests use full SIP data.
- **Paper fills are optimistic.** Real fills have more slippage, especially on TSLA and NVDA.
- **This is stocks, not MES.** These tickers track the same market you'd trade with MES (SPY ≈ /ES),
  but treat the results as research on the pattern, not proof that MES will pay.
- **Under 30 trades means nothing.** The dashboard warns you. Under 100 is still noisy.
- **Don't curve-fit.** If you tweak settings until the backtest looks amazing, you've fit the past,
  not found an edge. Change one thing at a time, then confirm it on paper going forward.

## The other paper bots (journal-only, no Alpaca orders)

| Bot | Rules | Runs | Since |
|---|---|---|---|
| RSI(2) pullback (`orb/rsi2.py`) | Connors & Alvarez: above 200-day avg + RSI(2) < 5, buy near close, out on a close above the 5-day avg | close-out run | 10/28/2026 |
| NR7 breakout (`orb/pdhl.py`) | Crabel: yesterday = narrowest range of 7 days, trade the break of yesterday's high/low, stop mid of yesterday, flat 15:55 | morning run journals the previous session | 11/03/2026 |
| Volatility breakout (`orb/pdhl.py`) | Larry Williams: break of today's open +/- 50% of yesterday's range, stop at the open, flat 15:55 | morning run journals the previous session | 11/03/2026 |

The two prior-day bots were picked on 11/03/2026 from 6 published prior-day high/low setups by a rule
written before the test (`python scripts/pdhl_lab.py`, results in `data/pdhl_lab.txt`). They replay
each finished session on full SIP 1-min bars with the exact backtest code, so a trade shows up the
morning after it happens. Both were roughly break-even in the latest year of the backtest: they are
on paper to find out, not because they're proven.

### Capped copy bots (`orb/copies.py`, 12/09/2026 to 12/22/2026, now OFF)

**Turned off 12/23/2026.** The workflow no longer runs them; their past trades stay in the journal. How they worked:

Copies of the ORB, NR7 and Volatility Breakout bots with two changes: they **re-enter after every exit**
(the originals take one trade per ticker per day) until each bot's entry cutoff (ORB 11:30, NR7 12:00,
Vol Breakout 15:00), and they **stop for the day at +$200** (closed + open P&L, checked every minute;
anything open is closed at that minute's close). There is **no daily loss limit**. Two versions run side
by side: each copy with its **own** +$200 cap (`copy_each_*`), and the three copies sharing **one** +$200
cap (`copy_all_*`). Each copy has its own $10,000 account at 1% risk. Settings: `config.toml` → `[copies]`.
They replay finished sessions the next morning like the prior-day bots and send no orders, so the
originals are unaffected. These rules were **not backtested** before going on paper.
`python scripts/export_copies_json.py` exports their trades for the "Capped Copy Bots" page.

## Files

| File | What it does |
|---|---|
| `orb/strategy.py` | The rules. Read this one first. |
| `orb/backtest.py` | Replays history through the rules |
| `orb/live.py` | Live loop + Alpaca bracket orders |
| `orb/journal.py` | SQLite journal (`data/journal.db`) |
| `orb/stats.py` | Win rate, expectancy, profit factor, drawdown, compliance |
| `orb/report.py` | Builds the dashboard |
| `config.toml` | Every knob |
| `tests/` | 26 tests; run them after any change |
