#!/usr/bin/env python3
"""Publish the members-only Top 10 to www.wisemancap.com/inside/charts/.

Usage:
  python3 -I publish_top10.py --top10 WORK/out/top10.json [--dry-run]

top10.json and its PNGs come from top10.py (same folder as top10.json).

Why the files are encrypted: the feed repo (wisemancap-charts, branch "live") is
public, and the Top 10 is for members only. Every file is encrypted with the site's
public key (members_pub.pem, next to this script). Only the site worker holds the
private key (Pages secret TOP10_KEY); it decrypts the files for signed-in members.
So this script needs no secret, and a copy of the repo shows nothing but noise.

File format (each file stands alone):
  b"WMT1" | u16 len(wrapped) | wrapped | 12-byte nonce | AES-256-GCM ciphertext+tag
  wrapped = the publish's AES key, RSA-OAEP(SHA-256) with members_pub.pem
  AAD = the file's path in the repo, e.g. b"top10/index.enc", so files can't be swapped.

What goes on the live branch:
  top10/state.json            {"asof", "pubid"}: plain, only the date (lets the next
                              run refuse to go backwards)
  top10/index.enc             the 10 entries (text, levels, reasons, file names)
  top10/<pubid>/NN.webp.enc   2400x1350 WebP for the page
  top10/<pubid>/NN.png.enc    the full 8K PNG
The previous <pubid> folder is kept (the page may still point at it for a few
minutes while GitHub's cache catches up); older ones are removed. latest.json and
the SPY/QQQ files are left exactly as they are.

Safety: everything is checked before anything is pushed; on any failure nothing
changes on the site. Exit codes: 0 live and verified, 1 failed before push,
2 push failed, 3 pushed but not yet visible after waiting.
"""
import argparse, datetime, hashlib, io, json, os, re, secrets, shutil, struct, subprocess, sys, tempfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = "https://github.com/wisemancap-png/wisemancap-charts"
RAW = "https://raw.githubusercontent.com/wisemancap-png/wisemancap-charts/live"
MAGIC = b"WMT1"


def die(code, msg):
    print("TOP 10 PUBLISH FAILED (" + str(code) + "): " + msg, file=sys.stderr)
    if code in (1, 2):
        print("Nothing changed on the site: what is there stays up.", file=sys.stderr)
    sys.exit(code)


def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(" ".join(cmd[:3]) + ": " + (r.stderr or r.stdout).strip()[-400:])
    return r


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "chart-publisher"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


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


TXT = lambda v, n: isinstance(v, str) and 0 < len(v) <= n


def check_entries(d, n):
    """Same limits as valid10() in the site worker (worker-v49.js)."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.get("asof") or ""):
        raise ValueError("asof must be YYYY-MM-DD")
    es = d.get("entries")
    if not isinstance(es, list) or len(es) != n:
        raise ValueError(f"expected {n} entries, got {len(es) if isinstance(es, list) else es!r}")
    seen = set()
    for i, e in enumerate(es, 1):
        who = f"entry {i} ({e.get('symbol')} {e.get('tf')})"
        if e.get("rank") != i:
            raise ValueError(who + ": ranks must run 1..n in order")
        if not re.fullmatch(r"[A-Z][A-Z0-9.]{0,6}", e.get("symbol") or ""):
            raise ValueError(who + ": bad symbol")
        if e["symbol"] in seen:
            raise ValueError(who + ": symbol listed twice")
        seen.add(e["symbol"])
        if e.get("tf") not in ("Daily", "Weekly") or e.get("bias") not in ("Bullish", "Bearish"):
            raise ValueError(who + ": tf must be Daily/Weekly and bias Bullish/Bearish")
        if not isinstance(e.get("score"), int) or not 0 <= e["score"] <= 16:
            raise ValueError(who + ": score must be 0..16")
        for k, lim in (("pattern", 80), ("stage", 20), ("trigger", 240), ("invalidation", 200), ("target", 200), ("why", 500), ("png", 60)):
            if not TXT(e.get(k), lim):
                raise ValueError(f"{who}: {k} missing or longer than {lim}")
        lv = e.get("levels")
        ids = [l.get("id") for l in lv] if isinstance(lv, list) else []
        want = ["R3", "R2", "R1", "S1"] if e["bias"] == "Bullish" else ["R1", "S1", "S2", "S3"]
        if sorted(ids) != sorted(want):
            raise ValueError(f"{who}: levels {ids}, expected {want}")
        for l in lv:
            if not isinstance(l.get("price"), (int, float)) or not isinstance(l.get("pct"), (int, float)) or not TXT(l.get("reason"), 400):
                raise ValueError(f"{who}: level {l.get('id')} needs price, pct and a reason (up to 400 chars)")
            if (l["id"][0] == "R") != (l["pct"] > 0):
                raise ValueError(f"{who}: {l['id']} is on the wrong side of the close")


def seal(pub, key, wrapped, data, aad):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    return MAGIC + struct.pack(">H", len(wrapped)) + wrapped + nonce + AESGCM(key).encrypt(nonce, data, aad)


def main():
    from PIL import Image
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError:
        die(1, "the Python package 'cryptography' is missing: run  python3 -m pip install cryptography  and try again")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top10", required=True, help="top10.json written by top10.py")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--key", default=os.path.join(HERE, "members_pub.pem"))
    ap.add_argument("--dry-run", action="store_true", help="check and build everything, push nothing")
    ap.add_argument("--wait", type=int, default=480, help="seconds to wait for the feed to serve the new files")
    a = ap.parse_args()

    # 1. Read and check the run's Top 10.
    try:
        d = json.load(open(a.top10, encoding="utf-8"))
        check_entries(d, a.n)
        day = datetime.date.fromisoformat(d["asof"])
    except Exception as e:
        die(1, "top10.json: " + str(e))
    if day.weekday() > 4:
        die(1, d["asof"] + " is a weekend, not a market close")
    src = os.path.dirname(os.path.abspath(a.top10))
    try:
        pub = serialization.load_pem_public_key(open(a.key, "rb").read())
    except Exception as e:
        die(1, "public key " + a.key + ": " + str(e))

    # 2. Current live feed.
    work = tempfile.mkdtemp(prefix="top10-publish-")
    repo = os.path.join(work, "repo")
    try:
        run(["git", "clone", "--depth", "1", "--branch", "live", REPO, repo])
        old_sha = run(["git", "rev-parse", "HEAD"], cwd=repo).stdout.strip()
    except Exception as e:
        die(1, "could not read the live feed: " + str(e))
    tdir = os.path.join(repo, "top10")
    old_state = {}
    if os.path.isfile(os.path.join(tdir, "state.json")):
        old_state = json.load(open(os.path.join(tdir, "state.json"), encoding="utf-8"))
    if d["asof"] < old_state.get("asof", ""):
        die(1, f"{d['asof']} is older than the Top 10 that is live ({old_state.get('asof')}); refusing to go backwards")

    # 3. Images, encrypted under one fresh key for this publish.
    pubid = d["asof"] + "-" + secrets.token_hex(6)
    key = secrets.token_bytes(32)
    wrapped = pub.encrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    os.makedirs(os.path.join(tdir, pubid))
    entries, sizes = [], {}
    for e in d["entries"]:
        p = os.path.join(src, e["png"])
        if not os.path.isfile(p):
            die(1, "missing chart " + p)
        try:
            rgb = check_png(p)
        except Exception as x:
            die(1, str(x))
        nn = f"{e['rank']:02d}"
        buf = io.BytesIO()
        rgb.resize((2400, 1350), Image.LANCZOS).save(buf, "WEBP", quality=86, method=6)
        for ext, data in (("webp", buf.getvalue()), ("png", open(p, "rb").read())):
            rel = f"top10/{pubid}/{nn}.{ext}.enc"
            blob = seal(pub, key, wrapped, data, rel.encode())
            open(os.path.join(repo, rel), "wb").write(blob)
            sizes[rel] = len(blob)
        x = {k: e[k] for k in ("rank", "symbol", "tf", "bias", "stage", "pattern", "score", "close",
                               "trigger", "invalidation", "target", "why", "levels")}
        x["file"] = nn
        x["asof_note"] = e.get("asof_note", "")
        entries.append(x)
    index = {"v": 1, "asof": d["asof"], "asof_label": day.strftime("%A, %B %-d, %Y"),
             "week_label": d.get("week_label", ""), "pubid": pubid, "entries": entries,
             "published": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    raw_index = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw_index) > 60_000:
        die(1, f"index is {len(raw_index)} bytes; the site accepts up to 60000")
    blob = seal(pub, key, wrapped, raw_index, b"top10/index.enc")
    open(os.path.join(tdir, "index.enc"), "wb").write(blob)
    sizes["top10/index.enc"] = len(blob)
    json.dump({"asof": d["asof"], "pubid": pubid}, open(os.path.join(tdir, "state.json"), "w"))
    # Keep the previous publish's folder for a few minutes of cache overlap; drop older ones.
    for n in os.listdir(tdir):
        if os.path.isdir(os.path.join(tdir, n)) and n not in (pubid, old_state.get("pubid")):
            shutil.rmtree(os.path.join(tdir, n))
    for must in ("latest.json", "spy-daily.png", "qqq-daily.webp"):
        if not os.path.isfile(os.path.join(repo, must)):
            die(1, must + " is missing from the feed; refusing to publish over a broken feed")

    # 4. One fresh commit, as publish.py does.
    try:
        g = ["git", "-c", "user.name=Wiseman Capital charts", "-c", "user.email=noreply@anthropic.com"]
        run(["git", "checkout", "-q", "--orphan", "next"], cwd=repo)
        run(["git", "add", "-A"], cwd=repo)
        run(g + ["commit", "-q", "-m", "Top 10 for the " + index["asof_label"] + " close"], cwd=repo)
    except Exception as e:
        die(1, "could not build the commit: " + str(e))
    total = sum(sizes.values())
    print(f"Checked {len(entries)} charts: " + ", ".join(f"{e['rank']}. {e['symbol']} {e['tf']} {e['bias']} {e['score']}/16" for e in entries))
    print(f"Encrypted {len(sizes)} files, {total // 1024} KB, publish id {pubid}")
    if a.dry_run:
        print("DRY RUN OK: everything checks out; nothing pushed. Staged in", repo)
        return
    try:
        run(["git", "push", "--force-with-lease=live:" + old_sha, "origin", "next:live"], cwd=repo)
    except Exception as e:
        die(2, "push refused: " + str(e))
    print("Pushed the", d["asof"], "Top 10 to the feed.")

    # 5. Wait until the feed serves the new files (GitHub caches up to 5 minutes).
    deadline = time.time() + a.wait
    while True:
        try:
            st = json.loads(fetch(RAW + "/top10/state.json?t=" + str(int(time.time()))))
            if st.get("pubid") == pubid and all(len(fetch(RAW + "/" + r)) == n for r, n in sizes.items()):
                print(f"LIVE OK: the feed serves the {d['asof']} Top 10; members see it on the site within about 5 minutes.")
                shutil.rmtree(work, ignore_errors=True)
                return
        except Exception:
            pass
        if time.time() > deadline:
            die(3, "pushed, but the feed did not show the new Top 10 within " + str(a.wait) + " s; check again later")
        time.sleep(20)


if __name__ == "__main__":
    main()
