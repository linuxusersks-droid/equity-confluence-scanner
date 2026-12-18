import base64
import hashlib
import html
import math
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pandas as pd
import pyotp
import requests

IST = timezone(timedelta(hours=5, minutes=30))
COLS = ["ts", "open", "high", "low", "close", "volume"]

CAPITAL = float(os.getenv("CAPITAL", "27000") or "27000")
RISK_RS = float(os.getenv("RISK_RS", "500") or "500")
MIS_LEV = float(os.getenv("MIS_LEV", "5.0") or "5.0")
NF_MAX = float(os.getenv("NF_MAX", "0.20") or "0.20")
NF_5D_DOWN_GATE = os.getenv("NF_5D_DOWN_GATE", "1").strip() == "1"  # V9 A8 Gate
MIN_RVOL5 = float(os.getenv("MIN_RVOL5", "2.0") or "2.0")
MIN_BODY = float(os.getenv("MIN_BODY", "0.45") or "0.45")
MIN_SL_PCT = float(os.getenv("MIN_SL_PCT", "0.40") or "0.40")
MAX_SL_PCT = float(os.getenv("MAX_SL_PCT", "3.50") or "3.50")
MAX_TRADES = int(os.getenv("MAX_TRADES", "3") or "3")
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "35") or "35")
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "0.40") or "0.40")
LATE_CUTOFF_MIN = int(os.getenv("LATE_CUTOFF_MIN", "580") or "580")  # 09:40 IST
USE_LIVE_FUNDS = os.getenv("USE_LIVE_FUNDS", "1").strip() == "1"
SEND_TG = os.getenv("SEND_TG", "1").strip() == "1"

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

RATE_LIMIT_HITS = 0
MAX_RATE_LIMIT_HITS = 2


def nse_tick_size(price):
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


def tick_round(price, mode="nearest"):
    tick = nse_tick_size(price)
    units = float(price) / tick
    if mode == "up":
        return round(math.ceil(units - 1e-9) * tick, 2)
    if mode == "down":
        return round(math.floor(units + 1e-9) * tick, 2)
    return round(round(units) * tick, 2)


def _is_rate_limited(resp):
    if not isinstance(resp, dict):
        return False
    code = resp.get("code")
    msg = str(resp.get("message") or "").lower()
    return (code in (429, -429)) or ("rate limit" in msg) or ("too many" in msg)


def send_telegram(msg):
    if not SEND_TG:
        print("[TG disabled]\n" + msg)
        return
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[TG secrets missing]\n" + msg)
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
    env_redir = os.getenv("FYERS_REDIRECT_URI", "").strip()
    redirs = [env_redir] if env_redir else [
        "https://trade.fyers.in/api-login/redirect-uri/index.html",
        "https://www.google.com",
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
        raise RuntimeError(f"Fyers auth_code failed (set FYERS_REDIRECT_URI secret if custom): {last_err}")

    app_hash = hashlib.sha256(f"{app_id}:{secret_key}".encode()).hexdigest()
    r5 = _safe_json(
        s.post("https://api-t1.fyers.in/api/v3/validate-authcode", json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code}, timeout=20),
        "Fyers validate-authcode",
    )
    token = r5.get("access_token")
    if not token:
        raise RuntimeError(f"Fyers token exchange failed: {r5}")
    return token


def get_available_margin(fyers):
    if not USE_LIVE_FUNDS:
        return CAPITAL, False
    try:
        time.sleep(REQUEST_DELAY)
        resp = fyers.funds()
        if isinstance(resp, dict) and resp.get("s") == "ok":
            for item in (resp.get("fund_limit") or []):
                title = str(item.get("title") or "").strip().lower()
                if item.get("id") == 10 or title == "available balance":
                    avail = float(item.get("equityAmount") or 0.0)
                    if avail >= 1000.0:
                        return avail, True
                    break
    except Exception as e:
        print(f"Live funds fetch skipped (using CAPITAL fallback): {e}")
    return CAPITAL, False


def fetch_ltps(fyers, syms):
    if not syms or RATE_LIMIT_HITS >= MAX_RATE_LIMIT_HITS:
        return {}
    try:
        time.sleep(REQUEST_DELAY)
        fy_syms = ",".join(f"NSE:{s}-EQ" for s in syms)
        resp = fyers.quotes(data={"symbols": fy_syms})
        out = {}
        if isinstance(resp, dict) and resp.get("s") == "ok":
            for item in (resp.get("d") or []):
                v = item.get("v") or {}
                lp = v.get("lp")
                n = str(item.get("n") or "")
                if lp is not None and n.startswith("NSE:") and n.endswith("-EQ"):
                    sym = n[4:-3]
                    out[sym] = float(lp)
        return out
    except Exception as e:
        print(f"LTP quotes fetch skipped: {e}")
        return {}


def fetch_5m(fyers, fy_sym, now_ist, lookback_days=LOOKBACK_DAYS):
    global RATE_LIMIT_HITS
    if RATE_LIMIT_HITS >= MAX_RATE_LIMIT_HITS:
        return None, "rate_limit"

    start_dt = now_ist - timedelta(days=lookback_days)
    req = {
        "symbol": fy_sym,
        "resolution": "5",
        "date_format": "0",
        "range_from": str(int(start_dt.timestamp())),
        "range_to": str(int(now_ist.timestamp())),
        "cont_flag": "1",
    }
    for attempt in range(2):
        time.sleep(REQUEST_DELAY)
        try:
            resp = fyers.history(data=req)
            if isinstance(resp, dict) and resp.get("s") == "ok":
                candles = resp.get("candles") or []
                if not candles:
                    return None, "no_data"
                df = pd.DataFrame(candles, columns=COLS).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
                return df, "ok"
            if isinstance(resp, dict) and resp.get("s") == "no_data":
                return None, "no_data"
            if _is_rate_limited(resp):
                RATE_LIMIT_HITS += 1
                print(f"[429 RATE LIMIT #{RATE_LIMIT_HITS}] {fy_sym}: {resp}")
                if RATE_LIMIT_HITS >= MAX_RATE_LIMIT_HITS:
                    return None, "rate_limit"
                time.sleep(6.0 * (attempt + 1))
                continue
            print(f"Fyers history non-ok for {fy_sym}: {resp}")
        except Exception as e:
            print(f"Fyers history error for {fy_sym}: {e}")
        if attempt == 0:
            time.sleep(1.5)
    return None, "error"


def prepare_bars(raw_df):
    if raw_df is None or raw_df.empty:
        return None
    df = raw_df[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    return df if not df.empty else None


def resolve_target_date_and_nifty(fyers, is_scheduled):
    cur = datetime.now(IST)
    today = cur.date()

    # Wait until 09:20:15 IST using fresh clock (after Fyers token login)
    if cur.weekday() < 5 and cur.hour == 9 and (18 <= cur.minute <= 19 or (cur.minute == 20 and cur.second < 15)):
        target_t = cur.replace(hour=9, minute=20, second=15, microsecond=0)
        wait_s = max(0.0, (target_t - cur).total_seconds())
        if wait_s > 0:
            print(f"Waiting {wait_s:.1f}s for 09:15-09:20 candle close...")
            time.sleep(wait_s)

    post_now = datetime.now(IST)
    in_live_window = (post_now.weekday() < 5 and post_now.hour == 9 and 18 <= post_now.minute <= 28)
    max_tries = 4 if (is_scheduled and in_live_window) else 1

    ndf = None
    for attempt in range(max_tries):
        raw, status = fetch_5m(fyers, "NSE:NIFTY50-INDEX", datetime.now(IST), lookback_days=25)
        ndf = prepare_bars(raw)
        if ndf is not None:
            today_bars = ndf[ndf["date"] == today]
            if not today_bars.empty and (today_bars["smin"] == 555).any():
                break
        if status == "rate_limit":
            raise RuntimeError("Fyers rate limit hit while fetching NSE:NIFTY50-INDEX.")
        if attempt < max_tries - 1:
            print(f"09:15 Nifty bar not ready yet (attempt {attempt + 1}/{max_tries}), retrying in 10s...")
            time.sleep(10)

    if ndf is None:
        raise RuntimeError("Failed to fetch NSE:NIFTY50-INDEX 5m data from Fyers.")

    check_now = datetime.now(IST)
    today_ready = (check_now.hour > 9) or (check_now.hour == 9 and check_now.minute >= 20)
    valid_dates = sorted(ndf.loc[ndf["smin"] == 555, "date"].unique().tolist())
    if not today_ready:
        valid_dates = [d for d in valid_dates if d < today]

    if not valid_dates:
        raise RuntimeError("No completed 09:15 Nifty bars found in recent history.")

    if today in valid_dates:
        target_date = today
        mode_tag = "LIVE 09:20 SCAN" if (check_now.hour < 11) else f"TEST SCAN ({today})"
    else:
        if is_scheduled:
            return None, None, "HOLIDAY"
        target_date = valid_dates[-1]
        mode_tag = f"MANUAL TEST ({target_date})"

    prev_dates = sorted([d for d in ndf["date"].unique().tolist() if d < target_date])
    if len(prev_dates) < 5:
        raise RuntimeError(f"Need >=5 prior Nifty trading days for A8 check, got {len(prev_dates)}.")

    daily_closes = [float(ndf.loc[ndf["date"] == d, "close"].iloc[-1]) for d in prev_dates]
    prev_close = daily_closes[-1]
    close_5d_ago = daily_closes[-5]
    nf_5d_chg = (prev_close - close_5d_ago) / close_5d_ago * 100.0
    nf_5d_down = prev_close < close_5d_ago

    t_row = ndf[(ndf["date"] == target_date) & (ndf["smin"] == 555)]
    n_0920 = float(t_row["close"].iloc[-1])
    n_chg = (n_0920 - prev_close) / prev_close * 100.0

    nf_info = {
        "n_0920": n_0920,
        "n_chg": n_chg,
        "prev_close": prev_close,
        "close_5d_ago": close_5d_ago,
        "nf_5d_chg": nf_5d_chg,
        "nf_5d_down": nf_5d_down,
    }
    return target_date, nf_info, mode_tag


def has_target_5m_bar(df, target_date):
    if df is None or df.empty:
        return False
    sub = df[(df["date"] == target_date) & (df["smin"] == 555)]
    return not sub.empty


def evaluate_stock(sym, df, target_date):
    if not has_target_5m_bar(df, target_date):
        return None
    t_row = df[(df["date"] == target_date) & (df["smin"] == 555)].iloc[0]

    hist = df[df["date"] < target_date]
    if hist.empty:
        return None

    daily_close = hist.groupby("date")["close"].last().sort_index()
    if len(daily_close) < 5:
        return None
    prev_close = float(daily_close.iloc[-1])
    if prev_close <= 100.0:
        return None

    v5_hist = hist[hist["smin"] == 555].groupby("date")["volume"].first().sort_index()
    if len(v5_hist) < 5:
        return None
    v5_avg = float(v5_hist.tail(14).mean())
    if pd.isna(v5_avg) or v5_avg <= 0:
        return None

    op = float(t_row["open"])
    hi = float(t_row["high"])
    lo = float(t_row["low"])
    cl = float(t_row["close"])
    rng = hi - lo
    if rng <= 0 or cl >= op:
        return None

    body_ratio = (op - cl) / rng
    if body_ratio < MIN_BODY:
        return None

    rvol5 = float(t_row["volume"]) / v5_avg
    if rvol5 < MIN_RVOL5:
        return None

    entry = tick_round(lo, "down")
    sl = tick_round(hi, "up")
    if sl <= entry:
        return None

    sl_pct = (sl - entry) / entry * 100.0
    if not (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
        return None

    tick = nse_tick_size(entry)
    limit_px = tick_round(entry - max(tick, entry * 0.0005), "down")
    chg_920 = (cl - prev_close) / prev_close * 100.0

    return dict(
        sym=sym,
        entry=entry,
        limit_px=limit_px,
        sl=sl,
        sl_pct=round(sl_pct, 2),
        rvol5=round(rvol5, 2),
        body_pct=int(round(body_ratio * 100)),
        chg_920=round(chg_920, 2),
    )


def size_candidates(cands, avail_margin):
    ranked = sorted(cands, key=lambda x: -x["rvol5"])
    used_margin = 0.0
    sized = []
    skipped = []

    for item in ranked:
        if len(sized) >= MAX_TRADES:
            break
        risk_per_share = item["sl"] - item["entry"]
        if risk_per_share <= 0:
            continue

        raw_qty = int(RISK_RS / risk_per_share)
        if raw_qty < 1:
            if risk_per_share <= RISK_RS * 1.15:
                ideal_qty = 1
            else:
                skipped.append(f"{item['sym']} (1-sh SL ₹{risk_per_share:.0f} > ₹{int(RISK_RS)})")
                continue
        else:
            ideal_qty = raw_qty

        rem_margin = max(0.0, avail_margin - used_margin)
        max_qty = int((rem_margin * MIS_LEV) / item["entry"])
        if max_qty < 1:
            skipped.append(f"{item['sym']} (margin left ₹{int(rem_margin):,})")
            continue

        qty = min(max_qty, ideal_qty)
        req_margin = (item["entry"] * qty) / MIS_LEV
        used_margin += req_margin
        out = dict(item)
        out["qty"] = qty
        out["req_margin"] = int(round(req_margin))
        out["max_risk"] = int(round(qty * risk_per_share))
        sized.append(out)

    return sized, skipped


def main():
    from fyers_apiv3 import fyersModel

    start_ist = datetime.now(IST)
    gh_event = os.getenv("GITHUB_EVENT_NAME", "").strip()
    start_smin = start_ist.hour * 60 + start_ist.minute
    is_scheduled = (gh_event == "schedule") or (start_ist.weekday() < 5 and 558 <= start_smin <= 568)

    if gh_event == "schedule" and start_ist.weekday() < 5 and start_smin > LATE_CUTOFF_MIN:
        msg = (
            f"⚠️ <b>ORB5_PRO SHORT (A8) — LATE RUN SKIPPED</b>\n"
            f"🕒 Triggered at <code>{start_ist.strftime('%H:%M IST')}</code> (cutoff 09:40 IST).\n"
            f"<i>Skipped to avoid stale 09:20 triggers.</i>"
        )
        print(msg)
        send_telegram(msg)
        return

    try:
        app_id = os.environ["FYERS_APP_ID"].strip()
        token = get_fyers_token()
        fyers = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")

        target_date, nf_info, mode_tag = resolve_target_date_and_nifty(fyers, is_scheduled)
        if mode_tag == "HOLIDAY":
            now_str = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
            msg = (
                f"⚠️ <b>ORB5_PRO SHORT (A8) — SCAN SKIPPED</b>\n"
                f"🕒 <code>{now_str}</code>\n"
                f"09:15 Nifty bar not available (NSE Holiday or Fyers feed lag)."
            )
            print(msg)
            send_telegram(msg)
            return

        n_0920 = nf_info["n_0920"]
        n_chg = nf_info["n_chg"]
        nf_5d_chg = nf_info["nf_5d_chg"]
        nf_5d_down = nf_info["nf_5d_down"]

        print(
            f"[{mode_tag}] Date: {target_date} | Nifty 09:20: {n_0920:.2f} ({n_chg:+.2f}%) | "
            f"Nifty 5D: {nf_5d_chg:+.2f}% ({'DOWN' if nf_5d_down else 'UP'})"
        )

        # Gate 1: V9 A8 — Nifty 5-Day Downtrend
        if NF_5D_DOWN_GATE and not nf_5d_down:
            msg = (
                f"🔴 <b>ORB5_PRO SHORT (A8) — {html.escape(mode_tag)}</b>\n"
                f"📅 Date: <code>{target_date}</code>\n"
                f"📊 Nifty 50 (09:20): <b>{n_0920:,.2f} ({n_chg:+.2f}%)</b>\n"
                f"📈 Nifty 5-Day Trend: <b>{nf_5d_chg:+.2f}% (UP)</b>\n"
                f"⛔ <b>NO TRADE (A8 Gate)</b> — Nifty is NOT in 5-day downtrend.\n"
                f"<i>Protecting capital from bull-regime V-shaped short traps.</i>"
            )
            print("NO TRADE: A8 Nifty 5-day downtrend gate not met.")
            send_telegram(msg)
            return

        # Gate 2: Intraday Nifty < +0.20%
        if n_chg >= NF_MAX:
            msg = (
                f"🔴 <b>ORB5_PRO SHORT (A8) — {html.escape(mode_tag)}</b>\n"
                f"📅 Date: <code>{target_date}</code>\n"
                f"📊 Nifty 50 (09:20): <b>{n_0920:,.2f} ({n_chg:+.2f}%)</b>\n"
                f"📉 Nifty 5-Day Trend: <b>{nf_5d_chg:+.2f}% (DOWN)</b> ✅\n"
                f"⛔ <b>NO TRADE</b> — Nifty &gt;= +{NF_MAX:.2f}% intraday gate."
            )
            print("NO TRADE: Nifty intraday filter not met.")
            send_telegram(msg)
            return

        avail_margin, is_live_bal = get_available_margin(fyers)
        bal_label = f"Live Avl ₹{int(avail_margin):,}" if is_live_bal else f"Cap ₹{int(avail_margin):,}"

        total_universe = len(UNIVERSE_60)
        cands = []
        scanned = 0
        missing_bar_syms = []
        api_fail = 0
        rate_aborted = False

        now_scan = datetime.now(IST)
        is_live_today = (target_date == now_scan.date()) and (now_scan.hour == 9 and now_scan.minute <= 28)

        for sym in UNIVERSE_60:
            raw, status = fetch_5m(fyers, f"NSE:{sym}-EQ", datetime.now(IST), lookback_days=LOOKBACK_DAYS)
            if status == "rate_limit":
                rate_aborted = True
                api_fail += 1
                break
            df = prepare_bars(raw)
            if df is None:
                api_fail += 1
                continue
            if not has_target_5m_bar(df, target_date):
                missing_bar_syms.append(sym)
                continue
            scanned += 1
            res = evaluate_stock(sym, df, target_date)
            if res is not None:
                cands.append(res)

        still_missing = 0
        if missing_bar_syms and is_live_today and not rate_aborted:
            print(f"{len(missing_bar_syms)} stocks missing 09:15 bar on pass 1; waiting 5s before batch retry...")
            time.sleep(5)
            for sym in missing_bar_syms:
                raw, status = fetch_5m(fyers, f"NSE:{sym}-EQ", datetime.now(IST), lookback_days=LOOKBACK_DAYS)
                if status == "rate_limit":
                    rate_aborted = True
                    api_fail += 1
                    break
                df = prepare_bars(raw)
                if df is None:
                    api_fail += 1
                    continue
                if not has_target_5m_bar(df, target_date):
                    still_missing += 1
                    continue
                scanned += 1
                res = evaluate_stock(sym, df, target_date)
                if res is not None:
                    cands.append(res)
        else:
            still_missing = len(missing_bar_syms)

        scan_note = f"{scanned}/{total_universe}"
        if still_missing or api_fail:
            scan_note += f" (missing_bar={still_missing}, api_err={api_fail})"
        if rate_aborted:
            scan_note += " [429-STOP]"

        print(f"Scanned {scan_note} | Qualified: {len(cands)}")
        picks, skipped = size_candidates(cands, avail_margin)
        header_warn = "⚠️ <b>PARTIAL SCAN (429 Rate Limit Hit)</b>\n" if rate_aborted else ""

        if not picks:
            extra = f"\n⚠️ Skipped (risk/margin): {html.escape(', '.join(skipped))}" if skipped else ""
            msg = (
                f"{header_warn}"
                f"🔴 <b>ORB5_PRO SHORT (A8) — {html.escape(mode_tag)}</b>\n"
                f"📅 Date: <code>{target_date}</code>\n"
                f"📊 Nifty: <b>{n_chg:+.2f}%</b> | 5D: <b>{nf_5d_chg:+.2f}%</b> ✅\n"
                f"🔎 Scanned: {html.escape(scan_note)}\n"
                f"⚪ <b>NO TRADE</b> — 0 stocks passed (RVOL &gt;= {MIN_RVOL5}x, Body &gt;= {int(MIN_BODY*100)}%).{extra}"
            )
            send_telegram(msg)
            return

        ltp_map = fetch_ltps(fyers, [p["sym"] for p in picks]) if mode_tag.startswith("LIVE") else {}

        lines = []
        if header_warn:
            lines.append(header_warn.strip())
        lines.extend([
            f"🔴 <b>ORB5_PRO SHORT (A8 + VWAP11A) — {html.escape(mode_tag)}</b>",
            f"📅 Date: <code>{target_date}</code> | Nifty: <b>{n_chg:+.2f}%</b> | 5D: <b>{nf_5d_chg:+.2f}%</b> ✅",
            f"🔎 Scanned: {html.escape(scan_note)}",
            f"💰 Sizing: Risk <b>₹{int(RISK_RS)}</b> | {html.escape(bal_label)} (5x est.)",
            "━━━━━━━━━━━━━━━━━━━━",
        ])
        for idx, p in enumerate(picks, 1):
            safe_sym = html.escape(p["sym"])
            ltp = ltp_map.get(p["sym"])
            ltp_line = ""
            if ltp is not None:
                if ltp <= p["entry"]:
                    ltp_line = f"\n   • ⚡ <b>LTP {ltp:.2f} &lt;= Trigger</b> (Already crossed — use Limit/Market, not SL-Trigger)"
                else:
                    ltp_line = f"\n   • ⏳ LTP: <code>{ltp:.2f}</code> (Pending SELL SL-Trigger)"
            lines.append(
                f"<b>{idx}. {safe_sym}</b> (RVOL <b>{p['rvol5']}x</b> | Body {p['body_pct']}% | 9:20: {p['chg_920']:+.2f}%)\n"
                f"   • <b>SELL Trigger:</b> <code>{p['entry']:.2f}</code>  (Limit: <code>{p['limit_px']:.2f}</code>)\n"
                f"   • <b>Stop-Loss:</b> <code>{p['sl']:.2f}</code>  (+{p['sl_pct']:.2f}%)\n"
                f"   • <b>Qty:</b> <b>{p['qty']}</b> | Est. Margin: <b>₹{p['req_margin']:,}</b> | Risk: ₹{p['max_risk']}"
                f"{ltp_line}"
            )
        if skipped:
            lines.append(f"⚠️ <i>Skipped: {html.escape(', '.join(skipped))}</i>")
        lines.extend([
            "━━━━━━━━━━━━━━━━━━━━",
            "⏰ <b>Cutoff:</b> Cancel untriggered at <b>10:30 AM</b>",
            "📉 <b>V7 Exit:</b> After <b>11:00 AM</b>, exit if <b>2 consecutive 5m bars close above Session VWAP (hlc3)</b>",
            "🏁 <b>Final EOD:</b> Square-off at <b>03:12 PM</b> (avoid 03:20 RMS penalty)",
        ])
        msg = "\n".join(lines)
        print(msg)
        send_telegram(msg)

    except Exception as e:
        err_txt = html.escape(str(e)[:300])
        send_telegram(f"❌ <b>ORB5_PRO SHORT (A8) Scanner Error</b>\n<code>{err_txt}</code>")
        raise


if __name__ == "__main__":
    main()
