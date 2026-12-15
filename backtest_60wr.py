#!/usr/bin/env python3
"""
EXACT V5 STRESS TEST — 1-to-1 Audit of orb_strict_live.py (UNIVERSE_60) vs ORB_LN_20R (V4)
Replicates orb_strict_live.py line-for-line on real 1-Year Fyers 5m data across all 60 stocks:
  - NF_MAX = +0.20%, MIN_RVOL5 = 2.0 (14d avg), MIN_BODY = 0.45, NO c0 < prev_close filter
  - prev_close > 100, SL 0.40%-3.50%, Pending SELL Trigger @ 09:15 Low, Cutoff 10:30, EOD 15:14
  - Exact NSE tick rounding + exact margin-based size_candidates (Top-3, no Rs 40k pos cap)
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

UNIVERSE_30_SET = {
    "SBIN", "TRENT", "HCLTECH", "HINDUNILVR", "POWERGRID", "PNB", "INFY", "TCS",
    "ICICIBANK", "HDFCBANK", "AXISBANK", "KOTAKBANK", "RELIANCE", "M&M", "BAJFINANCE",
    "LT", "SUNPHARMA", "CIPLA", "DLF", "BEL", "HAL", "INDUSINDBK", "TECHM", "COFORGE",
    "PERSISTENT", "DIXON", "POLYCAB", "LUPIN", "TATASTEEL", "BHARTIARTL",
}


# ===================== TICK HELPERS (EXACT FROM orb_strict_live.py) =====================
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
                "appType": app_type, "code_challenge": "", "state": "bt5", "scope": "",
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
        if prev_close is not None and len(bar0) == 1:
            o0 = float(bar0["open"].iloc[0])
            c0 = float(bar0["close"].iloc[0])
            ctx[d] = {
                "chg_920_pct": (c0 - prev_close) / prev_close * 100.0,
                "bar0_green": c0 > o0,
            }
        prev_close = float(g["close"].iloc[-1])
    return ctx


# ===================== COSTS & SIMULATION =====================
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


def execute_short_pending(day_df, trig_px, sl_px, qty, slip_pct, cutoff="10:30", eod_time="15:10"):
    fill_idx = raw_fill = None
    for j in range(1, len(day_df) - 1):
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
    if fill_idx is None:
        return None

    entry_px = raw_fill * (1.0 - slip_pct)
    exit_px = None
    reason = "EOD"
    for j in range(fill_idx, len(day_df)):
        row = day_df.iloc[j]
        hi, cl = float(row["high"]), float(row["close"])
        if hi >= sl_px:
            exit_px, reason = sl_px * (1.0 + slip_pct), "SL"
            break
        if row["time_str"] >= eod_time:
            exit_px, reason = cl * (1.0 + slip_pct), "EOD"
            break
    if exit_px is None:
        exit_px = float(day_df["close"].iloc[-1]) * (1.0 + slip_pct)

    gross = (entry_px - exit_px) * qty
    charges = fyers_intraday_charges(qty, exit_px, entry_px)
    return {"gross": gross, "charges": charges, "net": gross - charges, "reason": reason}


def execute_long_orb(day_df, sl_px, rr_mult, slip_pct, max_pos_val=40000.0):
    if len(day_df) < 3:
        return None
    raw_entry = float(day_df["open"].iloc[1])
    if raw_entry <= sl_px:
        return None
    sl_dist = raw_entry - sl_px
    sl_pct = sl_dist / raw_entry
    if sl_pct < 0.006 or sl_pct > 0.025:
        return None
    qty = min(int(RISK_RS // sl_dist), int(max_pos_val // raw_entry))
    if qty < 1:
        return None

    entry_px = raw_entry * (1.0 + slip_pct)
    tgt_px = raw_entry + rr_mult * sl_dist
    exit_px = None
    reason = "EOD"
    for j in range(1, len(day_df)):
        row = day_df.iloc[j]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
        if lo <= sl_px:
            exit_px, reason = sl_px * (1.0 - slip_pct), "SL"
            break
        if hi >= tgt_px:
            exit_px, reason = tgt_px * (1.0 - slip_pct), "TGT"
            break
        if row["time_str"] >= "15:10":
            exit_px, reason = cl * (1.0 - slip_pct), "EOD"
            break
    if exit_px is None:
        exit_px = float(day_df["close"].iloc[-1]) * (1.0 - slip_pct)

    gross = (exit_px - entry_px) * qty
    charges = fyers_intraday_charges(qty, entry_px, exit_px)
    return {"gross": gross, "charges": charges, "net": gross - charges, "reason": reason}


# ===================== DAY-BY-DAY PORTFOLIO SIMULATOR =====================
def precompute_daily_candidates(symbol_dfs: dict):
    short_by_date = {}
    long_by_date = {}
    day_lookup = {}

    for sym, df in symbol_dfs.items():
        dates = sorted(df["date_str"].unique())
        if len(dates) < 10:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}
        v5_hist = []
        prev_close = None

        for d in dates:
            day_df = groups[d]
            day_lookup[(sym, d)] = day_df
            bar0 = day_df[day_df["time_str"] == "09:15"]
            v0 = float(bar0["volume"].iloc[0]) if len(bar0) == 1 else 0.0

            if prev_close is not None and len(bar0) == 1 and len(v5_hist) >= 5:
                v5_avg14 = float(np.mean(v5_hist[-14:]))
                v5_avg15 = float(np.mean(v5_hist[-15:])) if len(v5_hist) >= 10 else 0.0

                op = float(bar0["open"].iloc[0])
                hi = float(bar0["high"].iloc[0])
                lo = float(bar0["low"].iloc[0])
                cl = float(bar0["close"].iloc[0])
                rng = hi - lo

                if rng > 0:
                    # 1) EXACT orb_strict_live.py candidate rules
                    if prev_close > 100.0 and cl < op and v5_avg14 > 0:
                        body_ratio = (op - cl) / rng
                        rvol5 = v0 / v5_avg14
                        if body_ratio >= 0.45 and rvol5 >= 2.0:
                            entry = tick_round(lo, "down")
                            sl = tick_round(hi, "up")
                            if sl > entry:
                                sl_pct = (sl - entry) / entry * 100.0
                                if 0.40 <= sl_pct <= 3.50:
                                    short_by_date.setdefault(d, []).append({
                                        "sym": sym, "entry": entry, "sl": sl,
                                        "sl_pct": sl_pct, "rvol5": rvol5,
                                    })

                    # 2) EXACT ORB_LN_20R (V4) candidate rules
                    if v5_avg15 > 0 and cl > op and cl > prev_close:
                        body_ratio = (cl - op) / rng
                        rvol5 = v0 / v5_avg15
                        if body_ratio >= 0.60 and rvol5 >= 2.0:
                            long_by_date.setdefault(d, []).append({
                                "sym": sym, "sl": lo * 0.999, "rvol5": rvol5,
                            })

            if v0 > 0:
                v5_hist.append(v0)
            if len(day_df):
                prev_close = float(day_df["close"].iloc[-1])

    return short_by_date, long_by_date, day_lookup


def size_exact_orb_short(cands: list, max_trades: int = 3, max_pos_cap: float = None, min_sl_pct: float = 0.40):
    ranked = sorted(cands, key=lambda x: -x["rvol5"])
    used_margin = 0.0
    sized = []
    for item in ranked:
        if len(sized) >= max_trades:
            break
        if item["sl_pct"] < min_sl_pct:
            continue
        rps = item["sl"] - item["entry"]
        if rps <= 0:
            continue
        raw_qty = int(RISK_RS / rps)
        if raw_qty < 1:
            if rps <= RISK_RS * 1.15:
                ideal_qty = 1
            else:
                continue
        else:
            ideal_qty = raw_qty

        rem_margin = max(0.0, CAPITAL - used_margin)
        max_qty = int((rem_margin * MIS_LEV) / item["entry"])
        if max_pos_cap is not None:
            max_qty = min(max_qty, int(max_pos_cap // item["entry"]))
        if max_qty < 1:
            continue
        qty = min(max_qty, ideal_qty)
        used_margin += (item["entry"] * qty) / MIS_LEV
        out = dict(item)
        out["qty"] = qty
        sized.append(out)
    return sized


def evaluate_suite(short_by_date, long_by_date, day_lookup, nf_ctx, slip_pct: float):
    res = {
        "ORB5_PRO_EXACT_60": [],
        "ORB5_PRO_CAP40_60": [],
        "ORB5_PRO_EXACT_30": [],
        "ORB_LN_20R_30": [],
        "ORB_LN_20R_60": [],
        "DUAL_LN20+SHPRO60": [],
    }

    for d in sorted(nf_ctx.keys()):
        nf = nf_ctx[d]
        n_chg = nf["chg_920_pct"]
        nf_bull = nf["bar0_green"] or (n_chg >= 0.0)

        sh_all = short_by_date.get(d, [])
        sh_cap_trades = []
        if n_chg < 0.20 and sh_all:
            for p in size_exact_orb_short(sh_all, max_trades=3, max_pos_cap=None, min_sl_pct=0.40):
                tr = execute_short_pending(day_lookup[(p["sym"], d)], p["entry"], p["sl"], p["qty"], slip_pct)
                if tr:
                    tr.update({"date": d, "sym": p["sym"], "score": p["rvol5"]})
                    res["ORB5_PRO_EXACT_60"].append(tr)

            for p in size_exact_orb_short(sh_all, max_trades=2, max_pos_cap=40000.0, min_sl_pct=0.60):
                tr = execute_short_pending(day_lookup[(p["sym"], d)], p["entry"], p["sl"], p["qty"], slip_pct)
                if tr:
                    tr.update({"date": d, "sym": p["sym"], "score": p["rvol5"]})
                    res["ORB5_PRO_CAP40_60"].append(tr)
                    sh_cap_trades.append(tr)

            sh_30 = [x for x in sh_all if x["sym"] in UNIVERSE_30_SET]
            for p in size_exact_orb_short(sh_30, max_trades=3, max_pos_cap=None, min_sl_pct=0.40):
                tr = execute_short_pending(day_lookup[(p["sym"], d)], p["entry"], p["sl"], p["qty"], slip_pct)
                if tr:
                    tr.update({"date": d, "sym": p["sym"], "score": p["rvol5"]})
                    res["ORB5_PRO_EXACT_30"].append(tr)

        ln_all = long_by_date.get(d, [])
        ln_60_trades = []
        if nf_bull and ln_all:
            ln_30 = sorted([x for x in ln_all if x["sym"] in UNIVERSE_30_SET], key=lambda x: -x["rvol5"])
            taken = 0
            for p in ln_30:
                if taken >= 2:
                    break
                tr = execute_long_orb(day_lookup[(p["sym"], d)], p["sl"], 2.0, slip_pct, 40000.0)
                if tr:
                    tr.update({"date": d, "sym": p["sym"], "score": p["rvol5"]})
                    res["ORB_LN_20R_30"].append(tr)
                    taken += 1

            ln_60 = sorted(ln_all, key=lambda x: -x["rvol5"])
            taken = 0
            for p in ln_60:
                if taken >= 2:
                    break
                tr = execute_long_orb(day_lookup[(p["sym"], d)], p["sl"], 2.0, slip_pct, 40000.0)
                if tr:
                    tr.update({"date": d, "sym": p["sym"], "score": p["rvol5"]})
                    res["ORB_LN_20R_60"].append(tr)
                    ln_60_trades.append(tr)
                    taken += 1

        comb = sorted(ln_60_trades + sh_cap_trades, key=lambda x: -x["score"])[:2]
        res["DUAL_LN20+SHPRO60"].extend(comb)

    return {k: pd.DataFrame(v) for k, v in res.items()}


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
    }


def fmt_row(label: str, m: dict) -> str:
    if m.get("n", 0) == 0:
        return f"{label:19s} | NO TRADES"
    ok = "PASS" if (m["pf"] >= 1.25 and m["h1"] > 0 and m["h2"] > 0 and m["net_no3"] > 0) else "FAIL"
    avg_chg = m["chg"] / m["n"]
    return (
        f"{label:19s} | N:{m['n']:3d} | WR:{m['wr']:4.1f}% | PF:{m['pf']:4.2f} | Net:{m['net']:+7.0f} | "
        f"AvgChg:{avg_chg:4.0f} | H1:{m['h1']:+6.0f} H2:{m['h2']:+6.0f} | "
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
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-06-24"

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")
        else:
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: EMPTY")

    short_by_date, long_by_date, day_lookup = precompute_daily_candidates(symbol_dfs)

    lines = [
        f"EXACT V5 AUDIT: orb_strict_live.py ({len(symbol_dfs)}/60 stocks) vs ORB_LN_20R | Split: {mid_date}",
        "Gate: Net PF>=1.25, BOTH H1>0 & H2>0, Profitable even WITHOUT Top-3 trades",
        "=" * 132,
    ]

    order = [
        "ORB5_PRO_EXACT_60",
        "ORB5_PRO_CAP40_60",
        "ORB5_PRO_EXACT_30",
        "ORB_LN_20R_30",
        "ORB_LN_20R_60",
        "DUAL_LN20+SHPRO60",
    ]

    for slip, stag in [(0.00025, "0.025% Base"), (0.0005, "0.05% Heavy"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        dfs = evaluate_suite(short_by_date, long_by_date, day_lookup, nf_ctx, slip_pct=slip)
        for name in order:
            m = calc_metrics(dfs[name], mid_date)
            lines.append(fmt_row(name, m))

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
