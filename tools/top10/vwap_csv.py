#!/usr/bin/env python3
"""Turn Massive daily VWAP rows into checked per-symbol files.

Input lines (one per symbol), as this query on stored Massive daily aggregates prints them:
    SELECT ticker, date(min(t)/1000,'unixepoch') d, count(*) n, group_concat(printf('%.2f',vw),' ') v
    FROM (SELECT * FROM <tables> ORDER BY ticker, t) GROUP BY ticker
  i.e.  SYM,FIRST-DATE,COUNT,vw vw vw ...   (oldest first)

Each value is matched to the bar dates in --bars/<SYM>.csv (Twelve Data, ";"-separated) from FIRST-DATE on.
A value outside that day's low-high (+0.3%) is dropped: Massive's vw includes extended hours, so it can sit
outside the regular session on earnings days; the AVWAP then uses (H+L+C)/3 for that one day.
Writes --out/<SYM>.csv (date,vw), and with --data-out also <SYM>.csv = the bars plus a vwap column,
for tools/draw/draw_chart.py --data.

usage: vwap_csv.py ROWS.txt --bars DIR --out DIR [--data-out DIR]
"""
import argparse, csv, os, sys

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('rows'); ap.add_argument('--bars', required=True); ap.add_argument('--out', required=True)
    ap.add_argument('--data-out')
    a = ap.parse_args(); os.makedirs(a.out, exist_ok=True)
    if a.data_out: os.makedirs(a.data_out, exist_ok=True)
    problems = 0
    for line in open(a.rows):
        line = line.strip()
        if not line or line.startswith('ticker,'): continue
        sym, first, n, vals = line.split(',', 3)
        vals = [float(x) for x in vals.split()]
        if len(vals) != int(n): print(f'{sym}: {len(vals)} values but count says {n}; skipped'); problems += 1; continue
        rows = list(csv.reader(open(os.path.join(a.bars, sym + '.csv')), delimiter=';'))
        head, body = rows[0], rows[1:]
        hi, lo = head.index('high'), head.index('low')
        dates = sorted(r[0] for r in body if r[0] >= first)
        if len(dates) != len(vals):
            print(f'{sym}: {len(vals)} VWAP days but {len(dates)} bar days since {first}; aligned from the newest')
            problems += 1
        k = min(len(dates), len(vals)); dates, vals = dates[-k:], vals[-k:]
        bars = {r[0]: r for r in body}; keep, drop = {}, []
        for d, v in zip(dates, vals):
            h, l = float(bars[d][hi]), float(bars[d][lo]); tol = max(0.003 * h, 0.02)
            (keep.__setitem__(d, v) if l - tol <= v <= h + tol else drop.append(d))
        with open(os.path.join(a.out, sym + '.csv'), 'w') as f:
            f.write('date,vw\n'); f.writelines(f'{d},{v}\n' for d, v in sorted(keep.items()))
        if a.data_out:
            with open(os.path.join(a.data_out, sym + '.csv'), 'w') as f:
                f.write(';'.join(head + ['vwap']) + '\n')
                for r in body: f.write(';'.join(r + [str(keep.get(r[0], ''))]) + '\n')
        if len(drop) > 3: problems += 1
        print(f'{sym}: {len(keep)} days' + (f', {len(drop)} outside the day\'s range (dropped): {", ".join(drop[:4])}' if drop else ''))
    sys.exit(1 if problems else 0)

if __name__ == '__main__':
    main()
