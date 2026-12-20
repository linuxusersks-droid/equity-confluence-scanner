#!/usr/bin/env python3
"""
PHASE-1 QUANT X-RAY & FEATURE DISCOVERY LAB (60 NSE Stocks, 1Y Real Fyers 5m)
STRICT ANTI-OVERFITTING PROTOCOL:
  - First 50% of trading days = H1 DISCOVERY SET (all X-Ray tables computed strictly on H1)
  - Second 50% of trading days = H2 BLIND LOCKBOX (untouched in Phase-1; reserved for Phase-2 blind test)

X-Ray Modules (Zero Lagging EMAs, Zero Lookahead):
  1) ORB5_PRO Winner vs SL-Loser Anatomy (what actually separates winners from V-reversal traps)
  2) Daily ATR(14) Exhaustion Curve (Short Continuation fuel vs Oversold Capitulation Long bounce)
  3) 60-Stock Real-Time Internal Market Breadth (% of 60 stocks < VWAP) vs Nifty 5D-Down (A8)
  4) Institutional Sector Contagion (Lone Wolf vs Sector-Wide Basket Liquidation)
  5) 10:00 AM Institutional TWAP Footprint (VWAP Pinning % + Down-Volume Dominance)
  6) Afternoon Exit Clock & MIS Short-Covering Curve (13:30 -> 15:10)
  7) H1 Portfolio Preview: Raw Structural Hypotheses vs A8 Benchmark (0.05% & 0.10% slippage)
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


def calc_qty(entry_px: float, sl_px: float, side: str, risk_rs: float, rem_margin: float) -> int:
    rps = (entry_px - sl_px) if side == "LONG" else (sl_px - entry_px)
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
                "appType": app_type, "code_challenge": "", "state": "xray1", "scope": "",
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


# ===================== CORE FEATURE BUILDER (STRICTLY CAUSAL) =====================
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
        b955 = g[g["time_str"] == "09:55"]
        if prev_c is not None and len(b915) == 1 and len(closes) >= 5:
            c920 = float(b915["close"].iloc[0])
            c930 = float(b925["close"].iloc[0]) if len(b925) == 1 else c920
            c1000 = float(b955["close"].iloc[0]) if len(b955) == 1 else c930
            ctx[d] = {
                "chg_920": (c920 - prev_c) / prev_c * 100.0,
                "chg_930": (c930 - prev_c) / prev_c * 100.0,
                "chg_1000": (c1000 - prev_c) / prev_c * 100.0,
                "nf_5d_down": prev_c < closes[-5],
            }
        dc = float(g["close"].iloc[-1])
        closes.append(dc)
        prev_c = dc
    return ctx


def build_universe_features(symbol_dfs: dict, nf_ctx: dict):
    day_lookup = {}
    snap_by_date = {}
    orb5_by_date = {}
    twap_by_date = {}
    cap_by_date = {}

    for sym, df in symbol_dfs.items():
        sec = SECTOR_MAP.get(sym, "OTHER")
        dates = sorted(df["date_str"].unique())
        if len(dates) < 20:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}

        daily_hist = []
        v5_hist, v15_hist, v45_hist = [], [], []

        for d in dates:
            day_df = groups[d].copy()
            tp = (day_df["high"] + day_df["low"] + day_df["close"]) / 3.0
            cum_v = day_df["volume"].cumsum().replace(0, np.nan)
            day_df["vwap"] = (tp * day_df["volume"]).cumsum() / cum_v
            day_lookup[(sym, d)] = day_df

            b915 = day_df[day_df["time_str"] == "09:15"]
            ib15 = day_df[day_df["time_str"].isin(["09:15", "09:20", "09:25"])]
            ib45 = day_df[(day_df["time_str"] >= "09:15") & (day_df["time_str"] <= "09:55")]

            v5_t = float(b915["volume"].iloc[0]) if len(b915) == 1 else 0.0
            v15_t = float(ib15["volume"].sum()) if len(ib15) == 3 else 0.0
            v45_t = float(ib45["volume"].sum()) if len(ib45) == 9 else 0.0

            if (d in nf_ctx and len(daily_hist) >= 14 and len(v5_hist) >= 5
                    and len(v15_hist) >= 5 and len(b915) == 1 and len(ib15) == 3):
                prev_c = daily_hist[-1]["c"]
                prev_l = daily_hist[-1]["l"]
                prev_h = daily_hist[-1]["h"]
                atr14 = float(np.mean([x["tr"] for x in daily_hist[-14:]]))
                atr14_pct = (atr14 / prev_c * 100.0) if prev_c > 0 else 0.0
                prev_rng_atr = ((prev_h - prev_l) / atr14) if atr14 > 0 else 1.0
                stock_5d_down = prev_c < daily_hist[-5]["c"]

                v5_avg = float(np.mean(v5_hist[-14:]))
                v15_avg = float(np.mean(v15_hist[-14:]))
                v45_avg = float(np.mean(v45_hist[-14:])) if len(v45_hist) >= 5 else 0.0

                if prev_c > 100.0 and atr14 > 0 and v5_avg > 0 and v15_avg > 0:
                    op0 = float(b915["open"].iloc[0])
                    hi0 = float(b915["high"].iloc[0])
                    lo0 = float(b915["low"].iloc[0])
                    cl0 = float(b915["close"].iloc[0])
                    vw0 = float(b915["vwap"].iloc[0])
                    rng0 = hi0 - lo0

                    o15 = float(ib15["open"].iloc[0])
                    c15 = float(ib15["close"].iloc[-1])
                    vw15 = float(ib15["vwap"].iloc[-1])
                    rvol15 = v15_t / v15_avg

                    c45 = float(ib45["close"].iloc[-1]) if len(ib45) == 9 else c15
                    vw45 = float(ib45["vwap"].iloc[-1]) if len(ib45) == 9 else vw15

                    snap_by_date.setdefault(d, []).append({
                        "sym": sym, "sec": sec,
                        "red_920": cl0 < op0, "blw_pc_920": cl0 < prev_c, "blw_vw_920": cl0 < vw0,
                        "blw_vw_930": c15 < vw15, "red_930": c15 < o15,
                        "blw_vw_1000": c45 < vw45, "chg_930": (c15 - prev_c) / prev_c * 100.0,
                        "chg_1000": (c45 - prev_c) / prev_c * 100.0,
                    })

                    # 1) ORB5_PRO Candidate + Rich Microstructure Features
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
                                        "rvol5": rvol5, "body0": body0, "sl_pct": sl_pct,
                                        "bar0_atr": rng0 / atr14,
                                        "drop_pc_atr": (prev_c - lo0) / atr14,
                                        "atr14_pct": atr14_pct, "prev_rng_atr": prev_rng_atr,
                                        "gap_pct": (op0 - prev_c) / prev_c * 100.0,
                                        "stock_5d_down": stock_5d_down,
                                        "pdl_break": lo0 < prev_l,
                                    })

                    # 2) 10:00 AM Institutional TWAP Footprint Candidates
                    if len(ib45) == 9 and v45_avg > 0 and c45 < vw45 and c45 < prev_c:
                        rvol45 = v45_t / v45_avg
                        if rvol45 >= 1.25:
                            pin_ratio = float((ib45["close"] < ib45["vwap"]).mean())
                            red_vol = float(ib45.loc[ib45["close"] < ib45["open"], "volume"].sum())
                            tot_vol = float(ib45["volume"].sum())
                            dvd = (red_vol / tot_vol) if tot_vol > 0 else 0.0
                            drop_1000_atr = (prev_c - c45) / atr14
                            rec_hi = float(ib45.tail(4)["high"].max())
                            sl_tw = tick_round(max(vw45 * 1.002, rec_hi), "up")
                            if len(day_df) > 12:
                                en_tw = float(day_df.iloc[9]["open"])
                                if sl_tw > en_tw:
                                    sl_pct = (sl_tw - en_tw) / en_tw * 100.0
                                    if 0.35 <= sl_pct <= 2.50:
                                        twap_by_date.setdefault(d, []).append({
                                            "sym": sym, "sec": sec, "fill_idx": 9,
                                            "raw_fill": en_tw, "sl": sl_tw, "sl_pct": sl_pct,
                                            "rvol45": rvol45, "pin_ratio": pin_ratio, "dvd": dvd,
                                            "drop_atr": drop_1000_atr, "stock_5d_down": stock_5d_down,
                                            "rw_1000": nf_ctx[d]["chg_1000"] - ((c45 - prev_c) / prev_c * 100.0),
                                        })

                    # 3) Capitulation Oversold Exhaustion Mean-Reversion Long (09:30-10:45)
                    for j in range(3, min(18, len(day_df) - 2)):
                        row = day_df.iloc[j]
                        oj, lj, cj = float(row["open"]), float(row["low"]), float(row["close"])
                        drop_j_atr = (prev_c - lj) / atr14
                        if drop_j_atr >= 0.80 and cj > oj:
                            nxt_o = float(day_df.iloc[j + 1]["open"])
                            run_lo = float(day_df.iloc[:j + 1]["low"].min())
                            sl_cap = tick_round(run_lo, "down")
                            if nxt_o > sl_cap:
                                sl_pct = (nxt_o - sl_cap) / nxt_o * 100.0
                                if 0.35 <= sl_pct <= 2.50:
                                    cap_by_date.setdefault(d, []).append({
                                        "sym": sym, "sec": sec, "fill_idx": j + 1,
                                        "raw_fill": nxt_o, "sl": sl_cap, "sl_pct": sl_pct,
                                        "drop_atr": drop_j_atr, "rvol15": rvol15,
                                        "sig_time": row["time_str"], "stock_5d_down": stock_5d_down,
                                    })
                            break

            if v5_t > 0:
                v5_hist.append(v5_t)
            if v15_t > 0:
                v15_hist.append(v15_t)
            if v45_t > 0:
                v45_hist.append(v45_t)
            if len(day_df):
                hi_d, lo_d, cl_d = float(day_df["high"].max()), float(day_df["low"].min()), float(day_df["close"].iloc[-1])
                pc_prev = daily_hist[-1]["c"] if daily_hist else cl_d
                tr_d = max(hi_d - lo_d, abs(hi_d - pc_prev), abs(lo_d - pc_prev))
                daily_hist.append({"h": hi_d, "l": lo_d, "c": cl_d, "tr": tr_d})

    breadth_ctx = {}
    for d, snaps in snap_by_date.items():
        sdf = pd.DataFrame(snaps)
        b_red_920 = 100.0 * sdf["red_920"].mean()
        b_blw_pc_920 = 100.0 * sdf["blw_pc_920"].mean()
        b_blw_vw_930 = 100.0 * sdf["blw_vw_930"].mean()
        b_blw_vw_1000 = 100.0 * sdf["blw_vw_1000"].mean()

        sec_red_920 = (sdf.groupby("sec")["red_920"].mean() * 100.0).to_dict()
        sec_cnt_red_920 = sdf.groupby("sec")["red_920"].sum().to_dict()
        sec_blw_vw_930 = (sdf.groupby("sec")["blw_vw_930"].mean() * 100.0).to_dict()
        sec_blw_vw_1000 = (sdf.groupby("sec")["blw_vw_1000"].mean() * 100.0).to_dict()

        breadth_ctx[d] = {
            "b_red_920": b_red_920, "b_blw_pc_920": b_blw_pc_920,
            "b_blw_vw_930": b_blw_vw_930, "b_blw_vw_1000": b_blw_vw_1000,
        }

        for item in orb5_by_date.get(d, []):
            sc = item["sec"]
            item["b_red_920"] = b_red_920
            item["b_blw_pc_920"] = b_blw_pc_920
            item["sec_red_920"] = sec_red_920.get(sc, 50.0)
            item["sec_peers_red"] = int(sec_cnt_red_920.get(sc, 1)) - 1

        for item in twap_by_date.get(d, []):
            sc = item["sec"]
            item["b_blw_vw_1000"] = b_blw_vw_1000
            item["sec_blw_vw_1000"] = sec_blw_vw_1000.get(sc, 50.0)

        for item in cap_by_date.get(d, []):
            sc = item["sec"]
            item["b_blw_vw_930"] = b_blw_vw_930
            item["sec_blw_vw_930"] = sec_blw_vw_930.get(sc, 50.0)

    return orb5_by_date, twap_by_date, cap_by_date, breadth_ctx, day_lookup


# ===================== SIMULATORS =====================
def sim_orb5_one(day_df, trig_px, sl_px, qty, slip_pct, vwap_after="11:00", eod_time="15:10"):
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
    return sim_bar_trade(day_df, fill_idx, raw_fill, sl_px, qty, "SHORT", slip_pct, vwap_after, eod_time)


def sim_bar_trade(day_df, fill_idx, raw_fill, sl_px, qty, side, slip_pct, vwap_after="11:00", eod_time="15:10"):
    if fill_idx is None or fill_idx >= len(day_df) - 1:
        return None
    if side == "SHORT" and raw_fill >= sl_px:
        return None
    if side == "LONG" and raw_fill <= sl_px:
        return None

    entry_px = raw_fill * (1.0 - slip_pct) if side == "SHORT" else raw_fill * (1.0 + slip_pct)
    exit_px = None
    reason = "EOD"
    vwap_cnt = 0

    for j in range(fill_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
        vw = float(row["vwap"]) if not pd.isna(row["vwap"]) else cl

        if side == "SHORT":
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
        else:
            if lo <= sl_px:
                exit_px, reason = sl_px * (1.0 - slip_pct), "SL"
                break
            if t_str >= eod_time:
                exit_px, reason = cl * (1.0 - slip_pct), "EOD"
                break
            if vwap_after and j > fill_idx and t_str >= vwap_after:
                if cl < vw:
                    vwap_cnt += 1
                    if vwap_cnt >= 2:
                        exit_px, reason = cl * (1.0 - slip_pct), "VWAP"
                        break
                else:
                    vwap_cnt = 0

    if exit_px is None:
        cl = float(day_df["close"].iloc[-1])
        exit_px = cl * (1.0 + slip_pct) if side == "SHORT" else cl * (1.0 - slip_pct)

    if side == "SHORT":
        gross = (entry_px - exit_px) * qty
        chg = fyers_intraday_charges(qty, exit_px, entry_px)
        ret_pct = (entry_px - exit_px) / entry_px * 100.0 - (chg / (entry_px * qty) * 100.0)
    else:
        gross = (exit_px - entry_px) * qty
        chg = fyers_intraday_charges(qty, entry_px, exit_px)
        ret_pct = (exit_px - entry_px) / entry_px * 100.0 - (chg / (entry_px * qty) * 100.0)

    return {"net": gross - chg, "charges": chg, "reason": reason, "ret_pct": ret_pct}


# ===================== BUCKET X-RAY HELPER =====================
def bucket_table(df: pd.DataFrame, col: str, bins: list, labels: list, title: str) -> list:
    out = [f"--- {title} ---"]
    if df.empty:
        out.append("  (no data)")
        return out
    tmp = df.copy()
    tmp["_b"] = pd.cut(tmp[col], bins=bins, labels=labels, include_lowest=True)
    for lbl in labels:
        sub = tmp[tmp["_b"] == lbl]
        n = len(sub)
        if n == 0:
            out.append(f"  {str(lbl):22s} | N:  0")
            continue
        wr = 100.0 * (sub["net"] > 0).sum() / n
        pos = float(sub.loc[sub["net"] > 0, "net"].sum())
        neg = abs(float(sub.loc[sub["net"] <= 0, "net"].sum()))
        pf = pos / neg if neg > 0 else 9.99
        net = float(sub["net"].sum())
        avg_r = float(sub["net"].mean())
        sl_r = 100.0 * (sub["reason"] == "SL").sum() / n
        out.append(
            f"  {str(lbl):22s} | N:{n:3d} | WR:{wr:4.1f}% | SL%:{sl_r:4.1f}% | "
            f"PF:{pf:4.2f} | AvgRs:{avg_r:+6.0f} | SumRs:{net:+7.0f}"
        )
    return out


def run_h1_portfolio(sig_map, day_lookup, nf_ctx, breadth_ctx, h1_dates, slip_pct,
                     mode="ORB5", day_filter=None, item_filter=None, rank_key="rvol5",
                     eod_time="15:10", vwap_after="11:00", max_trades=3):
    trades = []
    for d in h1_dates:
        nf = nf_ctx.get(d)
        br = breadth_ctx.get(d)
        if not nf or not br:
            continue
        if day_filter and not day_filter(nf, br):
            continue
        raw = sig_map.get(d, [])
        if item_filter:
            raw = [x for x in raw if item_filter(x, nf, br)]
        if not raw:
            continue
        cands = sorted(raw, key=lambda x: -x[rank_key])
        used_m, taken = 0.0, 0
        for item in cands:
            if taken >= max_trades:
                break
            side = "LONG" if mode == "CAP_LONG" else "SHORT"
            en_ref = item["trig"] if mode == "ORB5" else item["raw_fill"]
            qty = calc_qty(en_ref, item["sl"], side, RISK_RS, max(0.0, CAPITAL - used_m))
            if qty < 1:
                continue
            used_m += (en_ref * qty) / MIS_LEV
            taken += 1
            day_df = day_lookup[(item["sym"], d)]
            if mode == "ORB5":
                r = sim_orb5_one(day_df, item["trig"], item["sl"], qty, slip_pct, vwap_after, eod_time)
            else:
                r = sim_bar_trade(day_df, item["fill_idx"], item["raw_fill"], item["sl"], qty, side, slip_pct, vwap_after, eod_time)
            if r:
                r.update({"date": d, "sym": item["sym"]})
                trades.append(r)
    return pd.DataFrame(trades)


def fmt_h1_port(label: str, df: pd.DataFrame) -> str:
    if df.empty:
        return f"{label:26s} | NO TRADES"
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
    df_no2 = df.sort_values("net", ascending=False).iloc[2:] if n > 8 else df
    no2 = float(df_no2["net"].sum())
    ym = df.groupby(df["date"].str.slice(0, 7))["net"].sum()
    gm = f"{int((ym > 0).sum())}/{len(ym)}"
    return (
        f"{label:26s} | N:{n:3d} | WR:{wr:4.1f}% | PF:{pf:4.2f} | Net:{net:+7.0f} | "
        f"NoTop2:{no2:+6.0f} | GM:{gm:4s} | DD:{dd:6.0f} | RoDD:{rodd:4.1f} | LS:{max_ls:2d}"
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

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")

    orb5_d, twap_d, cap_d, breadth_ctx, day_lookup = build_universe_features(symbol_dfs, nf_ctx)

    SLIP = 0.0005

    orb5_rows = []
    for d in h1_dates:
        nf = nf_ctx[d]
        for item in orb5_d.get(d, []):
            qty = calc_qty(item["trig"], item["sl"], "SHORT", RISK_RS, CAPITAL)
            if qty < 1:
                continue
            r = sim_orb5_one(day_lookup[(item["sym"], d)], item["trig"], item["sl"], qty, SLIP, "11:00", "15:10")
            if r:
                rec = dict(item)
                rec.update(r)
                rec["date"] = d
                rec["nf_chg920"] = nf["chg_920"]
                rec["nf_5d_down"] = int(nf["nf_5d_down"])
                orb5_rows.append(rec)
    df_orb = pd.DataFrame(orb5_rows)

    twap_rows = []
    for d in h1_dates:
        nf = nf_ctx[d]
        for item in twap_d.get(d, []):
            qty = calc_qty(item["raw_fill"], item["sl"], "SHORT", RISK_RS, CAPITAL)
            if qty < 1:
                continue
            r = sim_bar_trade(day_lookup[(item["sym"], d)], item["fill_idx"], item["raw_fill"], item["sl"], qty, "SHORT", SLIP, "11:30", "15:10")
            if r:
                rec = dict(item)
                rec.update(r)
                rec["date"] = d
                rec["nf_5d_down"] = int(nf["nf_5d_down"])
                twap_rows.append(rec)
    df_twap = pd.DataFrame(twap_rows)

    cap_rows = []
    for d in h1_dates:
        nf = nf_ctx[d]
        for item in cap_d.get(d, []):
            qty = calc_qty(item["raw_fill"], item["sl"], "LONG", RISK_RS, CAPITAL)
            if qty < 1:
                continue
            r = sim_bar_trade(day_lookup[(item["sym"], d)], item["fill_idx"], item["raw_fill"], item["sl"], qty, "LONG", SLIP, "11:30", "15:10")
            if r:
                rec = dict(item)
                rec.update(r)
                rec["date"] = d
                rec["nf_5d_up"] = int(not nf["nf_5d_down"])
                cap_rows.append(rec)
    df_cap = pd.DataFrame(cap_rows)

    lines = [
        f"PHASE-1 QUANT X-RAY — H1 DISCOVERY ONLY ({len(symbol_dfs)}/60 Stocks | H1: {h1_dates[0]}..{h1_dates[-1]} [{len(h1_dates)}d])",
        f"BLIND LOCKBOX H2 ({h2_dates[0]}..{h2_dates[-1]} [{len(h2_dates)}d]) IS 100% UNTOUCHED FOR PHASE-2 BLIND VALIDATION!",
        f"All X-Ray metrics are NET after Fyers charges + 0.05%/leg slippage (Rs 500 risk).",
        "=" * 124,
    ]

    lines.append("X-RAY 1: ORB5_PRO WINNER vs FULL-SL LOSER ANATOMY (All H1 Unfiltered Triggers)")
    if not df_orb.empty:
        win = df_orb[df_orb["net"] > 0]
        sl_l = df_orb[df_orb["reason"] == "SL"]
        vw_l = df_orb[(df_orb["net"] <= 0) & (df_orb["reason"] != "SL")]
        lines.append(f"  Counts -> Total:{len(df_orb)} | Winners:{len(win)} | Full-SL Losers:{len(sl_l)} | Small VWAP/EOD Losers:{len(vw_l)}")
        feats = [
            ("b_red_920", "60-Stk Breadth %Red 9:20"),
            ("b_blw_pc_920", "60-Stk %Below PrevClose"),
            ("sec_red_920", "Sector Peers %Red 9:20"),
            ("sec_peers_red", "Same-Sector Red Peers #"),
            ("drop_pc_atr", "Drop from PrevC / ATR14"),
            ("bar0_atr", "09:15 Bar Range / ATR14"),
            ("sl_pct", "Stop-Loss Size %"),
            ("rvol5", "5m RVOL"),
            ("gap_pct", "Opening Gap %"),
            ("prev_rng_atr", "PrevDay Range / ATR14"),
            ("nf_5d_down", "Nifty 5D-Down Rate"),
            ("stock_5d_down", "Stock 5D-Down Rate"),
        ]
        for col, name in feats:
            lines.append(
                f"  {name:26s} | WinAvg:{win[col].mean():6.2f} | Full-SL Avg:{sl_l[col].mean():6.2f} | Diff:{win[col].mean()-sl_l[col].mean():+6.2f}"
            )

    lines.append("=" * 124)
    lines.append("X-RAY 2: DAILY ATR(14) EXHAUSTION CURVE (H1 Discovery)")
    lines.extend(bucket_table(
        df_orb, "drop_pc_atr", [-99, 0.25, 0.50, 0.80, 1.15, 99],
        ["<0.25 ATR (Fresh)", "0.25-0.50 ATR", "0.50-0.80 ATR", "0.80-1.15 ATR", ">1.15 ATR (Exhaust)"],
        "ORB5 SHORT by Drop-from-PrevClose / ATR(14)",
    ))
    lines.extend(bucket_table(
        df_orb, "bar0_atr", [0, 0.35, 0.55, 0.80, 1.10, 99],
        ["<0.35 ATR (Tight)", "0.35-0.55 ATR", "0.55-0.80 ATR", "0.80-1.10 ATR", ">1.10 ATR (Climax)"],
        "ORB5 SHORT by 09:15 Candle Range / ATR(14)",
    ))
    lines.extend(bucket_table(
        df_cap, "drop_atr", [0.80, 1.10, 1.40, 1.80, 99],
        ["0.80-1.10 ATR Drop", "1.10-1.40 ATR Drop", "1.40-1.80 ATR Drop", ">1.80 ATR Panic"],
        "CAPITULATION MEAN-REVERSION LONG (All H1 Days) by Drop / ATR(14)",
    ))
    if not df_cap.empty:
        cap_bull = df_cap[df_cap["b_blw_vw_930"] <= 55.0]
        lines.extend(bucket_table(
            cap_bull, "drop_atr", [0.80, 1.10, 1.40, 1.80, 99],
            ["0.80-1.10 ATR (Bull)", "1.10-1.40 ATR (Bull)", "1.40-1.80 ATR (Bull)", ">1.80 ATR (Bull)"],
            "CAPITULATION LONG ONLY when 60-Stk Breadth Healthy (<=55% below VWAP)",
        ))

    lines.append("=" * 124)
    lines.append("X-RAY 3: 60-STOCK INTERNAL BREADTH & SECTOR CONTAGION (H1 Discovery)")
    lines.extend(bucket_table(
        df_orb, "b_red_920", [0, 40, 55, 70, 82, 100],
        ["<40% Red (Bull)", "40-55% Red (Mixed)", "55-70% Red (Weak)", "70-82% Red (Heavy)", ">82% Red (Crash)"],
        "ORB5 SHORT by 60-Stock Internal Breadth (% Red at 09:20)",
    ))
    lines.extend(bucket_table(
        df_orb, "sec_red_920", [0, 40, 60, 80, 100],
        ["<=40% Sector Red", "40-60% Sector Red", "60-80% Sector Red", ">80% Sector Dump"],
        "ORB5 SHORT by Same-Sector Contagion (% of Sector Red at 09:20)",
    ))

    lines.append("=" * 124)
    lines.append("X-RAY 4: 10:00 AM INSTITUTIONAL TWAP PINNING SHORT (Post-Open Noise, H1 Discovery)")
    lines.extend(bucket_table(
        df_twap, "pin_ratio", [0, 0.55, 0.78, 0.99, 1.01],
        ["<=55% Bars <VWAP", "56-78% Bars <VWAP", "79-99% Bars <VWAP", "100% Pinned <VWAP"],
        "10:00 AM TWAP SHORT by VWAP Pinning Ratio (09:15-09:55)",
    ))
    lines.extend(bucket_table(
        df_twap, "dvd", [0, 0.50, 0.65, 0.80, 1.01],
        ["<50% Red Volume", "50-65% Red Volume", "65-80% Red Volume", ">80% Red Volume"],
        "10:00 AM TWAP SHORT by Down-Volume Dominance (Red Vol / Total Vol)",
    ))
    lines.extend(bucket_table(
        df_twap, "b_blw_vw_1000", [0, 45, 60, 75, 100],
        ["<=45% Stks <VWAP", "45-60% Stks <VWAP", "60-75% Stks <VWAP", ">75% Stks <VWAP"],
        "10:00 AM TWAP SHORT by 60-Stock Breadth (% Below VWAP at 10:00)",
    ))

    lines.append("=" * 124)
    lines.append("X-RAY 5: AFTERNOON EXIT CLOCK ON ORB5_PRO (A8 + VWAP_11A Active, H1 Discovery @ 0.05%)")
    for eod_t in ["13:30", "14:00", "14:30", "14:45", "15:00", "15:10"]:
        df_c = run_h1_portfolio(
            orb5_d, day_lookup, nf_ctx, breadth_ctx, h1_dates, SLIP,
            mode="ORB5", day_filter=lambda n, b: n["nf_5d_down"] and n["chg_920"] < 0.20,
            eod_time=eod_t, vwap_after="11:00",
        )
        lines.append(fmt_h1_port(f"A8_EXIT_{eod_t}", df_c))

    lines.append("=" * 124)
    lines.append("X-RAY 6: H1 PORTFOLIO PREVIEW vs BENCHMARK A8 (H2 STILL 100% LOCKED!)")
    H1_TESTS = [
        ("00_BENCH_A8_NF5DDN",      orb5_d, "ORB5",     lambda n, b: n["nf_5d_down"] and n["chg_920"] < 0.20, None, "rvol5", "11:00"),
        ("01_ORB5_BREADTH_65",      orb5_d, "ORB5",     lambda n, b: b["b_red_920"] >= 65.0 and n["chg_920"] < 0.20, None, "rvol5", "11:00"),
        ("02_ORB5_BREADTH_70",      orb5_d, "ORB5",     lambda n, b: b["b_red_920"] >= 70.0 and n["chg_920"] < 0.20, None, "rvol5", "11:00"),
        ("03_ORB5_SECTOR_60",       orb5_d, "ORB5",     lambda n, b: n["chg_920"] < 0.20, lambda x, n, b: x["sec_red_920"] >= 60.0 and x["sec_peers_red"] >= 2, "rvol5", "11:00"),
        ("04_ORB5_ATR_FRESH_070",   orb5_d, "ORB5",     lambda n, b: n["chg_920"] < 0.20, lambda x, n, b: x["drop_pc_atr"] <= 0.70 and x["bar0_atr"] <= 0.80, "rvol5", "11:00"),
        ("05_ORB5_A8+SEC60+ATR",    orb5_d, "ORB5",     lambda n, b: n["nf_5d_down"] and n["chg_920"] < 0.20, lambda x, n, b: x["sec_red_920"] >= 50.0 and x["drop_pc_atr"] <= 0.85, "rvol5", "11:00"),
        ("06_TWAP1000_PIN+DVD",     twap_d, "TWAP",     lambda n, b: b["b_blw_vw_1000"] >= 65.0, lambda x, n, b: x["pin_ratio"] >= 0.78 and x["dvd"] >= 0.65, "rw_1000", "11:30"),
        ("07_TWAP1000_NF5DDN",      twap_d, "TWAP",     lambda n, b: n["nf_5d_down"] and b["b_blw_vw_1000"] >= 60.0, lambda x, n, b: x["pin_ratio"] >= 0.78 and x["dvd"] >= 0.60, "rw_1000", "11:30"),
        ("08_CAPITULATION_LONG",    cap_d,  "CAP_LONG", lambda n, b: b["b_blw_vw_930"] <= 55.0, lambda x, n, b: x["drop_atr"] >= 1.25, "drop_atr", "11:30"),
    ]
    for sl_v, sl_lbl in [(0.0005, "0.05% Heavy"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- H1 Portfolio @ {sl_lbl} per leg ---")
        for lbl, mp, md, dfn, ifn, rk, vwa in H1_TESTS:
            df_p = run_h1_portfolio(mp, day_lookup, nf_ctx, breadth_ctx, h1_dates, sl_v, md, dfn, ifn, rk, "15:10", vwa)
            lines.append(fmt_h1_port(lbl, df_p))

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
