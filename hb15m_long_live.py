import base64
import hashlib
import html
import math
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pyotp
import requests

IST = timezone(timedelta(hours=5, minutes=30))
COLS = ["ts", "open", "high", "low", "close", "volume"]

CAPITAL = float(os.getenv("CAPITAL", "27000") or "27000")
RISK_RS = float(os.getenv("RISK_RS", "250") or "250")
MIS_LEV = float(os.getenv("MIS_LEV", "5.0") or "5.0")
NF_MIN = float(os.getenv("NF_MIN", "0.10") or "0.10")
MIN_ATR_PCT = float(os.getenv("MIN_ATR_PCT", "2.2") or "2.2")
MIN_RVOL15 = float(os.getenv("MIN_RVOL15", "2.0") or "2.0")
MIN_BODY = float(os.getenv("MIN_BODY", "0.45") or "0.45")
MIN_SL_PCT = float(os.getenv("MIN_SL_PCT", "0.75") or "0.75")
MAX_SL_PCT = float(os.getenv("MAX_SL_PCT", "3.50") or "3.50")
MAX_TRADES = int(os.getenv("MAX_TRADES", "3") or "3")
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "40") or "40")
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


def nse_tick_size(price):
    p = float(price)
    if p < 250.0:
        return 0.01
    if p < 1000.0:
        return 0.05
    if p < 2500.0:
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
    redirs = [env_redir] if env_redir else []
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


def fetch_5m(fyers, fy_sym, now_ist, lookback_days=LOOKBACK_DAYS):
    start_dt = now_ist - timedelta(days=lookback_days)
    req = {
        "symbol": fy_sym,
        "resolution": "5",
        "date_format": "0",
        "range_from": str(int(start_dt.timestamp())),
        "range_to": str(int(now_ist.timestamp())),
        "cont_flag": "1",
    }
    for attempt in range(3):
        time.sleep(0.28)
        try:
            resp = fyers.history(data=req)
            if isinstance(resp, dict) and resp.get("s") == "ok":
                candles = resp.get("candles") or []
                if not candles:
                    return None
                return pd.DataFrame(candles, columns=COLS).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
            if isinstance(resp, dict) and resp.get("s") == "no_data":
                return None
        except Exception:
            pass
        time.sleep(0.8 * (attempt + 1))
    return None


def prepare_bars(raw_df):
    if raw_df is None or raw_df.empty:
        return None
    df = raw_df[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    return df if not df.empty else None


def resolve_target_date_and_nifty(fyers, now_ist, is_scheduled):
    today = now_ist.date()

    # Wait briefly if triggered right at 09:29:xx-09:30:12 IST so 09:25 candle finalizes
    if now_ist.weekday() < 5 and now_ist.hour == 9 and (now_ist.minute == 29 or (now_ist.minute == 30 and now_ist.second < 12)):
        target_t = now_ist.replace(hour=9, minute=30, second=12, microsecond=0)
        wait_s = max(0.0, (target_t - now_ist).total_seconds())
        if wait_s > 0:
            print(f"Waiting {wait_s:.1f}s for 09:25-09:30 candle close...")
            time.sleep(wait_s)

    post_now = datetime.now(IST)
    in_live_window = (post_now.weekday() < 5 and post_now.hour == 9 and 29 <= post_now.minute <= 38)
    max_tries = 4 if (is_scheduled and in_live_window) else 1

    ndf = None
    for attempt in range(max_tries):
        cur_now = datetime.now(IST)
        raw = fetch_5m(fyers, "NSE:NIFTY50-INDEX", cur_now, lookback_days=15)
        ndf = prepare_bars(raw)
        if ndf is not None:
            today_bars = ndf[ndf["date"] == today]
            if not today_bars.empty and (today_bars["smin"] == 565).any():
                break
        if attempt < max_tries - 1:
            print(f"09:25 Nifty bar not ready yet (attempt {attempt + 1}/{max_tries}), retrying in 15s...")
            time.sleep(15)

    if ndf is None:
        raise RuntimeError("Failed to fetch NSE:NIFTY50-INDEX 5m data from Fyers.")

    # Exclude today if manually run before 09:30 AM IST (09:25 candle still forming)
    check_now = datetime.now(IST)
    today_ready = (check_now.hour > 9) or (check_now.hour == 9 and check_now.minute >= 30)
    valid_dates = sorted(ndf.loc[ndf["smin"] == 565, "date"].unique().tolist())
    if not today_ready:
        valid_dates = [d for d in valid_dates if d < today]

    if not valid_dates:
        raise RuntimeError("No completed 09:25 Nifty bars found in recent history.")

    if today in valid_dates:
        target_date = today
        mode_tag = "LIVE 09:30 SCAN" if (check_now.hour < 11) else f"TEST SCAN ({today})"
    else:
        if is_scheduled:
            return None, None, None, "HOLIDAY"
        target_date = valid_dates[-1]
        mode_tag = f"MANUAL TEST ({target_date})"

    prev_dates = sorted([d for d in ndf["date"].unique().tolist() if d < target_date])
    if not prev_dates:
        raise RuntimeError(f"No previous trading day found before {target_date}.")
    prev_date = prev_dates[-1]

    prev_close = float(ndf.loc[ndf["date"] == prev_date, "close"].iloc[-1])
    t_row = ndf[(ndf["date"] == target_date) & (ndf["smin"] == 565)]
    n_0930 = float(t_row["close"].iloc[-1])
    n_chg = (n_0930 - prev_close) / prev_close * 100.0

    return target_date, n_chg, n_0930, mode_tag


def evaluate_stock(sym, df, target_date):
    if df is None or df.empty:
        return None
    tdf = df[df["date"] == target_date].sort_values("smin").reset_index(drop=True)
    if tdf.empty or int(tdf["smin"].iloc[0]) != 555:
        return None
    matches = np.where(tdf["smin"].to_numpy(dtype=int) == 565)[0]
    if len(matches) == 0:
        return None
    i_end = int(matches[0])

    hist = df[df["date"] < target_date]
    if hist.empty:
        return None

    daily = hist.groupby("date").agg(
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
    ).sort_index()
    if len(daily) < 7:
        return None

    prev_close = float(daily["d_close"].iloc[-1])
    if prev_close <= 100.0:
        return None

    prev_c_shift = daily["d_close"].shift(1)
    tr = pd.concat([
        daily["d_high"] - daily["d_low"],
        (daily["d_high"] - prev_c_shift).abs(),
        (daily["d_low"] - prev_c_shift).abs(),
    ], axis=1).max(axis=1)
    atr14 = float(tr.tail(14).mean())
    if pd.isna(atr14) or atr14 <= 0:
        return None

    atr_pct = (atr14 / prev_close) * 100.0
    if atr_pct < MIN_ATR_PCT:
        return None

    v15_hist = hist[hist["smin"] <= 565].groupby("date")["volume"].sum().sort_index()
    if len(v15_hist) < 5:
        return None
    v15_avg = float(v15_hist.tail(14).mean())
    if pd.isna(v15_avg) or v15_avg <= 0:
        return None

    o = tdf["open"].to_numpy(dtype=float)
    h = tdf["high"].to_numpy(dtype=float)
    l = tdf["low"].to_numpy(dtype=float)
    c = tdf["close"].to_numpy(dtype=float)
    v = tdf["volume"].to_numpy(dtype=float)

    or_o = float(o[0])
    or_c = float(c[i_end])
    or_h = float(np.max(h[:i_end + 1]))
    or_l = float(np.min(l[:i_end + 1]))
    or_rng = or_h - or_l
    if or_rng <= 0 or or_c <= or_o:
        return None

    body_ratio = (or_c - or_o) / or_rng
    if body_ratio < MIN_BODY:
        return None

    rvol15 = float(np.sum(v[:i_end + 1])) / v15_avg
    if rvol15 < MIN_RVOL15:
        return None

    entry = tick_round(or_h, "up")
    raw_sl = max(or_l, entry - 0.55 * atr14)
    sl = tick_round(raw_sl, "down")
    if sl >= entry:
        return None

    sl_pct = (entry - sl) / entry * 100.0
    if not (MIN_SL_PCT <= sl_pct <= MAX_SL_PCT):
        return None

    tick = nse_tick_size(entry)
    limit_px = tick_round(entry + max(tick, entry * 0.0005), "up")
    return dict(
        sym=sym,
        entry=entry,
        limit_px=limit_px,
        sl=sl,
        sl_pct=round(sl_pct, 2),
        rvol15=round(rvol15, 2),
        atr_pct=round(atr_pct, 2),
        body_pct=int(round(body_ratio * 100)),
    )


def size_candidates(cands):
    cands = sorted(cands, key=lambda x: -x["rvol15"])[:MAX_TRADES]
    used_margin = 0.0
    sized = []
    for item in cands:
        risk_per_share = item["entry"] - item["sl"]
        rem_margin = max(0.0, CAPITAL - used_margin)
        max_qty = int((rem_margin * MIS_LEV) / item["entry"])
        if max_qty < 1:
            continue
        qty = min(max_qty, max(1, int(RISK_RS / risk_per_share)))
        req_margin = (item["entry"] * qty) / MIS_LEV
        used_margin += req_margin
        out = dict(item)
        out["qty"] = qty
        out["req_margin"] = int(round(req_margin))
        out["max_risk"] = int(round(qty * risk_per_share))
        sized.append(out)
    return sized


def main():
    from fyers_apiv3 import fyersModel

    now_ist = datetime.now(IST)
    is_scheduled = (
        os.getenv("GITHUB_EVENT_NAME", "").strip() == "schedule"
        or (now_ist.weekday() < 5 and now_ist.hour == 9 and 29 <= now_ist.minute <= 38)
    )

    try:
        app_id = os.environ["FYERS_APP_ID"].strip()
        token = get_fyers_token()
        fyers = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")

        target_date, n_chg, n_0930, mode_tag = resolve_target_date_and_nifty(fyers, now_ist, is_scheduled)
        if mode_tag == "HOLIDAY":
            print(f"[{now_ist.strftime('%Y-%m-%d %H:%M IST')}] NSE Holiday / No 09:25 Nifty candle today. Exiting cleanly.")
            return

        print(f"[{mode_tag}] Date: {target_date} | Nifty50 09:30: {n_0930:.2f} ({n_chg:+.2f}%) | Gate >= +{NF_MIN:.2f}%")

        if n_chg < NF_MIN:
            msg = (
                f"🟢 <b>HB_15M LONG — {html.escape(mode_tag)}</b>\n"
                f"📅 Date: <code>{target_date}</code>\n"
                f"📊 Nifty 50 (09:30): <b>{n_0930:,.2f} ({n_chg:+.2f}%)</b>\n"
                f"⛔ <b>NO TRADE</b> — Nifty &lt; +{NF_MIN:.2f}% bullish gate.\n"
                f"<i>Focus only on 09:20 ORB5_PRO SHORT if active.</i>"
            )
            print("NO TRADE: Nifty filter not met.")
            send_telegram(msg)
            return

        cands = []
        scanned = 0
        failed = 0
        now_scan = datetime.now(IST)
        is_live_today = (target_date == now_scan.date()) and (now_scan.hour == 9 and now_scan.minute <= 35)

        for sym in UNIVERSE_60:
            raw = fetch_5m(fyers, f"NSE:{sym}-EQ", datetime.now(IST), lookback_days=LOOKBACK_DAYS)
            df = prepare_bars(raw)
            if df is not None and is_live_today:
                t_sub = df[df["date"] == target_date]
                if t_sub.empty or not (t_sub["smin"] == 565).any():
                    time.sleep(1.5)
                    raw = fetch_5m(fyers, f"NSE:{sym}-EQ", datetime.now(IST), lookback_days=LOOKBACK_DAYS)
                    df = prepare_bars(raw)
            if df is None:
                failed += 1
                continue
            scanned += 1
            res = evaluate_stock(sym, df, target_date)
            if res is not None:
                cands.append(res)

        print(f"Scanned {scanned}/60 stocks (failed={failed}) | Qualified: {len(cands)}")
        picks = size_candidates(cands)

        if not picks:
            msg = (
                f"🟢 <b>HB_15M LONG — {html.escape(mode_tag)}</b>\n"
                f"📅 Date: <code>{target_date}</code>\n"
                f"📊 Nifty 50 (09:30): <b>{n_0930:,.2f} ({n_chg:+.2f}%)</b> ✅\n"
                f"🔎 Scanned: {scanned}/60 stocks\n"
                f"⚪ <b>NO TRADE</b> — 0 High-Beta stocks passed (ATR% &gt;= {MIN_ATR_PCT}%, RVOL &gt;= {MIN_RVOL15}x, Body &gt;= {int(MIN_BODY*100)}%)."
            )
            send_telegram(msg)
            return

        lines = [
            f"🚀 <b>HB_15M LONG (V10) — {html.escape(mode_tag)}</b>",
            f"📅 Date: <code>{target_date}</code> | Nifty: <b>{n_chg:+.2f}%</b> ✅",
            f"💰 Sizing: Risk <b>₹{int(RISK_RS)}</b> | Cap ₹{int(CAPITAL):,} (5x MIS)",
            "━━━━━━━━━━━━━━━━━━━━",
        ]
        for idx, p in enumerate(picks, 1):
            safe_sym = html.escape(p["sym"])
            lines.append(
                f"<b>{idx}. {safe_sym}</b> (RVOL <b>{p['rvol15']}x</b> | ATR {p['atr_pct']}% | Body {p['body_pct']}%)\n"
                f"   • <b>BUY Trigger:</b> <code>{p['entry']:.2f}</code>  (Limit: <code>{p['limit_px']:.2f}</code>)\n"
                f"   • <b>Stop-Loss:</b> <code>{p['sl']:.2f}</code>  (-{p['sl_pct']:.2f}%)\n"
                f"   • <b>Qty:</b> <b>{p['qty']}</b> | Req Margin: <b>₹{p['req_margin']:,}</b> | Risk: ₹{p['max_risk']}"
            )
        lines.extend([
            "━━━━━━━━━━━━━━━━━━━━",
            "⏰ <b>Cutoff:</b> Cancel untriggered at <b>11:00 AM</b>",
            "🏁 <b>Exit:</b> No target/trail — square-off at <b>03:14 PM</b>",
            "⚠️ <i>Overlap day: ensure remaining margin covers Qty if ORB5_PRO is open.</i>",
        ])
        msg = "\n".join(lines)
        print(msg)
        send_telegram(msg)

    except Exception as e:
        err_txt = html.escape(str(e)[:300])
        send_telegram(f"❌ <b>HB_15M LONG Scanner Error</b>\n<code>{err_txt}</code>")
        raise


if __name__ == "__main__":
    main()
