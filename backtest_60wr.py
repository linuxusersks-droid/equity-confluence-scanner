#!/usr/bin/env python3
"""
PHASE-2 BLIND LOCKBOX VALIDATION & ABLATION COURTROOM (60 NSE Stocks, Real Fyers 5m)
Strict Out-of-Sample Protocol:
  - H1 (First 50% of trading days): Discovery reference (already seen in Phase-1 X-Ray)
  - H2 (Second 50% of trading days): 100% BLIND LOCKBOX (first-ever test of Phase-1 discoveries)
  - Full-Year stats + 0.05% Heavy & 0.10% Brutal slippage + +5m Late Entry + Monthly Table

Pre-registered Phase-1 Hypotheses Tested via Clean Ablation against 2 Benchmarks:
  Benchmarks:
    00_BENCH_A8          : Locked V9 Champion (Nifty 5D-Down, Rs 500 flat, VWAP11A, 15:10 EOD)
    01_BENCH_V12_C5D     : V12 Winner (A4 OR A8, Tiered Rs 700/400, VWAP11A, 15:10 EOD)

  Single-Factor Ablations (Does each H1 X-Ray discovery hold up BLIND in H2?):
    P1_SEC60_ONLY        : Pure Sector Contagion (>=60% sector red & >=2 red peers, Rs 500 flat)
    P2_BAR0_TIGHT_055    : Pure Non-Climax Opening Bar (bar0_atr <= 0.55, Rs 500 flat)
    P3_DROP_045_115      : Pure Sweet-Spot Drop (0.45 <= drop_pc_atr <= 1.15, Rs 500 flat)
    P4_A8_PLUS_SEC60     : A8 + Sector Contagion (>=60% sector red & >=2 peers)
    P5_C5D_PLUS_SEC60    : C5D + Sector Contagion (>=60% sector red & >=2 peers)
    P6_C5D_PLUS_BAR0_060 : C5D + Non-Climax Opening Bar (bar0_atr <= 0.60)
    P7_C5D_PLUS_DROP_040 : C5D + Minimum Drop (drop_pc_atr >= 0.40, removes gap-up/weak-drop traps)

  Soft-Weighting & Execution-Clock Upgrades:
    P8_C5D_SEC_SOFT_SZ   : No C5D trades dropped; Sector Contagion scales risk (Rs 750 / 500 / 300)
    P9_A8_OR_SEC60_SZ    : Trade on A8 OR Sector>=60% (Rs 700 if BOTH, Rs 400 if single)
    P10_C5D_EXIT_1500    : C5D with 15:00 EOD exit (H1 X-Ray 5 best exit clock)
    P11_C5D_START_0925   : C5D starting trigger check at 09:25 (skipping 09:20 spike whipsaws)
    P12_FULL_A_GRADE     : C5D + Sector>=60% + drop_pc_atr>=0.40 + 15:00 exit
"""
import os
import math
import time
import base64
import hashlib
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pyotp
import requests
from fyers_apiv3 import fyersModel

# ===================== CONFIG =====================
CAPITAL = float(os.getenv("CAPITAL", "27000"))
RISK_RS = float(os.getenv("RISK_RS", "500"))
MIS_LEV = 5.0
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "350"))
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "1.35"))
CACHE_DIR = Path(os.getenv("CACHE_DIR", "bt_cache"))
REDIRECT_URI = os.getenv(
    "FYERS_REDIRECT_URI",
    "https://trade.fyers.in/api-login/redirect-uri/index.html",
)

NIFTY_SYMBOL = "NSE:NIFTY50-INDEX"

UNIVERSE_60 = [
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

SECTOR_MAP = {
    "HDFCBANK": "FIN", "ICICIBANK": "FIN", "SBIN": "FIN", "KOTAKBANK": "FIN",
    "AXISBANK": "FIN", "INDUSINDBK": "FIN", "PNB": "FIN", "BANKBARODA": "FIN",
    "BAJFINANCE": "FIN", "BAJAJFINSV": "FIN", "CHOLAFIN": "FIN",
    "SBILIFE": "FIN", "HDFCLIFE": "FIN",
    "TCS": "IT", "INFY": "IT", "HCLTECH": "IT", "WIPRO": "IT",
    "TECHM": "IT", "PERSISTENT": "IT", "COFORGE": "IT", "ECLERX": "IT",
    "MARUTI": "AUTO", "M&M": "AUTO", "EICHERMOT": "AUTO", "HEROMOTOCO": "AUTO", "TVSMOTOR": "AUTO",
    "TATASTEEL": "METAL", "JSWSTEEL": "METAL", "HINDALCO": "METAL", "VEDL": "METAL", "COALINDIA": "METAL",
    "SUNPHARMA": "PHARMA", "DRREDDY": "PHARMA", "CIPLA": "PHARMA", "LUPIN": "PHARMA",
    "RELIANCE": "ENERGY", "ONGC": "ENERGY", "BPCL": "ENERGY", "NTPC": "ENERGY", "POWERGRID": "ENERGY",
    "LT": "INFRA", "BEL": "INFRA", "HAL": "INFRA", "POLYCAB": "INFRA",
    "ULTRACEMCO": "INFRA", "GRASIM": "INFRA", "AMBUJACEM": "INFRA", "DLF": "INFRA", "LINDEINDIA": "INFRA",
    "ITC": "CONS", "HINDUNILVR": "CONS", "NESTLEIND": "CONS", "ASIANPAINT": "CONS",
    "TITAN": "CONS", "TRENT": "CONS", "DIXON": "CONS",
    "ADANIENT": "OTHER", "ADANIPORTS": "OTHER", "BHARTIARTL": "OTHER", "IRCTC": "OTHER",
}


# ===================== TICK & COSTS =====================
def nse_tick_size(price: float) -> float:
    p = float(price)
    if p < 1000.0:
        return 0.05
    if p < 5000.0:
        return 0.10
    if p < 10000.0:
        return 0.50
    if p < 20000.0:
        return 1.00
    return 5.00


def tick_round(price: float, mode: str = "nearest") -> float:
    tick = nse_tick_size(price)
    units = float(price) / tick
    if mode == "up":
        return round(math.ceil(units - 1e-9) * tick, 2)
    if mode == "down":
        return round(math.floor(units + 1e-9) * tick, 2)
    return round(round(units) * tick, 2)


def fyers_intraday_charges(qty: int, buy_px: float, sell_px: float) -> float:
    buy_val = qty * buy_px
    sell_val = qty * sell_px
    turnover = buy_val + sell_val
    brok = min(20.0, 0.0003 * buy_val) + min(20.0, 0.0003 * sell_val)
    stt = 0.00025 * sell_val
    exch = 0.0000307 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brok + exch + sebi)
    return brok + stt + exch + sebi + stamp + gst


def calc_qty(entry_px: float, sl_px: float, risk_rs: float, rem_margin: float) -> int:
    rps = sl_px - entry_px
    if rps <= 0 or entry_px <= 0:
        return 0
    raw = int(risk_rs / rps)
    if raw < 1:
        ideal = 1 if rps <= risk_rs * 1.15 else 0
    else:
        ideal = raw
    max_q = int((rem_margin * MIS_LEV) / entry_px)
    return min(max_q, ideal) if max_q >= 1 else 0


# ===================== FYERS LOGIN & FETCH =====================
def _b64(s: str) -> str:
    return base64.b64encode(s.encode("utf-8")).decode("utf-8")


def get_fyers_client():
    app_id = os.environ["FYERS_APP_ID"].strip()
    client_id = app_id if "-" in app_id else f"{app_id}-100"
    access_token = os.getenv("FYERS_ACCESS_TOKEN", "").strip()

    if not access_token:
        fy_id = os.environ["FYERS_ID"].strip()
        pin = os.environ["FYERS_PIN"].strip()
        totp_key = os.environ["FYERS_TOTP_KEY"].strip()
        secret_key = os.environ["FYERS_SECRET_KEY"].strip()

        sess = requests.Session()
        r1 = sess.post(
            "https://api-t2.fyers.in/vagator/v2/send_login_otp_v2",
            json={"fy_id": _b64(fy_id), "app_id": "2"},
            timeout=20,
        ).json()
        if r1.get("s") != "ok":
            r1 = sess.post(
                "https://api-t2.fyers.in/vagator/v2/send_login_otp",
                json={"fy_id": fy_id, "app_id": "2"},
                timeout=20,
            ).json()
        if r1.get("s") != "ok":
            raise RuntimeError(f"Step 1 failed: {r1}")

        otp = pyotp.TOTP(totp_key).now()
        r2 = sess.post(
            "https://api-t2.fyers.in/vagator/v2/verify_otp",
            json={"request_key": r1["request_key"], "otp": otp},
            timeout=20,
        ).json()
        if r2.get("s") != "ok":
            raise RuntimeError(f"Step 2 failed: {r2}")

        r3 = sess.post(
            "https://api-t2.fyers.in/vagator/v2/verify_pin_v2",
            json={"request_key": r2["request_key"], "identity_type": "pin", "identifier": _b64(pin)},
            timeout=20,
        ).json()
        if r3.get("s") != "ok":
            r3 = sess.post(
                "https://api-t2.fyers.in/vagator/v2/verify_pin",
                json={"request_key": r2["request_key"], "identity_type": "pin", "identifier": pin},
                timeout=20,
            ).json()
        if r3.get("s") != "ok":
            raise RuntimeError(f"Step 3 failed: {r3}")

        bearer = r3["data"]["access_token"]
        app_base, app_type = client_id.split("-", 1)
        r4 = sess.post(
            "https://api-t1.fyers.in/api/v3/token",
            headers={"Authorization": f"Bearer {bearer}"},
            json={
                "fyers_id": fy_id, "app_id": app_base, "redirect_uri": REDIRECT_URI,
                "appType": app_type, "code_challenge": "", "state": "p2val", "scope": "",
                "nonce": "", "response_type": "code", "create_cookie": True,
            },
            timeout=20,
        ).json()
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(r4.get("Url", "")).query)
        auth_code = parsed.get("auth_code", [None])[0]
        if not auth_code:
            raise RuntimeError(f"Step 4 failed: {r4}")

        app_hash = hashlib.sha256(f"{client_id}:{secret_key}".encode()).hexdigest()
        r5 = sess.post(
            "https://api-t1.fyers.in/api/v3/validate-authcode",
            json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code},
            timeout=20,
        ).json()
        if r5.get("s") != "ok":
            raise RuntimeError(f"Step 5 failed: {r5}")
        access_token = r5["access_token"]

    return fyersModel.FyersModel(client_id=client_id, token=access_token, is_async=False, log_path="")


def fetch_symbol_5m(fyers, fy_sym: str, lookback_days: int) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = fy_sym.replace(":", "_").replace("&", "_")
    cache_file = CACHE_DIR / f"{safe_name}_5m_{lookback_days}d.csv"

    if cache_file.exists():
        df = pd.read_csv(cache_file)
        if not df.empty:
            df["dt"] = pd.to_datetime(df["dt"])
            return df

    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=lookback_days)
    all_candles = []
    cur = start_dt

    while cur < end_dt:
        nxt = min(cur + timedelta(days=90), end_dt)
        payload = {
            "symbol": fy_sym, "resolution": "5", "date_format": "1",
            "range_from": cur.strftime("%Y-%m-%d"), "range_to": nxt.strftime("%Y-%m-%d"),
            "cont_flag": "1",
        }
        for attempt in range(3):
            time.sleep(REQUEST_DELAY)
            resp = fyers.history(data=payload)
            if isinstance(resp, dict) and resp.get("s") == "ok":
                all_candles.extend(resp.get("candles", []))
                break
            code = resp.get("code") if isinstance(resp, dict) else None
            if code in (-360, 429, -429):
                time.sleep(15 * (attempt + 1))
            else:
                break
        cur = nxt + timedelta(days=1)

    if not all_candles:
        return pd.DataFrame()

    df = pd.DataFrame(all_candles, columns=["epoch", "open", "high", "low", "close", "volume"])
    df = df.drop_duplicates(subset=["epoch"]).sort_values("epoch").reset_index(drop=True)
    dt_ist = pd.to_datetime(df["epoch"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    df["dt"] = dt_ist
    df["date_str"] = df["dt"].dt.strftime("%Y-%m-%d")
    df["time_str"] = df["dt"].dt.strftime("%H:%M")
    df = df[(df["time_str"] >= "09:15") & (df["time_str"] <= "15:25")].reset_index(drop=True)
    df.to_csv(cache_file, index=False)
    return df


# ===================== FEATURE BUILDER (STRICTLY CAUSAL) =====================
def build_nifty_ctx(nf_df: pd.DataFrame) -> dict:
    ctx = {}
    if nf_df.empty:
        return ctx
    closes = []
    prev_c = None
    for d, g in nf_df.groupby("date_str"):
        g = g.sort_values("dt").reset_index(drop=True)
        b915 = g[g["time_str"] == "09:15"]
        if prev_c is not None and len(b915) == 1 and len(closes) >= 5:
            c920 = float(b915["close"].iloc[0])
            ctx[d] = {
                "chg_920": (c920 - prev_c) / prev_c * 100.0,
                "nf_5d_down": prev_c < closes[-5],
            }
        dc = float(g["close"].iloc[-1])
        closes.append(dc)
        prev_c = dc
    return ctx


def build_orb5_features(symbol_dfs: dict, nf_ctx: dict):
    day_lookup = {}
    snap_by_date = {}
    orb5_by_date = {}

    for sym, df in symbol_dfs.items():
        sec = SECTOR_MAP.get(sym, "OTHER")
        dates = sorted(df["date_str"].unique())
        if len(dates) < 20:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}

        daily_hist = []
        v5_hist = []

        for d in dates:
            day_df = groups[d].copy()
            tp = (day_df["high"] + day_df["low"] + day_df["close"]) / 3.0
            cum_v = day_df["volume"].cumsum().replace(0, np.nan)
            day_df["vwap"] = (tp * day_df["volume"]).cumsum() / cum_v
            day_lookup[(sym, d)] = day_df

            b915 = day_df[day_df["time_str"] == "09:15"]
            v5_t = float(b915["volume"].iloc[0]) if len(b915) == 1 else 0.0

            if d in nf_ctx and len(daily_hist) >= 14 and len(v5_hist) >= 5 and len(b915) == 1:
                prev_c = daily_hist[-1]["c"]
                atr14 = float(np.mean([x["tr"] for x in daily_hist[-14:]]))
                stock_5d_down = prev_c < daily_hist[-5]["c"]
                v5_avg = float(np.mean(v5_hist[-14:]))

                if prev_c > 100.0 and atr14 > 0 and v5_avg > 0:
                    op0 = float(b915["open"].iloc[0])
                    hi0 = float(b915["high"].iloc[0])
                    lo0 = float(b915["low"].iloc[0])
                    cl0 = float(b915["close"].iloc[0])
                    rng0 = hi0 - lo0

                    snap_by_date.setdefault(d, []).append({
                        "sym": sym, "sec": sec, "red_920": cl0 < op0,
                    })

                    if rng0 > 0 and cl0 < op0:
                        body0 = (op0 - cl0) / rng0
                        rvol5 = v5_t / v5_avg
                        if body0 >= 0.45 and rvol5 >= 2.0:
                            en = tick_round(lo0, "down")
                            sl = tick_round(hi0, "up")
                            if sl > en:
                                sl_pct = (sl - en) / en * 100.0
                                if 0.40 <= sl_pct <= 3.50:
                                    orb5_by_date.setdefault(d, []).append({
                                        "sym": sym, "sec": sec, "trig": en, "sl": sl,
                                        "rvol5": rvol5, "sl_pct": sl_pct,
                                        "bar0_atr": rng0 / atr14,
                                        "drop_pc_atr": (prev_c - lo0) / atr14,
                                        "stock_5d_down": stock_5d_down,
                                    })

            if v5_t > 0:
                v5_hist.append(v5_t)
            if len(day_df):
                hi_d, lo_d, cl_d = float(day_df["high"].max()), float(day_df["low"].min()), float(day_df["close"].iloc[-1])
                pc_prev = daily_hist[-1]["c"] if daily_hist else cl_d
                tr_d = max(hi_d - lo_d, abs(hi_d - pc_prev), abs(lo_d - pc_prev))
                daily_hist.append({"h": hi_d, "l": lo_d, "c": cl_d, "tr": tr_d})

    for d, snaps in snap_by_date.items():
        sdf = pd.DataFrame(snaps)
        sec_red_920 = (sdf.groupby("sec")["red_920"].mean() * 100.0).to_dict()
        sec_cnt_red_920 = sdf.groupby("sec")["red_920"].sum().to_dict()
        for item in orb5_by_date.get(d, []):
            sc = item["sec"]
            item["sec_red_920"] = sec_red_920.get(sc, 50.0)
            item["sec_peers_red"] = int(sec_cnt_red_920.get(sc, 1)) - 1
            item["sec_dump"] = (item["sec_red_920"] >= 60.0 and item["sec_peers_red"] >= 2)

    return orb5_by_date, day_lookup


# ===================== SIMULATOR =====================
def sim_orb5_trade(day_df, trig_px, sl_px, qty, slip_pct, start_idx=1, cutoff="10:30",
                   vwap_after="11:00", eod_time="15:10"):
    fill_idx = raw_fill = None
    for j in range(start_idx, len(day_df) - 1):
        row = day_df.iloc[j]
        if row["time_str"] >= cutoff:
            return None
        o, l = float(row["open"]), float(row["low"])
        if o <= trig_px:
            fill_idx, raw_fill = j, o
            break
        if l <= trig_px:
            fill_idx, raw_fill = j, trig_px
            break
    if fill_idx is None or raw_fill >= sl_px:
        return None

    entry_px = raw_fill * (1.0 - slip_pct)
    exit_px = None
    reason = "EOD"
    vwap_cnt = 0

    for j in range(fill_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi, cl = float(row["high"]), float(row["close"])
        vw = float(row["vwap"]) if not pd.isna(row["vwap"]) else cl

        if hi >= sl_px:
            exit_px, reason = sl_px * (1.0 + slip_pct), "SL"
            break
        if t_str >= eod_time:
            exit_px, reason = cl * (1.0 + slip_pct), "EOD"
            break
        if vwap_after and j > fill_idx and t_str >= vwap_after:
            if cl > vw:
                vwap_cnt += 1
                if vwap_cnt >= 2:
                    exit_px, reason = cl * (1.0 + slip_pct), "VWAP"
                    break
            else:
                vwap_cnt = 0

    if exit_px is None:
        exit_px = float(day_df["close"].iloc[-1]) * (1.0 + slip_pct)

    gross = (entry_px - exit_px) * qty
    charges = fyers_intraday_charges(qty, exit_px, entry_px)
    return {"net": gross - charges, "charges": charges, "reason": reason}


def run_strategy(orb5_d, day_lookup, nf_ctx, all_dates, slip_pct,
                 day_filter=None, item_filter=None, risk_fn=None,
                 start_idx=1, eod_time="15:10", max_trades=3):
    trades = []
    for d in all_dates:
        nf = nf_ctx.get(d)
        if not nf or nf["chg_920"] >= 0.20:
            continue
        if day_filter and not day_filter(nf):
            continue
        raw = orb5_d.get(d, [])
        if item_filter:
            raw = [x for x in raw if item_filter(x, nf)]
        if not raw:
            continue
        cands = sorted(raw, key=lambda x: -x["rvol5"])
        used_m, taken = 0.0, 0
        for item in cands:
            if taken >= max_trades:
                break
            r_rs = risk_fn(item, nf) if risk_fn else RISK_RS
            qty = calc_qty(item["trig"], item["sl"], r_rs, max(0.0, CAPITAL - used_m))
            if qty < 1:
                continue
            used_m += (item["trig"] * qty) / MIS_LEV
            taken += 1
            r = sim_orb5_trade(day_lookup[(item["sym"], d)], item["trig"], item["sl"], qty,
                               slip_pct, start_idx=start_idx, cutoff="10:30",
                               vwap_after="11:00", eod_time=eod_time)
            if r:
                r.update({"date": d, "sym": item["sym"]})
                trades.append(r)
    return pd.DataFrame(trades)


# ===================== METRICS =====================
def slice_metrics(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0, "rodd": 0.0, "ls": 0, "no3": 0.0, "gm": "0/0"}
    df = df.sort_values("date").reset_index(drop=True)
    n = len(df)
    wr = 100.0 * (df["net"] > 0).sum() / n
    pos = float(df.loc[df["net"] > 0, "net"].sum())
    neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    pf = pos / neg if neg > 0 else 9.99
    net = float(df["net"].sum())
    eq = df["net"].cumsum()
    dd = float((eq - eq.cummax()).min())
    rodd = net / abs(dd) if dd < 0 else (99.0 if net > 0 else 0.0)
    max_ls = cur_ls = 0
    for v in df["net"]:
        if v <= 0:
            cur_ls += 1
            max_ls = max(max_ls, cur_ls)
        else:
            cur_ls = 0
    df_no3 = df.sort_values("net", ascending=False).iloc[3:] if n > 10 else df
    no3 = float(df_no3["net"].sum())
    ym = df.groupby(df["date"].str.slice(0, 7))["net"].sum()
    gm = f"{int((ym > 0).sum())}/{len(ym)}"
    return {"n": n, "wr": wr, "pf": pf, "net": net, "dd": dd, "rodd": rodd, "ls": max_ls, "no3": no3, "gm": gm, "ym": ym}


def eval_split(df: pd.DataFrame, mid_date: str) -> dict:
    if df.empty:
        empty = slice_metrics(df)
        return {"full": empty, "h1": empty, "h2": empty, "q4": 0.0}
    h1_df = df[df["date"] < mid_date]
    h2_df = df[df["date"] >= mid_date]
    q4 = float(df.loc[df["date"] >= "2026-10-01", "net"].sum())
    return {
        "full": slice_metrics(df),
        "h1": slice_metrics(h1_df),
        "h2": slice_metrics(h2_df),
        "q4": q4,
    }


def fmt_courtroom(label: str, ev: dict, a8_h2_net=None, c5d_h2_net=None) -> str:
    f, h1, h2 = ev["full"], ev["h1"], ev["h2"]
    if f["n"] == 0:
        return f"{label:22s} | NO TRADES"
    h2_ok = (h2["n"] >= 20 and h2["pf"] >= 1.50 and h2["net"] > 0 and f["no3"] > 0)
    if c5d_h2_net is not None and h2_ok and h2["net"] > c5d_h2_net and f["pf"] >= 1.70:
        tag = "BEAT_C5D!"
    elif a8_h2_net is not None and h2_ok and h2["net"] > a8_h2_net:
        tag = "BEAT_A8"
    elif h2_ok:
        tag = "H2_PASS"
    else:
        tag = "H2_FAIL"
    return (
        f"{label:22s} | "
        f"H1:{h1['n']:2d}t PF{h1['pf']:4.2f} {h1['net']:+6.0f} | "
        f"BLIND_H2:{h2['n']:2d}t WR{h2['wr']:4.1f}% PF{h2['pf']:4.2f} {h2['net']:+6.0f} DD{h2['dd']:6.0f} | "
        f"FULL:{f['n']:3d}t PF{f['pf']:4.2f} {f['net']:+7.0f} No3:{f['no3']:+6.0f} GM:{f['gm']:5s} RoDD:{f['rodd']:4.1f} LS:{f['ls']:2d} | {tag}"
    )


def send_telegram(text: str):
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    for i in range(0, len(text), 3800):
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": text[i:i + 3800]},
            timeout=20,
        )


def main():
    fyers = get_fyers_client()
    nf_df = fetch_symbol_5m(fyers, NIFTY_SYMBOL, LOOKBACK_DAYS)
    nf_ctx = build_nifty_ctx(nf_df)
    all_dates = sorted(nf_ctx.keys())
    split_idx = len(all_dates) // 2
    h1_dates = all_dates[:split_idx]
    h2_dates = all_dates[split_idx:]
    mid_date = h2_dates[0] if h2_dates else "2026-07-03"

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")

    orb5_d, day_lookup = build_orb5_features(symbol_dfs, nf_ctx)

    c5d_risk = lambda x, n: 700.0 if (n["nf_5d_down"] and x["stock_5d_down"]) else 400.0
    def soft_sec_risk(x, n):
        dbl = n["nf_5d_down"] and x["stock_5d_down"]
        if dbl and x["sec_dump"]:
            return 750.0
        if dbl or x["sec_dump"]:
            return 500.0
        return 300.0
    a8_or_sec_risk = lambda x, n: 700.0 if (n["nf_5d_down"] and x["sec_dump"]) else 400.0

    SPECS = [
        ("00_BENCH_A8",          lambda n: n["nf_5d_down"], None,                                                                         None,           1, "15:10"),
        ("01_BENCH_V12_C5D",     None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                           c5d_risk,       1, "15:10"),
        ("P1_SEC60_ONLY",        None,                      lambda x, n: x["sec_dump"],                                                   None,           1, "15:10"),
        ("P2_BAR0_TIGHT_055",    None,                      lambda x, n: x["bar0_atr"] <= 0.55,                                           None,           1, "15:10"),
        ("P3_DROP_045_115",      None,                      lambda x, n: 0.45 <= x["drop_pc_atr"] <= 1.15,                                None,           1, "15:10"),
        ("P4_A8_PLUS_SEC60",     lambda n: n["nf_5d_down"], lambda x, n: x["sec_dump"],                                                   None,           1, "15:10"),
        ("P5_C5D_PLUS_SEC60",    None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["sec_dump"],      c5d_risk,       1, "15:10"),
        ("P6_C5D_PLUS_BAR0_060", None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["bar0_atr"]<=0.60, c5d_risk,      1, "15:10"),
        ("P7_C5D_PLUS_DROP_040", None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["drop_pc_atr"]>=0.40, c5d_risk,   1, "15:10"),
        ("P8_C5D_SEC_SOFT_SZ",   None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                           soft_sec_risk,  1, "15:10"),
        ("P9_A8_OR_SEC60_SZ",    None,                      lambda x, n: n["nf_5d_down"] or x["sec_dump"],                                a8_or_sec_risk, 1, "15:10"),
        ("P10_C5D_EXIT_1500",    None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                           c5d_risk,       1, "15:00"),
        ("P11_C5D_START_0925",   None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                           c5d_risk,       2, "15:10"),
        ("P12_FULL_A_GRADE",     None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["sec_dump"] and x["drop_pc_atr"]>=0.40, c5d_risk, 1, "15:00"),
    ]

    lines = [
        f"PHASE-2 BLIND LOCKBOX VALIDATION & ABLATION ({len(symbol_dfs)}/60 Stocks | Lookback: {LOOKBACK_DAYS}d)",
        f"TOTAL ACTIVE SAMPLE: {len(all_dates)} Trading Days | H1 Discovery: {h1_dates[0]}..{h1_dates[-1]} ({len(h1_dates)}d) | BLIND H2: {h2_dates[0]}..{h2_dates[-1]} ({len(h2_dates)}d)",
        "Blind H2 Gate: H2_N>=20, H2_PF>=1.50, H2_Net>0, Full_NoTop3>0",
        "=" * 150,
    ]

    saved_05 = {}
    for slip, stag in [(0.0005, "0.05% Heavy/Realistic"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        a8_h2 = c5d_h2 = None
        for lbl, dfn, ifn, rfn, sidx, eod_t in SPECS:
            df_r = run_strategy(orb5_d, day_lookup, nf_ctx, all_dates, slip, dfn, ifn, rfn, sidx, eod_t)
            ev = eval_split(df_r, mid_date)
            if lbl == "00_BENCH_A8":
                a8_h2 = ev["h2"]["net"]
            elif lbl == "01_BENCH_V12_C5D":
                c5d_h2 = ev["h2"]["net"]
            lines.append(fmt_courtroom(
                lbl, ev,
                a8_h2 if lbl not in ("00_BENCH_A8", "01_BENCH_V12_C5D") else None,
                c5d_h2 if lbl not in ("00_BENCH_A8", "01_BENCH_V12_C5D") else None,
            ))
            if slip == 0.0005:
                saved_05[lbl] = (df_r, ev)

    lines.append("=" * 150)
    lines.append("+5 MIN LATE ENTRY STRESS TEST @ 0.05%/leg (Benchmarks + Top-4 Blind H2 Challengers)")
    challengers = [k for k in saved_05.keys() if k not in ("00_BENCH_A8", "01_BENCH_V12_C5D")]
    top4 = sorted(challengers, key=lambda k: (saved_05[k][1]["h2"]["net"] + saved_05[k][1]["full"]["net"]), reverse=True)[:4]
    spec_map = {s[0]: s for s in SPECS}
    for nm in ["00_BENCH_A8", "01_BENCH_V12_C5D"] + top4:
        _, dfn, ifn, rfn, sidx, eod_t = spec_map[nm]
        df_lt = run_strategy(orb5_d, day_lookup, nf_ctx, all_dates, 0.0005, dfn, ifn, rfn, sidx + 1, eod_t)
        lines.append(fmt_courtroom(f"{nm[:16]}_+5mLt", eval_split(df_lt, mid_date)))

    lines.append("=" * 150)
    best_ch = top4[0]
    lines.append(f"MONTHLY NET P&L @ 0.05%/leg: 00_BENCH_A8 vs 01_BENCH_V12_C5D vs {best_ch}")
    y0 = saved_05["00_BENCH_A8"][1]["full"].get("ym", pd.Series(dtype=float))
    y1 = saved_05["01_BENCH_V12_C5D"][1]["full"].get("ym", pd.Series(dtype=float))
    y2 = saved_05[best_ch][1]["full"].get("ym", pd.Series(dtype=float))
    for ym in sorted(set(y0.index) | set(y1.index) | set(y2.index)):
        lines.append(
            f"{ym} | A8_BENCH:{y0.get(ym,0.0):+7.0f} | V12_C5D:{y1.get(ym,0.0):+7.0f} | BEST_P2:{y2.get(ym,0.0):+7.0f}"
        )

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
