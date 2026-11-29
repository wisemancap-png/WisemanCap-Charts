#!/bin/bash
# Redraw the four approved Nov 27, 2026 charts from the saved data and specs, and check they are
# pixel-identical to the approved PNGs. Run after any change to draw_chart.py.
set -u
D="$(cd "$(dirname "$0")" && pwd)"
T="$D/test_data/2026-11-27"; S="$D/specs/2026-11-27"; A="/mnt/project-files/charts/samples/2026-11-27-level-reasons"
O="$(mktemp -d)"; fail=0
for sym in SPY QQQ; do
  python3 "$D/draw_chart.py" --symbol $sym --tf daily --data "$T/${sym}_1day.json" --weekly-data "$T/${sym}_1week.json" \
    --spec "$S/${sym}_daily.json" --out "$O/${sym}_daily.png" || fail=1
  python3 "$D/draw_chart.py" --symbol $sym --tf weekly --data "$T/${sym}_1week.json" \
    --spec "$S/${sym}_weekly.json" --out "$O/${sym}_weekly.png" --asof 2026-11-27 || fail=1
done
python3 - "$A" "$O" <<'EOF' || fail=1
import sys, numpy as np, matplotlib.image as m
bad = 0
for f in ['SPY_daily', 'QQQ_daily', 'SPY_weekly', 'QQQ_weekly']:
    a = m.imread(f'{sys.argv[1]}/{f}.png'); b = m.imread(f'{sys.argv[2]}/{f}.png')
    same = a.shape == b.shape and np.array_equal(a, b)
    print(f, 'identical to the approved chart' if same else 'DIFFERENT'); bad += not same
sys.exit(1 if bad else 0)
EOF
rm -rf "$O"
[ $fail = 0 ] && echo "PASS" || { echo "FAIL"; exit 1; }
