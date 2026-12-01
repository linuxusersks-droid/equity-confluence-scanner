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


def get_fyers_token(today_str=""):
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
        "https://www.google.com",
        "https://www.google.com/",
        "https://127.0.0.1:5000",
        "https://127.0.0.1",
        "https://fyers.in",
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


# ---------------- Causal Feature Preparation ----------------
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

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    v = df["volume"].astype(float)
    df["cumvol"] = v.groupby(df["date"]).cumsum()
    df["vwap"] = (tp * v).groupby(df["date"]).cumsum() / df["cumvol"].replace(0, np.nan)

    daily = df.groupby("date").agg(
        d_open=("open", "first"),
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
        d_vol=("volume", "sum"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)
    daily["avg14_dvol"] = daily["d_vol"].shift(1).rolling(14, min_periods=5).mean()

    lh_open = df[df["smin"] >= 870].groupby("date")["open"].first()
    daily["prev_lh_ret"] = ((daily["d_close"] - lh_open) / lh_open * 100.0).shift(1)

    for cp_smin, col_name in [(555, "avg14_v5"), (565, "avg14_v15"), (580, "avg14_v30"), (610, "avg14_v60"), (820, "avg14_v1345")]:
        cp_vol = df[df["smin"] <= cp_smin].groupby("date")["volume"].sum()
        daily[col_name] = cp_vol.shift(1).rolling(14, min_periods=5).mean()

    return df.merge(
        daily[["prev_close", "avg14_dvol", "prev_lh_ret", "avg14_v5", "avg14_v15", "avg14_v30", "avg14_v60", "avg14_v1345"]],
        left_on="date", right_index=True, how="left",
    )


def build_nifty_lookup(ndf):
    lookup = {}
    if ndf is None or ndf.empty:
        return lookup
    for dt, grp in ndf.groupby("date"):
        pc = grp["prev_close"].iloc[0]
        if pd.isna(pc) or pc <= 0:
            continue
        pc = float(pc)
        d_open = float(grp["open"].iloc[0])
        for sm, cl, vw in zip(grp["smin"].to_numpy(), grp["close"].to_numpy(), grp["vwap"].to_numpy()):
            chg = (float(cl) - pc) / pc * 100.0
            lookup[(dt, int(sm))] = dict(chg=chg, above_open=(float(cl) >= d_open), above_vwap=(float(cl) >= float(vw)))
    return lookup


# ---------------- Intrabar Exit Simulator (SL Checked Before Target) ----------------
def simulate_exit(side, entry, sl, target, highs, lows, closes, smins, start_idx, exit_smin=915):
    risk = abs(entry - sl)
    if risk <= 0:
        return None
    exit_price = None
    exit_reason = "EOD"

    for j in range(start_idx, len(closes)):
        sm = int(smins[j])
        hi, lo, cl = float(highs[j]), float(lows[j]), float(closes[j])

        if side == "LONG":
            if lo <= sl:
                exit_price, exit_reason = sl, "SL"
                break
            if target is not None and hi >= target:
                exit_price, exit_reason = target, "TGT"
                break
        else:
            if hi >= sl:
                exit_price, exit_reason = sl, "SL"
                break
            if target is not None and lo <= target:
                exit_price, exit_reason = target, "TGT"
                break

        if sm >= exit_smin:
            exit_price, exit_reason = cl, "EOD"
            break

    if exit_price is None:
        exit_price = float(closes[-1])

    gross_pts = (exit_price - entry) if side == "LONG" else (entry - exit_price)
    return dict(
        exit_price=exit_price,
        exit_reason=exit_reason,
        gross_r=gross_pts / risk,
        risk_pct=(risk / entry) * 100.0,
    )


# ---------------- Custom Strategy Signal Generators ----------------
def scan_symbol_strategies(sym, df, nifty_lookup):
    triggers = []
    if df is None or df.empty:
        return triggers

    for dt, grp in df.groupby("date"):
        grp = grp.reset_index(drop=True)
        if len(grp) < 20:
            continue
        pc = grp["prev_close"].iloc[0]
        if pd.isna(pc) or float(pc) <= 100.0:
            continue
        pc = float(pc)
        ym = str(grp["ym"].iloc[0])
        prev_lh = float(grp["prev_lh_ret"].iloc[0]) if pd.notna(grp["prev_lh_ret"].iloc[0]) else 0.0

        o = grp["open"].to_numpy(dtype=float)
        h = grp["high"].to_numpy(dtype=float)
        l = grp["low"].to_numpy(dtype=float)
        c = grp["close"].to_numpy(dtype=float)
        v = grp["volume"].to_numpy(dtype=float)
        vw = grp["vwap"].to_numpy(dtype=float)
        cv = grp["cumvol"].to_numpy(dtype=float)
        smin = grp["smin"].to_numpy(dtype=int)

        idx_by_smin = {int(sm): i for i, sm in enumerate(smin)}
        day_open = o[0]

        # 1. INS_DRIFT (09:45 & 10:15 IST Relative Strength + RVOL Institutional Drift)
        for cp_name, cp_sm, avg_col in [("DRIFT_0945", 580, "avg14_v30"), ("DRIFT_1015", 610, "avg14_v60")]:
            i = idx_by_smin.get(cp_sm)
            if i is None or i < 3 or i >= len(grp) - 2:
                continue
            avg_v = grp[avg_col].iloc[0]
            nf = nifty_lookup.get((dt, cp_sm))
            if pd.isna(avg_v) or float(avg_v) <= 0 or nf is None or np.isnan(vw[i]) or vw[i] <= 0:
                continue

            rvol = cv[i] / float(avg_v)
            if rvol < 1.6:
                continue

            stk_chg = (c[i] - pc) / pc * 100.0
            rel_alpha = stk_chg - nf["chg"]
            d_hi = float(np.max(h[:i + 1]))
            d_lo = float(np.min(l[:i + 1]))
            d_rng = d_hi - d_lo
            if d_rng <= 0:
                continue
            pos_in_rng = (c[i] - d_lo) / d_rng

            if (
                nf["chg"] > 0.10 and 1.0 <= stk_chg <= 4.5 and rel_alpha >= 0.8
                and c[i] > vw[i] and c[i] > day_open and pos_in_rng >= 0.72
            ):
                entry = c[i]
                sl = min(d_lo, vw[i] * 0.996)
                sl_pct = (entry - sl) / entry * 100.0
                if 0.80 <= sl_pct <= 2.60:
                    triggers.append(dict(
                        strat=cp_name, side="LONG", date=dt, ym=ym, smin=cp_sm, sym=sym,
                        score=rvol * rel_alpha, entry=entry, sl=sl,
                        lh_align=(prev_lh > 0), h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                    ))
            elif (
                nf["chg"] < -0.10 and -4.5 <= stk_chg <= -1.0 and rel_alpha <= -0.8
                and c[i] < vw[i] and c[i] < day_open and pos_in_rng <= 0.28
            ):
                entry = c[i]
                sl = max(d_hi, vw[i] * 1.004)
                sl_pct = (sl - entry) / entry * 100.0
                if 0.80 <= sl_pct <= 2.60:
                    triggers.append(dict(
                        strat=cp_name, side="SHORT", date=dt, ym=ym, smin=cp_sm, sym=sym,
                        score=rvol * abs(rel_alpha), entry=entry, sl=sl,
                        lh_align=(prev_lh < 0), h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                    ))

        # 2. LHM_DRIFT (13:45 IST Closing & MIS Auto-Square-Off Drift)
        i_945 = idx_by_smin.get(580)
        i_1345 = idx_by_smin.get(820)
        if i_945 is not None and i_1345 is not None and i_1345 > i_945 + 10 and i_1345 < len(grp) - 3:
            avg_v = grp["avg14_v1345"].iloc[0]
            nf = nifty_lookup.get((dt, 820))
            if pd.notna(avg_v) and float(avg_v) > 0 and nf is not None and not np.isnan(vw[i_1345]):
                rvol = cv[i_1345] / float(avg_v)
                onfh_ret = (c[i_945] - pc) / pc * 100.0
                mid_ret = (c[i_1345] - c[i_945]) / c[i_945] * 100.0
                day_ret = (c[i_1345] - pc) / pc * 100.0
                d_hi = float(np.max(h[:i_1345 + 1]))
                d_lo = float(np.min(l[:i_1345 + 1]))
                d_rng = d_hi - d_lo
                pos_rng = (c[i_1345] - d_lo) / d_rng if d_rng > 0 else 0.5
                pct_above_vwap = float(np.mean(c[:i_1345 + 1] > vw[:i_1345 + 1]))
                pct_below_vwap = float(np.mean(c[:i_1345 + 1] < vw[:i_1345 + 1]))

                if rvol >= 1.3 and d_rng > 0:
                    if (
                        nf["chg"] > 0.0 and onfh_ret > 0.3 and mid_ret > 0.3 and 1.2 <= day_ret <= 6.0
                        and pct_above_vwap >= 0.75 and pos_rng >= 0.78 and c[i_1345] > vw[i_1345]
                    ):
                        entry = c[i_1345]
                        sl = min(vw[i_1345] * 0.997, entry * 0.990)
                        if 0.60 <= (entry - sl) / entry * 100.0 <= 2.20:
                            triggers.append(dict(
                                strat="LHM_DRIFT", side="LONG", date=dt, ym=ym, smin=820, sym=sym,
                                score=rvol * abs(day_ret), entry=entry, sl=sl,
                                lh_align=(prev_lh > 0), h=h, l=l, c=c, smins=smin, next_idx=i_1345 + 1,
                            ))
                    elif (
                        nf["chg"] < 0.0 and onfh_ret < -0.3 and mid_ret < -0.3 and -6.0 <= day_ret <= -1.2
                        and pct_below_vwap >= 0.75 and pos_rng <= 0.22 and c[i_1345] < vw[i_1345]
                    ):
                        entry = c[i_1345]
                        sl = max(vw[i_1345] * 1.003, entry * 1.010)
                        if 0.60 <= (sl - entry) / entry * 100.0 <= 2.20:
                            triggers.append(dict(
                                strat="LHM_DRIFT", side="SHORT", date=dt, ym=ym, smin=820, sym=sym,
                                score=rvol * abs(day_ret), entry=entry, sl=sl,
                                lh_align=(prev_lh < 0), h=h, l=l, c=c, smins=smin, next_idx=i_1345 + 1,
                            ))

        # 3. ORB_PRO (5m & 15m ORB with Body >= 45% + 10:30 AM Cutoff)
        for orb_name, end_sm, avg_col in [("ORB5_PRO", 555, "avg14_v5"), ("ORB15_PRO", 565, "avg14_v15")]:
            i_end = idx_by_smin.get(end_sm)
            if i_end is None or i_end >= len(grp) - 3:
                continue
            avg_v = grp[avg_col].iloc[0]
            nf = nifty_lookup.get((dt, end_sm))
            if pd.isna(avg_v) or float(avg_v) <= 0 or nf is None:
                continue

            rvol = float(np.sum(v[:i_end + 1])) / float(avg_v)
            if rvol < 2.0:
                continue

            or_o, or_c = o[0], c[i_end]
            or_h, or_l = float(np.max(h[:i_end + 1])), float(np.min(l[:i_end + 1]))
            or_rng = or_h - or_l
            if or_rng <= 0 or abs(or_c - or_o) / or_rng < 0.45:
                continue

            if or_c > or_o and nf["chg"] > -0.2:
                side, entry, sl = "LONG", or_h, or_l
            elif or_c < or_o and nf["chg"] < 0.2:
                side, entry, sl = "SHORT", or_l, or_h
            else:
                continue

            sl_pct = abs(entry - sl) / entry * 100.0
            if not (0.40 <= sl_pct <= 3.50):
                continue

            trig_idx = None
            for k in range(i_end + 1, len(grp) - 1):
                if smin[k] > 625:  # 10:30 AM IST cutoff
                    break
                if side == "LONG" and h[k] >= entry:
                    trig_idx = k
                    break
                if side == "SHORT" and l[k] <= entry:
                    trig_idx = k
                    break
            if trig_idx is None:
                continue

            triggers.append(dict(
                strat=orb_name, side=side, date=dt, ym=ym, smin=int(smin[trig_idx]), sym=sym,
                score=rvol, entry=entry, sl=sl, lh_align=(prev_lh > 0 if side == "LONG" else prev_lh < 0),
                h=h, l=l, c=c, smins=smin, next_idx=trig_idx,
            ))

    return triggers


# ---------------- Evaluation with 60/40 In-Sample / Out-of-Sample Split ----------------
def evaluate_variant(triggers, strat, side_filter, target_mode, require_lh=False):
    filtered = [
        t for t in triggers
        if t["strat"] == strat
        and (side_filter == "BOTH" or t["side"] == side_filter)
        and (not require_lh or t["lh_align"])
    ]
    if not filtered:
        return None

    by_day = {}
    for t in filtered:
        by_day.setdefault(t["date"], []).append(t)

    selected = []
    for dt in sorted(by_day.keys()):
        day_list = sorted(by_day[dt], key=lambda x: (-x["score"], x["smin"]))
        selected.extend(day_list[:MAX_DAILY_TRADES])

    rows = []
    for t in selected:
        risk = abs(t["entry"] - t["sl"])
        tgt = None
        if isinstance(target_mode, (int, float)):
            tgt = (t["entry"] + target_mode * risk) if t["side"] == "LONG" else (t["entry"] - target_mode * risk)

        sim = simulate_exit(t["side"], t["entry"], t["sl"], tgt, t["h"], t["l"], t["c"], t["smins"], t["next_idx"])
        if sim is None:
            continue

        net_r_05 = sim["gross_r"] - (0.05 / sim["risk_pct"])
        net_r_15 = sim["gross_r"] - (0.15 / sim["risk_pct"])

        max_qty = max(1, int((CAPITAL * 5.0) / t["entry"]))
        qty = min(max_qty, max(1, int(RISK_RS / risk)))
        gross_rs = (sim["exit_price"] - t["entry"]) * qty if t["side"] == "LONG" else (t["entry"] - sim["exit_price"]) * qty
        net_rs = gross_rs - (t["entry"] * qty * 0.0005) - (40.0 + t["entry"] * qty * 0.00035)

        rows.append(dict(
            date=t["date"], ym=t["ym"], net_r_05=net_r_05, net_r_15=net_r_15,
            net_rs=net_rs, margin_rs=(t["entry"] * qty) / 5.0,
            win05=1 if net_r_05 > 0 else 0,
        ))

    if len(rows) < 25:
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

    tot05, pf05, _ = _stats(rdf["net_r_05"].to_numpy())
    tot15, pf15, _ = _stats(rdf["net_r_15"].to_numpy())

    split_idx = int(n * 0.60)
    is_r15, _, _ = _stats(rdf["net_r_15"].to_numpy()[:split_idx])
    oos_r15, oos_pf15, _ = _stats(rdf["net_r_15"].to_numpy()[split_idx:])

    monthly = rdf.groupby("ym")["net_r_05"].sum()
    green_m, tot_m = int((monthly > 0).sum()), int(len(monthly))

    rs_eq = np.cumsum(rdf["net_rs"].to_numpy())
    rs_peak = np.maximum.accumulate(np.insert(rs_eq, 0, 0.0))[1:]
    net_rs_tot = float(rs_eq[-1])
    dd_rs = float(np.max(rs_peak - rs_eq))
    med_margin = float(rdf["margin_rs"].median())

    oos_ok = (oos_r15 > 0 and oos_pf15 >= 1.05 and is_r15 > 0)
    if n >= 50 and wr05 >= 58.0 and tot15 > 0 and pf15 >= 1.20 and green_m >= math.ceil(tot_m * 0.70) and oos_ok:
        status = "PASS-HWR"
    elif n >= 50 and tot15 > 0 and pf15 >= 1.15 and green_m >= math.ceil(tot_m * 0.70) and oos_ok:
        status = "PASS"
    else:
        status = "FAIL"

    t_lbl = f"{target_mode}R" if isinstance(target_mode, (int, float)) else "EOD"
    lh_lbl = "+LH" if require_lh else ""
    return dict(
        label=f"{strat}{lh_lbl} | {side_filter} | {t_lbl}",
        status=status,
        trades=n,
        wr=round(wr05, 1),
        r05=round(tot05, 1),
        pf05=round(pf05, 2),
        r15=round(tot15, 1),
        pf15=round(pf15, 2),
        oos_pf=round(oos_pf15, 2),
        green=f"{green_m}/{tot_m}",
        net_rs=int(round(net_rs_tot)),
        dd_rs=int(round(dd_rs)),
        margin=int(round(med_margin)),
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
        token = get_fyers_token(str(now.date()))
        fyers = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
        print(f"Cache incomplete — downloading missing symbols ({DAYS}d) at 46 req/min...")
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
            all_triggers.extend(scan_symbol_strategies(sym, df, nifty_lookup))

    print(f"Loaded {loaded}/60 stocks | Total raw triggers: {len(all_triggers)}")

    results = []
    configs = [
        ("DRIFT_0945", ["BOTH", "LONG", "SHORT"], ["EOD", 1.0, 1.2], [False, True]),
        ("DRIFT_1015", ["BOTH", "LONG", "SHORT"], ["EOD", 1.0, 1.2], [False]),
        ("LHM_DRIFT",  ["BOTH", "LONG", "SHORT"], ["EOD", 0.8, 1.0], [False]),
        ("ORB5_PRO",   ["BOTH", "LONG", "SHORT"], ["EOD", 1.0, 1.2, 1.5], [False]),
        ("ORB15_PRO",  ["BOTH", "LONG", "SHORT"], ["EOD", 1.0, 1.2, 1.5], [False]),
    ]
    for strat, sides, tgts, lh_opts in configs:
        for sf in sides:
            for tm in tgts:
                for lh in lh_opts:
                    res = evaluate_variant(all_triggers, strat, sf, tm, require_lh=lh)
                    if res is not None:
                        results.append(res)

    results.sort(key=lambda x: (0 if x["status"] == "PASS-HWR" else (1 if x["status"] == "PASS" else 2), -x["pf15"], -x["wr"]))

    hdr = f"{'VARIANT':<30} | {'STATUS':<8} | {'TRD':>4} | {'WIN%':>5} | {'R(0.05)':>7} | {'PF05':>4} | {'R(0.15)':>7} | {'PF15':>4} | {'OOSPF':>5} | {'GRN':>5} | {'₹25k NET':>8} | {'DD(₹)':>6} | {'5xMRG':>6}"
    print("\n" + "=" * len(hdr))
    print(hdr)
    print("-" * len(hdr))
    for r in results[:35]:
        print(
            f"{r['label']:<30} | {r['status']:<8} | {r['trades']:>4} | {r['wr']:>4.1f}% | "
            f"{r['r05']:>+7.1f} | {r['pf05']:>4.2f} | {r['r15']:>+7.1f} | {r['pf15']:>4.2f} | "
            f"{r['oos_pf']:>5.2f} | {r['green']:>5} | {r['net_rs']:>+8d} | {r['dd_rs']:>6d} | {r['margin']:>6d}"
        )
    print("=" * len(hdr))

    out_csv = "quant_edge_backtest_summary.csv"
    pd.DataFrame(results).to_csv(out_csv, index=False)
    print(f"\nSaved all {len(results)} variants to {out_csv}")

    passed = [r for r in results if r["status"].startswith("PASS")]
    top_show = passed[:6] if passed else results[:5]
    tg_lines = [
        f"🧠 <b>QUANT EDGE BACKTEST ({loaded}/60 Stocks, OOS Verified)</b>",
        f"Passed: <b>{len(passed)}</b> (PASS-HWR = Win ≥ 58%, PF15 ≥ 1.20, OOS PF ≥ 1.05)",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for r in top_show:
        icon = "✅" if r["status"].startswith("PASS") else "❌"
        tg_lines.append(
            f"{icon} <b>{r['label']}</b> [{r['status']}]\n"
            f"   Win: <b>{r['wr']}%</b> ({r['trades']} trd) | PF15: <b>{r['pf15']}</b> | OOS: <b>{r['oos_pf']}</b> | Grn: {r['green']}\n"
            f"   ₹25k Net: <b>₹{r['net_rs']:+d}</b> (DD ₹{r['dd_rs']})"
        )
    send_telegram("\n".join(tg_lines))


if __name__ == "__main__":
    main()
