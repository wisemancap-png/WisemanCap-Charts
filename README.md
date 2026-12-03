# Wiseman Capital charts feed

The SPY and QQQ daily and weekly charts on https://www.wisemancap.com/inside/charts/ come from branch `live` of this repo
(`latest.json`, a WebP for the page and a full-size 7680x4320 PNG for each chart).

Branch `main` holds the tools. After each weekday close the chart run clones `main` and, from the clone root:

    python3 -I tools/draw/check_volume.py --data <bars>/SPY_1day.csv --compare <second-source volume>
    python3 -I tools/draw/draw_chart.py --symbol SPY --tf daily --data <bars>/SPY_1day.csv \
        --weekly-data <bars>/SPY_1week.csv --spec <spec>.json --out <out>/spy-daily.png
    python3 -I tools/publish.py --pngs <out> --meta <out>/meta.json --dry-run
    python3 -I tools/publish.py --pngs <out> --meta <out>/meta.json

`publish.py` checks everything first and pushes nothing if any check fails, so the charts already on the site stay up.
`tools/examples/` shows the `meta.json` format for a daily-only close and for the week's last close (all four charts).

The chart drawing code is in `tools/draw/` (see `tools/draw/README.md`); it draws the approved style as 7680x4320 (8K) PNGs.
Price data never goes in this repo, because it is public.
