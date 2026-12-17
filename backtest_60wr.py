#!/usr/bin/env python3
"""
V7 EXIT & REVERSAL PROTECTION TEST — ORB5_PRO SHORT (Exact 60 Stocks, 1-Year Fyers 5m)
Tests whether Breakeven Trail, VWAP (hlc3) Exit, Fixed Target, or Early Time Exit
fixes V-shaped intraday reversals (like LUPIN 17-Dec & Oct-Dec 2026 chop) WITHOUT
destroying full-year profitability.

Reports BOTH Full-Year (H1/H2, No3, DD, LS) AND Recent 3M (Oct-Dec) Net P&L
at 0.05%/leg (Heavy) and 0.10%/leg (Brutal) slippage.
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
                "appType": app_type, "code_challenge": "", "state": "bt7", "scope": "",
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


# ===================== EXACT ORB5_PRO CANDIDATES + SESSION VWAP =====================
def precompute_orb5_entries(symbol_dfs: dict, nf_ctx: dict):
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
                            entry = tick_round(lo, "down")
                            sl = tick_round(hi, "up")
                            if sl > entry:
                                sl_pct = (sl - entry) / entry * 100.0
                                if 0.40 <= sl_pct <= 3.50:
                                    by_date.setdefault(d, []).append({
                                        "sym": sym, "entry": entry, "sl": sl, "rvol5": rvol5,
                                    })

            if v0 > 0:
                v5_hist.append(v0)
            if len(day_df):
                prev_close = float(day_df["close"].iloc[-1])

    sized_orders = []
    for d in sorted(nf_ctx.keys()):
        if nf_ctx[d] >= 0.20:
            continue
        cands = sorted(by_date.get(d, []), key=lambda x: -x["rvol5"])
        used_margin = 0.0
        taken = 0
        for item in cands:
            if taken >= 3:
                break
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
            if max_qty < 1:
                continue
            qty = min(max_qty, ideal_qty)
            used_margin += (item["entry"] * qty) / MIS_LEV
            taken += 1
            sized_orders.append({
                "date": d, "sym": item["sym"], "trig": item["entry"],
                "sl": item["sl"], "qty": qty,
            })

    return sized_orders, day_lookup


# ===================== EXIT ENGINE =====================
EXIT_MODES = [
    # (label, be_trig_r, be_lock_r, trail_step_r, tgt_r, vwap_consec, vwap_after, eod_time)
    ("01_BASE_EOD_1510", None, None, None, None, 0, None, "15:10"),
    ("02_BE_at_0.7R",    0.70, 0.00, None, None, 0, None, "15:10"),
    ("03_BE_at_1.0R",    1.00, 0.00, None, None, 0, None, "15:10"),
    ("04_BE_1.0R+0.2L",  1.00, 0.20, None, None, 0, None, "15:10"),
    ("05_TRAIL_1R_STEP", 1.00, 0.00, 0.50, None, 0, None, "15:10"),
    ("06_VWAP_1BAR",     None, None, None, None, 1, "09:25", "15:10"),
    ("07_VWAP_2BAR",     None, None, None, None, 2, "09:25", "15:10"),
    ("08_VWAP_2BAR_11A", None, None, None, None, 2, "11:00", "15:10"),
    ("09_TGT_1.5R",      None, None, None, 1.50, 0, None, "15:10"),
    ("10_TGT_2.0R",      None, None, None, 2.00, 0, None, "15:10"),
    ("11_TGT_2.5R",      None, None, None, 2.50, 0, None, "15:10"),
    ("12_EARLY_1230",    None, None, None, None, 0, None, "12:30"),
    ("13_EARLY_1400",    None, None, None, None, 0, None, "14:00"),
    ("14_BE0.8+VWAP2",   0.80, 0.00, None, None, 2, "09:25", "15:10"),
    ("15_BE1.0+TGT2.0",  1.00, 0.00, None, 2.00, 0, None, "15:10"),
]


def simulate_exit(day_df, trig_px, orig_sl, qty, slip_pct, cfg):
    _, be_trig_r, be_lock_r, trail_step_r, tgt_r, vwap_consec, vwap_after, eod_time = cfg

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
    if fill_idx is None or raw_fill >= orig_sl:
        return None

    r_pt = orig_sl - raw_fill
    if r_pt <= 0:
        return None

    entry_px = raw_fill * (1.0 - slip_pct)
    cur_sl = orig_sl
    tgt_px = (raw_fill - tgt_r * r_pt) if tgt_r else None

    be_armed = False
    max_fav_r = 0.0
    vwap_cnt = 0
    exit_px = None
    reason = "EOD"

    for j in range(fill_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi = float(row["high"])
        lo = float(row["low"])
        cl = float(row["close"])
        vw = float(row["vwap"]) if not pd.isna(row["vwap"]) else cl

        if hi >= cur_sl:
            exit_px = cur_sl * (1.0 + slip_pct)
            reason = "BE/TRL" if cur_sl < orig_sl else "SL"
            break

        if tgt_px is not None and lo <= tgt_px:
            exit_px = tgt_px * (1.0 + slip_pct)
            reason = "TGT"
            break

        if t_str >= eod_time:
            exit_px = cl * (1.0 + slip_pct)
            reason = "TIME"
            break

        if vwap_consec > 0 and j > fill_idx and t_str >= vwap_after:
            if cl > vw:
                vwap_cnt += 1
                if vwap_cnt >= vwap_consec:
                    exit_px = cl * (1.0 + slip_pct)
                    reason = "VWAP"
                    break
            else:
                vwap_cnt = 0

        # Update Breakeven / Step Trail AFTER bar close (zero intrabar lookahead)
        bar_fav_r = (raw_fill - lo) / r_pt
        if bar_fav_r > max_fav_r:
            max_fav_r = bar_fav_r

        if be_trig_r is not None and not be_armed and max_fav_r >= be_trig_r:
            new_sl = raw_fill - (be_lock_r or 0.0) * r_pt
            if new_sl < cur_sl:
                cur_sl = new_sl
                be_armed = True

        if trail_step_r is not None and be_armed:
            steps = math.floor((max_fav_r - 1.0) / trail_step_r)
            if steps >= 1:
                lock_r = steps * trail_step_r
                new_sl = raw_fill - lock_r * r_pt
                if new_sl < cur_sl:
                    cur_sl = new_sl

    if exit_px is None:
        exit_px = float(day_df["close"].iloc[-1]) * (1.0 + slip_pct)

    gross = (entry_px - exit_px) * qty
    charges = fyers_intraday_charges(qty, exit_px, entry_px)
    return {"net": gross - charges, "charges": charges, "reason": reason}


def summarize(label: str, trades: list, mid_date: str) -> str:
    if not trades:
        return f"{label:17s} | NO TRADES"
    df = pd.DataFrame(trades)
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

    ym_pnl = df.groupby(df["date"].str.slice(0, 7))["net"].sum()
    gm = f"{int((ym_pnl > 0).sum())}/{len(ym_pnl)}"

    return (
        f"{label:17s} | N:{n:3d} | WR:{wr:4.1f}% | PF:{pf:4.2f} | Net:{net:+7.0f} | "
        f"H1:{h1:+6.0f} H2:{h2:+6.0f} | Oct-Dec:{q4:+6.0f} | No3:{no3:+6.0f} | GM:{gm:5s} | DD:{dd:6.0f} | LS:{max_ls:2d}"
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

    sized_orders, day_lookup = precompute_orb5_entries(symbol_dfs, nf_ctx)

    lines = [
        f"V7 EXIT & V-REVERSAL PROTECTION TEST — ORB5_PRO ({len(symbol_dfs)}/60 stocks | Split: {mid_date})",
        "Goal: Compare Baseline EOD vs Breakeven / Trail / VWAP(hlc3) / Fixed Target / Early Exit",
        "=" * 124,
    ]

    best_05_trades = {}
    for slip, stag in [(0.0005, "0.05% Heavy"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        for cfg in EXIT_MODES:
            label = cfg[0]
            tr_list = []
            for od in sized_orders:
                r = simulate_exit(day_lookup[(od["sym"], od["date"])], od["trig"], od["sl"], od["qty"], slip, cfg)
                if r:
                    r["date"] = od["date"]
                    r["sym"] = od["sym"]
                    tr_list.append(r)
            lines.append(summarize(label, tr_list, mid_date))
            if slip == 0.0005:
                best_05_trades[label] = tr_list

    lines.append("=" * 124)
    lines.append("MONTHLY NET P&L @ 0.05%/leg: BASE_EOD vs BE_1.0R vs VWAP_2BAR vs TGT_2.0R")
    picks = ["01_BASE_EOD_1510", "03_BE_at_1.0R", "07_VWAP_2BAR", "10_TGT_2.0R"]
    yms = {}
    all_ym = set()
    for p in picks:
        d = pd.DataFrame(best_05_trades.get(p, []))
        if not d.empty:
            s = d.groupby(d["date"].str.slice(0, 7))["net"].sum()
            yms[p] = s
            all_ym.update(s.index)
        else:
            yms[p] = pd.Series(dtype=float)

    for ym in sorted(all_ym):
        lines.append(
            f"{ym} | BASE:{yms[picks[0]].get(ym,0.0):+7.0f} | BE_1.0R:{yms[picks[1]].get(ym,0.0):+7.0f} | "
            f"VWAP_2BAR:{yms[picks[2]].get(ym,0.0):+7.0f} | TGT_2.0R:{yms[picks[3]].get(ym,0.0):+7.0f}"
        )

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
