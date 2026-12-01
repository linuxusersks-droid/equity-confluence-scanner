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
RISK_RS = float(os.getenv("RISK_RS", "250") or "250")
MIS_LEVERAGE = float(os.getenv("MIS_LEVERAGE", "5.0") or "5.0")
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


# ---------------- Exact 2026 Fyers / NSE Equity Intraday Charges ----------------
def calc_real_mis_pnl(entry, exit_px, qty, slip_pct=0.0005):
    sell_val = entry * qty
    buy_val = exit_px * qty
    turnover = sell_val + buy_val

    brok = min(20.0, 0.0003 * sell_val) + min(20.0, 0.0003 * buy_val)
    stt = 0.00025 * sell_val
    exch_ipft = 0.000031 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brok + exch_ipft)
    slip = sell_val * slip_pct

    gross = (entry - exit_px) * qty
    total_cost = brok + stt + exch_ipft + sebi + stamp + gst + slip
    return gross - total_cost, total_cost


# ---------------- Causal Feature Preparation ----------------
def load_cached_csv(sym):
    path = os.path.join(CACHE_DIR, f"{sym.replace('&', '_AND_').replace('/', '_')}.csv.gz")
    if not os.path.exists(path):
        return None
    try:
        df = pd.read_csv(path)
        return df if len(df) > 200 else None
    except Exception:
        return None


def prepare_df(raw_df):
    if raw_df is None or raw_df.empty:
        return None
    df = raw_df[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["ym"] = t.dt.strftime("%Y-%m")
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    if df.empty:
        return None

    df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
    df["vol_ma20"] = df["volume"].shift(1).rolling(20, min_periods=10).mean()

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    v = df["volume"].astype(float)
    df["cumvol"] = v.groupby(df["date"]).cumsum()
    df["vwap"] = (tp * v).groupby(df["date"]).cumsum() / df["cumvol"].replace(0, np.nan)

    daily = df.groupby("date").agg(
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
        d_vol=("volume", "sum"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)
    daily["pdl"] = daily["d_low"].shift(1)
    daily["avg10_dvol"] = daily["d_vol"].shift(1).rolling(10, min_periods=5).mean()

    tr = pd.concat([
        daily["d_high"] - daily["d_low"],
        (daily["d_high"] - daily["prev_close"]).abs(),
        (daily["d_low"] - daily["prev_close"]).abs(),
    ], axis=1).max(axis=1)
    daily["atr14"] = tr.shift(1).rolling(14, min_periods=7).mean()

    v5 = df[df["smin"] == 555].groupby("date")["volume"].sum()
    daily["avg14_v5"] = v5.shift(1).rolling(14, min_periods=5).mean()

    return df.merge(
        daily[["prev_close", "pdl", "avg10_dvol", "atr14", "avg14_v5"]],
        left_on="date", right_index=True, how="left",
    )


def build_nifty_lookup(ndf):
    lookup = {}
    if ndf is None or ndf.empty:
        return lookup
    for dt, grp in ndf.groupby("date"):
        pc = grp["prev_close"].iloc[0]
        if pd.isna(pc) or float(pc) <= 0:
            continue
        pc = float(pc)
        for sm, cl in zip(grp["smin"].to_numpy(), grp["close"].to_numpy()):
            lookup[(dt, int(sm))] = (float(cl) - pc) / pc * 100.0
    return lookup


# ---------------- Conservative Intrabar Exit Simulator ----------------
def simulate_short_exit(entry, sl, target_r, highs, lows, closes, smins, start_idx, exit_smin=915):
    risk = sl - entry
    if risk <= 0:
        return None
    target = (entry - target_r * risk) if isinstance(target_r, (int, float)) else None
    exit_price = None
    exit_reason = "EOD"

    for j in range(start_idx, len(closes)):
        sm = int(smins[j])
        hi, lo, cl = float(highs[j]), float(lows[j]), float(closes[j])
        if hi >= sl:
            exit_price, exit_reason = sl, "SL"
            break
        if target is not None and lo <= target:
            exit_price, exit_reason = target, "TGT"
            break
        if sm >= exit_smin:
            exit_price, exit_reason = cl, "EOD"
            break

    if exit_price is None:
        exit_price = float(closes[-1])
    return dict(exit_price=exit_price, exit_reason=exit_reason, risk_pct=(risk / entry) * 100.0)


# ---------------- Signal Scanner: Proven (ORB + VWAP C) + Rasta A (3 Bounce-Sells) ----------------
def scan_all_signals(sym, df, nifty_lookup):
    out = []
    if df is None or df.empty:
        return out

    for dt, grp in df.groupby("date"):
        grp = grp.reset_index(drop=True)
        if len(grp) < 15:
            continue

        pc = grp["prev_close"].iloc[0]
        pdl = grp["pdl"].iloc[0]
        avg10_v = grp["avg10_dvol"].iloc[0]
        atr14 = grp["atr14"].iloc[0]
        avg_v5 = grp["avg14_v5"].iloc[0]
        if pd.isna(pc) or float(pc) <= 100.0:
            continue

        pc = float(pc)
        pdl = float(pdl) if pd.notna(pdl) else 0.0
        avg10_v = float(avg10_v) if pd.notna(avg10_v) else 0.0
        atr14 = float(atr14) if pd.notna(atr14) else 0.0
        avg_v5 = float(avg_v5) if pd.notna(avg_v5) else 0.0
        ym = str(grp["ym"].iloc[0])

        o = grp["open"].to_numpy(dtype=float)
        h = grp["high"].to_numpy(dtype=float)
        l = grp["low"].to_numpy(dtype=float)
        c = grp["close"].to_numpy(dtype=float)
        v = grp["volume"].to_numpy(dtype=float)
        vw = grp["vwap"].to_numpy(dtype=float)
        cv = grp["cumvol"].to_numpy(dtype=float)
        ema20 = grp["ema20"].to_numpy(dtype=float)
        smin = grp["smin"].to_numpy(dtype=int)

        day_open = o[0]
        orb_lo = l[0]

        # 1. PROVEN: ORB5_PRO SHORT (Exact Live Rules: OR_HI & ATR45_CAP)
        if smin[0] == 555 and avg_v5 > 0:
            nf0 = nifty_lookup.get((dt, 555))
            if nf0 is not None and nf0 < 0.20:
                rvol5 = v[0] / avg_v5
                or_rng = h[0] - l[0]
                if rvol5 >= 2.0 and c[0] < o[0] and or_rng > 0 and ((o[0] - c[0]) / or_rng) >= 0.45:
                    entry = l[0]
                    trig_idx = None
                    for k in range(1, len(grp) - 1):
                        if smin[k] > 625:  # 10:30 AM cutoff
                            break
                        if l[k] <= entry:
                            trig_idx = k
                            break
                    if trig_idx is not None:
                        for name, sl_val in [
                            ("ORB5_ORHI", h[0]),
                            ("ORB5_ATR45", min(h[0], entry + 0.45 * atr14) if atr14 > 0 else h[0]),
                        ]:
                            sl_pct = (sl_val - entry) / entry * 100.0
                            if 0.40 <= sl_pct <= 3.50:
                                out.append(dict(
                                    strat=name, date=dt, ym=ym, smin=int(smin[trig_idx]),
                                    sym=sym, score=rvol5, entry=entry, sl=sl_val,
                                    h=h, l=l, c=c, smins=smin, next_idx=trig_idx,
                                ))

        # 2. PROVEN: VWAP C + SHORT (Exact scanner_vwap_short.py Rules, 09:25-12:00)
        if avg10_v > 0:
            for i in range(1, len(grp) - 1):
                sm = int(smin[i])
                scan_min = sm + 5
                if scan_min < 565 or scan_min > 720:
                    continue
                if np.isnan(vw[i]) or vw[i] <= 0:
                    continue
                n_chg = nifty_lookup.get((dt, sm), 99.0)
                if n_chg >= 0.20:
                    continue
                chg_pct = (c[i] - pc) / pc * 100.0
                if chg_pct > -1.0 or c[i] >= day_open:
                    continue
                elapsed = max(min((scan_min - 555) / 375.0, 1.0), 0.04)
                rvol = cv[i] / avg10_v / elapsed
                if rvol < 1.5:
                    continue
                p0 = max(0, i - 4)
                if int(np.sum(c[p0:i] < vw[p0:i])) < min(3, i - p0):
                    continue
                if h[i] > float(np.max(h[p0:i])) * 1.0005:
                    continue
                if c[i] >= o[i]:
                    continue
                dist_pct = (vw[i] - c[i]) / vw[i] * 100.0
                if not (0.02 <= dist_pct <= 0.45) or h[i] < vw[i] * 0.9985:
                    continue
                entry = float(c[i])
                sl = max(float(h[i]), float(vw[i])) * 1.003
                sl_pct = (sl - entry) / entry * 100.0
                if 0.0 < sl_pct <= 2.0:
                    out.append(dict(
                        strat="VWAP_C", date=dt, ym=ym, smin=sm, sym=sym,
                        score=rvol, entry=entry, sl=sl,
                        h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                    ))
                    break

        # 3. RASTA A: "Bounce Par Sell" (3 Resistance-Rejection Short Strategies)
        broke_orb_bar = -1
        broke_pdl_bar = -1
        taken_retest_orb = False
        taken_retest_pdl = False
        taken_ema20 = False

        for i in range(1, len(grp) - 1):
            sm = int(smin[i])
            if np.isnan(vw[i]) or vw[i] <= 0:
                continue

            if broke_orb_bar < 0 and c[i] < orb_lo * 0.997:
                broke_orb_bar = i
            if broke_pdl_bar < 0 and pdl > 0 and c[i] < pdl * 0.997:
                broke_pdl_bar = i

            if sm < 575 or sm > 810:  # 09:35 to 13:30 IST
                continue

            n_chg = nifty_lookup.get((dt, sm), 99.0)
            if n_chg >= 0.20:
                continue

            bar_rng = h[i] - l[i]
            if bar_rng <= 0 or c[i] >= o[i] or c[i] >= vw[i] or c[i] >= day_open:
                continue
            elapsed = max(min((sm + 5 - 555) / 375.0, 1.0), 0.04)
            rvol = (cv[i] / avg10_v / elapsed) if avg10_v > 0 else 0.0
            chg_pct = (c[i] - pc) / pc * 100.0

            # A1. RETEST_ORB
            if (not taken_retest_orb) and broke_orb_bar >= 0 and i >= broke_orb_bar + 2 and rvol >= 1.3:
                if h[i] >= orb_lo * 0.9975 and h[i] <= orb_lo * 1.004 and c[i] < orb_lo and c[i - 1] < orb_lo:
                    entry = float(c[i])
                    sl = max(float(h[i]), orb_lo) * 1.003
                    if 0.45 <= (sl - entry) / entry * 100.0 <= 1.80:
                        out.append(dict(
                            strat="RETEST_ORB", date=dt, ym=ym, smin=sm, sym=sym,
                            score=rvol, entry=entry, sl=sl,
                            h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                        ))
                        taken_retest_orb = True

            # A2. RETEST_PDL
            if (not taken_retest_pdl) and pdl > 0 and broke_pdl_bar >= 0 and i >= broke_pdl_bar + 2 and rvol >= 1.3:
                if h[i] >= pdl * 0.9975 and h[i] <= pdl * 1.004 and c[i] < pdl and c[i - 1] < pdl:
                    entry = float(c[i])
                    sl = max(float(h[i]), pdl) * 1.003
                    if 0.45 <= (sl - entry) / entry * 100.0 <= 1.80:
                        out.append(dict(
                            strat="RETEST_PDL", date=dt, ym=ym, smin=sm, sym=sym,
                            score=rvol, entry=entry, sl=sl,
                            h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                        ))
                        taken_retest_pdl = True

            # A3. EMA20_REJECT
            if (not taken_ema20) and i >= 4 and chg_pct <= -1.0 and rvol >= 1.4 and ema20[i] > 0:
                p0 = max(0, i - 4)
                if int(np.sum(c[p0:i] < ema20[p0:i])) >= 3:
                    dist_ema = (ema20[i] - c[i]) / ema20[i] * 100.0
                    if h[i] >= ema20[i] * 0.9985 and 0.02 <= dist_ema <= 0.55 and c[i] < ema20[i]:
                        entry = float(c[i])
                        sl = max(float(h[i]), float(ema20[i])) * 1.003
                        if 0.45 <= (sl - entry) / entry * 100.0 <= 1.80:
                            out.append(dict(
                                strat="EMA20_REJECT", date=dt, ym=ym, smin=sm, sym=sym,
                                score=rvol, entry=entry, sl=sl,
                                h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                            ))
                            taken_ema20 = True

    return out


# ---------------- Strategy Trade Builder & Evaluator ----------------
def build_trade_log(all_signals, strat_name, target_r, max_daily):
    filtered = [t for t in all_signals if t["strat"] == strat_name]
    if not filtered:
        return pd.DataFrame()

    by_day = {}
    for t in filtered:
        by_day.setdefault(t["date"], []).append(t)

    selected = []
    for dt in sorted(by_day.keys()):
        if strat_name.startswith("ORB5"):
            day_list = sorted(by_day[dt], key=lambda x: (-x["score"], x["smin"]))
        else:
            day_list = sorted(by_day[dt], key=lambda x: (x["smin"], -x["score"]))
        selected.extend(day_list[:max_daily])

    rows = []
    for t in selected:
        sim = simulate_short_exit(t["entry"], t["sl"], target_r, t["h"], t["l"], t["c"], t["smins"], t["next_idx"])
        if sim is None:
            continue
        risk = t["sl"] - t["entry"]
        max_qty = max(1, int((CAPITAL * MIS_LEVERAGE) / t["entry"]))
        qty = min(max_qty, max(1, int(RISK_RS / risk)))

        net05, _ = calc_real_mis_pnl(t["entry"], sim["exit_price"], qty, slip_pct=0.0005)
        net15, _ = calc_real_mis_pnl(t["entry"], sim["exit_price"], qty, slip_pct=0.0015)
        eff_risk = risk * qty
        rows.append(dict(
            strat=strat_name, date=t["date"], ym=t["ym"], smin=t["smin"], sym=t["sym"],
            entry=t["entry"], sl=t["sl"], exit_px=sim["exit_price"], risk_per_sh=risk,
            sl_pct=sim["risk_pct"], net05_rs=net05, net15_rs=net15,
            net05_r=net05 / eff_risk if eff_risk > 0 else 0.0,
            net15_r=net15 / eff_risk if eff_risk > 0 else 0.0,
            margin_rs=(t["entry"] * qty) / MIS_LEVERAGE,
            win05=1 if net05 > 0 else 0,
        ))
    return pd.DataFrame(rows).sort_values(["date", "smin"]).reset_index(drop=True)


def summarize_log(rdf, label):
    if rdf is None or len(rdf) < 30:
        return None
    n = len(rdf)
    wr = rdf["win05"].mean() * 100.0

    def _stats(arr):
        tot = float(arr.sum())
        gp = float(arr[arr > 0].sum())
        gl = float(-arr[arr < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(arr)
        peak = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
        return tot, pf, float(np.max(peak - eq))

    _, pf05, _ = _stats(rdf["net05_r"].to_numpy())
    _, pf15, _ = _stats(rdf["net15_r"].to_numpy())
    rs05, _, dd05 = _stats(rdf["net05_rs"].to_numpy())
    rs15, _, _ = _stats(rdf["net15_rs"].to_numpy())

    split = int(n * 0.60)
    is05, _, _ = _stats(rdf["net05_r"].to_numpy()[:split])
    _, oos_pf05, _ = _stats(rdf["net05_r"].to_numpy()[split:])
    _, oos_pf15, _ = _stats(rdf["net15_r"].to_numpy()[split:])

    monthly = rdf.groupby("ym")["net05_rs"].sum()
    grn_m, tot_m = int((monthly > 0).sum()), int(len(monthly))

    if n >= 50 and rs05 > 0 and rs15 > 0 and pf05 >= 1.30 and pf15 >= 1.10 and oos_pf05 >= 1.05 and is05 > 0 and grn_m >= math.ceil(tot_m * 0.70):
        status = "PASS"
    else:
        status = "FAIL"

    return dict(
        label=label, status=status, trades=n, wr=round(wr, 1),
        med_sl=round(float(rdf["sl_pct"].median()), 2),
        pf05=round(pf05, 2), pf15=round(pf15, 2),
        oos05=round(oos_pf05, 2), oos15=round(oos_pf15, 2),
        green=f"{grn_m}/{tot_m}", rs05=int(round(rs05)), rs15=int(round(rs15)),
        dd05=int(round(dd05)), mrg=int(round(float(rdf["margin_rs"].median()))),
        rdf=rdf,
    )


# ---------------- Rasta B: Realistic Dynamic Sizing & Portfolio Simulator ----------------
def simulate_portfolio_sizing(combined_df, sizing_label, mode, orb_param, vwap_param, extra_param=0.0, slip_pct=0.0005):
    equity = CAPITAL
    peak_eq = CAPITAL
    max_dd_rs = 0.0
    max_dd_pct = 0.0
    monthly_pnl = {}

    for dt, day_grp in combined_df.groupby("date", sort=True):
        day_start_eq = max(equity, 5000.0)
        ym = str(day_grp["ym"].iloc[0])
        day_pnl = 0.0
        for _, r in day_grp.iterrows():
            st = r["strat"]
            if st.startswith("ORB5"):
                p = orb_param
            elif st == "VWAP_C":
                p = vwap_param
            else:
                p = extra_param if extra_param > 0 else orb_param

            if mode == "flat":
                target_risk = p
            else:
                target_risk = max(200.0, min(day_start_eq * p, CAPITAL * p * 2.5))

            max_qty = max(1, int((day_start_eq * MIS_LEVERAGE) / r["entry"]))
            qty = min(max_qty, max(1, int(target_risk / r["risk_per_sh"])))
            net_rs, _ = calc_real_mis_pnl(r["entry"], r["exit_px"], qty, slip_pct=slip_pct)
            day_pnl += net_rs

        equity += day_pnl
        monthly_pnl[ym] = monthly_pnl.get(ym, 0.0) + day_pnl
        if equity > peak_eq:
            peak_eq = equity
        dd_rs = peak_eq - equity
        dd_pct = (dd_rs / peak_eq) * 100.0 if peak_eq > 0 else 0.0
        if dd_rs > max_dd_rs:
            max_dd_rs = dd_rs
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

    net_profit = equity - CAPITAL
    ret_pct = (net_profit / CAPITAL) * 100.0
    grn = sum(1 for v in monthly_pnl.values() if v > 0)
    tot_m = len(monthly_pnl)
    return dict(
        plan=sizing_label,
        trades=len(combined_df),
        end_eq=int(round(equity)),
        net_rs=int(round(net_profit)),
        ret_pct=round(ret_pct, 1),
        dd_rs=int(round(max_dd_rs)),
        dd_pct=round(max_dd_pct, 1),
        green=f"{grn}/{tot_m}",
        ret_dd=round(net_profit / max(max_dd_rs, 1.0), 2),
    )


def main():
    nraw = load_cached_csv("NIFTY50")
    if nraw is None:
        raise RuntimeError(f"Cache missing in {CACHE_DIR}/. Ensure actions/cache key fyers-5m-60stocks-300d-v1 is restored.")
    ndf = prepare_df(nraw)
    nifty_lookup = build_nifty_lookup(ndf)

    all_signals = []
    loaded = 0
    for sym in BACKTEST_SYMBOLS:
        raw = load_cached_csv(sym)
        df = prepare_df(raw)
        if df is not None:
            loaded += 1
            all_signals.extend(scan_all_signals(sym, df, nifty_lookup))

    print(f"INSTANT MODE: Loaded {loaded}/60 stocks from {CACHE_DIR}/ (0 API calls) | Raw triggers: {len(all_signals)}")

    # PART 1: PROVEN BASELINES + RASTA A (Bounce-Sell Retest Strategies)
    part1 = []
    for st, tgt, md, lbl in [
        ("ORB5_ORHI",  "EOD", 3, "BASE: ORB5_PRO (OR_HI | EOD)"),
        ("ORB5_ATR45", "EOD", 3, "BASE: ORB5_PRO (ATR45 | EOD)"),
        ("VWAP_C",     2.5,   5, "BASE: VWAP C SHORT (2.5R)"),
    ]:
        res = summarize_log(build_trade_log(all_signals, st, tgt, md), lbl)
        if res:
            part1.append(res)

    rasta_a = []
    for st in ["RETEST_ORB", "RETEST_PDL", "EMA20_REJECT"]:
        for tgt in ["EOD", 2.0, 2.5]:
            t_lbl = f"{tgt}R" if isinstance(tgt, (int, float)) else "EOD"
            res = summarize_log(build_trade_log(all_signals, st, tgt, 3), f"{st} | {t_lbl}")
            if res:
                rasta_a.append(res)

    rasta_a.sort(key=lambda x: (0 if x["status"] == "PASS" else 1, -x["rs05"], -x["pf05"]))
    all_p1 = part1 + rasta_a

    hdr1 = f"{'STRATEGY (₹250 Risk, Real 2026 Fyers Cost)':<32} | {'STAT':<4} | {'TRD':>3} | {'WIN%':>5} | {'SL%':>4} | {'PF05':>4} | {'PF15':>4} | {'OOS05':>5} | {'GRN':>5} | {'₹25k(05)':>8} | {'₹25k(15)':>8} | {'DD(₹)':>5}"
    print("\n" + "=" * len(hdr1))
    print("PART 1 — PROVEN BASELINES + RASTA A (BOUNCE-PAR-SELL RETEST STRATEGIES)")
    print("=" * len(hdr1))
    print(hdr1)
    print("-" * len(hdr1))
    for r in all_p1:
        print(
            f"{r['label']:<32} | {r['status']:<4} | {r['trades']:>3} | {r['wr']:>4.1f}% | {r['med_sl']:>4.2f} | "
            f"{r['pf05']:>4.2f} | {r['pf15']:>4.2f} | {r['oos05']:>5.2f} | {r['green']:>5} | "
            f"{r['rs05']:>+8d} | {r['rs15']:>+8d} | {r['dd05']:>5d}"
        )
    print("=" * len(hdr1))

    # PART 2: RASTA B (Combined Portfolio ORB + VWAP + Sizing / Compounding)
    orb_df = build_trade_log(all_signals, "ORB5_ORHI", "EOD", 3)
    orb_atr_df = build_trade_log(all_signals, "ORB5_ATR45", "EOD", 3)
    vwap_df = build_trade_log(all_signals, "VWAP_C", 2.5, 5)

    d_orb = orb_df.groupby("date")["net05_rs"].sum()
    d_vwap = vwap_df.groupby("date")["net05_rs"].sum()
    both_days = d_orb.index.intersection(d_vwap.index)
    same_loss_days = int(((d_orb.reindex(both_days) < 0) & (d_vwap.reindex(both_days) < 0)).sum())
    corr = float(d_orb.reindex(both_days).corr(d_vwap.reindex(both_days))) if len(both_days) > 5 else 0.0

    print("\n" + "=" * 114)
    print("PART 2 — RASTA B (COMBINED PORTFOLIO: ORB5_PRO SHORT + VWAP C SHORT | ₹25,000 START CAPITAL)")
    print("=" * 114)
    print(
        f"Overlap Check -> ORB Active Days: {len(d_orb)} | VWAP Active Days: {len(d_vwap)} | "
        f"Common Days: {len(both_days)} | Both Red Same Day: {same_loss_days} | Daily Corr: {corr:+.2f}"
    )

    comb_std = pd.concat([orb_df, vwap_df], ignore_index=True).sort_values(["date", "smin"]).reset_index(drop=True)
    comb_atr = pd.concat([orb_atr_df, vwap_df], ignore_index=True).sort_values(["date", "smin"]).reset_index(drop=True)

    sizing_plans = [
        ("1. Flat ₹250 (1.0%) — ORB(OR_HI)+VWAP",     comb_std, "flat", 250.0,  250.0,  0.0),
        ("2. Flat ₹250 (1.0%) — ORB(ATR45)+VWAP",     comb_atr, "flat", 250.0,  250.0,  0.0),
        ("3. Flat ₹375 (1.5%) — ORB(OR_HI)+VWAP",     comb_std, "flat", 375.0,  375.0,  0.0),
        ("4. Flat ₹500 (2.0%) — ORB(OR_HI)+VWAP",     comb_std, "flat", 500.0,  500.0,  0.0),
        ("5. Smart Split: ORB ₹500 + VWAP ₹250",      comb_std, "flat", 500.0,  250.0,  0.0),
        ("6. Smart Split: ORB(ATR) ₹500 + VWAP ₹250", comb_atr, "flat", 500.0,  250.0,  0.0),
        ("7. Compounding 1.5% Equity (Both)",         comb_std, "pct",  0.015,  0.015,  0.0),
        ("8. Compounding 2.0% ORB + 1.0% VWAP",       comb_std, "pct",  0.020,  0.010,  0.0),
        ("9. Compounding 2.0% Equity (Aggressive)",   comb_std, "pct",  0.020,  0.020,  0.0),
    ]

    best_a = next((r for r in rasta_a if r["status"] == "PASS"), None)
    if best_a:
        comb_3 = pd.concat([orb_df, vwap_df, best_a["rdf"]], ignore_index=True).sort_values(["date", "smin"]).reset_index(drop=True)
        sizing_plans.append((f"10. 3-STRAT (+{best_a['label']}) ₹250", comb_3, "flat", 250.0, 250.0, 250.0))
        sizing_plans.append((f"11. 3-STRAT (+{best_a['label']}) Smart", comb_3, "pct", 0.020, 0.010, 0.012))

    hdr2 = f"{'PORTFOLIO & SIZING PLAN (₹25k Start)':<43} | {'TRD':>3} | {'END ₹':>7} | {'NET ₹(05)':>9} | {'RET%':>6} | {'MAX DD':>7} | {'DD%':>5} | {'GRN':>5} | {'RET/DD':>6} | {'STRESS₹':>8}"
    print("-" * len(hdr2))
    print(hdr2)
    print("-" * len(hdr2))
    p2_rows = []
    for lbl, cdf, mode, op, vp, ep in sizing_plans:
        s05 = simulate_portfolio_sizing(cdf, lbl, mode, op, vp, ep, slip_pct=0.0005)
        s15 = simulate_portfolio_sizing(cdf, lbl, mode, op, vp, ep, slip_pct=0.0015)
        s05["stress_rs"] = s15["net_rs"]
        p2_rows.append(s05)
        print(
            f"{s05['plan']:<43} | {s05['trades']:>3} | {s05['end_eq']:>7d} | {s05['net_rs']:>+9d} | "
            f"{s05['ret_pct']:>+5.1f}% | {s05['dd_rs']:>7d} | {s05['dd_pct']:>4.1f}% | {s05['green']:>5} | "
            f"{s05['ret_dd']:>6.2f} | {s05['stress_rs']:>+8d}"
        )
    print("=" * len(hdr2))

    passed_a = [r for r in rasta_a if r["status"] == "PASS"]
    tg = [
        f"💎 <b>RASTA A + RASTA B REPORT ({loaded}/60 Stocks, 300d)</b>",
        f"Rasta A Bounce-Sell Passed: <b>{len(passed_a)}</b> / {len(rasta_a)}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for r in (passed_a[:3] if passed_a else rasta_a[:2]):
        ic = "✅" if r["status"] == "PASS" else "❌"
        tg.append(f"{ic} <b>{r['label']}</b>: WR {r['wr']}% | PF05 {r['pf05']} | OOS {r['oos05']} | Net ₹{r['rs05']:+d}")
    tg.append("━━━━━━━━━━━━━━━━━━━━")
    tg.append("📈 <b>RASTA B: ORB + VWAP Portfolio (₹25k Start)</b>")
    for idx_show in [0, 4, 7, 8]:
        if idx_show < len(p2_rows):
            x = p2_rows[idx_show]
            tg.append(
                f"• <b>{x['plan']}</b>\n"
                f"  Net: <b>₹{x['net_rs']:+d}</b> ({x['ret_pct']:+.1f}%) | DD: ₹{x['dd_rs']} ({x['dd_pct']}%) | Grn: {x['green']}"
            )
    send_telegram("\n".join(tg))


if __name__ == "__main__":
    main()
