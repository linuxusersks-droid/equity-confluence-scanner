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

TOP_N = int(os.getenv("TOP_N", "5") or "5")
MIN_RVOL = float(os.getenv("MIN_RVOL", "2.0") or "2.0")
MAX_SCAN = int(os.getenv("MAX_SCAN", "43") or "43")
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "2") or "2")
SEND_EMPTY = os.getenv("SEND_EMPTY", "1").strip() == "1"

# Exact 60 NSE stocks jis par 10-month backtest pass hua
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
    def __init__(self, max_per_sec=4, max_per_min=47):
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
                while self.min_q and now - self.min_q[0] >= 61.0:
                    self.min_q.popleft()
                if len(self.sec_q) < self.max_per_sec and len(self.min_q) < self.max_per_min:
                    self.sec_q.append(now)
                    self.min_q.append(now)
                    return
                wait_s = 0.05
                if len(self.sec_q) >= self.max_per_sec:
                    wait_s = max(wait_s, 1.05 - (now - self.sec_q[0]))
                if len(self.min_q) >= self.max_per_min:
                    wait_s = max(wait_s, 61.0 - (now - self.min_q[0]))
            time.sleep(min(wait_s, 2.0))


LIMITER = RateLimiter(max_per_sec=4, max_per_min=47)


# ---------------- Standalone Auth & Telegram ----------------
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


# ---------------- Batch Quotes Pre-Filter (2 calls for 60 stocks) ----------------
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


def prefilter_orb_candidates(quotes, nifty_chg, max_scan=MAX_SCAN):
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

        # Nifty direction alignment (small buffer for live ticks)
        if nifty_chg >= 0.2 and lp < op * 0.999:
            continue
        if nifty_chg <= -0.2 and lp > op * 1.001:
            continue

        range_pct = (hi - lo) / lp * 100.0
        if range_pct < 0.15 or range_pct > 4.5:
            continue

        body_pct = abs(lp - op) / op * 100.0
        chp = abs((lp - pc) / pc * 100.0)
        turnover = lp * vol
        score = (range_pct + body_pct + 0.5 * chp) * math.log10(max(turnover, 10.0))
        scored.append((score, sym))

    scored.sort(reverse=True)
    return [sym for _, sym in scored[:max_scan]]


# ---------------- Data & 5m ORB Strict (Variant D) ----------------
def prepare_df(candles):
    if not candles:
        return None
    df = pd.DataFrame(candles, columns=COLS).drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    return df


def fetch_5m(fyers, fy_sym, now_dt, days=35):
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
                return prepare_df(resp["candles"])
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


def evaluate_orb(sym, df, today, nifty_chg):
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
    rvol = v / avg14_v915
    if rvol < MIN_RVOL:
        return None

    if c > o:
        side = "LONG"
        if nifty_chg <= -0.2:
            return None
        entry, sl = h, l
    elif c < o:
        side = "SHORT"
        if nifty_chg >= 0.2:
            return None
        entry, sl = l, h
    else:
        return None

    risk = abs(entry - sl)
    sl_pct = (risk / entry) * 100.0 if entry > 0 else 0.0
    if risk <= 0 or sl_pct < 0.2 or sl_pct > 4.0:
        return None

    after = tod[tod["smin"] > 555]
    status = "WAIT"
    if not after.empty:
        for _, r in after.iterrows():
            if side == "LONG":
                if status == "WAIT" and float(r["high"]) >= entry:
                    status = "ACTIVE"
                if status == "ACTIVE" and float(r["low"]) <= sl:
                    status = "SL HIT"
                    break
            else:
                if status == "WAIT" and float(r["low"]) <= entry:
                    status = "ACTIVE"
                if status == "ACTIVE" and float(r["high"]) >= sl:
                    status = "SL HIT"
                    break

    return dict(
        sym=sym,
        side=side,
        entry=round(entry, 2),
        sl=round(sl, 2),
        sl_pct=round(sl_pct, 2),
        rvol=round(rvol, 2),
        chg_pct=round((c - prev_close) / prev_close * 100.0, 2),
        status=status,
    )


def format_message(picks, today_str, nifty_chg, universe_n, scanned_n, failed_count=0):
    warn = f"\n⚠️ <i>{failed_count} stocks fetch fail hue (check logs).</i>" if failed_count > 3 else ""
    if not picks:
        return (
            f"⚪ <b>5m ORB STRICT (D) — {today_str}</b>\n"
            f"📊 Nifty (09:20): <b>{nifty_chg:+.2f}%</b> | {universe_n} stocks → Scanned: {scanned_n}\n"
            f"Aaj koi stock RVOL ≥ {MIN_RVOL}x + Nifty filter pass nahi hua. No trade.{warn}"
        )

    lines = [
        f"🚀 <b>5m ORB STRICT (D) — {today_str}</b>",
        f"📊 Nifty (09:20): <b>{nifty_chg:+.2f}%</b> | {universe_n} stocks → Top <b>{len(picks)}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for i, p in enumerate(picks, 1):
        icon = "🟢" if p["side"] == "LONG" else "🔴"
        trig = "Buy Above" if p["side"] == "LONG" else "Sell Below"
        st_tag = "" if p["status"] == "WAIT" else f" [{p['status']}]"
        lines.append(
            f"{i}. {icon} <b>{html.escape(p['sym'])} ({p['side']})</b>{st_tag}\n"
            f"   🎯 {trig}: <b>₹{p['entry']}</b> | 🛑 SL: <b>₹{p['sl']}</b> ({p['sl_pct']}%)\n"
            f"   🔥 RVOL: <b>{p['rvol']}x</b> | 9:20 Chg: <b>{p['chg_pct']:+.2f}%</b>"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append(f"⏳ <i>SL-Limit trigger order lagao. No fixed target — 3:15 PM EOD exit.</i>{warn}")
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
    print(f"[{scan_start.strftime('%H:%M:%S')}] Scanning {len(symbols)} backtested stocks for 5m ORB Strict (D)...")

    nifty_chg = None
    for attempt in range(2):
        ndf = fetch_5m(fyers_main, "NSE:NIFTY50-INDEX", datetime.now(IST))
        nifty_chg = get_nifty_915_chg(ndf, today)
        if nifty_chg is not None:
            break
        if attempt == 0:
            time.sleep(5)
    if nifty_chg is None:
        print("Nifty 09:15 candle unavailable (holiday/pre-open).")
        return

    # 2 batch quote calls -> opposite-side/flat stocks filter taaki history <= 43 calls rahe
    quotes = fetch_quotes_batch(fyers_main, symbols)
    candidates = prefilter_orb_candidates(quotes, nifty_chg, max_scan=MAX_SCAN)
    if not quotes:
        print("Quotes batch empty, falling back to first MAX_SCAN symbols.")
        candidates = symbols[:MAX_SCAN]
    print(f"Pre-filter: {len(symbols)} stocks -> {len(quotes)} quoted -> {len(candidates)} qualifying candidates.")

    scan_now = datetime.now(IST)

    def _scan_one(sym):
        fy = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
        df = fetch_5m(fy, f"NSE:{sym}-EQ", scan_now)
        if df is None or df.empty:
            return sym, None, True
        return sym, evaluate_orb(sym, df, today, nifty_chg), False

    picks = []
    failed = 0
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
    print(f"Done in {elapsed:.1f}s | Nifty(9:20): {nifty_chg:+.2f}% | Qualified: {len(picks)} | Failed: {failed}")


if __name__ == "__main__":
    main()
