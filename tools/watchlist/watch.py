#!/usr/bin/env python3
"""Watchlist charts: a daily and a weekly chart for each symbol, 2 levels above the close and 2 below.
Uses the members' Top 10 tooling (setups, scoring, levels with reasons, draw_chart checks).
  python3 -I watch.py --bars BARS --asof 2026-12-18 --work WORK [--symbols A,B] [--volumes V.json]
"""
import argparse, json, os, subprocess, sys, datetime as dt
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'top10'))
import top10 as T  # noqa: E402
dc = T.dc
NEED = {'R': 2, 'S': 2}
SECONDARY = 2                # up to 2 more each side, in a smaller row (Dec 19)


def build_levels(t, s):
    """Top 10 levels, but always NEED['R'] resistances above and NEED['S'] supports below."""
    c, a = t.c, t.atr
    sma = {p: t.full[f's{p}'].iloc[-1] for p in (50, 200)}
    anchor, akind = t.avwap_anchor(s['bias']); r_anchor, r_kind = t.avwap_ref()
    unit = 'day' if t.tf == 'Daily' else 'week'
    lines = [(sma[50], f'50-{unit} SMA'), (sma[200], f'200-{unit} SMA'),
             (t.av_value(anchor), f"AVWAP from the {T.ds(anchor, 'Daily', t.year)} {akind}"),
             (t.av_value(r_anchor), f"AVWAP from the {T.ds(r_anchor, 'Daily', t.year)} {r_kind}")]
    levels = []; complete = True; secondary = []
    t._bull = s['bias'] == 'BULLISH'
    def extras_for(z, side):
        return [(T.conf_txt(nm, v, z), nm) for v, nm in lines
                if not np.isnan(v) and z['lo']*(1-0.0025) <= v <= z['hi']*(1+0.0025) and ((v >= c) if side == 'R' else (v <= c))]
    for side in ('R', 'S'):
        chosen = []; sec = []
        for z in T.candidate_levels(t, side, s):
            if len(sec) >= SECONDARY: break
            if not z.get('test') and any(abs(z['price'] - x['price']) < min(0.6*a, 0.03*c) or (z['lo'] <= x['hi'] and z['hi'] >= x['lo'])
                                         for x in chosen + sec if x['_z'].get('test')): continue
            if not z.get('test') and any(abs(z['price'] - x['price']) < min(0.6*a, 0.03*c) for x in chosen + sec): continue
            if len(chosen) >= NEED[side]:   # Dec 19: two primary each side is the minimum; next ones go in a smaller row
                reason, sh, _, ntouch = describe(t, z, side, [])
                if ntouch == 0 and not z.get('recent'): continue
                sec.append(dict(kind=side, price=z['price'], lo=z['lo'], hi=z['hi'], short=sh.split('; ')[0], _z=z))
                continue
            reason, sh, marks, ntouch = describe(t, z, side, extras_for(z, side))
            if ntouch == 0 and not z.get('recent'): continue
            chosen.append(dict(kind=side, price=z['price'], lo=z['lo'], hi=z['hi'], reason=reason, short=sh, marks=marks, _z=z))
        # Dec 20 (audit: a secondary level nearer than a primary one): the nearest levels are the primary ones,
        # so R1, R2 ... and the secondary row run outward from the close with no level skipped
        pool = sorted(chosen + sec, key=lambda x: abs(x['price'] - c))
        chosen, sec = [], []
        for x in pool:
            z = x['_z']
            if any(x['lo'] <= y['hi'] and x['hi'] >= y['lo'] for y in chosen): continue   # Dec 20: primary zones never overlap
            if len(chosen) < NEED[side]:
                if 'reason' not in x:
                    reason, sh, marks, _ = describe(t, z, side, extras_for(z, side))
                    x.update(reason=reason, short=sh, marks=marks)
                chosen.append(x)
            elif not any(x['lo'] <= y['hi'] and x['hi'] >= y['lo'] for y in chosen):   # Dec 20: a secondary zone never overlaps a primary one
                sec.append(dict(kind=side, price=x['price'], lo=x['lo'], hi=x['hi'], short=x['short'].split('; ')[0], _z=z))
        if len(chosen) < NEED[side]:
            complete = False
            for p, why, sh in T.projection_levels(t, s, side, [x['price'] for x in chosen]):
                if len(chosen) >= NEED[side]: break
                p = round(p, 2); lo, hi = round(p*0.998, 2), round(p*1.002, 2)
                m = T.marks_for(t, lo, hi, p)
                reason = why + '.'
                if m: reason += f' Tested {len(m)}x ({T.list_dates(t, [i for i, _ in m])}).'
                chosen.append(dict(kind=side, price=p, lo=lo, hi=hi, reason=reason, short=sh,
                                   marks=[[t.df.datetime[i].strftime('%Y-%m-%d'), k] for i, k in m]))
        chosen.sort(key=lambda x: abs(x['price']-c)); sec.sort(key=lambda x: abs(x['price']-c))
        for l in chosen + sec:      # Dec 20 (audit: MELI S1, SPY): a zone stops at the close, never crosses it
            z = l.pop('_z', None)
            if (side == 'S' and l['hi'] > c) or (side == 'R' and l['lo'] < c):
                # the zone shrinks to its own price on that side, so it never touches the close (SPY weekly)
                if side == 'S': l['hi'] = round(l['price'], 2); l['lo'] = min(l['lo'], l['hi'])
                else: l['lo'] = round(l['price'], 2); l['hi'] = max(l['hi'], l['lo'])
                if z is not None and 'reason' in l:      # the reason must describe the zone as drawn
                    z2 = dict(z, lo=l['lo'], hi=l['hi'], price=l['price'])
                    reason, sh, marks, _ = describe(t, z2, side, extras_for(z2, side))
                    l.update(reason=reason, short=sh, marks=marks)
        for k, l in enumerate(chosen + sec, 1): l['id'] = f'{side}{k}'
        levels += chosen; secondary += sec
    levels.sort(key=lambda x: -x['price'])
    t._secondary = sorted(secondary, key=lambda x: -x['price'])
    return levels, anchor, akind, complete


T.build_levels = build_levels


def _dates(t, idx, cap=3):
    idx = sorted(idx)
    s = ', '.join(t.d(i) for i in idx[-cap:])
    if len(idx) > cap:
        return 'the last three: ' + ', '.join(t.d(i) for i in idx[-cap:-1]) + ' and ' + t.d(idx[-1])
    return s if len(idx) < 2 else ', '.join(t.d(i) for i in idx[:-1]) + ' and ' + t.d(idx[-1])


def describe(t, z, kind, extras):
    """Reason, ladder line and markers for one zone, all from the bars (clearer wording than the Top 10's)."""
    m = T.marks_for(t, z['lo'], z['hi'], z['price'])
    ups = [i for i, k in m if k == 'up']; dns = [i for i, k in m if k == 'down']
    src = sorted(z.get('src', []), key=lambda x: x[1])
    parts, short = T.recent_parts(t, src, kind, z)
    named = [p for p, i, k in src]          # Dec 20 (audit): a touch already named as a level point is not listed again
    tp, ts = T.touch_parts(t, z, kind, named); parts += tp; short += ts
    extras = [e for e in extras if e[1] not in short]
    highs0 = [s for s in src if s[2] == 'high']; lows0 = [s for s in src if s[2] == 'low']
    said = ' '.join(parts).lower()
    def new(s): return not (t.d(s[1]).lower() in said and T.short_money(s[0]).lower() in said)   # same date and price already named
    highs = [s for s in highs0 if new(s)]; lows = [s for s in lows0 if new(s)]
    if highs:
        parts.append(('Swing high ' if len(highs) == 1 else f'{len(highs)} swing highs, ') + _dates(t, [s[1] for s in highs]) +
                     ' (' + ', '.join(T.short_money(s[0]) for s in highs[-3:]) + ')')
        short.append(('swing high ' if len(highs) == 1 else f'{len(highs)} swing highs, last ') + t.d(highs[-1][1]))
    if lows:
        parts.append(('Swing low ' if len(lows) == 1 else f'{len(lows)} swing lows, ') + _dates(t, [s[1] for s in lows]) +
                     ' (' + ', '.join(T.short_money(s[0]) for s in lows[-3:]) + ')')
        short.append(('swing low ' if len(lows) == 1 else f'{len(lows)} swing lows, last ') + t.d(lows[-1][1]))
    if highs0 and lows0:
        parts.append('It has acted as both support and resistance')
    elif highs0 and kind == 'S':
        parts.append('Old resistance; price is now above it')
    elif lows0 and kind == 'R':
        parts.append('Old support; price is now below it')
    for e in extras:
        parts.append(e[0]); short.append(e[1])
    if dns:
        parts.append(f'Turned price down {len(dns)}x ({_dates(t, dns)})'); short.append(f'turned price down {len(dns)}x')
    if ups:
        parts.append(f'Held as support {len(ups)}x ({_dates(t, ups)})'); short.append(f'held {len(ups)}x')
    reason = '. '.join(parts) + '.'
    while len(dc.textwrap.wrap(reason, dc.REASON_WRAP)) > T.REASON_LINES and len(parts) > 1:
        parts = parts[:-1]; reason = '. '.join(parts) + '.'
    if len(dc.textwrap.wrap(reason, dc.REASON_WRAP)) > T.REASON_LINES:
        reason = dc.textwrap.shorten(reason, dc.REASON_WRAP*T.REASON_LINES - 8, placeholder='.')
    while len('; '.join(short)) > dc.SHORT_MAX and len(short) > 1:   # drop whole items, never cut one mid-way
        short = short[:-1] if not any(x.startswith(('turned', 'held')) for x in short[:-1]) or len(short) <= 2 else short[:1] + short[2:]
    short = list(dict.fromkeys(short))      # Dec 20 (audit): no item twice in the ladder
    sh = '; '.join(short)
    if len(sh) > dc.SHORT_MAX:
        sh = dc.textwrap.shorten(sh, dc.SHORT_MAX, placeholder='')
    marks = [[t.df.datetime[i].strftime('%Y-%m-%d'), k] for i, k in m]
    return reason, sh, marks, len(m)


T.describe = describe


def fallback(t):
    """No breakout, double, 200-SMA cross or level test: call the trend against the 50 SMA and watch the nearest level."""
    c = t.c; s50 = t.full.s50.iloc[-1]; s20 = t.full.s20.iloc[-1]
    bull = (c > s50) if not np.isnan(s50) else (c > s20)
    bias = 'BULLISH' if bull else 'BEARISH'
    unit = 'day' if t.tf == 'Daily' else 'week'
    base = dict(bias=bias, trigger=c, stage='forming')
    lv, _, _, _ = build_levels(t, base)
    side = [l for l in lv if l['kind'] == ('R' if bull else 'S')]
    other = [l for l in lv if l['kind'] == ('S' if bull else 'R')]
    side.sort(key=lambda l: abs(l['price']-c)); other.sort(key=lambda l: abs(l['price']-c))
    L = side[0] if side else None
    if L is None: return None
    inv = other[0]['lo'] if bull and other else (other[0]['hi'] if other else None)
    ma = f"{'above' if bull else 'below'} the 50-{unit} SMA ({T.short_money(s50)})" if not np.isnan(s50) else f"{'above' if bull else 'below'} the 20-{unit} SMA"
    s = dict(bias=bias, stage='forming', trigger=L['price'], kind='level', ref=[], brk=None,
             pattern=(f'Above the 50-{unit} SMA' if bull else f'Below the 50-{unit} SMA') if not np.isnan(s50) else ('Uptrend' if bull else 'Downtrend'),
             nxt=(side[1] if len(side) > 1 else None),
             inval=inv, inval_txt=(f"Close {'below' if bull else 'above'} {T.money(inv)} ({other[0]['id']})" if abs(inv - other[0]['price']) < 0.005 else f"Close {'below' if bull else 'above'} {T.money(inv)} ({'bottom' if bull else 'top'} of the {other[0]['id']} zone)") if inv else 'n/a',
             target=None, trig_txt=f"{'Close above' if bull else 'Close below'} {T.money(L['price'])} ({L['id']})",
             why=f"Close {T.short_money(c)} is {ma}; the next {'resistance' if bull else 'support'} is {L['id']} at {T.short_money(L['price'])}.")
    n16, passed, cfg = t.score(bias, s['trigger'])
    s.update(score=int(n16), passed=passed, cfg=cfg)
    return s


_cw = T.callout_why
def callout_why(t, s):
    if s['kind'] == 'level':
        return s['why']
    return _cw(t, s)
T.callout_why = callout_why


STRICT = os.path.join(HERE, '..', 'draw', 'draw_chart.py')   # run with --strict-arrow
WORKERS = int(os.environ.get('WORKERS', '4'))


def _arrow_len(stderr, spec, t, ypad):
    import re
    m = re.findall(r'callout box x ([-\d.]+)-([-\d.]+) y ([-\d.]+)-([-\d.]+) clear', stderr)
    if not m: return None
    bx0, bx1, by0, by1 = map(float, m[-1])
    idx = {d.strftime('%Y-%m-%d'): i for i, d in enumerate(t.df.datetime)}
    tx, ty = idx[spec['callout']['at'][0]], spec['callout']['at'][1]
    rng = (t.df.high.max() - t.df.low.min()) * (1 + 2*(ypad or 0.05))
    # nearest point of the box to the target, as a fraction of the plot
    dx = max(bx0 - tx, 0, tx - bx1) / len(t.df); dy = max(by0 - ty, 0, ty - by1) / rng
    return (dx*dx + dy*dy) ** 0.5 + 1.0*(ypad or 0)      # headroom shrinks the candles, so it costs a little


def draw(sym, tf, t, s, label, wk_last, work):
    sp = os.path.join(work, 'specs', f'{sym}_{tf.lower()}.json')
    png = os.path.join(work, 'out', f'{sym}_{tf.lower()}.png')
    args = ['--symbol', sym, '--tf', tf.lower(),
            '--data', os.path.join(work, 'data', f'{sym}_1{"day" if tf == "Daily" else "week"}.csv'), '--spec', sp, '--out', png]
    args += ['--weekly-data', os.path.join(work, 'data', f'{sym}_1week.csv')] if tf == 'Daily' else ['--asof', wk_last.isoformat(), '--daily-data', os.path.join(work, 'data', f'{sym}_1day.csv')]
    tmp = os.path.join(work, 'tmp'); os.makedirs(tmp, exist_ok=True)
    from concurrent.futures import ThreadPoolExecutor
    n = len(t.df)
    offs = [None] if s['kind'] != 'level' else sorted({max(1, min(n-2, o)) for o in ([n-15, n-25, n-40, n-8] if t.tf == 'Daily' else [n-6, n-10, n-16, n-4])}, reverse=True)

    def cand(short, ypad, off):
        spec = T.make_spec(sym, t, s, label, short, ypad)
        if s['kind'] == 'level':
            spec['callout']['at'] = [t.df.datetime[off].strftime('%Y-%m-%d'), round(float(s['trigger']), 2)]
            spec['trig_from_date'] = t.df.datetime[off].strftime('%Y-%m-%d')
        elif off is not None:   # second try for a pattern: point the note at its trigger line instead of a candle
            spec['callout']['at'] = [t.df.datetime[off].strftime('%Y-%m-%d'), round(float(s['trigger']), 2)]
            if spec['trig_from_date'] > spec['callout']['at'][0]:
                spec['trig_from_date'] = spec['callout']['at'][0]
            if s.get('nxt'):
                spec['target_txt'] = f"{T.money(s['nxt']['price'])} ({s['nxt']['id']}, the next {'resistance' if s['bias'] == 'BULLISH' else 'support'})"
        tag = f'{sym}_{tf}_{int(short)}_{ypad}_{off}'
        tsp = os.path.join(tmp, tag + '.json'); json.dump(spec, open(tsp, 'w'), indent=1)
        targs = list(args); targs[targs.index(sp)] = tsp; targs[targs.index(png)] = os.path.join(tmp, tag + '.png')
        r = subprocess.run([sys.executable, '-I', STRICT, '--strict-arrow'] + targs, capture_output=True, text=True)
        L = _arrow_len(r.stderr, spec, t, ypad) if r.returncode == 0 else None
        if L is None:
            try: os.remove(os.path.join(tmp, tag + '.png'))
            except OSError: pass
        return L, (spec, os.path.join(tmp, tag + '.png'), r.stdout), r
    best = None; last_err = ''
    for short in (False, True):
        res = []
        for ys in ((None,), (0.15, 0.25), (0.35, 0.5)):
            jobs = [(short, y, o) for y in ys for o in offs]
            with ThreadPoolExecutor(WORKERS) as ex:
                res += list(ex.map(lambda j: cand(*j), jobs))
            if any(L is not None for L, _, _ in res): break
        for L, spec, r in res:
            if L is not None and (best is None or L < best[0]): best = (L, spec)
            if r.returncode != 0:
                last_err = ' | '.join(l for l in r.stderr.splitlines() if 'CHECK FAILED' in l) or r.stderr[-400:]
        if not best and s['kind'] != 'level' and offs == [None]:
            offs2 = sorted({max(1, min(n-2, o)) for o in ([n-8, n-15, n-25, n-40] if t.tf == 'Daily' else [n-4, n-6, n-10, n-16])}, reverse=True)
            for ys in ((None,), (0.15, 0.25)):
                jobs = [(short, y, o) for y in ys for o in offs2]
                with ThreadPoolExecutor(WORKERS) as ex:
                    res2 = list(ex.map(lambda j: cand(*j), jobs))
                res += res2
                for L, spec, r in res2:
                    if L is not None and (best is None or L < best[0]): best = (L, spec)
                if best: break
        if best: break
        if res and not all(all('callout' in l for l in r.stderr.splitlines() if 'CHECK FAILED' in l) for _, _, r in res): break
    if not best:
        return subprocess.CompletedProcess([], 2, '', last_err), png, sp
    spec, bpng, out = best[1]
    json.dump(spec, open(sp, 'w'), indent=1)
    os.replace(bpng, png)          # strict pass implies the real tool's checks pass; drawing is identical
    for f in os.listdir(tmp):
        if f.startswith(f'{sym}_{tf}_') and f.endswith('.png'): os.remove(os.path.join(tmp, f))
    return subprocess.CompletedProcess([], 0, out, ''), png, sp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--vwap', help='folder of <SYM>.csv (date,vw): each session\'s VWAP from Massive');
    ap.add_argument('--bars', required=True); ap.add_argument('--asof', required=True); ap.add_argument('--work', required=True)
    ap.add_argument('--symbols'); ap.add_argument('--volumes'); ap.add_argument('--tf', default='Daily,Weekly')
    a = ap.parse_args()
    asof = dt.date.fromisoformat(a.asof)
    vols = json.load(open(a.volumes)) if a.volumes else {}
    for d in ('data', 'specs', 'out'): os.makedirs(os.path.join(a.work, d), exist_ok=True)
    wdone = T.week_done(asof)
    syms = a.symbols.split(',') if a.symbols else sorted(f[:-4] for f in os.listdir(a.bars) if f.endswith('.csv'))
    results = []
    for sym in syms:
        daily = T.add_vwap(T.load_daily(os.path.join(a.bars, sym + '.csv'), vols, sym), os.path.join(a.vwap, sym + '.csv') if a.vwap else None)
        if daily.datetime.iloc[-1].date() != asof:
            results.append(dict(symbol=sym, error=f'last bar {daily.datetime.iloc[-1].date()}')); continue
        d600 = daily.tail(900).reset_index(drop=True)
        wk = T.weekly_from_daily(daily, wdone).tail(420).reset_index(drop=True)
        T.write_csv(d600, os.path.join(a.work, 'data', f'{sym}_1day.csv'))
        T.write_csv(wk, os.path.join(a.work, 'data', f'{sym}_1week.csv'))
        for tf, full in (('Daily', d600), ('Weekly', wk)):
            if tf not in a.tf: continue
            if tf == 'Weekly' and len(full) < 26:   # Dec 20: too few weeks (ANT listed Nov 19) - say so instead of failing
                r_ = dict(symbol=sym, tf=tf, rc=0, skipped=f'only {len(full)} weeks of trading; no weekly chart yet'); print(json.dumps(r_), flush=True); results.append(r_); continue
            if os.path.exists(os.path.join(a.work, 'out', f'{sym}_{tf.lower()}.png')) and os.environ.get('SKIP_DONE'):
                continue
            try:
                nb0 = 469 if tf == 'Daily' else None   # watchlist daily: ~22 months, as the live set
                if tf == 'Daily' and len(full) > 260 and full.high.tail(469).max() > 4*full.close.iloc[-1]:
                    nb0 = 252   # Dec 20 (audit: FIG): a listing spike 4x+ the price would squeeze today's candles flat; show 1Y
                t = T.TF(full.copy(), wk, tf, nb0, daily=d600)
                s = t.best() or fallback(t)
            except Exception as ex:
                r_ = dict(symbol=sym, tf=tf, rc=9, error=f'setup failed: {ex!r}'[:300]); print(json.dumps(r_), flush=True); results.append(r_); continue
            if s is None:
                results.append(dict(symbol=sym, tf=tf, error='no setup and no level')); continue
            _, _, _, complete = build_levels(t, s)
            if not complete and nb0 != 252:   # the spike case keeps its 1Y window
                for nb in ((int(T.NB[tf]*1.5), 600) if tf == 'Daily' else (int(T.NB[tf]*1.5), T.NB[tf]*2, len(t.full))):
                    nb = min(nb, len(t.full))
                    t2 = T.TF(t.full.copy(), t.wk, tf, nb, daily=t.daily)
                    s2 = t2.best(s['pattern'], s['bias']) if s['kind'] != 'level' else fallback(t2)
                    if not s2: continue
                    t, s = t2, s2
                    if build_levels(t, s)[3] or nb == len(t.full): break
            wk_last = None
            if tf == 'Weekly':
                wk_last = T.last_close_of_week(daily, t.df.datetime.iloc[-1]).date()
                label = wk_last.strftime('%A, %B %-d, %Y')
            else:
                label = asof.strftime('%A, %B %-d, %Y')
            r, png, sp = draw(sym, tf, t, s, label, wk_last, a.work)
            res = dict(symbol=sym, tf=tf, bias=s['bias'], stage=s['stage'], pattern=s['pattern'], score=s['score'],
                       close=float(t.c), png=os.path.basename(png), rc=r.returncode)
            if r.returncode != 0:
                res['error'] = ' | '.join(l for l in r.stderr.splitlines() if 'CHECK FAILED' in l)[:600] or r.stderr[-600:]
            else:
                res['drawn'] = r.stdout.strip().splitlines()[-1]
            print(json.dumps(res), flush=True)
            results.append(res)
    json.dump(results, open(os.path.join(a.work, os.environ.get('RESULTS', 'results.json')), 'w'), indent=1)


if __name__ == '__main__':
    main()
