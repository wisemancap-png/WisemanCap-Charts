"""Check every chart in a run against the v6 chart rules. usage: check_rules.py WORK RESULTS.json [VWAPDIR]"""
import json, sys, os, glob, csv, re
work, res = sys.argv[1], sys.argv[2]; vwdir = sys.argv[3] if len(sys.argv) > 3 else '/home/user/w/vwap'
results = json.load(open(res)); results = results if isinstance(results, list) else results.get('entries', results)
fails = {}; n = 0
def bad(key, msg): fails.setdefault(key, []).append(msg)
def rows(p):
    r = list(csv.reader(open(p), delimiter=';')); h = r[0]; return h, r[1:]
for e in results:
    sym, tf = e['symbol'], e['tf']; key = f'{sym} {tf}'; n += 1
    if e.get('skipped'): n -= 1; continue          # e.g. ANT weekly: too few weeks, no chart by design
    png = os.path.join(work, 'out', e.get('png', '')) if e.get('png') else None
    if e.get('rc', 0) != 0 or not png or not os.path.exists(png): bad(key, 'chart image missing or draw failed'); continue
    sp = json.load(open(os.path.join(work, 'specs', f'{sym}_{tf.lower()}.json')))
    txt = json.dumps(sp)
    b = sp.get('badge', '')
    if b not in ('BULLISH · TRIGGERED', 'BEARISH · TRIGGERED', 'BULLISH · PENDING', 'BEARISH · PENDING', 'BULLISH · CONFIRMATION PENDING',
                 'BEARISH · CONFIRMATION PENDING', 'BULLISH · TESTING', 'BEARISH · TESTING', 'BULLISH · TARGET MET', 'BEARISH · TARGET MET',
                 'BULLISH · BACK BELOW TRIGGER', 'BEARISH · BACK ABOVE TRIGGER'): bad(key, f'badge {b}')
    why = sp.get('why', '')
    # Dec 20 audit points
    if sp.get('conf_date'):
        if 'Confirmed ' not in why or 'Now: ' not in why: bad(key, 'confirmed setup without separate Confirmed / Now lines')
        if sp.get('target_hit') and 'TARGET MET' not in b: bad(key, 'target reached but badge does not say so')
        if sp.get('back_through') and not sp.get('target_hit') and 'BACK' not in b: bad(key, 'back through trigger but badge does not say so')
    elif 'Confirmed ' in why: bad(key, 'says Confirmed without a confirmation date')
    if sp.get('met_txt') and not sp.get('early_date'): bad(key, 'early trigger met without its date')
    ft_pass = 'follow-through 1-3 bars' in e.get('drawn', '')
    if ft_pass and (not sp.get('conf_date') or not sp.get('ft_event') or sp.get('event_age') is None or not 1 <= sp['event_age'] <= 3):
        bad(key, 'follow-through credited without a dated confirmation and a later bar')
    for l in sp.get('levels', []):
        for m in re.finditer(r'\(([\d,]+(?:\.\d+)?)\) sits in this zone', l.get('reason', '')):
            v = float(m.group(1).replace(',', ''))
            if not (l['lo'] - 0.005 <= v <= l['hi'] + 0.005): bad(key, f"{l['id']} says {v} sits in its zone {l['lo']}-{l['hi']}")
    m = re.search(r'(?:dipped to|rose to) ([\d,.]+), into the ([\d,.]+)-([\d,.]+)', why)
    if m:
        x, lo, hi = (float(g.replace(',', '').rstrip('.')) for g in m.groups())
        if not lo - 0.005 <= x <= hi + 0.005: bad(key, f'WHY says {x} went into {lo}-{hi}')
    if sp.get('met_txt'):
        if 'CONFIRMATION PENDING' not in b: bad(key, 'early trigger met but badge lacks Confirmation pending')
        if not sp.get('early_line') or sp['early_line'].get('label') != 'Early trigger (met)': bad(key, 'no dashed Early trigger (met) line')
        if 'Early trigger met. Confirmation still pending' not in sp.get('why', ''): bad(key, 'WHY lacks Early trigger met / Confirmation still pending')
    if 'CONFIRMATION PENDING' in b and not sp.get('met_txt'): bad(key, 'Confirmation pending badge without the met line')
    lv = sp.get('levels', []); close = e['close']
    R = [l for l in lv if l['kind'] == 'R']; S = [l for l in lv if l['kind'] == 'S']
    if len(R) < 2 or len(S) < 2: bad(key, f'primary levels R{len(R)} S{len(S)}')
    if any(not l.get('reason') for l in lv): bad(key, 'level without a reason')
    rp = sorted(l['price'] for l in R); sp_ = sorted((l['price'] for l in S), reverse=True)
    near_r = min(R, key=lambda l: l['price'])['id'] if R else None; near_s = max(S, key=lambda l: l['price'])['id'] if S else None
    if near_r and near_r != 'R1': bad(key, f'nearest resistance is {near_r}, not R1')
    if near_s and near_s != 'S1': bad(key, f'nearest support is {near_s}, not S1')
    if any(l['price'] < close * 0.995 for l in R) or any(l['price'] > close * 1.005 for l in S): bad(key, 'a level is on the wrong side of the close')
    if 'secondary' not in sp: bad(key, 'no secondary row')
    want = '1Y (252 sessions)' if tf == 'Daily' else '2Y (504 sessions)'
    if sp.get('vp_label') != want: bad(key, f'profile label {sp.get("vp_label")}')
    if not sp.get('name') or not sp.get('exchange'): bad(key, 'company name or exchange missing')
    if 'event_age' not in sp: bad(key, 'no event_age (follow-through rule)')
    if 'ROC(10)' in txt or '10-bar ROC' in txt: bad(key, 'still uses 10-bar ROC')
    if not sp.get('av_anchor'): bad(key, 'no AVWAP anchor')
    # real VWAP on every session since the earliest anchor shown
    dfile = os.path.join(work, 'data', f'{sym}_1day.csv')
    if not os.path.exists(dfile): bad(key, 'daily data file missing'); continue
    h, rr = rows(dfile)
    if 'vwap' not in h: bad(key, 'daily data has no vwap column'); continue
    vi = h.index('vwap'); start = sp['av_anchor']
    since = [r for r in rr if r[0] >= start]
    miss = [r[0] for r in since if len(r) <= vi or r[vi] == '']
    vwf = os.path.join(vwdir, f'{sym}.csv')
    have = set(l.split(',')[0] for l in open(vwf).read().split()[1:]) if os.path.exists(vwf) else set()
    unexplained = [d for d in miss if d in have or not have]
    if not have: bad(key, 'no Massive VWAP file')
    elif unexplained: bad(key, f'{len(unexplained)} sessions since anchor without VWAP: {unexplained[:3]}')
    if miss: bad(key, f'{len(miss)} sessions since anchor without session VWAP (chart must be labelled est.)')
print(f'{n} charts checked, {len(fails)} with problems')
for k, v in fails.items(): print(' ', k, '|', '; '.join(v))
