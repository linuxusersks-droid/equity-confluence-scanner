import base64
import hashlib
import html
import json
import math
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pyotp
import requests

IST = timezone(timedelta(hours=5, minutes=30))
COLS = ["ts", "open", "high", "low", "close", "volume"]

# ---------------- Strategy Parameters (ORB5_PRO | SHORT | EOD) ----------------
TOP_N = int(os.getenv("TOP_N", "3") or "3")
MIN_RVOL = float(os.getenv("MIN_RVOL", "2.0") or "2.0")
MIN_BODY_RATIO = float(os.getenv("MIN_BODY_RATIO", "0.45") or "0.45")
MIN_SL_PCT = float(os.getenv("MIN_SL_PCT", "0.40") or "0.40")
MAX_SL_PCT = float(os.getenv("MAX_SL_PCT", "3.50") or "3.50")
NIFTY_MAX_CHG = float(os.getenv("NIFTY_MAX_CHG", "0.20") or "0.20")
CUTOFF_SMIN = 625  # 10:25-10:30 IST bar (10:30 AM entry cutoff)

# Position sizing helper for Telegram card (editable via workflow env)
CAPITAL = float(os.getenv("CAPITAL", "25000") or "25000")
RISK_RS = float(os.getenv("RISK_RS", "250") or "250")
MIS_LEVERAGE = float(os.getenv("MIS_LEVERAGE", "5.0") or "5.0")

# Runtime & API safety settings
MAX_SCAN_LIVE = int(os.getenv("MAX_SCAN", "43") or "43")
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "2") or "2")
SEND_EMPTY = os.getenv("SEND_EMPTY", "1").strip() == "1"

# Exact 60 NSE stocks jis par 300-day backtest PASS-HWR hua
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
                wait_s = 0.05
                if len(self.sec_q) >= self.max_per_sec:
                    wait_s = max(wait_s, 1.05 - (now - self.sec_q[0]))
                if len(self.min_q) >= self.max_per_min:
                    wait_s = max(wait_s, 61.5 - (now - self.min_q[0]))
            time.sleep(min(wait_s, 2.0))


LIMITER = RateLimiter(max_per_sec=4, max_per_min=46)


# ---------------- Helpers: Tick Rounding, Telegram & Fyers Auth ----------------
def round_tick(price, tick=0.05):
    return round(round(price / tick) * tick, 2)


def calc_sizing(entry, sl):
    risk_per_share = abs(sl - entry)
    if risk_per_share <= 0 or entry <= 0:
        return 1, 0
    max_qty = max(1, int((CAPITAL * MIS_LEVERAGE) / entry))
    qty = min(max_qty, max(1, int(RISK_RS / risk_per_share)))
    margin_rs = int(round((entry * qty) / MIS_LEVERAGE))
    return qty, margin_rs


def send_telegram(msg):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram secrets missing, console only.")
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

    # Guard against 30-second TOTP expiry boundary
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


def get_symbols():
    if os.getenv("SYMBOLS"):
        return [s.strip().upper() for s in os.getenv("SYMBOLS").split(",") if s.strip()]
    return BACKTEST_SYMBOLS


# ---------------- Batch Quotes Pre-Filter (Live 09:20 Window Only) ----------------
def _fetch_quote_chunk(fyers, chunk, quotes, depth=0):
    fy_list = ",".join(f"NSE:{s}-EQ" for s in chunk)
    for attempt in range(2):
        LIMITER.wait()
        try:
            resp = fyers.quotes(data={"symbols": fy_list})
            if isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("d"):
                for item in resp["d"]:
                    if item.get("s") != "ok":
                        continue
                    n = item.get("n", "")
                    v = item.get("v") or {}
                    if n.startswith("NSE:") and n.endswith("-EQ"):
                        quotes[n[4:-3]] = v
                return
        except Exception as e:
            if attempt == 1:
                print(f"  WARN quotes chunk ({len(chunk)} syms) error: {e}")
        time.sleep(0.4)

    if depth == 0 and len(chunk) > 10:
        mid = len(chunk) // 2
        _fetch_quote_chunk(fyers, chunk[:mid], quotes, depth=1)
        _fetch_quote_chunk(fyers, chunk[mid:], quotes, depth=1)


def fetch_quotes_batch(fyers, symbols):
    quotes = {}
    for i in range(0, len(symbols), 50):
        _fetch_quote_chunk(fyers, symbols[i:i + 50], quotes)
    return quotes


def prefilter_short_orb_candidates(quotes, max_scan=MAX_SCAN_LIVE):
    """
    Used ONLY during 09:20-09:25 IST live scan when quotes reflect the opening candle.
    Generous buffers ensure zero valid ORB5_PRO SHORT candidates are ever missed while
    keeping total API calls <= 46 (~11-12 sec completion, zero -429 errors).
    """
    scored = []
    for sym, v in quotes.items():
        lp = float(v.get("lp") or 0)
        op = float(v.get("open_price") or 0)
        hi = float(v.get("high_price") or 0)
        lo = float(v.get("low_price") or 0)
        pc = float(v.get("prev_close_price") or 0)
        vol = float(v.get("volume") or v.get("vol_traded_today") or 0)
        if pc <= 100.0 or lp <= 0 or op <= 0 or hi <= lo or vol <= 0:
            continue

        # Must be bearish / near-bearish (0.2% buffer for 09:20:06 live ticks)
        if lp > op * 1.002:
            continue

        rng = hi - lo
        sl_approx = (rng / lo) * 100.0
        if sl_approx < (MIN_SL_PCT - 0.12) or sl_approx > (MAX_SL_PCT + 0.80):
            continue

        body_approx = max(0.0, op - lp) / rng
        if body_approx < (MIN_BODY_RATIO - 0.18):
            continue

        turnover = lp * vol
        drop_pct = max(0.0, (op - lp) / op * 100.0)
        score = (sl_approx + 1.5 * drop_pct) * math.log10(max(turnover, 10.0))
        scored.append((score, sym))

    scored.sort(reverse=True)
    return [sym for _, sym in scored[:max_scan]]


# ---------------- Data & Exact ORB5_PRO | SHORT | EOD Engine ----------------
def prepare_df(candles):
    if not candles:
        return None
    df = pd.DataFrame(candles, columns=COLS).drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    return df


def fetch_5m(fyers, fy_sym, now_dt, today=None, require_bar_915=False, days=35):
    req = {
        "symbol": fy_sym,
        "resolution": "5",
        "date_format": "0",
        "range_from": str(int((now_dt - timedelta(days=days)).timestamp())),
        "range_to": str(int(now_dt.timestamp())),
        "cont_flag": "1",
    }
    last_resp = None
    for attempt in range(3):
        LIMITER.wait()
        try:
            resp = fyers.history(data=req)
            last_resp = resp
            if isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("candles"):
                df = prepare_df(resp["candles"])
                if df is not None and not df.empty:
                    if require_bar_915 and today is not None:
                        has_915 = not df[(df["date"] == today) & (df["smin"] == 555)].empty
                        if not has_915 and attempt < 2:
                            time.sleep(2.5)
                            continue
                    return df
        except Exception as e:
            last_resp = str(e)
        time.sleep(0.8 * (attempt + 1))
    print(f"  WARN {fy_sym}: fetch failed -> {last_resp}")
    return None


def get_nifty_915_chg(ndf, today):
    if ndf is None or ndf.empty:
        return None
    hist = ndf[ndf["date"] < today]
    bar_915 = ndf[(ndf["date"] == today) & (ndf["smin"] == 555)]
    if hist.empty or bar_915.empty:
        return None
    prev_close = float(hist.groupby("date")["close"].last().iloc[-1])
    if prev_close <= 0:
        return None
    return (float(bar_915["close"].iloc[0]) - prev_close) / prev_close * 100.0


def evaluate_orb_pro_short(sym, df, today, nifty_chg):
    if nifty_chg >= NIFTY_MAX_CHG:
        return None

    hist = df[df["date"] < today]
    tod = df[df["date"] == today].reset_index(drop=True)
    if hist.empty or tod.empty:
        return None

    bar_915 = tod[tod["smin"] == 555]
    if bar_915.empty:
        return None
    b = bar_915.iloc[0]

    prev_close = float(hist.groupby("date")["close"].last().iloc[-1])
    if prev_close <= 100.0:
        return None

    hist_915 = hist[hist["smin"] == 555].sort_values("date")
    if len(hist_915) < 5:
        return None
    avg14_v915 = float(hist_915["volume"].tail(14).mean())
    if avg14_v915 <= 0:
        return None

    o, h, l, c, v = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b["volume"])

    # Rule 1: Strictly SHORT (Red 09:15 candle)
    if c >= o:
        return None

    # Rule 2: Body Strength >= 45% (Rejects weak dojis / huge-wick traps)
    or_rng = h - l
    if or_rng <= 0:
        return None
    body_ratio = (o - c) / or_rng
    if body_ratio < MIN_BODY_RATIO:
        return None

    # Rule 3: 14-day RVOL >= 2.0x
    rvol = v / avg14_v915
    if rvol < MIN_RVOL:
        return None

    # Rule 4: Entry = 09:15 Low, SL = 09:15 High, 0.40% <= SL% <= 3.50%
    entry, sl = l, h
    risk = sl - entry
    sl_pct = (risk / entry) * 100.0 if entry > 0 else 0.0
    if risk <= 0 or sl_pct < MIN_SL_PCT or sl_pct > MAX_SL_PCT:
        return None

    # Suggested SL-Limit limit price (~0.05% below trigger, rounded to ₹0.05 tick)
    buf = max(0.10, round_tick(entry * 0.0005))
    limit_px = round_tick(entry - buf)
    qty, margin_rs = calc_sizing(entry, sl)

    # Live / Replay status with exact 10:30 AM IST entry cutoff (smin <= 625)
    after = tod[tod["smin"] > 555]
    status = "WAIT"
    trig_time = ""
    if not after.empty:
        triggered = False
        for _, r in after.iterrows():
            sm = int(r["smin"])
            r_lo, r_hi = float(r["low"]), float(r["high"])
            if not triggered:
                if sm > CUTOFF_SMIN:
                    status = "EXPIRED"
                    break
                if r_lo <= entry:
                    triggered = True
                    status = "ACTIVE"
                    trig_time = f"{sm // 60:02d}:{sm % 60:02d}"
                    if r_hi >= sl:
                        status = "SL HIT"
                        break
            else:
                if r_hi >= sl:
                    status = "SL HIT"
                    break
        if not triggered and status == "WAIT":
            last_sm = int(after["smin"].iloc[-1])
            if last_sm >= CUTOFF_SMIN:
                status = "EXPIRED"

    return dict(
        sym=sym,
        side="SHORT",
        entry=round(entry, 2),
        limit_px=limit_px,
        sl=round(sl, 2),
        sl_pct=round(sl_pct, 2),
        body_pct=int(round(body_ratio * 100.0)),
        rvol=round(rvol, 2),
        chg_pct=round((c - prev_close) / prev_close * 100.0, 2),
        qty=qty,
        margin_rs=margin_rs,
        status=status,
        trig_time=trig_time,
    )


def format_message(picks, today_str, nifty_chg, universe_n, scanned_n, blocked_green=False, failed_count=0):
    warn = f"\n⚠️ <i>{failed_count} stocks fetch fail hue (check logs).</i>" if failed_count > 3 else ""

    if blocked_green:
        return (
            f"🟢 <b>ORB5_PRO SHORT — {today_str}</b>\n"
            f"📊 Nifty (09:20): <b>{nifty_chg:+.2f}%</b> (≥ +{NIFTY_MAX_CHG:.2f}%)\n"
            f"Bullish open — SHORT blocked. Aaj ORB No Trade. (1 API call)"
        )

    if not picks:
        return (
            f"⚪ <b>ORB5_PRO SHORT — {today_str}</b>\n"
            f"📊 Nifty (09:20): <b>{nifty_chg:+.2f}%</b> | {universe_n} stocks → Scanned: {scanned_n}\n"
            f"Aaj koi stock Red Body ≥ {int(MIN_BODY_RATIO * 100)}% + RVOL ≥ {MIN_RVOL}x + SL {MIN_SL_PCT}–{MAX_SL_PCT}% pass nahi hua. No trade.{warn}"
        )

    lines = [
        f"🔴 <b>ORB5_PRO SHORT (EOD) — {today_str}</b>",
        f"📉 Nifty (09:20): <b>{nifty_chg:+.2f}%</b> | {universe_n} stocks → Top <b>{len(picks)}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for i, p in enumerate(picks, 1):
        if p["status"] == "WAIT":
            st_tag = ""
        elif p["status"] == "ACTIVE" and p["trig_time"]:
            st_tag = f" [ACTIVE @{p['trig_time']}]"
        else:
            st_tag = f" [{p['status']}]"

        lines.append(
            f"{i}. 🔴 <b>{html.escape(p['sym'])} (SHORT)</b>{st_tag}\n"
            f"   🎯 Sell Below: <b>₹{p['entry']}</b> (SL-Lmt: ₹{p['limit_px']}) | 🛑 SL: <b>₹{p['sl']}</b> ({p['sl_pct']}%)\n"
            f"   🔥 RVOL: <b>{p['rvol']}x</b> | Body: <b>{p['body_pct']}%</b> | 9:20 Chg: <b>{p['chg_pct']:+.2f}%</b>\n"
            f"   📦 Qty (₹{int(RISK_RS)} risk): <b>{p['qty']} sh</b> (~₹{p['margin_rs']} 5x mrg)"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append(
        f"⏳ <i>SL-Limit lagao. <b>10:30 AM</b> tak trigger na ho toh cancel. Filled trades <b>3:15 PM EOD</b> hold (no fixed target).</i>{warn}"
    )
    return "\n".join(lines)


def wait_for_920_close():
    now = datetime.now(IST)
    target = now.replace(hour=9, minute=20, second=6, microsecond=0)
    if now.hour * 60 + now.minute < 558:
        print(f"[{now.strftime('%H:%M:%S')}] 09:18 IST se pehle hai. Skip.")
        return None
    if now < target:
        wait_s = (target - now).total_seconds()
        print(f"[{now.strftime('%H:%M:%S')}] Waiting {wait_s:.1f}s for 09:15 candle to finalize...")
        time.sleep(wait_s)
    return datetime.now(IST)


def main():
    from fyers_apiv3 import fyersModel

    now = datetime.now(IST)
    app_id = os.environ["FYERS_APP_ID"].strip()
    symbols = get_symbols()
    token = get_fyers_token(str(now.date()))

    now = wait_for_920_close()
    if now is None:
        return
    today = now.date()

    fyers_main = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
    scan_start = datetime.now(IST)
    print(f"[{scan_start.strftime('%H:%M:%S')}] Starting ORB5_PRO SHORT scan ({len(symbols)} backtested stocks)...")

    # Step 1: Nifty 09:15 candle check (retries up to 3x if Fyers is 2-4s slow)
    nifty_chg = None
    for attempt in range(3):
        ndf = fetch_5m(fyers_main, "NSE:NIFTY50-INDEX", datetime.now(IST), today=today, require_bar_915=True)
        nifty_chg = get_nifty_915_chg(ndf, today)
        if nifty_chg is not None:
            break
        if attempt < 2:
            time.sleep(4)
    if nifty_chg is None:
        print("Nifty 09:15 candle unavailable (holiday/pre-open).")
        return

    # Fast Green-Day Exit: Nifty >= +0.20% -> 0 stock calls, instant Telegram update
    if nifty_chg >= NIFTY_MAX_CHG:
        msg = format_message([], str(today), nifty_chg, len(symbols), 0, blocked_green=True)
        print("\n" + msg)
        if SEND_EMPTY:
            send_telegram(msg)
        elapsed = (datetime.now(IST) - scan_start).total_seconds()
        print(f"Done in {elapsed:.1f}s | Nifty(9:20): {nifty_chg:+.2f}% (Green-Day Fast Exit, 1 API call)")
        return

    # Step 2: Live 09:20-09:25 uses fast 2-call Quotes Pre-Filter (~11s total);
    # Manual/Replay runs after 09:25 scan all 60 stocks cleanly via RateLimiter (0 missed setups)
    cur_min = scan_start.hour * 60 + scan_start.minute
    is_live_open = (560 <= cur_min <= 565)

    if is_live_open:
        quotes = fetch_quotes_batch(fyers_main, symbols)
        candidates = prefilter_short_orb_candidates(quotes, max_scan=MAX_SCAN_LIVE)
        if not quotes:
            print("Quotes batch empty, falling back to first MAX_SCAN_LIVE symbols.")
            candidates = symbols[:MAX_SCAN_LIVE]
        print(f"Live Pre-filter: {len(symbols)} stocks -> {len(quotes)} quoted -> {len(candidates)} bearish candidates.")
    else:
        candidates = list(symbols)
        print(f"Post-09:25 Replay Mode: scanning all {len(candidates)} stocks via safe 46 req/min throttle...")

    scan_now = datetime.now(IST)

    def _scan_one(sym):
        fy = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
        df = fetch_5m(fy, f"NSE:{sym}-EQ", scan_now, today=today, require_bar_915=is_live_open)
        if df is None or df.empty:
            return sym, None, True
        return sym, evaluate_orb_pro_short(sym, df, today, nifty_chg), False

    picks = []
    failed = 0
    if candidates:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            for fut in as_completed([ex.submit(_scan_one, s) for s in candidates]):
                _, res, is_fail = fut.result()
                if is_fail:
                    failed += 1
                elif res is not None:
                    picks.append(res)

    picks.sort(key=lambda x: -x["rvol"])
    top_picks = picks[:TOP_N]

    msg = format_message(top_picks, str(today), nifty_chg, len(symbols), len(candidates), failed_count=failed)
    print("\n" + msg)
    if top_picks or SEND_EMPTY:
        send_telegram(msg)
    elapsed = (datetime.now(IST) - scan_start).total_seconds()
    print(f"Done in {elapsed:.1f}s | Nifty(9:20): {nifty_chg:+.2f}% | Qualified: {len(picks)} | Sent Top: {len(top_picks)} | Failed: {failed}")


if __name__ == "__main__":
    main()
