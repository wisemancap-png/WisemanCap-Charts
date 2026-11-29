# Wiseman Capital charts feed

The SPY and QQQ daily and weekly charts on https://www.wisemancap.com/inside/charts/ come from branch `live` of this repo
(`latest.json`, a 2400x1350 WebP for the page and a 4800x2700 PNG for each chart).

After each weekday close the chart run publishes fresh charts with `tools/publish.py`:

    python3 -I tools/publish.py --pngs <folder with the four PNGs> --meta <meta.json>

It checks everything first and pushes nothing if any check fails, so the charts already on the site stay up.

The chart drawing code is in `tools/draw/` (see `tools/draw/README.md`); it draws the approved style as 4800x2700 PNGs.
