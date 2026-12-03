#!/usr/bin/env python3
"""Publish fresh SPY/QQQ charts to www.wisemancap.com/inside/charts/.

Usage:
  python3 -I publish.py --pngs DIR --meta META.json [--dry-run]

DIR holds the fresh 7680x4320 (8K) PNGs, named spy-daily.png, qqq-daily.png,
spy-weekly.png, qqq-weekly.png (SPY_daily.png style names also work).
META.json has the same schema as latest.json (see live/2026-11-27/latest.json):
  {"asof": "YYYY-MM-DD", "asof_label": "...", "week_label": "...",
(asof_label and week_label are worked out from asof; any given here are replaced.)
   "charts": [{"id", "tf", "symbol", "headline", "lede", "alt", "levels": [[label, value], ...], "read"}]}
It may hold only the two daily charts (any weekday that is not the week's last
close): the weekly charts, their text and week_label are then kept from what is live.

Safety: everything is checked before anything is pushed. On any failure the
script exits non-zero and pushes nothing, so the charts already on the site stay
up (the site worker also keeps the old page if the feed is ever bad).
Exit codes: 0 live and verified, 1 failed before push (nothing changed),
2 push failed (nothing changed), 3 pushed but not yet visible after waiting.
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request, datetime

REPO = "https://github.com/wisemancap-png/wisemancap-charts"
RAW = "https://raw.githubusercontent.com/wisemancap-png/wisemancap-charts/live"
IDS = ["spy-daily", "qqq-daily", "spy-weekly", "qqq-weekly"]


def die(code, msg):
    print("PUBLISH FAILED (" + str(code) + "): " + msg, file=sys.stderr)
    if code in (1, 2):
        print("Nothing changed on the site: the charts already there stay up.", file=sys.stderr)
    sys.exit(code)


def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(" ".join(cmd[:3]) + ": " + (r.stderr or r.stdout).strip()[-400:])
    return r


def find_png(d, cid):
    sym, tf = cid.split("-")
    for n in (cid + ".png", sym.upper() + "_" + tf + ".png", sym.upper() + "_" + tf.capitalize() + ".png"):
        p = os.path.join(d, n)
        if os.path.isfile(p):
            return p
    return None


def check_png(path):
    from PIL import Image, ImageStat
    im = Image.open(path)
    im.load()
    w, h = im.size
    if w < 2400 or abs(w / h - 16 / 9) > 0.01:
        raise ValueError(f"{os.path.basename(path)} is {w}x{h}; expected 16:9, at least 2400 wide (8K is 7680x4320)")
    if os.path.getsize(path) < 150_000:
        raise ValueError(f"{os.path.basename(path)} is only {os.path.getsize(path)} bytes; looks blank or broken")
    rgb = im.convert("RGB")
    if max(ImageStat.Stat(rgb.resize((480, 270))).stddev) < 8:
        raise ValueError(f"{os.path.basename(path)} is almost a single colour; looks blank")
    return rgb


def worker_valid(d):
    """Same rules as valid() in the site worker (worker-v37.js), so the site accepts exactly what we push."""
    if not isinstance(d, dict) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.get("asof") or ""):
        return False
    ch = d.get("charts")
    if not isinstance(ch, list) or not 1 <= len(ch) <= len(IDS):
        return False
    for c in ch:
        if not isinstance(c, dict) or c.get("id") not in IDS or c.get("tf") not in ("Daily", "Weekly"):
            return False
        if not all(isinstance(c.get(k), str) and len(c[k]) < 600 for k in ("symbol", "headline", "lede", "alt", "read")):
            return False
        lv = c.get("levels")
        if not isinstance(lv, list) or len(lv) > 6:
            return False
        if not all(isinstance(l, list) and len(l) == 2 and all(isinstance(x, str) and len(x) < 80 for x in l) for l in lv):
            return False
    return True


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "chart-publisher"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def main():
    global Image
    from PIL import Image
    ap = argparse.ArgumentParser()
    ap.add_argument("--pngs", required=True)
    ap.add_argument("--meta", required=True)
    ap.add_argument("--dry-run", action="store_true", help="check and build everything, push nothing")
    ap.add_argument("--wait", type=int, default=480, help="seconds to wait for the new charts to be served")
    a = ap.parse_args()

    # 1. Read and check the new run's text.
    try:
        meta = json.load(open(a.meta, encoding="utf-8"))
    except Exception as e:
        die(1, "meta file unreadable: " + str(e))
    asof = meta.get("asof", "")
    try:
        day = datetime.date.fromisoformat(asof)
    except Exception:
        die(1, "asof must be YYYY-MM-DD, got " + repr(asof))
    if day.weekday() > 4:
        die(1, asof + " is a weekend, not a market close")
    new_ids = [c.get("id") for c in meta.get("charts", [])]
    if sorted(new_ids) not in (sorted(IDS), sorted(IDS[:2])):
        die(1, "meta must hold all four charts, or the two daily ones; got " + str(new_ids))

    # 2. Current live feed (to keep weekly charts on daily-only runs, and to refuse going backwards).
    work = tempfile.mkdtemp(prefix="charts-publish-")
    repo = os.path.join(work, "repo")
    try:
        run(["git", "clone", "--depth", "1", "--branch", "live", REPO, repo])
        old_sha = run(["git", "rev-parse", "HEAD"], cwd=repo).stdout.strip()
        old = json.load(open(os.path.join(repo, "latest.json"), encoding="utf-8"))
    except Exception as e:
        die(1, "could not read the live feed: " + str(e))
    if asof < old.get("asof", ""):
        die(1, f"{asof} is older than what is live ({old.get('asof')}); refusing to go backwards")

    by_id = {c["id"]: c for c in old.get("charts", [])}
    for c in meta["charts"]:
        by_id[c["id"]] = c
    # The weekday names are always worked out from the date (a hand-typed label once said
    # Wednesday for Thursday, Dec 3, 2026).
    label = day.strftime("%A, %B %-d, %Y")
    if meta.get("asof_label") and meta["asof_label"] != label:
        print(f"note: asof_label {meta['asof_label']!r} replaced with {label!r}", file=sys.stderr)
    out = {"asof": asof, "asof_label": label,
           "week_label": ("Week ending " + label) if "spy-weekly" in new_ids else old.get("week_label"),
           "charts": [by_id[i] for i in IDS if i in by_id]}
    if [c["id"] for c in out["charts"]] != IDS:
        die(1, "after merging, not all four charts are present: " + str([c["id"] for c in out["charts"]]))
    if not worker_valid(out):
        die(1, "latest.json would be rejected by the site (check text lengths, levels, tf, ids)")

    # 3. Check the PNGs and make the site images (2400x1350 WebP, quality 86).
    stage = os.path.join(work, "stage")
    os.makedirs(stage)
    for cid in new_ids:
        p = find_png(a.pngs, cid)
        if not p:
            die(1, "missing PNG for " + cid + " in " + a.pngs)
        try:
            rgb = check_png(p)
            shutil.copyfile(p, os.path.join(stage, cid + ".png"))
            rgb.resize((2400, 1350), Image.LANCZOS).save(
                os.path.join(stage, cid + ".webp"), "WEBP", quality=86, method=6)
        except Exception as e:
            die(1, str(e))
    json.dump(out, open(os.path.join(stage, "latest.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    # 4. Replace the files in the feed as one fresh commit (keeps the repo small).
    for n in os.listdir(stage):
        shutil.copyfile(os.path.join(stage, n), os.path.join(repo, n))
    for cid in IDS:
        for ext in ("png", "webp"):
            if not os.path.isfile(os.path.join(repo, cid + "." + ext)):
                die(1, f"{cid}.{ext} missing from the feed after the update")
    try:
        g = ["git", "-c", "user.name=Wiseman Capital charts", "-c", "user.email=noreply@anthropic.com"]
        run(["git", "checkout", "-q", "--orphan", "next"], cwd=repo)
        run(["git", "add", "-A"], cwd=repo)
        run(g + ["commit", "-q", "-m", "Charts for the " + out["asof_label"] + " close"], cwd=repo)
    except Exception as e:
        die(1, "could not build the commit: " + str(e))
    sizes = {n: os.path.getsize(os.path.join(stage, n)) for n in os.listdir(stage)}
    print("Checked:", ", ".join(f"{k} {v // 1024} KB" for k, v in sorted(sizes.items())))
    if a.dry_run:
        print("DRY RUN OK: everything checks out; nothing pushed. Staged in", stage)
        return

    try:
        run(["git", "push", "--force-with-lease=live:" + old_sha, "origin", "next:live"], cwd=repo)
    except Exception as e:
        die(2, "push refused: " + str(e))
    print("Pushed the", asof, "charts to the feed.")

    # 5. Wait until the feed serves the new charts (GitHub caches up to 5 minutes; the site adds up to 5 more).
    deadline = time.time() + a.wait
    want = json.dumps(out, sort_keys=True)
    while True:
        try:
            got = json.loads(fetch(RAW + "/latest.json?t=" + str(int(time.time()))))
            ok = json.dumps(got, sort_keys=True) == want and all(
                len(fetch(RAW + "/" + n)) == sizes[n] for n in sizes if n != "latest.json")
            if ok:
                print(f"LIVE OK: the feed serves the {asof} charts; the site shows them within about 5 minutes.")
                shutil.rmtree(work, ignore_errors=True)
                return
        except Exception:
            pass
        if time.time() > deadline:
            die(3, "pushed, but the feed did not show the new charts within " + str(a.wait) + " s; check again later")
        time.sleep(20)


if __name__ == "__main__":
    main()
