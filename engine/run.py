#!/usr/bin/env python3
"""Daily Nifty 500 screener (end-of-day data). Research tool, not financial advice.

Flow: fetch data -> score previous predictions (learning loop) -> re-weight indicators ->
backtest + calibrate probabilities -> pick stocks -> log predictions -> write docs/data/*.json
Set SYNTH=1 to run on random synthetic data (for testing without internet).
"""
import json, os, sys, math, urllib.parse, datetime as dt, xml.etree.ElementTree as ET
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(f"{ROOT}/config/settings.json"))
DATA = f"{ROOT}/docs/data"
WFILE = f"{ROOT}/config/weights.json"
UA = {"User-Agent": "Mozilla/5.0"}
COST = CFG["cost_pct"] / 100
TEST = CFG["test_days"]
SYNTH = bool(os.environ.get("SYNTH"))
REPLAY = bool((os.environ.get("REPLAY_DAYS") or "").strip() not in ("", "0") or os.environ.get("REPLAY_FROM") or os.environ.get("REPLAY_TO"))
HIST = f"{ROOT}/docs/data/history"
os.makedirs(DATA, exist_ok=True)
os.makedirs(HIST, exist_ok=True)

IND = ["rsi_mom", "rsi_rev", "macd", "trend", "ma200_dist", "bb_rev", "bb_break",
       "breakout", "vol_surge", "roc10", "near_high"]
PRIOR = {  # starting weights; they are re-learned every day from backtest results
    "d1": dict(rsi_rev=.2, bb_rev=.15, vol_surge=.15, macd=.1, breakout=.1, roc10=.05, trend=.05,
               rsi_mom=.05, bb_break=.05, near_high=.05, ma200_dist=.05),
    "w1": dict(trend=.15, macd=.15, rsi_mom=.1, breakout=.12, roc10=.1, vol_surge=.1, near_high=.08,
               rsi_rev=.06, bb_rev=.05, bb_break=.05, ma200_dist=.04),
    "m1": dict(trend=.2, ma200_dist=.15, near_high=.15, roc10=.12, macd=.1, breakout=.08, rsi_mom=.08,
               vol_surge=.04, rsi_rev=.03, bb_rev=.02, bb_break=.03),
}
CAP_BUY = {"strong": 5, "neutral": 4, "weak": 2}    # fewer buy picks when the market is weak
CAP_SHORT = {"strong": 2, "neutral": 3, "weak": 5}
RISKW = ("sebi", "probe", "fraud", "downgrade", "penalty", "raid", "default", "resign", "results",
         "earnings", "block deal", "ban", "recall", "lawsuit", "pledge", "auditor")
FNO = set()


def jload(p, d):
    try:
        return json.load(open(p))
    except Exception:
        return d


def jsave(p, o):
    json.dump(o, open(p, "w"), separators=(",", ":"), default=float)


def r5(x):  # round to the 5-paise tick
    return round(round(x / 0.05) * 0.05, 2)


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


# ---------------------------------------------------------------- indicators
def feats(d):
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
    }, index=d.index).replace([np.inf, -np.inf], np.nan)
    return S[IND], atr


def outcome(d, atr, N, up, am, side, cost):
    """Simulate the trade for every past day: enter next open, stop = am*ATR, target = max(up%, 2R)."""
    o, h, l, c = (d[k].values for k in ("Open", "High", "Low", "Close"))
    n = len(c)
    with np.errstate(all="ignore"):
        ent = np.full(n, np.nan); ent[:-1] = o[1:]
        rew = up * ent
        risk = np.minimum(am * atr.values, rew / CFG["min_rr"])
        tgt, stp = ent + side * rew, ent - side * risk
        res, hd = np.zeros(n), np.zeros(n)
        for j in range(1, N + 1):
            hj = np.full(n, np.nan); lj = hj.copy()
            hj[:-j], lj[:-j] = h[j:], l[j:]
            fav, adv = (hj, lj) if side == 1 else (lj, hj)
            ht, hs = side * (fav - tgt) >= 0, side * (stp - adv) >= 0
            new = (res == 0) & (ht | hs)
            res[new & hs] = -1          # if both touched the same day, assume the stop came first
            res[new & ~hs] = 1
            hd[new] = j
        cx = np.full(n, np.nan); cx[:-N] = c[N:]
        R = np.where(res == 1, rew / risk, np.where(res == -1, -1.0, side * (cx - ent) / risk)) - cost * ent / risk
        valid = ~np.isnan(R) & (risk > 0)
        hd = np.where(res == 0, N, hd)
    return pd.DataFrame({"hit": (res == 1).astype(float), "R": R, "hd": hd, "valid": valid}, index=d.index)


# ---------------------------------------------------------------- learning
def norm(w):
    s = sum(w.values())
    return {k: v / s for k, v in w.items()}


def learn(F, hz, cfg, w, blend):
    """Re-weight indicators from how well each one predicted trade outcomes (train period only)."""
    N, am, up = cfg["days"], cfg["atr_mult"], cfg["default_upside"] / 100
    parts = []
    for t, (S, atr, d) in F.items():
        o = outcome(d, atr, N, up, am, 1, COST)
        D = S.join(o[["R", "valid"]])
        parts.append(D[D.valid.astype(bool)].drop(columns="valid").dropna())
    D = pd.concat(parts)
    dates = np.sort(D.index.unique())
    if len(dates) < TEST + N + 150:
        return w, {}
    train = D[D.index < dates[-TEST - N]]
    ic = {i: float(train[i].corr(train.R)) for i in IND}
    new = norm({i: max(ic[i], 0) + 0.01 for i in IND})
    return norm({i: (1 - blend) * w[i] + blend * new[i] for i in IND}), ic


def panel(F, N, up, am, side, w):
    ws = pd.Series(w)
    rows = []
    for t, (S, atr, d) in F.items():
        if side == -1 and t not in FNO:
            continue
        o = outcome(d, atr, N, up, am, side, COST)
        o["score"] = side * (S * ws).sum(axis=1, skipna=False)
        rows.append(o)
    return pd.concat(rows)


def calibrate(P, N):
    """Map score -> empirical chance of reaching target before stop, using decile bins."""
    P = P[P.valid.astype(bool) & P.score.notna()]
    dates = np.sort(P.index.unique())
    if len(P) < 3000 or len(dates) < TEST + N + 100:
        return None
    ts = dates[-TEST]
    tcut = dates[max(np.searchsorted(dates, ts) - N, 0)]
    tr, te = P[P.index < tcut], P[P.index >= ts]
    edges = np.quantile(tr.score, np.linspace(0, 1, 11))[1:-1]
    for df in (P, tr, te):
        df["b"] = np.searchsorted(edges, df.score.values, side="right")
    bins = []
    for b in range(10):
        a, x, y = P[P.b == b], tr[tr.b == b], te[te.b == b]
        hits = a[a.hit == 1]
        bins.append(dict(n=len(a), p=float(a.hit.mean()) if len(a) else 0, ptr=float(x.hit.mean()) if len(x) else 0,
                         pte=float(y.hit.mean()) if len(y) else 0, nte=len(y), Rte=float(y.R.mean()) if len(y) else 0,
                         hd=float(hits.hd.median()) if len(hits) else N))
    top_te, top_tr = te[te.b >= 7], tr[tr.b >= 7]
    summ = dict(n_test=len(top_te), hit_test=float(top_te.hit.mean()), R_test=float(top_te.R.mean()),
                n_train=len(top_tr), hit_train=float(top_tr.hit.mean()), R_train=float(top_tr.R.mean()),
                base_hit_test=float(te.hit.mean()), base_R_test=float(te.R.mean()))
    return dict(edges=edges, bins=bins, summary=summ)


def star_rating(p, rr, cost_r, b):
    edge = p - (1 + cost_r) / (rr + 1)
    s = 1 + (edge > .04) + (edge > .09) + (edge > .15) + (edge > .22)
    if b["Rte"] <= 0:
        s = min(s, 2)
    if b["nte"] < 150 or abs(b["ptr"] - b["pte"]) > .10:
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


# ---------------------------------------------------------------- picks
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


def pick(F, hz, cfg, up, side, w, cal, st, hair, asof, names, sect, fundamentals=True):
    N, am = cfg["days"], cfg["atr_mult"]
    ws = pd.Series(w)
    margin = CFG["min_edge"] + (0.03 if (st == "weak" and side == 1) else 0)
    dg = dict(scored=0, bull=0, top=0, edge=0, ev=0, oos=0, final=0)
    cands = []
    for t, (S, atr, d) in F.items():
        if d.index[-1] != asof or (side == -1 and t not in FNO):
            continue
        s = S.iloc[-1]
        if s.isna().any() or np.isnan(atr.iloc[-1]):
            continue
        dg["scored"] += 1
        score = side * float((s * ws).sum())
        if score <= 0:
            continue
        dg["bull"] += 1
        b = int(np.searchsorted(cal["edges"], score, side="right"))
        if b < 5:
            continue
        dg["top"] += 1
        bs = cal["bins"][b]
        c = float(d.Close.iloc[-1])
        rew = up * c
        risk = min(am * float(atr.iloc[-1]), rew / CFG["min_rr"])
        if risk <= 0 or c - risk <= 0:
            continue
        p = bs["p"] * hair
        rr, cr = rew / risk, COST * c / risk
        ev = p * rr - (1 - p) - cr
        e_ok, v_ok, o_ok = p - (1 + cr) / (rr + 1) >= margin, ev >= CFG["min_ev"], bs["Rte"] > 0
        dg["edge"] += e_ok
        dg["ev"] += e_ok and v_ok
        dg["oos"] += e_ok and v_ok and o_ok
        fail = ([] if e_ok else ["chance too low for the reward"]) + ([] if v_ok else ["expected return too small"]) \
            + ([] if o_ok else ["not profitable in the recent test period"])
        cands.append((ev, t, s, score, b, bs, p, c, risk, rew, rr, cr, fail))
    cands.sort(key=lambda x: -x[0])

    def build(x, ok, why, fo=None):
        ev, t, s, score, b, bs, p, c, risk, rew, rr, cr, _ = x
        days = int(math.ceil(bs["hd"]))
        exp = np.busday_offset(asof.date(), days, roll="forward")
        ind = sorted([dict(n=i, s=round(float(s[i]), 2), w=round(w[i], 3), c=round(side * w[i] * float(s[i]), 3))
                      for i in IND], key=lambda z: -abs(z["c"]))
        return dict(sym=t, name=names.get(t, t), sector=sect.get(t, ""), side=side, entry=r5(c),
                    stop=r5(c - side * risk), target=r5(c + side * rew), rr=round(rr, 2), p=round(p, 3),
                    stars=star_rating(p, rr, cr, bs), ev=round(ev, 3), days=days, by=str(exp), score=round(score, 3),
                    risk=round(risk, 2), reward=round(rew, 2), ind=ind, fund=fo, ok=ok, why=why,
                    bt=dict(n=bs["n"], p_train=round(bs["ptr"], 3), p_test=round(bs["pte"], 3), n_test=bs["nte"],
                            R_test=round(bs["Rte"], 3)))

    cap = min(CFG["max_picks"], (CAP_BUY if side == 1 else CAP_SHORT)[st])
    out, tries = [], 0
    for x in [x for x in cands if not x[-1]]:
        if len(out) >= cap:
            break
        fo = None
        if hz == "m1" and fundamentals:
            tries += 1
            if tries > 40:
                break
            fo = fund(x[1])
            if not fund_ok(fo):
                continue
        out.append(build(x, True, "", fo))
    dg["final"] = len(out)
    near = [build(x, False, "; ".join(x[-1])) for x in [x for x in cands if x[-1]][:3]]
    return out, near, dg


# ---------------------------------------------------------------- live tracking
def evaluate(preds, F, nf):
    for p in preds:
        if p["status"] != "open" or p["sym"] not in F:
            continue
        d = F[p["sym"]][2]
        after = d[d.index > pd.Timestamp(p["date"])]
        if len(after) == 0:
            continue
        side, N, risk, rew = p["side"], p["days"], p["risk"], p["reward"]
        ent = float(after.Open.iloc[0])
        tgt, stp = ent + side * rew, ent - side * risk
        status, ex, k, gap = "open", None, 0, False
        for k, (ix, b) in enumerate(after.iloc[:N].iterrows(), 1):
            adv, fav = (b.Low, b.High) if side == 1 else (b.High, b.Low)
            if side * (stp - adv) >= 0:
                gap = side * (stp - b.Open) >= 0
                status, ex = "stop", (min(stp, b.Open) if side == 1 else max(stp, b.Open))
                break
            if side * (fav - tgt) >= 0:
                status, ex = "hit", tgt
                break
        if status == "open" and len(after) >= N:
            status, ex, k = "expired", float(after.Close.iloc[N - 1]), N
        if status == "open":
            continue
        tags = []
        if status != "hit":
            span = after.iloc[:k]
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
            prior = d.Volume[d.index <= pd.Timestamp(p["date"])].tail(20).mean()
            if prior and span.Volume.mean() < .8 * prior:
                tags.append("low volume")
            tags = tags or ["stock-specific or noise"]
        p.update(status=status, exit=round(float(ex), 2), R=round(float(side * (ex - ent) / risk - COST * ent / risk), 3),
                 held=k, tags=tags, closed=str(after.index[k - 1].date()), entry_actual=round(ent, 2))


def live_stats(preds):
    done = [p for p in preds if p["status"] != "open"]
    stats, hair = {}, {}
    for hz in CFG["horizons"]:
        for side, nm in ((1, "buy"), (-1, "short")):
            x = [p for p in done if p["hz"] == hz and p["side"] == side]
            if not x:
                continue
            hit = np.mean([p["status"] == "hit" for p in x])
            pp = np.mean([p["p"] for p in x])
            stats[f"{hz}_{nm}"] = dict(n=len(x), hit=round(float(hit), 3), pred=round(float(pp), 3),
                                       R=round(float(np.mean([p["R"] for p in x])), 3),
                                       by_star={str(s): [sum(1 for p in x if p["stars"] == s),
                                                         round(float(np.mean([p["status"] == "hit" for p in x if p["stars"] == s])), 3)]
                                                for s in range(1, 6) if any(p["stars"] == s for p in x)})
        x = [p for p in done if p["hz"] == hz and p["side"] == 1][-100:]
        if len(x) >= 50:   # live results worse than predicted -> shrink probabilities (never inflate)
            hair[hz] = float(np.clip(np.mean([p["status"] == "hit" for p in x]) / np.mean([p["p"] for p in x]), .7, 1.0))
    return stats, hair


# ---------------------------------------------------------------- analysis, history, replay
def analyze(F, asof, reg, hair, Wcur, names, sect, blend, fundamentals):
    picks, bt, diag, newW, ics = {}, {}, {}, {}, {}
    for hz, cfg in CFG["horizons"].items():
        w = norm(Wcur.get(hz) or {i: PRIOR[hz].get(i, .03) for i in IND})
        w, ic = learn(F, hz, cfg, w, blend)
        newW[hz], ics[hz] = w, ic
        picks[hz], bt[hz], diag[hz] = {}, {}, {}
        for up in cfg["upsides"]:
            key = f"{up:g}"
            picks[hz][key] = {"buy": [], "short": [], "near_buy": [], "near_short": []}
            bt[hz][key], diag[hz][key] = {}, {}
            for side, nm in ((1, "buy"), (-1, "short")):
                if side == -1 and hz == "m1":
                    continue    # month-long shorts need futures roll and fundamentals checks: not in v1
                P = panel(F, cfg["days"], up / 100, cfg["atr_mult"], side, w)
                cal = calibrate(P, cfg["days"])
                if not cal:
                    continue
                bt[hz][key][nm] = cal["summary"]
                out, near, dg = pick(F, hz, cfg, up / 100, side, w, cal, reg["state"], hair.get(hz, 1.0), asof,
                                     names, sect, fundamentals)
                picks[hz][key][nm], picks[hz][key]["near_" + nm], diag[hz][key][nm] = out, near, dg
        print(hz, "done", flush=True)
    return dict(picks=picks, bt=bt, diag=diag, w=newW, ic=ics)


KEEP = ("sym", "name", "side", "entry", "stop", "target", "rr", "p", "stars", "ev", "days", "by", "score", "risk",
        "reward", "bt", "ok", "why", "fund", "out")


def slim(p):
    q = {k: p[k] for k in KEEP if k in p}
    q["ind"] = p["ind"][:5]
    return q


def attach(p, D, hz, F, nf):
    tmp = dict(p, date=str(pd.Timestamp(D).date()), days=CFG["horizons"][hz]["days"], status="open")
    evaluate([tmp], F, nf)
    p["out"] = {k: tmp[k] for k in ("status", "R", "held", "closed", "exit", "entry_actual", "tags") if k in tmp} \
        if tmp["status"] != "open" else {"status": "open"}


def save_day(D, reg, res, mode, F, nf):
    day = dict(asof=str(pd.Timestamp(D).date()), regime=reg, mode=mode, diag=res["diag"], picks={})
    for hz, ups in res["picks"].items():
        day["picks"][hz] = {}
        for key, lists in ups.items():
            day["picks"][hz][key] = {}
            for nm, lst in lists.items():
                for p in lst:
                    attach(p, D, hz, F, nf)
                day["picks"][hz][key][nm] = [slim(p) for p in lst]
    jsave(f"{HIST}/{day['asof']}.json", day)


def refresh_history(F, nf):
    """Re-score saved days whose picks were still open when saved."""
    for fn in sorted(os.listdir(HIST)):
        if fn == "index.json" or not fn.endswith(".json"):
            continue
        h, changed = jload(f"{HIST}/{fn}", None), False
        if not h:
            continue
        for hz, ups in h["picks"].items():
            for lists in ups.values():
                for lst in lists.values():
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
        for hz, ups in h["picks"].items():
            for key, lists in ups.items():
                for nm in ("buy", "short"):
                    a = agg.setdefault(hz, {}).setdefault(key, {}).setdefault(
                        nm, dict(n=0, closed=0, hit=0, stop=0, exp=0, R=0.0))
                    for p in lists.get(nm, []):
                        a["n"] += 1
                        o = p.get("out", {})
                        st = o.get("status", "open")
                        if st != "open":
                            a["closed"] += 1
                            a[{"hit": "hit", "stop": "stop", "expired": "exp"}[st]] += 1
                            a["R"] += o["R"]
                    if key == f"{CFG['horizons'][hz]['default_upside']:g}":
                        perday[h["asof"]].setdefault(hz, {})[nm] = len(lists.get(nm, []))
    jsave(f"{HIST}/index.json", dict(dates=dates, summary=agg, perday=perday))


def replay(F, nf, asof, names, sect):
    rf, rt = os.environ.get("REPLAY_FROM", "").strip(), os.environ.get("REPLAY_TO", "").strip()
    rd = int(os.environ.get("REPLAY_DAYS") or 0)
    if not (rf or rt or rd):
        return
    ref = max(F.values(), key=lambda v: len(v[2]))[2].index
    ds = [x for x in ref if x < asof]
    if rf:
        ds = [x for x in ds if x >= pd.Timestamp(rf)]
    if rt:
        ds = [x for x in ds if x <= pd.Timestamp(rt)]
    if not (rf or rt):
        ds = ds[-rd:]
    ds = ds[-120:]
    print("replaying", len(ds), "days", flush=True)
    for D in ds:
        if ref.get_loc(D) < 450:
            print("skipped (not enough earlier history):", D.date())
            continue
        Ft = {t: (S.loc[:D], a.loc[:D], d.loc[:D]) for t, (S, a, d) in F.items() if D in d.index}
        reg = regime(nf[nf.index <= D])
        print("replay", D.date(), flush=True)
        res = analyze(Ft, D, reg, {}, {}, names, sect, 1.0, False)
        save_day(D, reg, res, "replay", F, nf)


# ---------------------------------------------------------------- main
def main():
    global FNO
    u, FNO = universe()
    names, sect = dict(zip(u.Symbol, u["Company Name"])), dict(zip(u.Symbol, u.Industry))
    px = prices(list(u.Symbol))
    F = {}
    for t, d in px.items():
        S, atr = feats(d)
        F[t] = (S, atr, d)
    if len(F) < 20:
        sys.exit("Too little price data downloaded; stopping so nothing wrong is saved")
    asof = pd.Series([v[2].index[-1] for v in F.values()]).mode()[0]
    nf = nifty_index(px)
    reg = regime(nf)
    print("asof", asof.date(), "stocks", len(F), "regime", reg["state"], flush=True)

    pf = f"{DATA}/predictions.json"
    preds = jload(pf, [])
    evaluate(preds, F, nf)
    stats, hair = live_stats(preds)

    W = jload(WFILE, {"cur": {}, "hist": []})
    res = analyze(F, asof, reg, hair, W["cur"], names, sect, CFG["weight_blend"], True)
    picks, bt, diag = res["picks"], res["bt"], res["diag"]
    allw = {}
    for hz in CFG["horizons"]:
        W["cur"][hz] = res["w"][hz]
        W["hist"].append(dict(date=str(asof.date()), hz=hz, w={k: round(v, 4) for k, v in res["w"][hz].items()},
                              ic={k: round(v, 4) for k, v in res["ic"][hz].items()}))
        allw[hz] = {k: round(v, 4) for k, v in res["w"][hz].items()}
    W["hist"] = W["hist"][-90:]
    jsave(WFILE, W)

    # news for the picks (flags to watch out for)
    syms = {p["sym"] for hz in picks.values() for k in hz.values() for s in k.values() for p in s}
    nw = {s: news(names.get(s, s)) for s in sorted(syms)[:80]}
    for hz in picks.values():
        for k in hz.values():
            for s in k.values():
                for p in s:
                    p["news"] = nw.get(p["sym"], [])

    # log today's default-target picks so they can be scored later
    have = {p["id"] for p in preds}
    for hz, cfg in CFG["horizons"].items():
        for nm, side in (("buy", 1), ("short", -1)):
            for p in picks[hz][f"{cfg['default_upside']:g}"].get(nm, []):
                pid = f"{asof.date()}|{hz}|{side}|{p['sym']}"
                if pid not in have:
                    preds.append(dict(id=pid, date=str(asof.date()), sym=p["sym"], name=p["name"], hz=hz, side=side,
                                      days=cfg["days"], p=p["p"], stars=p["stars"], entry=p["entry"], stop=p["stop"],
                                      target=p["target"], risk=p["risk"], reward=p["reward"], ev=p["ev"],
                                      ind=[i["n"] for i in p["ind"][:3]], status="open"))
    jsave(pf, preds)
    stats, _ = live_stats(preds)
    jsave(f"{DATA}/live.json", dict(stats=stats, haircut=hair, recent=preds[-150:][::-1]))
    jsave(f"{DATA}/backtest.json", bt)
    jsave(f"{DATA}/latest.json", dict(
        asof=str(asof.date()), generated=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), regime=reg,
        settings=dict(capital=CFG["capital"], risk_pct=CFG["risk_pct"], cost_pct=CFG["cost_pct"], min_rr=CFG["min_rr"]),
        horizons={k: dict(label=v["label"], days=v["days"], upsides=v["upsides"], default=v["default_upside"])
                  for k, v in CFG["horizons"].items()},
        weights=allw, diag=diag, picks=picks))

    replay(F, nf, asof, names, sect)                 # optional: re-run past days (workflow inputs)
    save_day(asof, reg, res, "live", F, nf)          # archive today so you can look back at it later
    refresh_history(F, nf)                           # score saved days as their outcomes become known
    summarize()
    print("saved")


if __name__ == "__main__":
    main()
