#!/usr/bin/env python3
"""
1-Year Real NSE 5m Backtester — High Win-Rate Models (60%+ Gate)
Tests Model A (Opening Exhaustion VWAP Fade) & Model B (15m IB Liquidity Sweep)
on real Fyers API v3 5-minute historical data with exact Fyers charges & slippage.
"""
import os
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
CAPITAL = float(os.getenv("CAPITAL", "27000"))
RISK_RS = float(os.getenv("RISK_RS", "500"))
MAX_TRADES_PER_DAY = int(os.getenv("MAX_TRADES_PER_DAY", "2"))
SLIPPAGE_PCT = float(os.getenv("SLIPPAGE_PCT", "0.0005"))   # 0.05% per leg
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "350"))      # ~240 trading days
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "1.35"))   # ~40 req/min (<50/min)
CACHE_DIR = Path(os.getenv("CACHE_DIR", "bt_cache"))
REDIRECT_URI = os.getenv(
    "FYERS_REDIRECT_URI",
    "https://trade.fyers.in/api-login/redirect-uri/index.html",
)

SYMBOLS = [
    "NSE:SBIN-EQ", "NSE:TRENT-EQ", "NSE:HCLTECH-EQ", "NSE:HINDUNILVR-EQ",
    "NSE:POWERGRID-EQ", "NSE:PNB-EQ", "NSE:INFY-EQ", "NSE:TCS-EQ",
    "NSE:ICICIBANK-EQ", "NSE:HDFCBANK-EQ", "NSE:AXISBANK-EQ", "NSE:KOTAKBANK-EQ",
    "NSE:RELIANCE-EQ", "NSE:M&M-EQ", "NSE:BAJFINANCE-EQ", "NSE:LT-EQ",
    "NSE:SUNPHARMA-EQ", "NSE:CIPLA-EQ", "NSE:DLF-EQ", "NSE:BEL-EQ",
    "NSE:HAL-EQ", "NSE:INDUSINDBK-EQ", "NSE:TECHM-EQ", "NSE:COFORGE-EQ",
    "NSE:PERSISTENT-EQ", "NSE:DIXON-EQ", "NSE:POLYCAB-EQ", "NSE:LUPIN-EQ",
    "NSE:TATASTEEL-EQ", "NSE:TATAMOTORS-EQ",
]


# ===================== FYERS LOGIN =====================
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
            raise RuntimeError(f"Step 1 send_login_otp failed: {r1}")

        otp = pyotp.TOTP(totp_key).now()
        r2 = sess.post(
            "https://api-t2.fyers.in/vagator/v2/verify_otp",
            json={"request_key": r1["request_key"], "otp": otp},
            timeout=20,
        ).json()
        if r2.get("s") != "ok":
            raise RuntimeError(f"Step 2 verify_otp failed: {r2}")

        r3 = sess.post(
            "https://api-t2.fyers.in/vagator/v2/verify_pin_v2",
            json={
                "request_key": r2["request_key"],
                "identity_type": "pin",
                "identifier": _b64(pin),
            },
            timeout=20,
        ).json()
        if r3.get("s") != "ok":
            r3 = sess.post(
                "https://api-t2.fyers.in/vagator/v2/verify_pin",
                json={
                    "request_key": r2["request_key"],
                    "identity_type": "pin",
                    "identifier": pin,
                },
                timeout=20,
            ).json()
        if r3.get("s") != "ok":
            raise RuntimeError(f"Step 3 verify_pin failed: {r3}")

        bearer = r3["data"]["access_token"]
        app_base, app_type = client_id.split("-", 1)

        r4 = sess.post(
            "https://api-t1.fyers.in/api/v3/token",
            headers={"Authorization": f"Bearer {bearer}"},
            json={
                "fyers_id": fy_id,
                "app_id": app_base,
                "redirect_uri": REDIRECT_URI,
                "appType": app_type,
                "code_challenge": "",
                "state": "bt",
                "scope": "",
                "nonce": "",
                "response_type": "code",
                "create_cookie": True,
            },
            timeout=20,
        ).json()
        url = r4.get("Url", "")
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        auth_code = parsed.get("auth_code", [None])[0]
        if not auth_code:
            raise RuntimeError(f"Step 4 auth_code failed (check FYERS_REDIRECT_URI): {r4}")

        app_hash = hashlib.sha256(f"{client_id}:{secret_key}".encode()).hexdigest()
        r5 = sess.post(
            "https://api-t1.fyers.in/api/v3/validate-authcode",
            json={
                "grant_type": "authorization_code",
                "appIdHash": app_hash,
                "code": auth_code,
            },
            timeout=20,
        ).json()
        if r5.get("s") != "ok":
            raise RuntimeError(f"Step 5 validate-authcode failed: {r5}")
        access_token = r5["access_token"]

    return fyersModel.FyersModel(
        client_id=client_id, token=access_token, is_async=False, log_path=""
    )


# ===================== DATA FETCH + CACHE =====================
def fetch_symbol_5m(fyers, symbol: str, lookback_days: int) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = symbol.replace(":", "_").replace("&", "_")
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
        nxt = min(cur + timedelta(days=90), end_dt)
        payload = {
            "symbol": symbol,
            "resolution": "5",
            "date_format": "1",
            "range_from": cur.strftime("%Y-%m-%d"),
            "range_to": nxt.strftime("%Y-%m-%d"),
            "cont_flag": "1",
        }
        for attempt in range(3):
            time.sleep(REQUEST_DELAY)
            resp = fyers.history(data=payload)
            if isinstance(resp, dict) and resp.get("s") == "ok":
                all_candles.extend(resp.get("candles", []))
                break
            code = resp.get("code") if isinstance(resp, dict) else None
            if code in (-360, 429, -429):
                time.sleep(15 * (attempt + 1))
            else:
                break
        cur = nxt + timedelta(days=1)

    if not all_candles:
        return pd.DataFrame()

    df = pd.DataFrame(
        all_candles, columns=["epoch", "open", "high", "low", "close", "volume"]
    )
    df = df.drop_duplicates(subset=["epoch"]).sort_values("epoch").reset_index(drop=True)
    dt_ist = (
        pd.to_datetime(df["epoch"], unit="s", utc=True)
        .dt.tz_convert("Asia/Kolkata")
        .dt.tz_localize(None)
    )
    df["dt"] = dt_ist
    df["date_str"] = df["dt"].dt.strftime("%Y-%m-%d")
    df["time_str"] = df["dt"].dt.strftime("%H:%M")
    df = df[(df["time_str"] >= "09:15") & (df["time_str"] <= "15:25")].reset_index(drop=True)
    df.to_csv(cache_file, index=False)
    return df


# ===================== COSTS & EXECUTION =====================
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


def simulate_trade(day_df, entry_idx, side, sl_px, tgt_px, max_sl_pct=0.015):
    if entry_idx >= len(day_df) - 1:
        return None
    raw_entry = float(day_df["open"].iloc[entry_idx])
    entry_time = day_df["time_str"].iloc[entry_idx]

    if side == "LONG":
        entry_px = raw_entry * (1.0 + SLIPPAGE_PCT)
        if entry_px <= sl_px or entry_px >= tgt_px:
            return None
        sl_dist = entry_px - sl_px
    else:
        entry_px = raw_entry * (1.0 - SLIPPAGE_PCT)
        if entry_px >= sl_px or entry_px <= tgt_px:
            return None
        sl_dist = sl_px - entry_px

    sl_pct = sl_dist / entry_px
    if sl_pct < 0.003 or sl_pct > max_sl_pct:
        return None

    max_pos_val = (CAPITAL * 5.0) / MAX_TRADES_PER_DAY
    qty = min(int(RISK_RS // sl_dist), int(max_pos_val // entry_px))
    if qty < 1:
        return None

    exit_px = None
    exit_reason = "EOD"
    exit_time = None

    for j in range(entry_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])

        # Strict SL-first pessimistic ordering inside each 5m bar
        if side == "LONG":
            if lo <= sl_px:
                exit_px = sl_px * (1.0 - SLIPPAGE_PCT)
                exit_reason, exit_time = "SL", t_str
                break
            if hi >= tgt_px:
                exit_px = tgt_px * (1.0 - SLIPPAGE_PCT)
                exit_reason, exit_time = "TGT", t_str
                break
        else:
            if hi >= sl_px:
                exit_px = sl_px * (1.0 + SLIPPAGE_PCT)
                exit_reason, exit_time = "SL", t_str
                break
            if lo <= tgt_px:
                exit_px = tgt_px * (1.0 + SLIPPAGE_PCT)
                exit_reason, exit_time = "TGT", t_str
                break

        if t_str >= "15:10":
            exit_px = cl * (1.0 - SLIPPAGE_PCT if side == "LONG" else 1.0 + SLIPPAGE_PCT)
            exit_reason, exit_time = "EOD", t_str
            break

    if exit_px is None:
        cl = float(day_df["close"].iloc[-1])
        exit_px = cl * (1.0 - SLIPPAGE_PCT if side == "LONG" else 1.0 + SLIPPAGE_PCT)
        exit_time = day_df["time_str"].iloc[-1]

    if side == "LONG":
        gross = (exit_px - entry_px) * qty
        charges = fyers_intraday_charges(qty, entry_px, exit_px)
    else:
        gross = (entry_px - exit_px) * qty
        charges = fyers_intraday_charges(qty, exit_px, entry_px)

    return {
        "date": day_df["date_str"].iloc[0],
        "entry_time": entry_time,
        "exit_time": exit_time,
        "side": side,
        "qty": qty,
        "gross": gross,
        "charges": charges,
        "net": gross - charges,
        "reason": exit_reason,
    }


# ===================== STRATEGIES =====================
VARIANTS = ["A1_VWAP", "A2_1.0R", "A3_1.2R", "B1_1.0R", "B2_1.2R", "B3_1.5R", "B4_IBMID"]


def run_symbol_day(symbol: str, day_df: pd.DataFrame):
    out = {k: [] for k in VARIANTS}
    if len(day_df) < 20:
        return out

    day_df = day_df.sort_values("dt").reset_index(drop=True)
    tp = (day_df["high"] + day_df["low"] + day_df["close"]) / 3.0
    day_df["vwap"] = (tp * day_df["volume"]).cumsum() / day_df["volume"].cumsum().replace(0, np.nan)

    ib_bars = day_df[day_df["time_str"].isin(["09:15", "09:20", "09:25"])]
    has_ib = len(ib_bars) == 3
    if has_ib:
        ib_high = float(ib_bars["high"].max())
        ib_low = float(ib_bars["low"].min())
        ib_mid = (ib_high + ib_low) / 2.0
        ib_width = (ib_high - ib_low) / ib_low
    else:
        ib_high = ib_low = ib_mid = ib_width = 0.0

    # --- MODEL A: Opening Exhaustion VWAP Fade (09:30 - 10:45) ---
    taken_a = False
    for i in range(3, len(day_df) - 2):
        if taken_a:
            break
        t = day_df["time_str"].iloc[i]
        if t < "09:30" or t > "10:45":
            continue
        o, h, l, c, v = (
            float(day_df[col].iloc[i]) for col in ("open", "high", "low", "close", "volume")
        )
        vwap = float(day_df["vwap"].iloc[i])
        if np.isnan(vwap) or vwap <= 0:
            continue
        rng = h - l
        if rng <= 0 or rng / c < 0.0025:
            continue
        avg_v3 = float(day_df["volume"].iloc[i - 3:i].mean())
        if avg_v3 <= 0 or v < avg_v3:
            continue

        upper_wick = (h - max(o, c)) / rng
        lower_wick = (min(o, c) - l) / rng

        if (h - vwap) / vwap >= 0.012 and (c < o or upper_wick >= 0.40):
            sl_px = h * 1.001
            entry_est = float(day_df["open"].iloc[i + 1])
            risk_pt = sl_px - entry_est
            if risk_pt > 0:
                for label, tgt in [
                    ("A1_VWAP", vwap),
                    ("A2_1.0R", entry_est - risk_pt),
                    ("A3_1.2R", entry_est - 1.2 * risk_pt),
                ]:
                    if label == "A1_VWAP" and (entry_est - tgt) / risk_pt < 0.8:
                        continue
                    tr = simulate_trade(day_df, i + 1, "SHORT", sl_px, tgt, max_sl_pct=0.020)
                    if tr:
                        tr["symbol"] = symbol
                        out[label].append(tr)
                taken_a = True

        elif (vwap - l) / vwap >= 0.012 and (c > o or lower_wick >= 0.40):
            sl_px = l * 0.999
            entry_est = float(day_df["open"].iloc[i + 1])
            risk_pt = entry_est - sl_px
            if risk_pt > 0:
                for label, tgt in [
                    ("A1_VWAP", vwap),
                    ("A2_1.0R", entry_est + risk_pt),
                    ("A3_1.2R", entry_est + 1.2 * risk_pt),
                ]:
                    if label == "A1_VWAP" and (tgt - entry_est) / risk_pt < 0.8:
                        continue
                    tr = simulate_trade(day_df, i + 1, "LONG", sl_px, tgt, max_sl_pct=0.020)
                    if tr:
                        tr["symbol"] = symbol
                        out[label].append(tr)
                taken_a = True

    # --- MODEL B: 15m IB Liquidity Sweep (09:30 - 11:15) ---
    if has_ib and 0.005 <= ib_width <= 0.025:
        taken_b = False
        for i in range(3, len(day_df) - 2):
            if taken_b:
                break
            t = day_df["time_str"].iloc[i]
            if t < "09:30" or t > "11:15":
                continue
            o, h, l, c = (float(day_df[col].iloc[i]) for col in ("open", "high", "low", "close"))
            rng = h - l
            if rng <= 0:
                continue
            upper_wick = (h - max(o, c)) / rng
            lower_wick = (min(o, c) - l) / rng

            if h > ib_high * 1.0015 and c < ib_high and upper_wick >= 0.25:
                sl_px = h * 1.0005
                entry_est = float(day_df["open"].iloc[i + 1])
                risk_pt = sl_px - entry_est
                if risk_pt > 0:
                    for label, tgt in [
                        ("B1_1.0R", entry_est - risk_pt),
                        ("B2_1.2R", entry_est - 1.2 * risk_pt),
                        ("B3_1.5R", entry_est - 1.5 * risk_pt),
                        ("B4_IBMID", ib_mid),
                    ]:
                        if label == "B4_IBMID" and (entry_est - tgt) / risk_pt < 0.8:
                            continue
                        tr = simulate_trade(day_df, i + 1, "SHORT", sl_px, tgt, max_sl_pct=0.015)
                        if tr:
                            tr["symbol"] = symbol
                            out[label].append(tr)
                    taken_b = True

            elif l < ib_low * 0.9985 and c > ib_low and lower_wick >= 0.25:
                sl_px = l * 0.9995
                entry_est = float(day_df["open"].iloc[i + 1])
                risk_pt = entry_est - sl_px
                if risk_pt > 0:
                    for label, tgt in [
                        ("B1_1.0R", entry_est + risk_pt),
                        ("B2_1.2R", entry_est + 1.2 * risk_pt),
                        ("B3_1.5R", entry_est + 1.5 * risk_pt),
                        ("B4_IBMID", ib_mid),
                    ]:
                        if label == "B4_IBMID" and (tgt - entry_est) / risk_pt < 0.8:
                            continue
                        tr = simulate_trade(day_df, i + 1, "LONG", sl_px, tgt, max_sl_pct=0.015)
                        if tr:
                            tr["symbol"] = symbol
                            out[label].append(tr)
                    taken_b = True

    return out


# ===================== PORTFOLIO REPORT =====================
def summarize_variant(name: str, trades: list) -> str:
    if not trades:
        return f"{name:9s} | N:  0 | NO DATA"

    df = pd.DataFrame(trades).sort_values(["date", "entry_time", "symbol"])
    df = df.groupby("date", group_keys=False).head(MAX_TRADES_PER_DAY).reset_index(drop=True)

    n = len(df)
    wins = int((df["net"] > 0).sum())
    wr = 100.0 * wins / n
    chg = float(df["charges"].sum())
    net_p = float(df["net"].sum())

    pos_sum = float(df.loc[df["net"] > 0, "net"].sum())
    neg_sum = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    pf = (pos_sum / neg_sum) if neg_sum > 0 else 9.99

    eq = df["net"].cumsum()
    dd = float((eq - eq.cummax()).min())
    max_ls = cur_ls = 0
    for val in df["net"]:
        if val <= 0:
            cur_ls += 1
            max_ls = max(max_ls, cur_ls)
        else:
            cur_ls = 0

    passed = (n >= 100) and (wr >= 60.0) and (pf >= 1.40) and (max_ls <= 4)
    tag = "PASS" if passed else "FAIL"
    return (
        f"{name:8s} | N:{n:3d} | WR:{wr:5.1f}% | PF:{pf:4.2f} | "
        f"Net:{net_p:+7.0f} | Chg:{chg:5.0f} | DD:{dd:6.0f} | LS:{max_ls:2d} | {tag}"
    )


def send_telegram(text: str):
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    requests.post(
        f"https://api.telegram.org/bot{tok}/sendMessage",
        json={"chat_id": cid, "text": text},
        timeout=20,
    )


def main():
    fyers = get_fyers_client()
    all_trades = {k: [] for k in VARIANTS}
    loaded = 0

    for idx, sym in enumerate(SYMBOLS, 1):
        df = fetch_symbol_5m(fyers, sym, LOOKBACK_DAYS)
        if df.empty:
            print(f"[{idx:02d}/{len(SYMBOLS)}] {sym}: EMPTY")
            continue
        loaded += 1
        days = df["date_str"].nunique()
        print(f"[{idx:02d}/{len(SYMBOLS)}] {sym}: {len(df)} bars ({days} days)")
        for _, day_df in df.groupby("date_str"):
            res = run_symbol_day(sym, day_df)
            for k in VARIANTS:
                all_trades[k].extend(res[k])

    lines = [
        f"1Y REAL NSE 5M BACKTEST ({loaded}/{len(SYMBOLS)} stocks, {LOOKBACK_DAYS}d)",
        f"Cap Rs{CAPITAL:.0f} | Risk Rs{RISK_RS:.0f} | Max {MAX_TRADES_PER_DAY}/day | 0.05% slip + Fyers chg",
        "Gate: N>=100, WR>=60%, PF>=1.40, MaxLS<=4",
        "-" * 68,
    ]
    for k in VARIANTS:
        lines.append(summarize_variant(k, all_trades[k]))

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
