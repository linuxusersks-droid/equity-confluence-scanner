#!/usr/bin/env python3
"""
V9 STRUCTURAL & PRICE-ACTION UPGRADE TEST — ORB5_PRO SHORT (60 Stocks, 1Y Real Fyers 5m)
Zero duplication of V1-V8! Tests ONLY genuinely NEW price-action & index-reversal edges
on top of our V7 Champion exit (11:00 AM + 2-Bar Session VWAP):

  Group A — Higher-TF Price-Action Entry Filters (NO lagging EMAs):
    A1: Below Prev Close (c0 < prev_close) — breakdown shorts
    A2: Gap-Up Trap Fade ONLY (o0 > prev_close & red 09:15 bar) — liquidity trap shorts
    A3: Prev Day Low (PDL) Break (lo0 < prev_low) — structural support breakdown
    A4: 5-Day Price Downtrend (prev_close < close 5d ago) — avoids strong uptrend stocks
    A5: Strong Seller Close (lower wick <= 25% of bar) — avoids bottom-wick absorption
    A6: Tighter Trigger Cutoff (10:00 AM vs 10:30 AM)
    A7: Top-2 RVOL Picks/Day (instead of Top-3)
    A8: Nifty 5-Day Downtrend regime filter

  Group B — Nifty 50 Intraday Reversal Kill-Switch Exits (Index Price Action):
    B1: Exit if Nifty 5m closes above Nifty 09:15 High (after 09:45 AM)
    B2: Exit if Nifty 5m closes above Nifty 15m High (after 10:00 AM)
    B3: Exit if Nifty turns Green (closes > Nifty Prev Close, after 10:00 AM)
    B4: Exit if Nifty 2-bars close above Nifty 09:15 High (after 10:30 AM)

  Group C — Combined Structural Filters + Stock VWAP 11A + Nifty Kill-Switch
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
                "appType": app_type, "code_challenge": "", "state": "bt9", "scope": "",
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


def build_nifty_intraday_ctx(nf_df: pd.DataFrame) -> dict:
    ctx = {}
    if nf_df.empty:
        return ctx
    prev_close = None
    nf_daily_closes = []

    for d, g in nf_df.groupby("date_str"):
        g = g.sort_values("dt").reset_index(drop=True)
        bar0 = g[g["time_str"] == "09:15"]
        ib15 = g[g["time_str"].isin(["09:15", "09:20", "09:25"])]
        if prev_close is not None and len(bar0) == 1:
            c920 = float(bar0["close"].iloc[0])
            h0 = float(bar0["high"].iloc[0])
            h15 = float(ib15["high"].max()) if len(ib15) == 3 else h0
            close_by_t = dict(zip(g["time_str"], g["close"].astype(float)))
            nf_5d_down = (len(nf_daily_closes) >= 5 and prev_close < nf_daily_closes[-5])
            ctx[d] = {
                "chg_920_pct": (c920 - prev_close) / prev_close * 100.0,
                "prev_close": prev_close,
                "h0": h0,
                "h15": h15,
                "close_by_t": close_by_t,
                "nf_5d_down": nf_5d_down,
            }
        dc = float(g["close"].iloc[-1])
        nf_daily_closes.append(dc)
        prev_close = dc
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


# ===================== PRECOMPUTE PRICE-ACTION FEATURES =====================
def precompute_pa_candidates(symbol_dfs: dict, nf_ctx: dict):
    by_date = {}
    day_lookup = {}

    for sym, df in symbol_dfs.items():
        dates = sorted(df["date_str"].unique())
        if len(dates) < 10:
            continue
        groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}
        v5_hist = []
        daily_hist = []

        for d in dates:
            day_df = groups[d].copy()
            tp = (day_df["high"] + day_df["low"] + day_df["close"]) / 3.0
            cum_v = day_df["volume"].cumsum().replace(0, np.nan)
            day_df["vwap"] = (tp * day_df["volume"]).cumsum() / cum_v
            day_lookup[(sym, d)] = day_df

            bar0 = day_df[day_df["time_str"] == "09:15"]
            v0 = float(bar0["volume"].iloc[0]) if len(bar0) == 1 else 0.0

            if len(daily_hist) >= 5 and len(bar0) == 1 and len(v5_hist) >= 5:
                prev_d = daily_hist[-1]
                prev_close = prev_d["c"]
                prev_low = prev_d["l"]
                prev_high = prev_d["h"]
                close_5d_ago = daily_hist[-5]["c"]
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
                        lower_wick_ratio = (cl - lo) / rng
                        if body >= 0.45 and rvol5 >= 2.0:
                            entry = tick_round(lo, "down")
                            sl = tick_round(hi, "up")
                            if sl > entry:
                                sl_pct = (sl - entry) / entry * 100.0
                                if 0.40 <= sl_pct <= 3.50:
                                    by_date.setdefault(d, []).append({
                                        "sym": sym, "trig": entry, "sl": sl,
                                        "rvol5": rvol5, "sl_pct": sl_pct,
                                        "below_pc": cl < prev_close,
                                        "gap_up_fade": op > prev_close,
                                        "pdl_break": lo < prev_low,
                                        "pdh_sweep": hi > prev_high,
                                        "down_5d": prev_close < close_5d_ago,
                                        "clean_close": lower_wick_ratio <= 0.25,
                                    })

            if v0 > 0:
                v5_hist.append(v0)
            if len(day_df):
                daily_hist.append({
                    "h": float(day_df["high"].max()),
                    "l": float(day_df["low"].min()),
                    "c": float(day_df["close"].iloc[-1]),
                })

    return by_date, day_lookup


# ===================== SIMULATOR =====================
def run_variant(by_date, day_lookup, nf_ctx, slip_pct: float,
                filter_fn=None, max_trades: int = 3, cutoff: str = "10:30",
                vwap_11a: bool = True, nf_exit_mode: str = None, nf_exit_after: str = "10:00"):
    trades = []
    for d in sorted(nf_ctx.keys()):
        nf = nf_ctx[d]
        if nf["chg_920_pct"] >= 0.20:
            continue
        raw_cands = by_date.get(d, [])
        if not raw_cands:
            continue
        if filter_fn is not None:
            raw_cands = [x for x in raw_cands if filter_fn(x, nf)]
        if not raw_cands:
            continue

        cands = sorted(raw_cands, key=lambda x: -x["rvol5"])
        used_margin = 0.0
        taken = 0
        nf_closes = nf["close_by_t"]
        nf_h0 = nf["h0"]
        nf_h15 = nf["h15"]
        nf_pc = nf["prev_close"]

        for item in cands:
            if taken >= max_trades:
                break
            rps = item["sl"] - item["trig"]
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
            max_qty = int((rem_margin * MIS_LEV) / item["trig"])
            if max_qty < 1:
                continue
            qty = min(max_qty, ideal_qty)
            used_margin += (item["trig"] * qty) / MIS_LEV
            taken += 1

            day_df = day_lookup[(item["sym"], d)]
            trig_px = item["trig"]
            sl_px = item["sl"]

            fill_idx = raw_fill = None
            for j in range(1, len(day_df) - 1):
                row = day_df.iloc[j]
                if row["time_str"] >= cutoff:
                    break
                o, l = float(row["open"]), float(row["low"])
                if o <= trig_px:
                    fill_idx, raw_fill = j, o
                    break
                if l <= trig_px:
                    fill_idx, raw_fill = j, trig_px
                    break
            if fill_idx is None or raw_fill >= sl_px:
                continue

            entry_px = raw_fill * (1.0 - slip_pct)
            exit_px = None
            reason = "EOD"
            vwap_cnt = 0
            nf_cnt = 0

            for j in range(fill_idx, len(day_df)):
                row = day_df.iloc[j]
                t_str = row["time_str"]
                hi = float(row["high"])
                cl = float(row["close"])
                vw = float(row["vwap"]) if not pd.isna(row["vwap"]) else cl

                if hi >= sl_px:
                    exit_px, reason = sl_px * (1.0 + slip_pct), "SL"
                    break

                if t_str >= "15:10":
                    exit_px, reason = cl * (1.0 + slip_pct), "EOD"
                    break

                if vwap_11a and j > fill_idx and t_str >= "11:00":
                    if cl > vw:
                        vwap_cnt += 1
                        if vwap_cnt >= 2:
                            exit_px, reason = cl * (1.0 + slip_pct), "VWAP"
                            break
                    else:
                        vwap_cnt = 0

                if nf_exit_mode and j > fill_idx and t_str >= nf_exit_after:
                    nc = nf_closes.get(t_str)
                    if nc is not None:
                        if nf_exit_mode == "NF_H0_1B" and nc > nf_h0:
                            exit_px, reason = cl * (1.0 + slip_pct), "NF_EX"
                            break
                        elif nf_exit_mode == "NF_H0_2B":
                            if nc > nf_h0:
                                nf_cnt += 1
                                if nf_cnt >= 2:
                                    exit_px, reason = cl * (1.0 + slip_pct), "NF_EX"
                                    break
                            else:
                                nf_cnt = 0
                        elif nf_exit_mode == "NF_H15_1B" and nc > nf_h15:
                            exit_px, reason = cl * (1.0 + slip_pct), "NF_EX"
                            break
                        elif nf_exit_mode == "NF_GREEN_1B" and nc > nf_pc:
                            exit_px, reason = cl * (1.0 + slip_pct), "NF_EX"
                            break

            if exit_px is None:
                exit_px = float(day_df["close"].iloc[-1]) * (1.0 + slip_pct)

            gross = (entry_px - exit_px) * qty
            charges = fyers_intraday_charges(qty, exit_px, entry_px)
            trades.append({
                "date": d, "sym": item["sym"], "net": gross - charges,
                "charges": charges, "reason": reason,
            })

    return pd.DataFrame(trades)


def fmt_row(label: str, df: pd.DataFrame, mid_date: str) -> str:
    if df.empty:
        return f"{label:22s} | NO TRADES"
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

    ok = "PASS" if (n >= 40 and pf >= 1.40 and h1 > 0 and h2 > 0 and no3 > 0) else "WARN"
    return (
        f"{label:22s} | N:{n:3d} | WR:{wr:4.1f}% | PF:{pf:4.2f} | Net:{net:+7.0f} | "
        f"H1:{h1:+6.0f} H2:{h2:+6.0f} | Oct-D:{q4:+6.0f} | No3:{no3:+6.0f} | GM:{gm:5s} | DD:{dd:6.0f} | LS:{max_ls:2d} | {ok}"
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
    nf_ctx = build_nifty_intraday_ctx(nf_df)
    all_dates = sorted(nf_ctx.keys())
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-06-30"

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars")

    by_date, day_lookup = precompute_pa_candidates(symbol_dfs, nf_ctx)

    SPECS = [
        ("00_BASE_EOD_OLD",     None,                           3, "10:30", False, None,          "10:00"),
        ("01_V7_VWAP11A_BENCH", None,                           3, "10:30", True,  None,          "10:00"),
        ("A1_BELOW_PREV_CLOSE", lambda x, nf: x["below_pc"],    3, "10:30", True,  None,          "10:00"),
        ("A2_GAP_UP_FADE_ONLY", lambda x, nf: x["gap_up_fade"], 3, "10:30", True,  None,          "10:00"),
        ("A3_PDL_BREAK_ONLY",   lambda x, nf: x["pdl_break"],   3, "10:30", True,  None,          "10:00"),
        ("A4_5D_DOWNTREND",     lambda x, nf: x["down_5d"],     3, "10:30", True,  None,          "10:00"),
        ("A5_CLEAN_CLOSE_W25",  lambda x, nf: x["clean_close"], 3, "10:30", True,  None,          "10:00"),
        ("A6_CUTOFF_1000AM",    None,                           3, "10:00", True,  None,          "10:00"),
        ("A7_TOP2_RVOL_ONLY",   None,                           2, "10:30", True,  None,          "10:00"),
        ("A8_NF_5D_DOWN_ONLY",  lambda x, nf: nf["nf_5d_down"], 3, "10:30", True,  None,          "10:00"),
        ("B1_NF_H0_1B_0945",    None,                           3, "10:30", True,  "NF_H0_1B",    "09:45"),
        ("B2_NF_H15_1B_1000",   None,                           3, "10:30", True,  "NF_H15_1B",   "10:00"),
        ("B3_NF_GREEN_1000",    None,                           3, "10:30", True,  "NF_GREEN_1B", "10:00"),
        ("B4_NF_H0_2B_1030",    None,                           3, "10:30", True,  "NF_H0_2B",    "10:30"),
        ("C1_CLEANW25+NF_H15",  lambda x, nf: x["clean_close"], 3, "10:30", True,  "NF_H15_1B",   "10:00"),
        ("C2_TOP2+CUT10+NFH15", None,                           2, "10:00", True,  "NF_H15_1B",   "10:00"),
        ("C3_5DDN+NF_H15",      lambda x, nf: x["down_5d"],     3, "10:30", True,  "NF_H15_1B",   "10:00"),
    ]

    lines = [
        f"V9 PRICE-ACTION & NIFTY-REVERSAL UPGRADE TEST — ORB5_PRO ({len(symbol_dfs)}/60 stocks | Split: {mid_date})",
        "Gate: N>=40, PF>=1.40, H1>0, H2>0, NoTop3>0 | Focus: Improve Oct-Dec & Max DD without killing Net P&L",
        "=" * 134,
    ]

    saved_05 = {}
    for slip, stag in [(0.0005, "0.05% Heavy/Realistic"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        for lbl, fn, mt, cut, vw, nfm, nfa in SPECS:
            df_r = run_variant(by_date, day_lookup, nf_ctx, slip, fn, mt, cut, vw, nfm, nfa)
            lines.append(fmt_row(lbl, df_r, mid_date))
            if slip == 0.0005:
                saved_05[lbl] = df_r

    lines.append("=" * 134)
    lines.append("MONTHLY NET P&L @ 0.05%/leg: V7_BENCH vs A5_CLEAN_W25 vs B2_NF_H15 vs B3_NF_GREEN")
    picks = ["01_V7_VWAP11A_BENCH", "A5_CLEAN_CLOSE_W25", "B2_NF_H15_1B_1000", "B3_NF_GREEN_1000"]
    yms = {}
    all_ym = set()
    for p in picks:
        d = saved_05.get(p, pd.DataFrame())
        if not d.empty:
            s = d.groupby(d["date"].str.slice(0, 7))["net"].sum()
            yms[p] = s
            all_ym.update(s.index)
        else:
            yms[p] = pd.Series(dtype=float)

    for ym in sorted(all_ym):
        lines.append(
            f"{ym} | V7_BENCH:{yms[picks[0]].get(ym,0.0):+7.0f} | CLEAN_W25:{yms[picks[1]].get(ym,0.0):+7.0f} | "
            f"NF_H15:{yms[picks[2]].get(ym,0.0):+7.0f} | NF_GREEN:{yms[picks[3]].get(ym,0.0):+7.0f}"
        )

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
