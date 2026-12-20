#!/usr/bin/env python3
"""
V12 "BEAT ORB5_PRO A8" CHALLENGER LAB (60 NSE Stocks, 1Y Real Fyers 5m Data)
Benchmark to Beat: 00_CHAMP_ORB5_A8 (V9 Winner: Nifty 5D-Down + ORB5 Short + 11:00 AM 2-Bar VWAP Exit)

Tests 5 GENUINELY NEW Institutional Price-Action Challengers (ZERO lagging EMAs, ZERO lookahead):
  C1 — Cross-Sectional Relative Weakness Short (09:30 / 09:45):
       Ranks all 60 stocks by (Stock %chg - Nifty %chg) + RVOL15 + Close near Day Low (< VWAP)
  C2 — Gap-Up Exhaustion / Supply Trap Fade Short (09:30-11:00):
       Overnight Gap-Up (+1.0% to +5.5%) failing below VWAP & breaking 15m Low (works even on UP/flat days)
  C3 — Volatility Compression + PDL / 5D-Low Breakdown Short (09:30-11:00):
       Tight prev-day range (< 0.90x 10d Avg Range) OR 5-Day Low breakdown with volume expansion
  C4 — Midday VWAP Dead-Cat Bounce Rejection Short (10:00-12:30):
       Waits out chaotic 09:15-10:00 open; shorts weak stocks (<= -0.8%) rejecting Session VWAP with tight bounce SL
  C5 — Next-Gen ORB5 Upgrades:
       - C5A: Rank ORB5 by Relative Weakness (instead of pure RVOL5)
       - C5B: A4 + A8 Double Confluence (Stock 5D-Down AND Nifty 5D-Down)
       - C5C: Tiered Risk Adaptive A8 (Rs 750 when Stock+Nifty BOTH 5D-Down, Rs 350 when Nifty-only 5D-Down)
       - C5D: Tiered Risk A4 OR A8 (Rs 700 on double confluence, Rs 400 on single)
       - C5E: Nifty 3-Day Down regime filter

Evaluates EVERY challenger on 0.05% (Heavy) & 0.10% (Brutal) slippage, +5m Late Entry stress,
H1/H2, Oct-Dec, NoTop3, Green Months, Max DD, and Return/DD Ratio (RoDD).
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


# ===================== TICK HELPERS =====================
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


# ===================== FYERS LOGIN =====================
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
                "appType": app_type, "code_challenge": "", "state": "bt12", "scope": "",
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


# ===================== DATA FETCH =====================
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


def build_nifty_ctx(nf_df: pd.DataFrame) -> dict:
    ctx = {}
    if nf_df.empty:
        return ctx
    closes = []
    prev_c = None
    for d, g in nf_df.groupby("date_str"):
        g = g.sort_values("dt").reset_index(drop=True)
        b915 = g[g["time_str"] == "09:15"]
        b925 = g[g["time_str"] == "09:25"]
        b940 = g[g["time_str"] == "09:40"]
        if prev_c is not None and len(b915) == 1 and len(closes) >= 5:
            c920 = float(b915["close"].iloc[0])
            c930 = float(b925["close"].iloc[0]) if len(b925) == 1 else c920
            c945 = float(b940["close"].iloc[0]) if len(b940) == 1 else c930
            ctx[d] = {
                "chg_920": (c920 - prev_c) / prev_c * 100.0,
                "chg_930": (c930 - prev_c) / prev_c * 100.0,
                "chg_945": (c945 - prev_c) / prev_c * 100.0,
                "nf_5d_down": prev_c < closes[-5],
                "nf_5d_up": prev_c >= closes[-5],
                "nf_3d_down": prev_c < closes[-3],
            }
        dc = float(g["close"].iloc[-1])
        closes.append(dc)
        prev_c = dc
    return ctx


# ===================== COSTS & SIZING =====================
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
        if rps <= risk_rs * 1.15:
            ideal = 1
        else:
            return 0
    else:
        ideal = raw
    max_q = int((rem_margin * MIS_LEV) / entry_px)
    return min(max_q, ideal) if max_q >= 1 else 0


# ===================== UNIFIED SHORT SIMULATOR =====================
def sim_short_exit(day_df, fill_idx, raw_fill, sl_px, qty, slip_pct,
                   vwap_after="11:00", eod_time="15:10", tgt_px=None):
    if fill_idx is None or fill_idx >= len(day_df) - 1 or raw_fill >= sl_px:
        return None
    entry_px = raw_fill * (1.0 - slip_pct)
    exit_px = None
    reason = "EOD"
    vwap_cnt = 0

    for j in range(fill_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi = float(row["high"])
        lo = float(row["low"])
        cl = float(row["close"])
        vw = float(row["vwap"]) if not pd.isna(row["vwap"]) else cl

        if hi >= sl_px:
            exit_px, reason = sl_px * (1.0 + slip_pct), "SL"
            break
        if tgt_px is not None and lo <= tgt_px:
            exit_px, reason = tgt_px * (1.0 + slip_pct), "TGT"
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


# ===================== PRECOMPUTE ALL CHALLENGER SIGNALS =====================
def precompute_challengers(symbol_dfs: dict, nf_ctx: dict):
    sig_orb5 = {}
    sig_cs930 = {}
    sig_cs945 = {}
    sig_gapfade = {}
    sig_nr_pdl = {}
    sig_midvwap = {}
    day_lookup = {}

    for sym, df in symbol_dfs.items():
        dates = sorted(df["date_str"].unique())
        if len(dates) < 15:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}

        daily_hist = []
        v5_hist, v15_hist, v30_hist = [], [], []

        for d in dates:
            day_df = groups[d].copy()
            tp = (day_df["high"] + day_df["low"] + day_df["close"]) / 3.0
            cum_v = day_df["volume"].cumsum().replace(0, np.nan)
            day_df["vwap"] = (tp * day_df["volume"]).cumsum() / cum_v
            day_lookup[(sym, d)] = day_df

            bar0 = day_df[day_df["time_str"] == "09:15"]
            ib15 = day_df[day_df["time_str"].isin(["09:15", "09:20", "09:25"])]
            ib30 = day_df[(day_df["time_str"] >= "09:15") & (day_df["time_str"] <= "09:40")]

            v5_t = float(bar0["volume"].iloc[0]) if len(bar0) == 1 else 0.0
            v15_t = float(ib15["volume"].sum()) if len(ib15) == 3 else 0.0
            v30_t = float(ib30["volume"].sum()) if len(ib30) == 6 else 0.0

            if (d in nf_ctx and len(daily_hist) >= 10 and len(v5_hist) >= 5
                    and len(v15_hist) >= 5 and len(bar0) == 1 and len(ib15) == 3):
                nf = nf_ctx[d]
                prev_c = daily_hist[-1]["c"]
                prev_l = daily_hist[-1]["l"]
                prev_rng = daily_hist[-1]["rng"]
                avg_rng10 = float(np.mean([x["rng"] for x in daily_hist[-10:]]))
                low_5d = min(x["l"] for x in daily_hist[-5:])
                stock_5d_down = prev_c < daily_hist[-5]["c"]

                v5_avg = float(np.mean(v5_hist[-14:]))
                v15_avg = float(np.mean(v15_hist[-14:]))
                v30_avg = float(np.mean(v30_hist[-14:])) if len(v30_hist) >= 5 else 0.0

                if prev_c > 100.0 and v5_avg > 0 and v15_avg > 0:
                    # ---- BENCHMARK & C5: ORB5_PRO ----
                    op0 = float(bar0["open"].iloc[0])
                    hi0 = float(bar0["high"].iloc[0])
                    lo0 = float(bar0["low"].iloc[0])
                    cl0 = float(bar0["close"].iloc[0])
                    rng0 = hi0 - lo0
                    if rng0 > 0 and cl0 < op0:
                        body0 = (op0 - cl0) / rng0
                        rvol5 = v5_t / v5_avg
                        if body0 >= 0.45 and rvol5 >= 2.0:
                            en = tick_round(lo0, "down")
                            sl = tick_round(hi0, "up")
                            if sl > en and 0.40 <= (sl - en) / en * 100.0 <= 3.50:
                                stk_chg920 = (cl0 - prev_c) / prev_c * 100.0
                                rw920 = nf["chg_920"] - stk_chg920
                                sig_orb5.setdefault(d, []).append({
                                    "sym": sym, "trig": en, "sl": sl,
                                    "rvol5": rvol5, "rw920": rw920,
                                    "stock_5d_down": stock_5d_down,
                                    "start_idx": 1, "cutoff": "10:30",
                                })

                    # ---- 15m Opening Block ----
                    o15 = float(ib15["open"].iloc[0])
                    h15 = float(ib15["high"].max())
                    l15 = float(ib15["low"].min())
                    c15 = float(ib15["close"].iloc[-1])
                    vw15 = float(ib15["vwap"].iloc[-1])
                    rvol15 = v15_t / v15_avg
                    rng15 = h15 - l15

                    # ---- C1A: Cross-Sectional Relative Weakness @ 09:30 ----
                    stk_chg930 = (c15 - prev_c) / prev_c * 100.0
                    rw930 = nf["chg_930"] - stk_chg930
                    if rng15 > 0 and rvol15 >= 1.5 and c15 < vw15 and c15 < o15 and rw930 >= 0.70:
                        if (c15 - l15) / rng15 <= 0.30:
                            en = tick_round(l15, "down")
                            sl = tick_round(h15, "up")
                            if sl > en and 0.40 <= (sl - en) / en * 100.0 <= 3.00:
                                sig_cs930.setdefault(d, []).append({
                                    "sym": sym, "trig": en, "sl": sl,
                                    "rank": rw930 * min(rvol15, 4.0), "rw": rw930,
                                    "rvol": rvol15, "stock_5d_down": stock_5d_down,
                                    "start_idx": 3, "cutoff": "11:00",
                                })

                    # ---- C1B: Cross-Sectional Relative Weakness @ 09:45 ----
                    if len(ib30) == 6 and v30_avg > 0:
                        o30 = float(ib30["open"].iloc[0])
                        h30 = float(ib30["high"].max())
                        l30 = float(ib30["low"].min())
                        c30 = float(ib30["close"].iloc[-1])
                        vw30 = float(ib30["vwap"].iloc[-1])
                        rvol30 = v30_t / v30_avg
                        rng30 = h30 - l30
                        stk_chg945 = (c30 - prev_c) / prev_c * 100.0
                        rw945 = nf["chg_945"] - stk_chg945
                        if rng30 > 0 and rvol30 >= 1.4 and c30 < vw30 and c30 < o30 and rw945 >= 1.00:
                            if (c30 - l30) / rng30 <= 0.25:
                                en = tick_round(l30, "down")
                                sl = tick_round(h30, "up")
                                if sl > en and 0.40 <= (sl - en) / en * 100.0 <= 3.00:
                                    sig_cs945.setdefault(d, []).append({
                                        "sym": sym, "trig": en, "sl": sl,
                                        "rank": rw945 * min(rvol30, 4.0), "rw": rw945,
                                        "stock_5d_down": stock_5d_down,
                                        "start_idx": 6, "cutoff": "11:30",
                                    })

                    # ---- C2: Overnight Gap-Up Exhaustion Fade Short ----
                    gap_pct = (op0 - prev_c) / prev_c * 100.0
                    if 1.00 <= gap_pct <= 5.50 and rvol15 >= 1.5 and c15 < vw15 and c15 < o15 and rng15 > 0:
                        en = tick_round(l15, "down")
                        sl = tick_round(h15, "up")
                        if sl > en and 0.40 <= (sl - en) / en * 100.0 <= 3.50:
                            sig_gapfade.setdefault(d, []).append({
                                "sym": sym, "trig": en, "sl": sl,
                                "rank": gap_pct * min(rvol15, 4.0),
                                "gap_pct": gap_pct, "prev_c": prev_c,
                                "stock_5d_down": stock_5d_down,
                                "start_idx": 3, "cutoff": "11:00",
                            })

                    # ---- C3: Volatility Compression (NR) / 5D-Low PDL Breakdown ----
                    is_compressed = (avg_rng10 > 0 and prev_rng <= 0.90 * avg_rng10)
                    breaks_pdl = (c15 < prev_l)
                    breaks_5dl = (c15 < low_5d)
                    if (is_compressed or breaks_5dl) and breaks_pdl and c15 < vw15 and c15 < o15 and rvol15 >= 1.5 and rng15 > 0:
                        en = tick_round(l15, "down")
                        sl = tick_round(h15, "up")
                        if sl > en and 0.40 <= (sl - en) / en * 100.0 <= 3.00:
                            sig_nr_pdl.setdefault(d, []).append({
                                "sym": sym, "trig": en, "sl": sl,
                                "rank": rvol15, "is_nr": is_compressed, "is_5dl": breaks_5dl,
                                "stock_5d_down": stock_5d_down,
                                "start_idx": 3, "cutoff": "11:00",
                            })

                    # ---- C4: Midday Dead-Cat Bounce VWAP Rejection Short (10:00-12:30) ----
                    if len(ib30) == 6 and float(ib30["close"].iloc[-1]) < float(ib30["vwap"].iloc[-1]):
                        if (float(ib30["close"].iloc[-1]) - prev_c) / prev_c * 100.0 <= -0.80 and rvol15 >= 1.3:
                            for j in range(9, len(day_df) - 2):
                                row = day_df.iloc[j]
                                t_str = row["time_str"]
                                if t_str > "12:25":
                                    break
                                oj, hj, lj, cj = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
                                vwj = float(row["vwap"])
                                if hj >= vwj * 0.9985 and cj < vwj and cj < oj:
                                    nxt_o = float(day_df.iloc[j + 1]["open"])
                                    sl_j = tick_round(max(hj, float(day_df.iloc[j - 1]["high"])), "up")
                                    if sl_j > nxt_o:
                                        sl_pct = (sl_j - nxt_o) / nxt_o * 100.0
                                        if 0.35 <= sl_pct <= 2.20:
                                            sig_midvwap.setdefault(d, []).append({
                                                "sym": sym, "fill_idx": j + 1, "raw_fill": nxt_o, "sl": sl_j,
                                                "sig_time": t_str, "rank": rvol15,
                                                "stock_5d_down": stock_5d_down,
                                            })
                                    break

            if v5_t > 0:
                v5_hist.append(v5_t)
            if v15_t > 0:
                v15_hist.append(v15_t)
            if v30_t > 0:
                v30_hist.append(v30_t)
            if len(day_df):
                hi_d, lo_d = float(day_df["high"].max()), float(day_df["low"].min())
                daily_hist.append({"h": hi_d, "l": lo_d, "c": float(day_df["close"].iloc[-1]), "rng": hi_d - lo_d})

    return sig_orb5, sig_cs930, sig_cs945, sig_gapfade, sig_nr_pdl, sig_midvwap, day_lookup


# ===================== PORTFOLIO RUNNERS =====================
def run_pending_short(sig_map, day_lookup, nf_ctx, slip_pct,
                      nf_filter=None, item_filter=None, rank_key="rank",
                      max_trades=3, vwap_after="11:00", risk_fn=None, delay_bars=0,
                      use_prevc_tgt=False):
    trades = []
    for d in sorted(nf_ctx.keys()):
        nf = nf_ctx[d]
        if nf_filter and not nf_filter(nf):
            continue
        raw = sig_map.get(d, [])
        if item_filter:
            raw = [x for x in raw if item_filter(x, nf)]
        if not raw:
            continue
        cands = sorted(raw, key=lambda x: -x[rank_key])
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

            day_df = day_lookup[(item["sym"], d)]
            fill_idx = raw_fill = None
            for j in range(item["start_idx"] + delay_bars, len(day_df) - 1):
                row = day_df.iloc[j]
                if row["time_str"] >= item["cutoff"]:
                    break
                o, l = float(row["open"]), float(row["low"])
                if o <= item["trig"]:
                    fill_idx, raw_fill = j, o
                    break
                if l <= item["trig"]:
                    fill_idx, raw_fill = j, item["trig"]
                    break
            if fill_idx is None:
                continue
            tgt_px = item.get("prev_c") if (use_prevc_tgt and item.get("prev_c", 0) < raw_fill) else None
            r = sim_short_exit(day_df, fill_idx, raw_fill, item["sl"], qty, slip_pct, vwap_after, "15:10", tgt_px)
            if r:
                r.update({"date": d, "sym": item["sym"]})
                trades.append(r)
    return pd.DataFrame(trades)


def run_bar_short(sig_map, day_lookup, nf_ctx, slip_pct,
                  nf_filter=None, item_filter=None, max_trades=3,
                  vwap_after="11:30", delay_bars=0):
    trades = []
    for d in sorted(nf_ctx.keys()):
        nf = nf_ctx[d]
        if nf_filter and not nf_filter(nf):
            continue
        raw = sig_map.get(d, [])
        if item_filter:
            raw = [x for x in raw if item_filter(x, nf)]
        if not raw:
            continue
        cands = sorted(raw, key=lambda x: (x["sig_time"], -x["rank"]))
        used_m, taken = 0.0, 0
        for item in cands:
            if taken >= max_trades:
                break
            day_df = day_lookup[(item["sym"], d)]
            f_idx = item["fill_idx"] + delay_bars
            if f_idx >= len(day_df) - 1:
                continue
            raw_fill = float(day_df.iloc[f_idx]["open"])
            if raw_fill >= item["sl"]:
                continue
            qty = calc_qty(raw_fill, item["sl"], RISK_RS, max(0.0, CAPITAL - used_m))
            if qty < 1:
                continue
            used_m += (raw_fill * qty) / MIS_LEV
            taken += 1
            r = sim_short_exit(day_df, f_idx, raw_fill, item["sl"], qty, slip_pct, vwap_after, "15:10")
            if r:
                r.update({"date": d, "sym": item["sym"]})
                trades.append(r)
    return pd.DataFrame(trades)


# ===================== STATS & COMPARISON =====================
def calc_stats(df: pd.DataFrame, mid_date: str) -> dict:
    if df.empty:
        return {"n": 0, "net": -999999.0, "pf": 0.0, "rodd": -99.0, "pass": False}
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

    h1 = float(df.loc[df["date"] < mid_date, "net"].sum())
    h2 = float(df.loc[df["date"] >= mid_date, "net"].sum())
    q4 = float(df.loc[df["date"] >= "2026-10-01", "net"].sum())
    df_no3 = df.sort_values("net", ascending=False).iloc[3:] if n > 10 else df
    no3 = float(df_no3["net"].sum())
    ym = df.groupby(df["date"].str.slice(0, 7))["net"].sum()
    gm = f"{int((ym > 0).sum())}/{len(ym)}"
    ok = (n >= 40 and pf >= 1.50 and h1 > 0 and h2 > 0 and no3 > 0)
    return {
        "n": n, "wr": wr, "pf": pf, "net": net, "h1": h1, "h2": h2,
        "q4": q4, "no3": no3, "gm": gm, "dd": dd, "rodd": rodd, "ls": max_ls,
        "pass": ok, "ym": ym,
    }


def fmt_row(label: str, s: dict, champ_net=None, champ_pf=None) -> str:
    if s["n"] == 0:
        return f"{label:24s} | NO TRADES"
    if champ_net is not None and s["pass"] and s["net"] > champ_net and s["pf"] >= champ_pf:
        tag = "BEAT!"
    else:
        tag = "PASS" if s["pass"] else "FAIL"
    return (
        f"{label:24s} | N:{s['n']:3d} | WR:{s['wr']:4.1f}% | PF:{s['pf']:4.2f} | Net:{s['net']:+7.0f} | "
        f"H1:{s['h1']:+6.0f} H2:{s['h2']:+6.0f} | Oct-D:{s['q4']:+6.0f} | No3:{s['no3']:+6.0f} | "
        f"GM:{s['gm']:5s} | DD:{s['dd']:6.0f} | RoDD:{s['rodd']:4.1f} | LS:{s['ls']:2d} | {tag}"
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
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-07-06"

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")

    sig_orb5, sig_cs930, sig_cs945, sig_gapfade, sig_nr_pdl, sig_midvwap, day_lookup = precompute_challengers(symbol_dfs, nf_ctx)

    def build_runs(slip, delay=0):
        return [
            ("00_CHAMP_ORB5_A8",       run_pending_short(sig_orb5,    day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_920"] < 0.20, None, "rvol5", 3, "11:00", None, delay)),
            ("C1A_RW930_ALL_DAYS",     run_pending_short(sig_cs930,   day_lookup, nf_ctx, slip, lambda n: n["chg_930"] < 0.20, None, "rank", 3, "11:00", None, delay)),
            ("C1B_RW930_NF5DDN",       run_pending_short(sig_cs930,   day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_930"] < 0.20, None, "rank", 3, "11:00", None, delay)),
            ("C1C_RW930_STK5DDN",      run_pending_short(sig_cs930,   day_lookup, nf_ctx, slip, lambda n: n["chg_930"] < 0.20, lambda x, n: x["stock_5d_down"], "rank", 3, "11:00", None, delay)),
            ("C1D_RW945_ALL_DAYS",     run_pending_short(sig_cs945,   day_lookup, nf_ctx, slip, lambda n: n["chg_945"] < 0.20, None, "rank", 3, "11:00", None, delay)),
            ("C1E_RW945_NF5DDN",       run_pending_short(sig_cs945,   day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_945"] < 0.20, None, "rank", 3, "11:00", None, delay)),
            ("C2A_GAPFADE_ALL_VW11A",  run_pending_short(sig_gapfade, day_lookup, nf_ctx, slip, None, None, "rank", 3, "11:00", None, delay)),
            ("C2B_GAPFADE_NFUP_ONLY",  run_pending_short(sig_gapfade, day_lookup, nf_ctx, slip, lambda n: n["nf_5d_up"], None, "rank", 3, "11:00", None, delay)),
            ("C2C_GAPFADE_TGT_PREVC",  run_pending_short(sig_gapfade, day_lookup, nf_ctx, slip, None, None, "rank", 3, "11:00", None, delay, use_prevc_tgt=True)),
            ("C3A_NR_PDL_ALL_DAYS",    run_pending_short(sig_nr_pdl,  day_lookup, nf_ctx, slip, lambda n: n["chg_930"] < 0.20, None, "rank", 3, "11:00", None, delay)),
            ("C3B_NR_PDL_NF5DDN",      run_pending_short(sig_nr_pdl,  day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_930"] < 0.20, None, "rank", 3, "11:00", None, delay)),
            ("C3C_5DL_BREAK_ALL",      run_pending_short(sig_nr_pdl,  day_lookup, nf_ctx, slip, lambda n: n["chg_930"] < 0.20, lambda x, n: x["is_5dl"], "rank", 3, "11:00", None, delay)),
            ("C4A_MIDVWAP_ALL_DAYS",   run_bar_short(sig_midvwap,     day_lookup, nf_ctx, slip, lambda n: n["chg_945"] < 0.20, None, 3, "11:30", delay)),
            ("C4B_MIDVWAP_NF5DDN",     run_bar_short(sig_midvwap,     day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_945"] < 0.20, None, 3, "11:30", delay)),
            ("C4C_MIDVWAP_STK5DDN",    run_bar_short(sig_midvwap,     day_lookup, nf_ctx, slip, lambda n: n["chg_945"] < 0.20, lambda x, n: x["stock_5d_down"], 3, "11:30", delay)),
            ("C5A_ORB5_A8_RWRANK",     run_pending_short(sig_orb5,    day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_920"] < 0.20, None, "rw920", 3, "11:00", None, delay)),
            ("C5B_ORB5_A4+A8_BOTH",    run_pending_short(sig_orb5,    day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_920"] < 0.20, lambda x, n: x["stock_5d_down"], "rvol5", 3, "11:00", None, delay)),
            ("C5C_ORB5_A8_TIERED_SZ",  run_pending_short(sig_orb5,    day_lookup, nf_ctx, slip, lambda n: n["nf_5d_down"] and n["chg_920"] < 0.20, None, "rvol5", 3, "11:00", lambda x, n: 750.0 if x["stock_5d_down"] else 350.0, delay)),
            ("C5D_ORB5_A4_OR_A8_SZ",   run_pending_short(sig_orb5,    day_lookup, nf_ctx, slip, lambda n: n["chg_920"] < 0.20, lambda x, n: n["nf_5d_down"] or x["stock_5d_down"], "rvol5", 3, "11:00", lambda x, n: 700.0 if (n["nf_5d_down"] and x["stock_5d_down"]) else 400.0, delay)),
            ("C5E_ORB5_NF3DDN",        run_pending_short(sig_orb5,    day_lookup, nf_ctx, slip, lambda n: n["nf_3d_down"] and n["chg_920"] < 0.20, None, "rvol5", 3, "11:00", None, delay)),
        ]

    lines = [
        f"V12 BEAT-ORB5 CHALLENGER LAB — 5 NEW INSTITUTIONAL ARCHETYPES ({len(symbol_dfs)}/60 Stocks | Split: {mid_date})",
        "Target to BEAT: 00_CHAMP_ORB5_A8 | Gate: N>=40, PF>=1.50, H1>0, H2>0, NoTop3>0 | RoDD = Net / |MaxDD|",
        "=" * 144,
    ]

    saved_05 = {}
    for slip, stag in [(0.0005, "0.05% Heavy/Realistic"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        runs = build_runs(slip, delay=0)
        champ_s = calc_stats(runs[0][1], mid_date)
        lines.append(fmt_row(runs[0][0], champ_s))
        if slip == 0.0005:
            saved_05[runs[0][0]] = (runs[0][1], champ_s)
        for nm, df_r in runs[1:]:
            st = calc_stats(df_r, mid_date)
            lines.append(fmt_row(nm, st, champ_s["net"], champ_s["pf"]))
            if slip == 0.0005:
                saved_05[nm] = (df_r, st)

    lines.append("=" * 144)
    lines.append("+5 MIN LATE ENTRY TORTURE TEST @ 0.05%/leg (Champion vs Top-4 Challengers)")
    late_map = dict(build_runs(0.0005, delay=1))
    top4 = sorted(
        [k for k in saved_05.keys() if k != "00_CHAMP_ORB5_A8"],
        key=lambda k: ((100000.0 if saved_05[k][1]["pass"] else 0.0) + saved_05[k][1]["net"]),
        reverse=True,
    )[:4]
    lines.append(fmt_row("00_CHAMP_ORB5_A8_+5mLt", calc_stats(late_map["00_CHAMP_ORB5_A8"], mid_date)))
    for nm in top4:
        lines.append(fmt_row(f"{nm[:17]}_+5mLt", calc_stats(late_map[nm], mid_date)))

    lines.append("=" * 144)
    t1, t2 = top4[0], top4[1]
    lines.append(f"MONTHLY NET P&L @ 0.05%/leg: CHAMP_A8 vs {t1} vs {t2}")
    y0 = saved_05["00_CHAMP_ORB5_A8"][1].get("ym", pd.Series(dtype=float))
    y1 = saved_05[t1][1].get("ym", pd.Series(dtype=float))
    y2 = saved_05[t2][1].get("ym", pd.Series(dtype=float))
    for ym in sorted(set(y0.index) | set(y1.index) | set(y2.index)):
        lines.append(
            f"{ym} | CHAMP_A8:{y0.get(ym,0.0):+7.0f} | TOP1:{y1.get(ym,0.0):+7.0f} | TOP2:{y2.get(ym,0.0):+7.0f}"
        )

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
