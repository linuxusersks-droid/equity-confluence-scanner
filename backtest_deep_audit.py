import math
import os
from datetime import timezone, timedelta

import numpy as np
import pandas as pd
import requests

IST = timezone(timedelta(hours=5, minutes=30))
COLS = ["ts", "open", "high", "low", "close", "volume"]

CACHE_DIR = os.getenv("CACHE_DIR", "bt_cache_5m") or "bt_cache_5m"
CAPITAL = float(os.getenv("CAPITAL", "25000") or "25000")
RISK_RS = float(os.getenv("RISK_RS", "500") or "500")
MIS_LEV = float(os.getenv("MIS_LEV", "5.0") or "5.0")
BASE_SLIP = float(os.getenv("BASE_SLIP", "0.0003") or "0.0003")
SEND_TG = os.getenv("SEND_TG", "1").strip() == "1"

BACKTEST_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL",
    "ITC", "LT", "KOTAKBANK", "AXISBANK", "HINDUNILVR", "BAJFINANCE", "MARUTI",
    "SUNPHARMA", "TATASTEEL", "NTPC", "POWERGRID", "ONGC", "ULTRACEMCO",
    "ASIANPAINT", "TITAN", "M&M", "HCLTECH", "WIPRO", "TECHM", "ADANIENT",
    "ADANIPORTS", "JSWSTEEL", "COALINDIA", "BAJAJFINSV", "NESTLEIND", "DRREDDY",
    "CIPLA", "EICHERMOT", "HEROMOTOCO", "GRASIM", "HINDALCO", "BPCL",
    "INDUSINDBK", "SBILIFE", "HDFCLIFE", "TRENT", "BEL", "DLF", "HAL", "VEDL",
    "PNB", "BANKBARODA", "IRCTC", "ECLERX", "LINDEINDIA", "AMBUJACEM",
    "PERSISTENT", "COFORGE", "POLYCAB", "DIXON", "LUPIN", "TVSMOTOR", "CHOLAFIN",
]


def send_telegram(msg):
    if not SEND_TG:
        return
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
            timeout=15,
        )
        if r.status_code != 200:
            print(f"Telegram HTTP {r.status_code}: {r.text}")
    except Exception as e:
        print(f"Telegram error: {e}")


def calc_mis_net(entry, exit_px, qty, side="SHORT", broker="fyers", slip_pct=BASE_SLIP):
    if side == "SHORT":
        sell_val, buy_val = entry * qty, exit_px * qty
        gross = (entry - exit_px) * qty
    else:
        buy_val, sell_val = entry * qty, exit_px * qty
        gross = (exit_px - entry) * qty
    turnover = buy_val + sell_val
    if broker == "groww":
        brok = min(20.0, max(5.0, 0.0010 * buy_val)) + min(20.0, max(5.0, 0.0010 * sell_val))
    else:
        brok = min(20.0, 0.0003 * buy_val) + min(20.0, 0.0003 * sell_val)
    stt = 0.00025 * sell_val
    exch_ipft = 0.0000307 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brok + exch_ipft + sebi)
    slip = (entry * qty) * slip_pct
    cost = brok + stt + exch_ipft + sebi + stamp + gst + slip
    return gross - cost, cost


def load_cached_csv(sym):
    path = os.path.join(CACHE_DIR, f"{sym.replace('&', '_AND_').replace('/', '_')}.csv.gz")
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path)
        return df if len(df) > 200 else None
    except Exception:
        return None


def prepare_stock_data(raw_df):
    if raw_df is None or raw_df.empty:
        return None, None
    df = raw_df[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["ym"] = t.dt.strftime("%Y-%m")
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    if df.empty:
        return None, None

    daily = df.groupby("date").agg(
        ym=("ym", "first"),
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)

    tr = pd.concat([
        daily["d_high"] - daily["d_low"],
        (daily["d_high"] - daily["prev_close"]).abs(),
        (daily["d_low"] - daily["prev_close"]).abs(),
    ], axis=1).max(axis=1)
    daily["atr14"] = tr.shift(1).rolling(14, min_periods=7).mean()
    daily["atr_pct"] = (daily["atr14"] / daily["prev_close"].replace(0, np.nan)) * 100.0

    for cp_sm, col in [(555, "v5_avg"), (565, "v15_avg")]:
        cv_cp = df[df["smin"] <= cp_sm].groupby("date")["volume"].sum()
        daily[col] = cv_cp.shift(1).rolling(14, min_periods=5).mean()

    by_day = {}
    for dt, grp in df.groupby("date"):
        by_day[dt] = dict(
            ym=str(grp["ym"].iloc[0]),
            o=grp["open"].to_numpy(dtype=float),
            h=grp["high"].to_numpy(dtype=float),
            l=grp["low"].to_numpy(dtype=float),
            c=grp["close"].to_numpy(dtype=float),
            v=grp["volume"].to_numpy(dtype=float),
            smin=grp["smin"].to_numpy(dtype=int),
        )
    return daily, by_day


def run_orb5_beta(stock_daily, stock_intraday, all_dates, nifty_lookup, min_atr=0.0, max_atr=99.0, nf_max=0.20, risk_rs=RISK_RS):
    trades = []
    for dt in all_dates:
        n_chg = nifty_lookup.get((dt, 555))
        if n_chg is None or n_chg >= nf_max:
            continue
        cands = []
        for sym, ddf in stock_daily.items():
            if dt not in ddf.index:
                continue
            dr = ddf.loc[dt]
            pc, avg_v5, atr_pct = dr["prev_close"], dr["v5_avg"], dr["atr_pct"]
            if pd.isna(pc) or pd.isna(avg_v5) or float(pc) <= 100.0 or float(avg_v5) <= 0:
                continue
            if min_atr > 0.0 or max_atr < 99.0:
                if pd.isna(atr_pct) or not (min_atr <= float(atr_pct) < max_atr):
                    continue
            bars = stock_intraday[sym].get(dt)
            if bars is None or len(bars["c"]) < 15 or bars["smin"][0] != 555:
                continue
            o, h, l, c, v, smin = bars["o"], bars["h"], bars["l"], bars["c"], bars["v"], bars["smin"]
            rvol5 = float(v[0]) / float(avg_v5)
            or_rng = float(h[0] - l[0])
            if rvol5 < 2.0 or c[0] >= o[0] or or_rng <= 0 or ((o[0] - c[0]) / or_rng) < 0.45:
                continue
            entry, sl = float(l[0]), float(h[0])
            sl_pct = (sl - entry) / entry * 100.0
            if not (0.40 <= sl_pct <= 3.50):
                continue
            trig_idx = None
            for k in range(1, len(c) - 1):
                if smin[k] > 625:
                    break
                if l[k] <= entry:
                    trig_idx = k
                    break
            if trig_idx is not None:
                cands.append((rvol5, int(smin[trig_idx]), sym, entry, sl, sl_pct, float(atr_pct) if pd.notna(atr_pct) else 0.0, bars, trig_idx))

        cands.sort(key=lambda x: (-x[0], x[1]))
        used_margin = 0.0
        for _, trig_sm, sym, entry, sl, sl_pct, apct, bars, trig_idx in cands[:3]:
            exit_px = float(bars["c"][-1])
            for j in range(trig_idx, len(bars["c"])):
                if bars["h"][j] >= sl:
                    exit_px = sl
                    break
                if bars["smin"][j] >= 915:
                    exit_px = float(bars["c"][j])
                    break
            risk = sl - entry
            rem_margin = max(0.0, CAPITAL - used_margin)
            max_qty = int((rem_margin * MIS_LEV) / entry)
            if max_qty < 1:
                continue
            qty = min(max_qty, max(1, int(risk_rs / risk)))
            used_margin += (entry * qty) / MIS_LEV
            fy_net, _ = calc_mis_net(entry, exit_px, qty, side="SHORT", broker="fyers")
            gr_net, _ = calc_mis_net(entry, exit_px, qty, side="SHORT", broker="groww")
            trades.append(dict(
                engine="ORB5_SHORT", date=dt, ym=bars["ym"], smin=trig_sm, sym=sym,
                atr_pct=apct, sl_pct=sl_pct, margin=(entry * qty) / MIS_LEV,
                fy_net=fy_net, gr_net=gr_net,
            ))
    return trades


def run_hb15m_v10(stock_daily, stock_intraday, all_dates, nifty_lookup, nf_min=0.0, risk_rs=RISK_RS, orb_margin_by_day=None):
    trades = []
    orb_margin_by_day = orb_margin_by_day or {}
    for dt in all_dates:
        n_chg = nifty_lookup.get((dt, 565))
        if n_chg is None or n_chg < nf_min:
            continue
        cands = []
        for sym, ddf in stock_daily.items():
            if dt not in ddf.index:
                continue
            dr = ddf.loc[dt]
            pc, atr14, atr_pct, avg_v15 = dr["prev_close"], dr["atr14"], dr["atr_pct"], dr["v15_avg"]
            if pd.isna(pc) or pd.isna(atr14) or pd.isna(atr_pct) or pd.isna(avg_v15):
                continue
            pc, atr14, atr_pct, avg_v15 = float(pc), float(atr14), float(atr_pct), float(avg_v15)
            if pc <= 100.0 or atr14 <= 0 or avg_v15 <= 0 or atr_pct < 2.2:
                continue
            bars = stock_intraday[sym].get(dt)
            if bars is None or len(bars["c"]) < 15:
                continue
            o, h, l, c, v, smin = bars["o"], bars["h"], bars["l"], bars["c"], bars["v"], bars["smin"]
            matches = np.where(smin == 565)[0]
            if len(matches) == 0:
                continue
            i_end = int(matches[0])
            if i_end >= len(c) - 3:
                continue
            or_o, or_c = float(o[0]), float(c[i_end])
            or_h, or_l = float(np.max(h[:i_end + 1])), float(np.min(l[:i_end + 1]))
            or_rng = or_h - or_l
            if or_rng <= 0 or or_c <= or_o or ((or_c - or_o) / or_rng) < 0.45:
                continue
            rvol15 = float(np.sum(v[:i_end + 1])) / avg_v15
            if rvol15 < 2.0:
                continue
            entry = or_h
            sl = max(or_l, entry - 0.55 * atr14)
            sl_pct = (entry - sl) / entry * 100.0
            if not (0.75 <= sl_pct <= 3.50):
                continue
            trig_idx = None
            for k in range(i_end + 1, len(c) - 1):
                if smin[k] > 660:
                    break
                if h[k] >= entry:
                    trig_idx = k
                    break
            if trig_idx is not None:
                cands.append((rvol15, int(smin[trig_idx]), sym, entry, sl, sl_pct, atr_pct, bars, trig_idx))

        cands.sort(key=lambda x: (-x[0], x[1]))
        used_margin = orb_margin_by_day.get(dt, 0.0)
        for _, trig_sm, sym, entry, sl, sl_pct, apct, bars, trig_idx in cands[:3]:
            exit_px = float(bars["c"][-1])
            for j in range(trig_idx, len(bars["c"])):
                if bars["l"][j] <= sl:
                    exit_px = sl
                    break
                if bars["smin"][j] >= 915:
                    exit_px = float(bars["c"][j])
                    break
            risk = entry - sl
            rem_margin = max(0.0, CAPITAL - used_margin)
            max_qty = int((rem_margin * MIS_LEV) / entry)
            if max_qty < 1:
                continue
            qty = min(max_qty, max(1, int(risk_rs / risk)))
            used_margin += (entry * qty) / MIS_LEV
            fy_net, _ = calc_mis_net(entry, exit_px, qty, side="LONG", broker="fyers")
            gr_net, _ = calc_mis_net(entry, exit_px, qty, side="LONG", broker="groww")
            trades.append(dict(
                engine="HB15M_V10", date=dt, ym=bars["ym"], smin=trig_sm, sym=sym,
                atr_pct=apct, sl_pct=sl_pct, margin=(entry * qty) / MIS_LEV,
                fy_net=fy_net, gr_net=gr_net,
            ))
    return trades


def summarize(rows, label):
    if not rows:
        return None
    df = pd.DataFrame(rows).sort_values(["date", "smin"]).reset_index(drop=True)
    n = len(df)
    fy = df["fy_net"].to_numpy(dtype=float)
    gr = df["gr_net"].to_numpy(dtype=float)

    def _m(x):
        tot = float(x.sum())
        gp = float(x[x > 0].sum())
        gl = float(-x[x < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(x)
        dd = float(np.max(np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:] - eq))
        return tot, pf, dd

    fy_tot, fy_pf, fy_dd = _m(fy)
    gr_tot, _, _ = _m(gr)
    split = int(n * 0.60)
    _, fy_oos, _ = _m(fy[split:])
    wr = float((fy > 0).mean() * 100.0)
    m_fy = df.groupby("ym")["fy_net"].sum()
    grn = f"{int((m_fy > 0).sum())}/{len(m_fy)}"

    fy_sorted = np.sort(fy)
    no_top3 = float(fy_sorted[:-3].sum()) if n > 3 else 0.0
    no_top5 = float(fy_sorted[:-5].sum()) if n > 5 else 0.0

    return dict(
        label=label, trd=n, wr=round(wr, 1), pf=round(fy_pf, 2), oos=round(fy_oos, 2),
        grn=grn, fy_net=int(round(fy_tot)), gr_net=int(round(gr_tot)),
        dd=int(round(fy_dd)), rdd=round(fy_tot / max(fy_dd, 1.0), 2),
        no_top3=int(round(no_top3)), no_top5=int(round(no_top5)), df=df,
    )


def main():
    nraw = load_cached_csv("NIFTY50")
    if nraw is None:
        raise RuntimeError(f"Cache missing in {CACHE_DIR}/.")
    nifty_daily, nifty_intraday = prepare_stock_data(nraw)

    nifty_lookup = {}
    for dt, bars in nifty_intraday.items():
        if dt not in nifty_daily.index or pd.isna(nifty_daily.loc[dt, "prev_close"]):
            continue
        pc = float(nifty_daily.loc[dt, "prev_close"])
        for sm, cl in zip(bars["smin"], bars["c"]):
            nifty_lookup[(dt, int(sm))] = (float(cl) - pc) / pc * 100.0

    stock_daily, stock_intraday = {}, {}
    for sym in BACKTEST_SYMBOLS:
        raw = load_cached_csv(sym)
        ddf, idict = prepare_stock_data(raw)
        if ddf is not None and idict:
            stock_daily[sym] = ddf
            stock_intraday[sym] = idict

    all_dates = sorted(nifty_daily.index.tolist())
    print(f"INSTANT MODE: Loaded {len(stock_daily)}/60 stocks ({len(all_dates)} days, 0 API calls)\n")

    # PART 1: ORB5_PRO SHORT BETA SWEEP
    orb_configs = [
        ("ORB5_PRO | ALL 60 (Baseline, No Beta Filter)", 0.0, 99.0),
        ("ORB5_PRO | ATR% >= 1.5% (Drop Ultra-Slow)",    1.5, 99.0),
        ("ORB5_PRO | ATR% >= 1.8% (Drop Slow Def.)",     1.8, 99.0),
        ("ORB5_PRO | ATR% >= 2.0% (Mid+High Beta)",      2.0, 99.0),
        ("ORB5_PRO | ATR% >= 2.2% (Same as HB_15M)",     2.2, 99.0),
        ("ORB5_PRO | ATR% >= 2.5% (Ultra High-Beta)",    2.5, 99.0),
        ("ORB5_PRO | ONLY LOW-BETA (ATR% < 2.2%)",       0.0,  2.2),
    ]
    h1 = f"{'PART 1 — ORB5_PRO SHORT BETA SWEEP (₹500 Risk)':<46} | {'TRD':>3} | {'WIN%':>5} | {'PF':>4} | {'OOS':>4} | {'GRN':>5} | {'FYERS ₹':>8} | {'GROWW ₹':>8} | {'DD ₹':>5} | {'R/DD':>4} | {'NoTop3':>7}"
    print("=" * len(h1))
    print(h1)
    print("-" * len(h1))
    for lbl, mn, mx in orb_configs:
        rows = run_orb5_beta(stock_daily, stock_intraday, all_dates, nifty_lookup, min_atr=mn, max_atr=mx)
        s = summarize(rows, lbl)
        if s:
            print(
                f"{s['label']:<46} | {s['trd']:>3} | {s['wr']:>4.1f}% | {s['pf']:>4.2f} | {s['oos']:>4.2f} | "
                f"{s['grn']:>5} | {s['fy_net']:>+8d} | {s['gr_net']:>+8d} | {s['dd']:>5d} | {s['rdd']:>4.2f} | {s['no_top3']:>+7d}"
            )
    print("=" * len(h1))

    # PART 2: HB_15M LONG (V10) OUTLIER / JACKKNIFE AUDIT
    hb500 = summarize(run_hb15m_v10(stock_daily, stock_intraday, all_dates, nifty_lookup, nf_min=0.0, risk_rs=500.0), "HB_15M V10 (₹500 Risk, NF > 0.00%)")
    hb250 = summarize(run_hb15m_v10(stock_daily, stock_intraday, all_dates, nifty_lookup, nf_min=0.0, risk_rs=250.0), "HB_15M V10 (₹250 Risk, NF > 0.00%)")
    hb_excl = summarize(run_hb15m_v10(stock_daily, stock_intraday, all_dates, nifty_lookup, nf_min=0.10, risk_rs=500.0), "HB_15M V10 (₹500 Risk, NF > +0.10% Non-Overlap)")

    print("\n" + "=" * len(h1))
    print("PART 2 — HB_15M LONG (V10) OUTLIER / JACKKNIFE TEST & BROKER REALITY")
    print("=" * len(h1))
    for s in [hb500, hb250, hb_excl]:
        if s:
            print(
                f"{s['label']:<46} | {s['trd']:>3} | {s['wr']:>4.1f}% | {s['pf']:>4.2f} | {s['oos']:>4.2f} | "
                f"{s['grn']:>5} | {s['fy_net']:>+8d} | {s['gr_net']:>+8d} | {s['dd']:>5d} | {s['rdd']:>4.2f} | {s['no_top3']:>+7d}"
            )
    if hb500:
        top5 = hb500["df"].sort_values("fy_net", ascending=False).head(5)
        print("\nTop 5 Biggest Winning Trades in HB_15M V10 (₹500 Risk):")
        for _, r in top5.iterrows():
            print(f"  {r['date']} | {r['sym']:<12} | ATR% {r['atr_pct']:.2f}% | SL {r['sl_pct']:.2f}% | Fyers Net: ₹{r['fy_net']:+,.0f}")
        print(f"  -> Without Top-3 Trades: ₹{hb500['no_top3']:+d} | Without Top-5 Trades: ₹{hb500['no_top5']:+d}")
    print("=" * len(h1))

    # PART 3: HARD ₹25,000 MARGIN CAP (FYERS vs GROWW)
    orb_clean = run_orb5_beta(stock_daily, stock_intraday, all_dates, nifty_lookup, nf_max=0.20, risk_rs=500.0)
    orb_mrg = pd.DataFrame(orb_clean).groupby("date")["margin"].sum().to_dict() if orb_clean else {}
    hb_mrg_500 = run_hb15m_v10(stock_daily, stock_intraday, all_dates, nifty_lookup, nf_min=0.0, risk_rs=500.0, orb_margin_by_day=orb_mrg)
    hb_mrg_250 = run_hb15m_v10(stock_daily, stock_intraday, all_dates, nifty_lookup, nf_min=0.0, risk_rs=250.0, orb_margin_by_day=orb_mrg)

    c_500 = summarize(orb_clean + hb_mrg_500, "HARD-MARGIN DUAL: ORB ₹500 + HB ₹500")
    c_250 = summarize(orb_clean + hb_mrg_250, "HARD-MARGIN DUAL: ORB ₹500 + HB ₹250")
    c_orb = summarize(orb_clean,              "HARD-MARGIN SOLO: ORB ₹500 ONLY")

    print("\n" + "=" * len(h1))
    print("PART 3 — EXACT ₹25,000 HARD MARGIN CAP (NO OVER-LEVERAGING ON OVERLAP DAYS)")
    print("=" * len(h1))
    for s in [c_orb, c_250, c_500]:
        if s:
            print(
                f"{s['label']:<46} | {s['trd']:>3} | {s['wr']:>4.1f}% | {s['pf']:>4.2f} | {s['oos']:>4.2f} | "
                f"{s['grn']:>5} | {s['fy_net']:>+8d} | {s['gr_net']:>+8d} | {s['dd']:>5d} | {s['rdd']:>4.2f} | {s['no_top3']:>+7d}"
            )
    print("=" * len(h1))

    if hb500 and c_orb and c_500:
        tg = [
            "🔍 <b>DEEP RISK &amp; BETA AUDIT COMPLETE</b>",
            f"• <b>HB_15M V10 (₹500)</b>: Fyers <b>₹{hb500['fy_net']:+d}</b> | Groww <b>₹{hb500['gr_net']:+d}</b> | NoTop3: <b>₹{hb500['no_top3']:+d}</b>",
            f"• <b>Solo ORB5_PRO (₹500)</b>: Fyers <b>₹{c_orb['fy_net']:+d}</b> | Groww <b>₹{c_orb['gr_net']:+d}</b> | NoTop3: <b>₹{c_orb['no_top3']:+d}</b>",
            f"• <b>Hard-Margin Dual (500+500)</b>: Fyers <b>₹{c_500['fy_net']:+d}</b> | Groww <b>₹{c_500['gr_net']:+d}</b> | DD ₹{c_500['dd']}",
        ]
        send_telegram("\n".join(tg))


if __name__ == "__main__":
    main()
