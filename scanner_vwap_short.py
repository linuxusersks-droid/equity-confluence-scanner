import base64
import hashlib
import html
import json
import os
import sys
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

MAX_SIGNALS = int(os.getenv("MAX_SIGNALS", "5") or "5")
TARGET_R = float(os.getenv("TARGET_R", "2.5") or "2.5")
MAX_SCAN = int(os.getenv("MAX_SCAN", "43") or "43")
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "2") or "2")
RUN_MODE = os.getenv("RUN_MODE", "once").strip().lower()  # "once" ya "loop"
STATE_FILE = os.getenv("STATE_FILE", "vwap_short_state.json") or "vwap_short_state.json"

START_MIN = 565  # 09:25 IST
END_MIN = 720    # 12:00 IST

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


def prefilter_vwap_candidates(quotes, max_scan=MAX_SCAN):
    cands = []
    for sym, v in quotes.items():
        lp = float(v.get("lp") or 0)
        op = float(v.get("open_price") or 0)
        pc = float(v.get("prev_close_price") or 0)
        vol = float(v.get("volume") or v.get("vol_traded_today") or 0)
        if pc <= 100.0 or lp <= 0 or op <= 0 or vol <= 0:
            continue
        chp = (lp - pc) / pc * 100.0
        if chp > -0.80 or lp > op * 1.003:
            continue
        in_band = 1 if -5.0 <= chp <= -0.80 else 0
        cands.append((in_band, lp * vol, sym))

    cands.sort(reverse=True)
    return [sym for _, _, sym in cands[:max_scan]]


# ---------------- Data & Strategy: VWAP C + SHORT ----------------
def prepare_df(candles):
    if not candles:
        return None
    df = pd.DataFrame(candles, columns=COLS).drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    df["cumvol"] = df.groupby("date")["volume"].cumsum()
    df["vwap"] = (tp * df["volume"]).groupby(df["date"]).cumsum() / df["cumvol"].replace(0, np.nan)
    return df


def fetch_5m(fyers, fy_sym, now_dt, days=25):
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


def get_nifty_map(ndf, today, latest_smin):
    if ndf is None or ndf.empty:
        return {}, None
    hist = ndf[ndf["date"] < today]
    tod = ndf[(ndf["date"] == today) & (ndf["smin"] <= latest_smin)]
    if hist.empty or tod.empty:
        return {}, None
    prev_close = float(hist.groupby("date")["close"].last().iloc[-1])
    if prev_close <= 0:
        return {}, None
    chg_map = {
        int(sm): (float(cl) - prev_close) / prev_close * 100.0
        for sm, cl in zip(tod["smin"], tod["close"])
    }
    return chg_map, chg_map.get(int(latest_smin))


def find_signal(sym, df, today, latest_smin, nifty_map):
    hist = df[df["date"] < today]
    tod = df[(df["date"] == today) & (df["smin"] <= latest_smin)].reset_index(drop=True)
    if hist.empty or len(tod) < 2:
        return None

    daily = hist.groupby("date").agg(close=("close", "last"), vol=("volume", "sum")).sort_index()
    if len(daily) < 5:
        return None
    prev_close = float(daily["close"].iloc[-1])
    avg10_vol = float(daily["vol"].tail(10).mean())
    if prev_close <= 100.0 or avg10_vol <= 0:
        return None

    o = tod["open"].to_numpy(dtype=float)
    h = tod["high"].to_numpy(dtype=float)
    c = tod["close"].to_numpy(dtype=float)
    vw = tod["vwap"].to_numpy(dtype=float)
    cv = tod["cumvol"].to_numpy(dtype=float)
    smin = tod["smin"].to_numpy(dtype=int)
    day_open = float(o[0])

    for i in range(1, len(tod)):
        sm = int(smin[i])
        scan_min = sm + 5
        if scan_min < START_MIN or scan_min > END_MIN:
            continue
        if np.isnan(vw[i]) or vw[i] <= 0:
            continue

        n_chg = nifty_map.get(sm, 0.0)
        if n_chg >= 0.2:
            continue

        chg_pct = (c[i] - prev_close) / prev_close * 100.0
        if chg_pct > -1.0 or c[i] >= day_open:
            continue

        elapsed = max(min((scan_min - 555) / 375.0, 1.0), 0.04)
        rvol = cv[i] / avg10_vol / elapsed
        if rvol < 1.5:
            continue

        p0 = max(0, i - 4)
        if int(np.sum(c[p0:i] < vw[p0:i])) < min(3, i - p0):
            continue
        if h[i] > float(np.max(h[p0:i])) * 1.0005:
            continue

        if c[i] >= o[i]:
            continue
        dist_pct = (vw[i] - c[i]) / vw[i] * 100.0
        if not (0.02 <= dist_pct <= 0.45) or h[i] < vw[i] * 0.9985:
            continue

        entry = float(c[i])
        sl = max(float(h[i]), float(vw[i])) * 1.003
        risk = sl - entry
        sl_pct = (risk / entry) * 100.0
        if risk <= 0 or sl_pct > 2.0:
            continue

        return dict(
            sym=sym,
            smin=sm,
            scan_min=scan_min,
            time_str=f"{scan_min // 60:02d}:{scan_min % 60:02d}",
            entry=round(entry, 2),
            sl=round(sl, 2),
            target=round(entry - TARGET_R * risk, 2),
            vwap=round(float(vw[i]), 2),
            sl_pct=round(sl_pct, 2),
            chg_pct=round(chg_pct, 2),
            rvol=round(rvol, 2),
            nifty_chg=round(n_chg, 2),
        )
    return None


def load_state(today_str):
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
            if st.get("date") == today_str:
                return st
        except Exception:
            pass
    return {"date": today_str, "sent": []}


def save_state(state):
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception:
        pass


def format_alert(sig, idx):
    return "\n".join([
        f"🔴 <b>VWAP C SHORT [{idx}/{MAX_SIGNALS}] — {html.escape(sig['sym'])}</b>",
        f"⏰ <b>{sig['time_str']} IST</b> | Day: <b>{sig['chg_pct']}%</b> | RVOL: <b>{sig['rvol']}x</b>",
        f"📉 Nifty: <b>{sig['nifty_chg']:+.2f}%</b> | VWAP: <b>₹{sig['vwap']}</b>",
        "",
        f"🎯 Entry: <b>₹{sig['entry']}</b>",
        f"🛑 SL: <b>₹{sig['sl']}</b> ({sig['sl_pct']}%)",
        f"✅ Target ({TARGET_R}R): <b>₹{sig['target']}</b>",
        "⏳ <i>EOD exit: 3:15 PM</i>",
    ])


def sync_to_5m_close(now_dt=None):
    now = now_dt or datetime.now(IST)
    rem_sec = 300 - ((now.minute % 5) * 60 + now.second)
    if 0 < rem_sec <= 95:
        wait_s = rem_sec + 6
        print(f"[{now.strftime('%H:%M:%S')}] Waiting {wait_s}s for exact 5m candle close...")
        time.sleep(wait_s)
        now = datetime.now(IST)
    elif (now.minute % 5) == 0 and now.second < 6:
        time.sleep(6 - now.second)
        now = datetime.now(IST)
    return now


def run_once(app_id, token, symbols, now_dt=None):
    from fyers_apiv3 import fyersModel

    now_dt = now_dt or sync_to_5m_close()
    today = now_dt.date()
    cur_min = now_dt.hour * 60 + now_dt.minute
    close_min = (cur_min // 5) * 5
    latest_smin = close_min - 5

    if close_min < START_MIN or close_min > END_MIN:
        print(f"[{now_dt.strftime('%H:%M:%S')}] Outside 09:25-12:00 IST window. Skip.")
        return

    scan_start = datetime.now(IST)
    print(f"[{scan_start.strftime('%H:%M:%S')}] Scanning {close_min // 60:02d}:{close_min % 60:02d} IST bar...")
    fyers_main = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")

    nifty_map, latest_n = {}, None
    for attempt in range(2):
        ndf = fetch_5m(fyers_main, "NSE:NIFTY50-INDEX", datetime.now(IST))
        nifty_map, latest_n = get_nifty_map(ndf, today, latest_smin)
        if latest_n is not None:
            break
        if attempt == 0:
            time.sleep(5)
    if latest_n is None:
        print("Nifty target candle unavailable (holiday/pre-open).")
        return

    if latest_n >= 0.20:
        print(f"Done. Nifty: {latest_n:+.2f}% (>= +0.20%, SHORT blocked) | API calls: 1 | Sent: 0")
        return

    # 2 batch quote calls -> sirf weak stocks (<= -0.80% & < Day Open) par 5m history scan
    quotes = fetch_quotes_batch(fyers_main, symbols)
    candidates = prefilter_vwap_candidates(quotes, max_scan=MAX_SCAN)
    if not quotes:
        print("Quotes batch empty, falling back to first MAX_SCAN symbols.")
        candidates = symbols[:MAX_SCAN]
    print(f"Pre-filter: {len(symbols)} stocks -> {len(quotes)} quoted -> {len(candidates)} weak candidates.")

    scan_now = datetime.now(IST)

    def _scan_one(sym):
        fy = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
        df = fetch_5m(fy, f"NSE:{sym}-EQ", scan_now)
        if df is None or df.empty:
            return sym, None, True
        return sym, find_signal(sym, df, today, latest_smin, nifty_map), False

    sigs = []
    failed = 0
    if candidates:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            for fut in as_completed([ex.submit(_scan_one, s) for s in candidates]):
                _, s, is_fail = fut.result()
                if is_fail:
                    failed += 1
                elif s is not None:
                    sigs.append(s)

    sigs.sort(key=lambda x: (x["scan_min"], -x["rvol"]))
    state = load_state(str(today))
    sent = set(state["sent"])

    fresh = 0
    for idx, s in enumerate(sigs[:MAX_SIGNALS], 1):
        if s["smin"] == latest_smin and s["sym"] not in sent:
            msg = format_alert(s, idx)
            print("\n" + msg)
            send_telegram(msg)
            sent.add(s["sym"])
            fresh += 1

    state["sent"] = sorted(sent)
    save_state(state)
    elapsed = (datetime.now(IST) - scan_start).total_seconds()
    print(f"Done in {elapsed:.1f}s | Nifty: {latest_n:+.2f}% | Candidates: {len(candidates)} | Valid: {len(sigs)} | Failed: {failed} | Sent: {fresh}")


def main():
    now = datetime.now(IST)
    app_id = os.environ["FYERS_APP_ID"].strip()
    symbols = get_symbols()
    token = get_fyers_token(str(now.date()))

    if RUN_MODE != "loop" and "--loop" not in sys.argv:
        run_once(app_id, token, symbols)
        return

    print(f"VWAP C SHORT scanner started (LOOP mode, {len(symbols)} stocks, 09:25-12:00 IST)...")
    while True:
        now = datetime.now(IST)
        cur_min = now.hour * 60 + now.minute
        if cur_min > END_MIN + 2:
            print("12:00 IST done. Exiting.")
            break
        if cur_min >= START_MIN:
            try:
                run_once(app_id, token, symbols, now_dt=now)
            except Exception as e:
                print(f"Cycle error (retrying next bar): {e}")
        now = datetime.now(IST)
        sleep_s = max(5, 300 - ((now.minute % 5) * 60 + now.second) + 6)
        time.sleep(sleep_s)


if __name__ == "__main__":
    main()
