# Wiseman Capital chart drawer

`draw_chart.py` is the exact code behind the four charts approved on Nov 28, 2026 (SPY and QQQ, daily and weekly, close of Nov 27). Given the bars and a spec, it draws one 7680x4320 (8K) PNG in that style. It also refuses to write a chart that breaks any of the rules below.

The run picks the levels, reasons, markers and pattern text, and writes them to a spec. The script checks those choices against the bars and draws the chart.

## Run it

```
python3 draw_chart.py --symbol SPY --tf daily  --data SPY_1day.json  --weekly-data SPY_1week.json \
                      --spec SPY_daily.json  --out SPY_daily.png
python3 draw_chart.py --symbol SPY --tf weekly --data SPY_1week.json \
                      --spec SPY_weekly.json --out SPY_weekly.png --asof 2026-11-27
```

Call it with `python3 -I` (the shared project folder is mounted noexec, so never run it as `./draw_chart.py`).

Dependencies: Python 3, matplotlib (tested on 3.11), pandas (3.0), numpy (2.5) and the DejaVu fonts that ship with matplotlib.

### Exit codes

- **0:** the PNG was written and every check passed.
- **2:** a check failed. Each failure is printed as `CHECK FAILED: ...`, saying what to change, and no PNG is written.
- **`--force`:** writes the PNG anyway. Use it only for looking at a chart, never for one that will be published.

`WARNING:` lines don't stop the drawing. Fix them anyway, for example too few bars for the 200 SMA, or a weekly chart with no `--asof`.

## Inputs

**`--data`** holds the bars for this timeframe. It can be:

- Twelve Data `time_series` JSON (`{"meta":…, "values":[…], "status":"ok"}`, newest first, string values are fine)
- a bare list of bar objects
- Twelve Data CSV (`;` separated)

How many bars to fetch (`outputsize`):

| Chart | Bars to fetch | Why |
|---|---|---|
| Daily | 600 | The window is `nbars` (313 for Sep 2025 to Nov 2026), and the 200-day SMA needs `nbars + 200` bars to run the whole window. |
| Weekly | 420 | The window is 157 weeks (3 years), and the 200-week SMA needs 357. 260 would cut the 200-week line, so it won't match the approved look. |

**`--weekly-data`** applies to daily charts only. It holds the weekly bars for the "weekly S/R at trigger" confluence test. Without it, weeks are built from the daily bars (W-MON, labelled by week start), but pass the Twelve Data weekly file so the score matches.

**`--asof`** is the close date printed in the footer. Twelve Data labels weekly bars by the Monday the week starts, so a weekly chart needs this, or `"asof"` in its spec. A daily chart uses its last bar.

## The spec (JSON)

Working examples are in `specs/2026-11-27/` (all four approved charts) and `specs/2026-12-03/` (the latest SPY and QQQ daily specs, a good starting point for the next close).

### Top-level fields

| Field | Meaning |
|---|---|
| `sym`, `tf` | Ticker and `"Daily"` or `"Weekly"`. They must match `--symbol` and `--tf`. |
| `nbars` | Bars in the chart window. Daily needs at least 1 year, weekly 2 to 3 years, and more if a level's origin is older, so the chart shows where every level comes from. |
| `vp_bars`, `vp_label`, `vp_desc` | Bars used for the volume profile, its label (text in brackets is the span) and, optionally, the words the POC box uses for the window. Since Dec 19 2026 the scans use the last 2 years: `vp_bars` 504 daily / 104 weekly, `"last 2 yr (104 weeks)"`, `"the last 2 years"`. The y-axis always includes the POC. |
| `name`, `exchange` | Optional. Company name and exchange shown beside the ticker (from tools/top10/names.json). |
| `ypad` | Optional. Space above and below the price range as a share of it (default 0.05). Raise it (e.g. 0.15) to make room for the callout box on a crowded chart. |
| `bias`, `badge` | `BULLISH` or `BEARISH`, and the badge text (e.g. `"BULLISH · PENDING"`). |
| `pattern` | Pattern name shown under the badge. |
| `trigger`, `trig_from_date` | Trigger price (orange dashed line), and the date the line starts from. |
| `av_anchor`, `av_label`, `av_leg`, `av_desc` | AVWAP anchor date, plus its chart label, legend text and the description in the LEVELS panel. |
| `gap_near`, `retest`, `htf_ok` | True or false for the three confluences the data alone can't decide: open gap nearby, retest of a broken level, higher-timeframe trend agrees. The other 13 are computed. |
| `why` | WHY panel text, 5 lines at most. The passing confluences are added after it. |
| `trigger_txt`, `inval_txt`, `target_txt`, `target_lab` | LEVELS panel lines; `target_lab` (default `"Target"`) is `"Next tests"` when the line lists the next levels. |
| `bigbar`, `vol_note` | `vol_note` is added to the last bar's volume (e.g. `" (half-day)"`). `bigbar` is kept in specs but no longer printed: since Dec 19 2026 FLOWS shows volume vs its 20-bar average, RSI(14), MACD(12,26,9) and its signal, CMF(20) money flow, ROC(12), the value area and the POC. |
| `asof` | Optional footer date, the same as `--asof`. |

### `callout`

The pattern callout sits outside the candles. Its fields:

| Field | Meaning |
|---|---|
| `at` | `[date, price]` the arrow points to. |
| `dx` | Small x nudge for the arrow tip, in bars. |
| `box` | Either `[date, price]` for the box's top-left corner, or `"auto"`. With `"auto"` the script searches for a clear spot away from candles, SMAs, AVWAP, levels and the trigger, with an arrow that crosses no candles. |
| `conn` | Matplotlib connection style, e.g. `"arc3,rad=0"`. |
| `lines` | The first line is the pattern name. One later line must start with `Why:` and say why it is called. |

### `levels`

`levels` is a list of 1 to 8 levels. Each one has:

| Field | Meaning |
|---|---|
| `id`, `kind` | Label (`R1`, `S2`, …) and `"R"` or `"S"`. |
| `price`, `lo`, `hi` | The line, and the zone around it. `price` must sit inside `lo..hi`. |
| `reason` | Why the level is there, 4 lines at most (wrapped at 84 characters). Name the swings and dates it comes from. Never invent one. |
| `short` | Its LADDER line, 72 characters at most. |
| `marks` | `[[date, "up" or "down"], …]`: every bar that tested the level. ▲ means a bounce, ▼ means a rejection. |

The POC pill (gold, under the levels, with an arrow to the yellow volume-profile bar) is computed. It is not part of the spec.

## The marker rule

The script checks every marker and lists any missing ones.

**▲ (bounce)** is valid when the bar's low is inside the zone (with a 0.1% rounding allowance) and the bar closes at or above the level. A gap reversal also counts: the bar closes inside the zone, and the next bar closes above the level without its low breaking the zone.

**▼ (rejection)** is the mirror image, using the bar's high.

**Missing markers.** Every swing low or high (the extreme of the 2 bars on each side) that passes the rule inside a zone must be marked. An unmarked one is an error that names the date to add.

When a marker is removed or added, update the count and dates in `reason` and `short` too.

## Style rules the script enforces

- 7680x4320 (8K) PNG with dark navy panels. Candles have SMA 20, 50 and 200 and the AVWAP. Volume bars sit below the candles. The volume profile is on the right: value area (70%) brighter blue, the rest faint, and POC yellow.
- Every level is a red or teal pill on the right, holding its reason, with an arrow to its line. Pills are spread out so none overlap.
- Pattern lines (`"geo"`) are never drawn. Any spec that has them fails. The pattern goes in the callout, with its `Why:`.
- Nothing may cover the candles or volume bars. A callout box that overlaps them, or whose arrow crosses candles, fails the check.
- The footer has panels for WHY, LADDER, LEVELS and FLOWS, plus `Close <date>` and the Wiseman Capital mark.

## Test

```
bash test_regen.sh
```

The test redraws the four approved Nov 27 charts from `test_data/2026-11-27/` and `specs/2026-11-27/`. It prints PASS only if each new chart is pixel-identical to the approved PNG in `/mnt/project-files/charts/samples/2026-11-27-level-reasons/`. Run it after any change to `draw_chart.py`.

The test data is Twelve Data, fetched Nov 28, 2026:

- 650 daily bars, Apr 26, 2024 to Nov 27, 2026
- 420 weekly bars, Nov 12, 2018 to the week of Nov 23, 2026

## Volume sanity check

Twelve Data's newest daily bar sometimes carries a wrong volume (Dec 3, 2026: QQQ 305.4M and SPY 72.7M, real figures about
38.0M and 35.7M). Check it before drawing:

```
python3 -I check_volume.py --data SPY_1day.csv --compare <second source's volume for that date>
python3 -I check_volume.py --data SPY_1day.csv --set-volume <that figure> --out SPY_1day.fixed.csv   # only if it differs
```

Exit 4 means the last bar's volume is more than 3x (or under a third of) the median of the previous 20 bars, or differs
from the second source by more than 15%. Alpha Vantage `GLOBAL_QUOTE` field `06. volume` is a good second source.

## In this repo

This is a copy of `/mnt/project-files/charts/draw/` for runs that can't read the shared folder, kept in step with it.
The saved price data in `test_data/` is not copied here, because this repo is public, so `test_regen.sh` only runs from
the shared folder. Never commit price data to this repo.

## Header (Dec 19 2026)
Left: ticker, company name and exchange, then the timeframe, close and the period's change in $ and %
(e.g. `+$13.69 (+10.73%) on the week`). Middle: line legend and indicator values. Right: the verdict pills,
bias and stage (`BULLISH · PENDING` / `TRIGGERED` / `TESTING`) and the pattern with its confluence count. The
drawer fails the chart if the pills would cover the legend.
