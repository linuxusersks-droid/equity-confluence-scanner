import base64
import hashlib
import json
import math
import os
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pyotp
import requests

IST = timezone(timedelta(hours=5, minutes=30))
COLS = ["ts", "open", "high", "low", "close", "volume"]

DAYS = int(os.getenv("DAYS", "300") or "300")
CACHE_DIR = os.getenv("CACHE_DIR", "bt_cache_5m") or "bt_cache_5m"
MAX_DAILY_TRADES = int(os.getenv("MAX_DAILY_TRADES", "3") or "3")
CAPITAL = float(os.getenv("CAPITAL", "25000") or "25000")
RISK_RS = float(os.getenv("RISK_RS", "250") or "250")
MIS_LEVERAGE = float(os.getenv("MIS_LEVERAGE", "5.0") or "5.0")
SEND_TG = os.getenv("SEND_TG", "1").strip() == "1"

BACKTEST_SYMBOLS = [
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


class RateLimiter:
    def __init__(self, max_per_sec=4, max_per_min=46):
        self.max_per_sec = max_per_sec
        self.max_per_min = max_per_min
        self.lock = threading.Lock()
        self.sec_q = deque()
        self.min_q = deque()

    def wait(self):
        while True:
            with self.lock:
                now = time.monotonic()
                while self.sec_q and now - self.sec_q[0] >= 1.05:
                    self.sec_q.popleft()
                while self.min_q and now - self.min_q[0] >= 61.5:
                    self.min_q.popleft()
                if len(self.sec_q) < self.max_per_sec and len(self.min_q) < self.max_per_min:
                    self.sec_q.append(now)
                    self.min_q.append(now)
                    return
                wait_s = 0.1
                if len(self.sec_q) >= self.max_per_sec:
                    wait_s = max(wait_s, 1.05 - (now - self.sec_q[0]))
                if len(self.min_q) >= self.max_per_min:
                    wait_s = max(wait_s, 61.5 - (now - self.min_q[0]))
            time.sleep(min(wait_s, 2.0))


LIMITER = RateLimiter(max_per_sec=4, max_per_min=46)


def send_telegram(msg):
    if not SEND_TG:
        return
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
            timeout=15,
        )
        if r.status_code != 200:
            print(f"Telegram HTTP {r.status_code}: {r.text}")
    except Exception as e:
        print(f"Telegram error: {e}")


def _safe_json(resp, step_name):
    try:
        return resp.json()
    except Exception:
        raise RuntimeError(f"{step_name} non-JSON HTTP {resp.status_code}: {resp.text[:200]}")


def get_fyers_token():
    app_id = os.environ["FYERS_APP_ID"].strip()
    secret_key = os.environ["FYERS_SECRET_KEY"].strip()
    fy_id = os.environ["FYERS_ID"].strip()
    pin = os.environ["FYERS_PIN"].strip()
    totp_key = os.environ["FYERS_TOTP_KEY"].strip()

    s = requests.Session()
    b64 = lambda x: base64.b64encode(x.encode()).decode()

    r1 = _safe_json(
        s.post("https://api-t2.fyers.in/vagator/v2/send_login_otp_v2", json={"fy_id": b64(fy_id), "app_id": "2"}, timeout=20),
        "Fyers OTP init",
    )
    req_key = r1.get("request_key")
    if not req_key:
        raise RuntimeError(f"Fyers OTP init failed: {r1}")

    if int(time.time()) % 30 >= 28:
        time.sleep(3)

    r2 = _safe_json(
        s.post("https://api-t2.fyers.in/vagator/v2/verify_otp", json={"request_key": req_key, "otp": pyotp.TOTP(totp_key).now()}, timeout=20),
        "Fyers TOTP verify",
    )
    req_key = r2.get("request_key")
    if not req_key:
        raise RuntimeError(f"Fyers TOTP verify failed: {r2}")

    r3 = _safe_json(
        s.post("https://api-t2.fyers.in/vagator/v2/verify_pin_v2", json={"request_key": req_key, "identity_type": "pin", "identifier": b64(pin)}, timeout=20),
        "Fyers PIN verify",
    )
    bearer = (r3.get("data") or {}).get("access_token")
    if not bearer:
        raise RuntimeError(f"Fyers PIN verify failed: {r3}")

    app_prefix = app_id.split("-")[0]
    app_type = app_id.split("-")[1] if "-" in app_id else "100"
    redirs = [os.getenv("FYERS_REDIRECT_URI").strip()] if os.getenv("FYERS_REDIRECT_URI") else []
    redirs += [
        "https://trade.fyers.in/api-login/redirect-uri/index.html",
        "https://www.google.com", "https://www.google.com/",
        "https://127.0.0.1:5000", "https://127.0.0.1", "https://fyers.in",
    ]
    auth_code, last_err = None, None
    for redir in redirs:
        try:
            r4 = _safe_json(
                s.post(
                    "https://api-t1.fyers.in/api/v3/token",
                    headers={"Authorization": f"Bearer {bearer}"},
                    json={
                        "fyers_id": fy_id, "app_id": app_prefix, "redirect_uri": redir, "appType": app_type,
                        "code_challenge": "", "state": "None", "scope": "", "nonce": "",
                        "response_type": "code", "create_cookie": True,
                    },
                    allow_redirects=False, timeout=20,
                ),
                f"Fyers token ({redir})",
            )
            qs = parse_qs(urlparse(r4.get("Url") or "").query)
            if "auth_code" in qs:
                auth_code = qs["auth_code"][0]
                break
            last_err = r4
        except Exception as e:
            last_err = str(e)
    if not auth_code:
        raise RuntimeError(f"Fyers auth_code failed: {last_err}")

    app_hash = hashlib.sha256(f"{app_id}:{secret_key}".encode()).hexdigest()
    r5 = _safe_json(
        s.post("https://api-t1.fyers.in/api/v3/validate-authcode", json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code}, timeout=20),
        "Fyers validate-authcode",
    )
    token = r5.get("access_token")
    if not token:
        raise RuntimeError(f"Fyers token exchange failed: {r5}")
    return token


def fetch_chunked_5m(fyers, fy_sym, end_dt, total_days=DAYS):
    all_candles = []
    cur_end = end_dt
    start_limit = end_dt - timedelta(days=total_days)
    while cur_end > start_limit:
        cur_start = max(start_limit, cur_end - timedelta(days=90))
        req = {
            "symbol": fy_sym, "resolution": "5", "date_format": "0",
            "range_from": str(int(cur_start.timestamp())),
            "range_to": str(int(cur_end.timestamp())), "cont_flag": "1",
        }
        for attempt in range(3):
            LIMITER.wait()
            try:
                resp = fyers.history(data=req)
                if isinstance(resp, dict) and resp.get("s") == "ok":
                    all_candles.extend(resp.get("candles") or [])
                    break
                if isinstance(resp, dict) and resp.get("s") == "no_data":
                    break
            except Exception:
                pass
            time.sleep(1.0 * (attempt + 1))
        cur_end = cur_start - timedelta(minutes=5)
    if not all_candles:
        return None
    return pd.DataFrame(all_candles, columns=COLS).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def load_or_download(fyers, sym, fy_sym, end_dt):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f"{sym.replace('&', '_AND_').replace('/', '_')}.csv.gz")
    if os.path.exists(path):
        try:
            df = pd.read_csv(path)
            if len(df) > 200:
                return df
        except Exception:
            pass
    if fyers is None:
        return None
    df = fetch_chunked_5m(fyers, fy_sym, end_dt, total_days=DAYS)
    if df is not None and not df.empty:
        df.to_csv(path, index=False, compression="gzip")
    return df


# ---------------- 100% Causal Feature Engineering ----------------
def prepare_stock_df(raw_df):
    if raw_df is None or raw_df.empty:
        return None
    df = raw_df[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["ym"] = t.dt.strftime("%Y-%m")
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    if df.empty:
        return None

    df["vol_ma20"] = df["volume"].shift(1).rolling(20, min_periods=10).mean()

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    v = df["volume"].astype(float)
    df["cumvol"] = v.groupby(df["date"]).cumsum()
    df["vwap"] = (tp * v).groupby(df["date"]).cumsum() / df["cumvol"].replace(0, np.nan)

    daily = df.groupby("date").agg(
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
        d_vol=("volume", "sum"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)
    daily["pdl"] = daily["d_low"].shift(1)
    daily["pdh"] = daily["d_high"].shift(1)
    daily["low3"] = daily["d_low"].shift(1).rolling(3, min_periods=3).min()
    daily["prev_rng"] = (daily["d_high"] - daily["d_low"]).shift(1)

    tr1 = daily["d_high"] - daily["d_low"]
    tr2 = (daily["d_high"] - daily["prev_close"]).abs()
    tr3 = (daily["d_low"] - daily["prev_close"]).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
    daily["atr14"] = tr.shift(1).rolling(14, min_periods=7).mean()
    daily["coiled_ratio"] = daily["prev_rng"] / daily["atr14"].replace(0, np.nan)
    daily["avg14_dvol"] = daily["d_vol"].shift(1).rolling(14, min_periods=5).mean()

    v5 = df[df["smin"] == 555].groupby("date")["volume"].sum()
    daily["avg14_v5"] = v5.shift(1).rolling(14, min_periods=5).mean()

    return df.merge(
        daily[["prev_close", "pdl", "pdh", "low3", "atr14", "coiled_ratio", "avg14_dvol", "avg14_v5"]],
        left_on="date", right_index=True, how="left",
    )


def build_nifty_lookup(ndf):
    lookup = {}
    if ndf is None or ndf.empty:
        return lookup
    for dt, grp in ndf.groupby("date"):
        pc = grp["prev_close"].iloc[0]
        if pd.isna(pc) or float(pc) <= 0:
            continue
        pc = float(pc)
        for sm, cl in zip(grp["smin"].to_numpy(), grp["close"].to_numpy()):
            lookup[(dt, int(sm))] = (float(cl) - pc) / pc * 100.0
    return lookup


# ---------------- Intrabar Exit Simulator (Conservative: SL Before Target) ----------------
def simulate_short_exit(entry, sl, exit_mode, highs, lows, closes, vwaps, smins, start_idx, exit_smin=915):
    risk = sl - entry
    if risk <= 0:
        return None

    cur_sl = sl
    target = (entry - 2.0 * risk) if exit_mode == "2.0R" else None
    trail_armed = False
    exit_price = None
    exit_reason = "EOD"

    for j in range(start_idx, len(closes)):
        sm = int(smins[j])
        hi, lo, cl, vw = float(highs[j]), float(lows[j]), float(closes[j]), float(vwaps[j])

        if hi >= cur_sl:
            exit_price, exit_reason = cur_sl, "SL"
            break

        if target is not None and lo <= target:
            exit_price, exit_reason = target, "TGT"
            break

        if exit_mode == "TRL_VWAP":
            if (entry - cl) >= 1.5 * risk:
                trail_armed = True
            if trail_armed and (not np.isnan(vw)) and vw > 0:
                new_sl = min(cur_sl, vw * 1.0015)
                if new_sl > cl:
                    cur_sl = new_sl

        if sm >= exit_smin:
            exit_price, exit_reason = cl, "EOD"
            break

    if exit_price is None:
        exit_price = float(closes[-1])

    gross_pts = entry - exit_price
    return dict(
        exit_price=exit_price,
        exit_reason=exit_reason,
        gross_r=gross_pts / risk,
        risk_pct=(risk / entry) * 100.0,
    )


# ---------------- Signal Generator: SBC_PDL, SBC_3DL, SBC_COILED, ORB5_PRO ----------------
def scan_symbol_triggers(sym, df, nifty_lookup):
    triggers = []
    if df is None or df.empty:
        return triggers

    for dt, grp in df.groupby("date"):
        grp = grp.reset_index(drop=True)
        if len(grp) < 15:
            continue

        pc = grp["prev_close"].iloc[0]
        pdl = grp["pdl"].iloc[0]
        low3 = grp["low3"].iloc[0]
        atr14 = grp["atr14"].iloc[0]
        coiled = grp["coiled_ratio"].iloc[0]
        avg_dvol = grp["avg14_dvol"].iloc[0]
        avg_v5 = grp["avg14_v5"].iloc[0]

        if pd.isna(pc) or pd.isna(pdl) or pd.isna(atr14) or float(pc) <= 100.0 or float(atr14) <= 0:
            continue

        pc = float(pc)
        pdl = float(pdl)
        low3 = float(low3) if pd.notna(low3) else 0.0
        atr14 = float(atr14)
        coiled = float(coiled) if pd.notna(coiled) else 9.99
        avg_dvol = float(avg_dvol) if pd.notna(avg_dvol) else 0.0
        avg_v5 = float(avg_v5) if pd.notna(avg_v5) else 0.0
        ym = str(grp["ym"].iloc[0])

        o = grp["open"].to_numpy(dtype=float)
        h = grp["high"].to_numpy(dtype=float)
        l = grp["low"].to_numpy(dtype=float)
        c = grp["close"].to_numpy(dtype=float)
        v = grp["volume"].to_numpy(dtype=float)
        vma = grp["vol_ma20"].to_numpy(dtype=float)
        vw = grp["vwap"].to_numpy(dtype=float)
        cv = grp["cumvol"].to_numpy(dtype=float)
        smin = grp["smin"].to_numpy(dtype=int)

        day_open = o[0]
        run_high = h[0]

        # A. ORB5_PRO SHORT (Baseline + Zarattini ATR-Capped SL Variants)
        if smin[0] == 555 and avg_v5 > 0:
            nf0 = nifty_lookup.get((dt, 555))
            if nf0 is not None and nf0 < 0.20:
                rvol5 = v[0] / avg_v5
                or_rng = h[0] - l[0]
                if rvol5 >= 2.0 and c[0] < o[0] and or_rng > 0 and ((o[0] - c[0]) / or_rng) >= 0.45:
                    entry = l[0]
                    trig_idx = None
                    for k in range(1, len(grp) - 1):
                        if smin[k] > 625:  # 10:30 AM cutoff
                            break
                        if l[k] <= entry:
                            trig_idx = k
                            break
                    if trig_idx is not None:
                        sl_opts = {
                            "OR_HI": h[0],
                            "ATR45_CAP": min(h[0], entry + 0.45 * atr14),
                            "ATR60_CAP": min(h[0], entry + 0.60 * atr14),
                            "ATR75_CAP": min(h[0], entry + 0.75 * atr14),
                        }
                        for sl_name, sl_val in sl_opts.items():
                            sl_pct = (sl_val - entry) / entry * 100.0
                            if 0.40 <= sl_pct <= 3.50:
                                triggers.append(dict(
                                    strat="ORB5_PRO", sl_mode=sl_name, date=dt, ym=ym,
                                    smin=int(smin[trig_idx]), sym=sym, score=rvol5,
                                    entry=entry, sl=sl_val,
                                    h=h, l=l, c=c, vw=vw, smins=smin, next_idx=trig_idx,
                                ))

        # B. SBC_PDL, SBC_3DL, SBC_COILED (09:30 - 13:30 IST Breakdown Cascade)
        taken_pdl = False
        taken_3dl = False
        for i in range(1, len(grp) - 2):
            sm = int(smin[i])
            if h[i] > run_high:
                run_high = h[i]
            if sm < 570 or sm > 810:
                continue

            nf = nifty_lookup.get((dt, sm))
            if nf is None or nf >= 0.20:
                continue

            bar_rng = h[i] - l[i]
            if bar_rng <= 0 or np.isnan(vw[i]) or vw[i] <= 0:
                continue

            if c[i] >= o[i] or ((o[i] - c[i]) / bar_rng) < 0.45:
                continue
            if c[i] >= vw[i] or c[i] >= day_open:
                continue

            vol_ratio = (v[i] / vma[i]) if (not np.isnan(vma[i]) and vma[i] > 0) else 0.0
            elapsed = max(min((sm + 5 - 555) / 375.0, 1.0), 0.04)
            rvol_day = (cv[i] / avg_dvol / elapsed) if avg_dvol > 0 else 0.0
            if vol_ratio < 1.5 and rvol_day < 1.6:
                continue

            entry = c[i]
            drop_from_hi = run_high - entry
            drop_from_pc = pc - entry
            struct_sl = max(h[i], vw[i]) * 1.0015
            sl_map = {
                "STRUCT": struct_sl,
                "ATR45": entry + 0.45 * atr14,
                "ATR65": min(struct_sl, entry + 0.65 * atr14),
            }
            score = max(rvol_day, vol_ratio)

            # 1. PDL Breakdown Cascade (+ Coiled-Spring subset) — Unspent ATR Fuel <= 75%
            if (
                (not taken_pdl)
                and drop_from_hi <= 0.75 * atr14 and drop_from_pc <= 0.90 * atr14
                and day_open > pdl * 1.001 and c[i] < pdl and c[i - 1] >= pdl
            ):
                taken_pdl = True
                for sl_name, sl_val in sl_map.items():
                    sl_pct = (sl_val - entry) / entry * 100.0
                    if 0.65 <= sl_pct <= 2.20:
                        triggers.append(dict(
                            strat="SBC_PDL", sl_mode=sl_name, date=dt, ym=ym,
                            smin=sm, sym=sym, score=score, entry=entry, sl=sl_val,
                            h=h, l=l, c=c, vw=vw, smins=smin, next_idx=i + 1,
                        ))
                        if coiled <= 0.85:
                            triggers.append(dict(
                                strat="SBC_COILED", sl_mode=sl_name, date=dt, ym=ym,
                                smin=sm, sym=sym, score=score, entry=entry, sl=sl_val,
                                h=h, l=l, c=c, vw=vw, smins=smin, next_idx=i + 1,
                            ))

            # 2. 3-Day Swing Low Breakdown Cascade — Unspent ATR Fuel <= 90%
            if (
                (not taken_3dl) and low3 > 0
                and drop_from_hi <= 0.90 * atr14 and drop_from_pc <= 1.05 * atr14
                and day_open > low3 * 1.001 and c[i] < low3 and c[i - 1] >= low3
            ):
                taken_3dl = True
                for sl_name, sl_val in sl_map.items():
                    sl_pct = (sl_val - entry) / entry * 100.0
                    if 0.65 <= sl_pct <= 2.20:
                        triggers.append(dict(
                            strat="SBC_3DL", sl_mode=sl_name, date=dt, ym=ym,
                            smin=sm, sym=sym, score=score, entry=entry, sl=sl_val,
                            h=h, l=l, c=c, vw=vw, smins=smin, next_idx=i + 1,
                        ))

    return triggers


# ---------------- Realistic NSE MIS Evaluator (0.03% Brokerage + OOS Split) ----------------
def evaluate_variant(triggers, strat, sl_mode, exit_mode, max_daily=MAX_DAILY_TRADES):
    filtered = [t for t in triggers if t["strat"] == strat and t["sl_mode"] == sl_mode]
    if not filtered:
        return None

    by_day = {}
    for t in filtered:
        by_day.setdefault(t["date"], []).append(t)

    selected = []
    for dt in sorted(by_day.keys()):
        if strat == "ORB5_PRO":
            day_list = sorted(by_day[dt], key=lambda x: (-x["score"], x["smin"]))
        else:
            day_list = sorted(by_day[dt], key=lambda x: (x["smin"], -x["score"]))
        selected.extend(day_list[:max_daily])

    rows = []
    for t in selected:
        risk = t["sl"] - t["entry"]
        sim = simulate_short_exit(
            t["entry"], t["sl"], exit_mode, t["h"], t["l"], t["c"], t["vw"], t["smins"], t["next_idx"]
        )
        if sim is None:
            continue

        max_qty = max(1, int((CAPITAL * MIS_LEVERAGE) / t["entry"]))
        qty = min(max_qty, max(1, int(RISK_RS / risk)))
        trade_val = t["entry"] * qty
        eff_risk_rs = risk * qty
        gross_rs = (t["entry"] - sim["exit_price"]) * qty

        # Exact Fyers / Groww NSE Equity MIS Cost Model
        brok_rs = 2.0 * min(20.0, 0.0003 * trade_val)
        tax_rs = trade_val * 0.00035  # STT 0.025% sell + NSE/SEBI/GST/Stamp
        slip05_rs = trade_val * 0.0005
        slip15_rs = trade_val * 0.0015

        net05_rs = gross_rs - brok_rs - tax_rs - slip05_rs
        net15_rs = gross_rs - brok_rs - tax_rs - slip15_rs

        net05_r = net05_rs / eff_risk_rs if eff_risk_rs > 0 else 0.0
        net15_r = net15_rs / eff_risk_rs if eff_risk_rs > 0 else 0.0

        rows.append(dict(
            date=t["date"], ym=t["ym"], sym=t["sym"],
            net05_r=net05_r, net15_r=net15_r,
            net05_rs=net05_rs, net15_rs=net15_rs,
            margin_rs=trade_val / MIS_LEVERAGE,
            sl_pct=sim["risk_pct"],
            win05=1 if net05_rs > 0 else 0,
        ))

    if len(rows) < 30:
        return None

    rdf = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    n = len(rdf)
    wr05 = rdf["win05"].mean() * 100.0

    def _stats(arr):
        tot = float(arr.sum())
        gp = float(arr[arr > 0].sum())
        gl = float(-arr[arr < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(arr)
        peak = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
        return tot, pf, float(np.max(peak - eq))

    _, pf05, _ = _stats(rdf["net05_r"].to_numpy())
    _, pf15, _ = _stats(rdf["net15_r"].to_numpy())
    rs05, _, dd05_rs = _stats(rdf["net05_rs"].to_numpy())
    rs15, _, _ = _stats(rdf["net15_rs"].to_numpy())

    split = int(n * 0.60)
    is_r15, _, _ = _stats(rdf["net15_r"].to_numpy()[:split])
    oos_r15, oos_pf15, _ = _stats(rdf["net15_r"].to_numpy()[split:])
    _, oos_pf05, _ = _stats(rdf["net05_r"].to_numpy()[split:])

    monthly = rdf.groupby("ym")["net05_rs"].sum()
    green_m, tot_m = int((monthly > 0).sum()), int(len(monthly))

    oos_ok = (oos_r15 > 0 and oos_pf15 >= 1.05 and is_r15 > 0)
    if n >= 50 and wr05 >= 55.0 and rs15 > 0 and pf15 >= 1.20 and green_m >= math.ceil(tot_m * 0.70) and oos_ok:
        status = "PASS-PRO"
    elif n >= 50 and rs15 > 0 and pf15 >= 1.15 and green_m >= math.ceil(tot_m * 0.70) and oos_ok:
        status = "PASS"
    else:
        status = "FAIL"

    return dict(
        label=f"{strat} | {sl_mode} | {exit_mode}",
        status=status,
        trades=n,
        wr=round(wr05, 1),
        med_sl=round(float(rdf["sl_pct"].median()), 2),
        pf05=round(pf05, 2),
        pf15=round(pf15, 2),
        oos05=round(oos_pf05, 2),
        oos15=round(oos_pf15, 2),
        green=f"{green_m}/{tot_m}",
        rs05=int(round(rs05)),
        rs15=int(round(rs15)),
        dd05=int(round(dd05_rs)),
        mrg=int(round(float(rdf["margin_rs"].median()))),
        rdf=rdf,
    )


def main():
    from fyers_apiv3 import fyersModel

    now = datetime.now(IST)
    fyers = None
    need_dl = not os.path.exists(os.path.join(CACHE_DIR, "NIFTY50.csv.gz"))
    if not need_dl:
        for s in BACKTEST_SYMBOLS:
            if not os.path.exists(os.path.join(CACHE_DIR, f"{s.replace('&', '_AND_')}.csv.gz")):
                need_dl = True
                break

    if need_dl:
        app_id = os.environ["FYERS_APP_ID"].strip()
        token = get_fyers_token()
        fyers = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
        print(f"Cache incomplete — downloading missing symbols ({DAYS}d)...")
    else:
        print(f"INSTANT MODE: All 61 symbols loaded from {CACHE_DIR}/ (0 API calls)!")

    nraw = load_or_download(fyers, "NIFTY50", "NSE:NIFTY50-INDEX", now)
    ndf = prepare_stock_df(nraw)
    if ndf is None:
        raise RuntimeError("Nifty 50 5m data unavailable.")
    nifty_lookup = build_nifty_lookup(ndf)

    all_triggers = []
    loaded = 0
    for sym in BACKTEST_SYMBOLS:
        raw = load_or_download(fyers, sym, f"NSE:{sym}-EQ", now)
        df = prepare_stock_df(raw)
        if df is not None:
            loaded += 1
            all_triggers.extend(scan_symbol_triggers(sym, df, nifty_lookup))

    print(f"Loaded {loaded}/60 stocks | Total raw triggers: {len(all_triggers)}")

    results = []
    configs = [
        ("ORB5_PRO",   ["OR_HI", "ATR45_CAP", "ATR60_CAP", "ATR75_CAP"], ["EOD", "TRL_VWAP"]),
        ("SBC_PDL",    ["STRUCT", "ATR45", "ATR65"], ["EOD", "TRL_VWAP", "2.0R"]),
        ("SBC_3DL",    ["STRUCT", "ATR45", "ATR65"], ["EOD", "TRL_VWAP", "2.0R"]),
        ("SBC_COILED", ["STRUCT", "ATR45", "ATR65"], ["EOD", "TRL_VWAP", "2.0R"]),
    ]
    for strat, sls, exits in configs:
        for slm in sls:
            for exm in exits:
                res = evaluate_variant(all_triggers, strat, slm, exm)
                if res is not None:
                    results.append(res)

    results.sort(key=lambda x: (0 if x["status"] == "PASS-PRO" else (1 if x["status"] == "PASS" else 2), -x["rs15"], -x["pf15"]))

    hdr = f"{'VARIANT':<31} | {'STATUS':<8} | {'TRD':>3} | {'WIN%':>5} | {'SL%':>4} | {'PF05':>4} | {'PF15':>4} | {'OOS15':>5} | {'GRN':>5} | {'₹25k(05)':>8} | {'₹25k(15)':>8} | {'DD(₹)':>5} | {'MRG':>5}"
    print("\n" + "=" * len(hdr))
    print(hdr)
    print("-" * len(hdr))
    for r in results:
        print(
            f"{r['label']:<31} | {r['status']:<8} | {r['trades']:>3} | {r['wr']:>4.1f}% | {r['med_sl']:>4.2f} | "
            f"{r['pf05']:>4.2f} | {r['pf15']:>4.2f} | {r['oos15']:>5.2f} | {r['green']:>5} | "
            f"{r['rs05']:>+8d} | {r['rs15']:>+8d} | {r['dd05']:>5d} | {r['mrg']:>5d}"
        )
    print("=" * len(hdr))

    best_orb = next((r for r in results if r["label"].startswith("ORB5_PRO")), None)
    best_sbc = next((r for r in results if r["label"].startswith("SBC_") and r["status"].startswith("PASS")), None)
    combo_msg = ""
    if best_orb and best_sbc:
        comb = pd.concat([best_orb["rdf"], best_sbc["rdf"]], ignore_index=True).sort_values("date")
        c_rs05 = int(round(comb["net05_rs"].sum()))
        c_rs15 = int(round(comb["net15_rs"].sum()))
        eq = np.cumsum(comb["net05_rs"].to_numpy())
        c_dd = int(round(float(np.max(np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:] - eq))))
        cm = comb.groupby("ym")["net05_rs"].sum()
        c_grn = f"{int((cm > 0).sum())}/{len(cm)}"
        combo_msg = (
            f"\nPORTFOLIO COMBO ({best_orb['label']} + {best_sbc['label']}):\n"
            f"  Trades: {len(comb)} | Green: {c_grn} | ₹25k Net(0.05%): ₹{c_rs05:+d} | Stress(0.15%): ₹{c_rs15:+d} | Combined DD: ₹{c_dd}"
        )
        print(combo_msg)

    out_rows = [{k: v for k, v in r.items() if k != "rdf"} for r in results]
    pd.DataFrame(out_rows).to_csv("sbc_backtest_summary.csv", index=False)
    print("\nSaved summary to sbc_backtest_summary.csv")

    passed = [r for r in results if r["status"].startswith("PASS")]
    top_show = passed[:6] if passed else results[:5]
    tg_lines = [
        f"🔥 <b>SBC + ORB-ATR BACKTEST ({loaded}/60 Stocks, Real 0.03% Brok)</b>",
        f"Passed: <b>{len(passed)}</b> variants (PASS-PRO = Win ≥ 55%, PF15 ≥ 1.20, OOS15 ≥ 1.05)",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for r in top_show:
        icon = "✅" if r["status"].startswith("PASS") else "❌"
        tg_lines.append(
            f"{icon} <b>{r['label']}</b> [{r['status']}]\n"
            f"   Win: <b>{r['wr']}%</b> ({r['trades']} trd, SL {r['med_sl']}%) | PF15: <b>{r['pf15']}</b> | OOS15: <b>{r['oos15']}</b> | Grn: {r['green']}\n"
            f"   ₹25k Base: <b>₹{r['rs05']:+d}</b> | Stress: <b>₹{r['rs15']:+d}</b> (DD ₹{r['dd05']})"
        )
    if combo_msg:
        tg_lines.append("━━━━━━━━━━━━━━━━━━━━")
        tg_lines.append(f"💎 <b>{combo_msg.strip()}</b>")
    send_telegram("\n".join(tg_lines))


if __name__ == "__main__":
    main()
