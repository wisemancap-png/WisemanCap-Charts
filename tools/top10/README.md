# Members-only Top 10

After every close the run scans all 128 watchlist stocks, picks the ten strongest
setups (daily and weekly together), draws each one in 8K and publishes them,
encrypted, to the members-only Top 10 on www.wisemancap.com/inside/charts/.

## Files

| File | What it does |
|---|---|
| `top10.py` | Scans, scores, writes chart specs, draws and checks the charts. |
| `publish_top10.py` | Checks the result, makes the page images, encrypts everything and publishes it to the `live` branch. |
| `members_pub.pem` | The site's public key. Only the site holds the private key (Pages secret `TOP10_KEY`). |

Never commit price data, specs or charts to this repo: it is public. Keep them in a
work folder outside the clone.

## Run

```
python3 -I tools/top10/top10.py build --bars BARS_DIR --asof 2026-12-03 --work WORK_DIR [--volumes VOL.json]
python3 -I tools/top10/publish_top10.py --top10 WORK_DIR/out/top10.json --dry-run
python3 -I tools/top10/publish_top10.py --top10 WORK_DIR/out/top10.json
```

- `BARS_DIR` holds one Twelve Data daily file per symbol, `<SYMBOL>.csv`
  (`get_time_series` interval 1day, outputsize 2200, `;` separated, newest first).
  Weekly bars are built from the daily ones.
- `--volumes VOL.json` (`{"IBM": 13604287, ...}`) replaces the last bar's volume with a
  second source's figure (Alpha Vantage GLOBAL_QUOTE "06. volume") when Twelve Data's
  is wrong. `top10.py` lists volumes more than 3x or under a third of their 20-day
  median in `WORK_DIR/suspects.txt`; check the picks among them.
- Flat zero-volume bars (before a listing, or a trading halt) and any history before a
  gap of more than 30 days are dropped.
- Symbols with fewer than 220 daily bars (recent listings) are skipped.

## How a setup is picked

Each symbol is scored on its daily chart and on its weekly chart. Setups: 20-bar range
breakout or breakdown, double bottom or top, reclaiming or losing the 200 SMA, and a
test of support or resistance. The score is the number of the 16 confluences in
`draw_chart.py` that pass. Each symbol keeps its best setup; the ten highest scores
win (ties: triggered before testing before forming, then weekly first). The score
on the drawn chart must match the scan's.

Weekly scans use completed weeks only. The current week is added on the week's last
trading day (holidays handled; `--week-done yes|no` overrides), so Monday to Thursday
the weekly setups are the same as last week's close, rescored from fresh bars.

## Levels

Bullish: three resistances above (R1-R3) and two supports below (S1-S2).
Bearish: three supports below (S1-S3) and two resistances above (R1-R2).
Two each side is the minimum (Dec 19); up to two more each side go in a smaller "Secondary" row.
Each level comes from swing highs and lows on the chart, clustered, with its reason
written from the data (dates, prices, how many times it turned price, moving averages
or the anchored VWAP inside the zone). If there are not enough real levels the chart
window is widened; projections are used only as a last resort.

## Exit codes

`top10.py`: 0 ok, 2 fewer than ten charts could be drawn.
`publish_top10.py`: 0 live and verified, 1 failed before push (nothing changed),
2 push failed (nothing changed), 3 pushed but not yet visible after waiting.

## Dec 19 2026 rules (Kaushik: "Yes, make those changes", "I want to make the best charts")
- Levels: recent first. Within the last 63 daily / 26 weekly bars: highs (lows) not taken out since, bounce
  closing highs (drop closing lows) no later bar has closed beyond, this bar's own high (low), the 200 SMA, and
  the lead setup's own trigger close. Older swing zones fill in only after those. Levels sit at least
  min(0.6 ATR, 3% of price) apart. Watchlist: exactly 2 above and 2 below; Top 10 keeps 3+1.
- Stage: a sweep or a 20-period SMA reclaim (loss) is PENDING until a close clears the closing high (low) of the
  last bounce before it (`confirm_level`), e.g. NVDA weekly needs a weekly close above $150.49. The chart says
  "pending" (the code still stores `forming`).
- Volume profile and POC: last 2 years (`VP_BARS`). AVWAP: from the latest major pivot (52-week high or low,
  whichever came last, at least 5 bars old), e.g. NVDA from the Oct 2026 high.
- Company names: `names.json` (Massive reference tickers, cleaned by hand). Add a symbol there when the scan list grows.

### Dec 19 2026, second pass (his notes on ChatGPT's revised NVDA charts)
- Badge "CONFIRMATION PENDING" when the early trigger is met but the real one isn't; the line under the pills says
  what already happened ("20-day reclaim met at $139.39. Confirms on a daily close above $150.57.").
- Levels: the nearest meaningful zone first (older swing zones too, e.g. $143.44), then the zone that decides the
  setup (trigger on the setup's side, fail level on the other), then recent, then older. Recent 2-bar swings and the
  early trigger are candidates; recent and older zones at the same price merge (max 3% wide). Ranges are shown
  when a zone's pivots spread 0.25% or more. Fail levels: the setup's own, plus the broader one from the earlier
  setup ("the broader rebound fails below $118.25").
- One plotted AVWAP (Wiseman one-line rule), anchored at the latest 52-week pivot on DAILY bars, the same on both
  charts (NVDA: Dec 16 low, $132.88). The other pivot's AVWAP is quoted in LEVELS ("Oct 6 high AVWAP $161.84 overhead").
- Weekly charts take --daily-data: their AVWAP and volume profile come from daily bars (last 504 sessions, 60 bins),
  so both NVDA charts show POC $179.36. Watchlist daily window: 469 bars.
