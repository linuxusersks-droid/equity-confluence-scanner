#!/usr/bin/env python3
"""
ALL-IN-ONE V6 AUDIT + FULL STRESS TEST (hb15m_long_live.py + orb_strict_live.py)
Single 60-stock run (~5.5 min) covering:
  1) Exact 1-to-1 Audit @ 3 Slippage Levels (0.025% Base | 0.05% Heavy | 0.10% Brutal)
     + H1/H2 Split + Top-3 Outlier Removal (NoTop3)
  2) Live Delay Torture Test (+1 Bar / 5-min Late Entry) + Exit Split (TGT/SL/EOD)
  3) Parameter Plateau Anti-Overfit Check for BOTH HB_15M and ORB5_PRO
  4) Month-by-Month Net P&L Table (ORB5_PRO vs HB15M R250/R500 vs Clean Combo)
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
                "appType": app_type, "code_challenge": "", "state": "bt6s", "scope": "",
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


def build_nifty_context(nf_df: pd.DataFrame) -> dict:
    ctx = {}
    if nf_df.empty:
        return ctx
    prev_close = None
    for d, g in nf_df.groupby("date_str"):
        g = g.sort_values("dt")
        bar0 = g[g["time_str"] == "09:15"]
        bar2 = g[g["time_str"] == "09:25"]
        if prev_close is not None and len(bar0) == 1:
            c920 = float(bar0["close"].iloc[0])
            c930 = float(bar2["close"].iloc[0]) if len(bar2) == 1 else c920
            ctx[d] = {
                "chg_920_pct": (c920 - prev_close) / prev_close * 100.0,
                "chg_930_pct": (c930 - prev_close) / prev_close * 100.0,
            }
        prev_close = float(g["close"].iloc[-1])
    return ctx


# ===================== COSTS & EXECUTION =====================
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


def execute_pending(day_df, start_idx, side, trig_px, sl_px, tgt_px, qty, slip_pct, cutoff, eod_time="15:10"):
    if start_idx >= len(day_df) - 1:
        return None
    fill_idx = raw_fill = None
    for j in range(start_idx, len(day_df) - 1):
        row = day_df.iloc[j]
        if row["time_str"] >= cutoff:
            return None
        o, h, l = float(row["open"]), float(row["high"]), float(row["low"])
        if side == "LONG":
            if o >= trig_px:
                fill_idx, raw_fill = j, o
                break
            if h >= trig_px:
                fill_idx, raw_fill = j, trig_px
                break
        else:
            if o <= trig_px:
                fill_idx, raw_fill = j, o
                break
            if l <= trig_px:
                fill_idx, raw_fill = j, trig_px
                break
    if fill_idx is None:
        return None

    if (side == "LONG" and raw_fill <= sl_px) or (side == "SHORT" and raw_fill >= sl_px):
        return None

    entry_px = raw_fill * (1.0 + slip_pct if side == "LONG" else 1.0 - slip_pct)
    exit_px = None
    reason = "EOD"

    for j in range(fill_idx, len(day_df)):
        row = day_df.iloc[j]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
        if side == "LONG":
            if lo <= sl_px:
                exit_px, reason = sl_px * (1.0 - slip_pct), "SL"
                break
            if tgt_px is not None and hi >= tgt_px:
                exit_px, reason = tgt_px * (1.0 - slip_pct), "TGT"
                break
        else:
            if hi >= sl_px:
                exit_px, reason = sl_px * (1.0 + slip_pct), "SL"
                break
            if tgt_px is not None and lo <= tgt_px:
                exit_px, reason = tgt_px * (1.0 + slip_pct), "TGT"
                break

        if row["time_str"] >= eod_time:
            exit_px = cl * (1.0 - slip_pct if side == "LONG" else 1.0 + slip_pct)
            reason = "EOD"
            break

    if exit_px is None:
        cl = float(day_df["close"].iloc[-1])
        exit_px = cl * (1.0 - slip_pct if side == "LONG" else 1.0 + slip_pct)

    if side == "LONG":
        gross = (exit_px - entry_px) * qty
        charges = fyers_intraday_charges(qty, entry_px, exit_px)
    else:
        gross = (entry_px - exit_px) * qty
        charges = fyers_intraday_charges(qty, exit_px, entry_px)

    return {"gross": gross, "charges": charges, "net": gross - charges, "reason": reason}


# ===================== FEATURE PRECOMPUTATION =====================
def precompute_features(symbol_dfs: dict):
    hb_feats = {}
    orb_feats = {}
    day_lookup = {}

    for sym, df in symbol_dfs.items():
        dates = sorted(df["date_str"].unique())
        if len(dates) < 10:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}

        daily_rows = []
        v5_hist = []
        v15_hist = []

        for d in dates:
            day_df = groups[d]
            day_lookup[(sym, d)] = day_df

            bar0 = day_df[day_df["time_str"] == "09:15"]
            ib15 = day_df[day_df["time_str"].isin(["09:15", "09:20", "09:25"])]
            has_bar0 = len(bar0) == 1
            has_ib15 = len(ib15) == 3

            if has_ib15 and len(daily_rows) >= 7 and len(v15_hist) >= 5:
                prev_close = daily_rows[-1]["c"]
                if prev_close > 100.0:
                    trs = []
                    for idx_r in range(len(daily_rows)):
                        h_r, l_r = daily_rows[idx_r]["h"], daily_rows[idx_r]["l"]
                        if idx_r == 0:
                            trs.append(h_r - l_r)
                        else:
                            pc_r = daily_rows[idx_r - 1]["c"]
                            trs.append(max(h_r - l_r, abs(h_r - pc_r), abs(l_r - pc_r)))
                    atr14 = float(np.mean(trs[-14:]))
                    atr_pct = (atr14 / prev_close) * 100.0
                    v15_avg = float(np.mean(v15_hist[-14:]))

                    if v15_avg > 0 and atr14 > 0:
                        or_o = float(ib15["open"].iloc[0])
                        or_c = float(ib15["close"].iloc[-1])
                        or_h = float(ib15["high"].max())
                        or_l = float(ib15["low"].min())
                        or_rng = or_h - or_l
                        if or_rng > 0 and or_c > or_o:
                            body_ratio = (or_c - or_o) / or_rng
                            rvol15 = float(ib15["volume"].sum()) / v15_avg
                            entry = tick_round(or_h, "up")
                            sl = tick_round(max(or_l, entry - 0.55 * atr14), "down")
                            if sl < entry:
                                sl_pct = (entry - sl) / entry * 100.0
                                if 0.75 <= sl_pct <= 3.50:
                                    hb_feats.setdefault(d, []).append({
                                        "sym": sym, "entry": entry, "sl": sl, "sl_pct": sl_pct,
                                        "rvol": rvol15, "atr_pct": atr_pct, "body": body_ratio,
                                    })

            if has_bar0 and len(daily_rows) >= 5 and len(v5_hist) >= 5:
                prev_close = daily_rows[-1]["c"]
                v5_avg = float(np.mean(v5_hist[-14:]))
                if prev_close > 100.0 and v5_avg > 0:
                    op = float(bar0["open"].iloc[0])
                    hi = float(bar0["high"].iloc[0])
                    lo = float(bar0["low"].iloc[0])
                    cl = float(bar0["close"].iloc[0])
                    rng = hi - lo
                    if rng > 0 and cl < op:
                        body_ratio = (op - cl) / rng
                        rvol5 = float(bar0["volume"].iloc[0]) / v5_avg
                        entry = tick_round(lo, "down")
                        sl = tick_round(hi, "up")
                        if sl > entry:
                            sl_pct = (sl - entry) / entry * 100.0
                            if 0.40 <= sl_pct <= 3.50:
                                orb_feats.setdefault(d, []).append({
                                    "sym": sym, "entry": entry, "sl": sl, "sl_pct": sl_pct,
                                    "rvol": rvol5, "body": body_ratio,
                                })

            if has_bar0:
                v5_hist.append(float(bar0["volume"].iloc[0]))
            if has_ib15:
                v15_hist.append(float(ib15["volume"].sum()))
            if len(day_df):
                daily_rows.append({
                    "h": float(day_df["high"].max()),
                    "l": float(day_df["low"].min()),
                    "c": float(day_df["close"].iloc[-1]),
                })

    return hb_feats, orb_feats, day_lookup


def size_exact(cands: list, side: str, risk_rs: float, avail_margin: float = CAPITAL, max_trades: int = 3):
    ranked = sorted(cands, key=lambda x: -x["rvol"])
    used_margin = 0.0
    sized = []
    skipped_high_px = 0

    for item in ranked:
        if len(sized) >= max_trades:
            break
        rps = (item["entry"] - item["sl"]) if side == "LONG" else (item["sl"] - item["entry"])
        if rps <= 0:
            continue
        raw_qty = int(risk_rs / rps)
        if raw_qty < 1:
            if rps <= risk_rs * 1.15:
                ideal_qty = 1
            else:
                skipped_high_px += 1
                continue
        else:
            ideal_qty = raw_qty

        rem_margin = max(0.0, avail_margin - used_margin)
        max_qty = int((rem_margin * MIS_LEV) / item["entry"])
        if max_qty < 1:
            continue
        qty = min(max_qty, ideal_qty)
        used_margin += (item["entry"] * qty) / MIS_LEV
        out = dict(item)
        out["qty"] = qty
        sized.append(out)

    return sized, used_margin, skipped_high_px


def run_hb_param(hb_feats, day_lookup, nf_ctx, slip_pct, risk_rs=500.0,
                 atr_min=2.2, rvol_min=2.0, body_min=0.45, nf_min=0.10, rr=None, delay_bars=0):
    trades = []
    skips = 0
    for d in sorted(nf_ctx.keys()):
        if nf_ctx[d]["chg_930_pct"] < nf_min:
            continue
        cands = [
            x for x in hb_feats.get(d, [])
            if x["atr_pct"] >= atr_min and x["rvol"] >= rvol_min and x["body"] >= body_min
        ]
        picks, _, sk = size_exact(cands, "LONG", risk_rs, CAPITAL, 3)
        skips += sk
        for p in picks:
            tgt = tick_round(p["entry"] + rr * (p["entry"] - p["sl"]), "up") if rr else None
            tr = execute_pending(
                day_lookup[(p["sym"], d)], 3 + delay_bars, "LONG",
                p["entry"], p["sl"], tgt, p["qty"], slip_pct, "11:00",
            )
            if tr:
                tr.update({"date": d, "sym": p["sym"]})
                trades.append(tr)
    return pd.DataFrame(trades), skips


def run_orb_param(orb_feats, day_lookup, nf_ctx, slip_pct, risk_rs=500.0,
                  rvol_min=2.0, body_min=0.45, nf_max=0.20, delay_bars=0):
    trades = []
    for d in sorted(nf_ctx.keys()):
        if nf_ctx[d]["chg_920_pct"] >= nf_max:
            continue
        cands = [
            x for x in orb_feats.get(d, [])
            if x["rvol"] >= rvol_min and x["body"] >= body_min
        ]
        picks, _, _ = size_exact(cands, "SHORT", risk_rs, CAPITAL, 3)
        for p in picks:
            tr = execute_pending(
                day_lookup[(p["sym"], d)], 1 + delay_bars, "SHORT",
                p["entry"], p["sl"], None, p["qty"], slip_pct, "10:30",
            )
            if tr:
                tr.update({"date": d, "sym": p["sym"]})
                trades.append(tr)
    return pd.DataFrame(trades)


def run_combos(hb_feats, orb_feats, day_lookup, nf_ctx, slip_pct):
    exact_both = []
    clean_split = []
    overlap_days = 0

    for d in sorted(nf_ctx.keys()):
        n920 = nf_ctx[d]["chg_920_pct"]
        n930 = nf_ctx[d]["chg_930_pct"]

        orb_c = [x for x in orb_feats.get(d, []) if x["rvol"] >= 2.0 and x["body"] >= 0.45] if n920 < 0.20 else []
        hb_010 = [x for x in hb_feats.get(d, []) if x["atr_pct"] >= 2.2 and x["rvol"] >= 2.0 and x["body"] >= 0.45] if n930 >= 0.10 else []
        hb_020 = [x for x in hb_feats.get(d, []) if x["atr_pct"] >= 2.2 and x["rvol"] >= 2.0 and x["body"] >= 0.45] if n930 >= 0.20 else []

        if orb_c and hb_010:
            overlap_days += 1

        orb_picks, orb_used, _ = size_exact(orb_c, "SHORT", 500.0, CAPITAL, 3)
        orb_tr = []
        for p in orb_picks:
            tr = execute_pending(day_lookup[(p["sym"], d)], 1, "SHORT", p["entry"], p["sl"], None, p["qty"], slip_pct, "10:30")
            if tr:
                tr.update({"date": d, "sym": p["sym"]})
                orb_tr.append(tr)

        exact_both.extend(orb_tr)
        rem_m = max(0.0, CAPITAL - orb_used)
        if hb_010 and rem_m >= 1000.0:
            hb_picks, _, _ = size_exact(hb_010, "LONG", 250.0, rem_m, 3)
            for p in hb_picks:
                tr = execute_pending(day_lookup[(p["sym"], d)], 3, "LONG", p["entry"], p["sl"], None, p["qty"], slip_pct, "11:00")
                if tr:
                    tr.update({"date": d, "sym": p["sym"]})
                    exact_both.append(tr)

        if orb_tr:
            clean_split.extend(orb_tr)
        elif hb_020:
            hb_picks, _, _ = size_exact(hb_020, "LONG", 500.0, CAPITAL, 3)
            for p in hb_picks:
                tr = execute_pending(day_lookup[(p["sym"], d)], 3, "LONG", p["entry"], p["sl"], None, p["qty"], slip_pct, "11:00")
                if tr:
                    tr.update({"date": d, "sym": p["sym"]})
                    clean_split.append(tr)

    return pd.DataFrame(exact_both), pd.DataFrame(clean_split), overlap_days


def calc_metrics(df: pd.DataFrame, mid_date: str) -> dict:
    if df.empty:
        return {"n": 0}
    n = len(df)
    wr = 100.0 * (df["net"] > 0).sum() / n
    pos = float(df.loc[df["net"] > 0, "net"].sum())
    neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    pf = pos / neg if neg > 0 else 9.99
    net = float(df["net"].sum())
    chg = float(df["charges"].sum())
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

    df_no3 = df.sort_values("net", ascending=False).iloc[3:] if n > 10 else df
    net_no3 = float(df_no3["net"].sum())
    pos_no3 = float(df_no3.loc[df_no3["net"] > 0, "net"].sum())
    neg_no3 = abs(float(df_no3.loc[df_no3["net"] <= 0, "net"].sum()))
    pf_no3 = pos_no3 / neg_no3 if neg_no3 > 0 else 9.99

    ym_pnl = df.groupby(df["date"].str.slice(0, 7))["net"].sum()
    gm = f"{int((ym_pnl > 0).sum())}/{len(ym_pnl)}"

    return {
        "n": n, "wr": wr, "pf": pf, "net": net, "chg": chg, "dd": dd, "ls": max_ls,
        "h1": h1, "h2": h2, "gm": gm, "net_no3": net_no3, "pf_no3": pf_no3,
        "sl_pct": 100.0 * (df["reason"] == "SL").sum() / n,
        "tgt_pct": 100.0 * (df["reason"] == "TGT").sum() / n,
        "eod_pct": 100.0 * (df["reason"] == "EOD").sum() / n,
        "ym_pnl": ym_pnl,
    }


def fmt_row(label: str, m: dict) -> str:
    if m.get("n", 0) == 0:
        return f"{label:20s} | NO TRADES"
    ok = "PASS" if (m["pf"] >= 1.25 and m["h1"] > 0 and m["h2"] > 0 and m["net_no3"] > 0) else "FAIL"
    return (
        f"{label:20s} | N:{m['n']:3d} | WR:{m['wr']:4.1f}% | PF:{m['pf']:4.2f} | Net:{m['net']:+7.0f} | "
        f"Chg:{m['chg']/m['n']:3.0f} | H1:{m['h1']:+6.0f} H2:{m['h2']:+6.0f} | "
        f"NoTop3:{m['net_no3']:+6.0f}(PF{m['pf_no3']:4.2f}) | GM:{m['gm']:5s} | DD:{m['dd']:6.0f} | LS:{m['ls']:2d} | {ok}"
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
    nf_ctx = build_nifty_context(nf_df)
    all_dates = sorted(nf_ctx.keys())
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-06-25"

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")

    hb_feats, orb_feats, day_lookup = precompute_features(symbol_dfs)

    lines = [
        f"ALL-IN-ONE V6 AUDIT + FULL STRESS TEST ({len(symbol_dfs)}/60 stocks | Split: {mid_date})",
        "Gate: Net PF>=1.25, BOTH H1>0 & H2>0, Profitable even WITHOUT Top-3 trades",
        "=" * 130,
        "1) SLIPPAGE STRESS (0.025% Base | 0.05% Heavy | 0.10% Brutal)",
    ]

    saved_05 = {}
    meta_added = False
    for slip, stag in [(0.00025, "0.025% Base"), (0.0005, "0.05% Heavy"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        df_hb250, sk250 = run_hb_param(hb_feats, day_lookup, nf_ctx, slip, risk_rs=250.0)
        df_hb500, sk500 = run_hb_param(hb_feats, day_lookup, nf_ctx, slip, risk_rs=500.0)
        df_hb020, _ = run_hb_param(hb_feats, day_lookup, nf_ctx, slip, risk_rs=500.0, nf_min=0.20)
        df_hb20r, _ = run_hb_param(hb_feats, day_lookup, nf_ctx, slip, risk_rs=500.0, rr=2.0)
        df_orb = run_orb_param(orb_feats, day_lookup, nf_ctx, slip, risk_rs=500.0)
        df_both, df_clean, ov_days = run_combos(hb_feats, orb_feats, day_lookup, nf_ctx, slip)

        if not meta_added:
            lines.insert(2, f"Diagnostics: Overlap Days (ORB+HB) = {ov_days} | High-Px Skips (R250 vs R500) = {sk250} vs {sk500}")
            meta_added = True

        batch = [
            ("HB15M_EXACT_R250", df_hb250),
            ("HB15M_EXACT_R500", df_hb500),
            ("HB15M_NF020_R500", df_hb020),
            ("HB15M_TGT20R_500", df_hb20r),
            ("ORB5_PRO_EXACT_60", df_orb),
            ("COMBO_EXACT_BOTH", df_both),
            ("COMBO_CLEAN_SPLIT", df_clean),
        ]
        for nm, df_x in batch:
            m = calc_metrics(df_x, mid_date)
            lines.append(fmt_row(nm, m))
            if slip == 0.0005:
                saved_05[nm] = m

    # 2) +5 MIN LATE ENTRY STRESS & EXIT BREAKDOWN
    lines.append("=" * 130)
    lines.append("2) +5 MIN LATE ENTRY STRESS & EXIT BREAKDOWN @ 0.05%/leg")
    df_hb250_d1, _ = run_hb_param(hb_feats, day_lookup, nf_ctx, 0.0005, risk_rs=250.0, delay_bars=1)
    df_hb500_d1, _ = run_hb_param(hb_feats, day_lookup, nf_ctx, 0.0005, risk_rs=500.0, delay_bars=1)
    df_orb_d1 = run_orb_param(orb_feats, day_lookup, nf_ctx, 0.0005, risk_rs=500.0, delay_bars=1)
    lines.append(fmt_row("HB15M_R250_+5mLate", calc_metrics(df_hb250_d1, mid_date)))
    lines.append(fmt_row("HB15M_R500_+5mLate", calc_metrics(df_hb500_d1, mid_date)))
    lines.append(fmt_row("ORB5_PRO_+5mLate", calc_metrics(df_orb_d1, mid_date)))
    for nm in ["HB15M_EXACT_R250", "HB15M_EXACT_R500", "ORB5_PRO_EXACT_60"]:
        m = saved_05[nm]
        if m.get("n", 0) > 0:
            lines.append(f"EXITS {nm:18s} | SL:{m['sl_pct']:4.1f}% | TGT:{m['tgt_pct']:4.1f}% | EOD(15:10):{m['eod_pct']:4.1f}%")

    # 3) PARAMETER PLATEAU CHECK (ANTI-OVERFIT)
    lines.append("=" * 130)
    lines.append("3) PARAMETER PLATEAU CHECK @ 0.05%/leg (HB_15M R500 & ORB5_PRO R500)")
    for atr_m, rv_m, bd_m in [(2.0, 1.8, 0.40), (2.2, 1.8, 0.45), (2.2, 2.0, 0.45), (2.5, 2.0, 0.45), (2.2, 2.2, 0.50)]:
        d_p, _ = run_hb_param(hb_feats, day_lookup, nf_ctx, 0.0005, risk_rs=500.0, atr_min=atr_m, rvol_min=rv_m, body_min=bd_m)
        m = calc_metrics(d_p, mid_date)
        lines.append(
            f"HB_15M ATR>={atr_m:.1f} RV>={rv_m:.1f} Bd>={int(bd_m*100)}% | "
            f"N:{m.get('n',0):3d} WR:{m.get('wr',0):4.1f}% PF:{m.get('pf',0):4.2f} Net:{m.get('net',0):+7.0f} H1:{m.get('h1',0):+6.0f} H2:{m.get('h2',0):+6.0f}"
        )
    for nf_m, rv_m, bd_m in [(0.00, 2.0, 0.45), (0.20, 1.8, 0.40), (0.20, 2.0, 0.45), (0.20, 2.2, 0.50), (0.40, 2.0, 0.45)]:
        d_p = run_orb_param(orb_feats, day_lookup, nf_ctx, 0.0005, risk_rs=500.0, rvol_min=rv_m, body_min=bd_m, nf_max=nf_m)
        m = calc_metrics(d_p, mid_date)
        lines.append(
            f"ORB5_P NF<{nf_m:+.2f} RV>={rv_m:.1f} Bd>={int(bd_m*100)}% | "
            f"N:{m.get('n',0):3d} WR:{m.get('wr',0):4.1f}% PF:{m.get('pf',0):4.2f} Net:{m.get('net',0):+7.0f} H1:{m.get('h1',0):+6.0f} H2:{m.get('h2',0):+6.0f}"
        )

    # 4) MONTHLY NET P&L TABLE
    lines.append("=" * 130)
    lines.append("4) MONTHLY NET P&L @ 0.05%/leg (ORB5_PRO | HB_R250 | HB_R500 | CLEAN_COMBO)")
    ym_orb = saved_05["ORB5_PRO_EXACT_60"].get("ym_pnl", pd.Series(dtype=float))
    ym_h25 = saved_05["HB15M_EXACT_R250"].get("ym_pnl", pd.Series(dtype=float))
    ym_h50 = saved_05["HB15M_EXACT_R500"].get("ym_pnl", pd.Series(dtype=float))
    ym_cmb = saved_05["COMBO_CLEAN_SPLIT"].get("ym_pnl", pd.Series(dtype=float))
    all_ym = sorted(set(ym_orb.index) | set(ym_h25.index) | set(ym_h50.index) | set(ym_cmb.index))
    for ym in all_ym:
        lines.append(
            f"{ym} | ORB5_PRO:{ym_orb.get(ym,0.0):+7.0f} | HB_R250:{ym_h25.get(ym,0.0):+7.0f} | "
            f"HB_R500:{ym_h50.get(ym,0.0):+7.0f} | CLEAN_COMBO:{ym_cmb.get(ym,0.0):+7.0f}"
        )

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
