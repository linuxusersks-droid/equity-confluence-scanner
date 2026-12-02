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
RISK_RS = float(os.getenv("RISK_RS", "500") or "500")  # 2% risk for intraday breakout & benchmark
MIS_LEV = float(os.getenv("MIS_LEV", "5.0") or "5.0")
MTF_LEV = float(os.getenv("MTF_LEV", "3.0") or "3.0")
INTRA_SLIP = float(os.getenv("INTRA_SLIP", "0.0003") or "0.0003")
SWING_SLIP = float(os.getenv("SWING_SLIP", "0.0005") or "0.0005")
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


# ---------------- Exact 2026 Fyers NSE Cost Models (Zero Double-Counting) ----------------
def calc_intraday_net(entry, exit_px, qty, side="SHORT", slip_pct=INTRA_SLIP):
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


def calc_delivery_mtf_net(entry, exit_px, qty, hold_cal_days=1, is_mtf=False, leverage=1.0, slip_pct=SWING_SLIP):
    buy_val = entry * qty
    sell_val = exit_px * qty
    turnover = buy_val + sell_val
    gross = (exit_px - entry) * qty

    brok = min(20.0, 0.0030 * buy_val) + min(20.0, 0.0030 * sell_val)
    stt = 0.0010 * turnover
    exch_ipft = 0.0000307 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00015 * buy_val
    dp = 15.0 if hold_cal_days >= 2 else 0.0
    pledge = 24.0 if is_mtf else 0.0
    gst = 0.18 * (brok + exch_ipft + sebi + dp + pledge)

    mtf_interest = 0.0
    if is_mtf and leverage > 1.0:
        funded = buy_val * (1.0 - (1.0 / leverage))
        mtf_interest = funded * (0.15 / 365.0) * max(1, hold_cal_days)

    slip = buy_val * slip_pct
    cost = brok + stt + exch_ipft + sebi + stamp + dp + pledge + gst + mtf_interest + slip
    return gross - cost, cost


# ---------------- Cache Loader & Causal Multi-Timeframe Builder ----------------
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

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    v = df["volume"].astype(float)
    df["cumvol"] = v.groupby(df["date"]).cumsum()
    df["vwap"] = (tp * v).groupby(df["date"]).cumsum() / df["cumvol"].replace(0, np.nan)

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
    daily["avg14_dvol"] = daily["d_vol"].shift(1).rolling(14, min_periods=5).mean()

    tr = pd.concat([
        daily["d_high"] - daily["d_low"],
        (daily["d_high"] - daily["prev_close"]).abs(),
        (daily["d_low"] - daily["prev_close"]).abs(),
    ], axis=1).max(axis=1)
    daily["atr14"] = tr.shift(1).rolling(14, min_periods=7).mean()
    daily["atr_pct"] = (daily["atr14"] / daily["prev_close"].replace(0, np.nan)) * 100.0

    for cp_sm, col in [(555, "v5_avg"), (565, "v15_avg"), (580, "v30_avg"), (610, "v60_avg"), (905, "v310_avg")]:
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
            vw=grp["vwap"].to_numpy(dtype=float),
            cv=grp["cumvol"].to_numpy(dtype=float),
            smin=grp["smin"].to_numpy(dtype=int),
        )
    return daily, by_day


# ---------------- Universal Performance Summarizer (60/40 OOS + ₹25k Equity) ----------------
def summarize_trades(rows, label, start_cap=CAPITAL):
    if not rows or len(rows) < 25:
        return None
    rdf = pd.DataFrame(rows).sort_values(["date", "exit_date"]).reset_index(drop=True)
    n = len(rdf)
    arr = rdf["net_rs"].to_numpy(dtype=float)

    def _stats(x):
        tot = float(x.sum())
        gp = float(x[x > 0].sum())
        gl = float(-x[x < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(x)
        dd = float(np.max(np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:] - eq))
        return tot, pf, dd

    tot_rs, pf, dd_rs = _stats(arr)
    wr = float((arr > 0).mean() * 100.0)

    split = int(n * 0.60)
    is_rs, _, _ = _stats(arr[:split])
    oos_rs, oos_pf, _ = _stats(arr[split:])

    monthly = rdf.groupby("ym")["net_rs"].sum()
    grn_m, tot_m = int((monthly > 0).sum()), int(len(monthly))
    ret_pct = (tot_rs / start_cap) * 100.0
    ret_dd = tot_rs / max(dd_rs, 1.0)

    if n >= 40 and tot_rs > 0 and is_rs > 0 and oos_rs > 0 and pf >= 1.25 and oos_pf >= 1.05 and grn_m >= math.ceil(tot_m * 0.70):
        status = "PASS"
    else:
        status = "FAIL"

    return dict(
        label=label, status=status, trades=n, wr=round(wr, 1),
        pf=round(pf, 2), oos_pf=round(oos_pf, 2), green=f"{grn_m}/{tot_m}",
        net_rs=int(round(tot_rs)), ret_pct=round(ret_pct, 1),
        dd_rs=int(round(dd_rs)), ret_dd=round(ret_dd, 2),
        avg_chg=round(float(rdf["cost_rs"].mean()), 1),
        rdf=rdf,
    )


# =============================================================================
# ENGINE 1: BTST & MULTI-DAY INSTITUTIONAL CLOSING MOMENTUM (15:10 IST Entry)
# =============================================================================
def run_engine1_swing(stock_daily, stock_intraday, all_dates, nifty_daily, mode, is_mtf=False, require_nifty_bull=True):
    max_slots = 2
    lev = MTF_LEV if is_mtf else 1.0
    slot_val = (CAPITAL / max_slots) * lev
    open_positions = []
    closed_trades = []

    for d_idx, dt in enumerate(all_dates):
        still_open = []
        for pos in open_positions:
            sym = pos["sym"]
            day_bars = stock_intraday[sym].get(dt)
            if day_bars is None:
                still_open.append(pos)
                continue

            pos["days_held"] += 1
            o, h, l, c, smin = day_bars["o"], day_bars["h"], day_bars["l"], day_bars["c"], day_bars["smin"]
            exited = False
            exit_px = float(c[-1])

            for j in range(len(c)):
                sm = int(smin[j])
                if pos["sl"] is not None:
                    if j == 0 and o[0] <= pos["sl"]:
                        exit_px, exited = float(o[0]), True
                        break
                    if l[j] <= pos["sl"]:
                        exit_px, exited = float(pos["sl"]), True
                        break

                if mode == "BTST_0920" and sm >= 555:
                    exit_px, exited = float(c[j]), True
                    break
                if mode == "BTST_1030" and sm >= 625:
                    exit_px, exited = float(c[j]), True
                    break
                if mode == "SWING_3D":
                    if h[j] >= pos["entry_px"] * 1.06:
                        exit_px, exited = float(pos["entry_px"] * 1.06), True
                        break
                    if pos["days_held"] >= 3 and sm >= 905:
                        exit_px, exited = float(c[j]), True
                        break
                if mode == "SWING_5D_TRL" and pos["days_held"] >= 5 and sm >= 905:
                    exit_px, exited = float(c[j]), True
                    break

            if exited:
                cal_days = max(1, (dt - pos["entry_dt"]).days)
                net_rs, cost_rs = calc_delivery_mtf_net(
                    pos["entry_px"], exit_px, pos["qty"], hold_cal_days=cal_days, is_mtf=is_mtf, leverage=lev
                )
                closed_trades.append(dict(
                    date=pos["entry_dt"], exit_date=dt, ym=day_bars["ym"], sym=sym,
                    net_rs=net_rs, cost_rs=cost_rs,
                ))
            else:
                if mode == "SWING_5D_TRL":
                    pos["high_water"] = max(pos["high_water"], float(np.max(h)))
                    pos["sl"] = max(pos["sl"], pos["high_water"] - 1.5 * pos["atr"])
                still_open.append(pos)
        open_positions = still_open

        if d_idx >= len(all_dates) - 1 or len(open_positions) >= max_slots:
            continue

        if require_nifty_bull:
            if dt not in nifty_daily.index:
                continue
            nr = nifty_daily.loc[dt]
            if pd.isna(nr["dma20_prev"]) or pd.isna(nr["prev_close"]):
                continue
            if nr["d_close"] < nr["dma20_prev"] and ((nr["d_close"] - nr["prev_close"]) / nr["prev_close"] * 100.0) < -0.30:
                continue

        held_syms = {p["sym"] for p in open_positions}
        candidates = []
        for sym, ddf in stock_daily.items():
            if sym in held_syms or dt not in ddf.index:
                continue
            dr = ddf.loc[dt]
            if pd.isna(dr["prev_close"]) or pd.isna(dr["dma20_prev"]) or pd.isna(dr["v310_avg"]) or pd.isna(dr["atr14"]):
                continue
            pc, dma20, v310_avg, atr14 = float(dr["prev_close"]), float(dr["dma20_prev"]), float(dr["v310_avg"]), float(dr["atr14"])
            if pc <= 100.0 or v310_avg <= 0 or atr14 <= 0:
                continue

            bars = stock_intraday[sym].get(dt)
            if bars is None:
                continue
            idxs = np.where(bars["smin"] <= 905)[0]
            if len(idxs) < 20:
                continue
            i = int(idxs[-1])
            c_now = float(bars["c"][i])
            vw_now = float(bars["vw"][i])
            cv_now = float(bars["cv"][i])
            d_hi = float(np.max(bars["h"][:i + 1]))
            d_lo = float(np.min(bars["l"][:i + 1]))
            d_rng = d_hi - d_lo
            if d_rng <= 0 or np.isnan(vw_now) or vw_now <= 0:
                continue

            day_ret = (c_now - pc) / pc * 100.0
            rvol = cv_now / v310_avg
            close_pos = (c_now - d_lo) / d_rng

            if (
                c_now > dma20 and c_now > vw_now
                and 1.5 <= day_ret <= 7.0
                and close_pos >= 0.80 and rvol >= 1.5
            ):
                candidates.append((rvol * day_ret, sym, c_now, atr14))

        candidates.sort(reverse=True)
        for _, sym, entry_px, atr14 in candidates[: max_slots - len(open_positions)]:
            qty = max(1, int(slot_val / entry_px))
            sl = None
            if mode == "BTST_1030":
                sl = entry_px * 0.980
            elif mode == "SWING_3D":
                sl = entry_px * 0.975
            elif mode == "SWING_5D_TRL":
                sl = entry_px - 1.5 * atr14
            open_positions.append(dict(
                sym=sym, entry_dt=dt, entry_px=entry_px, qty=qty,
                sl=sl, high_water=entry_px, atr=atr14, days_held=0,
            ))

    return closed_trades


# =============================================================================
# ENGINE 2: CROSS-SECTIONAL MARKET-NEUTRAL LONG-SHORT (Paired Intraday Alpha)
# =============================================================================
def run_engine2_cross_sectional(stock_daily, stock_intraday, all_dates, cp_smin=580, avg_col="v30_avg", pairs_k=2, leg_sl_pct=2.0):
    gross_budget = CAPITAL * 4.0  # ₹1,00,000 total gross (₹50k Long + ₹50k Short)
    per_leg_val = gross_budget / (2.0 * pairs_k)
    trades = []

    for dt in all_dates:
        long_cands = []
        short_cands = []
        ym = None

        for sym, ddf in stock_daily.items():
            if dt not in ddf.index:
                continue
            dr = ddf.loc[dt]
            pc, avg_v = dr["prev_close"], dr[avg_col]
            if pd.isna(pc) or pd.isna(avg_v) or float(pc) <= 100.0 or float(avg_v) <= 0:
                continue
            bars = stock_intraday[sym].get(dt)
            if bars is None:
                continue
            matches = np.where(bars["smin"] == cp_smin)[0]
            if len(matches) == 0:
                continue
            i = int(matches[0])
            if i >= len(bars["c"]) - 2:
                continue

            ym = bars["ym"]
            c_now = float(bars["c"][i])
            vw_now = float(bars["vw"][i])
            d_open = float(bars["o"][0])
            d_hi = float(np.max(bars["h"][:i + 1]))
            d_lo = float(np.min(bars["l"][:i + 1]))
            d_rng = d_hi - d_lo
            if d_rng <= 0 or np.isnan(vw_now) or vw_now <= 0:
                continue

            rvol = float(bars["cv"][i]) / float(avg_v)
            ret_open = (c_now - d_open) / d_open * 100.0
            ret_day = (c_now - float(pc)) / float(pc) * 100.0
            pos = (c_now - d_lo) / d_rng
            score = abs(ret_open) * min(rvol, 4.0)

            if ret_day >= 0.50 and c_now > vw_now and c_now > d_open and rvol >= 1.2 and pos >= 0.65:
                long_cands.append((score, sym, c_now, bars, i + 1))
            elif ret_day <= -0.50 and c_now < vw_now and c_now < d_open and rvol >= 1.2 and pos <= 0.35:
                short_cands.append((score, sym, c_now, bars, i + 1))

        if len(long_cands) < pairs_k or len(short_cands) < pairs_k:
            continue

        long_cands.sort(reverse=True)
        short_cands.sort(reverse=True)

        day_net = 0.0
        day_cost = 0.0
        chosen_syms = []

        for side, plist in [("LONG", long_cands[:pairs_k]), ("SHORT", short_cands[:pairs_k])]:
            for _, sym, entry, bars, start_idx in plist:
                qty = max(1, int(per_leg_val / entry))
                sl = entry * (1.0 - leg_sl_pct / 100.0) if side == "LONG" else entry * (1.0 + leg_sl_pct / 100.0)
                exit_px = float(bars["c"][-1])
                for j in range(start_idx, len(bars["c"])):
                    if side == "LONG" and bars["l"][j] <= sl:
                        exit_px = sl
                        break
                    if side == "SHORT" and bars["h"][j] >= sl:
                        exit_px = sl
                        break
                    if bars["smin"][j] >= 915:
                        exit_px = float(bars["c"][j])
                        break
                net_rs, cost_rs = calc_intraday_net(entry, exit_px, qty, side=side)
                day_net += net_rs
                day_cost += cost_rs
                chosen_syms.append(f"{side[0]}:{sym}")

        trades.append(dict(
            date=dt, exit_date=dt, ym=ym, sym=",".join(chosen_syms),
            net_rs=day_net, cost_rs=day_cost,
        ))

    return trades


# =============================================================================
# ENGINE 3: HIGH-BETA ONLY (ATR% >= 2.2%) 15m / 30m BREAKOUT + ORB5_PRO BENCHMARK
# =============================================================================
def run_engine3_high_beta(stock_daily, stock_intraday, all_dates, nifty_lookup, mode="HB_15M", side_filter="BOTH", use_atr_trail=False, min_atr_pct=2.2):
    max_daily = 3
    trades = []

    for dt in all_dates:
        day_cands = []
        for sym, ddf in stock_daily.items():
            if dt not in ddf.index:
                continue
            dr = ddf.loc[dt]
            pc, atr14, atr_pct = dr["prev_close"], dr["atr14"], dr["atr_pct"]
            if pd.isna(pc) or pd.isna(atr14) or pd.isna(atr_pct) or float(pc) <= 100.0 or float(atr14) <= 0:
                continue
            pc, atr14, atr_pct = float(pc), float(atr14), float(atr_pct)

            if mode != "ORB5_PRO" and atr_pct < min_atr_pct:
                continue

            bars = stock_intraday[sym].get(dt)
            if bars is None or len(bars["c"]) < 15:
                continue
            o, h, l, c, v, smin = bars["o"], bars["h"], bars["l"], bars["c"], bars["v"], bars["smin"]

            if mode == "ORB5_PRO":
                end_sm, avg_col, min_rvol, min_body, cutoff_sm = 555, "v5_avg", 2.0, 0.45, 625
            elif mode == "HB_15M":
                end_sm, avg_col, min_rvol, min_body, cutoff_sm = 565, "v15_avg", 1.8, 0.45, 660
            else:  # HB_30M
                end_sm, avg_col, min_rvol, min_body, cutoff_sm = 580, "v30_avg", 1.6, 0.40, 750

            avg_v = dr[avg_col]
            if pd.isna(avg_v) or float(avg_v) <= 0:
                continue
            matches = np.where(smin == end_sm)[0]
            if len(matches) == 0:
                continue
            i_end = int(matches[0])
            if i_end >= len(c) - 3:
                continue

            n_chg = nifty_lookup.get((dt, end_sm))
            if n_chg is None:
                continue

            or_vol = float(np.sum(v[:i_end + 1]))
            rvol = or_vol / float(avg_v)
            if rvol < min_rvol:
                continue

            or_o, or_c = float(o[0]), float(c[i_end])
            or_h, or_l = float(np.max(h[:i_end + 1])), float(np.min(l[:i_end + 1]))
            or_rng = or_h - or_l
            if or_rng <= 0 or (abs(or_c - or_o) / or_rng) < min_body:
                continue

            if or_c > or_o and n_chg > -0.20:
                side, entry = "LONG", or_h
                raw_sl = or_l if mode == "ORB5_PRO" else max(or_l, entry - 0.55 * atr14)
            elif or_c < or_o and n_chg < 0.20:
                side, entry = "SHORT", or_l
                raw_sl = or_h if mode == "ORB5_PRO" else min(or_h, entry + 0.55 * atr14)
            else:
                continue

            if side_filter != "BOTH" and side != side_filter:
                continue

            sl_pct = abs(entry - raw_sl) / entry * 100.0
            min_sl = 0.40 if mode == "ORB5_PRO" else 0.75
            if not (min_sl <= sl_pct <= 3.50):
                continue

            trig_idx = None
            for k in range(i_end + 1, len(c) - 1):
                if smin[k] > cutoff_sm:
                    break
                if side == "LONG" and h[k] >= entry:
                    trig_idx = k
                    break
                if side == "SHORT" and l[k] <= entry:
                    trig_idx = k
                    break
            if trig_idx is None:
                continue

            day_cands.append((rvol, int(smin[trig_idx]), sym, side, entry, raw_sl, atr14, bars, trig_idx))

        if not day_cands:
            continue
        day_cands.sort(key=lambda x: (-x[0], x[1]))

        for _, _, sym, side, entry, sl, atr14, bars, trig_idx in day_cands[:max_daily]:
            risk = abs(entry - sl)
            max_qty = max(1, int((CAPITAL * MIS_LEV) / entry))
            qty = min(max_qty, max(1, int(RISK_RS / risk)))

            cur_sl = sl
            trail_armed = False
            exit_px = float(bars["c"][-1])
            for j in range(trig_idx, len(bars["c"])):
                hi, lo, cl = float(bars["h"][j]), float(bars["l"][j]), float(bars["c"][j])
                if side == "LONG":
                    if lo <= cur_sl:
                        exit_px = cur_sl
                        break
                    if use_atr_trail:
                        if (cl - entry) >= 1.5 * risk:
                            trail_armed = True
                        if trail_armed:
                            cand_sl = max(cur_sl, cl - 0.35 * atr14)
                            if cand_sl < cl:
                                cur_sl = cand_sl
                else:
                    if hi >= cur_sl:
                        exit_px = cur_sl
                        break
                    if use_atr_trail:
                        if (entry - cl) >= 1.5 * risk:
                            trail_armed = True
                        if trail_armed:
                            cand_sl = min(cur_sl, cl + 0.35 * atr14)
                            if cand_sl > cl:
                                cur_sl = cand_sl
                if bars["smin"][j] >= 915:
                    exit_px = cl
                    break

            net_rs, cost_rs = calc_intraday_net(entry, exit_px, qty, side=side)
            trades.append(dict(
                date=dt, exit_date=dt, ym=bars["ym"], sym=sym,
                net_rs=net_rs, cost_rs=cost_rs,
            ))

    return trades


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

    stock_daily = {}
    stock_intraday = {}
    for sym in BACKTEST_SYMBOLS:
        raw = load_cached_csv(sym)
        ddf, idict = prepare_stock_data(raw)
        if ddf is not None and idict:
            stock_daily[sym] = ddf
            stock_intraday[sym] = idict

    all_dates = sorted(nifty_daily.index.tolist())
    print(f"INSTANT MODE: Loaded {len(stock_daily)}/60 stocks ({len(all_dates)} trading days) from {CACHE_DIR}/ (0 API calls)!")

    results = []

    # Benchmark: Proven ORB5_PRO SHORT EOD at ₹500 (2%) risk
    bench_tr = run_engine3_high_beta(stock_daily, stock_intraday, all_dates, nifty_lookup, mode="ORB5_PRO", side_filter="SHORT")
    bench_res = summarize_trades(bench_tr, f"BENCH: ORB5_PRO SHORT (₹{int(RISK_RS)})")
    if bench_res:
        results.append(bench_res)

    # ENGINE 1: BTST & Multi-Day Closing Momentum (1x Delivery & 3x MTF)
    for m_name in ["BTST_0920", "BTST_1030", "SWING_3D", "SWING_5D_TRL"]:
        for is_mtf, tag in [(False, "1xDel"), (True, "3xMTF")]:
            tr = run_engine1_swing(stock_daily, stock_intraday, all_dates, nifty_daily, mode=m_name, is_mtf=is_mtf, require_nifty_bull=True)
            res = summarize_trades(tr, f"E1: {m_name} ({tag})")
            if res:
                results.append(res)

    # ENGINE 2: Cross-Sectional Market-Neutral Long-Short (09:45 & 10:15 IST)
    for cp_sm, avg_c, t_lbl in [(580, "v30_avg", "09:45"), (610, "v60_avg", "10:15")]:
        for pk in [1, 2]:
            for slp in [1.5, 2.5]:
                tr = run_engine2_cross_sectional(stock_daily, stock_intraday, all_dates, cp_smin=cp_sm, avg_col=avg_c, pairs_k=pk, leg_sl_pct=slp)
                res = summarize_trades(tr, f"E2: CS_LS {t_lbl} (Top{pk} | SL{slp}%)")
                if res:
                    results.append(res)

    # ENGINE 3: High-Beta Only (ATR% >= 2.2%) 15m & 30m Volatility Breakout
    for hb_m in ["HB_15M", "HB_30M"]:
        for sf in ["BOTH", "SHORT", "LONG"]:
            for trl, t_tag in [(False, "EOD"), (True, "ATRTrl")]:
                tr = run_engine3_high_beta(stock_daily, stock_intraday, all_dates, nifty_lookup, mode=hb_m, side_filter=sf, use_atr_trail=trl)
                res = summarize_trades(tr, f"E3: {hb_m} {sf} ({t_tag})")
                if res:
                    results.append(res)

    results.sort(key=lambda x: (0 if x["status"] == "PASS" else 1, -x["net_rs"], -x["pf"]))

    hdr = f"{'ENGINE / STRATEGY (₹25k Start, 2026 Fyers)':<33} | {'STAT':<4} | {'TRD':>3} | {'WIN%':>5} | {'PF':>4} | {'OOSPF':>5} | {'GRN':>5} | {'NET ₹':>8} | {'RET%':>6} | {'MAX DD':>7} | {'R/DD':>4} | {'CHG/T':>5}"
    print("\n" + "=" * len(hdr))
    print(hdr)
    print("-" * len(hdr))
    for r in results:
        print(
            f"{r['label']:<33} | {r['status']:<4} | {r['trades']:>3} | {r['wr']:>4.1f}% | "
            f"{r['pf']:>4.2f} | {r['oos_pf']:>5.2f} | {r['green']:>5} | {r['net_rs']:>+8d} | "
            f"{r['ret_pct']:>+5.1f}% | {r['dd_rs']:>7d} | {r['ret_dd']:>4.2f} | ₹{r['avg_chg']:>4.0f}"
        )
    print("=" * len(hdr))

    # Auto Dual-Engine Combo: ORB5_PRO SHORT + Best Passed New Engine
    best_new = next((r for r in results if (not r["label"].startswith("BENCH")) and r["status"] == "PASS"), None)
    combo_txt = ""
    if bench_res and best_new:
        comb = pd.concat([bench_res["rdf"], best_new["rdf"]], ignore_index=True).sort_values(["date", "exit_date"])
        c_arr = comb["net_rs"].to_numpy(dtype=float)
        c_net = int(round(float(c_arr.sum())))
        c_eq = np.cumsum(c_arr)
        c_dd = int(round(float(np.max(np.maximum.accumulate(np.insert(c_eq, 0, 0.0))[1:] - c_eq))))
        cm = comb.groupby("ym")["net_rs"].sum()
        c_grn = f"{int((cm > 0).sum())}/{len(cm)}"
        combo_txt = (
            f"DUAL-ENGINE COMBO ({bench_res['label']} + {best_new['label']}):\n"
            f"  Trades: {len(comb)} | Green: {c_grn} | Net: ₹{c_net:+d} ({c_net/CAPITAL*100:+.1f}%) | Combined DD: ₹{c_dd} | Ret/DD: {c_net/max(c_dd,1):.2f}"
        )
        print("\n" + combo_txt)

    pd.DataFrame([{k: v for k, v in r.items() if k != "rdf"} for r in results]).to_csv("three_engines_summary.csv", index=False)
    print("\nSaved full results to three_engines_summary.csv")

    passed = [r for r in results if r["status"] == "PASS"]
    tg = [
        f"🚀 <b>3-ENGINE SCOPE EXPANSION BACKTEST (60 Stocks, 300d)</b>",
        f"Passed: <b>{len(passed)}</b> (PF ≥ 1.25, OOS ≥ 1.05, ≥ 70% Green)",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for r in (passed[:6] if passed else results[:5]):
        ic = "✅" if r["status"] == "PASS" else "❌"
        tg.append(
            f"{ic} <b>{r['label']}</b>\n"
            f"   WR: {r['wr']}% ({r['trades']} trd) | PF: <b>{r['pf']}</b> | OOS: <b>{r['oos_pf']}</b> | Grn: {r['green']}\n"
            f"   Net: <b>₹{r['net_rs']:+d}</b> ({r['ret_pct']:+.1f}%) | DD: ₹{r['dd_rs']}"
        )
    if combo_txt:
        tg.append("━━━━━━━━━━━━━━━━━━━━")
        tg.append(f"💎 <b>{combo_txt}</b>")
    send_telegram("\n".join(tg))


if __name__ == "__main__":
    main()
