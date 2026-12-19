#!/usr/bin/env python3
"""
V10 BULL-REGIME LONG DISCOVERY + ALL-WEATHER COMBO TEST (60 Stocks, 1Y Real Fyers 5m)
Designed to pair with locked V9 A8 SHORT (Nifty 5-Day DOWN) with ZERO overlap!

Tests 4 Price-Action Long Archetypes ONLY on Nifty 5-Day UP days (NO lagging EMAs):
  L1 — VWAP Pullback / Dip-Buy Long (09:35-11:30): Strong 15m green open -> pullback to VWAP -> bullish reclaim
  L2 — Liquidity Sweep / Failed-Short Reversal Long (09:35-12:00): PDL sweep or red 09:15 trap -> 2-bar VWAP reclaim
  L3 — 10:15 AM Tight Coil Breakout Long (10:15-13:00): Above VWAP + tight 20m coil near 1h High -> breakout
  L4 — 15m ORB Control with 5D-UP + VWAP_11A Exit (tests if V9 regime + V7 exit saves simple ORB Long)

Evaluated at BOTH 0.05%/leg (Heavy) & 0.10%/leg (Brutal) slippage + Top-3 Removal + H1/H2 + Oct-Dec,
then combined with exact A8 SHORT into a Zero-Overlap All-Weather Portfolio + Monthly Table.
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
                "appType": app_type, "code_challenge": "", "state": "bt10", "scope": "",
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
    prev_close = None
    closes = []
    for d, g in nf_df.groupby("date_str"):
        g = g.sort_values("dt").reset_index(drop=True)
        bar0 = g[g["time_str"] == "09:15"]
        bar2 = g[g["time_str"] == "09:25"]
        bar11 = g[g["time_str"] == "10:10"]
        if prev_close is not None and len(bar0) == 1 and len(closes) >= 5:
            c920 = float(bar0["close"].iloc[0])
            c930 = float(bar2["close"].iloc[0]) if len(bar2) == 1 else c920
            c1015 = float(bar11["close"].iloc[0]) if len(bar11) == 1 else c930
            nf_5d_down = prev_close < closes[-5]
            ctx[d] = {
                "chg_920": (c920 - prev_close) / prev_close * 100.0,
                "chg_930": (c930 - prev_close) / prev_close * 100.0,
                "chg_1015": (c1015 - prev_close) / prev_close * 100.0,
                "nf_5d_down": nf_5d_down,
                "nf_5d_up": not nf_5d_down,
            }
        dc = float(g["close"].iloc[-1])
        closes.append(dc)
        prev_close = dc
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


def calc_qty(entry_px: float, sl_px: float, side: str, rem_margin: float) -> int:
    rps = (entry_px - sl_px) if side == "LONG" else (sl_px - entry_px)
    if rps <= 0 or entry_px <= 0:
        return 0
    raw = int(RISK_RS / rps)
    if raw < 1:
        if rps <= RISK_RS * 1.15:
            ideal = 1
        else:
            return 0
    else:
        ideal = raw
    max_q = int((rem_margin * MIS_LEV) / entry_px)
    return min(max_q, ideal) if max_q >= 1 else 0


# ===================== EXECUTION ENGINE =====================
def sim_trade_long(day_df, fill_idx, raw_fill, sl_px, qty, slip_pct,
                   tgt_r=None, vwap_2bar_after="11:00", eod_time="15:10"):
    if fill_idx is None or fill_idx >= len(day_df) - 1 or raw_fill <= sl_px:
        return None
    r_pt = raw_fill - sl_px
    entry_px = raw_fill * (1.0 + slip_pct)
    tgt_px = (raw_fill + tgt_r * r_pt) if tgt_r else None

    exit_px = None
    reason = "EOD"
    vwap_cnt = 0

    for j in range(fill_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
        vw = float(row["vwap"]) if not pd.isna(row["vwap"]) else cl

        if lo <= sl_px:
            exit_px, reason = sl_px * (1.0 - slip_pct), "SL"
            break
        if tgt_px is not None and hi >= tgt_px:
            exit_px, reason = tgt_px * (1.0 - slip_pct), "TGT"
            break
        if t_str >= eod_time:
            exit_px, reason = cl * (1.0 - slip_pct), "EOD"
            break
        if vwap_2bar_after and j > fill_idx and t_str >= vwap_2bar_after:
            if cl < vw:
                vwap_cnt += 1
                if vwap_cnt >= 2:
                    exit_px, reason = cl * (1.0 - slip_pct), "VWAP"
                    break
            else:
                vwap_cnt = 0

    if exit_px is None:
        exit_px = float(day_df["close"].iloc[-1]) * (1.0 - slip_pct)

    gross = (exit_px - entry_px) * qty
    charges = fyers_intraday_charges(qty, entry_px, exit_px)
    return {"net": gross - charges, "charges": charges, "reason": reason}


def sim_trade_short_a8(day_df, trig_px, sl_px, qty, slip_pct):
    fill_idx = raw_fill = None
    for j in range(1, len(day_df) - 1):
        row = day_df.iloc[j]
        if row["time_str"] >= "10:30":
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
        if t_str >= "15:10":
            exit_px, reason = cl * (1.0 + slip_pct), "EOD"
            break
        if j > fill_idx and t_str >= "11:00":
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


# ===================== PRECOMPUTE ALL ARCHETYPE SIGNALS =====================
def precompute_all_signals(symbol_dfs: dict, nf_ctx: dict):
    sig_a8 = {}
    sig_l1 = {}
    sig_l2_pdl = {}
    sig_l2_trap = {}
    sig_l3 = {}
    sig_l4 = {}
    day_lookup = {}

    for sym, df in symbol_dfs.items():
        dates = sorted(df["date_str"].unique())
        if len(dates) < 10:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}

        daily_hist = []
        v5_hist, v15_hist, v60_hist = [], [], []

        for d in dates:
            day_df = groups[d].copy()
            tp = (day_df["high"] + day_df["low"] + day_df["close"]) / 3.0
            cum_v = day_df["volume"].cumsum().replace(0, np.nan)
            day_df["vwap"] = (tp * day_df["volume"]).cumsum() / cum_v
            day_lookup[(sym, d)] = day_df

            bar0 = day_df[day_df["time_str"] == "09:15"]
            ib15 = day_df[day_df["time_str"].isin(["09:15", "09:20", "09:25"])]
            ib60 = day_df[(day_df["time_str"] >= "09:15") & (day_df["time_str"] <= "10:10")]

            v5_today = float(bar0["volume"].iloc[0]) if len(bar0) == 1 else 0.0
            v15_today = float(ib15["volume"].sum()) if len(ib15) == 3 else 0.0
            v60_today = float(ib60["volume"].sum()) if len(ib60) >= 10 else 0.0

            if len(daily_hist) >= 5 and len(v5_hist) >= 5 and len(v15_hist) >= 5 and len(bar0) == 1 and len(ib15) == 3:
                prev_c = daily_hist[-1]["c"]
                prev_l = daily_hist[-1]["l"]
                c_5d_ago = daily_hist[-5]["c"]
                stock_5d_up = prev_c > c_5d_ago
                v5_avg = float(np.mean(v5_hist[-14:]))
                v15_avg = float(np.mean(v15_hist[-14:]))
                v60_avg = float(np.mean(v60_hist[-14:])) if len(v60_hist) >= 5 else 0.0

                if prev_c > 100.0 and v5_avg > 0 and v15_avg > 0:
                    # ---- A8 SHORT SIGNAL ----
                    op0, hi0, lo0, cl0 = float(bar0["open"].iloc[0]), float(bar0["high"].iloc[0]), float(bar0["low"].iloc[0]), float(bar0["close"].iloc[0])
                    rng0 = hi0 - lo0
                    if rng0 > 0 and cl0 < op0:
                        body0 = (op0 - cl0) / rng0
                        rvol5 = v5_today / v5_avg
                        if body0 >= 0.45 and rvol5 >= 2.0:
                            en = tick_round(lo0, "down")
                            sl = tick_round(hi0, "up")
                            if sl > en and 0.40 <= (sl - en) / en * 100.0 <= 3.50:
                                sig_a8.setdefault(d, []).append({"sym": sym, "trig": en, "sl": sl, "rank": rvol5})

                    # ---- 15m Opening Stats ----
                    or_o = float(ib15["open"].iloc[0])
                    or_c = float(ib15["close"].iloc[-1])
                    or_h = float(ib15["high"].max())
                    or_l = float(ib15["low"].min())
                    or_rng = or_h - or_l
                    rvol15 = v15_today / v15_avg
                    vw_930 = float(ib15["vwap"].iloc[-1])

                    # ---- L4: 15m Green ORB Control ----
                    if or_rng > 0 and or_c > or_o and (or_c - or_o) / or_rng >= 0.45 and rvol15 >= 1.8:
                        en4 = tick_round(or_h, "up")
                        sl4 = tick_round(or_l, "down")
                        sl4_pct = (en4 - sl4) / en4 * 100.0 if en4 > sl4 else 99.0
                        if 0.40 <= sl4_pct <= 2.50:
                            sig_l4.setdefault(d, []).append({
                                "sym": sym, "trig": en4, "sl": sl4, "rank": rvol15,
                                "rvol15": rvol15, "stock_5d_up": stock_5d_up,
                            })

                    # ---- L1: VWAP Pullback / Dip-Buy Long (09:35-11:30) ----
                    if or_rng > 0 and or_c > or_o and (or_c - or_o) / or_rng >= 0.40 and or_c > vw_930 and rvol15 >= 1.5:
                        for j in range(3, len(day_df) - 2):
                            row = day_df.iloc[j]
                            t_str = row["time_str"]
                            if t_str > "11:25":
                                break
                            o_j, h_j, l_j, c_j = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
                            vw_j = float(row["vwap"])
                            if l_j <= vw_j * 1.0015 and c_j > vw_j and c_j > o_j:
                                nxt_o = float(day_df.iloc[j + 1]["open"])
                                sl_j = tick_round(min(l_j, float(day_df.iloc[j - 1]["low"])), "down")
                                sl_pct = (nxt_o - sl_j) / nxt_o * 100.0 if nxt_o > sl_j else 99.0
                                if 0.40 <= sl_pct <= 2.50:
                                    sig_l1.setdefault(d, []).append({
                                        "sym": sym, "fill_idx": j + 1, "raw_fill": nxt_o, "sl": sl_j,
                                        "rank": rvol15, "rvol15": rvol15, "stock_5d_up": stock_5d_up,
                                        "sig_time": t_str,
                                    })
                                break

                    # ---- L2A: PDL Liquidity Sweep -> 2-Bar VWAP Reclaim Long (09:35-12:00) ----
                    swept_pdl = False
                    vw_above_cnt = 0
                    run_low = 1e18
                    for j in range(0, len(day_df) - 2):
                        row = day_df.iloc[j]
                        t_str = row["time_str"]
                        l_j, c_j = float(row["low"]), float(row["close"])
                        vw_j = float(row["vwap"])
                        if l_j < run_low:
                            run_low = l_j
                        if t_str <= "10:30" and l_j < prev_l:
                            swept_pdl = True
                        if j >= 3 and swept_pdl and t_str <= "11:55":
                            if c_j > vw_j:
                                vw_above_cnt += 1
                                if vw_above_cnt >= 2:
                                    nxt_o = float(day_df.iloc[j + 1]["open"])
                                    sl_j = tick_round(run_low, "down")
                                    sl_pct = (nxt_o - sl_j) / nxt_o * 100.0 if nxt_o > sl_j else 99.0
                                    if 0.40 <= sl_pct <= 2.50:
                                        sig_l2_pdl.setdefault(d, []).append({
                                            "sym": sym, "fill_idx": j + 1, "raw_fill": nxt_o, "sl": sl_j,
                                            "rank": rvol15, "rvol15": rvol15, "stock_5d_up": stock_5d_up,
                                            "sig_time": t_str,
                                        })
                                    break
                            else:
                                vw_above_cnt = 0

                    # ---- L2B: Red 09:15 Trap (Failed Short) -> 2-Bar VWAP Reclaim Long ----
                    if rng0 > 0 and cl0 < op0 and (op0 - cl0) / rng0 >= 0.40 and (v5_today / v5_avg) >= 1.5:
                        vw_above_cnt = 0
                        run_low = lo0
                        for j in range(1, len(day_df) - 2):
                            row = day_df.iloc[j]
                            t_str = row["time_str"]
                            l_j, c_j = float(row["low"]), float(row["close"])
                            vw_j = float(row["vwap"])
                            if l_j < run_low:
                                run_low = l_j
                            if j >= 3 and t_str <= "11:55":
                                if c_j > vw_j:
                                    vw_above_cnt += 1
                                    if vw_above_cnt >= 2:
                                        nxt_o = float(day_df.iloc[j + 1]["open"])
                                        sl_j = tick_round(run_low, "down")
                                        sl_pct = (nxt_o - sl_j) / nxt_o * 100.0 if nxt_o > sl_j else 99.0
                                        if 0.40 <= sl_pct <= 2.50:
                                            sig_l2_trap.setdefault(d, []).append({
                                                "sym": sym, "fill_idx": j + 1, "raw_fill": nxt_o, "sl": sl_j,
                                                "rank": v5_today / v5_avg, "rvol5": v5_today / v5_avg,
                                                "stock_5d_up": stock_5d_up, "sig_time": t_str,
                                            })
                                        break
                                else:
                                    vw_above_cnt = 0

                    # ---- L3: 10:15 AM Tight Coil Breakout Long (10:15-13:00) ----
                    if len(ib60) == 12 and v60_avg > 0:
                        rvol60 = v60_today / v60_avg
                        h_1h = float(ib60["high"].max())
                        l_1h = float(ib60["low"].min())
                        rng_1h = h_1h - l_1h
                        c_1015 = float(ib60["close"].iloc[-1])
                        vw_1015 = float(ib60["vwap"].iloc[-1])
                        coil = ib60.tail(4)  # 09:55 to 10:10 (20m tight base)
                        c_hi = float(coil["high"].max())
                        c_lo = float(coil["low"].min())
                        c_rng = c_hi - c_lo
                        if (rng_1h > 0 and rvol60 >= 1.3 and c_1015 > vw_1015 and c_1015 > prev_c
                                and c_lo >= vw_1015 * 0.997 and c_rng <= 0.50 * rng_1h
                                and (h_1h - c_1015) / h_1h <= 0.006):
                            en3 = tick_round(h_1h, "up")
                            sl3 = tick_round(c_lo, "down")
                            sl3_pct = (en3 - sl3) / en3 * 100.0 if en3 > sl3 else 99.0
                            if 0.40 <= sl3_pct <= 2.20:
                                sig_l3.setdefault(d, []).append({
                                    "sym": sym, "trig": en3, "sl": sl3, "rank": rvol60,
                                    "rvol60": rvol60, "stock_5d_up": stock_5d_up,
                                })

            if v5_today > 0:
                v5_hist.append(v5_today)
            if v15_today > 0:
                v15_hist.append(v15_today)
            if v60_today > 0:
                v60_hist.append(v60_today)
            if len(day_df):
                daily_hist.append({
                    "h": float(day_df["high"].max()),
                    "l": float(day_df["low"].min()),
                    "c": float(day_df["close"].iloc[-1]),
                })

    return sig_a8, sig_l1, sig_l2_pdl, sig_l2_trap, sig_l3, sig_l4, day_lookup


# ===================== RUNNERS =====================
def run_a8_short(sig_a8, day_lookup, nf_ctx, slip_pct):
    trades = []
    for d in sorted(nf_ctx.keys()):
        nf = nf_ctx[d]
        if not nf["nf_5d_down"] or nf["chg_920"] >= 0.20:
            continue
        cands = sorted(sig_a8.get(d, []), key=lambda x: -x["rank"])
        used_m, taken = 0.0, 0
        for item in cands:
            if taken >= 3:
                break
            qty = calc_qty(item["trig"], item["sl"], "SHORT", max(0.0, CAPITAL - used_m))
            if qty < 1:
                continue
            used_m += (item["trig"] * qty) / MIS_LEV
            taken += 1
            r = sim_trade_short_a8(day_lookup[(item["sym"], d)], item["trig"], item["sl"], qty, slip_pct)
            if r:
                r.update({"date": d, "sym": item["sym"], "side": "SHORT"})
                trades.append(r)
    return pd.DataFrame(trades)


def run_bar_entry_long(sig_map, day_lookup, nf_ctx, slip_pct,
                       nf_filter=None, item_filter=None, tgt_r=None,
                       vwap_after="11:00", max_trades=3, delay_bars=0):
    trades = []
    for d in sorted(nf_ctx.keys()):
        nf = nf_ctx[d]
        if not nf["nf_5d_up"]:
            continue
        if nf_filter and not nf_filter(nf):
            continue
        raw = sig_map.get(d, [])
        if item_filter:
            raw = [x for x in raw if item_filter(x)]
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
            if raw_fill <= item["sl"]:
                continue
            qty = calc_qty(raw_fill, item["sl"], "LONG", max(0.0, CAPITAL - used_m))
            if qty < 1:
                continue
            used_m += (raw_fill * qty) / MIS_LEV
            taken += 1
            r = sim_trade_long(day_df, f_idx, raw_fill, item["sl"], qty, slip_pct, tgt_r, vwap_after)
            if r:
                r.update({"date": d, "sym": item["sym"], "side": "LONG"})
                trades.append(r)
    return pd.DataFrame(trades)


def run_pending_long(sig_map, day_lookup, nf_ctx, slip_pct,
                     start_idx, cutoff, nf_filter=None, item_filter=None,
                     tgt_r=None, vwap_after="11:00", max_trades=3, delay_bars=0):
    trades = []
    for d in sorted(nf_ctx.keys()):
        nf = nf_ctx[d]
        if not nf["nf_5d_up"]:
            continue
        if nf_filter and not nf_filter(nf):
            continue
        raw = sig_map.get(d, [])
        if item_filter:
            raw = [x for x in raw if item_filter(x)]
        if not raw:
            continue
        cands = sorted(raw, key=lambda x: -x["rank"])
        used_m, taken = 0.0, 0
        for item in cands:
            if taken >= max_trades:
                break
            qty = calc_qty(item["trig"], item["sl"], "LONG", max(0.0, CAPITAL - used_m))
            if qty < 1:
                continue
            used_m += (item["trig"] * qty) / MIS_LEV
            taken += 1
            day_df = day_lookup[(item["sym"], d)]
            fill_idx = raw_fill = None
            for j in range(start_idx + delay_bars, len(day_df) - 1):
                row = day_df.iloc[j]
                if row["time_str"] >= cutoff:
                    break
                o, h = float(row["open"]), float(row["high"])
                if o >= item["trig"]:
                    fill_idx, raw_fill = j, o
                    break
                if h >= item["trig"]:
                    fill_idx, raw_fill = j, item["trig"]
                    break
            if fill_idx is None:
                continue
            r = sim_trade_long(day_df, fill_idx, raw_fill, item["sl"], qty, slip_pct, tgt_r, vwap_after)
            if r:
                r.update({"date": d, "sym": item["sym"], "side": "LONG"})
                trades.append(r)
    return pd.DataFrame(trades)


# ===================== METRICS & REPORT =====================
def calc_stats(df: pd.DataFrame, mid_date: str) -> dict:
    if df.empty:
        return {"n": 0, "net": -999999.0, "pf": 0.0, "pass": False}
    df = df.sort_values("date").reset_index(drop=True)
    n = len(df)
    wr = 100.0 * (df["net"] > 0).sum() / n
    pos = float(df.loc[df["net"] > 0, "net"].sum())
    neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    pf = pos / neg if neg > 0 else 9.99
    net = float(df["net"].sum())

    eq = df["net"].cumsum()
    dd = float((eq - eq.cummax()).min())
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
    ok = (n >= 40 and pf >= 1.30 and h1 > 0 and h2 > 0 and no3 > 0)
    return {
        "n": n, "wr": wr, "pf": pf, "net": net, "h1": h1, "h2": h2,
        "q4": q4, "no3": no3, "gm": gm, "dd": dd, "ls": max_ls, "pass": ok, "ym": ym,
    }


def fmt_row(label: str, s: dict) -> str:
    if s["n"] == 0:
        return f"{label:24s} | NO TRADES"
    tag = "PASS" if s["pass"] else "FAIL"
    return (
        f"{label:24s} | N:{s['n']:3d} | WR:{s['wr']:4.1f}% | PF:{s['pf']:4.2f} | Net:{s['net']:+7.0f} | "
        f"H1:{s['h1']:+6.0f} H2:{s['h2']:+6.0f} | Oct-D:{s['q4']:+6.0f} | No3:{s['no3']:+6.0f} | "
        f"GM:{s['gm']:5s} | DD:{s['dd']:6.0f} | LS:{s['ls']:2d} | {tag}"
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
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-06-30"
    up_days = sum(1 for v in nf_ctx.values() if v["nf_5d_up"])
    dn_days = sum(1 for v in nf_ctx.values() if v["nf_5d_down"])

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")

    sig_a8, sig_l1, sig_l2_pdl, sig_l2_trap, sig_l3, sig_l4, day_lookup = precompute_all_signals(symbol_dfs, nf_ctx)

    def run_all_longs(slip, delay=0):
        return [
            ("L1A_VWAP_PB_VWAP11A",   run_bar_entry_long(sig_l1, day_lookup, nf_ctx, slip, lambda n: n["chg_930"] > -0.20, None, None, "11:00", 3, delay)),
            ("L1B_VWAP_PB_2R_TGT",    run_bar_entry_long(sig_l1, day_lookup, nf_ctx, slip, lambda n: n["chg_930"] > -0.20, None, 2.0,  None,    3, delay)),
            ("L1C_VWAP_PB_RV2+5DUP",  run_bar_entry_long(sig_l1, day_lookup, nf_ctx, slip, lambda n: n["chg_930"] > -0.20, lambda x: x["rvol15"] >= 2.0 and x["stock_5d_up"], None, "11:00", 3, delay)),
            ("L2A_PDL_SWEEP_VWAP",    run_bar_entry_long(sig_l2_pdl,  day_lookup, nf_ctx, slip, None, None, None, "11:00", 3, delay)),
            ("L2B_RED_TRAP_VWAP11A",  run_bar_entry_long(sig_l2_trap, day_lookup, nf_ctx, slip, None, None, None, "11:00", 3, delay)),
            ("L2C_RED_TRAP_5DUP",     run_bar_entry_long(sig_l2_trap, day_lookup, nf_ctx, slip, None, lambda x: x["stock_5d_up"], None, "11:00", 3, delay)),
            ("L2D_RED_TRAP_2R_TGT",   run_bar_entry_long(sig_l2_trap, day_lookup, nf_ctx, slip, None, None, 2.0,  None,    3, delay)),
            ("L3A_COIL1015_VWAP1130", run_pending_long(sig_l3, day_lookup, nf_ctx, slip, 12, "13:00", lambda n: n["chg_1015"] > -0.20, None, None, "11:30", 3, delay)),
            ("L3B_COIL1015_2R_TGT",   run_pending_long(sig_l3, day_lookup, nf_ctx, slip, 12, "13:00", lambda n: n["chg_1015"] > -0.20, None, 2.0,  None,    3, delay)),
            ("L3C_COIL1015_5DUP",     run_pending_long(sig_l3, day_lookup, nf_ctx, slip, 12, "13:00", lambda n: n["chg_1015"] > -0.20, lambda x: x["stock_5d_up"], None, "11:30", 3, delay)),
            ("L4A_ORB15_5DUP_VW11A",  run_pending_long(sig_l4, day_lookup, nf_ctx, slip, 3, "11:00", lambda n: n["chg_930"] > -0.10, lambda x: x["stock_5d_up"], None, "11:00", 3, delay)),
            ("L4B_ORB15_5DUP_2R",     run_pending_long(sig_l4, day_lookup, nf_ctx, slip, 3, "11:00", lambda n: n["chg_930"] > -0.10, lambda x: x["stock_5d_up"], 2.0,  None,    3, delay)),
        ]

    lines = [
        f"V10 BULL-REGIME LONG DISCOVERY + ALL-WEATHER COMBO ({len(symbol_dfs)}/60 stocks | Split: {mid_date})",
        f"Regime Split: Nifty 5D-UP = {up_days} days (Longs ONLY) | Nifty 5D-DOWN = {dn_days} days (A8 Short ONLY) -> 0 Overlap",
        "Gate: N>=40, PF>=1.30, BOTH H1>0 & H2>0, Profitable even WITHOUT Top-3 trades",
        "=" * 138,
    ]

    saved_05 = {}
    best_long_name = None
    best_long_score = -1e9

    for slip, stag in [(0.0005, "0.05% Heavy/Realistic"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        df_a8 = run_a8_short(sig_a8, day_lookup, nf_ctx, slip)
        s_a8 = calc_stats(df_a8, mid_date)
        lines.append(fmt_row("BENCH_A8_SHORT_5DDN", s_a8))

        long_runs = run_all_longs(slip, delay=0)
        for nm, df_l in long_runs:
            s_l = calc_stats(df_l, mid_date)
            lines.append(fmt_row(nm, s_l))
            if slip == 0.0005:
                saved_05[nm] = (df_l, s_l)
                score = (100000.0 if s_l["pass"] else 0.0) + s_l["net"]
                if score > best_long_score:
                    best_long_score = score
                    best_long_name = nm
        if slip == 0.0005:
            saved_05["BENCH_A8_SHORT_5DDN"] = (df_a8, s_a8)

        best_df_this_slip = dict(long_runs).get(best_long_name, pd.DataFrame())
        df_combo = pd.concat([df_a8, best_df_this_slip], ignore_index=True)
        lines.append(fmt_row(f"COMBO_A8+{best_long_name[:14]}", calc_stats(df_combo, mid_date)))

    lines.append("=" * 138)
    lines.append("+5 MIN LATE ENTRY STRESS TEST @ 0.05%/leg (Top Long Candidates)")
    late_map = dict(run_all_longs(0.0005, delay=1))
    top3_longs = sorted(
        [k for k in saved_05.keys() if k != "BENCH_A8_SHORT_5DDN"],
        key=lambda k: ((100000.0 if saved_05[k][1]["pass"] else 0.0) + saved_05[k][1]["net"]),
        reverse=True,
    )[:3]
    for nm in top3_longs:
        lines.append(fmt_row(f"{nm[:17]}_+5mLt", calc_stats(late_map[nm], mid_date)))

    lines.append("=" * 138)
    lines.append(f"MONTHLY NET P&L @ 0.05%/leg: A8_SHORT vs {best_long_name} vs ALL_WEATHER_COMBO")
    df_a8_05, s_a8_05 = saved_05["BENCH_A8_SHORT_5DDN"]
    df_bl_05, s_bl_05 = saved_05[best_long_name]
    s_cb_05 = calc_stats(pd.concat([df_a8_05, df_bl_05], ignore_index=True), mid_date)
    ym_a8 = s_a8_05.get("ym", pd.Series(dtype=float))
    ym_bl = s_bl_05.get("ym", pd.Series(dtype=float))
    ym_cb = s_cb_05.get("ym", pd.Series(dtype=float))
    for ym in sorted(set(ym_a8.index) | set(ym_bl.index) | set(ym_cb.index)):
        lines.append(
            f"{ym} | A8_SHORT:{ym_a8.get(ym,0.0):+7.0f} | BEST_LONG:{ym_bl.get(ym,0.0):+7.0f} | ALL_WEATHER:{ym_cb.get(ym,0.0):+7.0f}"
        )

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
