#!/usr/bin/env python3
"""
V8 MORNING SCALP (09:20 -> 09:35) + HIGH QUANTITY STRESS TEST — ORB5_PRO (60 Stocks, 1Y Fyers 5m)
Tests:
  1) Immediate entry right after 09:20 alert vs +5m manual delay vs Pending Trigger
  2) Quick morning close at 09:35 AM (plus 09:30 / 09:45 / 10:00 vs V7 VWAP_11A benchmark)
  3) Increased Quantity / Sizing (Rs 500 -> Rs 1,000 -> Rs 1,500 -> Full 4x / 5x Margin on Top-1)

Reports BOTH Raw (pre-cost) and Net (@ 0.05%/leg Realistic & 0.10%/leg Brutal),
plus H1/H2, Oct-Dec, Avg Move %, Avg Charges, Max DD, and Worst Single Trade.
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
                "appType": app_type, "code_challenge": "", "state": "bt8", "scope": "",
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
            c920 = float(bar0["close"].iloc[0])
            ctx[d] = (c920 - prev_close) / prev_close * 100.0
        prev_close = float(g["close"].iloc[-1])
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


# ===================== CANDIDATE PRECOMPUTATION =====================
def precompute_orb5(symbol_dfs: dict, nf_ctx: dict):
    by_date = {}
    day_lookup = {}

    for sym, df in symbol_dfs.items():
        dates = sorted(df["date_str"].unique())
        if len(dates) < 10:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}
        v5_hist = []
        prev_close = None

        for d in dates:
            day_df = groups[d].copy()
            tp = (day_df["high"] + day_df["low"] + day_df["close"]) / 3.0
            cum_v = day_df["volume"].cumsum().replace(0, np.nan)
            day_df["vwap"] = (tp * day_df["volume"]).cumsum() / cum_v
            day_lookup[(sym, d)] = day_df

            bar0 = day_df[day_df["time_str"] == "09:15"]
            v0 = float(bar0["volume"].iloc[0]) if len(bar0) == 1 else 0.0

            if prev_close is not None and len(bar0) == 1 and len(v5_hist) >= 5:
                v5_avg = float(np.mean(v5_hist[-14:]))
                if prev_close > 100.0 and v5_avg > 0:
                    op = float(bar0["open"].iloc[0])
                    hi = float(bar0["high"].iloc[0])
                    lo = float(bar0["low"].iloc[0])
                    cl = float(bar0["close"].iloc[0])
                    rng = hi - lo
                    if rng > 0 and cl < op:
                        body = (op - cl) / rng
                        rvol5 = v0 / v5_avg
                        if body >= 0.45 and rvol5 >= 2.0:
                            entry_trig = tick_round(lo, "down")
                            sl = tick_round(hi, "up")
                            if sl > entry_trig:
                                sl_pct = (sl - entry_trig) / entry_trig * 100.0
                                if 0.40 <= sl_pct <= 3.50:
                                    by_date.setdefault(d, []).append({
                                        "sym": sym, "trig": entry_trig, "sl": sl, "rvol5": rvol5,
                                    })

            if v0 > 0:
                v5_hist.append(v0)
            if len(day_df):
                prev_close = float(day_df["close"].iloc[-1])

    valid_by_date = {
        d: sorted(by_date.get(d, []), key=lambda x: -x["rvol5"])
        for d in sorted(nf_ctx.keys())
        if nf_ctx[d] < 0.20 and by_date.get(d)
    }
    return valid_by_date, day_lookup


# ===================== SIZING & SIMULATION =====================
def calc_qty(entry_px: float, sl_px: float, rem_margin: float, sizing_mode: str) -> int:
    rps = sl_px - entry_px
    if rps <= 0 or entry_px <= 0:
        return 0
    max_5x_qty = int((rem_margin * MIS_LEV) / entry_px)
    if max_5x_qty < 1:
        return 0

    if sizing_mode == "R500":
        raw = int(500.0 / rps)
        ideal = 1 if (raw < 1 and rps <= 575.0) else raw
        return min(max_5x_qty, ideal)
    if sizing_mode == "R1000":
        raw = int(1000.0 / rps)
        ideal = 1 if (raw < 1 and rps <= 1150.0) else raw
        return min(max_5x_qty, ideal)
    if sizing_mode == "R1500":
        raw = int(1500.0 / rps)
        ideal = 1 if (raw < 1 and rps <= 1725.0) else raw
        max_4x = int((rem_margin * 4.0) / entry_px)
        return min(max_4x, ideal)
    if sizing_mode == "FULL4X":
        return int((rem_margin * 4.0) / entry_px)
    if sizing_mode == "FULL5X":
        return max_5x_qty
    return 0


def run_config(valid_by_date, day_lookup, slip_pct: float,
               entry_mode: str, exit_bar_time: str, sizing_mode: str, max_trades: int,
               vwap_11a: bool = False):
    trades = []
    for d, cands in valid_by_date.items():
        used_margin = 0.0
        taken = 0
        for item in cands:
            if taken >= max_trades:
                break
            day_df = day_lookup[(item["sym"], d)]
            if len(day_df) < 6:
                continue

            sl_px = item["sl"]
            trig_px = item["trig"]
            fill_idx = raw_fill = None

            if entry_mode == "IMMED_920":
                row1 = day_df[day_df["time_str"] == "09:20"]
                if row1.empty:
                    continue
                fill_idx = int(row1.index[0])
                raw_fill = float(row1["open"].iloc[0])
            elif entry_mode == "DELAY_925":
                row2 = day_df[day_df["time_str"] == "09:25"]
                if row2.empty:
                    continue
                fill_idx = int(row2.index[0])
                raw_fill = float(row2["open"].iloc[0])
            elif entry_mode == "PEND_TRIG":
                cutoff = min("10:30", exit_bar_time) if exit_bar_time < "10:30" else "10:30"
                for j in range(1, len(day_df) - 1):
                    row = day_df.iloc[j]
                    if row["time_str"] > cutoff:
                        break
                    o, l = float(row["open"]), float(row["low"])
                    if o <= trig_px:
                        fill_idx, raw_fill = j, o
                        break
                    if l <= trig_px:
                        fill_idx, raw_fill = j, trig_px
                        break

            if fill_idx is None or raw_fill is None or raw_fill >= sl_px:
                continue

            rem_margin = max(0.0, CAPITAL - used_margin)
            qty = calc_qty(raw_fill, sl_px, rem_margin, sizing_mode)
            if qty < 1:
                continue

            used_margin += (raw_fill * qty) / MIS_LEV
            taken += 1

            entry_px = raw_fill * (1.0 - slip_pct)
            raw_exit = exit_px = None
            vwap_cnt = 0

            for j in range(fill_idx, len(day_df)):
                row = day_df.iloc[j]
                t_str = row["time_str"]
                hi = float(row["high"])
                cl = float(row["close"])
                vw = float(row["vwap"]) if not pd.isna(row["vwap"]) else cl

                if hi >= sl_px:
                    raw_exit = sl_px
                    exit_px = sl_px * (1.0 + slip_pct)
                    break

                if t_str >= exit_bar_time:
                    raw_exit = cl
                    exit_px = cl * (1.0 + slip_pct)
                    break

                if vwap_11a and j > fill_idx and t_str >= "11:00":
                    if cl > vw:
                        vwap_cnt += 1
                        if vwap_cnt >= 2:
                            raw_exit = cl
                            exit_px = cl * (1.0 + slip_pct)
                            break
                    else:
                        vwap_cnt = 0

            if raw_exit is None:
                cl = float(day_df["close"].iloc[-1])
                raw_exit = cl
                exit_px = cl * (1.0 + slip_pct)

            raw_pnl = (raw_fill - raw_exit) * qty
            gross = (entry_px - exit_px) * qty
            charges = fyers_intraday_charges(qty, exit_px, entry_px)
            move_pct = (raw_fill - raw_exit) / raw_fill * 100.0

            trades.append({
                "date": d, "sym": item["sym"], "qty": qty,
                "pos_val": raw_fill * qty, "move_pct": move_pct,
                "raw": raw_pnl, "charges": charges, "net": gross - charges,
            })

    return pd.DataFrame(trades)


def fmt_row(label: str, df: pd.DataFrame, mid_date: str) -> str:
    if df.empty:
        return f"{label:24s} | NO TRADES"
    n = len(df)
    raw_wr = 100.0 * (df["raw"] > 0).sum() / n
    raw_pos = float(df.loc[df["raw"] > 0, "raw"].sum())
    raw_neg = abs(float(df.loc[df["raw"] <= 0, "raw"].sum()))
    raw_pf = raw_pos / raw_neg if raw_neg > 0 else 9.99

    net_wr = 100.0 * (df["net"] > 0).sum() / n
    net_pos = float(df.loc[df["net"] > 0, "net"].sum())
    net_neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    net_pf = net_pos / net_neg if net_neg > 0 else 9.99

    net = float(df["net"].sum())
    avg_chg = float(df["charges"].mean())
    avg_mv = float(df["move_pct"].mean())
    worst = float(df["net"].min())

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

    return (
        f"{label:24s} | N:{n:3d} | Raw:{raw_wr:4.1f}% PF{raw_pf:4.2f} | "
        f"Net:{net_wr:4.1f}% PF{net_pf:4.2f} Rs{net:+7.0f} | "
        f"H1:{h1:+6.0f} H2:{h2:+6.0f} Oct-D:{q4:+6.0f} | "
        f"Mv:{avg_mv:+.2f}% Chg:{avg_chg:3.0f} | DD:{dd:6.0f} Wst:{worst:6.0f} LS:{max_ls:2d}"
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
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-06-30"

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")

    valid_by_date, day_lookup = precompute_orb5(symbol_dfs, nf_ctx)

    GRID = [
        ("A1_IMM920_EX0930_R500", "IMMED_920", "09:25", "R500", 3, False),
        ("A2_IMM920_EX0935_R500", "IMMED_920", "09:30", "R500", 3, False),
        ("A3_DLY925_EX0935_R500", "DELAY_925", "09:30", "R500", 3, False),
        ("A4_TRG_EX0935_R500",    "PEND_TRIG", "09:30", "R500", 3, False),
        ("A5_IMM920_EX0945_R500", "IMMED_920", "09:40", "R500", 3, False),
        ("A6_IMM920_EX1000_R500", "IMMED_920", "09:55", "R500", 3, False),
        ("B1_IMM920_0935_R1000x2","IMMED_920", "09:30", "R1000", 2, False),
        ("B2_IMM920_0935_R1500x1","IMMED_920", "09:30", "R1500", 1, False),
        ("B3_IMM920_0935_FULL4X", "IMMED_920", "09:30", "FULL4X", 1, False),
        ("B4_IMM920_0935_FULL5X", "IMMED_920", "09:30", "FULL5X", 1, False),
        ("B5_DLY925_0935_FULL4X", "DELAY_925", "09:30", "FULL4X", 1, False),
        ("B6_TRG_0935_FULL4X",    "PEND_TRIG", "09:30", "FULL4X", 1, False),
        ("C1_V7_VWAP11A_R500",    "PEND_TRIG", "15:10", "R500", 3, True),
        ("C2_V7_VWAP11A_R1000x2", "PEND_TRIG", "15:10", "R1000", 2, True),
        ("C3_BASE_EOD_R500",      "PEND_TRIG", "15:10", "R500", 3, False),
    ]

    lines = [
        f"V8 SCALP (09:20->09:35) + HIGH QTY TEST — ORB5_PRO ({len(symbol_dfs)}/60 stocks | Split: {mid_date})",
        "Note: 09:30 bar close = exact 09:35 AM exit | IMM920 = instant 09:20 | DLY925 = realistic manual delay",
        "=" * 145,
    ]

    for slip, stag in [(0.0005, "0.05% Heavy/Realistic"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        for cfg in GRID:
            lbl, em, eb, sm, mt, vw = cfg
            df_r = run_config(valid_by_date, day_lookup, slip, em, eb, sm, mt, vw)
            lines.append(fmt_row(lbl, df_r, mid_date))

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
