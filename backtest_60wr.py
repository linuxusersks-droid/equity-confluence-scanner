#!/usr/bin/env python3
"""
V11 ICT BOS + FIB GOLDEN POCKET (0.618-0.65) + FVG BACKTEST (15m Real Fyers Data, 1 Year)
Tests the EXACT Instagram/ICT playbook from screenshots with ZERO lookahead:
  1) 15-Minute Chart (direct 15m Fyers history)
  2) Causal Break of Structure (BOS): close > confirmed Pivot High (L=2, R=2) for Long; mirrored for Short
  3) Golden Pocket Fib: 0.618 - 0.65 retracement of the BOS impulse leg (plus wider 0.50-0.705 comparison)
  4) FVG Confluence: 3-candle Fair Value Gap (C3.low > C1.high) overlapping the Golden Pocket
  5) Entry: Limit order at 0.618 / FVG overlap top; SL: just below FVG bottom (plus 0.786 SL comparison)
  6) Risk: 1% of Rs 27,000 (Rs 270) as per screenshot AND Rs 500 (for A8 benchmark parity)
  7) Targets: 1:5 R:R (exact screenshot claim), 1:3, 1:2, and Impulse Swing High (Fib 0.0)

Tests BOTH:
  - Part A: Intraday MIS (5x leverage, 15:00 EOD square-off) across 60 NSE Stocks
  - Part B: Multi-Day Cash Swing (1x, holds overnight until SL/Target, realistic gap-through SL & delivery charges)
  - Part C: NIFTY 50 Index (15m points-based, Long & Short)
Evaluated at 0.05%/leg (Heavy) & 0.10%/leg (Brutal) slippage + H1/H2 + Oct-Dec + NoTop3 + Max DD + Max LS.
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
                "appType": app_type, "code_challenge": "", "state": "bt11", "scope": "",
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


# ===================== DATA FETCH (15m DIRECT) =====================
def fetch_symbol_15m(fyers, fy_sym: str, lookback_days: int) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = fy_sym.replace(":", "_").replace("&", "_")
    cache_file = CACHE_DIR / f"{safe_name}_15m_{lookback_days}d.csv"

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
        nxt = min(cur + timedelta(days=95), end_dt)
        payload = {
            "symbol": fy_sym, "resolution": "15", "date_format": "1",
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
    df = df[(df["time_str"] >= "09:15") & (df["time_str"] <= "15:15")].reset_index(drop=True)
    df.to_csv(cache_file, index=False)
    return df


def build_nifty_regime(nf_df: pd.DataFrame) -> dict:
    ctx = {}
    if nf_df.empty:
        return ctx
    closes = []
    prev_c = None
    for d, g in nf_df.groupby("date_str"):
        g = g.sort_values("dt")
        if prev_c is not None and len(closes) >= 5:
            ctx[d] = {"nf_5d_down": prev_c < closes[-5], "nf_5d_up": prev_c >= closes[-5]}
        dc = float(g["close"].iloc[-1])
        closes.append(dc)
        prev_c = dc
    return ctx


# ===================== COSTS =====================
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


def fyers_delivery_charges(qty: int, buy_px: float, sell_px: float) -> float:
    buy_val = qty * buy_px
    sell_val = qty * sell_px
    turnover = buy_val + sell_val
    stt = 0.001 * turnover
    exch = 0.0000307 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00015 * buy_val
    gst = 0.18 * (exch + sebi)
    dp = 15.0
    return stt + exch + sebi + stamp + gst + dp


# ===================== STRICTLY CAUSAL ICT BOS + GOLDEN POCKET + FVG ENGINE =====================
def scan_ict_setups_on_df(df: pd.DataFrame, sym: str, side: str = "LONG",
                          fib_lo: float = 0.618, fib_hi: float = 0.650,
                          pivot_lr: int = 2, max_setup_age: int = 25,
                          sl_mode: str = "FVG", tgt_mode: str = "5R",
                          intraday_only: bool = True, max_entry_time: str = "13:45",
                          is_index: bool = False):
    if len(df) < 30:
        return []

    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    c = df["close"].to_numpy(dtype=float)
    dates = df["date_str"].to_numpy()
    times = df["time_str"].to_numpy()
    n = len(df)

    last_sh_idx, last_sh_px = -1, -1.0
    last_sl_idx, last_sl_px = -1, 1e18
    broken_sh_idx = -1
    broken_sl_idx = -1

    active_setup = None
    open_trade = None
    trades = []

    for i in range(2 * pivot_lr + 1, n):
        # 1) Manage currently OPEN trade first
        if open_trade is not None:
            tr = open_trade
            ex_px = None
            reason = None

            if side == "LONG":
                if o[i] <= tr["sl"]:
                    ex_px, reason = o[i], "SL_GAP"
                elif l[i] <= tr["sl"]:
                    ex_px, reason = tr["sl"], "SL"
                elif tr["tgt"] is not None and o[i] >= tr["tgt"]:
                    ex_px, reason = o[i], "TGT_GAP"
                elif tr["tgt"] is not None and h[i] >= tr["tgt"]:
                    ex_px, reason = tr["tgt"], "TGT"
                elif intraday_only and (times[i] >= "15:00" or dates[i] != tr["entry_date"]):
                    ex_px, reason = c[i] if dates[i] == tr["entry_date"] else o[i], "EOD"
                elif not intraday_only and (i - tr["entry_idx"] >= 25 * 10):
                    ex_px, reason = c[i], "TIME10D"
            else:
                if o[i] >= tr["sl"]:
                    ex_px, reason = o[i], "SL_GAP"
                elif h[i] >= tr["sl"]:
                    ex_px, reason = tr["sl"], "SL"
                elif tr["tgt"] is not None and o[i] <= tr["tgt"]:
                    ex_px, reason = o[i], "TGT_GAP"
                elif tr["tgt"] is not None and l[i] <= tr["tgt"]:
                    ex_px, reason = tr["tgt"], "TGT"
                elif intraday_only and (times[i] >= "15:00" or dates[i] != tr["entry_date"]):
                    ex_px, reason = c[i] if dates[i] == tr["entry_date"] else o[i], "EOD"
                elif not intraday_only and (i - tr["entry_idx"] >= 25 * 10):
                    ex_px, reason = c[i], "TIME10D"

            if ex_px is not None:
                tr["exit_date"] = dates[i]
                tr["exit_time"] = times[i]
                tr["raw_exit"] = ex_px
                tr["reason"] = reason
                trades.append(tr)
                open_trade = None
            continue

        # 2) Confirm causal Swing High / Swing Low at p = i - pivot_lr
        p = i - pivot_lr
        win_h = h[p - pivot_lr: p + pivot_lr + 1]
        win_l = l[p - pivot_lr: p + pivot_lr + 1]
        if h[p] == win_h.max() and np.sum(win_h == h[p]) == 1:
            last_sh_idx, last_sh_px = p, h[p]
        if l[p] == win_l.min() and np.sum(win_l == l[p]) == 1:
            last_sl_idx, last_sl_px = p, l[p]

        # 3) Check if active setup triggers entry on bar i (using ONLY bars <= i-1)
        if active_setup is not None:
            st = active_setup
            if (i - st["bos_idx"] > max_setup_age) or (intraday_only and dates[i] != st["bos_date"] and (i - st["bos_idx"] > 12)):
                active_setup = None
            elif side == "LONG" and l[i] < st["imp_low"]:
                active_setup = None
            elif side == "SHORT" and h[i] > st["imp_high"]:
                active_setup = None
            else:
                imp_rng = st["imp_high"] - st["imp_low"]
                if imp_rng > 0:
                    if side == "LONG":
                        gp_top = st["imp_high"] - fib_lo * imp_rng
                        gp_bot = st["imp_high"] - fib_hi * imp_rng
                        confluent = [f for f in st["fvgs"] if (f[0] <= gp_top and f[1] >= gp_bot)]
                        if confluent:
                            f_lo, f_hi = confluent[-1]
                            trig_px = min(f_hi, gp_top)
                            if sl_mode == "FVG":
                                sl_px = tick_round(f_lo, "down") - (0.0 if is_index else nse_tick_size(f_lo))
                            else:
                                sl_px = tick_round(st["imp_high"] - 0.786 * imp_rng, "down")
                            if not intraday_only or times[i] <= max_entry_time:
                                if l[i] <= trig_px and trig_px > sl_px:
                                    raw_fill = min(o[i], trig_px)
                                    sl_pct = (raw_fill - sl_px) / raw_fill * 100.0
                                    min_sl = 0.08 if is_index else 0.20
                                    max_sl = 1.50 if is_index else 2.50
                                    if raw_fill > sl_px and min_sl <= sl_pct <= max_sl:
                                        r_pt = raw_fill - sl_px
                                        if tgt_mode == "5R":
                                            tgt_px = raw_fill + 5.0 * r_pt
                                        elif tgt_mode == "3R":
                                            tgt_px = raw_fill + 3.0 * r_pt
                                        elif tgt_mode == "2R":
                                            tgt_px = raw_fill + 2.0 * r_pt
                                        elif tgt_mode == "SH":
                                            tgt_px = st["imp_high"]
                                        else:
                                            tgt_px = None

                                        if l[i] <= sl_px:
                                            trades.append({
                                                "sym": sym, "side": side,
                                                "entry_date": dates[i], "entry_time": times[i],
                                                "exit_date": dates[i], "exit_time": times[i],
                                                "entry_idx": i, "raw_fill": raw_fill,
                                                "sl": sl_px, "tgt": tgt_px, "raw_exit": sl_px,
                                                "reason": "SL_SAMEBAR", "sl_pct": sl_pct,
                                            })
                                        else:
                                            open_trade = {
                                                "sym": sym, "side": side,
                                                "entry_date": dates[i], "entry_time": times[i],
                                                "entry_idx": i, "raw_fill": raw_fill,
                                                "sl": sl_px, "tgt": tgt_px, "sl_pct": sl_pct,
                                            }
                                        active_setup = None
                                        continue
                    else:
                        gp_bot = st["imp_low"] + fib_lo * imp_rng
                        gp_top = st["imp_low"] + fib_hi * imp_rng
                        confluent = [f for f in st["fvgs"] if (f[1] >= gp_bot and f[0] <= gp_top)]
                        if confluent:
                            f_lo, f_hi = confluent[-1]
                            trig_px = max(f_lo, gp_bot)
                            if sl_mode == "FVG":
                                sl_px = tick_round(f_hi, "up") + (0.0 if is_index else nse_tick_size(f_hi))
                            else:
                                sl_px = tick_round(st["imp_low"] + 0.786 * imp_rng, "up")
                            if not intraday_only or times[i] <= max_entry_time:
                                if h[i] >= trig_px and sl_px > trig_px:
                                    raw_fill = max(o[i], trig_px)
                                    sl_pct = (sl_px - raw_fill) / raw_fill * 100.0
                                    min_sl = 0.08 if is_index else 0.20
                                    max_sl = 1.50 if is_index else 2.50
                                    if sl_px > raw_fill and min_sl <= sl_pct <= max_sl:
                                        r_pt = sl_px - raw_fill
                                        if tgt_mode == "5R":
                                            tgt_px = raw_fill - 5.0 * r_pt
                                        elif tgt_mode == "3R":
                                            tgt_px = raw_fill - 3.0 * r_pt
                                        elif tgt_mode == "2R":
                                            tgt_px = raw_fill - 2.0 * r_pt
                                        elif tgt_mode == "SH":
                                            tgt_px = st["imp_low"]
                                        else:
                                            tgt_px = None

                                        if h[i] >= sl_px:
                                            trades.append({
                                                "sym": sym, "side": side,
                                                "entry_date": dates[i], "entry_time": times[i],
                                                "exit_date": dates[i], "exit_time": times[i],
                                                "entry_idx": i, "raw_fill": raw_fill,
                                                "sl": sl_px, "tgt": tgt_px, "raw_exit": sl_px,
                                                "reason": "SL_SAMEBAR", "sl_pct": sl_pct,
                                            })
                                        else:
                                            open_trade = {
                                                "sym": sym, "side": side,
                                                "entry_date": dates[i], "entry_time": times[i],
                                                "entry_idx": i, "raw_fill": raw_fill,
                                                "sl": sl_px, "tgt": tgt_px, "sl_pct": sl_pct,
                                            }
                                        active_setup = None
                                        continue

            # Update impulse extreme & record new impulse FVG AFTER bar i closes
            if active_setup is not None:
                if side == "LONG":
                    if h[i] > active_setup["imp_high"]:
                        active_setup["imp_high"] = h[i]
                    if i >= 2 and l[i] > h[i - 2]:
                        active_setup["fvgs"].append((h[i - 2], l[i]))
                else:
                    if l[i] < active_setup["imp_low"]:
                        active_setup["imp_low"] = l[i]
                    if i >= 2 and h[i] < l[i - 2]:
                        active_setup["fvgs"].append((h[i], l[i - 2]))

        # 4) Detect NEW Break of Structure (BOS) at close of bar i
        if side == "LONG":
            if last_sh_idx > broken_sh_idx and last_sh_px > 0 and c[i] > last_sh_px:
                lb_start = max(0, (last_sl_idx if last_sl_idx > last_sh_idx else last_sh_idx - 10))
                imp_low = float(l[lb_start: i + 1].min())
                imp_high = float(h[lb_start: i + 1].max())
                fvgs = []
                for k in range(max(2, lb_start + 2), i + 1):
                    if l[k] > h[k - 2]:
                        fvgs.append((float(h[k - 2]), float(l[k])))
                broken_sh_idx = last_sh_idx
                if imp_high > imp_low:
                    active_setup = {
                        "bos_idx": i, "bos_date": dates[i],
                        "imp_low": imp_low, "imp_high": imp_high, "fvgs": fvgs,
                    }
        else:
            if last_sl_idx > broken_sl_idx and last_sl_px < 1e17 and c[i] < last_sl_px:
                lb_start = max(0, (last_sh_idx if last_sh_idx > last_sl_idx else last_sl_idx - 10))
                imp_high = float(h[lb_start: i + 1].max())
                imp_low = float(l[lb_start: i + 1].min())
                fvgs = []
                for k in range(max(2, lb_start + 2), i + 1):
                    if h[k] < l[k - 2]:
                        fvgs.append((float(h[k]), float(l[k - 2])))
                broken_sl_idx = last_sl_idx
                if imp_high > imp_low:
                    active_setup = {
                        "bos_idx": i, "bos_date": dates[i],
                        "imp_low": imp_low, "imp_high": imp_high, "fvgs": fvgs,
                    }

    return trades


# ===================== PORTFOLIO SIZING & REPORTING =====================
def evaluate_portfolio(all_raw_trades: list, nf_ctx: dict, slip_pct: float,
                       risk_rs: float, intraday_only: bool, regime_filter: str = None,
                       max_concurrent: int = 3):
    if not all_raw_trades:
        return pd.DataFrame()

    raw_df = pd.DataFrame(all_raw_trades).sort_values(["entry_date", "entry_time", "sym"]).reset_index(drop=True)
    accepted = []

    if intraday_only:
        for d, grp in raw_df.groupby("entry_date"):
            if regime_filter == "NF_5D_UP" and not nf_ctx.get(d, {}).get("nf_5d_up", False):
                continue
            if regime_filter == "NF_5D_DN" and not nf_ctx.get(d, {}).get("nf_5d_down", False):
                continue
            used_m = 0.0
            taken = 0
            for _, row in grp.iterrows():
                if taken >= max_concurrent:
                    break
                raw_fill = float(row["raw_fill"])
                sl_px = float(row["sl"])
                raw_exit = float(row["raw_exit"])
                side = row["side"]
                rps = abs(raw_fill - sl_px)
                if rps <= 0:
                    continue
                ideal_q = int(risk_rs / rps)
                if ideal_q < 1:
                    ideal_q = 1 if rps <= risk_rs * 1.15 else 0
                rem_m = max(0.0, CAPITAL - used_m)
                max_q = int((rem_m * MIS_LEV) / raw_fill)
                qty = min(ideal_q, max_q)
                if qty < 1:
                    continue
                used_m += (raw_fill * qty) / MIS_LEV
                taken += 1

                if side == "LONG":
                    en_px = raw_fill * (1.0 + slip_pct)
                    ex_px = raw_exit * (1.0 - slip_pct)
                    gross = (ex_px - en_px) * qty
                    chg = fyers_intraday_charges(qty, en_px, ex_px)
                else:
                    en_px = raw_fill * (1.0 - slip_pct)
                    ex_px = raw_exit * (1.0 + slip_pct)
                    gross = (en_px - ex_px) * qty
                    chg = fyers_intraday_charges(qty, ex_px, en_px)

                accepted.append({
                    "date": d, "sym": row["sym"], "side": side,
                    "net": gross - chg, "charges": chg, "reason": row["reason"],
                })
    else:
        open_pos = []
        for _, row in raw_df.iterrows():
            d = row["entry_date"]
            if regime_filter == "NF_5D_UP" and not nf_ctx.get(d, {}).get("nf_5d_up", False):
                continue
            open_pos = [p for p in open_pos if (p["exit_date"], p["exit_time"]) > (d, row["entry_time"])]
            if len(open_pos) >= max_concurrent:
                continue
            used_cap = sum(p["val"] for p in open_pos)
            rem_cap = max(0.0, CAPITAL - used_cap)

            raw_fill = float(row["raw_fill"])
            sl_px = float(row["sl"])
            raw_exit = float(row["raw_exit"])
            rps = abs(raw_fill - sl_px)
            if rps <= 0:
                continue
            ideal_q = int(risk_rs / rps)
            if ideal_q < 1:
                ideal_q = 1 if rps <= risk_rs * 1.15 else 0
            max_q = int(rem_cap / raw_fill)
            qty = min(ideal_q, max_q)
            if qty < 1:
                continue

            en_px = raw_fill * (1.0 + slip_pct)
            ex_px = raw_exit * (1.0 - slip_pct)
            gross = (ex_px - en_px) * qty
            chg = fyers_delivery_charges(qty, en_px, ex_px)
            open_pos.append({"exit_date": row["exit_date"], "exit_time": row["exit_time"], "val": raw_fill * qty})
            accepted.append({
                "date": d, "sym": row["sym"], "side": "LONG",
                "net": gross - chg, "charges": chg, "reason": row["reason"],
            })

    return pd.DataFrame(accepted)


def fmt_stats(label: str, df: pd.DataFrame, mid_date: str) -> str:
    if df.empty:
        return f"{label:26s} | NO TRADES"
    df = df.sort_values("date").reset_index(drop=True)
    n = len(df)
    wr = 100.0 * (df["net"] > 0).sum() / n
    pos = float(df.loc[df["net"] > 0, "net"].sum())
    neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    pf = pos / neg if neg > 0 else 9.99
    net = float(df["net"].sum())
    tgt_pct = 100.0 * df["reason"].str.startswith("TGT").sum() / n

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
    ok = "PASS" if (n >= 30 and pf >= 1.30 and h1 > 0 and h2 > 0 and no3 > 0) else "FAIL"
    return (
        f"{label:26s} | N:{n:3d} | WR:{wr:4.1f}% (Tgt:{tgt_pct:4.1f}%) | PF:{pf:4.2f} | Net:{net:+7.0f} | "
        f"H1:{h1:+6.0f} H2:{h2:+6.0f} | Oct-D:{q4:+6.0f} | No3:{no3:+6.0f} | GM:{gm:5s} | DD:{dd:6.0f} | LS:{max_ls:2d} | {ok}"
    )


def fmt_index_pts(label: str, raw_trades: list, slip_pts_rt: float, mid_date: str) -> str:
    if not raw_trades:
        return f"{label:26s} | NO TRADES"
    rows = []
    for r in raw_trades:
        pts = (r["raw_exit"] - r["raw_fill"]) if r["side"] == "LONG" else (r["raw_fill"] - r["raw_exit"])
        rows.append({"date": r["entry_date"], "pts": pts - slip_pts_rt, "reason": r["reason"]})
    df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    n = len(df)
    wr = 100.0 * (df["pts"] > 0).sum() / n
    pos = float(df.loc[df["pts"] > 0, "pts"].sum())
    neg = abs(float(df.loc[df["pts"] <= 0, "pts"].sum()))
    pf = pos / neg if neg > 0 else 9.99
    tot = float(df["pts"].sum())
    tgt_pct = 100.0 * df["reason"].str.startswith("TGT").sum() / n
    eq = df["pts"].cumsum()
    dd = float((eq - eq.cummax()).min())
    h1 = float(df.loc[df["date"] < mid_date, "pts"].sum())
    h2 = float(df.loc[df["date"] >= mid_date, "pts"].sum())
    return (
        f"{label:26s} | N:{n:3d} | WR:{wr:4.1f}% (Tgt:{tgt_pct:4.1f}%) | PF:{pf:4.2f} | "
        f"Pts:{tot:+7.1f} | H1:{h1:+6.1f} H2:{h2:+6.1f} | MaxDD:{dd:6.1f} pts"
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
    nf_df = fetch_symbol_15m(fyers, NIFTY_SYMBOL, LOOKBACK_DAYS)
    nf_ctx = build_nifty_regime(nf_df)
    all_dates = sorted(nf_ctx.keys())
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-07-03"

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_15m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars (15m)")

    def collect_stocks(side, fib_lo, fib_hi, sl_mode, tgt_mode, intraday_only):
        out = []
        for sym, df in symbol_dfs.items():
            out.extend(scan_ict_setups_on_df(
                df, sym, side=side, fib_lo=fib_lo, fib_hi=fib_hi,
                sl_mode=sl_mode, tgt_mode=tgt_mode, intraday_only=intraday_only,
            ))
        return out

    raw_sets = {
        # Part A: Intraday MIS (60 Stocks)
        "A1_EXACT_1PCT_5R_LONG":   (collect_stocks("LONG",  0.618, 0.650, "FVG", "5R", True),  270.0, True,  None),
        "A2_EXACT_R500_5R_LONG":   (collect_stocks("LONG",  0.618, 0.650, "FVG", "5R", True),  500.0, True,  None),
        "A3_GP_FVG_3R_LONG":       (collect_stocks("LONG",  0.618, 0.650, "FVG", "3R", True),  500.0, True,  None),
        "A4_GP_FVG_2R_LONG":       (collect_stocks("LONG",  0.618, 0.650, "FVG", "2R", True),  500.0, True,  None),
        "A5_GP_FVG_SWINGHI_LONG":  (collect_stocks("LONG",  0.618, 0.650, "FVG", "SH", True),  500.0, True,  None),
        "A6_WIDE_OTE_2R_LONG":     (collect_stocks("LONG",  0.500, 0.705, "FVG", "2R", True),  500.0, True,  None),
        "A7_SL786_2R_LONG":        (collect_stocks("LONG",  0.618, 0.650, "786", "2R", True),  500.0, True,  None),
        "A8_GP_FVG_2R_5DUP_ONLY":  (collect_stocks("LONG",  0.618, 0.650, "FVG", "2R", True),  500.0, True,  "NF_5D_UP"),
        "A9_MIRROR_SHORT_5R":      (collect_stocks("SHORT", 0.618, 0.650, "FVG", "5R", True),  500.0, True,  None),
        "A10_MIRROR_SHORT_2R":     (collect_stocks("SHORT", 0.618, 0.650, "FVG", "2R", True),  500.0, True,  None),
        "A11_MIRROR_SHORT_2R_5DDN":(collect_stocks("SHORT", 0.618, 0.650, "FVG", "2R", True),  500.0, True,  "NF_5D_DN"),
        # Part B: Multi-Day Cash Swing (1x Delivery — gives 15m 1:5 full time to play out)
        "B1_SWING_EXACT_1PCT_5R":  (collect_stocks("LONG",  0.618, 0.650, "FVG", "5R", False), 270.0, False, None),
        "B2_SWING_GP_FVG_3R":      (collect_stocks("LONG",  0.618, 0.650, "FVG", "3R", False), 500.0, False, None),
        "B3_SWING_GP_FVG_2R":      (collect_stocks("LONG",  0.618, 0.650, "FVG", "2R", False), 500.0, False, None),
        "B4_SWING_GP_SWINGHI":     (collect_stocks("LONG",  0.618, 0.650, "FVG", "SH", False), 500.0, False, None),
        "B5_SWING_WIDE_OTE_2R":    (collect_stocks("LONG",  0.500, 0.705, "FVG", "2R", False), 500.0, False, None),
    }

    lines = [
        f"V11 ICT BOS + GOLDEN POCKET (0.618-0.65) + FVG BACKTEST ({len(symbol_dfs)}/60 Stocks | 15m | Split: {mid_date})",
        "Exact Screenshot Check: 15m BOS -> Fib 0.618-0.65 -> FVG overlap -> SL below FVG -> 1:5 R:R (1% Risk = Rs 270)",
        "Gate: N>=30, PF>=1.30, BOTH H1>0 & H2>0, Profitable even WITHOUT Top-3 trades",
        "=" * 144,
    ]

    for slip, stag in [(0.0005, "0.05% Heavy/Realistic"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        for lbl, (raw_t, r_rs, is_intra, reg) in raw_sets.items():
            df_p = evaluate_portfolio(raw_t, nf_ctx, slip, r_rs, is_intra, reg)
            lines.append(fmt_stats(lbl, df_p, mid_date))

    # Part C: NIFTY 50 Index 15m (Points-based, 6 pts round-trip cost/slippage)
    lines.append("=" * 144)
    lines.append("PART C: NIFTY 50 INDEX (15m Spot Points, after 6 pts round-trip slippage/cost)")
    for lbl, side, flo, fhi, tgt, intra in [
        ("NF_INTRA_LONG_5R_EXACT", "LONG",  0.618, 0.650, "5R", True),
        ("NF_INTRA_LONG_2R",       "LONG",  0.618, 0.650, "2R", True),
        ("NF_INTRA_LONG_OTE_2R",   "LONG",  0.500, 0.705, "2R", True),
        ("NF_INTRA_SHORT_2R",      "SHORT", 0.618, 0.650, "2R", True),
        ("NF_SWING_LONG_5R_EXACT", "LONG",  0.618, 0.650, "5R", False),
        ("NF_SWING_LONG_2R",       "LONG",  0.618, 0.650, "2R", False),
        ("NF_SWING_SHORT_2R",      "SHORT", 0.618, 0.650, "2R", False),
    ]:
        nf_tr = scan_ict_setups_on_df(nf_df, "NIFTY50", side=side, fib_lo=flo, fib_hi=fhi,
                                      sl_mode="FVG", tgt_mode=tgt, intraday_only=intra, is_index=True)
        lines.append(fmt_index_pts(lbl, nf_tr, 6.0, mid_date))

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
