#!/usr/bin/env python3
"""Sanity-check the last bar's volume in a Twelve Data daily file before drawing.

Twelve Data's newest daily bar sometimes carries a wrong volume. On Dec 3, 2026
it gave QQQ 305.4M and SPY 72.7M; the real figures were about 38.0M and 35.7M.
A wrong last-bar volume changes the FLOWS panel and the "volume with the move"
confluence, so check it before drawing.

Usage:
  python3 -I check_volume.py --data SPY_1day.csv
      Prints the last bar's date, volume and its ratio to the median of the
      previous 20 bars. Exit 0 if the ratio is between 0.33 and 3, exit 4 if not
      (suspect: confirm the volume from a second source, e.g. Alpha Vantage
      GLOBAL_QUOTE field "06. volume" for the same date).

  python3 -I check_volume.py --data SPY_1day.csv --compare 35737389
      Also compares the last bar's volume with a second source's figure for the
      same date (e.g. Alpha Vantage GLOBAL_QUOTE "06. volume"). Exit 4 if they
      differ by more than 15%. The ratio test alone misses smaller errors: the
      bad SPY figure on Dec 3 was only 1.2x its median.

  python3 -I check_volume.py --data SPY_1day.csv --set-volume 35737389 --out SPY_1day.fixed.csv
      Writes a copy with the last bar's volume replaced (open/high/low/close are
      kept). Use only with a figure from a second source for that same date.

Reads Twelve Data time_series JSON ({"values": [...]}, newest first), a bare
list of bars, or Twelve Data CSV (';' separated, newest first).
"""
import argparse, json, statistics, sys


def load(path):
    txt = open(path, encoding="utf-8").read()
    s = txt.lstrip()
    if s.startswith("{") or s.startswith("["):
        obj = json.loads(txt)
        if isinstance(obj, dict) and "result" in obj and isinstance(obj["result"], str):
            return "csv", obj["result"]
        rows = obj["values"] if isinstance(obj, dict) else obj
        return "json", (obj, rows)
    return "csv", txt


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True)
    ap.add_argument("--set-volume", type=int)
    ap.add_argument("--compare", type=int, help="second source's volume for the last bar")
    ap.add_argument("--out")
    a = ap.parse_args()
    kind, payload = load(a.data)
    if kind == "csv":
        lines = [l for l in payload.strip().splitlines() if l.strip()]
        head = lines[0].split(";")
        vi, di = head.index("volume"), head.index("datetime")
        rows = [l.split(";") for l in lines[1:]]
        if rows[0][di] < rows[-1][di]:
            sys.exit("expected newest bar first")
        last_date, vols = rows[0][di], [float(r[vi]) for r in rows]
    else:
        obj, rows = payload
        if str(rows[0]["datetime"]) < str(rows[-1]["datetime"]):
            sys.exit("expected newest bar first")
        last_date, vols = rows[0]["datetime"], [float(r["volume"]) for r in rows]

    if a.set_volume is not None:
        if not a.out:
            sys.exit("--set-volume needs --out")
        if kind == "csv":
            rows[0][vi] = str(a.set_volume)
            open(a.out, "w", encoding="utf-8").write("\n".join([lines[0]] + [";".join(r) for r in rows]) + "\n")
        else:
            rows[0]["volume"] = str(a.set_volume)
            json.dump(obj, open(a.out, "w", encoding="utf-8"))
        print(f"{last_date}: volume set to {a.set_volume/1e6:.1f}M in {a.out}")
        return

    med = statistics.median(vols[1:21])
    ratio = vols[0] / med if med else float("inf")
    print(f"{last_date}: volume {vols[0]/1e6:.1f}M, {ratio:.2f}x the median of the previous 20 bars ({med/1e6:.1f}M)")
    bad = False
    if not (0.33 <= ratio <= 3):
        print("SUSPECT: ratio outside 0.33-3; confirm this volume from a second source before drawing", file=sys.stderr)
        bad = True
    if a.compare:
        diff = abs(vols[0] - a.compare) / a.compare
        print(f"second source {a.compare/1e6:.1f}M, difference {diff*100:.0f}%")
        if diff > 0.15:
            print("MISMATCH over 15%: use the second source's figure (--set-volume) if it fits the recent days", file=sys.stderr)
            bad = True
    if bad:
        sys.exit(4)


if __name__ == "__main__":
    main()
