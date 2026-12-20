#!/usr/bin/env python3
"""Wiseman Capital chart drawer: the exact code behind the approved Nov 27, 2026 SPY/QQQ samples.

Usage:
  python3 draw_chart.py --symbol SPY --tf daily  --data SPY_1day.json  --weekly-data SPY_1week.json \
                        --spec SPY_daily.json --out SPY_daily.png
  python3 draw_chart.py --symbol SPY --tf weekly --data SPY_1week.json --spec SPY_weekly.json \
                        --out SPY_weekly.png --asof 2026-11-27

--data / --weekly-data take Twelve Data time_series JSON ({"values": [...]}), a bare list of bars,
or Twelve Data CSV (';' separated). The spec (JSON) holds the levels, their reasons, markers, the
callout and the footer text. See README.md for every field and the rules it enforces.

Exit code 0 = PNG written and every check passed. Exit code 2 = a check failed; nothing is written
(use --force to write anyway, for looking only, never to publish).
"""
import argparse, json, re, sys, textwrap, datetime as _dt
import numpy as np, pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.transforms
from matplotlib.patches import FancyBboxPatch, Rectangle, ConnectionPatch

BG = '#0B1730'; PANEL = '#0F2040'; GRID = '#22355A'; TXT = '#E6ECF5'; MUTED = '#9FB0CC'
UP = '#22C55E'; DN = '#EF4444'; RES = '#FF5A5F'; SUP = '#2EC4B6'; AV = '#B6FF3B'
TRIG = '#FF9F1C'; CO = '#9DB2D3'; GOLD = '#F5C542'
SMA_COL = {20: '#F5C542', 50: '#E8EAF0', 200: '#F48FB1'}
plt.rcParams['font.family'] = 'DejaVu Sans'
plt.rcParams['text.parse_math'] = False

REASON_WRAP, REASON_MAX_LINES = 84, 4
SHORT_MAX, WHY_MAX_LINES, MAX_LEVELS = 72, 8, 8
ARROW_NEAR = 3   # bars either side of the target the arrow may cross; --strict-arrow makes it 0 (watchlist)
ZONE_TOL = 0.0              # Dec 20 (audit): a bar must really reach the zone; no rounding allowance


# ---------------------------------------------------------------- data
def load_bars(path):
    """Twelve Data time_series JSON, a list of bar dicts, or Twelve Data CSV -> DataFrame oldest first."""
    txt = open(path).read()
    s = txt.lstrip()
    if s.startswith('{') or s.startswith('['):
        obj = json.loads(txt)
        vals = obj.get('values', obj.get('data')) if isinstance(obj, dict) else obj
        if vals is None:
            raise SystemExit(f'{path}: no "values" list in this JSON (Twelve Data status: {obj.get("status")}, {obj.get("message")})')
        df = pd.DataFrame(vals)
    else:
        sep = ';' if txt.split('\n', 1)[0].count(';') else ','
        from io import StringIO
        df = pd.read_csv(StringIO(txt), sep=sep, dtype=str)
    df = df[['datetime', 'open', 'high', 'low', 'close', 'volume'] + (['vwap'] if 'vwap' in df.columns else [])].copy()
    df['datetime'] = pd.to_datetime(df['datetime'])
    if 'vwap' in df.columns: df['vwap'] = pd.to_numeric(df['vwap'], errors='coerce')
    from decimal import Decimal, ROUND_HALF_UP
    for c in ['open', 'high', 'low', 'close']:   # Dec 20 (audit): whole cents, half up, so every printed price agrees
        df[c] = df[c].map(lambda v: float(Decimal(str(v)).quantize(Decimal('0.01'), ROUND_HALF_UP)))
    df['volume'] = df['volume'].astype(float).astype('int64')
    return df.sort_values('datetime').drop_duplicates('datetime').reset_index(drop=True)


def to_weekly(daily):
    """Monday-labelled weeks, like Twelve Data's 1week bars (used only if no weekly file is given)."""
    d = daily.set_index('datetime')
    w = d.resample('W-MON', label='left', closed='left').agg({'open': 'first', 'high': 'max', 'low': 'min', 'close': 'last', 'volume': 'sum'}).dropna()
    return w.reset_index()


# ---------------------------------------------------------------- analysis
def swings(df, k):
    hi = []; lo = []
    for i in range(k, len(df)-k):
        w = df.iloc[i-k:i+k+1]
        if df.high[i] == w.high.max(): hi.append(i)
        if df.low[i] == w.low.min(): lo.append(i)
    return hi, lo


def fmt(p):
    return f'${p:,.2f}'


def lvl_txt(l):
    """A level as a range when its pivots spread over 0.2% or more ($143.44–143.73), else one price."""
    if l['hi'] - l['lo'] >= 0.0025*l['price'] and l.get('range', True):
        return f"{fmt(l['lo'])}–{l['hi']:,.2f}"
    return fmt(l['price'])


def rsi(c, n=14):
    d = c.diff(); up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean(); dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean()
    return 100 - 100/(1+up/dn)


def macd(c, f=12, s_=26, sig=9):
    m = c.ewm(span=f, adjust=False).mean() - c.ewm(span=s_, adjust=False).mean()
    return m, m.ewm(span=sig, adjust=False).mean()


def cmf(df, n=20):
    rng = (df.high - df.low).replace(0, np.nan)
    mfv = (((df.close - df.low) - (df.high - df.close)) / rng).fillna(0) * df.volume
    return mfv.rolling(n).sum() / df.volume.rolling(n).sum()


def atr(df, n=14):
    tr = pd.concat([df.high-df.low, (df.high-df.close.shift()).abs(), (df.low-df.close.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1/n, adjust=False).mean()


def avwap(df, anchor):
    m = df.datetime >= pd.Timestamp(anchor)
    d = df[m]; tp = (d.high+d.low+d.close)/3
    if 'vwap' in d.columns: tp = d.vwap.where(d.vwap.notna(), tp)   # the session's own VWAP when we have it
    s = pd.Series(np.nan, index=df.index); s[m] = ((tp*d.volume).cumsum()/d.volume.cumsum()).values
    return s


def avwap_on(full, daily, anchor):
    """AVWAP on `full`'s bars, worked out from daily bars when they are given (Dec 19 rule: the same daily data on
    the daily and the weekly chart). A weekly bar gets the value at its last daily session."""
    if daily is None: return avwap(full, anchor)
    av = avwap(daily, anchor).to_numpy(); dd = daily.datetime.to_numpy(); fd = full.datetime.to_numpy()
    out = np.full(len(full), np.nan)
    for i in range(len(full)):
        nxt = fd[i+1] if i+1 < len(full) else fd[i] + np.timedelta64(7, 'D')
        k = np.searchsorted(dd, nxt) - 1
        if k >= 0 and dd[k] >= fd[i]: out[i] = av[k]
    return pd.Series(out, index=full.index)


def vprofile(d, n=48):
    lo, hi = d.low.min(), d.high.max()
    bins = np.linspace(lo, hi, n+1); v = np.zeros(n)
    for _, r in d.iterrows():
        a = max(np.searchsorted(bins, r.low)-1, 0); b = min(np.searchsorted(bins, r.high)-1, n-1)
        v[a:b+1] += r.volume/(b-a+1)
    i = np.argmax(v); poc = (bins[i]+bins[i+1])/2
    order = np.argsort(v)[::-1]; tot = v.sum(); acc = 0; sel = []
    for j in order:
        sel.append(j); acc += v[j]
        if acc >= 0.7*tot: break
    val, vah = bins[min(sel)], bins[max(sel)+1]
    return bins, v, poc, val, vah


def score(df, wk, cfg, sma, av_last, bins, v):
    """16 confluences, each a plain test on the data. Returns list of (name, passed)."""
    b = 1 if cfg['bias'] == 'BULLISH' else -1
    L = cfg['trigger']; c = df.close.iloc[-1]
    near = lambda x, pct: abs(x-L)/L*100 <= pct
    res = []
    hi, lo = swings(wk, 3)
    wl = [wk.high[i] for i in hi]+[wk.low[i] for i in lo]
    res.append(('weekly S/R at trigger', any(near(x, 1.0) for x in wl)))
    res.append(('SMA at trigger', any(near(x, 1.0) for x in sma.values())))
    res.append(('round number', near(round(L/25)*25, 0.4)))
    res.append(('AVWAP at trigger', near(av_last, 1.0)))
    k = np.searchsorted(bins, L)-1
    res.append(('high-volume zone', 0 <= k < len(v) and v[k] >= np.percentile(v, 70)))
    w = df.tail(cfg['nbars']); H, Lo = w.high.max(), w.low.min()
    fibs = [H-(H-Lo)*f for f in (0.382, 0.5, 0.618)]
    res.append(('Fib 38-62% of swing', any(near(x, 0.75) for x in fibs)))
    h2, l2 = swings(df, 3 if cfg['tf'] == 'Weekly' else 5)
    fl = [df.high[i] for i in h2[:-1]]+[df.low[i] for i in l2[:-1]]
    res.append(('prior fractal swing', any(near(x, 0.5) for x in fl)))
    res.append(('open gap nearby', cfg.get('gap_near', False)))
    last5 = df.tail(5); dirv = last5.volume[(last5.close > last5.open) == (b > 0)].sum(); oppv = last5.volume[(last5.close > last5.open) != (b > 0)].sum()
    res.append(('volume with the move', dirv > oppv))
    r = rsi(df.close); res.append(('RSI momentum agrees', np.sign(r.iloc[-1]-r.iloc[-4]) == b))
    # Dec 19 rule: no follow-through credit on the bar that made the setup; it needs a later session closing past
    # that bar's close (event_age = sessions since the setup's bar; None = old specs, old test)
    age = cfg.get('event_age')
    # Dec 20 (audit): credit only a dated, confirmed event (the trigger close) and a later session closing past it;
    # no event (pending, forming, testing) = no credit
    ft = age is not None and 1 <= age <= 3 and np.sign(c - df.close.iloc[-1-age]) == b
    res.append(('follow-through 1-3 bars', bool(ft)))
    res.append(('retest of broken level', cfg.get('retest', False)))
    a = atr(df).iloc[-1]; res.append(('ATR breakout buffer', (c-L)*b >= 0.25*a))
    res.append(('higher-timeframe trend', cfg['htf_ok']))
    obv = (np.sign(df.close.diff()).fillna(0)*df.volume).cumsum(); res.append(('OBV agrees', np.sign(obv.iloc[-1]-obv.iloc[-11]) == b))
    res.append(('ROC(12) agrees', np.sign(c/df.close.iloc[-13]-1) == b))   # same window as the FLOWS panel
    return res


# ---------------------------------------------------------------- checks
def _in_zone(x, lo, hi):
    return lo*(1-ZONE_TOL) <= x <= hi*(1+ZONE_TOL)


def touch_ok(df, i, l, kind):
    """The marker rule. A ▲ (bounce) is valid when the bar's low lands inside the level zone and the close
    is at/above the level line, or (gap reversal) the close holds the zone and the next bar closes above
    the line without breaking the zone. A ▼ (rejection) is the mirror image on the bar's high."""
    r = df.iloc[i]; n = df.iloc[i+1] if i+1 < len(df) else None
    lo, hi, p = l['lo'], l['hi'], l['price']
    if kind == 'up':
        # Dec 20 (audit): the gap-reversal case needs a real gap, the next bar opening above the touch bar's high
        return _in_zone(r.low, lo, hi) and (r.close > p or (r.close >= lo and n is not None and n.open > r.high and n.close > p and n.low >= lo*(1-ZONE_TOL)))
    return _in_zone(r.high, lo, hi) and (r.close < p or (r.close <= hi and n is not None and n.open < r.low and n.close < p and n.high <= hi*(1+ZONE_TOL)))


def check_spec(cfg, df, errors, warnings):
    lv = cfg['levels']
    dates = {d.strftime('%Y-%m-%d'): i for i, d in enumerate(df.datetime)}
    if not 1 <= len(lv) <= MAX_LEVELS:
        errors.append(f'{len(lv)} levels: need 1 to {MAX_LEVELS} so every callout fits without covering anything')
    for l in lv:
        tag = f"{l.get('id')} {l.get('price')}"
        for k in ('id', 'kind', 'price', 'lo', 'hi', 'reason', 'short'):
            if k not in l or l[k] in ('', None): errors.append(f'{tag}: missing "{k}" (every level must say why it is there)')
        if not ('id' in l and 'reason' in l and 'short' in l and 'lo' in l): continue
        if not l['lo'] <= l['price'] <= l['hi']: errors.append(f'{tag}: price must sit inside lo..hi')
        nl = len(textwrap.wrap(l['reason'], REASON_WRAP))
        if nl > REASON_MAX_LINES: errors.append(f'{tag}: reason runs {nl} lines, max {REASON_MAX_LINES}; it would spill out of its box. Shorten it.')
        if len(l['short']) > SHORT_MAX: errors.append(f'{tag}: ladder line is {len(l["short"])} chars, max {SHORT_MAX}')
        marked = {}
        for d, kind in l.get('marks', []):
            if kind not in ('up', 'down'): errors.append(f'{tag}: marker {d} kind must be "up" or "down"'); continue
            if d not in dates: errors.append(f'{tag}: marker {d} is not a bar in the chart window'); continue
            i = dates[d]; marked[d] = kind; r = df.iloc[i]
            if not touch_ok(df, i, l, kind):
                errors.append(f"{tag}: marker {d} {'▲' if kind == 'up' else '▼'} fails the marker rule "
                              f"(O {r.open:.2f} H {r.high:.2f} L {r.low:.2f} C {r.close:.2f}; zone {l['lo']}-{l['hi']}). Remove it, and fix the reason if it names it.")
        # missing markers: swing lows/highs (2 bars either side) inside the zone that turned, with no marker
        for i in range(len(df)):
            d = df.datetime[i].strftime('%Y-%m-%d')
            if d in marked: continue
            a, b = max(0, i-2), min(len(df), i+3)
            r = df.iloc[i]
            if r.low == df.low[a:b].min() and touch_ok(df, i, l, 'up'):
                errors.append(f'{tag}: missing ▲ on {d} (swing low {r.low:.2f} bounced inside the zone). Add ["{d}", "up"] and count it in the reason.')
            if r.high == df.high[a:b].max() and touch_ok(df, i, l, 'down'):
                errors.append(f'{tag}: missing ▼ on {d} (swing high {r.high:.2f} turned down inside the zone). Add ["{d}", "down"] and count it in the reason.')
    why_lines = len(textwrap.wrap(cfg['why'], 62))
    if why_lines > WHY_MAX_LINES - 3: errors.append(f'"why" runs {why_lines} lines; keep it to {WHY_MAX_LINES-3} so the passing list still fits')
    co = cfg.get('callout')
    if co:
        if not co.get('lines') or not co['lines'][0]: errors.append('callout needs lines: [name, "Why: ...", ...]')
        elif not any(s.lower().startswith('why') for s in co['lines'][1:]): errors.append('callout must say why the pattern is called: add a line starting "Why:"')
        if co['at'][0] not in dates: errors.append(f"callout points at {co['at'][0]}, not a bar in the window")
        if isinstance(co.get('box'), list) and isinstance(co['box'][0], str) and co['box'][0] not in dates:
            errors.append(f"callout box date {co['box'][0]} is not a bar in the window")
    if 'geo' in cfg and cfg['geo']:
        errors.append('pattern lines ("geo") are not allowed on any chart: use the callout and say why')


# ---------------------------------------------------------------- layout helpers
def spread(targets, h, lo=0.0, hi=1.0, gap=0.006):
    order = np.argsort(targets)[::-1]
    ys = [targets[i] for i in order]
    step = h+gap
    for i in range(1, len(ys)):
        if ys[i-1]-ys[i] < step: ys[i] = ys[i-1]-step
    if ys[-1]-h/2 < lo:
        ys[-1] = lo+h/2
        for i in range(len(ys)-2, -1, -1):
            if ys[i]-ys[i+1] < step: ys[i] = ys[i+1]+step
    if ys[0]+h/2 > hi:
        ys[0] = hi-h/2
        for i in range(1, len(ys)):
            if ys[i-1]-ys[i] < step: ys[i] = ys[i-1]-step
    out = [0]*len(ys)
    for k, i in enumerate(order): out[i] = ys[k]
    return out


def box_problems(bx0, bx1, by0, by1, df, lv, cfg, ti, n, y0, y1):
    probs = []
    for i in range(max(int(np.floor(bx0)), 0), min(int(np.ceil(bx1)), n-1)+1):
        if df.high[i] >= by0 and df.low[i] <= by1: probs.append(f'candle {df.datetime[i].date()}')
        for col in ['s20', 's50', 's200', 'av']:
            vv = df[col][i]
            if not np.isnan(vv) and by0 <= vv <= by1: probs.append(f'{col} {df.datetime[i].date()}')
    for l in lv:
        if l['lo'] <= by1 and l['hi'] >= by0 or by0 <= l['price'] <= by1: probs.append('level '+l['id'])
    if by0 <= cfg['trigger'] <= by1 and bx1 >= ti: probs.append('trigger')
    if bx0 < -1 or bx1 > n+3 or by0 < y0 or by1 > y1: probs.append('outside the chart')
    return sorted(set(probs))


def arrow_hits(bx0, bx1, by0, by1, tx, ty, df, n, start=None):
    """Candles the callout's straight arrow would cross, outside the box and away from the target bar. The arrow is
    drawn from the text anchor (start), not the box centre (Dec 20 audit: CRWD daily), so that is where the line begins."""
    cx, cy = (bx0+bx1)/2, (by0+by1)/2   # matplotlib starts the arrow at the text box centre (relpos 0.5, 0.5)
    t = np.linspace(0, 1, max(200, int(6*abs(tx-cx)) + 50))   # Dec 20: fine enough to catch every bar the arrow crosses
    px, py = cx+(tx-cx)*t, cy+(ty-cy)*t
    # Dec 20 (audit): test the bar on each side as well, so an arrow passing just beside a candle body counts
    # Dec 20 (audit: CRWD daily, 2 px from a body): also test the next bar on each side, so a line passing just
    # beside a candle counts as touching it
    px = np.concatenate([px, px, px]); py = np.concatenate([py, py, py])
    m_ = len(t); i = np.rint(px).astype(int); i[m_:2*m_] -= 1; i[2*m_:] += 1
    beside = np.abs(px - i) <= 0.7
    # Dec 20 (audit): on the target bar itself only the tip may sit inside the candle; a steep arrow running down
    # through that candle to reach the trigger line counts as covering it
    rng = float(df.high.max() - df.low.min()) or 1.0
    near_tip = ((np.abs(i-tx) <= ARROW_NEAR) & (ARROW_NEAR > 0)) | ((np.rint(tx) == i) & (np.abs(py-ty) <= 0.012*rng))
    keep = ~((bx0 <= px) & (px <= bx1) & (by0 <= py) & (py <= by1)) & ~near_tip & beside & (i >= 0) & (i < n)
    i, py = i[keep], py[keep]
    if not len(i): return []
    lo, hi = df.low.to_numpy()[i], df.high.to_numpy()[i]
    pad = 0.004*rng                      # Dec 20 (audit): keep clear of wick tips too, not just the candle range
    hit = i[(lo - pad <= py) & (py <= hi + pad)]
    return sorted({str(df.datetime.iloc[j].date()) for j in np.unique(hit)})


# ---------------------------------------------------------------- drawing
def render(cfg, full, wk, path, asof, errors, daily=None):
    for p in (20, 50, 200): full[f's{p}'] = full.close.rolling(p).mean().round(6) + 1e-9   # Dec 20: x.xx5 prints half-up
    full['av'] = avwap_on(full, daily, cfg['av_anchor'])
    # Dec 20 (audit): the AVWAP uses each session's real VWAP; any session without one falls back to (H+L+C)/3 and
    # the chart says so ("est.")
    src_ = daily if daily is not None else full
    since_ = src_[src_.datetime >= pd.Timestamp(cfg['av_anchor'])]
    av_miss = int(since_.vwap.isna().sum()) if 'vwap' in since_.columns else len(since_)
    if av_miss and '(est.' not in cfg['av_leg']:
        cfg['av_leg'] = cfg['av_leg'].rstrip(')') + ', est.)' if cfg['av_leg'].endswith(')') else cfg['av_leg'] + ' (est.)'
    df = full.tail(cfg['nbars']).reset_index(drop=True)
    n = len(df); c = df.close.iloc[-1]; last = df.datetime.iloc[-1]
    x = np.arange(n)
    sma = {p: full[f's{p}'].iloc[-1] for p in (20, 50, 200) if not np.isnan(full[f's{p}'].iloc[-1])}
    vpd = (daily if (cfg.get('vp_daily') and daily is not None) else full).tail(cfg['vp_bars'])
    bins, v, poc, val, vah = vprofile(vpd[(vpd.high >= 0)], 60)
    sc = score(full, wk, cfg, sma, full.av.iloc[-1], bins, v)
    npass = sum(p for _, p in sc)
    idx = {d.strftime('%Y-%m-%d'): i for i, d in enumerate(df.datetime)}
    ti = int(df.index[df.datetime >= pd.Timestamp(cfg['trig_from_date'])][0]) if 'trig_from_date' in cfg else 0

    fig = plt.figure(figsize=(16, 9), dpi=480, facecolor=BG)
    L, PW = 0.045, 0.62
    VPW = 0.05
    PILLX, PILLW = L+PW+VPW+0.018, 0.255
    PB, PH = 0.335, 0.545
    ax = fig.add_axes([L, PB, PW, PH], facecolor=BG)
    axv = fig.add_axes([L, 0.245, PW, 0.08], facecolor=BG, sharex=ax)
    axp = fig.add_axes([L+PW, PB, VPW, PH], facecolor=BG, sharey=ax)
    axl = fig.add_axes([PILLX, PB, PILLW, PH], facecolor='none'); axl.set_axis_off(); axl.set_xlim(0, 1); axl.set_ylim(0, 1)

    lv = cfg['levels']
    ymin = min([df.low.min(), poc]+[l['lo'] for l in lv]); ymax = max([df.high.max(), poc]+[l['hi'] for l in lv])
    pad = (ymax-ymin)*cfg.get('ypad', 0.05); ax.set_ylim(ymin-pad, ymax+pad)   # ypad: extra headroom for the callout (default 0.05)
    ax.set_xlim(-1, n+3)
    y0, y1 = ax.get_ylim()
    yf = lambda y: (y-y0)/(y1-y0)

    for a in (ax, axv, axp):
        for s in a.spines.values(): s.set_visible(False)
        a.tick_params(colors=MUTED, labelsize=7, length=0)
    ax.grid(True, color=GRID, lw=0.4, alpha=0.6); axv.grid(True, axis='x', color=GRID, lw=0.4, alpha=0.6)
    ax.yaxis.tick_left(); plt.setp(ax.get_xticklabels(), visible=False)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v_, _: f'{v_:,.0f}'))

    for l in lv:
        col = RES if l['kind'] == 'R' else SUP
        if l['hi']-l['lo'] > 0.05:
            ax.axhspan(l['lo'], l['hi'], color=col, alpha=0.10, lw=0, zorder=1)
            axp.axhspan(l['lo'], l['hi'], color=col, alpha=0.10, lw=0, zorder=1)
        ax.axhline(l['price'], color=col, lw=0.9, alpha=0.9, zorder=2)
        axp.axhline(l['price'], color=col, lw=0.9, alpha=0.9, zorder=3)

    w = 0.62; wlw = 0.7 if n <= 200 else 0.45
    for i, r in df.iterrows():
        col = UP if r.close >= r.open else DN
        ax.vlines(i, r.low, r.high, color=col, lw=wlw, zorder=4)
        ax.add_patch(Rectangle((i-w/2, min(r.open, r.close)), w, max(abs(r.close-r.open), (y1-y0)*0.0008), color=col, zorder=5, lw=0))
        axv.bar(i, r.volume, width=w, color=col, alpha=0.55)
    axv.plot(x, df.volume.rolling(20).mean(), color=MUTED, lw=0.7, alpha=0.8)
    axv.yaxis.set_major_locator(matplotlib.ticker.MaxNLocator(3))
    axv.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(
        lambda v_, _: '0' if v_ == 0 else (f'{v_/1e9:g}B' if v_ >= 1e9 else f'{v_/1e6:g}M')))
    axv.tick_params(axis='y', labelsize=6, colors=MUTED)
    ticks = []; labs = []; prev = None
    for i, d in enumerate(df.datetime):
        key = (d.year, d.month)
        if key != prev:
            ticks.append(i); labs.append(d.strftime("%b '%y") if (d.month == 1 or not ticks[:-1]) else d.strftime('%b')); prev = key
    if df.datetime[0].day > 10:
        ticks, labs = ticks[1:], labs[1:]
        labs[0] = df.datetime[ticks[0]].strftime("%b '%y")
    if cfg['tf'] == 'Weekly':
        keep = [k for k, t in enumerate(ticks) if df.datetime[t].month in (1, 4, 7, 10)]
        ticks = [ticks[k] for k in keep]
        labs = [df.datetime[t].strftime("%b '%y") if df.datetime[t].month == 1 or k == 0 else df.datetime[t].strftime('%b') for k, t in enumerate(ticks)]
    axv.set_xticks(ticks); axv.set_xticklabels(labs, fontsize=7, color=MUTED)

    for p, col in SMA_COL.items():
        if f's{p}' in df and not df[f's{p}'].isna().all():
            ax.plot(x, df[f's{p}'], color=col, lw=1.0, alpha=0.9, zorder=6)
    ax.plot(x, df.av, color=AV, lw=1.1, alpha=0.95, zorder=6)

    tl = cfg.get('early_line') or {}
    ax.hlines(tl.get('price', cfg['trigger']), ti, n+2, colors=TRIG, linestyles=(0, (4, 2.5)), lw=1.2, zorder=7)
    # secondary levels: thin dotted lines, named at the right edge
    for l in cfg.get('secondary', []):
        col = RES if l['kind'] == 'R' else SUP
        ax.axhline(l['price'], color=col, lw=0.6, alpha=0.55, ls=(0, (1, 2)), zorder=2)
        axp.axhline(l['price'], color=col, lw=0.6, alpha=0.55, ls=(0, (1, 2)), zorder=3)
        axp.text(1.03, l['price'], l['id'], transform=matplotlib.transforms.blended_transform_factory(axp.transAxes, axp.transData),
                 fontsize=5, color=col, ha='left', va='center', zorder=8)

    # touch markers (validated by check_spec before drawing)
    off = (y1-y0)*0.018; msz = 4.2 if n <= 200 else 3.4
    for l in lv:
        for d, kind in l.get('marks', []):
            if d not in idx: continue
            i = idx[d]
            lo_n = df.low[max(i-1, 0):i+2].min(); hi_n = df.high[max(i-1, 0):i+2].max()
            if kind == 'up':
                ax.plot(i, lo_n-off, marker='^', ms=msz, color=SUP, mec=BG, mew=0.4, zorder=9)
            else:
                ax.plot(i, hi_n+off, marker='v', ms=msz, color=RES, mec=BG, mew=0.4, zorder=9)

    ax.scatter([n-1], [c], s=150, facecolors='none', edgecolors='#FF3B3B', linewidths=1.4, zorder=10)

    # volume profile: value area brighter blue, rest faint, POC yellow
    centers = (bins[:-1]+bins[1:])/2; hgt = bins[1]-bins[0]
    axp.barh(centers, v/v.max(), height=hgt*0.9, color=[(0.357, 0.525, 0.773, 0.85) if val <= cc <= vah else (0.42, 0.49, 0.60, 0.35) for cc in centers], zorder=2)
    k = np.argmax(v); axp.barh(centers[k], 1.0, height=hgt*0.9, color=GOLD, alpha=0.9, zorder=3)
    axp.set_xlim(0, 1.05); axp.set_xticks([]); plt.setp(axp.get_yticklabels(), visible=False)
    win = re.search(r'\((.*)\)', cfg['vp_label']).group(1)
    axp.text(0.5, -0.012, 'VOLUME\nPROFILE', transform=axp.transAxes, ha='center', va='top', fontsize=5.2, color=MUTED, linespacing=1.2)
    axp.text(0.5, -0.06, cfg['vp_label'], transform=axp.transAxes, ha='center', va='top', fontsize=4.8, color=MUTED)
    axp.text(0.5, -0.095, 'brighter = value area (70%)', transform=axp.transAxes, ha='center', va='top', fontsize=4.4, color='#7FA3D9')

    # level callouts (pills) in a column beside the chart, POC last, each with an arrow to its line
    PH_FR = 0.088
    targets = [yf(l['price']) for l in lv] + [min(yf(l['price']) for l in lv) - 0.001]
    cy_all = spread(targets, PH_FR, lo=0.01, hi=0.985, gap=0.016)
    cy, poc_cy = cy_all[:-1], cy_all[-1]
    for l, yc in zip(lv, cy):
        col = RES if l['kind'] == 'R' else SUP
        axl.add_patch(FancyBboxPatch((0.06, yc-PH_FR/2), 0.93, PH_FR, boxstyle='round,pad=0.004,rounding_size=0.012',
                                     fc=PANEL, ec=col, lw=1.0, transform=axl.transAxes, zorder=3))
        axl.add_patch(Rectangle((0.06, yc-PH_FR/2+0.004), 0.012, PH_FR-0.008, color=col, transform=axl.transAxes, zorder=4, lw=0))
        pct = (l['price']/c-1)*100
        axl.text(0.095, yc+PH_FR/2-0.011, f"{l['id']}  {lvl_txt(l)}  {pct:+.1f}%", transform=axl.transAxes, ha='left', va='top',
                 fontsize=7.6, fontweight='bold', color=col, zorder=5)
        axl.text(0.095, yc+PH_FR/2-0.031, textwrap.fill(l['reason'], REASON_WRAP), transform=axl.transAxes, ha='left', va='top', fontsize=5.5,
                 color=TXT, linespacing=1.25, zorder=5)
        fig.add_artist(ConnectionPatch(xyA=(0.06, yc), coordsA=axl.transAxes, xyB=(1.0, yf(l['price'])), coordsB=axp.transAxes,
                                       arrowstyle='-|>', mutation_scale=6, color=col, lw=0.8, zorder=2))
    yc = poc_cy
    axl.add_patch(FancyBboxPatch((0.06, yc-PH_FR/2), 0.93, PH_FR, boxstyle='round,pad=0.004,rounding_size=0.012',
                                 fc=PANEL, ec=GOLD, lw=1.0, transform=axl.transAxes, zorder=3))
    axl.add_patch(Rectangle((0.06, yc-PH_FR/2+0.004), 0.012, PH_FR-0.008, color=GOLD, transform=axl.transAxes, zorder=4, lw=0))
    axl.text(0.095, yc+PH_FR/2-0.011, f"POC  {fmt(poc)}  {(poc/c-1)*100:+.1f}%", transform=axl.transAxes, ha='left', va='top',
             fontsize=7.6, fontweight='bold', color=GOLD, zorder=5)
    axl.text(0.095, yc+PH_FR/2-0.031, textwrap.fill(f"Point of control: the price with the most volume traded over {cfg.get('vp_desc') or f'the chart window ({win})'}. "
             f"The yellow bar on the volume profile.", REASON_WRAP), transform=axl.transAxes, ha='left', va='top', fontsize=5.5,
             color=TXT, linespacing=1.25, zorder=5)
    fig.add_artist(ConnectionPatch(xyA=(0.06, yc), coordsA=axl.transAxes, xyB=(1.0/1.05+0.004, centers[k]), coordsB=axp.transData,
                                   arrowstyle='-|>', mutation_scale=6, color=GOLD, lw=0.8, zorder=4, shrinkB=0))

    # header
    rend = fig.canvas.get_renderer()
    fw = fig.get_window_extent(rend).width
    right = lambda t_: t_.get_window_extent(rend).x1 / fw
    st = fig.text(0.045, 0.962, cfg['sym'], fontsize=34, fontfamily='DejaVu Serif', fontweight='bold', color=TXT, va='top')
    if cfg.get('name'):
        nm = cfg['name'] + (f"  ·  {cfg['exchange']}" if cfg.get('exchange') else '')
        nt = fig.text(right(st) + 0.012, 0.936, nm, fontsize=10, color=MUTED, va='center')
        while right(nt) > 0.385 and len(nm) > 12:
            nm = nm[:-4].rstrip(' ·,') + '…'; nt.set_text(nm)
    pt = fig.text(0.046, 0.902, f"{cfg['tf']}  ·  {fmt(c)}", fontsize=12, color=MUTED, va='top')
    pc = full.close.iloc[-2]; ch = c - pc
    per = {'Daily': 'on the day', 'Weekly': 'on the week'}.get(cfg['tf'], '')
    fig.text(right(pt) + 0.008, 0.902, f"{'+' if ch >= 0 else '-'}${abs(ch):,.2f} ({ch/pc*100:+.2f}%) {per}", fontsize=12,
             color=UP if ch >= 0 else DN, fontweight='bold', va='top')
    bcol = UP if cfg['bias'] == 'BULLISH' else DN
    bt = fig.text(0.985, 0.948, f"  {cfg['badge']}  ", fontsize=10.5 if len(cfg['badge']) < 22 else 8.0, fontweight='bold', color='white', va='center', ha='right',
             bbox=dict(boxstyle='round,pad=0.45,rounding_size=0.8', fc=bcol, ec='none'))
    pp = fig.text(0.985, 0.912, f"  {cfg['pattern']}  ·  {npass}/16 confluences  ", fontsize=8.5, color=TXT, va='center', ha='right',
                  bbox=dict(boxstyle='round,pad=0.42,rounding_size=0.8', fc='#1A2C52', ec=CO, lw=0.9))
    items = [('SMA 20', SMA_COL[20], '-'), ('SMA 50', SMA_COL[50], '-'), ('SMA 200', SMA_COL[200], '-'),
             (cfg['av_leg'], AV, '-'), (cfg['early_line']['label'] if cfg.get('early_line') else 'Trigger', TRIG, '--')]
    lx = 0.40
    for lab, col, ls in items:
        fig.add_artist(matplotlib.lines.Line2D([lx, lx+0.018], [0.945, 0.945], color=col, lw=1.6, ls=ls, transform=fig.transFigure))
        fig.text(lx+0.022, 0.945, lab, fontsize=7, color=TXT, va='center')
        lx += 0.022+0.0043*len(lab)+0.011
    sv = '   ·   '.join(f'SMA {p} {fmt(s_)}' for p, s_ in sma.items())
    if cfg.get('met_txt'):
        mt = fig.text(0.985, 0.889, cfg['met_txt'], fontsize=6.6, color=TXT, va='center', ha='right')
        if mt.get_window_extent(rend).x0 / fw < 0.675:
            errors.append('header: the trigger note under the pills is too long for the space')
    svt = fig.text(0.40, 0.915, f"{sv}   ·   AVWAP {fmt(full.av.iloc[-1])}", fontsize=6.8, color=MUTED, va='center')
    pl = pp.get_window_extent(rend).x0 / fw - 0.006      # left edge of the pattern pill, with its padding
    if right(svt) > pl or lx > bt.get_window_extent(rend).x0 / fw - 0.006:
        errors.append('header: the verdict pills would cover the indicator legend; shorten the pattern name')
    fig.text(0.40, 0.893, '▲ bounce at a level   ▼ rejected at a level   (marked on the candle that tested it)', fontsize=6.2, color=MUTED, va='center')

    # footer
    fig.add_artist(Rectangle((0, 0), 1, 0.215, color=PANEL, transform=fig.transFigure, zorder=0))
    fig.add_artist(matplotlib.lines.Line2D([0, 1], [0.215, 0.215], color=GRID, lw=0.8, transform=fig.transFigure))
    for xx, title in [(0.02, 'WHY'), (0.285, 'LADDER'), (0.655, 'LEVELS'), (0.83, 'FLOWS')]:
        fig.text(xx, 0.198, title, fontsize=8, fontweight='bold', color=GOLD, va='top')
    passed = [nm for nm, p in sc if p]
    bull = cfg['bias'] == 'BULLISH'
    m_a, sg_a = macd(full.close); cm_a = cmf(full).iloc[-1]; r_a = rsi(full.close).iloc[-1]
    unit_ = 'day' if cfg['tf'] == 'Daily' else 'week'
    against = []
    for p_ in (50, 200):
        v_ = full[f's{p_}'].iloc[-1]
        if not np.isnan(v_) and (c < v_) == bull: against.append(f"{'under' if bull else 'over'} the {p_}-{unit_} SMA")
    if (m_a.iloc[-1] < sg_a.iloc[-1]) == bull: against.append(f"MACD {'below' if bull else 'above'} its signal")
    if (cm_a < -0.05 and bull) or (cm_a > 0.05 and not bull): against.append(f"money flow (CMF) {'negative' if bull else 'positive'}")
    if (r_a < 50) == bull: against.append(f"RSI {r_a:.0f}")
    if (c/full.close.iloc[-13] - 1 < 0) == bull: against.append(f"12-bar ROC {(c/full.close.iloc[-13]-1)*100:+.1f}%")
    cfg_why = cfg['why'] + ('\nAgainst it: ' + ', '.join(against[:4]) + '.' if against else '')
    why = cfg_why + '\nPassing (' + f'{npass}/16): ' + (', '.join(passed) if passed else 'none') + '.'
    fig.text(0.02, 0.172, '\n'.join(textwrap.fill(x_, 62) for x_ in why.split('\n')),
             fontsize=6.2, color=TXT, va='top', linespacing=1.35)
    yy = 0.172
    for l in lv:
        col = RES if l['kind'] == 'R' else SUP
        pct = (l['price']/c-1)*100
        fig.text(0.285, yy, f"{l['id']} {lvl_txt(l)} {pct:+.1f}%", fontsize=6.2, color=col, fontweight='bold', va='top')
        fig.text(0.395, yy, l['short'], fontsize=6.2, color=TXT, va='top')
        yy -= 0.0205
    if cfg.get('secondary'):
        sec = '   '.join(f"{l['id']} {lvl_txt(l)} ({l['short']})" for l in cfg['secondary'])
        fig.text(0.285, yy - 0.004, 'Secondary:  ' + textwrap.fill(sec, 110, subsequent_indent='                    '), fontsize=5.3, color=MUTED, va='top', linespacing=1.3)
    a14 = atr(full).iloc[-1]
    levels_txt = [('Trigger', cfg['trigger_txt']), ('Invalidation', cfg['inval_txt']), (cfg.get('target_lab', 'Target'), cfg['target_txt']),
                  ('AVWAP', f"{fmt(full.av.iloc[-1])} from the {cfg['av_desc']}" + (f" (estimate: {av_miss} of {len(since_)} sessions use high/low/close)" if av_miss else '')
                   + (f"; {cfg['av_ref']}" if cfg.get('av_ref') else '')),
                  ('ATR(14)', f"{fmt(a14)} ({a14/c*100:.1f}%)")]
    yy = 0.172
    # Dec 20 (audit: eight ATR(14) rows were cut off at the bottom edge): when the column would run past the panel,
    # the rows close up (line height stays the font's own), and a row that still would not fit fails the chart
    nl = [len(textwrap.wrap(v_, 32)) for _, v_ in levels_txt]
    step, gap = (0.0185, 0.0) if 0.172 - 0.0185*sum(nl) >= 0.03 else (0.0128, 0.0045)
    lev_rows = []
    for (k_, v_), m_ in zip(levels_txt, nl):
        fig.text(0.655, yy, k_, fontsize=6.2, color=MUTED, va='top')
        lev_rows.append(fig.text(0.71, yy, textwrap.fill(v_, 32), fontsize=6.2, color=TXT, va='top', linespacing=1.3))
        yy -= step*m_ + gap
    vol20 = full.volume.iloc[-21:-1].mean(); r14 = rsi(full.close).iloc[-1]
    m_, sg_ = macd(full.close); cm = cmf(full).iloc[-1]; roc12 = (c/full.close.iloc[-13]-1)*100
    flows = [('Volume', (f"{full.volume.iloc[-1]/1e9:.2f}B" if full.volume.iloc[-1] >= 1e9 else f"{full.volume.iloc[-1]/1e6:.1f}M") + f" = {full.volume.iloc[-1]/vol20:.2f}× 20-bar avg" + (cfg.get('vol_note', ''))),
             ('RSI(14)', f"{r14:.1f}" + (' (overbought)' if r14 >= 70 else ' (oversold)' if r14 <= 30 else '')),
             ('MACD', f"{m_.iloc[-1]:.2f}, signal {sg_.iloc[-1]:.2f}" + (' (above)' if m_.iloc[-1] > sg_.iloc[-1] else ' (below)')),
             ('CMF(20)', f"{cm:+.2f} ({'money flowing in' if cm > 0.05 else 'money flowing out' if cm < -0.05 else 'flat'})"),
             ('ROC(12)', f"{roc12:+.1f}% over 12 bars"),
             ('Value area', f"{fmt(val)} – {fmt(vah)}"), ('POC', fmt(poc))]
    yy = 0.172
    for k_, v_ in flows:
        fig.text(0.83, yy, k_, fontsize=6.2, color=MUTED, va='top')
        wr = textwrap.wrap(v_, 30)
        lev_rows.append(fig.text(0.882, yy, '\n'.join(wr), fontsize=6.2, color=TXT, va='top', linespacing=1.3))
        yy -= 0.0185*len(wr)
    fig.text(0.02, 0.012, cfg.get('asof_txt') or f"Close {asof.strftime('%b')} {asof.day}, {asof.year}", fontsize=7.5, color=MUTED, va='bottom')
    brand = fig.text(0.985, 0.008, 'Wiseman Capital', fontsize=9.5, fontfamily='DejaVu Serif', fontweight='bold', color=TXT, va='bottom', ha='right')

    # pattern callout: a box off the candles with a thin arrow, never lines drawn on the candles
    co = cfg.get('callout')
    if co:
        auto = co.get('box') in (None, 'auto')
        start = (n*0.45, y0+(y1-y0)*0.45) if auto else (idx[co['box'][0]] if isinstance(co['box'][0], str) else co['box'][0], co['box'][1])
        ann = ax.annotate(co['lines'][0].upper() + '\n' + '\n'.join(co['lines'][1:]), xy=(idx[co['at'][0]]+co.get('dx', 0), co['at'][1]),
                          xytext=start, textcoords='data',
                          ha='left', va='top', fontsize=6.0, color=TXT, linespacing=1.35, zorder=12,
                          bbox=dict(boxstyle='round,pad=0.7,rounding_size=0.8', fc=PANEL, ec=CO, lw=0.9),
                          arrowprops=dict(arrowstyle='-|>', color=CO, lw=0.7, mutation_scale=7, shrinkA=0, shrinkB=(4 if ARROW_NEAR == 0 else 1.5),   # watchlist: tip stops just short of the candle
                          
                                          connectionstyle=co.get('conn', 'arc3,rad=0')))
        fig.canvas.draw()
        inv = ax.transData.inverted()

        def bbox_data():
            bb = ann.get_bbox_patch().get_window_extent()
            (bx0, by0), (bx1, by1) = inv.transform([[bb.x0, bb.y0], [bb.x1, bb.y1]])
            return bx0, bx1, by0, by1
        if auto:
            bx0, bx1, by0, by1 = bbox_data()
            dx0, dyt = start[0]-bx0, by1-start[1]          # text anchor offset from the box edges
            wb, hb = bx1-bx0, by1-by0
            ax_, ay_ = idx[co['at'][0]], co['at'][1]
            best = None
            H, Lw = df.high.to_numpy(), df.low.to_numpy()
            lines = np.vstack([df[c_].to_numpy() for c_ in ['s20', 's50', 's200', 'av']])
            def clear(xs, xe, b0, b1, mx=2, my=0.0):   # fast box_problems() for the search, with air mx bars / my price
                if xs < -1 or xe > n+3 or b0 < y0 or b1 > y1: return False
                xs, xe, b0, b1 = xs-mx, xe+mx, b0-my, b1+my
                a_, z_ = max(int(np.floor(xs)), 0), min(int(np.ceil(xe)), n-1)+1
                if ((H[a_:z_] >= b0) & (Lw[a_:z_] <= b1)).any(): return False
                seg = lines[:, a_:z_]
                if ((seg >= b0) & (seg <= b1)).any(): return False
                for l in lv:
                    if l['lo'] <= b1 and l['hi'] >= b0 or b0 <= l['price'] <= b1: return False
                if b0 <= cfg['trigger'] <= b1 and xe >= ti: return False
                return True
            for xs in np.arange(0, n-wb, 1.0):
                for ytop in np.linspace(y1-(y1-y0)*0.005, y0+hb+(y1-y0)*0.005, 100):
                    if not clear(xs, xs+wb, ytop-hb, ytop, 2, (y1-y0)*0.012): continue
                    if arrow_hits(xs, xs+wb, ytop-hb, ytop, ax_, ay_, df, n, (xs+dx0, ytop-dyt)): continue
                    cx, cy_ = (xs+wb/2-ax_)/n, (ytop-hb/2-ay_)/(y1-y0)
                    d2 = cx*cx+cy_*cy_
                    if best is None or d2 < best[0]: best = (d2, xs, ytop)
            if best is None:
                errors.append('callout: no clear spot on the chart for the box; shorten its lines or place it by hand')
            else:
                ann.set_position((best[1]+dx0, best[2]-dyt)); fig.canvas.draw()
        bx0, bx1, by0, by1 = bbox_data()
        probs = box_problems(bx0, bx1, by0, by1, df, lv, cfg, ti, n, y0, y1)
        hits = arrow_hits(bx0, bx1, by0, by1, idx[co['at'][0]], co['at'][1], df, n, tuple(ann.xyann))
        if hits:
            probs.append('arrow crosses candles ' + ', '.join(hits[:4]))
        if probs:
            errors.append('callout box would cover: ' + ', '.join(probs[:12]) + ' (move "box" or set it to "auto")')
        print('   callout box x %.1f-%.1f y %.1f-%.1f' % (bx0, bx1, by0, by1), 'clear' if not probs else 'OVERLAPS', file=sys.stderr)
    # nothing in the bottom panel may be cut off or run into the brand line (Dec 20 audit: clipped ATR rows)
    fig.canvas.draw(); rr = fig.canvas.get_renderer(); H_ = fig.bbox.height
    bb_b = brand.get_window_extent(rr)
    for t_ in lev_rows:
        bb = t_.get_window_extent(rr)
        if bb.y0 < 0.006*H_ or (bb.x1 > bb_b.x0 and bb.y0 < bb_b.y1):
            errors.append(f"bottom panel text cut off or touching the brand line: {t_.get_text()[:40]!r}")
    return fig, sc, npass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--symbol', required=True)
    ap.add_argument('--tf', required=True, choices=['daily', 'weekly'])
    ap.add_argument('--data', required=True, help='bars for this timeframe (Twelve Data time_series JSON or CSV)')
    ap.add_argument('--weekly-data', help='weekly bars, used by the weekly-S/R confluence on a daily chart (else built from daily)')
    ap.add_argument('--daily-data', help='daily bars for a weekly chart: its AVWAP (and, with vp_daily, its volume profile) come from them')
    ap.add_argument('--spec', required=True, help='levels, reasons, markers, callout and footer text (JSON)')
    ap.add_argument('--out', required=True, help='PNG path (7680x4320)')
    ap.add_argument('--asof', help='close date printed in the footer (YYYY-MM-DD); weekly bars are labelled by week start')
    ap.add_argument('--strict-arrow', action='store_true', help='the arrow may cross no candle but its target (watchlist)')
    ap.add_argument('--force', action='store_true', help='write the PNG even if a check fails (for looking only)')
    a = ap.parse_args()
    global ARROW_NEAR
    if a.strict_arrow: ARROW_NEAR = 0

    cfg = json.load(open(a.spec))
    tf = 'Daily' if a.tf == 'daily' else 'Weekly'
    errors, warnings = [], []
    if cfg.get('sym') != a.symbol.upper(): errors.append(f"spec is for {cfg.get('sym')}, not {a.symbol.upper()}")
    if cfg.get('tf') != tf: errors.append(f"spec is for {cfg.get('tf')}, not {tf}")
    full = load_bars(a.data)
    if tf == 'Daily':
        wk = load_bars(a.weekly_data) if a.weekly_data else to_weekly(full)
    else:
        wk = full.copy()
    need = cfg['nbars'] + 200
    if len(full) < cfg['nbars']:
        errors.append(f"only {len(full)} bars in --data; the chart window needs {cfg['nbars']}")
    elif len(full) < need:
        warnings.append(f"{len(full)} bars: the 200-period SMA needs {need} to run the whole window (daily outputsize 600, weekly 420)")
    if pd.Timestamp(cfg['av_anchor']) < full.datetime.iloc[0]:
        errors.append(f"AVWAP anchor {cfg['av_anchor']} is before the first bar")
    daily = full if tf == 'Daily' else (load_bars(a.daily_data) if a.daily_data else None)
    df = full.tail(cfg['nbars']).reset_index(drop=True)
    if not errors: check_spec(cfg, df, errors, warnings)
    if a.asof:
        asof = pd.Timestamp(a.asof)
    elif cfg.get('asof'):
        asof = pd.Timestamp(cfg['asof'])
    elif tf == 'Daily':
        asof = full.datetime.iloc[-1]
    else:
        asof = min(full.datetime.iloc[-1] + pd.Timedelta(days=4), pd.Timestamp(_dt.date.today()))
        warnings.append(f'no --asof for the weekly chart: footer says {asof.date()}; pass the real last close date')
    fig = None
    if not (errors and not a.force) or a.force:
        try:
            fig, sc, npass = render(cfg, full.copy(), wk, a.out, asof, errors, daily)
        except KeyError as e:
            errors.append(f'spec is missing field {e}')
    for w_ in warnings: print('WARNING:', w_, file=sys.stderr)
    for e in errors: print('CHECK FAILED:', e, file=sys.stderr)
    if fig is not None and (not errors or a.force):
        fig.savefig(a.out, dpi=480, facecolor=BG)
        print(f"wrote {a.out}  ({npass}/16 passing: {', '.join(n_ for n_, p in sc if p)})")
    if fig is not None: plt.close(fig)
    sys.exit(2 if errors else 0)


if __name__ == '__main__':
    main()
