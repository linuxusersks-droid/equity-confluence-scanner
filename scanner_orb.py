"""
Standalone Live Scanner: 5m ORB Strict (Variant D) - Bug-Fixed & Fast Edition
- 100% self-contained: built-in Fyers v3 TOTP login + Telegram (no scanner.py needed)
- Trigger: cron-job.org se workflow_dispatch 09:18:30 IST par (best).
  GitHub cron UTC me chalta hai: 09:19 IST = 03:49 UTC -> '49 3 * * 1-5' (par aksar 5-15 min late chalta hai).
  Script auto-waits till 09:20:06 IST, scans 60 stocks in ~15-20s.
- Time guards: weekend skip, 09:18 se pehle skip, 09:50 ke baad skip (late run par purana setup nahi bhejega).
- Rules:
  1. First 5m candle (09:15-09:20) volume >= 2.0x of 14-day avg 09:15 volume (RVOL >= 2.0)
  2. Prev close > Rs 100, aur SL range 0.2% - 4.0%
  3. Green 9:15 candle -> LONG only (if Nifty > -0.2%)
     Red 9:15 candle   -> SHORT only (if Nifty < +0.2%)
  4. Top-5 stocks ranked by highest RVOL
  5. Entry: OR High (LONG) / OR Low (SHORT) | SL: opposite end | Exit: 3:15 PM EOD
"""
import base64
import hashlib
import html
import json
import os
import time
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
SEND_EMPTY = os.getenv("SEND_EMPTY", "1").strip() == "1"
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "3") or "3")
TEST_MODE = os.getenv("ORB_TEST", "").strip().lower() in ("1", "true", "yes")
LATEST_RUN_MIN = 9 * 60 + 50   # 09:50 ke baad run skip

DEFAULT_SYMBOLS = [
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
        try:
            resp = fyers.history(data=req)
            last_resp = resp
            if isinstance(resp, dict) and resp.get("s") == "ok" and resp.get("candles"):
                return prepare_df(resp["candles"])
        except Exception as e:
            last_resp = str(e)
        time.sleep(0.8 * (attempt + 1))
    print(f"  WARN {fy_sym}: fetch failed after 3 tries -> {last_resp}")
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
    close_915 = float(bar_915["close"].iloc[0])
    return (close_915 - prev_close) / prev_close * 100.0


def evaluate_orb(sym, df, today, nifty_chg):
    hist = df[df["date"] < today]
    tod = df[df["date"] == today].reset_index(drop=True)
    if hist.empty or tod.empty:
        return None

    bar_915 = tod[tod["smin"] == 555]
    if bar_915.empty:
        return None
    b = bar_915.iloc[0]

    # Prev close filter (> Rs 100)
    prev_close = float(hist.groupby("date")["close"].last().iloc[-1])
    if prev_close <= 100.0:
        return None

    # 14-day avg of 09:15 (first 5m candle) volume
    hist_915 = hist[hist["smin"] == 555].sort_values("date")
    if len(hist_915) < 5:
        return None
    avg14_v915 = float(hist_915["volume"].tail(14).mean())
    if avg14_v915 <= 0:
        return None

    o = float(b["open"])
    h = float(b["high"])
    l = float(b["low"])
    c = float(b["close"])
    v = float(b["volume"])

    rvol = v / avg14_v915
    if rvol < MIN_RVOL:
        return None

    # Candle direction + Nifty alignment filter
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

    # Live status check (agar breakout ya SL hit ho chuka ho)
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

    chg_pct = (c - prev_close) / prev_close * 100.0
    return dict(
        sym=sym,
        side=side,
        entry=round(entry, 2),
        sl=round(sl, 2),
        sl_pct=round(sl_pct, 2),
        rvol=round(rvol, 2),
        chg_pct=round(chg_pct, 2),
        status=status,
    )


def format_message(picks, today_str, nifty_chg, failed_count=0):
    warn = f"\n⚠️ <i>{failed_count} stocks fetch fail hue (check logs).</i>" if failed_count > 5 else ""
    if not picks:
        return (
            f"⚪ <b>5m ORB STRICT (D) — {today_str}</b>\n"
            f"📉 Nifty (09:20): <b>{nifty_chg:+.2f}%</b>\n"
            f"Aaj koi stock RVOL ≥ {MIN_RVOL}x + Nifty filter pass nahi hua. No trade.{warn}"
        )

    lines = [
        f"🚀 <b>5m ORB STRICT (D) — {today_str}</b>",
        f"📊 Nifty (09:20): <b>{nifty_chg:+.2f}%</b> | Top <b>{len(picks)}</b> Setups",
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


def get_symbols():
    if os.getenv("SYMBOLS"):
        return [s.strip().upper() for s in os.getenv("SYMBOLS").split(",") if s.strip()]
    if os.path.exists("symbols.txt"):
        with open("symbols.txt", encoding="utf-8") as f:
            return [s.strip().upper() for s in f if s.strip()]
    return DEFAULT_SYMBOLS


def wait_for_920_close():
    """Agar script 09:18-09:20:06 ke beech start ho, toh 09:20:06 IST tak wait karega."""
    now = datetime.now(IST)
    target = now.replace(hour=9, minute=20, second=6, microsecond=0)
    cur_min = now.hour * 60 + now.minute
    if cur_min < 558 and not TEST_MODE:  # 09:18 se pehle -> skip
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
    today = now.date()

    # ---- Time guards ----
    if now.weekday() >= 5 and not TEST_MODE:
        print("Weekend. Skip.")
        return
    if now.hour * 60 + now.minute > LATEST_RUN_MIN and not TEST_MODE:
        print(f"[{now.strftime('%H:%M:%S')}] 09:50 ke baad. Skip (late run).")
        return

    app_id = os.environ["FYERS_APP_ID"].strip()

    # Pre-authenticate BEFORE 09:20:06 wait so zero seconds wasted after candle close
    token = get_fyers_token(str(today))

    now = wait_for_920_close()
    if now is None:
        return
    today = now.date()

    fyers_main = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
    print(f"[{now.strftime('%H:%M:%S')}] Scanning 5m ORB Strict (D) for {today}...")

    # Nifty 09:15 bar fetch (1 retry after 5s in case Fyers candle publish lags 2-3s)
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
        send_telegram("⚠️ ORB: Nifty 09:15 candle nahi mila (holiday ya data delay). Aaj scan skip.")
        return

    symbols = get_symbols()
    scan_now = datetime.now(IST)

    def _scan_one(sym):
        fy = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")
        time.sleep(0.12)
        df = fetch_5m(fy, f"NSE:{sym}-EQ", scan_now)
        if df is None or df.empty:
            return sym, None, True
        return sym, evaluate_orb(sym, df, today, nifty_chg), False

    picks = []
    failed = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = [ex.submit(_scan_one, s) for s in symbols]
        for fut in as_completed(futs):
            sym, res, is_fail = fut.result()
            if is_fail:
                failed += 1
            elif res is not None:
                picks.append(res)

    picks.sort(key=lambda x: -x["rvol"])
    top_picks = picks[:TOP_N]

    msg = format_message(top_picks, str(today), nifty_chg, failed_count=failed)
    print("\n" + msg)
    if top_picks or SEND_EMPTY:
        send_telegram(msg)
    print(f"Done in {(datetime.now(IST) - scan_now).total_seconds():.1f}s | Nifty(9:20): {nifty_chg:+.2f}% | Qualified: {len(picks)} | Failed: {failed}")


if __name__ == "__main__":
    main()
