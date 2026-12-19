#!/usr/bin/env python3
"""Daily Nifty 500 screener (end-of-day data). Research tool, not financial advice.

For each horizon the chart is read on its own timeframe (daily / weekly / monthly): swing highs and lows,
Fibonacci retracement and extension levels give support, resistance, stop and target. Entry is a breakout of the
signal candle on the daily chart. Every setup is backtested, probabilities come from that backtest, and past days
can be replayed using only the data available on each day.
Set SYNTH=1 to run on random synthetic data (for testing without internet).
"""
import json, os, sys, math, bisect, urllib.parse, datetime as dt, xml.etree.ElementTree as ET
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(f"{ROOT}/config/settings.json"))
DATA = f"{ROOT}/docs/data"
HIST = f"{DATA}/history"
WFILE = f"{ROOT}/config/weights.json"
UA = {"User-Agent": "Mozilla/5.0"}
COST = CFG["cost_pct"] / 100
TEST = CFG["test_days"]
HZ = CFG["horizons"]
SYNTH = bool(os.environ.get("SYNTH"))
REPLAY = bool((os.environ.get("REPLAY_DAYS") or "").strip() not in ("", "0")
              or os.environ.get("REPLAY_FROM") or os.environ.get("REPLAY_TO"))
os.makedirs(HIST, exist_ok=True)

FEATS = ["rsi_mom", "rsi_rev", "macd", "trend", "ma200_dist", "bb_rev", "bb_break", "breakout", "vol_surge",
         "roc10", "near_high", "candle", "rs", "room"]
PRIOR = {  # starting weights; re-learned from backtest results every run
    "d1": dict(rsi_rev=.15, bb_rev=.12, vol_surge=.12, macd=.08, breakout=.08, roc10=.04, trend=.04, rsi_mom=.04,
               bb_break=.04, near_high=.04, ma200_dist=.04, candle=.12, rs=.04, room=.10),
    "w1": dict(trend=.13, macd=.12, rsi_mom=.08, breakout=.10, roc10=.08, vol_surge=.08, near_high=.06, rsi_rev=.05,
               bb_rev=.04, bb_break=.04, ma200_dist=.04, candle=.08, rs=.08, room=.12),
    "m1": dict(trend=.16, ma200_dist=.12, near_high=.12, roc10=.10, macd=.08, breakout=.06, rsi_mom=.06, vol_surge=.03,
               rsi_rev=.02, bb_rev=.02, bb_break=.03, candle=.04, rs=.10, room=.12),
}
BPT = {"D": 1, "W": 5, "M": 21}   # trading days per bar of each timeframe
RISKW = ("sebi", "probe", "fraud", "downgrade", "penalty", "raid", "default", "resign", "results",
         "earnings", "block deal", "ban", "recall", "lawsuit", "pledge", "auditor")
FNO = set()
BIG = 10 ** 9
INDEXES = {"NIFTY50": ("^NSEI", "Nifty 50"), "NIFTYBANK": ("^NSEBANK", "Nifty Bank"), "SENSEX": ("^BSESN", "Sensex")}


def jload(p, d):
    try:
        return json.load(open(p))
    except Exception:
        return d


def jsave(p, o):
    json.dump(o, open(p, "w"), separators=(",", ":"), default=float)


def r5(x):
    return round(round(x / 0.05) * 0.05, 2)


def norm(w):
    s = sum(w.values())
    return {k: v / s for k, v in w.items()}


# ---------------------------------------------------------------- data
def get_csv(url, cache):
    import requests
    try:
        r = requests.get(url, headers=UA, timeout=30)
        r.raise_for_status()
        open(cache, "wb").write(r.content)
    except Exception as e:
        print("download failed:", url, e)
    return pd.read_csv(cache) if os.path.exists(cache) else None


def universe():
    if SYNTH:
        syms = [f"STK{i:03d}" for i in range(60)]
        return pd.DataFrame({"Symbol": syms, "Company Name": [s + " Ltd" for s in syms],
                             "Industry": ["Test"] * 60}), set(syms[:25])
    u = get_csv("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
                f"{ROOT}/config/universe.csv")
    f = get_csv("https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv", f"{ROOT}/config/fno.csv")
    if u is None:
        sys.exit("Could not get the Nifty 500 list")
    fno = set()
    if f is not None:
        f.columns = [c.strip() for c in f.columns]
        col = "SYMBOL" if "SYMBOL" in f.columns else f.columns[1]
        fno = set(f[col].astype(str).str.strip())
    return u, fno


def prices(tick):
    if SYNTH:
        rng = np.random.default_rng(1)
        idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=760)
        out = {}
        for t in tick:
            n = len(idx)
            o = np.empty(n); c = np.empty(n); prev = 100.0
            for i in range(n):
                o[i] = prev * (1 + rng.normal(0, .004))
                c[i] = o[i] * (1 + rng.normal(0.0004, .017))
                prev = c[i]
            h = np.maximum(o, c) * (1 + abs(rng.normal(0, .007, len(idx))))
            l = np.minimum(o, c) * (1 - abs(rng.normal(0, .007, len(idx))))
            out[t] = pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c,
                                   "Volume": rng.integers(100000, 1000000, len(idx)).astype(float)}, index=idx)
        return out
    import yfinance as yf
    out = {}
    for i in range(0, len(tick), 100):
        part = tick[i:i + 100]
        d = yf.download([t + ".NS" for t in part], period="5y" if REPLAY else "3y", auto_adjust=True, group_by="ticker",
                        progress=False, threads=True)
        for t in part:
            try:
                x = d[t + ".NS"].dropna(subset=["Close"])
                if len(x) > 300:
                    x.index = pd.DatetimeIndex(x.index).tz_localize(None)
                    out[t] = x[["Open", "High", "Low", "Close", "Volume"]].astype(float)
            except Exception:
                pass
    return out


def index_frames():
    out = {}
    if SYNTH:
        rng = np.random.default_rng(7)
        idx = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=760)
        for k in INDEXES:
            o = np.empty(len(idx)); c = np.empty(len(idx)); prev = 1000.0
            for i in range(len(idx)):
                o[i] = prev * (1 + rng.normal(0, .002))
                c[i] = o[i] * (1 + rng.normal(0.0004, .009))
                prev = c[i]
            h = np.maximum(o, c) * (1 + abs(rng.normal(0, .003, len(idx))))
            l = np.minimum(o, c) * (1 - abs(rng.normal(0, .003, len(idx))))
            out[k] = pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": 1.0}, index=idx)
        return out
    import yfinance as yf
    for k, (tk, _) in INDEXES.items():
        try:
            x = yf.download(tk, period="5y" if REPLAY else "3y", auto_adjust=True, progress=False)
            if isinstance(x.columns, pd.MultiIndex):
                x = x.droplevel(1, axis=1)
            x = x[["Open", "High", "Low", "Close"]].dropna()
            x.index = pd.DatetimeIndex(x.index).tz_localize(None)
            x["Volume"] = 1.0
            if len(x) > 300:
                out[k] = x.astype(float)
        except Exception as e:
            print("index download failed:", k, e)
    return out


def nifty_index(px):
    if SYNTH:
        return pd.concat([d.Close for d in px.values()], axis=1).mean(axis=1).to_frame("Close").assign(
            Open=lambda x: x.Close)
    import yfinance as yf
    x = yf.download("^NSEI", period="5y" if REPLAY else "3y", auto_adjust=True, progress=False)
    if isinstance(x.columns, pd.MultiIndex):
        x = x.droplevel(1, axis=1)
    x.index = pd.DatetimeIndex(x.index).tz_localize(None)
    return x




# ---------------------------------------------------------------- indicators and candlesticks
CPAT = dict(hammer=.7, bull_engulfing=1., piercing=.6, morning_star=1., shooting_star=-.7, bear_engulfing=-1.,
            dark_cloud=-.6, evening_star=-1.)
CNAME = dict(hammer="Hammer", bull_engulfing="Bullish engulfing", piercing="Piercing line", morning_star="Morning star",
             shooting_star="Shooting star", bear_engulfing="Bearish engulfing", dark_cloud="Dark cloud cover",
             evening_star="Evening star")


def candles(d):
    o, h, l, c = d.Open, d.High, d.Low, d.Close
    body, rng = (c - o).abs(), (h - l)
    lo_sh, up_sh = np.minimum(o, c) - l, h - np.maximum(o, c)
    po, pc, o2, c2 = o.shift(), c.shift(), o.shift(2), c.shift(2)
    down, up = c.shift() < c.rolling(10).mean().shift(), c.shift() > c.rolling(10).mean().shift()
    P = pd.DataFrame({
        "hammer": (lo_sh >= 2 * body) & (up_sh <= body) & (body > 0.05 * rng) & down,
        "bull_engulfing": (pc < po) & (c > o) & (c >= po) & (o <= pc),
        "piercing": (pc < po) & (c > o) & (o < pc) & (c > (po + pc) / 2) & (c < po),
        "morning_star": (c2 < o2) & ((pc - po).abs() < 0.3 * (c2 - o2).abs()) & (c > o) & (c > (o2 + c2) / 2),
        "shooting_star": (up_sh >= 2 * body) & (lo_sh <= body) & (body > 0.05 * rng) & up,
        "bear_engulfing": (pc > po) & (c < o) & (c <= po) & (o >= pc),
        "dark_cloud": (pc > po) & (c < o) & (o > pc) & (c < (po + pc) / 2) & (c > po),
        "evening_star": (c2 > o2) & ((pc - po).abs() < 0.3 * (c2 - o2).abs()) & (c < o) & (c < (o2 + c2) / 2),
    }, index=d.index).fillna(False)
    score = sum(P[k].astype(float) * v for k, v in CPAT.items()).clip(-1, 1)
    return score, P


def feats(d, nfc):
    c, h, l, v = d.Close, d.High, d.Low, d.Volume
    pc = c.shift()
    atr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1).rolling(14).mean()
    dl = c.diff()
    up, dn = dl.clip(lower=0).rolling(14).mean(), (-dl.clip(upper=0)).rolling(14).mean()
    rsi = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    ema = lambda s, n: s.ewm(span=n, adjust=False).mean()
    macd = ema(c, 12) - ema(c, 26)
    hist = macd - ema(macd, 9)
    s20, s50, s200 = c.rolling(20).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    sd = c.rolling(20).std()
    pb = (c - (s20 - 2 * sd)) / (4 * sd)
    hi20 = h.rolling(20).max().shift()
    hi252 = h.rolling(252, min_periods=120).max()
    vr = v / v.rolling(20).mean()
    cs, P = candles(d)
    S = pd.DataFrame({
        "rsi_mom": ((rsi - 50) / 25).clip(-1, 1),
        "rsi_rev": ((50 - rsi) / 25).clip(-1, 1),
        "macd": np.tanh(hist / atr * 2),
        "trend": ((c > s20).astype(float) + (s20 > s50) + (s50 > s200)) / 1.5 - 1,
        "ma200_dist": np.tanh((c / s200 - 1) * 5),
        "bb_rev": ((0.5 - pb) * 2).clip(-1, 1),
        "bb_break": ((pb - 0.5) * 2).clip(-1, 1),
        "breakout": np.where(c > hi20, 1.0, np.tanh((c / hi20 - 1) * 20)),
        "vol_surge": np.tanh(vr - 1) * np.sign(c.pct_change()),
        "roc10": np.tanh(c.pct_change(10) * 8),
        "near_high": ((c / hi252 - 0.9) * 10).clip(-1, 1),
        "candle": cs,
        "rs": np.tanh((c.pct_change(20) - nfc.pct_change(20)) * 5),
    }, index=d.index).replace([np.inf, -np.inf], np.nan)
    return S, atr, P, (c * v).rolling(20).mean()


# ---------------------------------------------------------------- support / resistance on the horizon's timeframe
def bars_info(d, tf):
    """Group daily bars into the timeframe's bars. J[t] = last COMPLETED bar as of day t."""
    n = len(d)
    gid = np.arange(n) if tf == "D" else pd.factorize(d.index.to_period("W-FRI" if tf == "W" else "M"))[0]
    is_last = np.r_[gid[1:] != gid[:-1], True]
    J = gid - (~is_last).astype(int)
    Hs = pd.Series(d.High.values).groupby(gid).max().values
    Ls = pd.Series(d.Low.values).groupby(gid).min().values
    return J, Hs, Ls, np.flatnonzero(is_last)


def cluster(items, tol, labeled):
    ps, ls, cur = [], [], [items[0]]

    def flush():
        ps.append(sum(x[0] for x in cur) / len(cur))
        if labeled:
            fib = [x[1] for x in cur if x[1].startswith("Fib")]
            ls.append(fib[0] if fib else cur[0][1])
    for x in items[1:]:
        if x[0] - cur[-1][0] < tol:
            cur.append(x)
        else:
            flush()
            cur = [x]
    flush()
    return (ps, ls) if labeled else ps


def level_sets(Hs, Ls, Ab, k, lb, labeled=False, only=None):
    """Per completed bar: sorted support/resistance levels = swing highs/lows + Fibonacci retracements
    and extensions of the latest swing leg, merged when closer than half an ATR."""
    nb = len(Hs)
    rh = pd.Series(Hs).rolling(2 * k + 1, center=True).max().values
    rl = pd.Series(Ls).rolling(2 * k + 1, center=True).min().values
    piv = []
    for i in range(nb):
        if Hs[i] == rh[i]:
            piv.append((i, Hs[i], 1))
        if Ls[i] == rl[i]:
            piv.append((i, Ls[i], -1))
    pidx = [p[0] for p in piv]
    out = [None] * nb
    for j in (range(nb) if only is None else [only]):
        if j < 0 or not Ab[j] > 0:
            continue
        sub = piv[bisect.bisect_left(pidx, j - lb):bisect.bisect_right(pidx, j - k)]
        if not sub:
            continue
        items = [(p, "Swing high" if kd == 1 else "Swing low") for _, p, kd in sub]
        _, pb, kb = sub[-1]
        pa = next((p for _, p, kd in reversed(sub[:-1]) if kd != kb), None)
        if pa is not None and pa != pb:
            if kb == 1:     # up-leg low -> high
                items += [(pb - (pb - pa) * r, f"Fib {r * 100:.1f}% retracement") for r in (.382, .5, .618)]
                items += [(pa + (pb - pa) * e, f"Fib {e * 100:.1f}% extension") for e in (1.272, 1.618)]
            else:           # down-leg high -> low
                items += [(pb + (pa - pb) * r, f"Fib {r * 100:.1f}% retracement") for r in (.382, .5, .618)]
                items += [(pa - (pa - pb) * e, f"Fib {e * 100:.1f}% extension") for e in (1.272, 1.618)]
        items = sorted(x for x in items if x[0] > 0)
        if items:
            out[j] = cluster(items, .5 * Ab[j], labeled)
    return out


def pick_targets(E, risk, cands, side, A, maxa, minrr):
    """First three structural levels that give at least min_rr x risk, nearest first."""
    n = len(E)
    with np.errstate(all="ignore"):
        dist = side * (cands - E[:, None])
        ok = (dist >= minrr * risk[:, None]) & (dist <= maxa * A[:, None])
        cum = np.cumsum(ok, axis=1)
        T = []
        for k in (1, 2, 3):
            m = ok & (cum == k)
            T.append(np.where(m.any(axis=1), cands[np.arange(n), m.argmax(axis=1)], np.nan))
    return np.array(T)


def setups(st, hz):
    """For every day: entry trigger, structural stop, up to 3 structural targets (long and short)."""
    cfg, d = HZ[hz], st["d"]
    n, tf = len(d), cfg["tf"]
    J, Hs, Ls, endpos = bars_info(d, tf)
    A = st["atr"].values * math.sqrt(BPT[tf])
    LS = level_sets(Hs, Ls, A[endpos], cfg["pivot_k"], cfg["lookback"])
    hi, lo, cl = d.High.values, d.Low.values, d.Close.values
    room, sL, sS = np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan)
    aL, bS = np.full((n, 6), np.nan), np.full((n, 6), np.nan)
    mins, pad = cfg.get("min_stop_atr", CFG["min_stop_atr"]), cfg.get("stop_pad_atr", CFG["stop_pad_atr"])
    for t in range(n):
        j = J[t]
        if j < 0 or not (A[t] > 0) or not (hi[t] == hi[t]) or not (cl[t] == cl[t]):
            continue
        arr = LS[j]
        if not arr:
            continue
        a = A[t]
        ic = bisect.bisect_left(arr, cl[t])
        dsup = cl[t] - arr[ic - 1] if ic > 0 else 3 * a
        dres = arr[ic] - cl[t] if ic < len(arr) else 3 * a
        room[t] = math.tanh((dres - dsup) / a)
        i = bisect.bisect_right(arr, hi[t] - mins * a)
        if i > 0:
            sL[t] = arr[i - 1] - pad * a
        c4 = arr[bisect.bisect_right(arr, hi[t]):][:6]
        aL[t, :len(c4)] = c4
        i3 = bisect.bisect_left(arr, lo[t] + mins * a)
        if i3 < len(arr):
            sS[t] = arr[i3] + pad * a
        i4 = bisect.bisect_left(arr, lo[t])
        c5 = arr[max(0, i4 - 6):i4][::-1]
        bS[t, :len(c5)] = c5
    out = dict(room=room, pad=pad)
    with np.errstate(all="ignore"):
        for nm, side, E, s, cand in (("long", 1, hi, sL, aL), ("short", -1, lo, sS, bS)):
            risk = side * (E - s)
            s = np.where((risk > 0) & (risk <= CFG["max_stop_atr"] * A), s, np.nan)
            out[nm] = dict(E=E, stop=s, T=pick_targets(E, np.abs(E - s), cand, side, A, cfg.get("max_target_atr", CFG["max_target_atr"]), st.get("rr", CFG["min_rr"])), A=A)
    return out


def levels_at(st, hz, t):
    """Labelled levels around day t, for explaining a pick."""
    cfg, d = HZ[hz], st["d"]
    J, Hs, Ls, endpos = bars_info(d, cfg["tf"])
    A = st["atr"].values * math.sqrt(BPT[cfg["tf"]])
    j = J[t]
    if j < 0:
        return [], []
    r = level_sets(Hs, Ls, A[endpos], cfg["pivot_k"], cfg["lookback"], True, j)[j]
    return r if r else ([], [])


def label_of(lv, x):
    ps, ls = lv
    if not ps:
        return "level"
    i = int(np.argmin(np.abs(np.array(ps) - x)))
    return ls[i] if abs(ps[i] - x) <= 0.01 * x else "ATR-based level"


# ---------------------------------------------------------------- trade simulation (backtest)
def trade_arrays(d, side, E, stop, T, A, Ne, N):
    """Entry = break of the signal candle (E) within Ne days. Then hold up to N days; stop and target as set."""
    o, h, l, c = (d[k].values for k in ("Open", "High", "Low", "Close"))
    n = len(c)
    idx = np.arange(n)
    ent, fill = np.full(n, -1), np.full(n, np.nan)
    with np.errstate(all="ignore"):
        for j in range(1, Ne + 1):
            sh = lambda a: np.r_[a[j:], np.full(j, np.nan)]
            hj, lj, oj = sh(h), sh(l), sh(o)
            trig = (ent < 0) & ((hj >= E) if side == 1 else (lj <= E))
            ent[trig] = idx[trig] + j
            fill[trig] = np.maximum(oj[trig], E[trig]) if side == 1 else np.minimum(oj[trig], E[trig])
        ee = np.where(ent >= 0, ent, 0)
        risk = side * (fill - stop)
        sv = np.isfinite(stop) & np.isfinite(T[0])
        k3 = lambda: np.zeros((3, n))
        valid, hit, R, hd = np.zeros((3, n), bool), k3(), k3(), k3()
        kind, ret = np.zeros((3, n), np.int8), k3()
        for k in range(3):
            Tk = T[k]
            v = (ent >= 0) & np.isfinite(Tk) & np.isfinite(stop) & (ent + N < n) & (risk > 0) & (side * (Tk - fill) > 0)
            res, xp = np.zeros(n), np.full(n, np.nan)
            for q in range(1, N + 1):
                ix = np.minimum(ee + q, n - 1)
                hq, lq, oq = h[ix], l[ix], o[ix]
                fav, adv = (hq, lq) if side == 1 else (lq, hq)
                ht, hs = side * (fav - Tk) >= 0, side * (stop - adv) >= 0
                new = (res == 0) & (ht | hs) & v
                res[new & hs] = -1
                xp[new & hs] = np.minimum(stop, oq)[new & hs] if side == 1 else np.maximum(stop, oq)[new & hs]
                res[new & ~hs] = 1
                xp[new & ~hs] = Tk[new & ~hs]
                hd[k][new] = q
            cx = c[np.minimum(ee + N, n - 1)]
            xp = np.where(res == 0, cx, xp)
            hd[k] = np.where(res == 0, N, hd[k])
            R[k] = side * (xp - fill) / risk - COST * fill / risk
            hit[k] = (res == 1)
            kind[k] = res
            ret[k] = side * (xp - fill) / fill - COST
            valid[k] = v & np.isfinite(R[k])
    end = np.where(ent >= 0, ent + N, idx + Ne)
    dec = np.where(ent >= 0, ent, idx + Ne)
    return dict(valid=valid, hit=hit.astype(np.float32), R=R.astype(np.float32), hd=hd.astype(np.float32),
                kind=kind, ret=ret.astype(np.float32),
                end=end.astype(np.int32), dec=dec.astype(np.int32), entered=ent >= 0, sv=sv)


def build_panel(F, hz):
    """Stack every stock-day for one horizon: features, setup levels and simulated outcomes."""
    cfg = HZ[hz]
    N, Ne = cfg["days"], cfg["entry_days"]
    cols, syms = [], list(F)
    for sid, t in enumerate(syms):
        st = F[t]
        su = setups(st, hz)
        X = st["S"].copy()
        X["room"] = su["room"]
        Xv = X[FEATS].values.astype(np.float32)
        n = len(Xv)
        good = ~np.isnan(Xv).any(axis=1) & (st["turn"].values >= CFG["min_turnover_cr"] * 1e7)
        rec = dict(t=np.arange(n, dtype=np.int32), sid=np.full(n, sid, np.int16), X=Xv, good=good)
        for nm, side in (("long", 1), ("short", -1)):
            s = su[nm]
            if side == -1 and t not in FNO:
                rec[nm] = dict(valid=np.zeros((3, n), bool), hit=np.zeros((3, n), np.float32),
                               R=np.zeros((3, n), np.float32), hd=np.zeros((3, n), np.float32),
                               kind=np.zeros((3, n), np.int8), ret=np.zeros((3, n), np.float32),
                               end=np.full(n, BIG, np.int32), dec=np.full(n, BIG, np.int32),
                               entered=np.zeros(n, bool), sv=np.zeros(n, bool))
            else:
                rec[nm] = trade_arrays(st["d"], side, s["E"], s["stop"], s["T"], s["A"], Ne, N)
            rec[nm].update(E=s["E"].astype(np.float32), stop=s["stop"].astype(np.float32),
                           T=s["T"].astype(np.float32), A=s["A"].astype(np.float32))
        cols.append(rec)
    P = dict(syms=syms)
    for key in ("t", "sid", "X", "good"):
        P[key] = np.concatenate([c[key] for c in cols])
    for nm in ("long", "short"):
        P[nm] = {k: np.concatenate([c[nm][k] for c in cols], axis=-1) for k in cols[0][nm]}
    return P


# ---------------------------------------------------------------- learning and calibration
def learn(P, pD, w, blend):
    m = P["good"] & P["long"]["valid"][0] & (P["long"]["end"] <= pD - TEST)
    if m.sum() < 3000:
        return w, {}
    X, R = P["X"][m].astype(np.float64), P["long"]["R"][0][m].astype(np.float64)
    Xc, Rc = X - X.mean(0), R - R.mean()
    ic = (Xc * Rc[:, None]).sum(0) / (np.sqrt((Xc ** 2).sum(0)) * np.sqrt((Rc ** 2).sum()) + 1e-12)
    ic = dict(zip(FEATS, ic.tolist()))
    new = norm({f: max(ic[f], 0) + .01 for f in FEATS})
    return norm({f: (1 - blend) * w.get(f, 0.03) + blend * new[f] for f in FEATS}), ic


def calib(P, nm, k, s, pD, sedges=None):
    S = P[nm]
    m = P["good"] & S["valid"][k] & (S["end"] <= pD)
    tr, te = m & (S["end"] <= pD - TEST), m & (P["t"] > pD - TEST)
    if tr.sum() < 2000 or te.sum() < 200:
        return None
    sgn = 1 if nm == "long" else -1
    if sedges is None:
        sedges = np.quantile(s[tr], np.linspace(0, 1, 11)[1:-1])
    with np.errstate(all="ignore"):
        dk = sgn * (S["T"][k] - S["E"]) / S["A"]
    dedges = np.quantile(dk[tr], [1 / 3, 2 / 3])
    ix = np.flatnonzero(m)
    bm = np.searchsorted(sedges, s[ix], "right")
    cm = bm * 3 + np.searchsorted(dedges, dk[ix], "right")
    hit, R = S["hit"][k][ix], S["R"][k][ix]
    kd, rt = S["kind"][k][ix], S["ret"][k][ix]
    trm, tem = tr[ix], te[ix]
    bc = lambda sel, w=None, L=30: np.bincount(cm[sel], weights=None if w is None else w[sel], minlength=L)
    allm = np.ones(len(ix), bool)
    n, h = bc(allm), bc(allm, hit)
    ntr, htr = bc(trm), bc(trm, hit)
    nte, hte, Rte = bc(tem), bc(tem, hit), bc(tem, R)
    p0 = float(hit[trm].mean())
    hh = hit == 1
    hdb = np.bincount(bm[hh], weights=S["hd"][k][ix][hh], minlength=10) / np.maximum(np.bincount(bm[hh], minlength=10), 1)
    top_te, top_tr = tem & (bm >= 7), trm & (bm >= 7)
    summ = dict(n_test=int(top_te.sum()), hit_test=float(hit[top_te].mean()) if top_te.any() else 0.,
                R_test=float(R[top_te].mean()) if top_te.any() else 0.,
                n_train=int(top_tr.sum()), hit_train=float(hit[top_tr].mean()) if top_tr.any() else 0.,
                R_train=float(R[top_tr].mean()) if top_tr.any() else 0.,
                base_hit_test=float(hit[tem].mean()), base_R_test=float(R[tem].mean()),
                stop_test=float((kd[top_te] == -1).mean()) if top_te.any() else 0.,
                none_test=float((kd[top_te] == 0).mean()) if top_te.any() else 0.,
                ret_test=float(rt[top_te].mean()) if top_te.any() else 0.)
    msv = P["good"] & S["sv"] & (S["dec"] <= pD)
    return dict(sedges=sedges, dedges=dedges, p=(h + 20 * p0) / (n + 20), ptr=htr / np.maximum(ntr, 1),
                pte=hte / np.maximum(nte, 1), nte=nte, Rte=Rte / np.maximum(nte, 1), hd=hdb, summ=summ,
                ptrig=float(S["entered"][msv].mean()) if msv.any() else 0.)


def star_rating(p, rr, cr, c):
    s = 1 + ((p - (1 + cr) / (rr + 1)) > .04) + ((p - (1 + cr) / (rr + 1)) > .09) + ((p - (1 + cr) / (rr + 1)) > .15) \
        + ((p - (1 + cr) / (rr + 1)) > .22)
    if c["Rte"] <= 0:
        s = min(s, 2)
    if c["nte"] < 150 or abs(c["ptr"] - c["pte"]) > .10:
        s -= 1
    return int(max(1, s))


# ---------------------------------------------------------------- fundamentals / news
FC = {}


def fund(t):
    if t in FC:
        return FC[t]
    try:
        import yfinance as yf
        i = yf.Ticker(t + ".NS").info
        f = {k: i.get(v) for k, v in dict(roe="returnOnEquity", de="debtToEquity", eg="earningsGrowth",
                                          rg="revenueGrowth", pe="trailingPE", pm="profitMargins").items()}
    except Exception:
        f = None
    FC[t] = f
    return f


def fund_ok(f):
    """Monthly picks need quality: at least 4 of 5 checks (ROE must be known and >= 10%)."""
    if not f or f.get("roe") is None:
        return False
    ok = [f["roe"] >= .10, f["de"] is None or f["de"] <= 150, (f["eg"] or 0) > 0, (f["rg"] or 0) > 0,
          f["pe"] is not None and 0 < f["pe"] <= 80]
    return sum(ok) >= 4 and ok[0]


def news(name):
    import requests
    try:
        q = urllib.parse.quote(f"{name} share")
        r = requests.get(f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en", headers=UA, timeout=15)
        items = ET.fromstring(r.content).findall(".//item")[:3]
        out = [{"t": i.findtext("title"), "d": (i.findtext("pubDate") or "")[5:16]} for i in items]
        for x in out:
            x["flag"] = any(k in x["t"].lower() for k in RISKW)
        return out
    except Exception:
        return []


def regime(nf):
    c = nf.Close.dropna()
    s50, s200 = c.rolling(50).mean().iloc[-1], c.rolling(200).mean().iloc[-1]
    last, roc = c.iloc[-1], c.iloc[-1] / c.iloc[-11] - 1
    if last > s50 > s200:
        st, note = "strong", "Nifty is above its 50-day and 200-day averages."
    elif last < s50 and (s50 < s200 or roc < -.03):
        st, note = "weak", "Nifty is below its 50-day average and the trend is down. Buy picks are reduced, so be selective."
    else:
        st, note = "neutral", "Nifty trend is mixed."
    return dict(state=st, note=note, close=float(last), roc10=float(roc))




# ---------------------------------------------------------------- analysis for one day and one horizon
def analyze_date(P, F, hz, pD, asof, w0, blend, reg, hair, names, sect, fundamentals):
    cfg = HZ[hz]
    w, ic = learn(P, pD, w0, blend)
    if not ic:
        return None
    sc = P["X"] @ np.array([w[f] for f in FEATS], dtype=np.float32)
    rows = np.flatnonzero((P["t"] == pD) & P["good"])
    pad = cfg.get("stop_pad_atr", CFG["stop_pad_atr"])
    allc, diag, bt = [], {}, {}
    for nm, side in (("long", 1), ("short", -1)):
        s = side * sc
        c0 = calib(P, nm, 0, s, pD)
        if c0 is None:
            continue
        cals = [c0] + [calib(P, nm, k, s, pD, c0["sedges"]) for k in (1, 2)]
        bt[nm] = c0["summ"]
        margin = CFG["min_edge"] + (0.03 if (reg["state"] == "weak" and side == 1) or
                                   (reg["state"] == "strong" and side == -1) else 0)
        S_ = P[nm]
        dg = dict(scored=0, bull=0, top=0, setup=0, qualified=0)
        for r in rows:
            sym = P["syms"][P["sid"][r]]
            isidx = sym in INDEXES
            if side == -1 and sym not in FNO:
                continue
            sv = float(s[r])
            b = int(np.searchsorted(c0["sedges"], sv, "right"))
            if not isidx:
                dg["scored"] += 1
                if not sv > 0:
                    continue
                dg["bull"] += 1
                if b < 3:
                    continue
                dg["top"] += 1
            E, stop, A = float(S_["E"][r]), float(S_["stop"][r]), float(S_["A"][r])
            if not (np.isfinite(stop) and np.isfinite(S_["T"][0][r])):
                continue
            if not isidx:
                dg["setup"] += 1
            risk = side * (E - stop)
            tg = []
            for k in range(3):
                Tk = float(S_["T"][k][r])
                if not np.isfinite(Tk) or cals[k] is None:
                    continue
                reward = side * (Tk - E)
                rr, cr = reward / risk, COST * E / risk
                cell = b * 3 + int(np.searchsorted(cals[k]["dedges"], reward / A, "right"))
                p = float(cals[k]["p"][cell]) * hair
                ev = p * rr - (1 - p) - cr
                nte = int(cals[k]["nte"][cell])
                fail = []
                if p - (1 + cr) / (rr + 1) < margin:
                    fail.append("chance too low for the reward")
                if ev < CFG["min_ev"]:
                    fail.append("expected return too small")
                if nte < 30:
                    fail.append("too few similar cases in the test period")
                tg.append(dict(k=k + 1, price=Tk, pct=abs(Tk - E) / E * 100, rr=rr, p=p, ev=ev, ok=not fail,
                               why="; ".join(fail), cr=cr, hd=float(cals[k]["hd"][b]),
                               cs=dict(nte=nte, Rte=float(cals[k]["Rte"][cell]), ptr=float(cals[k]["ptr"][cell]),
                                       pte=float(cals[k]["pte"][cell]))))
            if not tg:
                continue
            okt = [x for x in tg if x["ok"]]
            best = max(okt or tg, key=lambda x: x["ev"])
            allc.append(dict(r=r, sym=sym, side=side, E=E, stop=stop, A=A, risk=risk, tg=tg, best=best, ok=bool(okt),
                             score=sv, ptrig=c0["ptrig"], idx=isidx, fund=None, tier="C"))
        diag[nm] = dg
    # tiers: A = meets the criteria, B = best available to reach the minimum number of picks, C = just missed
    out = []
    for side in (1, -1):
        grp = sorted([c for c in allc if c["side"] == side and not c["idx"]], key=lambda c: (-int(c["ok"]), -c["best"]["ev"]))
        got, rest, nA, tries = [], [], 0, 0
        for c in grp:
            take = (c["ok"] and nA < CFG["max_qualified"]) or (not c["ok"] and len(got) < CFG["min_picks"])
            if take and hz == "m1" and side == 1 and fundamentals:
                tries += 1
                if tries > 60:
                    take = False
                else:
                    c["fund"] = fund(c["sym"])
                    if c["fund"] is None:       # data unavailable: allowed as best-available only, and flagged
                        c["best"]["why"], c["ok"] = "fundamentals could not be checked", False
                    elif not fund_ok(c["fund"]):
                        c["best"]["why"], c["ok"], take = "fundamentals below the quality bar", False, False
            if take:
                c["tier"] = "A" if c["ok"] else "B"
                got.append(c)
                nA += int(c["ok"])
            else:
                rest.append(c)
        diag.setdefault("long" if side == 1 else "short", dict(scored=0, bull=0, top=0, setup=0, qualified=0))["qualified"] = nA
        rest.sort(key=lambda c: -c["best"]["ev"])
        out += got + rest[:CFG["max_near"]]
    missing = []
    for sym in INDEXES:
        cs = [c for c in allc if c["idx"] and c["sym"] == sym]
        if not cs:
            missing.append(sym)
            continue
        c = max(cs, key=lambda c: c["best"]["ev"])
        c["tier"] = "I"
        out.append(c)
    diag["idx_missing"] = missing
    recs = []
    for c in out:
        st, r, side = F[c["sym"]], c["r"], c["side"]
        lv = levels_at(st, hz, pD)
        base = c["stop"] + pad * c["A"] if side == 1 else c["stop"] - pad * c["A"]
        b = c["best"]
        days = max(1, int(math.ceil(b["hd"])))
        pats = [CNAME[k] for k in CNAME if bool(st["P"][k].iloc[pD]) and (CPAT[k] > 0) == (side == 1)]
        ind = sorted([dict(n=f, s=round(float(P["X"][r][i]), 2), w=round(w[f], 3),
                           c=round(side * w[f] * float(P["X"][r][i]), 3)) for i, f in enumerate(FEATS)],
                     key=lambda z: -abs(z["c"]))
        recs.append(dict(
            sym=c["sym"], name=names.get(c["sym"], c["sym"]), sector=sect.get(c["sym"], ""), side=side,
            tier=c["tier"], index=c["idx"], trig=r5(c["E"]), stop=r5(c["stop"]), risk=round(c["risk"], 2),
            stop_src=f"{label_of(lv, base)} {base:.2f}",
            targets=[dict(k=x["k"], price=r5(x["price"]), pct=round(x["pct"], 2), rr=round(x["rr"], 2), p=round(x["p"], 3),
                          ev=round(x["ev"], 3), ok=x["ok"], src=label_of(lv, x["price"])) for x in c["tg"]],
            best=b["k"], ok=c["ok"], why=b["why"], stars=star_rating(b["p"], b["rr"], b["cr"], b["cs"]),
            p=round(b["p"], 3), ev=round(b["ev"], 3), rr=round(b["rr"], 2), days=days,
            by=str(np.busday_offset(pd.Timestamp(asof).date(), 1 + days, roll="forward")),
            ptrig=round(c["ptrig"], 3), candle=", ".join(pats), score=round(c["score"], 3),
            bt=dict(n_test=b["cs"]["nte"], p_test=round(b["cs"]["pte"], 3), p_train=round(b["cs"]["ptr"], 3),
                    R_test=round(b["cs"]["Rte"], 3)), ind=ind, fund=c["fund"]))
    return dict(list=recs, diag=diag, w=w, ic=ic, bt=bt)


# ---------------------------------------------------------------- live tracking and history
def run_trade(raw, nf, date, side, trig, stop, target, Ne, N):
    after = raw[raw.index > pd.Timestamp(date)]
    ent = None
    for j in range(min(Ne, len(after))):
        b = after.iloc[j]
        if (side == 1 and b.High >= trig) or (side == -1 and b.Low <= trig):
            fill = max(b.Open, trig) if side == 1 else min(b.Open, trig)
            ent = j
            break
    if ent is None:
        return {"status": "no_entry"} if len(after) >= Ne else {"status": "open"}
    risk = side * (fill - stop)
    if risk <= 0 or side * (target - fill) <= 0:
        return {"status": "no_entry", "tags": ["gapped past the levels"]}
    hold = after.iloc[ent + 1:ent + 1 + N]
    status, ex, k, gap = "open", None, 0, False
    for k, (ix, b) in enumerate(hold.iterrows(), 1):
        adv, fav = (b.Low, b.High) if side == 1 else (b.High, b.Low)
        if side * (stop - adv) >= 0:
            gap = side * (stop - b.Open) >= 0
            status, ex = "stop", (min(stop, b.Open) if side == 1 else max(stop, b.Open))
            break
        if side * (fav - target) >= 0:
            status, ex = "hit", target
            break
    if status == "open" and len(hold) >= N:
        status, ex, k = "expired", float(hold.Close.iloc[N - 1]), N
    if status == "open":
        return {"status": "open", "entry_actual": round(float(fill), 2), "entered_on": str(after.index[ent].date())}
    tags = []
    if status != "hit":
        span = hold.iloc[:k]
        if gap:
            tags.append("gap through stop")
        if status == "expired":
            tags.append("no follow-through")
        try:
            n2 = nf.loc[span.index]
            if side * (n2.Close.iloc[-1] / n2.Open.iloc[0] - 1) < -.01:
                tags.append("market moved against")
        except Exception:
            pass
        prior = raw.Volume[raw.index <= pd.Timestamp(date)].tail(20).mean()
        if prior and span.Volume.mean() < .8 * prior:
            tags.append("low volume")
        tags = tags or ["stock-specific or noise"]
    return dict(status=status, R=round(float(side * (ex - fill) / risk - COST * fill / risk), 3), held=k,
                closed=str(hold.index[k - 1].date()), exit=round(float(ex), 2), entry_actual=round(float(fill), 2), tags=tags,
                entered_on=str(after.index[ent].date()), ret=round(float((side * (ex - fill) / fill - COST) * 100), 3))


def evaluate(preds, F, nf):
    for p in preds:
        if p["status"] != "open" or p["sym"] not in F:
            continue
        o = run_trade(F[p["sym"]]["raw"], nf, p["date"], p["side"], p["trig"], p["stop"], p["target"], p["Ne"], p["N"])
        if o["status"] != "open":
            p.update(o)


def live_stats(preds):
    stats, hair = {}, {}
    for hz in HZ:
        for side, nm in ((1, "buy"), (-1, "sell")):
            x = [p for p in preds if p["hz"] == hz and p["side"] == side and p["status"] in ("hit", "stop", "expired")]
            ne = sum(1 for p in preds if p["hz"] == hz and p["side"] == side and p["status"] == "no_entry")
            if x or ne:
                stats[f"{hz}_{nm}"] = dict(n=len(x), no_entry=ne,
                                           hit=round(float(np.mean([p["status"] == "hit" for p in x])), 3) if x else 0,
                                           pred=round(float(np.mean([p["p"] for p in x])), 3) if x else 0,
                                           R=round(float(np.mean([p["R"] for p in x])), 3) if x else 0)
        x = [p for p in preds if p["hz"] == hz and p["side"] == 1 and p["status"] in ("hit", "stop", "expired")][-100:]
        if len(x) >= 50:   # live results worse than predicted -> shrink probabilities (never inflate)
            hair[hz] = float(np.clip(np.mean([p["status"] == "hit" for p in x]) / np.mean([p["p"] for p in x]), .7, 1.0))
    return stats, hair


KEEP = ("sym", "name", "side", "tier", "index", "trig", "stop", "risk", "stop_src", "targets", "best", "ok", "why", "stars", "p", "ev",
        "rr", "days", "by", "ptrig", "candle", "score", "bt", "fund", "out")


def slim(p):
    q = {k: p[k] for k in KEEP if k in p}
    q["ind"] = p["ind"][:4]
    return q


def attach(p, D, hz, F, nf):
    if p["sym"] in F:
        cfg = HZ[hz]
        p["out"] = run_trade(F[p["sym"]]["raw"], nf, D, p["side"], p["trig"], p["stop"],
                             p["targets"][p["best"] - 1]["price"], cfg["entry_days"], cfg["days"])


def save_day(D, reg, per_hz, mode, F, nf, slim_caps=True):
    day = dict(asof=str(pd.Timestamp(D).date()), regime=reg, mode=mode, diag={}, picks={})
    for hz, res in per_hz.items():
        day["diag"][hz] = res["diag"]
        lst = [p for p in res["list"] if p.get("index")]
        for side in (1, -1):
            for tier, cap in (("A", 8), ("B", 3), ("C", 4)):
                lst += [p for p in res["list"] if p["side"] == side and p["tier"] == tier and not p.get("index")][:cap]
        for p in lst:
            attach(p, D, hz, F, nf)
        day["picks"][hz] = [slim(p) for p in lst]
    jsave(f"{HIST}/{day['asof']}.json", day)


def refresh_history(F, nf):
    """Re-score saved days whose picks were still open when saved."""
    for fn in sorted(os.listdir(HIST)):
        if fn == "index.json" or not fn.endswith(".json"):
            continue
        h, changed = jload(f"{HIST}/{fn}", None), False
        if not h:
            continue
        for hz, lst in h["picks"].items():
            for p in lst:
                if p.get("out", {}).get("status", "open") == "open":
                    attach(p, h["asof"], hz, F, nf)
                    changed = changed or p["out"]["status"] != "open"
        if changed:
            jsave(f"{HIST}/{fn}", h)


def summarize():
    dates, agg, perday = [], {}, {}
    for fn in sorted(os.listdir(HIST)):
        if fn == "index.json" or not fn.endswith(".json"):
            continue
        h = jload(f"{HIST}/{fn}", None)
        if not h:
            continue
        dates.append(h["asof"])
        perday[h["asof"]] = {}
        for hz, lst in h["picks"].items():
            for p in lst:
                nm = "buy" if p["side"] == 1 else "sell"
                grp = p.get("tier") or ("A" if p["ok"] else "C")
                a = agg.setdefault(hz, {}).setdefault(nm, {}).setdefault(
                    grp, dict(n=0, entered=0, closed=0, hit=0, stop=0, exp=0, no_entry=0, open=0, R=0.0, ret=0.0))
                a["n"] += 1
                o = p.get("out", {})
                st = o.get("status", "open")
                if st == "no_entry":
                    a["no_entry"] += 1
                elif st != "open":
                    a["entered"] += 1
                    a["closed"] += 1
                    a[{"hit": "hit", "stop": "stop", "expired": "exp"}[st]] += 1
                    a["R"] += o["R"]
                    a["ret"] += o.get("ret", 0)
                else:
                    a["open"] += 1
                if grp in ("A", "B", "I"):
                    d = perday[h["asof"]].setdefault(hz, {"buy": 0, "sell": 0})
                    d[nm] += 1
    jsave(f"{HIST}/index.json", dict(dates=dates, summary=agg, perday=perday))


def replay_dates(ref, asof):
    rf, rt = os.environ.get("REPLAY_FROM", "").strip(), os.environ.get("REPLAY_TO", "").strip()
    rd = int(os.environ.get("REPLAY_DAYS") or 0)
    if not (rf or rt or rd):
        return []
    ds = [x for x in ref if x < asof]
    if rf:
        ds = [x for x in ds if x >= pd.Timestamp(rf)]
    if rt:
        ds = [x for x in ds if x <= pd.Timestamp(rt)]
    if not (rf or rt):
        ds = ds[-rd:]
    ds = [x for x in ds[-260:] if ref.get_loc(x) >= 450]
    print("replaying", len(ds), "days", flush=True)
    return ds


# ---------------------------------------------------------------- main
def main():
    global FNO
    u, FNO = universe()
    names, sect = dict(zip(u.Symbol, u["Company Name"])), dict(zip(u.Symbol, u.Industry))
    raw = prices(list(u.Symbol))
    if len(raw) < 20:
        sys.exit("Too little price data downloaded; stopping so nothing wrong is saved")
    nf = nifty_index(raw)
    raw.update(index_frames())
    for k, (_, nm) in INDEXES.items():
        names[k], sect[k] = nm, "Index"
    FNO |= set(INDEXES)
    asof = pd.Series([d.index[-1] for d in raw.values()]).mode()[0]
    ref = pd.DatetimeIndex(sorted(set().union(*[set(d.index) for d in raw.values()])))
    ref = ref[ref <= asof]
    nfc = nf.Close.reindex(ref).ffill()
    F = {}
    for t, d in raw.items():
        dd = d.reindex(ref)
        S, atr, Pc, turn = feats(dd, nfc)
        F[t] = dict(d=dd, raw=d, S=S, atr=atr, P=Pc, turn=turn)
        if t in INDEXES:
            F[t]["turn"] = pd.Series(np.inf, index=ref)
            F[t]["rr"] = CFG["index_min_rr"]
    reg = regime(nf)
    print("asof", asof.date(), "stocks", len(F), "regime", reg["state"], flush=True)

    pf = f"{DATA}/predictions.json"
    preds = jload(pf, [])
    evaluate(preds, F, nf)
    stats, hair = live_stats(preds)
    W = jload(WFILE, {"cur": {}, "hist": []})
    dates = replay_dates(ref, asof)
    past, live = {}, {}
    for hz in HZ:
        P = build_panel(F, hz)
        for D in dates:
            res = analyze_date(P, F, hz, ref.get_loc(D), D, norm(PRIOR[hz]), 1.0, regime(nf[nf.index <= D]), 1.0,
                               names, sect, False)
            if res:
                past.setdefault(D, {})[hz] = res
        w0 = norm({f: (W["cur"].get(hz) or {}).get(f, PRIOR[hz][f]) for f in FEATS})   # old weight files may lack new indicators
        res = analyze_date(P, F, hz, len(ref) - 1, asof, w0, CFG["weight_blend"], reg, hair.get(hz, 1.0), names, sect, True)
        if res:
            live[hz] = res
            W["cur"][hz] = res["w"]
            W["hist"].append(dict(date=str(asof.date()), hz=hz, w={k: round(v, 4) for k, v in res["w"].items()},
                                  ic={k: round(v, 4) for k, v in res["ic"].items()}))
        print(hz, "done", flush=True)
        del P
    W["hist"] = W["hist"][-90:]
    jsave(WFILE, W)
    if not live:
        sys.exit("Not enough history to calibrate; nothing saved")

    syms = {p["sym"] for r in live.values() for p in r["list"]}
    nw = {s: news(names.get(s, s)) for s in sorted(syms)[:90]}
    for r in live.values():
        for p in r["list"]:
            p["news"] = nw.get(p["sym"], [])

    have = {p["id"] for p in preds}
    for hz, r in live.items():
        cfg = HZ[hz]
        for side in (1, -1):
            for p in [p for p in r["list"] if p["side"] == side and p["tier"] in ("A", "B")][:5]:
                pid = f"{asof.date()}|{hz}|{side}|{p['sym']}"
                if pid not in have:
                    preds.append(dict(id=pid, date=str(asof.date()), sym=p["sym"], name=p["name"], hz=hz, side=side,
                                      N=cfg["days"], Ne=cfg["entry_days"], trig=p["trig"], stop=p["stop"],
                                      target=p["targets"][p["best"] - 1]["price"], p=p["p"], stars=p["stars"],
                                      ev=p["ev"], status="open"))
    jsave(pf, preds)
    stats, _ = live_stats(preds)
    jsave(f"{DATA}/live.json", dict(stats=stats, haircut=hair, recent=preds[-150:][::-1]))
    jsave(f"{DATA}/latest.json", dict(
        asof=str(asof.date()), generated=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), regime=reg,
        settings=dict(capital=CFG["capital"], risk_pct=CFG["risk_pct"], cost_pct=CFG["cost_pct"], min_rr=CFG["min_rr"]),
        horizons={k: dict(label=v["label"], days=v["days"], entry_days=v["entry_days"], thresholds=v["thresholds"]) for k, v in HZ.items()},
        weights={hz: {k: round(v, 4) for k, v in r["w"].items()} for hz, r in live.items()},
        diag={hz: r["diag"] for hz, r in live.items()}, bt={hz: r["bt"] for hz, r in live.items()},
        picks={hz: r["list"] for hz, r in live.items()}))
    for D, per in past.items():
        save_day(D, regime(nf[nf.index <= D]), per, "replay", F, nf)
    save_day(asof, reg, live, "live", F, nf)
    refresh_history(F, nf)
    summarize()
    print("saved")


if __name__ == "__main__":
    main()
