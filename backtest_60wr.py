#!/usr/bin/env python3
"""
PHASE-3: 2-YEAR (730d | 2025 UNSEEN OUT-OF-SAMPLE + 2026) FINAL CONFIRMATION AUDIT
60 NSE Stocks, Real Fyers 5m Data — Zero Clutter, Only Pre-Registered Phase-2 Finalists!

Note: Enforces LOOKBACK_DAYS >= 730 even if workflow env passes 350, so no YAML edit needed.
Splits full 2-year dataset into 3 independent eras:
  - Y2025 (Completely Unseen Out-of-Sample! Never touched in V1-V12 or Phase-1/2!)
  - H1_26 (Jan-Jun 2026 Discovery era)
  - H2_26 (Jul-Dec 2026 Blind Lockbox era)

Tests Finalists at 0.05% Heavy & 0.10% Brutal Slippage + +5m Late Entry + Parameter Plateau + Quarterly P&L.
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
CAPITAL = float(os.getenv("CAPITAL", "27000") or "27000")
RISK_RS = float(os.getenv("RISK_RS", "500") or "500")
MIS_LEV = 5.0
# Force >= 730 calendar days (~2 full years) even if workflow env has LOOKBACK_DAYS=350
LOOKBACK_DAYS = max(730, int(os.getenv("LOOKBACK_DAYS", "730") or "730"))
REQUEST_DELAY = min(float(os.getenv("REQUEST_DELAY", "1.15") or "1.15"), 1.15)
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
                "appType": app_type, "code_challenge": "", "state": "p3_2y", "scope": "",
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
        nxt = min(cur + timedelta(days=95), end_dt)
        payload = {
            "symbol": fy_sym, "resolution": "5", "date_format": "1",
            "range_from": cur.strftime("%Y-%m-%d"), "range_to": nxt.strftime("%Y-%m-%d"),
            "cont_flag": "1",
        }
        for attempt in range(4):
            time.sleep(REQUEST_DELAY)
            try:
                resp = fyers.history(data=payload)
            except Exception:
                time.sleep(5 * (attempt + 1))
                continue
            if isinstance(resp, dict) and resp.get("s") == "ok":
                all_candles.extend(resp.get("candles", []))
                break
            if isinstance(resp, dict) and resp.get("s") == "no_data":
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
    orb5_by_date = {}

    for sym, df in symbol_dfs.items():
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
                                        "sym": sym, "trig": en, "sl": sl,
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

    return orb5_by_date, day_lookup


# ===================== SIMULATOR =====================
def sim_orb5_trade(day_df, trig_px, sl_px, qty, slip_pct, start_idx=1, cutoff="10:30",
                   vwap_after="11:00", eod_time="15:00"):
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
                 start_idx=1, eod_time="15:00", max_trades=3):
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
def mstats(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "net": 0.0, "dd": 0.0, "rodd": 0.0, "ls": 0, "no5": 0.0, "gm": "0/0", "qtr": pd.Series(dtype=float)}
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
    drop_k = 5 if n > 20 else 3
    df_nok = df.sort_values("net", ascending=False).iloc[drop_k:] if n > drop_k else df
    no5 = float(df_nok["net"].sum())
    ym = df.groupby(df["date"].str.slice(0, 7))["net"].sum()
    gm = f"{int((ym > 0).sum())}/{len(ym)}"
    dt_s = pd.to_datetime(df["date"])
    qtr = df.groupby(dt_s.dt.to_period("Q").astype(str))["net"].sum()
    return {"n": n, "wr": wr, "pf": pf, "net": net, "dd": dd, "rodd": rodd, "ls": max_ls, "no5": no5, "gm": gm, "qtr": qtr}


def eval_3eras(df: pd.DataFrame) -> dict:
    if df.empty:
        e = mstats(df)
        return {"full": e, "y25": e, "h1_26": e, "h2_26": e}
    d25 = df[df["date"] < "2026-01-01"]
    d26_1 = df[(df["date"] >= "2026-01-01") & (df["date"] < "2026-07-03")]
    d26_2 = df[df["date"] >= "2026-07-03"]
    return {"full": mstats(df), "y25": mstats(d25), "h1_26": mstats(d26_1), "h2_26": mstats(d26_2)}


def fmt_2y(label: str, ev: dict) -> str:
    f, y25, h1, h2 = ev["full"], ev["y25"], ev["h1_26"], ev["h2_26"]
    if f["n"] == 0:
        return f"{label:22s} | NO TRADES"
    all3_pos = (y25["net"] > 0 and h1["net"] > 0 and h2["net"] > 0)
    ok = (f["n"] >= 50 and f["pf"] >= 1.45 and y25["pf"] >= 1.25 and all3_pos and f["no5"] > 0)
    tag = "2Y_PASS" if ok else "WARN"
    return (
        f"{label:22s} | "
        f"UNSEEN_25:{y25['n']:3d}t PF{y25['pf']:4.2f} {y25['net']:+7.0f} | "
        f"H1_26:{h1['net']:+6.0f} H2_26:{h2['net']:+6.0f} | "
        f"2Y_TOT:{f['n']:3d}t WR{f['wr']:4.1f}% PF{f['pf']:4.2f} {f['net']:+7.0f} "
        f"No5:{f['no5']:+7.0f} GM:{f['gm']:5s} DD:{f['dd']:6.0f} RoDD:{f['rodd']:4.1f} LS:{f['ls']:2d} | {tag}"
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
    y25_days = sum(1 for d in all_dates if d < "2026-01-01")
    y26_days = sum(1 for d in all_dates if d >= "2026-01-01")

    symbol_dfs = {}
    for idx, sym in enumerate(UNIVERSE_60, 1):
        df = fetch_symbol_5m(fyers, f"NSE:{sym}-EQ", LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(UNIVERSE_60)}] {sym}: {len(df)} bars ({df['date_str'].iloc[0]}..{df['date_str'].iloc[-1]})")

    orb5_d, day_lookup = build_orb5_features(symbol_dfs, nf_ctx)

    c5d_risk = lambda x, n: 700.0 if (n["nf_5d_down"] and x["stock_5d_down"]) else 400.0
    def soft_bar_risk(x, n):
        dbl = n["nf_5d_down"] and x["stock_5d_down"]
        tight = x["bar0_atr"] <= 0.60
        if dbl and tight:
            return 800.0
        if dbl or tight:
            return 550.0
        return 300.0

    SPECS = [
        ("00_BENCH_A8_1510",      lambda n: n["nf_5d_down"], None,                                                                                              None,          1, "15:10"),
        ("01_V12_C5D_1510",       None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                                                c5d_risk,      1, "15:10"),
        ("F1_P10_C5D_1500",       None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                                                c5d_risk,      1, "15:00"),
        ("F2_P7_DROP040_1500",    None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["drop_pc_atr"] >= 0.40,                 c5d_risk,      1, "15:00"),
        ("F3_P6_BAR060_1500",     None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["bar0_atr"] <= 0.60,                    c5d_risk,      1, "15:00"),
        ("F4_C5D_BAR060_SOFT",    None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                                                soft_bar_risk, 1, "15:00"),
        ("F5_DROP040+BAR075",     None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["drop_pc_atr"]>=0.40 and x["bar0_atr"]<=0.75, c5d_risk, 1, "15:00"),
        ("F6_C5D_START0925_1500", None,                      lambda x, n: n["nf_5d_down"] or x["stock_5d_down"],                                                c5d_risk,      2, "15:00"),
        ("PL_DROP_030_1500",      None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["drop_pc_atr"] >= 0.30,                 c5d_risk,      1, "15:00"),
        ("PL_DROP_050_1500",      None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["drop_pc_atr"] >= 0.50,                 c5d_risk,      1, "15:00"),
        ("PL_BAR_055_1500",       None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["bar0_atr"] <= 0.55,                    c5d_risk,      1, "15:00"),
        ("PL_BAR_065_1500",       None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["bar0_atr"] <= 0.65,                    c5d_risk,      1, "15:00"),
        ("PL_BAR_070_1500",       None,                      lambda x, n: (n["nf_5d_down"] or x["stock_5d_down"]) and x["bar0_atr"] <= 0.70,                    c5d_risk,      1, "15:00"),
    ]

    d_start = all_dates[0] if all_dates else "N/A"
    d_end = all_dates[-1] if all_dates else "N/A"
    lines = [
        f"PHASE-3: 2-YEAR FINAL CONFIRMATION AUDIT ({len(symbol_dfs)}/60 Stocks | {d_start} .. {d_end})",
        f"ACTIVE SAMPLE: {len(all_dates)} Trading Days | UNSEEN 2025: {y25_days}d | 2026: {y26_days}d",
        "Strict 2Y Gate: N>=50, Overall PF>=1.45, UNSEEN_25 PF>=1.25, ALL 3 Eras > 0, NoTop5 > 0",
        "=" * 158,
    ]

    saved_05 = {}
    for slip, stag in [(0.0005, "0.05% Heavy/Realistic"), (0.0010, "0.10% Brutal")]:
        lines.append(f"--- SLIPPAGE: {stag} per leg ---")
        for lbl, dfn, ifn, rfn, sidx, eod_t in SPECS:
            df_r = run_strategy(orb5_d, day_lookup, nf_ctx, all_dates, slip, dfn, ifn, rfn, sidx, eod_t)
            ev = eval_3eras(df_r)
            lines.append(fmt_2y(lbl, ev))
            if slip == 0.0005:
                saved_05[lbl] = ev

    lines.append("=" * 158)
    lines.append("+5 MIN LATE ENTRY STRESS TEST @ 0.05%/leg (Core Finalists over Full 2 Years)")
    spec_map = {s[0]: s for s in SPECS}
    for nm in ["00_BENCH_A8_1510", "F1_P10_C5D_1500", "F2_P7_DROP040_1500", "F3_P6_BAR060_1500", "F4_C5D_BAR060_SOFT"]:
        _, dfn, ifn, rfn, sidx, eod_t = spec_map[nm]
        df_lt = run_strategy(orb5_d, day_lookup, nf_ctx, all_dates, 0.0005, dfn, ifn, rfn, sidx + 1, eod_t)
        lines.append(fmt_2y(f"{nm[:16]}_+5mLt", eval_3eras(df_lt)))

    lines.append("=" * 158)
    lines.append("QUARTERLY NET P&L @ 0.05%/leg: A8 vs F1(C5D_1500) vs F2(DROP040) vs F3(BAR060) vs F4(BAR_SOFT)")
    q_a8 = saved_05["00_BENCH_A8_1510"]["full"]["qtr"]
    q_f1 = saved_05["F1_P10_C5D_1500"]["full"]["qtr"]
    q_f2 = saved_05["F2_P7_DROP040_1500"]["full"]["qtr"]
    q_f3 = saved_05["F3_P6_BAR060_1500"]["full"]["qtr"]
    q_f4 = saved_05["F4_C5D_BAR060_SOFT"]["full"]["qtr"]
    all_q = sorted(set(q_a8.index) | set(q_f1.index) | set(q_f2.index) | set(q_f3.index) | set(q_f4.index))
    for q in all_q:
        lines.append(
            f"{q:7s} | A8:{q_a8.get(q,0.0):+7.0f} | F1_C5D:{q_f1.get(q,0.0):+7.0f} | "
            f"F2_DRP:{q_f2.get(q,0.0):+7.0f} | F3_B60:{q_f3.get(q,0.0):+7.0f} | F4_SFT:{q_f4.get(q,0.0):+7.0f}"
        )

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
