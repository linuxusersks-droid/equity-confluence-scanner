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
FORCE_DOWNLOAD = os.getenv("FORCE_DOWNLOAD", "0").strip() == "1"
MAX_DAILY_TRADES = int(os.getenv("MAX_DAILY_TRADES", "5") or "5")
CAPITAL = float(os.getenv("CAPITAL", "25000") or "25000")
RISK_RS = float(os.getenv("RISK_RS", "250") or "250")
SEND_TG = os.getenv("SEND_TG", "1").strip() == "1"

# Exact 60 NSE backtested stocks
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


# ---------------- Rate Limiter (Fyers Standard: 5/sec, 50/min) ----------------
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


# ---------------- Fyers Auth & Telegram ----------------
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
    cache_file = ".fyers_token_cache.json"
    if today_str and os.path.exists(cache_file):
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                c = json.load(f)
            if c.get("date") == today_str and c.get("token"):
                return c["token"]
        except Exception:
            pass

    app_id = os.environ["FYERS_APP_ID"].strip()
    secret_key = os.environ["FYERS_SECRET_KEY"].strip()
    fy_id = os.environ["FYERS_ID"].strip()
    pin = os.environ["FYERS_PIN"].strip()
    totp_key = os.environ["FYERS_TOTP_KEY"].strip()

    s = requests.Session()
    b64 = lambda x: base64.b64encode(x.encode()).decode()

    r1 = _safe_json(
        s.post(
            "https://api-t2.fyers.in/vagator/v2/send_login_otp_v2",
            json={"fy_id": b64(fy_id), "app_id": "2"},
            timeout=20,
        ),
        "Fyers OTP init",
    )
    req_key = r1.get("request_key")
    if not req_key:
        raise RuntimeError(f"Fyers OTP init failed: {r1}")

    if int(time.time()) % 30 >= 28:
        time.sleep(3)

    r2 = _safe_json(
        s.post(
            "https://api-t2.fyers.in/vagator/v2/verify_otp",
            json={"request_key": req_key, "otp": pyotp.TOTP(totp_key).now()},
            timeout=20,
        ),
        "Fyers TOTP verify",
    )
    req_key = r2.get("request_key")
    if not req_key:
        raise RuntimeError(f"Fyers TOTP verify failed: {r2}")

    r3 = _safe_json(
        s.post(
            "https://api-t2.fyers.in/vagator/v2/verify_pin_v2",
            json={"request_key": req_key, "identity_type": "pin", "identifier": b64(pin)},
            timeout=20,
        ),
        "Fyers PIN verify",
    )
    bearer = (r3.get("data") or {}).get("access_token")
    if not bearer:
        raise RuntimeError(f"Fyers PIN verify failed: {r3}")

    app_prefix = app_id.split("-")[0]
    app_type = app_id.split("-")[1] if "-" in app_id else "100"
    redirect_candidates = []
    if os.getenv("FYERS_REDIRECT_URI"):
        redirect_candidates.append(os.getenv("FYERS_REDIRECT_URI").strip())
    redirect_candidates += [
        "https://trade.fyers.in/api-login/redirect-uri/index.html",
        "https://www.google.com",
        "https://www.google.com/",
        "https://127.0.0.1:5000",
        "https://127.0.0.1",
        "https://fyers.in",
    ]

    auth_code = None
    last_err = None
    for redir in redirect_candidates:
        try:
            r4 = _safe_json(
                s.post(
                    "https://api-t1.fyers.in/api/v3/token",
                    headers={"Authorization": f"Bearer {bearer}"},
                    json={
                        "fyers_id": fy_id,
                        "app_id": app_prefix,
                        "redirect_uri": redir,
                        "appType": app_type,
                        "code_challenge": "",
                        "state": "None",
                        "scope": "",
                        "nonce": "",
                        "response_type": "code",
                        "create_cookie": True,
                    },
                    allow_redirects=False,
                    timeout=20,
                ),
                f"Fyers token ({redir})",
            )
        except Exception as e:
            last_err = str(e)
            continue
        url = r4.get("Url") or ""
        qs = parse_qs(urlparse(url).query)
        if "auth_code" in qs:
            auth_code = qs["auth_code"][0]
            break
        last_err = r4

    if not auth_code:
        raise RuntimeError(f"Fyers auth_code failed (set FYERS_REDIRECT_URI): {last_err}")

    app_hash = hashlib.sha256(f"{app_id}:{secret_key}".encode()).hexdigest()
    r5 = _safe_json(
        s.post(
            "https://api-t1.fyers.in/api/v3/validate-authcode",
            json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code},
            timeout=20,
        ),
        "Fyers validate-authcode",
    )
    token = r5.get("access_token")
    if not token:
        raise RuntimeError(f"Fyers token exchange failed: {r5}")

    if today_str:
        try:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump({"date": today_str, "token": token}, f)
        except Exception:
            pass
    return token


# ---------------- Data Download & Local Cache ----------------
def fetch_chunked_5m(fyers, fy_sym, end_dt, total_days=DAYS):
    all_candles = []
    chunk_days = 90  # Safely under Fyers 100-day limit per 5m history request
    cur_end = end_dt
    start_limit = end_dt - timedelta(days=total_days)

    while cur_end > start_limit:
        cur_start = max(start_limit, cur_end - timedelta(days=chunk_days))
        req = {
            "symbol": fy_sym,
            "resolution": "5",
            "date_format": "0",
            "range_from": str(int(cur_start.timestamp())),
            "range_to": str(int(cur_end.timestamp())),
            "cont_flag": "1",
        }
        for attempt in range(3):
            LIMITER.wait()
            try:
                resp = fyers.history(data=req)
                if isinstance(resp, dict) and resp.get("s") == "ok":
                    candles = resp.get("candles") or []
                    if candles:
                        all_candles.extend(candles)
                    break
                if isinstance(resp, dict) and resp.get("s") == "no_data":
                    break
            except Exception as e:
                if attempt == 2:
                    print(f"  WARN {fy_sym} chunk error: {e}")
            time.sleep(1.0 * (attempt + 1))
        cur_end = cur_start - timedelta(minutes=5)

    if not all_candles:
        return None
    return pd.DataFrame(all_candles, columns=COLS).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def load_or_download(fyers, sym, fy_sym, end_dt):
    os.makedirs(CACHE_DIR, exist_ok=True)
    safe_name = sym.replace("&", "_AND_").replace("/", "_")
    path = os.path.join(CACHE_DIR, f"{safe_name}.csv.gz")
    if not FORCE_DOWNLOAD and os.path.exists(path):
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


# ---------------- Feature Engineering (100% Causal) ----------------
def compute_rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)


def enrich_df(raw_df):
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
    df["rsi14"] = compute_rsi(df["close"], 14)

    # Intraday VWAP + causal prior-bar unweighted std of (close - vwap)
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    v = df["volume"].astype(float)
    df["cumvol"] = v.groupby(df["date"]).cumsum()
    df["vwap"] = (tp * v).groupby(df["date"]).cumsum() / df["cumvol"].replace(0, np.nan)
    dev = df["close"] - df["vwap"]
    df["vwap_std"] = (
        dev.groupby(df["date"])
        .transform(lambda s: s.expanding(min_periods=5).std(ddof=0).shift(1))
    )

    daily = df.groupby("date").agg(
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)
    daily["pdh"] = daily["d_high"].shift(1)
    daily["pdl"] = daily["d_low"].shift(1)

    return df.merge(daily[["prev_close", "pdh", "pdl"]], left_on="date", right_index=True, how="left")


def build_nifty_lookup(ndf):
    lookup = {}
    if ndf is None or ndf.empty:
        return lookup
    for dt, grp in ndf.groupby("date"):
        pc = grp["prev_close"].iloc[0]
        if pd.isna(pc) or pc <= 0:
            continue
        day_open = float(grp["open"].iloc[0])
        for sm, cl in zip(grp["smin"].to_numpy(), grp["close"].to_numpy()):
            chg = (float(cl) - float(pc)) / float(pc) * 100.0
            lookup[(dt, int(sm))] = (chg, float(cl) >= day_open)
    return lookup


# ---------------- Intrabar Exit Simulator (SL Checked Before Target) ----------------
def simulate_exit(side, entry, sl, target, highs, lows, closes, smins, start_idx):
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

        if sm >= 915:  # 15:15 IST EOD exit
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


# ---------------- Signal Generators for 3 High-WR Strategies ----------------
def scan_symbol_signals(sym, df, nifty_lookup):
    triggers = []
    if df is None or df.empty:
        return triggers

    for dt, grp in df.groupby("date"):
        grp = grp.reset_index(drop=True)
        if len(grp) < 15:
            continue
        pc = float(grp["prev_close"].iloc[0]) if pd.notna(grp["prev_close"].iloc[0]) else 0.0
        pdh = float(grp["pdh"].iloc[0]) if pd.notna(grp["pdh"].iloc[0]) else 0.0
        pdl = float(grp["pdl"].iloc[0]) if pd.notna(grp["pdl"].iloc[0]) else 0.0
        if pc <= 100.0 or pdh <= 0 or pdl <= 0:
            continue

        ym = str(grp["ym"].iloc[0])
        o = grp["open"].to_numpy(dtype=float)
        h = grp["high"].to_numpy(dtype=float)
        l = grp["low"].to_numpy(dtype=float)
        c = grp["close"].to_numpy(dtype=float)
        v = grp["volume"].to_numpy(dtype=float)
        vma = grp["vol_ma20"].to_numpy(dtype=float)
        rsi = grp["rsi14"].to_numpy(dtype=float)
        vw = grp["vwap"].to_numpy(dtype=float)
        vstd = grp["vwap_std"].to_numpy(dtype=float)
        smin = grp["smin"].to_numpy(dtype=int)

        gap_pct = (o[0] - pc) / pc * 100.0
        taken = set()
        run_high, run_low = h[0], l[0]

        for i in range(1, len(grp) - 1):
            sm = int(smin[i])
            if h[i] > run_high:
                run_high = h[i]
            if l[i] < run_low:
                run_low = l[i]

            nf = nifty_lookup.get((dt, sm))
            if nf is None:
                continue
            n_chg, n_above_open = nf
            bar_rng = h[i] - l[i]
            if bar_rng <= 0 or np.isnan(vw[i]) or vw[i] <= 0:
                continue

            upper_wick = (h[i] - max(o[i], c[i])) / bar_rng
            lower_wick = (min(o[i], c[i]) - l[i]) / bar_rng
            vol_ratio = (v[i] / vma[i]) if (not np.isnan(vma[i]) and vma[i] > 0) else 0.0
            stk_chg = (c[i] - pc) / pc * 100.0

            # 1. VWAP RUBBER-BAND MEAN REVERSION (10:15 - 14:15 IST)
            if "VWAP_RB" not in taken and 615 <= sm <= 855:
                if abs(n_chg) < 1.0 and abs(stk_chg) < 4.5 and vol_ratio >= 1.8 and (not np.isnan(vstd[i])) and vstd[i] > 0:
                    z = (c[i] - vw[i]) / vstd[i]
                    dist_pct = abs(c[i] - vw[i]) / vw[i] * 100.0
                    if z >= 2.2 and dist_pct >= 1.0 and rsi[i] >= 75.0 and (c[i] < o[i] or upper_wick >= 0.30):
                        entry, sl = c[i], h[i] * 1.0025
                        if 0.35 <= (sl - entry) / entry * 100.0 <= 1.60:
                            triggers.append(dict(
                                strat="VWAP_RB", side="SHORT", date=dt, ym=ym, smin=sm, sym=sym,
                                score=abs(z), entry=entry, sl=sl, vwap_tgt=vw[i],
                                h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                            ))
                            taken.add("VWAP_RB")
                    elif z <= -2.2 and dist_pct >= 1.0 and rsi[i] <= 25.0 and (c[i] > o[i] or lower_wick >= 0.30):
                        entry, sl = c[i], l[i] * 0.9975
                        if 0.35 <= (entry - sl) / entry * 100.0 <= 1.60:
                            triggers.append(dict(
                                strat="VWAP_RB", side="LONG", date=dt, ym=ym, smin=sm, sym=sym,
                                score=abs(z), entry=entry, sl=sl, vwap_tgt=vw[i],
                                h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                            ))
                            taken.add("VWAP_RB")

            # 2. OPENING GAP-FAILURE / TRAP FADE (09:30 - 11:00 IST)
            if "GAP_FADE" not in taken and 570 <= sm <= 660 and not np.isnan(vw[i - 1]):
                if 1.2 <= gap_pct <= 3.5 and (not n_above_open or n_chg < 0.25):
                    if c[i] < o[i] and c[i] < vw[i] and c[i - 1] >= vw[i - 1]:
                        entry, sl = c[i], run_high * 1.002
                        if 0.35 <= (sl - entry) / entry * 100.0 <= 1.80:
                            triggers.append(dict(
                                strat="GAP_FADE", side="SHORT", date=dt, ym=ym, smin=sm, sym=sym,
                                score=abs(gap_pct), entry=entry, sl=sl, vwap_tgt=pc,
                                h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                            ))
                            taken.add("GAP_FADE")
                elif -3.5 <= gap_pct <= -1.2 and (n_above_open or n_chg > -0.25):
                    if c[i] > o[i] and c[i] > vw[i] and c[i - 1] <= vw[i - 1]:
                        entry, sl = c[i], run_low * 0.998
                        if 0.35 <= (entry - sl) / entry * 100.0 <= 1.80:
                            triggers.append(dict(
                                strat="GAP_FADE", side="LONG", date=dt, ym=ym, smin=sm, sym=sym,
                                score=abs(gap_pct), entry=entry, sl=sl, vwap_tgt=pc,
                                h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                            ))
                            taken.add("GAP_FADE")

            # 3. PDH / PDL LIQUIDITY SWEEP REVERSAL (09:30 - 14:00 IST)
            if "PDHL_SWEEP" not in taken and 570 <= sm <= 840 and vol_ratio >= 1.5:
                pierce_up = (h[i] - pdh) / pdh * 100.0
                if 0.15 <= pierce_up <= 0.65 and c[i] < pdh and c[i - 1] <= pdh and upper_wick >= 0.30:
                    entry, sl = c[i], h[i] * 1.0015
                    if 0.35 <= (sl - entry) / entry * 100.0 <= 1.40:
                        triggers.append(dict(
                            strat="PDHL_SWEEP", side="SHORT", date=dt, ym=ym, smin=sm, sym=sym,
                            score=vol_ratio, entry=entry, sl=sl, vwap_tgt=vw[i],
                            h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                        ))
                        taken.add("PDHL_SWEEP")
                pierce_dn = (pdl - l[i]) / pdl * 100.0
                if 0.15 <= pierce_dn <= 0.65 and c[i] > pdl and c[i - 1] >= pdl and lower_wick >= 0.30:
                    entry, sl = c[i], l[i] * 0.9985
                    if 0.35 <= (entry - sl) / entry * 100.0 <= 1.40:
                        triggers.append(dict(
                            strat="PDHL_SWEEP", side="LONG", date=dt, ym=ym, smin=sm, sym=sym,
                            score=vol_ratio, entry=entry, sl=sl, vwap_tgt=vw[i],
                            h=h, l=l, c=c, smins=smin, next_idx=i + 1,
                        ))
                        taken.add("PDHL_SWEEP")

    return triggers


# ---------------- Portfolio Evaluation & PASS/FAIL Report ----------------
def evaluate_variant(triggers, strat, side_filter, target_mode):
    filtered = [
        t for t in triggers
        if t["strat"] == strat and (side_filter == "BOTH" or t["side"] == side_filter)
    ]
    if not filtered:
        return None

    by_day = {}
    for t in filtered:
        by_day.setdefault(t["date"], []).append(t)

    selected = []
    for dt in sorted(by_day.keys()):
        day_list = sorted(by_day[dt], key=lambda x: (x["smin"], -x["score"]))
        selected.extend(day_list[:MAX_DAILY_TRADES])

    rows = []
    for t in selected:
        risk = abs(t["entry"] - t["sl"])
        if isinstance(target_mode, (int, float)):
            tgt = (t["entry"] + target_mode * risk) if t["side"] == "LONG" else (t["entry"] - target_mode * risk)
        else:
            vt = t["vwap_tgt"]
            if t["side"] == "LONG" and vt > t["entry"] + 0.8 * risk:
                tgt = vt
            elif t["side"] == "SHORT" and vt < t["entry"] - 0.8 * risk:
                tgt = vt
            else:
                tgt = (t["entry"] + 1.2 * risk) if t["side"] == "LONG" else (t["entry"] - 1.2 * risk)

        sim = simulate_exit(t["side"], t["entry"], t["sl"], tgt, t["h"], t["l"], t["c"], t["smins"], t["next_idx"])
        if sim is None:
            continue

        net_r_05 = sim["gross_r"] - (0.05 / sim["risk_pct"])
        net_r_15 = sim["gross_r"] - (0.15 / sim["risk_pct"])

        max_qty = max(1, int((CAPITAL * 5.0) / t["entry"]))
        qty = min(max_qty, max(1, int(RISK_RS / risk)))
        gross_rs = (sim["exit_price"] - t["entry"]) * qty if t["side"] == "LONG" else (t["entry"] - sim["exit_price"]) * qty
        slip_rs = t["entry"] * qty * 0.0005
        brok_tax_rs = 40.0 + (t["entry"] * qty * 0.00035)
        net_rs = gross_rs - slip_rs - brok_tax_rs

        rows.append(dict(
            date=t["date"], ym=t["ym"], net_r_05=net_r_05, net_r_15=net_r_15,
            net_rs=net_rs, margin_rs=(t["entry"] * qty) / 5.0, win=1 if net_r_05 > 0 else 0,
        ))

    if not rows:
        return None

    rdf = pd.DataFrame(rows)
    n = len(rdf)
    wr = rdf["win"].mean() * 100.0

    def _stats(col):
        arr = rdf[col].to_numpy()
        tot = float(arr.sum())
        gp = float(arr[arr > 0].sum())
        gl = float(-arr[arr < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(arr)
        peak = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
        return tot, pf, float(np.max(peak - eq))

    tot05, pf05, dd05 = _stats("net_r_05")
    tot15, pf15, _ = _stats("net_r_15")

    monthly = rdf.groupby("ym")["net_r_05"].sum()
    green_m, tot_m = int((monthly > 0).sum()), int(len(monthly))

    rs_eq = np.cumsum(rdf["net_rs"].to_numpy())
    rs_peak = np.maximum.accumulate(np.insert(rs_eq, 0, 0.0))[1:]
    net_rs_tot = float(rs_eq[-1])
    dd_rs = float(np.max(rs_peak - rs_eq))
    med_margin = float(rdf["margin_rs"].median())

    if n >= 60 and wr >= 58.0 and tot15 > 0 and pf15 >= 1.15 and green_m >= math.ceil(tot_m * 0.70):
        status = "PASS-HWR"
    elif n >= 60 and tot15 > 0 and pf15 >= 1.10 and green_m >= math.ceil(tot_m * 0.70):
        status = "PASS"
    else:
        status = "FAIL"

    lbl_t = f"{target_mode}R" if isinstance(target_mode, (int, float)) else str(target_mode)
    return dict(
        label=f"{strat} | {side_filter} | {lbl_t}",
        status=status,
        trades=n,
        wr=round(wr, 1),
        r05=round(tot05, 1),
        pf05=round(pf05, 2),
        r15=round(tot15, 1),
        pf15=round(pf15, 2),
        dd_r=round(dd05, 1),
        green=f"{green_m}/{tot_m}",
        net_rs=int(round(net_rs_tot)),
        dd_rs=int(round(dd_rs)),
        margin=int(round(med_margin)),
    )


def main():
    from fyers_apiv3 import fyersModel

    now = datetime.now(IST)
    fyers = None
    need_dl = FORCE_DOWNLOAD or not os.path.exists(os.path.join(CACHE_DIR, "NIFTY50.csv.gz"))
    if not need_dl:
        for s in BACKTEST_SYMBOLS:
            if not os.path.exists(os.path.join(CACHE_DIR, f"{s.replace('&', '_AND_')}.csv.gz")):
                need_dl = True
                break

    if need_dl:
        app_id = os.environ["FYERS_APP_ID"].strip()
        token = get_fyers_token(str(now.date()))
        fyers = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
        print(f"Downloading 5m data ({DAYS}d, 60 stocks + Nifty) at 46 req/min (~4-5 min first run)...")
    else:
        print(f"All 61 symbols found in {CACHE_DIR}/ — running instant offline backtest!")

    nraw = load_or_download(fyers, "NIFTY50", "NSE:NIFTY50-INDEX", now)
    ndf = enrich_df(nraw)
    if ndf is None:
        raise RuntimeError("Nifty 50 5m data unavailable.")
    nifty_lookup = build_nifty_lookup(ndf)

    all_triggers = []
    loaded = 0
    for idx, sym in enumerate(BACKTEST_SYMBOLS, 1):
        raw = load_or_download(fyers, sym, f"NSE:{sym}-EQ", now)
        df = enrich_df(raw)
        if df is not None:
            loaded += 1
            all_triggers.extend(scan_symbol_signals(sym, df, nifty_lookup))
        if idx % 10 == 0 or idx == len(BACKTEST_SYMBOLS):
            print(f"  Processed {idx}/{len(BACKTEST_SYMBOLS)} stocks | Raw triggers: {len(all_triggers)}")

    print(f"\nLoaded {loaded}/60 stocks | Total raw triggers: {len(all_triggers)}")

    results = []
    for strat in ["VWAP_RB", "GAP_FADE", "PDHL_SWEEP"]:
        for side_f in ["BOTH", "LONG", "SHORT"]:
            modes = [1.0, 1.2, 1.5, "MEAN"] if strat == "VWAP_RB" else [1.0, 1.2, 1.5]
            for m in modes:
                res = evaluate_variant(all_triggers, strat, side_f, m)
                if res is not None:
                    results.append(res)

    results.sort(key=lambda x: (0 if x["status"] == "PASS-HWR" else (1 if x["status"] == "PASS" else 2), -x["pf15"], -x["wr"]))

    hdr = f"{'VARIANT':<28} | {'STATUS':<8} | {'TRD':>4} | {'WIN%':>5} | {'R(0.05)':>7} | {'PF05':>4} | {'R(0.15)':>7} | {'PF15':>4} | {'GRN':>5} | {'₹25k NET':>8} | {'DD(₹)':>6} | {'5xMRG':>6}"
    print("\n" + "=" * len(hdr))
    print(hdr)
    print("-" * len(hdr))
    for r in results:
        print(
            f"{r['label']:<28} | {r['status']:<8} | {r['trades']:>4} | {r['wr']:>4.1f}% | "
            f"{r['r05']:>+7.1f} | {r['pf05']:>4.2f} | {r['r15']:>+7.1f} | {r['pf15']:>4.2f} | "
            f"{r['green']:>5} | {r['net_rs']:>+8d} | {r['dd_rs']:>6d} | {r['margin']:>6d}"
        )
    print("=" * len(hdr))

    out_csv = "high_wr_backtest_summary.csv"
    pd.DataFrame(results).to_csv(out_csv, index=False)
    print(f"\nSaved full table to {out_csv}")

    passed = [r for r in results if r["status"].startswith("PASS")]
    top_show = passed[:6] if passed else results[:5]
    tg_lines = [
        f"📊 <b>HIGH WIN-RATE BACKTEST ({loaded}/60 Stocks, {DAYS}d)</b>",
        f"Passed: <b>{len(passed)}</b> variants (PASS-HWR = Win ≥ 58% &amp; PF15 ≥ 1.15)",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for r in top_show:
        icon = "✅" if r["status"].startswith("PASS") else "❌"
        tg_lines.append(
            f"{icon} <b>{r['label']}</b> [{r['status']}]\n"
            f"   Win: <b>{r['wr']}%</b> ({r['trades']} trd) | PF15: <b>{r['pf15']}</b> | Grn: {r['green']}\n"
            f"   ₹25k Net: <b>₹{r['net_rs']:+d}</b> (DD ₹{r['dd_rs']})"
        )
    send_telegram("\n".join(tg_lines))


if __name__ == "__main__":
    main()
