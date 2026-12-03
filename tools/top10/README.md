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

Bullish: three resistances above (R1-R3) and the first support below (S1).
Bearish: three supports below (S1-S3) and the first resistance above (R1).
Each level comes from swing highs and lows on the chart, clustered, with its reason
written from the data (dates, prices, how many times it turned price, moving averages
or the anchored VWAP inside the zone). If there are not enough real levels the chart
window is widened; projections are used only as a last resort.

## Exit codes

`top10.py`: 0 ok, 2 fewer than ten charts could be drawn.
`publish_top10.py`: 0 live and verified, 1 failed before push (nothing changed),
2 push failed (nothing changed), 3 pushed but not yet visible after waiting.
