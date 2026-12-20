#!/usr/bin/env python3
"""Members' Top 10: scan the universe on daily and weekly bars, pick the 10 strongest setups,
write a draw_chart.py spec for each (levels with true reasons, touch markers, callout), draw them
in 8K and write top10.json for publish_top10.py.

Usage (from the clone root; bars, work and output folders must be OUTSIDE the clone):
  python3 -I tools/top10/top10.py build --bars BARS --asof 2026-12-03 --work WORK [--volumes VOL.json] [--n 10]

BARS holds one Twelve Data daily CSV per symbol (';' separated, newest first), named <SYMBOL>.csv,
from get_time_series interval=1day outputsize=2200 (about 8.7 years, enough to build 420 weekly bars).
The last bar must be the --asof close. Symbols whose last bar is not --asof are skipped and listed.

--volumes is an optional JSON {"SYMBOL": volume} that replaces the last bar's volume (Twelve Data's
newest-day volume is sometimes wrong; check the shortlist against Alpha Vantage GLOBAL_QUOTE "06. volume").

WORK gets:
  scan.json            every symbol's best daily and weekly setup and its n/16 score
  data/<SYM>_1day.csv  the exact bars each chart is drawn from (last 600 days)
  data/<SYM>_1week.csv completed weeks only (last 420), Monday-labelled like Twelve Data's 1week bars
  specs/<SYM>_<tf>.json
  out/<rank>-<sym>-<tf>.png  the 8K charts (drawn with tools/draw/draw_chart.py, every check must pass)
  out/top10.json       the list for publish_top10.py
  suspects.txt         symbols whose last-bar volume looks wrong (ratio test), to check before trusting

How the ten are picked: every symbol's best daily setup and best weekly setup are scored with the same
16 confluences the chart prints (draw_chart.score), so the score on each chart is the score it was
ranked by. Ranked by score, then stage (triggered, testing, forming), then weekly before daily.
One entry per symbol (its stronger timeframe). Weekly setups use completed weeks only, so between
Fridays the weekly picks don't move; they change after the week's last close.
Bullish entries show 3 resistance levels above and 1 support below; bearish ones 3 supports below
and 1 resistance above. Every level's reason is built from the bars: the swings it comes from and
every bar that tested it (the same marker rule draw_chart.py enforces).
"""
import argparse, json, math, os, re, subprocess, sys, datetime as dt
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'draw'))
import draw_chart as dc  # noqa: E402

DRAW = os.path.join(HERE, '..', 'draw', 'draw_chart.py')
NB = {'Daily': 313, 'Weekly': 157}           # chart window: daily ~15 months, weekly 3 years
KF = {'Daily': 5, 'Weekly': 3}               # fractal half-width for swing points
REASON_LINES = 3                             # draw_chart allows 4; 3 always fits the level box
STAGE_RANK = {'triggered': 0, 'testing': 1, 'forming': 2}
# Dec 19 2026 rules (Kaushik, "Yes, make those changes" / "I want to make the best charts"):
STAGE_SHOW = {'triggered': 'triggered', 'testing': 'testing', 'forming': 'pending'}   # what the chart says
VP_BARS = {'Daily': 252, 'Weekly': 504}      # volume profile / POC: 1 year on daily charts, 2 years on weekly (daily bars)
RECENT = {'Daily': 63, 'Weekly': 26}         # bars that count as recent for levels (about 3 and 6 months)
PER = {'Daily': 'daily', 'Weekly': 'weekly'}
NAMES = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'names.json'))) \
    if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'names.json')) else {}
# NYSE full-day holidays that fall on a weekday (used only to tell the week's last trading day)
HOLIDAYS = {'2026-12-25', '2027-01-01', '2027-01-18', '2027-02-15', '2027-03-26', '2027-05-31', '2027-06-18',
            '2027-07-05', '2027-09-06', '2027-11-25', '2027-12-24', '2028-01-17', '2028-02-21', '2028-04-14',
            '2028-05-29', '2028-06-19', '2028-07-04', '2028-09-04', '2028-11-23', '2028-12-25'}


# ------------------------------------------------------------------ helpers
def trading_day(d):
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def week_done(asof):
    """True when asof is the last trading day of its week."""
    d = asof + dt.timedelta(days=1)
    while d.weekday() < 5:
        if trading_day(d):
            return False
        d += dt.timedelta(days=1)
    return True


def ds(ts, tf, year_now):
    d = pd.Timestamp(ts)
    s = d.strftime('%b ') + str(d.day)
    if d.year != year_now:
        s += f', {d.year}'
    return ('week of ' + s) if tf == 'Weekly' else s


def money(p):
    return f'${p:,.2f}'


def short_money(p):
    return f'{p:,.2f}'   # Dec 20 (audit): cents at every price, so text and zones agree above $1,000 too


def load_daily(path, volumes=None, sym=None):
    df = dc.load_bars(path)
    # Twelve Data pads some histories with flat zero-volume bars (before a listing, or
    # during a trading halt: FIGR before Sep 2025, NBIS in Aug-Oct 2024). They are not trades.
    df = df[df.volume > 0].reset_index(drop=True)
    # A gap of more than 30 days means older bars belong to something else (FIGR's
    # history carries a 2015 security of the same ticker): keep only the bars after it.
    gaps = df.datetime.diff() > pd.Timedelta(days=30)
    if gaps.any():
        df = df.iloc[int(gaps[gaps].index[-1]):].reset_index(drop=True)
    if volumes and sym in volumes:
        df.loc[df.index[-1], 'volume'] = int(volumes[sym])
    return df


def weekly_from_daily(daily, include_last_week):
    w = dc.to_weekly(daily)
    last_daily = daily.datetime.iloc[-1]
    # dc.to_weekly labels each week by its Monday; the last row is the current (maybe partial) week
    if not include_last_week and len(w) and w.datetime.iloc[-1] + pd.Timedelta(days=7) > last_daily:
        w = w.iloc[:-1]
    w = w[w.volume > 0].reset_index(drop=True)
    return w


def write_csv(df, path):
    d = df.sort_values('datetime', ascending=False)
    vw = 'vwap' in d.columns
    with open(path, 'w') as f:
        f.write('datetime;open;high;low;close;volume' + (';vwap' if vw else '') + '\n')
        for r in d.itertuples():
            f.write(f'{r.datetime.strftime("%Y-%m-%d")};{r.open:.5f};{r.high:.5f};{r.low:.5f};{r.close:.5f};{int(r.volume)}'
                    + ((';' + ('' if pd.isna(r.vwap) else f'{r.vwap:.4f}')) if vw else '') + '\n')


def add_vwap(df, path):
    """Each session's own VWAP (Massive daily bars, "vw"), from a CSV date,vw. The AVWAP uses it where present."""
    if not path or not os.path.exists(path): return df
    v = pd.read_csv(path); v['datetime'] = pd.to_datetime(v['date'])
    df = df.drop(columns=['vwap'], errors='ignore').merge(v[['datetime', 'vw']].rename(columns={'vw': 'vwap'}), on='datetime', how='left')
    return df


def vol_ratio(df):
    v = df.volume.to_numpy()
    med = np.median(v[-21:-1])
    return v[-1] / med if med else float('inf')


# ------------------------------------------------------------------ analysis on one timeframe
class TF:
    def __init__(self, full, wk, tf, nb=None, daily=None):
        self.full = full.reset_index(drop=True)
        # daily bars behind both charts' AVWAP and the weekly volume profile (Dec 19: "the same daily data on both charts")
        self.daily = self.full if tf == 'Daily' else (daily.reset_index(drop=True) if daily is not None else None)
        self.tf = tf
        self.wk = wk
        self.nb = min(nb or NB[tf], len(full))
        self._vp = None; self._htf = {}
        f = self.full
        for p in (20, 50, 200):
            f[f's{p}'] = f.close.rolling(p).mean().round(6) + 1e-9   # Dec 20: x.xx5 prints half-up
        self.df = f.tail(self.nb).reset_index(drop=True)      # the chart window, as draw_chart sees it
        self.off = len(f) - self.nb                            # index of window bar 0 in full
        self.c = f.close.iloc[-1]
        self.atr = dc.atr(f).iloc[-1]
        self.k = KF[tf]
        self.year = f.datetime.iloc[-1].year
        hi, lo = dc.swings(self.df, self.k)
        self.sh, self.sl = hi, lo                              # window indexes of swing highs / lows

    def d(self, i):  # window index -> date text
        return ds(self.df.datetime[i], self.tf, self.year)

    def pivots(self):
        """The 52-week high and low on daily bars (weekly bars if no daily data): [(date, 'high'|'low'), ...], newest first."""
        d = self.daily if self.daily is not None else self.df
        w = d.tail(252 if self.daily is not None else 52)
        out = [(d.datetime[int(w.high.idxmax())], 'high'), (d.datetime[int(w.low.idxmin())], 'low')]
        return sorted(out, key=lambda x: x[0], reverse=True)

    def avwap_anchor(self, bias=None):
        """The one plotted AVWAP (Wiseman one-line rule): anchored at the latest major pivot, the 52-week high or low,
        whichever came last, on daily bars. Dec 19 2026: NVDA anchors at the Dec 16 low ($132.76 on both charts);
        the other pivot's AVWAP (the Oct 6 high) is quoted as a reference only (avwap_ref)."""
        return self.pivots()[0]

    def avwap_ref(self):
        return self.pivots()[1]

    def av(self, anchor):
        """AVWAP series on this timeframe's full bars, from daily data when there is some."""
        return dc.avwap_on(self.full, None if self.tf == 'Daily' else self.daily, anchor)

    def av_value(self, anchor):
        d = self.daily if self.daily is not None else self.full
        return float(dc.avwap(d, anchor).iloc[-1])

    def confirm_level(self, j, b):
        """The close a turn at bar j must clear to count (Dec 19 rule: pending until the real trigger closes). For a
        rebound (b=1) it is the closing high of the last bounce before bar j: the latest close above bar j's close that
        closed higher than the bars either side. Mirror image for a drop. Looks back up to 12 bars."""
        df = self.df; cj = df.close[j]
        for i in range(j-1, max(0, j-13), -1):
            x = df.close[i]
            if (x - cj)*b > 0 and (x - df.close[i-1])*b >= 0 and (x - df.close[i+1])*b >= 0:
                return float(x), i
        w = df.close[max(0, j-12):j]
        w = w[(w - cj)*b > 0]
        if len(w):
            i = int(w.idxmin() if b > 0 else w.idxmax())
            return float(df.close[i]), i
        return None, None

    def gaps(self):
        """Unfilled gaps in the window: (bottom, top) of each."""
        if hasattr(self, '_gaps'): return self._gaps
        H, Lw = self.df.high.to_numpy(), self.df.low.to_numpy(); n = len(H); out = []
        minlow_after = np.append(np.minimum.accumulate(Lw[::-1])[::-1][1:], np.inf)
        maxhigh_after = np.append(np.maximum.accumulate(H[::-1])[::-1][1:], -np.inf)
        for i in range(1, n):
            if Lw[i] > H[i-1] and minlow_after[i] > H[i-1]: out.append((H[i-1], Lw[i]))   # gap up still open
            if H[i] < Lw[i-1] and maxhigh_after[i] < Lw[i-1]: out.append((H[i], Lw[i-1]))  # gap down still open
        self._gaps = out
        return out

    def gap_near(self, L):
        return any(abs((g0+g1)/2 - L)/L <= 0.02 for g0, g1 in self.gaps())

    def retest(self, L, b):
        df = self.df.tail(15).reset_index(drop=True)
        broke = None
        for i in range(len(df)):
            if (df.close[i]-L)*b > 0 and (i == 0 or (df.close[i-1]-L)*b <= 0):
                broke = i
        if broke is None: return False
        for j in range(broke+1, len(df)):
            edge = df.low[j] if b > 0 else df.high[j]
            if abs(edge-L)/L <= 0.006 and (df.close[j]-L)*b > 0:
                return True
        return False

    def htf(self, b):
        if b not in self._htf: self._htf[b] = bool(self._htf_calc(b))
        return self._htf[b]

    def _htf_calc(self, b):
        if self.tf == 'Daily':
            w = self.wk.close
            s20 = w.rolling(20).mean().round(6) + 1e-9
            if len(w) < 25 or np.isnan(s20.iloc[-1]): return False
            return np.sign(w.iloc[-1]-s20.iloc[-1]) == b and np.sign(s20.iloc[-1]-s20.iloc[-5]) == b
        m = self.full.set_index('datetime').close.resample('ME').last().dropna()
        s10 = m.rolling(10).mean()
        if len(m) < 14 or np.isnan(s10.iloc[-1]): return False
        return np.sign(m.iloc[-1]-s10.iloc[-1]) == b and np.sign(s10.iloc[-1]-s10.iloc[-3]) == b

    def score(self, bias, trigger, event_i=None):
        anchor, _ = self.avwap_anchor(bias)
        av = self.av_value(anchor)
        if self._vp is None:
            src, nb = (self.daily, VP_BARS[self.tf]) if self.daily is not None else (self.full, VP_BARS[self.tf] // (5 if self.tf == 'Weekly' else 1))
            self._vp = dc.vprofile(src.tail(nb), 60)
        bins, v, poc, val, vah = self._vp
        sma = {p: self.full[f's{p}'].iloc[-1] for p in (20, 50, 200) if not np.isnan(self.full[f's{p}'].iloc[-1])}
        b = 1 if bias == 'BULLISH' else -1
        cfg = {'bias': bias, 'trigger': trigger, 'tf': self.tf, 'nbars': self.nb,
               'event_age': None if event_i is None else len(self.df) - 1 - int(event_i),
               'ft_event': None if event_i is None else self.df.datetime[int(event_i)].strftime('%Y-%m-%d'),
               'gap_near': self.gap_near(trigger), 'retest': self.retest(trigger, b), 'htf_ok': bool(self.htf(b))}
        res = dc.score(self.full.copy(), self.wk, cfg, sma, av, bins, v)
        return sum(p for _, p in res), [n for n, p in res if p], cfg

    # ------------------------------------------------ setups
    def setups(self):
        df, c, a, n = self.df, self.c, self.atr, len(self.df)
        out = []
        last = n - 1
        # 1. range breakout / breakdown: close beyond the prior 20-bar range within the last 5 bars
        R = 20
        for j in range(max(R+1, n-5), n):
            box = df.iloc[j-R:j]
            H, Lw = box.high.max(), box.low.min()
            # Dec 20 (audit): date the break to the FIRST close outside the range; a bar that only extends a
            # breakout begun the bar before is not a new breakout
            pb = df.iloc[j-1-R:j-1]
            if df.close[j] > H and df.close[j-1] <= H and c > H and df.close[j-1] <= pb.high.max():
                hi_i = int(box.high.idxmax())
                out.append(dict(bias='BULLISH', stage='triggered', trigger=H, kind='breakout', ref=[hi_i], brk=j,
                                pattern=f'{R}-{"day" if self.tf == "Daily" else "week"} range breakout',
                                inval=df.low[j], inval_txt=f'Close below {money(df.low[j])} (breakout {"day" if self.tf == "Daily" else "week"} low)',
                                target=H + (H-Lw), why=f'{self.d(j)} closed {short_money(df.close[j])}, above the {R}-bar high {short_money(H)} ({self.d(hi_i)}); range {short_money(Lw)}-{short_money(H)}.'))
            if df.close[j] < Lw and df.close[j-1] >= Lw and c < Lw and df.close[j-1] >= pb.low.min():
                lo_i = int(box.low.idxmin())
                out.append(dict(bias='BEARISH', stage='triggered', trigger=Lw, kind='breakdown', ref=[lo_i], brk=j,
                                pattern=f'{R}-{"day" if self.tf == "Daily" else "week"} range breakdown',
                                inval=df.high[j], inval_txt=f'Close above {money(df.high[j])} (breakdown {"day" if self.tf == "Daily" else "week"} high)',
                                target=Lw - (H-Lw), why=f'{self.d(j)} closed {short_money(df.close[j])}, below the {R}-bar low {short_money(Lw)} ({self.d(lo_i)}); range {short_money(Lw)}-{short_money(H)}.'))
        # 2. double bottom / double top
        tol = 0.02 if self.tf == 'Daily' else 0.035
        gmin, gmax = (8, 70) if self.tf == 'Daily' else (4, 45)
        for lows, bias in ((self.sl, 'BULLISH'), (self.sh, 'BEARISH')):
            pts = [i for i in lows if i >= n-90]
            for x in range(len(pts)):
                for y in range(x+1, len(pts)):
                    i1, i2 = pts[x], pts[y]
                    if not gmin <= i2-i1 <= gmax or i2 < n-40: continue
                    if bias == 'BULLISH':
                        p1, p2 = df.low[i1], df.low[i2]
                        if abs(p1-p2)/min(p1, p2) > tol: continue
                        mid = df.iloc[i1:i2+1]; N = mid.high.max(); ni = int(mid.high.idxmax())
                        base = min(p1, p2)
                        if (df.low[i1:i2+1] < base*(1-0.002)).any(): continue
                        if N < base + 2*a: continue
                        after = df.iloc[i2+1:]
                        if (after.low < base).any(): continue
                        crossed = [j for j in range(i2+1, n) if df.close[j] > N]
                        if crossed:
                            j = crossed[0]
                            if c <= N - 0.5*a: continue
                            stage = 'triggered'; inval = df.low[j]; it = f'Close below {money(df.low[j])} ({self.d(j)} low)'
                            trig_txt = f'Triggered: {self.d(j)} close {money(df.close[j])} above {money(N)}'
                        else:
                            stage = 'forming'; inval = base; it = f'Close below {money(base)} (the lower low)'; j = None
                            trig_txt = f'Close above {money(N)} (the peak between the lows)'
                        out.append(dict(bias=bias, stage=stage, trigger=N, kind='double', ref=[i1, i2, ni], brk=j,
                                        pattern='Double bottom', inval=inval, inval_txt=it, target=N + (N-base), trig_txt=trig_txt,
                                        why=f'Two lows {self.d(i1)} ({short_money(p1)}) and {self.d(i2)} ({short_money(p2)}), {abs(p1-p2)/min(p1,p2)*100:.1f}% apart, with a {short_money(N)} peak between ({self.d(ni)}).'))
                    else:
                        p1, p2 = df.high[i1], df.high[i2]
                        if abs(p1-p2)/min(p1, p2) > tol: continue
                        mid = df.iloc[i1:i2+1]; N = mid.low.min(); ni = int(mid.low.idxmin())
                        top = max(p1, p2)
                        if (df.high[i1:i2+1] > top*(1+0.002)).any(): continue
                        if N > top - 2*a: continue
                        after = df.iloc[i2+1:]
                        if (after.high > top).any(): continue
                        crossed = [j for j in range(i2+1, n) if df.close[j] < N]
                        if crossed:
                            j = crossed[0]
                            if c >= N + 0.5*a: continue
                            stage = 'triggered'; inval = df.high[j]; it = f'Close above {money(df.high[j])} ({self.d(j)} high)'
                            trig_txt = f'Triggered: {self.d(j)} close {money(df.close[j])} below {money(N)}'
                        else:
                            stage = 'forming'; inval = top; it = f'Close above {money(top)} (the higher high)'; j = None
                            trig_txt = f'Close below {money(N)} (the low between the highs)'
                        out.append(dict(bias=bias, stage=stage, trigger=N, kind='double', ref=[i1, i2, ni], brk=j,
                                        pattern='Double top', inval=inval, inval_txt=it, target=N - (top-N), trig_txt=trig_txt,
                                        why=f'Two highs {self.d(i1)} ({short_money(p1)}) and {self.d(i2)} ({short_money(p2)}), {abs(p1-p2)/min(p1,p2)*100:.1f}% apart, with a {short_money(N)} low between ({self.d(ni)}).'))
        # 3. 200-period SMA reclaim / loss within the last 5 bars, after 15+ of the 20 bars before on the other side
        s = self.full.s200.tail(n).reset_index(drop=True)
        for j in range(max(21, n-5), n):
            if np.isnan(s[j]) or np.isnan(s[j-20]): continue
            prev = df.close[j-20:j] < s[j-20:j]
            lab = '200-day SMA' if self.tf == 'Daily' else '200-week SMA'
            if df.close[j] > s[j] and df.close[j-1] <= s[j-1] and prev.sum() >= 15 and c > s.iloc[-1]:
                out.append(dict(bias='BULLISH', stage='triggered', trigger=float(s.iloc[-1]), kind='ma', ref=[], brk=j, cnt=int(prev.sum()),
                                pattern=f'Reclaimed the {lab}', inval=df.low[j], inval_txt=f'Close below {money(df.low[j])} ({self.d(j)} low)', target=None,
                                trig_txt=f'Triggered: {self.d(j)} close {money(df.close[j])} above the {lab} ({money(s[j])} then, {money(s.iloc[-1])} now)',
                                why=f'{self.d(j)} closed {short_money(df.close[j])}, back above the {lab} ({short_money(s[j])}); {int(prev.sum())} of the previous 20 {"days" if self.tf == "Daily" else "weeks"} had closed below it.'))
            if df.close[j] < s[j] and df.close[j-1] >= s[j-1] and (~prev).sum() >= 15 and c < s.iloc[-1]:
                out.append(dict(bias='BEARISH', stage='triggered', trigger=float(s.iloc[-1]), kind='ma', ref=[], brk=j, cnt=int((~prev).sum()),
                                pattern=f'Lost the {lab}', inval=df.high[j], inval_txt=f'Close above {money(df.high[j])} ({self.d(j)} high)', target=None,
                                trig_txt=f'Triggered: {self.d(j)} close {money(df.close[j])} below the {lab} ({money(s[j])} then, {money(s.iloc[-1])} now)',
                                why=f'{self.d(j)} closed {short_money(df.close[j])}, below the {lab} ({short_money(s[j])}); {int((~prev).sum())} of the previous 20 {"days" if self.tf == "Daily" else "weeks"} had closed above it.'))
        # 4. support / resistance test: the last bar tested a level made of 2+ swing points and closed back on its side
        for kind, pts, bias in (('S', self.sl, 'BULLISH'), ('R', self.sh, 'BEARISH')):
            prices = [(i, df.low[i] if kind == 'S' else df.high[i]) for i in pts if i < n-3]
            for i0, p0 in prices[::-1]:
                grp = [(i, p) for i, p in prices if abs(p-p0) <= max(0.004*p0, 0.25*a)]
                if len(grp) < 2: continue
                lo_, hi_ = min(p for _, p in grp), max(p for _, p in grp)
                L = float(np.median([p for _, p in grp]))
                if kind == 'S':
                    ok = df.low[last] <= hi_*1.002 and df.low[last] >= lo_ - 0.3*a and c > hi_ and df.close[last] > df.open[last]
                else:
                    ok = df.high[last] >= lo_*0.998 and df.high[last] <= hi_ + 0.3*a and c < lo_ and df.close[last] < df.open[last]
                if not ok: continue
                dates = '; '.join(self.d(i) for i, _ in grp[-3:])
                ex = df.low[last] if kind == 'S' else df.high[last]
                zone = f"{short_money(lo_)}-{short_money(hi_)} {'support' if kind == 'S' else 'resistance'} ({len(grp)} swings: {dates})"
                if lo_ <= ex <= hi_:
                    touch = 'in'; how = f"{'dipped to' if kind == 'S' else 'rose to'} {short_money(ex)} into the {zone}"
                elif (kind == 'S' and ex > hi_) or (kind == 'R' and ex < lo_):
                    touch = 'near'; how = (f"came near the {zone}: its {'low' if kind == 'S' else 'high'} of {short_money(ex)} stayed "
                                           f"{short_money(abs(ex - (hi_ if kind == 'S' else lo_)))} {'above' if kind == 'S' else 'below'} it")
                else:
                    touch = 'swept'; how = (f"swept {'below' if kind == 'S' else 'above'} the {zone} to {short_money(ex)} and recovered")
                out.append(dict(bias=bias, stage='testing', trigger=L, kind='test', ref=[i for i, _ in grp], brk=last, touch=touch,
                                pattern='Support test' if kind == 'S' else 'Resistance test', target=None,
                                inval=lo_ - 0.25*a if kind == 'S' else hi_ + 0.25*a,
                                inval_txt=(f'Close below {money(lo_ - 0.25*a)} (support minus a quarter ATR)' if kind == 'S'
                                           else f'Close above {money(hi_ + 0.25*a)} (resistance plus a quarter ATR)'),
                                why=f'{self.d(last)} {how} and closed {"up" if kind == "S" else "down"} at {short_money(c)}.'))
                break
        # 5. 20-period SMA reclaim / loss in the last 3 bars, after 8+ of the 10 bars before on the other side
        #    (Dec 19, Kaushik: "Why are you not calling the change in patterns?": NVDA closed back over its 20-day)
        s20 = self.full.s20.tail(n).reset_index(drop=True)
        lab20 = '20-day SMA' if self.tf == 'Daily' else '20-week SMA'
        s50 = self.full.s50.iloc[-1]
        def ctx50(above):   # the bigger trend, so a short-term turn is never read on its own
            if np.isnan(s50) or (c > s50) != above: return ''
            return f' It is still {"above" if above else "under"} the 50-{"day" if self.tf == "Daily" else "week"} SMA ({short_money(s50)}).'
        for j in range(max(11, n-3), n):
            if np.isnan(s20[j]) or np.isnan(s20[j-10]): continue
            prev = df.close[j-10:j] < s20[j-10:j]
            if df.close[j] > s20[j] and df.close[j-1] <= s20[j-1] and prev.sum() >= 8 and c > s20.iloc[-1]:
                trig, ti, k = self._confirm(j, 1, float(s20.iloc[-1])); early = (float(s20[j]), f"{lab20.replace(' SMA', '')} reclaim", j, 'sma20')
                out.append(dict(bias='BULLISH', stage='triggered' if k is not None else 'forming', trigger=trig, trig_i=ti, early=early, inval_i=j, kind='ma20', ref=[], brk=k, evt=j, cnt=int(prev.sum()),
                                pattern=f'Reclaimed the {lab20}', inval=df.low[j], inval_txt=f'Close below {money(df.low[j])} ({self.d(j)} low)', target=None,
                                trig_txt=self._trig_txt(trig, ti, k, 1, f'Triggered: {self.d(j)} close {money(df.close[j])} above the {lab20} ({money(s20[j])})'),
                                why=f'{self.d(j)} closed {short_money(df.close[j])}, back above the {lab20} ({short_money(s20[j])}); {int(prev.sum())} of the previous 10 {"days" if self.tf == "Daily" else "weeks"} had closed below it.' + ctx50(False)))
            if df.close[j] < s20[j] and df.close[j-1] >= s20[j-1] and (~prev).sum() >= 8 and c < s20.iloc[-1]:
                trig, ti, k = self._confirm(j, -1, float(s20.iloc[-1])); early = (float(s20[j]), f"{lab20.replace(' SMA', '')} loss", j, 'sma20')
                out.append(dict(bias='BEARISH', stage='triggered' if k is not None else 'forming', trigger=trig, trig_i=ti, early=early, inval_i=j, kind='ma20', ref=[], brk=k, evt=j, cnt=int((~prev).sum()),
                                pattern=f'Lost the {lab20}', inval=df.high[j], inval_txt=f'Close above {money(df.high[j])} ({self.d(j)} high)', target=None,
                                trig_txt=self._trig_txt(trig, ti, k, -1, f'Triggered: {self.d(j)} close {money(df.close[j])} below the {lab20} ({money(s20[j])})'),
                                why=f'{self.d(j)} closed {short_money(df.close[j])}, below the {lab20} ({short_money(s20[j])}); {int((~prev).sum())} of the previous 10 {"days" if self.tf == "Daily" else "weeks"} had closed above it.' + ctx50(True)))
        # 6. sweep and rebound / sweep and reject (a failed breakdown or breakout) in the last 3 bars: the bar ran
        #    past the lowest low (highest high) of the 3 bars before it and closed back inside, in the strong half of
        #    its range. Triggered once a close clears the high (low) of the bar before the sweep.
        for j in range(max(4, n-3), n):
            prior = df.iloc[j-3:j]
            rng = df.high[j] - df.low[j]
            if rng <= 0: continue
            lowp, hip = prior.low.min(), prior.high.max()
            li, hi_i = int(prior.low.idxmin()), int(prior.high.idxmax())
            if df.low[j] < lowp and df.close[j] > lowp and (df.close[j] - df.low[j]) >= 0.5*rng and c > lowp and df.low[j:].min() >= df.low[j]:
                trig, ti, k = self._confirm(j, 1, float(df.high[j-1]))
                early = (float(df.high[j-1]), 'early rebound trigger', j-1, 'high') if (df.close[j:] > df.high[j-1]).any() else None
                out.append(dict(bias='BULLISH', stage='triggered' if k is not None else 'forming', trigger=trig, trig_i=ti, early=early, inval_i=j, kind='sweep', ref=[li, j], brk=k, sweep=j,
                                pattern='Sweep and rebound', inval=df.low[j], inval_txt=f'Close below {money(df.low[j])} (sweep low)', target=None,
                                trig_txt=self._trig_txt(trig, ti, k, 1),
                                why=f'{self.d(j)} swept the {self.d(li)} low ({short_money(lowp)}), dipping to {short_money(df.low[j])}, and closed back above it at {short_money(df.close[j])}.'))
            if df.high[j] > hip and df.close[j] < hip and (df.high[j] - df.close[j]) >= 0.5*rng and c < hip and df.high[j:].max() <= df.high[j]:
                trig, ti, k = self._confirm(j, -1, float(df.low[j-1]))
                early = (float(df.low[j-1]), 'early breakdown trigger', j-1, 'low') if (df.close[j:] < df.low[j-1]).any() else None
                out.append(dict(bias='BEARISH', stage='triggered' if k is not None else 'forming', trigger=trig, trig_i=ti, early=early, inval_i=j, kind='sweep', ref=[hi_i, j], brk=k, sweep=j,
                                pattern='Sweep and reject', inval=df.high[j], inval_txt=f'Close above {money(df.high[j])} (sweep high)', target=None,
                                trig_txt=self._trig_txt(trig, ti, k, -1),
                                why=f'{self.d(j)} swept the {self.d(hi_i)} high ({short_money(hip)}), running to {short_money(df.high[j])}, and closed back under it at {short_money(df.close[j])}.'))
        return out

    def _confirm(self, j, b, fallback):
        """(trigger, index of the bar it comes from or None, index of the first close through it or None)."""
        trig, ti = self.confirm_level(j, b)
        if trig is None: trig = fallback
        done = [k for k in range(j, len(self.df)) if (self.df.close[k] - trig)*b > 0]
        return float(trig), ti, (done[0] if done else None)

    def _trig_txt(self, trig, ti, k, b, plain=None):
        if ti is None and plain and k is not None: return plain
        src = f" ({self.d(ti)} close)" if ti is not None else ''
        if k is not None:
            return f"Triggered: {self.d(k)} close {'above' if b > 0 else 'below'} {money(trig)}{src}"
        return f"{PER[self.tf].capitalize()} close {'above' if b > 0 else 'below'} {money(trig)}{src}"

    def event(self, s):
        """Window index of the bar that made the setup what it is now: the trigger, the sweep or test, or the last swing."""
        if s.get('brk') is not None: return s['brk']
        if s.get('sweep') is not None: return s['sweep']
        if s.get('evt') is not None: return s['evt']
        return max(s['ref']) if s['ref'] else len(self.df) - 1

    def status(self, s):
        """Where an earlier setup stands at today's close, in a few words: holding, tested, failing, target reached, void."""
        df, c, a = self.df, self.c, self.atr
        b = 1 if s['bias'] == 'BULLISH' else -1
        e = self.event(s)
        after = df.iloc[e:]
        if s['stage'] != 'triggered':
            if (c - s['inval']) * b < 0: return 'void, price went through its invalidation'
            return 'still pending, not triggered'
        tgt = s.get('target')
        if tgt is not None and ((after.high.max() >= tgt) if b > 0 else (after.low.min() <= tgt)):
            ti = int((after.high >= tgt).idxmax() if b > 0 else (after.low <= tgt).idxmax())
            back = (c - tgt) * b < 0
            return f'target {money(tgt)} reached {self.d(ti)}' + ('; price has pulled back since' if back and b > 0 else
                                                                   '; price has bounced since' if back else '')
        if (c - s['inval']) * b < 0: return f'failed: price closed through {money(s["inval"])}'
        if (c - s['trigger']) * b < 0: return f'failing: price is back {"under" if b > 0 else "over"} the {money(s["trigger"])} trigger'
        # Dec 20 (audit): "being tested" only when price is actually back at the trigger
        last = len(df) - 1
        reach = (df.low[last] <= s['trigger'] + 0.25*a) if b > 0 else (df.high[last] >= s['trigger'] - 0.25*a)
        rev = None
        if s.get('kind') in ('breakout', 'breakdown') and s.get('brk') is not None:
            rv = [k for k in range(s['brk']+1, len(df)) if (df.close[k] - s['trigger'])*b < 0]
            rev = rv[0] if rv else None
        tail_ = f' after reversing {self.d(rev)}' if rev is not None else ''   # kept in the short form too
        if abs(c - s['trigger']) <= 0.5*a or reach: return f'being tested{tail_}: price is back near the {money(s["trigger"])} trigger'
        return 'holding' + tail_

    def lifecycle(self, s):
        """Dec 20 (audit): early trigger, confirmation and where it stands now, each with its date.
        Returns dict(early_i, conf_i, tgt_i, back)."""
        df, c = self.df, self.c
        b = 1 if s['bias'] == 'BULLISH' else -1
        out = dict(early_i=None, conf_i=None, tgt_i=None, back=False)
        e = s.get('early')
        if e:
            st = s.get('inval_i', e[2])
            hit = [k for k in range(st, len(df)) if (df.close[k] - e[0])*b > 0]
            out['early_i'] = hit[0] if hit else None
        if s['stage'] == 'triggered' and s.get('brk') is not None:
            k = out['conf_i'] = s['brk']
            tgt = s.get('target')
            if tgt is not None:
                after = df.iloc[k:]
                reach = after.high >= tgt if b > 0 else after.low <= tgt
                if reach.any(): out['tgt_i'] = int(reach.idxmax())
            out['back'] = (c - s['trigger'])*b < 0
        return out

    def best(self, pattern=None, bias=None):
        """The setup to lead with. Dec 19 rule (Kaushik): re-read the pattern from the latest bars every run and lead
        with the NEWEST setup (reclaim, sweep, reversal, breakout ...), never a stale label; the strongest older
        pattern is kept underneath with where it stands now (s['prior'])."""
        all_s = self.setups()
        for s in all_s:
            # Dec 20 (audit): follow-through is measured only from a dated confirmation (the trigger close)
            n16, passed, cfg = self.score(s['bias'], s['trigger'], s['brk'] if s['stage'] == 'triggered' and s.get('brk') is not None else None)
            s.update(score=int(n16), passed=passed, cfg=cfg)
        pick = [s for s in all_s if not pattern or (s['pattern'] == pattern and s['bias'] == bias)]
        if not pick: return None
        lead = max(pick, key=lambda s: (self.event(s), s['score'], -STAGE_RANK[s['stage']], -abs(self.c - s['trigger'])/self.c))
        older = [s for s in all_s if s is not lead and s['pattern'] != lead['pattern'] and self.event(s) < self.event(lead)]
        if older:
            o = max(older, key=lambda s: (s['kind'] in ('double', 'breakout', 'breakdown', 'ma'), s['score'], self.event(s)))
            # Dec 20 (audit): a dated break is the confirmation close, so say so (the reclaim close itself can be a day earlier)
            st_o = self.status(o)
            if o['kind'] in ('breakout', 'breakdown') and o.get('brk') is not None:
                # Dec 20 (audit): a newer break of the same kind that has since reversed is the one to report
                df, n, bo = self.df, len(self.df), 1 if o['kind'] == 'breakout' else -1
                for j in range(n-1, o['brk'], -1):
                    if j < 22: break
                    bx = df.iloc[j-20:j]; L_ = bx.high.max() if bo > 0 else bx.low.min()
                    pb_ = df.iloc[j-21:j-1]; Lp = pb_.high.max() if bo > 0 else pb_.low.min()
                    if (df.close[j] - L_)*bo > 0 and (df.close[j-1] - Lp)*bo <= 0 and (self.c - L_)*bo <= 0:
                        o = dict(o, trigger=L_, brk=j)
                        st_o = f'failed: price closed back {"under" if bo > 0 else "over"} the {money(L_)} trigger'
                        break
            when = ('confirmed ' + self.d(o['brk'])) if o.get('brk') is not None else self.d(self.event(o))
            lead['prior'] = dict(pattern=o['pattern'], bias=o['bias'], when=when, stage=o['stage'], status=st_o, inval=o.get('inval'),
                                 text=f"Earlier: {o['pattern'][0].lower() + o['pattern'][1:]} ({o['bias'].lower()}, {when}): {st_o}.")
        return lead


# ------------------------------------------------------------------ levels with reasons
def marks_for(t, lo, hi, price):
    """Exactly the markers draw_chart.py's check demands for a zone: every swing (2 bars each side) that passes the marker rule."""
    df = t.df; l = {'lo': lo, 'hi': hi, 'price': price}; out = []
    for i in range(len(df)):
        a, b = max(0, i-2), min(len(df), i+3)
        r = df.iloc[i]
        if r.low == df.low[a:b].min() and dc.touch_ok(df, i, l, 'up'): out.append((i, 'up'))
        if r.high == df.high[a:b].max() and dc.touch_ok(df, i, l, 'down'): out.append((i, 'down'))
    return out


def list_dates(t, idx, cap=3):
    idx = sorted(idx)
    s = ', '.join(t.d(i) for i in idx[-cap:])
    return ('latest ' + s) if len(idx) > cap else s


def recent_points(t, side):
    """Recent levels (Dec 19 rule: recent levels first): within the last RECENT bars, the highs (lows) not taken out
    since, the closing highs of bounces (closing lows of drops) no later bar has closed beyond, this bar's own high
    (low), and the 200-period SMA."""
    df, c = t.df, t.c; n = len(df); s0 = max(1, n - RECENT[t.tf])
    pts = []; b = 1 if side == 'R' else -1
    ext = df.high if side == 'R' else df.low
    e_best = None; c_best = c
    for i in range(n-1, s0-1, -1):
        x = ext[i]
        if e_best is None or (x - e_best)*b > 0:
            if (x - c*(1 + 0.004*b))*b > 0:
                pts.append((float(x), i, ('p' if i == n-1 else 'r') + ('high' if b > 0 else 'low')))
            e_best = x
        if i < n-1 and (df.close[i] - c_best)*b > 0:
            turn = (df.close[i] - df.close[i-1])*b >= 0 and (df.close[i] - df.close[i+1])*b >= 0   # a bounce's closing high (drop's closing low)
            if turn and (df.close[i] - c*(1 + 0.004*b))*b > 0:
                pts.append((float(df.close[i]), i, 'rclose'))
            c_best = df.close[i]
    seen = {(p[1], p[2][1:]) for p in pts}
    for i in range(max(2, s0), n-2):
        x = ext[i]; w = ext[i-2:i+3]
        if (x == w.max() if b > 0 else x == w.min()) and (x - c*(1 + 0.004*b))*b > 0 and (i, 'high' if b > 0 else 'low') not in seen:
            pts.append((float(x), i, 'rswing'))
    s200 = t.full.s200.iloc[-1]
    if not np.isnan(s200) and (s200 - c*(1 + 0.004*b))*b > 0:
        pts.append((float(s200), n-1, 'sma200'))
    return pts


def group_points(pts, side, a):
    pts = sorted(pts, key=lambda p: p[0], reverse=(side == 'S'))
    groups = []
    for p in pts:
        tol = max(0.006*p[0], 0.2*a)   # tighter than the old swing zones: recent levels stay distinct
        for g in groups:
            if abs(p[0]-g[0][0]) <= tol:
                g.append(p); break
        else:
            groups.append([p])
    lv = []
    for g in groups:
        prices = [p for p, _, _ in g]
        lo, hi = min(prices), max(prices)
        if hi - lo < 0.0015*hi:
            lo, hi = lo*0.999, hi*1.001
        # the zone's line sits at the point its label names first: an early-trigger level if it has one (Dec 20 audit)
        recent = max(g, key=lambda x: (x[2].startswith('early_'), x[1], x[2] == 'sma200'))
        price = recent[0]
        lv.append(dict(lo=round(lo, 2), hi=round(hi, 2), price=round(min(max(price, lo), hi), 2), src=g))
    return lv


def candidate_levels(t, side, s=None):
    """Zones above (side='R') or below (side='S') the last close. Recent levels come first (nearest first), then the
    older swing zones (nearest first); each zone dict carries recent=True/False. The lead setup's own trigger close
    (s['trig_i']) is always among the recent points, so the level the chart waits on is drawn and explained."""
    c, a = t.c, t.atr
    pts = recent_points(t, side)
    if s and s.get('trig_i') is not None and ((s['trigger'] > c) == (side == 'R')):
        if not any(p[1] == s['trig_i'] and p[2] == 'rclose' for p in pts):
            pts.append((float(s['trigger']), s['trig_i'], 'rclose'))
    b = 1 if side == 'R' else -1
    if s and s.get('early') and (s['early'][0] - c)*b > 0:
        pts.append((float(s['early'][0]), s['early'][2], 'early_' + s['early'][3]))
    inval = s.get('inval') if s else None
    if inval is not None and (inval - c)*b > 0 and s.get('inval_i') is not None \
            and not any(abs(p[0] - inval) < 1e-6 for p in pts):
        pts.append((float(inval), s['inval_i'], 'rlow' if b < 0 else 'rhigh'))
    rec = group_points(pts, side, a)
    for z in rec: z['recent'] = True
    old = old_levels(t, side)
    for z in old:
        z['recent'] = False
        tol = max(0.006*z['price'], 0.15*a)
        hit = [r for r in rec if abs(r['price'] - z['price']) <= tol
               and max(r['hi'], z['hi']) - min(r['lo'], z['lo']) <= 0.03*z['price']]
        if hit:   # an older swing zone at a recent level: one zone, recent, with both sources
            r = hit[0]; r['src'] = r['src'] + z['src']
            r['lo'], r['hi'] = round(min(r['lo'], z['lo']), 2), round(max(r['hi'], z['hi']), 2)
            z['merged'] = True
    old = [z for z in old if not z.get('merged')]
    rec.sort(key=lambda z: abs(z['price'] - c))
    allz = rec + old
    if not allz: return []
    # Dec 19 (Kaushik): "Show the nearest meaningful level first ... Keep $143.44–$143.73 as the first resistance
    # zone. Keep $134.57 as the daily setup's fail level". So: the nearest zone, then the zone that decides the
    # setup (its trigger on the setup's side, its fail level on the other side), then recent, then older zones.
    dd = t.daily if t.daily is not None else t.full
    tail = dd.iloc[-RECENT['Daily']-1:-1]
    for z in allz:
        for r in tail.itertuples():
            x = r.high if side == 'R' else r.low
            if z['lo']*0.997 <= x <= z['hi']*1.003 and ((r.close < z['lo']) if side == 'R' else (r.close > z['hi'])) \
                    and max(z['hi'], x) - min(z['lo'], x) <= 0.03*z['price']:
                z.setdefault('dtouch', []).append((float(x), r.datetime))
                z['lo'], z['hi'] = round(min(z['lo'], x), 2), round(max(z['hi'], x), 2)
    front = [min(allz, key=lambda z: abs(z['price'] - c))]
    # Dec 20 (audit): a support/resistance test names its zone in the WHY, so that exact zone is drawn as a level
    if s and s.get('kind') == 'test' and (side == 'S') == (s['bias'] == 'BULLISH') and s.get('ref'):
        df_ = t.df; col = df_.low if side == 'S' else df_.high
        rp = [float(col[i]) for i in s['ref']]
        tz = dict(price=float(s['trigger']), lo=round(min(rp), 2), hi=round(max(rp), 2), recent=True, test=True,
                  src=[(float(col[i]), i, 'low' if side == 'S' else 'high') for i in s['ref']])
        allz = [z for z in allz if not (z['lo'] <= tz['hi'] and z['hi'] >= tz['lo'])]   # zones it overlaps fold into it
        front = [tz] + [z for z in front if z in allz]
        rec = [z for z in rec if z in allz]; old = [z for z in old if z in allz]
        if not any(z in allz for z in front[1:]) and allz:
            front.append(min(allz, key=lambda z: abs(z['price'] - c)))
    if s:
        bull = s['bias'] == 'BULLISH'
        key = s['trigger'] if (side == 'R') == bull else s.get('inval')
        if key is not None:
            kz = [z for z in allz if z['lo']*0.998 <= key <= z['hi']*1.002 and z not in front]
            front += kz[:1]
    return front + [z for z in rec if z not in front] + [z for z in old if z not in front]


def recent_parts(t, src, side, z=None):
    """Reason parts and ladder words for the recent points in a zone: the two newest bars, each with what it gives
    (close, high or low), then the 200-period SMA if it sits here."""
    unit = 'day' if t.tf == 'Daily' else 'week'
    rec = [x for x in src if x[2] in ('phigh', 'plow', 'rhigh', 'rlow', 'rclose', 'rswing')]
    parts, short = [], []
    bars = sorted({i for _, i, _ in rec}, reverse=True)[:2]
    word = {'rclose': 'close', 'rhigh': 'high', 'rlow': 'low', 'phigh': 'high', 'plow': 'low',
            'rswing': 'swing high' if side == 'R' else 'swing low'}
    bits = []
    for i in bars:
        its = sorted([x for x in rec if x[1] == i], key=lambda x: x[2] != 'rclose')
        d = t.d(i)
        what = ' and '.join(f"{word[k]} ({short_money(p)})" for p, _, k in its)
        own = f", this {unit}'s {'high' if side == 'R' else 'low'}" if i == len(t.df) - 1 else ''
        bits.append(f'{d} {what}{own}')
        short.append(f"{d} {'/'.join(word[k] for _, _, k in its)}")
    if bits:
        p0 = '; '.join(bits)
        older = [i for i in bars if i < len(t.df) - 1 and any(k in ('rclose', 'rhigh', 'rlow') for _, j, k in rec if j == i)]
        if older and z is not None:     # Dec 20 (audit): only when every close since the oldest bar named really stayed on its side
            after = t.df.close.iloc[min(bars):]
            if (after.max() <= z['hi']) if side == 'R' else (after.min() >= z['lo']):
                p0 += f"; no close {'above' if side == 'R' else 'below'} {short_money(z['hi'] if side == 'R' else z['lo'])} since"   # names the price it means
        parts.append(p0[0].upper() + p0[1:])
    return _recent_extra(t, src, side, parts, short)


def touch_parts(t, z, side, skip_prices=()):
    """'Nov 20 high (143.73) stopped there' for daily bars that reached the zone and closed back away from it."""
    tt = sorted([x for x in z.get('dtouch', []) if z['lo'] <= x[0] <= z['hi'] and not any(abs(x[0] - q) < 0.005 for q in skip_prices)],
                key=lambda x: x[1])[-2:]   # only bars that reached the zone as drawn, and not a point the reason already names
    if not tt: return [], []
    names = ' and '.join(f"{ds(d, 'Daily', t.year)} {'high' if side == 'R' else 'low'} ({short_money(p)})" for p, d in tt)
    return [f"{names} stopped there"], [f"{ds(tt[-1][1], 'Daily', t.year)} {'high' if side == 'R' else 'low'}"]


def _recent_extra(t, src, side, parts, short):
    unit = 'day' if t.tf == 'Daily' else 'week'
    for p, i, k in src:
        if k.startswith('early_'):
            what = k[6:]
            D = t.d(i)
            if what == 'sma20':
                bull = getattr(t, '_bull', side == 'S')
                verb = 'reclaimed' if bull else 'lost'
                back = '' if (side == 'S') == bull else f"; the close is back {'under' if bull else 'over'} it"
                parts.insert(0, f"The {D} 20-{unit} SMA level ({short_money(p)}), {verb} that {unit}{back}")   # Dec 20: that day's SMA, not today's
                short.insert(0, f'{D} 20-{unit} SMA level, {verb}' + ('' if not back else ', now back through'))
            else:
                parts.insert(0, f"{D[0].upper() + D[1:]} {what} ({short_money(p)}), the early trigger; price closed back {'above' if side == 'S' else 'below'} it")
                short.insert(0, f'{D} {what}, early trigger')
        if k == 'sma200':
            parts.append(f'200-{unit} SMA ({short_money(p)})'); short.append(f'200-{unit} SMA')
    return parts, short


def old_levels(t, side):
    """Older zones from swing points (5-bar fractals on daily, 3 on weekly) across the chart window."""
    df, c, a = t.df, t.c, t.atr
    pts = []
    for i in t.sh:
        pts.append((df.high[i], i, 'high'))
    for i in t.sl:
        pts.append((df.low[i], i, 'low'))
    if side == 'R':
        pts = [p for p in pts if p[0] > c*1.004]
        pts.sort()
    else:
        pts = [p for p in pts if p[0] < c*0.996]
        pts.sort(reverse=True)
    groups = []
    for p in pts:
        tol = max(0.006*p[0], 0.35*a)
        for g in groups:
            if abs(p[0]-g[0][0]) <= tol:
                g.append(p); break
        else:
            groups.append([p])
    lv = []
    for g in groups:
        prices = [p for p, _, _ in g]
        lo, hi = min(prices), max(prices)
        if hi - lo < 0.0015*hi:
            lo, hi = lo*0.999, hi*1.001
        recent = max(g, key=lambda x: x[1])
        price = recent[0]
        lv.append(dict(lo=round(lo, 2), hi=round(hi, 2), price=round(min(max(price, lo), hi), 2), src=g))
    return lv


def describe(t, z, kind, extras):
    """Reason, short line and markers for one zone, all from the bars."""
    m = marks_for(t, z['lo'], z['hi'], z['price'])
    ups = [i for i, k in m if k == 'up']; dns = [i for i, k in m if k == 'down']
    src = sorted(z.get('src', []), key=lambda x: x[1])
    parts, short = recent_parts(t, src, kind, z)
    tp, ts = touch_parts(t, z, kind); parts += tp; short += ts
    extras = [e for e in extras if e[1] not in short]
    if src:
        highs = [s for s in src if s[2] == 'high']; lows = [s for s in src if s[2] == 'low']
        if highs:
            parts.append(('Swing high ' if len(highs) == 1 else 'Swing highs ') + list_dates(t, [s[1] for s in highs]) +
                         ' (' + ', '.join(short_money(s[0]) for s in highs[-3:]) + ')')
            short.append(('swing high ' if len(highs) == 1 else f'{len(highs)} swing highs ') + t.d(highs[-1][1]))
        if lows:
            parts.append(('Swing low ' if len(lows) == 1 else 'Swing lows ') + list_dates(t, [s[1] for s in lows]) +
                         ' (' + ', '.join(short_money(s[0]) for s in lows[-3:]) + ')')
            short.append(('swing low ' if len(lows) == 1 else f'{len(lows)} swing lows ') + t.d(lows[-1][1]))
        if highs and lows:
            parts[-1] += '; it has acted as both support and resistance'
    for e in extras:
        parts.append(e[0]); short.append(e[1])
    if dns:
        parts.append(f'Turned price down {len(dns)}x ({list_dates(t, dns)})'); short.append(f'capped {len(dns)}x')
    if ups:
        parts.append(f'Held as support {len(ups)}x ({list_dates(t, ups)})'); short.append(f'held {len(ups)}x')
    reason = '. '.join(parts) + '.'
    # keep within draw_chart's 4 lines of 84 characters
    while len(dc.textwrap.wrap(reason, dc.REASON_WRAP)) > REASON_LINES and len(parts) > 1:
        parts = parts[:-1]; reason = '. '.join(parts) + '.'
    if len(dc.textwrap.wrap(reason, dc.REASON_WRAP)) > REASON_LINES:
        reason = dc.textwrap.shorten(reason, dc.REASON_WRAP*REASON_LINES - 8, placeholder='.')
    while len('; '.join(short)) > dc.SHORT_MAX and len(short) > 1:   # drop whole items, never cut one mid-way
        short = short[:-1] if not any(x.startswith(('capped', 'held')) for x in short[:-1]) or len(short) <= 2 else short[:1] + short[2:]
    sh = '; '.join(short)
    if len(sh) > dc.SHORT_MAX:
        sh = dc.textwrap.shorten(sh, dc.SHORT_MAX, placeholder='')
    marks = [[t.df.datetime[i].strftime('%Y-%m-%d'), k] for i, k in m]
    return reason, sh, marks, len(m)


def projection_levels(t, s, side, have):
    """Levels where the chart has no swings left on that side: measured move, Fib extension, round number."""
    c, df = t.c, t.df
    out = []
    H, Lw = df.high.max(), df.low.min()
    hi_i, lo_i = int(df.high.idxmax()), int(df.low.idxmin())
    if s.get('target') and ((side == 'R' and s['target'] > c) or (side == 'S' and s['target'] < c)):
        out.append((s['target'], f"Measured-move target of the {s['pattern'].lower()}: the pattern's height added to the {money(s['trigger'])} trigger",
                    'measured-move target'))
    rng = H - Lw
    for f in (1.272, 1.618):
        if side == 'R':
            p = Lw + rng*f
            out.append((p, f'{f} Fibonacci extension of the {t.d(lo_i)} low ({short_money(Lw)}) to {t.d(hi_i)} high ({short_money(H)}) range', f'{f} Fib extension'))
        else:
            p = H - rng*f
            if p > 0:
                out.append((p, f'{f} Fibonacci extension down of the {t.d(hi_i)} high ({short_money(H)}) to {t.d(lo_i)} low ({short_money(Lw)}) range', f'{f} Fib extension down'))
    step = 10 ** math.floor(math.log10(c)) / (2 if c / 10 ** math.floor(math.log10(c)) < 5 else 1)
    r = (math.floor(c/step)+1)*step if side == 'R' else math.ceil(c/step-1)*step
    out.append((r, f'Round number {money(r)}', f'round number {short_money(r)}'))
    res = []
    for p, why, sh in out:
        if side == 'R' and p <= c*1.004: continue
        if side == 'S' and p >= c*0.996: continue
        if any(abs(p - h)/h < 0.01 for h in have): continue
        res.append((p, why, sh))
    res.sort(key=lambda x: abs(x[0]-c))
    return res


def conf_txt(nm, v, z):
    """Dec 20 (audit): say "sits in this zone" only when the line is inside it; otherwise how far outside it is."""
    if z['lo'] <= v <= z['hi']: return f'{nm} ({short_money(v)}) sits in this zone'
    edge = z['hi'] if v > z['hi'] else z['lo']
    return f"{nm} ({short_money(v)}) sits just {'above' if v > z['hi'] else 'below'} this zone ({abs(v-edge)/edge*100:.2f}% from its {'top' if v > z['hi'] else 'bottom'})"


def build_levels(t, s):
    c, a = t.c, t.atr
    bull = s['bias'] == 'BULLISH'
    # Dec 3: Bullish = 3 resistances + support, Bearish = 3 supports + resistance; Dec 19: at least two each side,
    # plus up to two secondary levels each side in a smaller row
    need = {'R': 3, 'S': 2} if bull else {'R': 2, 'S': 3}
    sma = {p: t.full[f's{p}'].iloc[-1] for p in (50, 200)}
    anchor, akind = t.avwap_anchor(s['bias']); r_anchor, r_kind = t.avwap_ref()
    unit = 'day' if t.tf == 'Daily' else 'week'
    lines = [(sma[50], f'50-{unit} SMA'), (sma[200], f'200-{unit} SMA'),
             (t.av_value(anchor), f"AVWAP from the {ds(anchor, 'Daily', t.year)} {akind}"),
             (t.av_value(r_anchor), f"AVWAP from the {ds(r_anchor, 'Daily', t.year)} {r_kind}")]
    levels = []; complete = True; secondary = []
    for side in ('R', 'S'):
        zones = candidate_levels(t, side, s)
        chosen = []; sec = []
        for z in zones:
            if len(sec) >= 2: break
            if any(abs(z['price'] - x['price']) < min(0.6*a, 0.03*c) for x in chosen + sec): continue
            if len(chosen) >= need[side]:
                _, sh, _, ntouch = describe(t, z, side, [])
                if ntouch == 0 and not z.get('recent'): continue
                sec.append(dict(kind=side, price=z['price'], lo=z['lo'], hi=z['hi'], short=sh.split('; ')[0]))
                continue
            extras = [(conf_txt(nm, v, z), nm) for v, nm in lines
                      if not np.isnan(v) and z['lo']*(1-0.002) <= v <= z['hi']*(1+0.002) and ((v >= c) if side == 'R' else (v <= c))]
            reason, sh, marks, ntouch = describe(t, z, side, extras)
            if ntouch == 0 and not z.get('recent'): continue
            chosen.append(dict(kind=side, price=z['price'], lo=z['lo'], hi=z['hi'], reason=reason, short=sh, marks=marks))
        if len(chosen) < need[side]:
            complete = False
            for p, why, sh in projection_levels(t, s, side, [x['price'] for x in chosen]):
                if len(chosen) >= need[side]: break
                p = round(p, 2); lo, hi = round(p*0.998, 2), round(p*1.002, 2)
                m = marks_for(t, lo, hi, p)
                reason = why + '.'
                if m:
                    reason += f' Tested {len(m)}x ({list_dates(t, [i for i, _ in m])}).'
                chosen.append(dict(kind=side, price=p, lo=lo, hi=hi, reason=reason, short=sh,
                                   marks=[[t.df.datetime[i].strftime('%Y-%m-%d'), k] for i, k in m]))
        chosen.sort(key=lambda x: abs(x['price']-c)); sec.sort(key=lambda x: abs(x['price']-c))
        for k, l in enumerate(chosen + sec, 1):
            l['id'] = f'{side}{k}'
        levels += chosen; secondary += sec
    levels.sort(key=lambda x: -x['price'])
    t._secondary = sorted(secondary, key=lambda x: -x['price'])
    return levels, anchor, akind, complete


def make_spec(sym, t, s, asof_label, short_callout=False, ypad=None):
    bull = s['bias'] == 'BULLISH'
    b_ = 1 if bull else -1
    if s.get('early') and (s['early'][0] - s['trigger'])*b_ >= 0:
        s['early'] = None          # Dec 20 (audit, NOW/IOT): an early trigger past the confirmation level is no early trigger
    levels, anchor, akind, _ = build_levels(t, s)
    df = t.df; c = t.c; n = len(df)
    stage = s['stage']
    show = STAGE_SHOW[stage]
    early = s.get('early')
    met_txt = None
    early_lost = bool(early) and stage == 'forming' and (t.c - early[0])*b_ <= 0   # Dec 20 (FIG, SNOW w): met, then lost again
    if stage == 'forming' and early and not early_lost:
        show = 'confirmation pending'
        met_txt = f"Early trigger met at {money(early[0])}.  Confirmation: a {PER[t.tf]} close {'above' if bull else 'below'} {money(s['trigger'])}"
    life = t.lifecycle(s); bsign = 1 if bull else -1
    if stage == 'triggered':          # Dec 20 (audit): say when a target was already hit or price went back through
        if life['tgt_i'] is not None: show = 'target met'
        elif life['back']: show = 'back below trigger' if bull else 'back above trigger'
    badge = f"{s['bias']} · {show.upper()}"
    unit = 'day' if t.tf == 'Daily' else 'week'
    a_d = ds(anchor, 'Daily', t.year)
    r_anchor, r_kind = t.avwap_ref(); r_av = t.av_value(r_anchor)
    src_ = t.daily if t.daily is not None else t.full
    since_ = src_[src_.datetime >= pd.Timestamp(r_anchor)]
    r_est = ('vwap' not in since_.columns) or bool(since_.vwap.isna().any())     # Dec 20 (audit): say when it is an estimate
    av_ref = f"{ds(r_anchor, 'Daily', t.year)} {r_kind} AVWAP {money(r_av)}{' (est.)' if r_est else ''} {'overhead' if r_av > c else 'below'}"
    inval_txt = s['inval_txt']
    p = s.get('prior')
    if p and p['bias'] == s['bias'] and p.get('inval') is not None and (p['inval'] - s['inval']) * (1 if bull else -1) < 0 \
            and (c - p['inval']) * (1 if bull else -1) > 0:
        inval_txt += f"; the broader {'rebound' if bull else 'drop'} fails {'below' if bull else 'above'} {money(p['inval'])}"
    tgt = s.get('target')
    # A measured move is only used when it is a sane price: below zero (ASTS, Dec 3: "$-7.00") or far past
    # the chart's range it falls back to the next real level.
    if tgt is None or (bull and (tgt <= c or tgt > 2.5 * c)) or (not bull and (tgt >= c or tgt < 0.4 * c)):
        first = [l for l in levels if (l['kind'] == 'R') == bull]
        first.sort(key=lambda x: abs(x['price']-c))
        # next tests: the levels past the trigger, nearest first (Dec 19: "Next tests 159.98, then 171.50")
        b = 1 if bull else -1
        past = [l for l in first if (l['price'] - s['trigger']*(1 + 0.002*b))*b > 0] or first
        tgt_txt = ', then '.join(f"{money(l['price'])} ({l['id']})" for l in past[:2]) if past else 'n/a'
    else:
        tgt_txt = f'{money(tgt)} measured move'
    if life['tgt_i'] is not None:
        tgt_txt = f"{money(tgt)} measured move, reached {t.d(life['tgt_i'])}"
    trig_txt = s.get('trig_txt') or (f"Triggered: {t.d(s['brk'])} close {money(df.close[s['brk']])} {'above' if bull else 'below'} {money(s['trigger'])}"
                                     if stage == 'triggered' else f"{'Close above' if bull else 'Close below'} {money(s['trigger'])}")
    if stage == 'testing':
        trig_txt = f"Holding {money(s['trigger'])}: the {t.d(s['brk'])} test closed {'up' if bull else 'down'}"
    vol20 = t.full.volume.iloc[-21:-1].mean()
    bi = int(df.volume.idxmax())
    bigbar = f"{t.d(bi)}: {df.volume[bi]/1e6:.1f}M, {df.volume[bi]/df.volume.rolling(20).mean().shift(1)[bi]:.1f}× avg" if bi >= 20 else f"{t.d(bi)}: {df.volume[bi]/1e6:.1f}M"
    vp_d = t.daily is not None
    vpn = min(VP_BARS[t.tf], len(t.daily)) if vp_d else min(VP_BARS[t.tf] // (5 if t.tf == 'Weekly' else 1), len(t.full))
    yrs = round(vpn / (252 if vp_d or t.tf == 'Daily' else 52), 1)
    vp_label = f"{yrs:g}Y ({vpn} {'sessions' if vp_d or t.tf == 'Daily' else 'weeks'})"
    vp_desc = f"the last {yrs:g} years" if yrs != 1 else 'the last year'
    # Dec 20 (audit): early trigger, confirmation and where it stands now, each on its own, with dates
    ab = 'above' if bull else 'below'
    parts = []
    if early and life['early_i'] is not None:
        parts.append(f"{early[1][0].upper() + early[1][1:]} on {t.d(life['early_i'])} at {money(early[0])}" +
                     (f", but the {money(t.c)} close is back {'under' if bull else 'over'} it." if early_lost else '.'))
    if stage == 'forming' and met_txt:
        parts.append(f"Early trigger met. Confirmation still pending: a {PER[t.tf]} close {ab} {money(s['trigger'])}.")
    elif stage == 'forming':
        parts.append(f"Stage: pending until a {PER[t.tf]} close {ab} {money(s['trigger'])}.")
    elif stage == 'testing':
        parts.append('Stage: testing the level now.')
    else:
        k = life['conf_i']
        then = float(t.full.s200.iloc[t.off + k]) if s['kind'] == 'ma' else s['trigger']
        parts.append(f"Confirmed {t.d(k)}: close {money(df.close[k])} {ab} {money(then)}.")
        if life['tgt_i'] is not None:
            parts.append(f"Now: the {money(tgt)} target was reached {t.d(life['tgt_i'])}" +
                         ('; price has moved back since.' if (c - tgt)*bsign < 0 else '.'))
        elif life['back']:
            parts.append(f"Now: the {money(c)} close is back {'under' if bull else 'over'} the {money(s['trigger'])} trigger.")
        else:
            parts.append(f"Now: holding {ab} the trigger.")
    prior_txt = ' ' + s['prior']['text'] if s.get('prior') else ''
    tail = ' ' + ' '.join(parts) + f" Fails on a {inval_short(s['inval_txt'])}." + prior_txt
    head = s['why'][0].upper() + s['why'][1:]
    why = head + tail
    while len(dc.textwrap.wrap(why, 62)) > dc.WHY_MAX_LINES - 3 and head.count('. ') >= 1:   # drop the pattern's last extra sentence first
        head = head.rsplit('. ', 1)[0] + '.'; why = head + tail
    # Dec 20 (audit: cut-off sentences): never cut inside a sentence. In order: the earlier pattern in short, then the
    # pattern's own one-line reason (the callout's), then the earlier pattern left to the callout
    fits = lambda w: len(dc.textwrap.wrap(w, 62)) <= dc.WHY_MAX_LINES - 3
    if not fits(why) and s.get('prior'):
        p_ = s['prior']; short_prior = f" Earlier: {p_['pattern'][0].lower() + p_['pattern'][1:]}, {p_['status'].split(':')[0].split(';')[0]}."
        tail = tail.replace(prior_txt, short_prior); prior_txt = short_prior; why = head + tail
    if not fits(why):
        head = callout_why(t, s); why = head + tail
    if not fits(why) and prior_txt:
        tail = tail.replace(prior_txt, ''); why = head + tail
    # callout: points at the bar that matters (break, second low/high, or the test), box placed by draw_chart
    at_i = s['brk'] if s.get('brk') is not None else (s['ref'][1] if len(s['ref']) > 1 else (s['evt'] if s.get('evt') is not None else n-1))
    if s['kind'] == 'sweep':
        at_i = s['sweep']
    at_p = df.high[at_i] if (bull and s['kind'] in ('breakout', 'ma', 'ma20')) else (df.low[at_i] if bull else df.high[at_i])
    if s['kind'] == 'double':
        at_i = s['ref'][1]; at_p = df.low[at_i] if bull else df.high[at_i]
    co_lines = [s['pattern'] + (f" (target met {t.d(life['tgt_i'])})" if stage == 'triggered' and life['tgt_i'] is not None else
                                f" ({show})" if stage == 'triggered' and life['back'] else
                                f" ({show} {t.d(s['brk'])})" if stage == 'triggered' else f' ({show})')]
    if met_txt:
        co_lines += wrap_lines(f"Early trigger met at {short_money(early[0])}; confirmation still pending", 46)
    co_lines += wrap_lines('Why: ' + callout_why(t, s), 46)
    if not short_callout:
        co_lines += wrap_lines((f"Trigger {short_money(s['trigger'])}; fails" if stage != 'forming' else
                                (f"Needs a {PER[t.tf]} close {'above' if bull else 'below'} {short_money(s['trigger'])}; fails" if not met_txt else 'Fails')) +
                               f" on a {inval_short(s['inval_txt'])}", 46)
    if s.get('prior'):
        p = s['prior']
        co_lines += wrap_lines(f"Earlier: {p['pattern'][0].lower() + p['pattern'][1:]}, {p['status'].split(':')[0].split(', ')[0].split(';')[0]}", 46)
    spec = {
        'sym': sym, 'tf': t.tf, 'nbars': n, 'vp_bars': vpn, 'vp_label': vp_label, 'vp_desc': vp_desc, 'vp_daily': vp_d,
        'met_txt': met_txt, 'av_ref': av_ref,
        'early_line': {'price': round(float(early[0]), 2), 'label': 'Early trigger (met)'} if met_txt else None,
        'secondary': getattr(t, '_secondary', []),
        'name': NAMES.get(sym, [None, None])[0], 'exchange': NAMES.get(sym, [None, None])[1],
        'target_lab': 'Next tests' if tgt is None or tgt_txt.endswith(')') else 'Target',
        'bias': s['bias'], 'badge': badge, 'pattern': s['pattern'],
        'trigger': round(float(s['trigger']), 2),
        'trig_from_date': df.datetime[min(s['ref'] or [max(0, at_i-10)])].strftime('%Y-%m-%d') if s['ref'] else df.datetime[max(0, at_i-10)].strftime('%Y-%m-%d'),
        'av_anchor': pd.Timestamp(anchor).strftime('%Y-%m-%d'),
        'av_label': f'AVWAP {a_d} {akind}', 'av_leg': f'AVWAP ({a_d} {akind})', 'av_desc': f'{a_d} {akind}',
        'gap_near': s['cfg']['gap_near'], 'retest': s['cfg']['retest'], 'htf_ok': s['cfg']['htf_ok'],
        'event_age': s['cfg'].get('event_age'), 'ft_event': s['cfg'].get('ft_event'),
        'early_date': df.datetime[life['early_i']].strftime('%Y-%m-%d') if life['early_i'] is not None else None,
        'conf_date': df.datetime[life['conf_i']].strftime('%Y-%m-%d') if life['conf_i'] is not None else None,
        'target_hit': df.datetime[life['tgt_i']].strftime('%Y-%m-%d') if life['tgt_i'] is not None else None,
        'back_through': bool(life['back']),
        'why': why[:1].upper() + why[1:], 'trigger_txt': trig_txt, 'inval_txt': inval_txt, 'target_txt': tgt_txt,
        'bigbar': bigbar, 'vol_note': '',
        'callout': {'at': [df.datetime[at_i].strftime('%Y-%m-%d'), round(float(at_p), 2)], 'dx': 0, 'box': 'auto',
                    'conn': 'arc3,rad=0', 'lines': co_lines},
        'levels': [{k: l[k] for k in ('id', 'kind', 'price', 'lo', 'hi', 'reason', 'short', 'marks')} for l in levels],
    }
    if ypad:
        spec['ypad'] = ypad
    if t.tf == 'Weekly':
        spec['asof_txt'] = f"Week ending {asof_label}"
    return spec


def callout_why(t, s):
    """One short sentence for the callout box; the full reason goes in the WHY panel."""
    df = t.df; bull = s['bias'] == 'BULLISH'; unit = 'day' if t.tf == 'Daily' else 'week'
    k = s['kind']
    if k in ('breakout', 'breakdown'):
        return (f"{t.d(s['brk'])} closed {'above' if bull else 'below'} the 20-{unit} "
                f"{'high' if bull else 'low'} of {short_money(s['trigger'])} ({t.d(s['ref'][0])}).")
    if k == 'double':
        i1, i2, ni = s['ref']
        what = 'lows' if bull else 'highs'
        p1, p2 = (df.low[i1], df.low[i2]) if bull else (df.high[i1], df.high[i2])
        return (f"Two {what}, {t.d(i1)} and {t.d(i2)}, {abs(p1-p2)/min(p1, p2)*100:.1f}% apart; the {short_money(s['trigger'])} "
                f"{'peak' if bull else 'low'} between them is the trigger.")
    if k == 'ma':
        lab = '200-day SMA' if t.tf == 'Daily' else '200-week SMA'
        return f"{t.d(s['brk'])} closed {'back above' if bull else 'below'} the {lab}; {s['cnt']} of the prior 20 {unit}s closed {'under' if bull else 'over'} it."
    if k == 'ma20':
        lab = '20-day SMA' if t.tf == 'Daily' else '20-week SMA'
        return f"{t.d(s['evt'] if s.get('evt') is not None else s['brk'])} closed {'back above' if bull else 'below'} the {lab}; {s['cnt']} of the prior 10 {unit}s closed {'under' if bull else 'over'} it."
    if k == 'sweep':
        j = s['sweep']
        return (f"{t.d(j)} {'dipped under' if bull else 'ran over'} the {t.d(s['ref'][0])} {'low' if bull else 'high'} "
                f"({short_money(df.low[s['ref'][0]] if bull else df.high[s['ref'][0]])}) and closed back {'above' if bull else 'below'} it.")
    verb = {'near': 'came near', 'swept': 'swept ' + ('below' if bull else 'above') + ' and recovered'}.get(s.get('touch'), 'tested')
    return f"{t.d(s['brk'])} {verb} {'support' if bull else 'resistance'} at {short_money(s['trigger'])} ({len(s['ref'])} earlier swings) and closed {'up' if bull else 'down'}."


def inval_short(txt):
    return txt[0].lower() + txt[1:] if txt else txt


def wrap_lines(txt, w):
    return dc.textwrap.wrap(txt, w)


# ------------------------------------------------------------------ build
def last_close_of_week(daily, monday):
    d = daily[(daily.datetime >= monday) & (daily.datetime < monday + pd.Timedelta(days=7))]
    return d.datetime.iloc[-1]


def build(a):
    asof = dt.date.fromisoformat(a.asof)
    volumes = json.load(open(a.volumes)) if a.volumes else {}
    os.makedirs(os.path.join(a.work, 'data'), exist_ok=True)
    os.makedirs(os.path.join(a.work, 'specs'), exist_ok=True)
    os.makedirs(os.path.join(a.work, 'out'), exist_ok=True)
    wdone = week_done(asof) if a.week_done is None else a.week_done == 'yes'
    rows, skipped, suspects = [], [], []
    syms = sorted(f[:-4] for f in os.listdir(a.bars) if f.endswith('.csv'))
    if a.symbols:
        syms = [s for s in syms if s in a.symbols.split(',')]
    keep = {}
    for sym in syms:
        try:
            daily = add_vwap(load_daily(os.path.join(a.bars, sym + '.csv'), volumes, sym), os.path.join(a.vwap, sym + '.csv') if a.vwap else None)
        except Exception as e:
            skipped.append(f'{sym}: unreadable ({e})'); continue
        if daily.datetime.iloc[-1].date() != asof:
            skipped.append(f'{sym}: last bar {daily.datetime.iloc[-1].date()}, not {asof}'); continue
        if len(daily) < 220:
            skipped.append(f'{sym}: only {len(daily)} daily bars'); continue
        r = vol_ratio(daily)
        if not 0.33 <= r <= 3 and sym not in volumes:
            suspects.append(f'{sym} {daily.volume.iloc[-1]/1e6:.1f}M = {r:.2f}x the 20-day median')
        d600 = daily.tail(600).reset_index(drop=True)
        wk = weekly_from_daily(daily, wdone).tail(420).reset_index(drop=True)
        entry = {'symbol': sym, 'close': float(daily.close.iloc[-1]), 'vol_ratio': round(r, 2)}
        for tf, full in (('Daily', d600), ('Weekly', wk)):
            if tf == 'Weekly' and len(full) < 160:
                continue
            t = TF(full.copy(), wk, tf, daily=d600)
            s = t.best()
            if s:
                entry[tf] = {k: s[k] for k in ('bias', 'stage', 'pattern', 'score', 'passed')} | {'trigger': round(float(s['trigger']), 2)}
                keep[(sym, tf)] = (t, s)
        rows.append(entry)
        keep_data = (d600, wk)
        write_csv(d600, os.path.join(a.work, 'data', f'{sym}_1day.csv'))
        write_csv(wk, os.path.join(a.work, 'data', f'{sym}_1week.csv'))
    json.dump({'asof': a.asof, 'week_done': wdone, 'symbols': rows, 'skipped': skipped, 'suspect_volume': suspects},
              open(os.path.join(a.work, 'scan.json'), 'w'), indent=1)
    open(os.path.join(a.work, 'suspects.txt'), 'w').write('\n'.join(suspects) + ('\n' if suspects else ''))
    # rank: one entry per symbol (its stronger timeframe)
    cands = []
    for (sym, tf), (t, s) in keep.items():
        cands.append(((-s['score'], STAGE_RANK[s['stage']], 0 if tf == 'Weekly' else 1, sym), sym, tf))
    cands.sort()
    picked, seen = [], set()
    week_label = None
    for _, sym, tf in cands:
        if sym in seen: continue
        seen.add(sym); picked.append((sym, tf))
        if len(picked) >= a.n + 6: break      # a few spares in case a chart can't be drawn cleanly
    label = asof.strftime('%A, %B %-d, %Y')
    entries, failed = [], []
    for sym, tf in picked:
        if len(entries) >= a.n: break
        t, s = keep[(sym, tf)]
        # widen the window (up to the whole file) when the chart has too few swing levels on a side,
        # so every level's origin is on the chart; the score is recomputed for the window drawn
        _, _, _, complete = build_levels(t, s)
        if not complete:
            for nb in (int(NB[tf]*1.5), NB[tf]*2, len(t.full)):
                if nb > len(t.full): nb = len(t.full)
                t2 = TF(t.full.copy(), t.wk, tf, nb, daily=t.daily)
                s2 = t2.best(s['pattern'], s['bias'])
                if not s2: continue
                t, s = t2, s2
                if build_levels(t, s)[3] or nb == len(t.full): break
        wk_last = None
        if tf == 'Weekly':
            daily = add_vwap(load_daily(os.path.join(a.bars, sym + '.csv'), volumes, sym), os.path.join(a.vwap, sym + '.csv') if a.vwap else None)
            wk_last = last_close_of_week(daily, t.df.datetime.iloc[-1]).date()
            week_label = 'Week ending ' + wk_last.strftime('%A, %B %-d, %Y')
        sp = os.path.join(a.work, 'specs', f'{sym}_{tf.lower()}.json')
        png = os.path.join(a.work, 'out', f'draw-{sym.lower()}-{tf.lower()}.png')
        cmd = [sys.executable, '-I', DRAW, '--symbol', sym, '--tf', tf.lower(),
               '--data', os.path.join(a.work, 'data', f'{sym}_1{"day" if tf == "Daily" else "week"}.csv'),
               '--spec', sp, '--out', png]
        if tf == 'Daily':
            cmd += ['--weekly-data', os.path.join(a.work, 'data', f'{sym}_1week.csv')]
        else:
            cmd += ['--asof', wk_last.isoformat(), '--daily-data', os.path.join(a.work, 'data', f'{sym}_1day.csv')]
        # callout placement: full callout first, then a shorter one, then more headroom above/below the candles
        for short, ypad in ((False, None), (True, None), (True, 0.15), (True, 0.25)):
            spec = make_spec(sym, t, s, wk_last.strftime('%A, %B %-d, %Y') if wk_last else label, short, ypad)
            json.dump(spec, open(sp, 'w'), indent=1)
            r = subprocess.run(cmd, capture_output=True, text=True)
            errs = [l for l in r.stderr.splitlines() if 'CHECK FAILED' in l]
            if r.returncode == 0 or not all('callout' in l for l in errs):
                break
        if r.returncode != 0:
            failed.append(f'{sym} {tf}: ' + ' | '.join(errs or r.stderr.splitlines()[-3:])[:400])
            if os.path.exists(png): os.remove(png)
            continue
        drawn = r.stdout.strip()
        n16 = int(drawn.split('(')[1].split('/')[0])
        if n16 != s['score']:
            failed.append(f'{sym} {tf}: chart scored {n16}/16 but the scan said {s["score"]}/16')
            os.remove(png); continue
        entries.append(entry_for(0, sym, tf, t, s, spec, png, wk_last))
    # final order by the score printed on each chart; files renamed to their rank
    entries.sort(key=lambda e: (-e['score'], STAGE_RANK[e['stage']], 0 if e['tf'] == 'Weekly' else 1, e['symbol']))
    for k, e in enumerate(entries, 1):
        e['rank'] = k
        newname = f"{k:02d}-{e['symbol'].lower()}-{e['tf'].lower()}.png"
        os.replace(os.path.join(a.work, 'out', e['png']), os.path.join(a.work, 'out', newname))
        e['png'] = newname
    out = {'asof': a.asof, 'asof_label': label, 'week_label': week_label or '', 'entries': entries}
    json.dump(out, open(os.path.join(a.work, 'out', 'top10.json'), 'w'), indent=1, ensure_ascii=False)
    print(f'scanned {len(rows)} symbols ({len(skipped)} skipped); week complete: {wdone}')
    for sk in skipped: print('  skipped', sk)
    for sp_ in suspects: print('  volume looks off:', sp_)
    print(f'drew {len(entries)} charts:')
    for e in entries:
        print(f"  {e['rank']:>2}. {e['symbol']:<5} {e['tf']:<6} {e['bias']:<7} {e['pattern']} · {e['score']}/16 · {e['stage']}")
    for f in failed: print('  not drawn:', f)
    if len(entries) < a.n:
        print(f'ONLY {len(entries)} OF {a.n} CHARTS DRAWN', file=sys.stderr)
        sys.exit(2)


def entry_for(rank, sym, tf, t, s, spec, png, wk_last):
    c = t.c
    lv = [[f"{l['id']} {money(l['price'])} ({(l['price']/c-1)*100:+.1f}%)", l['short'] or l['reason'][:70]] for l in spec['levels']]
    asof_txt = ('week ending ' + wk_last.strftime('%b %-d')) if tf == 'Weekly' else 'close'
    return {'rank': rank, 'symbol': sym, 'tf': tf, 'bias': s['bias'].capitalize(), 'stage': s['stage'],
            'pattern': s['pattern'], 'score': s['score'], 'close': round(c, 2),
            'trigger': spec['trigger_txt'], 'invalidation': spec['inval_txt'], 'target': spec['target_txt'],
            'why': s['why'], 'passed': s['passed'],
            # the site's list under each chart keeps the Dec 3 four (Bullish R1-R3 + S1, Bearish S1-S3 + R1; its
            # worker accepts exactly four); the chart itself shows two or more each side and the secondary row
            'levels': [{'id': l['id'], 'price': l['price'], 'pct': round((l['price']/c-1)*100, 1), 'reason': l['reason']}
                       for l in spec['levels'] if l['id'] in (('R1', 'R2', 'R3', 'S1') if s['bias'] == 'BULLISH' else ('R1', 'S1', 'S2', 'S3'))],
            'asof_note': asof_txt, 'png': os.path.basename(png)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build')
    b.add_argument('--bars', required=True)
    b.add_argument('--asof', required=True)
    b.add_argument('--work', required=True)
    b.add_argument('--volumes')
    b.add_argument('--vwap', help='folder of <SYM>.csv (date,vw): each session\'s VWAP from Massive daily bars; the AVWAP uses it')
    b.add_argument('--n', type=int, default=10)
    b.add_argument('--symbols', help='comma list, for testing')
    b.add_argument('--week-done', choices=['yes', 'no'], help='override: is asof the last trading day of its week?')
    a = ap.parse_args()
    if a.cmd == 'build':
        build(a)


if __name__ == '__main__':
    main()
