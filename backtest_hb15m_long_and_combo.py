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
STRESS_SLIP = float(os.getenv("STRESS_SLIP", "0.0008") or "0.0008")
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


# ---------------- Exact 2026 Fyers NSE Equity Intraday MIS Charges ----------------
def calc_fyers_mis(entry, exit_px, qty, side="LONG", slip_pct=BASE_SLIP):
    if side == "SHORT":
        sell_val, buy_val = entry * qty, exit_px * qty
        gross = (entry - exit_px) * qty
    else:
        buy_val, sell_val = entry * qty, exit_px * qty
        gross = (exit_px - entry) * qty
    turnover = buy_val + sell_val
    brok = min(20.0, 0.0003 * buy_val) + min(20.0, 0.0003 * sell_val)
    stt = 0.00025 * sell_val
    exch_ipft = 0.0000307 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brok + exch_ipft + sebi)
    slip = (entry * qty) * slip_pct
    cost = brok + stt + exch_ipft + sebi + stamp + gst + slip
    return gross - cost, cost


# ---------------- Causal Cache Loader ----------------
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
        d_open=("open", "first"),
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
        d_vol=("volume", "sum"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)
    daily["dma20_prev"] = daily["d_close"].shift(1).rolling(20, min_periods=10).mean()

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


# ---------------- ORB5_PRO SHORT Exact Benchmark ----------------
def run_orb5_pro_short(stock_daily, stock_intraday, all_dates, nifty_lookup, risk_rs=RISK_RS):
    trades = []
    for dt in all_dates:
        n_chg = nifty_lookup.get((dt, 555))
        if n_chg is None or n_chg >= 0.20:
            continue
        cands = []
        for sym, ddf in stock_daily.items():
            if dt not in ddf.index:
                continue
            dr = ddf.loc[dt]
            pc, avg_v5 = dr["prev_close"], dr["v5_avg"]
            if pd.isna(pc) or pd.isna(avg_v5) or float(pc) <= 100.0 or float(avg_v5) <= 0:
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
                if smin[k] > 625:  # 10:30 cutoff
                    break
                if l[k] <= entry:
                    trig_idx = k
                    break
            if trig_idx is not None:
                cands.append((rvol5, int(smin[trig_idx]), sym, entry, sl, sl_pct, bars, trig_idx))

        cands.sort(key=lambda x: (-x[0], x[1]))
        for _, trig_sm, sym, entry, sl, sl_pct, bars, trig_idx in cands[:3]:
            exit_px = float(bars["c"][-1])
            for j in range(trig_idx, len(bars["c"])):
                if bars["h"][j] >= sl:
                    exit_px = sl
                    break
                if bars["smin"][j] >= 915:
                    exit_px = float(bars["c"][j])
                    break
            risk = sl - entry
            max_qty = max(1, int((CAPITAL * MIS_LEV) / entry))
            qty = min(max_qty, max(1, int(risk_rs / risk)))
            net_base, cost_base = calc_fyers_mis(entry, exit_px, qty, side="SHORT", slip_pct=BASE_SLIP)
            net_stress, _ = calc_fyers_mis(entry, exit_px, qty, side="SHORT", slip_pct=STRESS_SLIP)
            trades.append(dict(
                engine="ORB5_SHORT", side="SHORT", date=dt, ym=bars["ym"], smin=trig_sm,
                sym=sym, entry=entry, sl=sl, exit_px=exit_px, risk_sh=risk, sl_pct=sl_pct,
                net_rs=net_base, stress_rs=net_stress, cost_rs=cost_base,
            ))
    return trades


# ---------------- HB_15M LONG Refinement Engine ----------------
def run_hb15m_long(
    stock_daily, stock_intraday, all_dates, nifty_lookup,
    nf_min=-0.20, sl_mode="ATR55", min_atr_pct=2.2, min_rvol=1.8,
    min_body=0.45, require_dma20=False, cutoff_sm=660, max_daily=3, risk_rs=RISK_RS
):
    trades = []
    for dt in all_dates:
        n_chg = nifty_lookup.get((dt, 565))  # 09:25-09:30 candle close
        if n_chg is None or n_chg < nf_min:
            continue

        cands = []
        for sym, ddf in stock_daily.items():
            if dt not in ddf.index:
                continue
            dr = ddf.loc[dt]
            pc, atr14, atr_pct, avg_v15, dma20 = dr["prev_close"], dr["atr14"], dr["atr_pct"], dr["v15_avg"], dr["dma20_prev"]
            if pd.isna(pc) or pd.isna(atr14) or pd.isna(atr_pct) or pd.isna(avg_v15):
                continue
            pc, atr14, atr_pct, avg_v15 = float(pc), float(atr14), float(atr_pct), float(avg_v15)
            if pc <= 100.0 or atr14 <= 0 or avg_v15 <= 0 or atr_pct < min_atr_pct:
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
            if or_rng <= 0 or or_c <= or_o or ((or_c - or_o) / or_rng) < min_body:
                continue

            if require_dma20 and (pd.isna(dma20) or or_c <= float(dma20)):
                continue

            rvol15 = float(np.sum(v[:i_end + 1])) / avg_v15
            if rvol15 < min_rvol:
                continue

            entry = or_h
            if sl_mode == "OR_LO":
                sl = or_l
            elif sl_mode == "ATR55":
                sl = max(or_l, entry - 0.55 * atr14)
            elif sl_mode == "ATR75":
                sl = max(or_l, entry - 0.75 * atr14)
            else:
                sl = or_l

            sl_pct = (entry - sl) / entry * 100.0
            if not (0.75 <= sl_pct <= 3.50):
                continue

            trig_idx = None
            for k in range(i_end + 1, len(c) - 1):
                if smin[k] > cutoff_sm:
                    break
                if h[k] >= entry:
                    trig_idx = k
                    break
            if trig_idx is not None:
                cands.append((rvol15, int(smin[trig_idx]), sym, entry, sl, sl_pct, bars, trig_idx))

        cands.sort(key=lambda x: (-x[0], x[1]))
        for _, trig_sm, sym, entry, sl, sl_pct, bars, trig_idx in cands[:max_daily]:
            exit_px = float(bars["c"][-1])
            for j in range(trig_idx, len(bars["c"])):
                if bars["l"][j] <= sl:
                    exit_px = sl
                    break
                if bars["smin"][j] >= 915:
                    exit_px = float(bars["c"][j])
                    break
            risk = entry - sl
            max_qty = max(1, int((CAPITAL * MIS_LEV) / entry))
            qty = min(max_qty, max(1, int(risk_rs / risk)))
            net_base, cost_base = calc_fyers_mis(entry, exit_px, qty, side="LONG", slip_pct=BASE_SLIP)
            net_stress, _ = calc_fyers_mis(entry, exit_px, qty, side="LONG", slip_pct=STRESS_SLIP)
            trades.append(dict(
                engine="HB15M_LONG", side="LONG", date=dt, ym=bars["ym"], smin=trig_sm,
                sym=sym, entry=entry, sl=sl, exit_px=exit_px, risk_sh=risk, sl_pct=sl_pct,
                net_rs=net_base, stress_rs=net_stress, cost_rs=cost_base,
            ))
    return trades


# ---------------- Performance & Portfolio Evaluators ----------------
def summarize_trades(rows, label):
    if not rows or len(rows) < 25:
        return None
    rdf = pd.DataFrame(rows).sort_values(["date", "smin"]).reset_index(drop=True)
    n = len(rdf)
    arr = rdf["net_rs"].to_numpy(dtype=float)
    s_arr = rdf["stress_rs"].to_numpy(dtype=float)

    def _m(x):
        tot = float(x.sum())
        gp = float(x[x > 0].sum())
        gl = float(-x[x < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(x)
        dd = float(np.max(np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:] - eq))
        return tot, pf, dd

    tot_rs, pf, dd_rs = _m(arr)
    st_rs, _, _ = _m(s_arr)
    wr = float((arr > 0).mean() * 100.0)

    split = int(n * 0.60)
    is_rs, _, _ = _m(arr[:split])
    oos_rs, oos_pf, _ = _m(arr[split:])

    monthly = rdf.groupby("ym")["net_rs"].sum()
    grn_m, tot_m = int((monthly > 0).sum()), int(len(monthly))

    passed = (n >= 40 and tot_rs > 0 and st_rs > 0 and is_rs > 0 and oos_rs > 0 and pf >= 1.25 and oos_pf >= 1.05 and grn_m >= math.ceil(tot_m * 0.70))
    return dict(
        label=label, status="PASS" if passed else "FAIL",
        trades=n, wr=round(wr, 1), sl=round(float(rdf["sl_pct"].median()), 2),
        pf=round(pf, 2), oos_pf=round(oos_pf, 2), green=f"{grn_m}/{tot_m}",
        net_rs=int(round(tot_rs)), stress_rs=int(round(st_rs)),
        dd_rs=int(round(dd_rs)), ret_dd=round(tot_rs / max(dd_rs, 1.0), 2),
        rdf=rdf,
    )


def simulate_dual_portfolio(comb_df, plan_name, mode, orb_param, hb_param, slip_pct=BASE_SLIP):
    equity = CAPITAL
    peak = CAPITAL
    max_dd_rs = 0.0
    max_dd_pct = 0.0
    m_pnl = {}

    for dt, day_grp in comb_df.groupby("date", sort=True):
        day_eq = max(equity, 5000.0)
        ym = str(day_grp["ym"].iloc[0])
        day_net = 0.0
        for _, r in day_grp.iterrows():
            p = orb_param if r["engine"] == "ORB5_SHORT" else hb_param
            if mode == "flat":
                t_risk = p
            else:
                t_risk = max(200.0, min(day_eq * p, CAPITAL * p * 2.5))
            max_qty = max(1, int((day_eq * MIS_LEV) / r["entry"]))
            qty = min(max_qty, max(1, int(t_risk / r["risk_sh"])))
            net_rs, _ = calc_fyers_mis(r["entry"], r["exit_px"], qty, side=r["side"], slip_pct=slip_pct)
            day_net += net_rs

        equity += day_net
        m_pnl[ym] = m_pnl.get(ym, 0.0) + day_net
        if equity > peak:
            peak = equity
        dd_rs = peak - equity
        dd_pct = (dd_rs / peak) * 100.0 if peak > 0 else 0.0
        max_dd_rs = max(max_dd_rs, dd_rs)
        max_dd_pct = max(max_dd_pct, dd_pct)

    net = equity - CAPITAL
    grn = sum(1 for v in m_pnl.values() if v > 0)
    return dict(
        plan=plan_name, trades=len(comb_df), end_eq=int(round(equity)),
        net_rs=int(round(net)), ret_pct=round(net / CAPITAL * 100.0, 1),
        dd_rs=int(round(max_dd_rs)), dd_pct=round(max_dd_pct, 1),
        green=f"{grn}/{len(m_pnl)}", ret_dd=round(net / max(max_dd_rs, 1.0), 2),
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
    print(f"INSTANT MODE: Loaded {len(stock_daily)}/60 stocks ({len(all_dates)} trading days) from {CACHE_DIR}/ (0 API calls)!\n")

    orb_rows = run_orb5_pro_short(stock_daily, stock_intraday, all_dates, nifty_lookup, risk_rs=RISK_RS)
    orb_res = summarize_trades(orb_rows, "BENCH: ORB5_PRO SHORT (OR_HI)")

    variants = [
        ("V01: Baseline (NF>-.20|ATR55|A2.2|RV1.8)",  -0.20, "ATR55", 2.2, 1.8, False, 660),
        ("V02: StructSL (NF>-.20|OR_LO|A2.2|RV1.8)",  -0.20, "OR_LO", 2.2, 1.8, False, 660),
        ("V03: ATR75SL  (NF>-.20|ATR75|A2.2|RV1.8)",  -0.20, "ATR75", 2.2, 1.8, False, 660),
        ("V04: GreenNF  (NF>0.00|ATR55|A2.2|RV1.8)",   0.00, "ATR55", 2.2, 1.8, False, 660),
        ("V05: GreenNF  (NF>0.00|OR_LO|A2.2|RV1.8)",   0.00, "OR_LO", 2.2, 1.8, False, 660),
        ("V06: GreenNF  (NF>0.00|ATR75|A2.2|RV1.8)",   0.00, "ATR75", 2.2, 1.8, False, 660),
        ("V07: BullNF   (NF>+.15|OR_LO|A2.2|RV1.8)",   0.15, "OR_LO", 2.2, 1.8, False, 660),
        ("V08: BullNF   (NF>+.15|ATR55|A2.2|RV1.8)",   0.15, "ATR55", 2.2, 1.8, False, 660),
        ("V09: HighRVOL (NF>0.00|OR_LO|A2.2|RV2.0)",   0.00, "OR_LO", 2.2, 2.0, False, 660),
        ("V10: HighRVOL (NF>0.00|ATR55|A2.2|RV2.0)",   0.00, "ATR55", 2.2, 2.0, False, 660),
        ("V11: DMA20    (NF>0.00|OR_LO|A2.2|DMA20)",   0.00, "OR_LO", 2.2, 1.8, True,  660),
        ("V12: DMA20    (NF>0.00|ATR55|A2.2|DMA20)",   0.00, "ATR55", 2.2, 1.8, True,  660),
        ("V13: DMA20+RV (NF>0.00|OR_LO|RV2.0|DMA20)",  0.00, "OR_LO", 2.2, 2.0, True,  660),
        ("V14: WideBeta (NF>0.00|OR_LO|A2.0|RV1.8)",   0.00, "OR_LO", 2.0, 1.8, False, 660),
        ("V15: UltraBet (NF>0.00|OR_LO|A2.5|RV1.8)",   0.00, "OR_LO", 2.5, 1.8, False, 660),
        ("V16: FastCut  (NF>0.00|OR_LO|10:30 Cut)",    0.00, "OR_LO", 2.2, 1.8, False, 625),
        ("V17: FastCut  (NF>0.00|ATR55|10:30 Cut)",    0.00, "ATR55", 2.2, 1.8, False, 625),
        ("V18: Bull+DMA (NF>+.15|OR_LO|DMA20|RV1.8)",  0.15, "OR_LO", 2.2, 1.8, True,  660),
    ]

    hb_results = []
    for lbl, nfm, slm, atrp, rv, dma, cut in variants:
        rows = run_hb15m_long(
            stock_daily, stock_intraday, all_dates, nifty_lookup,
            nf_min=nfm, sl_mode=slm, min_atr_pct=atrp, min_rvol=rv, require_dma20=dma, cutoff_sm=cut, risk_rs=RISK_RS
        )
        res = summarize_trades(rows, lbl)
        if res:
            hb_results.append(res)

    hb_results.sort(key=lambda x: (0 if x["status"] == "PASS" else 1, -x["ret_dd"], -x["net_rs"]))

    hdr1 = f"{'HB_15M LONG REFINEMENT (₹500 Risk, Fyers MIS)':<43} | {'STAT':<4} | {'TRD':>3} | {'WIN%':>5} | {'SL%':>4} | {'PF':>4} | {'OOS':>4} | {'GRN':>5} | {'NET ₹':>8} | {'STRESS':>8} | {'MAX DD':>6} | {'R/DD':>4}"
    print("=" * len(hdr1))
    print("PART 1 — HB_15M LONG REFINEMENT SWEEP vs ORB5_PRO SHORT BENCHMARK")
    print("=" * len(hdr1))
    print(hdr1)
    print("-" * len(hdr1))
    for r in ([orb_res] if orb_res else []) + hb_results:
        print(
            f"{r['label']:<43} | {r['status']:<4} | {r['trades']:>3} | {r['wr']:>4.1f}% | {r['sl']:>4.2f} | "
            f"{r['pf']:>4.2f} | {r['oos_pf']:>4.2f} | {r['green']:>5} | {r['net_rs']:>+8d} | "
            f"{r['stress_rs']:>+8d} | {r['dd_rs']:>6d} | {r['ret_dd']:>4.2f}"
        )
    print("=" * len(hdr1))

    best_hb = hb_results[0] if hb_results else None
    if orb_res and best_hb:
        orb_df = orb_res["rdf"]
        hb_df = best_hb["rdf"]

        d_orb = orb_df.groupby("date")["net_rs"].sum()
        d_hb = hb_df.groupby("date")["net_rs"].sum()
        common_days = d_orb.index.intersection(d_hb.index)
        both_red = int(((d_orb.reindex(common_days) < 0) & (d_hb.reindex(common_days) < 0)).sum())
        corr = float(d_orb.reindex(common_days).corr(d_hb.reindex(common_days))) if len(common_days) > 5 else 0.0

        print("\n" + "=" * 116)
        print(f"PART 2 — DUAL-ENGINE PORTFOLIO: ORB5_PRO SHORT + {best_hb['label']}")
        print("=" * 116)
        print(
            f"Overlap Check -> ORB Days: {len(d_orb)} | HB15M Days: {len(d_hb)} | "
            f"Common Days: {len(common_days)} | Both Red Same Day: {both_red} | Daily Corr: {corr:+.2f}"
        )

        m_orb = orb_df.groupby("ym")["net_rs"].sum()
        m_hb = hb_df.groupby("ym")["net_rs"].sum()
        all_yms = sorted(set(m_orb.index).union(set(m_hb.index)))
        print("\nMONTH-BY-MONTH BREAKDOWN (₹500 Risk Each, Exact 2026 Fyers Charges):")
        print(f"{'MONTH':<9} | {'ORB5_PRO SHORT':>15} | {'HB_15M LONG':>15} | {'COMBINED NET':>15} | {'STATUS':<6}")
        print("-" * 72)
        c_grn = 0
        for ym in all_yms:
            v1 = float(m_orb.get(ym, 0.0))
            v2 = float(m_hb.get(ym, 0.0))
            tot = v1 + v2
            if tot > 0:
                c_grn += 1
            print(f"{ym:<9} | ₹{v1:>+13,.0f} | ₹{v2:>+13,.0f} | ₹{tot:>+13,.0f} | {'GREEN' if tot > 0 else 'RED'}")
        print("-" * 72)
        print(f"{'TOTAL':<9} | ₹{m_orb.sum():>+13,.0f} | ₹{m_hb.sum():>+13,.0f} | ₹{(m_orb.sum()+m_hb.sum()):>+13,.0f} | {c_grn}/{len(all_yms)} GRN")

        comb_df = pd.concat([orb_df, hb_df], ignore_index=True).sort_values(["date", "smin"]).reset_index(drop=True)
        plans = [
            ("1. ORB Only — Flat ₹500 (2.0%)",              orb_df,  "flat", 500.0, 0.0),
            ("2. Dual Conservative — ₹250 + ₹250 (1%+1%)",  comb_df, "flat", 250.0, 250.0),
            ("3. Dual Smart Split — ORB ₹500 + HB ₹250",    comb_df, "flat", 500.0, 250.0),
            ("4. Dual Balanced — ORB ₹500 + HB ₹500",       comb_df, "flat", 500.0, 500.0),
            ("5. Dual Compounding — 2.0% ORB + 1.5% HB",    comb_df, "pct",  0.020, 0.015),
            ("6. Dual Compounding — 2.0% ORB + 2.0% HB",    comb_df, "pct",  0.020, 0.020),
        ]

        h2 = f"{'PORTFOLIO SIZING PLAN (₹25,000 Start)':<44} | {'TRD':>3} | {'END ₹':>7} | {'NET ₹':>8} | {'RET%':>6} | {'MAX DD':>7} | {'DD%':>5} | {'GRN':>5} | {'R/DD':>4} | {'STRESS₹':>8}"
        print("\n" + "-" * len(h2))
        print(h2)
        print("-" * len(h2))
        p_rows = []
        for pname, df_use, md, op, hp in plans:
            s_base = simulate_dual_portfolio(df_use, pname, md, op, hp, slip_pct=BASE_SLIP)
            s_str = simulate_dual_portfolio(df_use, pname, md, op, hp, slip_pct=STRESS_SLIP)
            s_base["stress_rs"] = s_str["net_rs"]
            p_rows.append(s_base)
            print(
                f"{s_base['plan']:<44} | {s_base['trades']:>3} | {s_base['end_eq']:>7d} | {s_base['net_rs']:>+8d} | "
                f"{s_base['ret_pct']:>+5.1f}% | {s_base['dd_rs']:>7d} | {s_base['dd_pct']:>4.1f}% | {s_base['green']:>5} | "
                f"{s_base['ret_dd']:>4.2f} | {s_base['stress_rs']:>+8d}"
            )
        print("=" * len(h2))

        passed_hb = [r for r in hb_results if r["status"] == "PASS"]
        tg = [
            f"🔥 <b>HB_15M LONG REFINEMENT + DUAL-ENGINE COMBO</b>",
            f"HB_15M Passed: <b>{len(passed_hb)}</b> / {len(hb_results)} | Best: <b>{best_hb['label']}</b>",
            f"   WR {best_hb['wr']}% ({best_hb['trades']} trd) | PF <b>{best_hb['pf']}</b> | OOS <b>{best_hb['oos_pf']}</b> | Grn {best_hb['green']} | Net <b>₹{best_hb['net_rs']:+d}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            "💎 <b>DUAL-ENGINE PORTFOLIO (₹25k Start, ORB5_PRO + Best HB_15M):</b>",
        ]
        for idx in [0, 2, 3, 4]:
            if idx < len(p_rows):
                x = p_rows[idx]
                tg.append(
                    f"• <b>{x['plan']}</b>\n"
                    f"  Net: <b>₹{x['net_rs']:+d}</b> ({x['ret_pct']:+.1f}%) | DD: ₹{x['dd_rs']} ({x['dd_pct']}%) | Grn: {x['green']} | R/DD: <b>{x['ret_dd']}</b>"
                )
        send_telegram("\n".join(tg))


if __name__ == "__main__":
    main()
