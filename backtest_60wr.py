#!/usr/bin/env python3
"""
1-Year Real NSE 5m Intraday Backtester V2 (Zero-EMA, Cost-Controlled)
Tests 3 distinct non-EMA intraday equity models on 30 liquid NSE stocks:
  1. GAP_FADE  : Opening Gap (0.8%-2.5%) 09:15 Failure Fade
  2. PDHL_TRAP : Previous Day High / Low (PDH/PDL) Liquidity Trap
  3. ORB_FIX   : High-RVOL Opening Drive with Fixed Target (no EOD giveback)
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
MAX_POS_VAL = float(os.getenv("MAX_POS_VAL", "40000"))      # Keeps Fyers charges ~Rs 35-45
SLIPPAGE_PCT = float(os.getenv("SLIPPAGE_PCT", "0.00025"))  # 0.025% per leg (liquid Nifty 50)
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "350"))
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "1.35"))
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
    "NSE:TATASTEEL-EQ", "NSE:BHARTIARTL-EQ",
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
            raise RuntimeError(f"Step 1 failed: {r1}")

        otp = pyotp.TOTP(totp_key).now()
        r2 = sess.post(
            "https://api-t2.fyers.in/vagator/v2/verify_otp",
            json={"request_key": r1["request_key"], "otp": otp},
            timeout=20,
        ).json()
        if r2.get("s") != "ok":
            raise RuntimeError(f"Step 2 failed: {r2}")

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
            raise RuntimeError(f"Step 3 failed: {r3}")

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
        parsed = urllib.parse.parse_qs(urllib.parse.urlparse(r4.get("Url", "")).query)
        auth_code = parsed.get("auth_code", [None])[0]
        if not auth_code:
            raise RuntimeError(f"Step 4 failed: {r4}")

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
            raise RuntimeError(f"Step 5 failed: {r5}")
        access_token = r5["access_token"]

    return fyersModel.FyersModel(
        client_id=client_id, token=access_token, is_async=False, log_path=""
    )


# ===================== DATA FETCH =====================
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


def simulate_trade(
    day_df, entry_idx, side, sl_px, tgt_px, min_sl_pct=0.006, max_sl_pct=0.025, eod_time="15:10"
):
    if entry_idx >= len(day_df) - 1:
        return None
    raw_entry = float(day_df["open"].iloc[entry_idx])
    entry_time = day_df["time_str"].iloc[entry_idx]

    if side == "LONG":
        if raw_entry <= sl_px or raw_entry >= tgt_px:
            return None
        sl_dist = raw_entry - sl_px
        entry_px = raw_entry * (1.0 + SLIPPAGE_PCT)
    else:
        if raw_entry >= sl_px or raw_entry <= tgt_px:
            return None
        sl_dist = sl_px - raw_entry
        entry_px = raw_entry * (1.0 - SLIPPAGE_PCT)

    sl_pct = sl_dist / raw_entry
    if sl_pct < min_sl_pct or sl_pct > max_sl_pct:
        return None

    qty = min(int(RISK_RS // sl_dist), int(MAX_POS_VAL // raw_entry))
    if qty < 1:
        return None

    raw_exit = None
    exit_px = None
    exit_reason = "EOD"
    exit_time = None

    for j in range(entry_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])

        if side == "LONG":
            if lo <= sl_px:
                raw_exit = sl_px
                exit_px = sl_px * (1.0 - SLIPPAGE_PCT)
                exit_reason, exit_time = "SL", t_str
                break
            if hi >= tgt_px:
                raw_exit = tgt_px
                exit_px = tgt_px * (1.0 - SLIPPAGE_PCT)
                exit_reason, exit_time = "TGT", t_str
                break
        else:
            if hi >= sl_px:
                raw_exit = sl_px
                exit_px = sl_px * (1.0 + SLIPPAGE_PCT)
                exit_reason, exit_time = "SL", t_str
                break
            if lo <= tgt_px:
                raw_exit = tgt_px
                exit_px = tgt_px * (1.0 + SLIPPAGE_PCT)
                exit_reason, exit_time = "TGT", t_str
                break

        if t_str >= eod_time:
            raw_exit = cl
            exit_px = cl * (1.0 - SLIPPAGE_PCT if side == "LONG" else 1.0 + SLIPPAGE_PCT)
            exit_reason, exit_time = "EOD", t_str
            break

    if raw_exit is None:
        cl = float(day_df["close"].iloc[-1])
        raw_exit = cl
        exit_px = cl * (1.0 - SLIPPAGE_PCT if side == "LONG" else 1.0 + SLIPPAGE_PCT)
        exit_time = day_df["time_str"].iloc[-1]

    if side == "LONG":
        raw_pnl = (raw_exit - raw_entry) * qty
        gross = (exit_px - entry_px) * qty
        charges = fyers_intraday_charges(qty, entry_px, exit_px)
    else:
        raw_pnl = (raw_entry - raw_exit) * qty
        gross = (entry_px - exit_px) * qty
        charges = fyers_intraday_charges(qty, exit_px, entry_px)

    return {
        "date": day_df["date_str"].iloc[0],
        "entry_time": entry_time,
        "exit_time": exit_time,
        "side": side,
        "qty": qty,
        "raw": raw_pnl,
        "charges": charges,
        "net": gross - charges,
        "reason": exit_reason,
    }


# ===================== STRATEGIES (ZERO EMA) =====================
VARIANTS = [
    "G1_GAP_75",   # Gap Fade -> 75% gap fill
    "G2_GAP_08R",  # Gap Fade -> 0.8R fixed target
    "G3_GAP_10R",  # Gap Fade -> 1.0R fixed target
    "P1_PDHL_08R", # PDH/PDL Trap -> 0.8R fixed target
    "P2_PDHL_10R", # PDH/PDL Trap -> 1.0R fixed target
    "P3_PDHL_12R", # PDH/PDL Trap -> 1.2R fixed target
    "O1_ORB_08R",  # High-RVOL 5m Drive -> 0.8R fixed target
    "O2_ORB_10R",  # High-RVOL 5m Drive -> 1.0R fixed target
    "O3_ORB_15R",  # High-RVOL 5m Drive -> 1.5R fixed target
]


def run_symbol(symbol: str, df: pd.DataFrame):
    out = {k: [] for k in VARIANTS}
    dates = sorted(df["date_str"].unique())
    if len(dates) < 25:
        return out

    day_groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}
    open_vols = []
    prev_high = prev_low = prev_close = None

    for d in dates:
        day_df = day_groups[d]
        if len(day_df) < 20:
            prev_high = float(day_df["high"].max()) if len(day_df) else prev_high
            prev_low = float(day_df["low"].min()) if len(day_df) else prev_low
            prev_close = float(day_df["close"].iloc[-1]) if len(day_df) else prev_close
            continue

        bar0 = day_df[day_df["time_str"] == "09:15"]
        v0 = float(bar0["volume"].iloc[0]) if len(bar0) else 0.0
        avg_v0_15 = float(np.mean(open_vols[-15:])) if len(open_vols) >= 10 else 0.0

        if prev_close is not None and len(bar0) == 1:
            o0 = float(bar0["open"].iloc[0])
            h0 = float(bar0["high"].iloc[0])
            l0 = float(bar0["low"].iloc[0])
            c0 = float(bar0["close"].iloc[0])
            r0 = h0 - l0
            gap_pct = (o0 - prev_close) / prev_close

            # MODEL 1: OPENING GAP FADE (0.8% to 2.5% gap, 09:15 reversal candle)
            if 0.008 <= abs(gap_pct) <= 0.025 and r0 > 0:
                if gap_pct > 0 and c0 < o0:
                    sl_px = h0 * 1.001
                    e_est = float(day_df["open"].iloc[1])
                    risk_pt = sl_px - e_est
                    gap_75 = prev_close + 0.25 * (o0 - prev_close)
                    if risk_pt > 0:
                        for lbl, tgt in [
                            ("G1_GAP_75", gap_75),
                            ("G2_GAP_08R", e_est - 0.8 * risk_pt),
                            ("G3_GAP_10R", e_est - 1.0 * risk_pt),
                        ]:
                            if lbl == "G1_GAP_75" and (e_est - tgt) / risk_pt < 0.6:
                                continue
                            tr = simulate_trade(day_df, 1, "SHORT", sl_px, tgt)
                            if tr:
                                tr["symbol"] = symbol
                                out[lbl].append(tr)
                elif gap_pct < 0 and c0 > o0:
                    sl_px = l0 * 0.999
                    e_est = float(day_df["open"].iloc[1])
                    risk_pt = e_est - sl_px
                    gap_75 = prev_close - 0.25 * (prev_close - o0)
                    if risk_pt > 0:
                        for lbl, tgt in [
                            ("G1_GAP_75", gap_75),
                            ("G2_GAP_08R", e_est + 0.8 * risk_pt),
                            ("G3_GAP_10R", e_est + 1.0 * risk_pt),
                        ]:
                            if lbl == "G1_GAP_75" and (tgt - e_est) / risk_pt < 0.6:
                                continue
                            tr = simulate_trade(day_df, 1, "LONG", sl_px, tgt)
                            if tr:
                                tr["symbol"] = symbol
                                out[lbl].append(tr)

            # MODEL 2: PDH / PDL LIQUIDITY TRAP (09:20 - 11:30)
            taken_p = False
            for i in range(1, len(day_df) - 2):
                if taken_p:
                    break
                t = day_df["time_str"].iloc[i]
                if t < "09:20" or t > "11:30":
                    continue
                o, h, l, c = (float(day_df[col].iloc[i]) for col in ("open", "high", "low", "close"))
                rng = h - l
                if rng <= 0:
                    continue
                up_wick = (h - max(o, c)) / rng
                dn_wick = (min(o, c) - l) / rng

                if o <= prev_high and h > prev_high * 1.0015 and c < prev_high and (c < o or up_wick >= 0.30):
                    sl_px = h * 1.001
                    e_est = float(day_df["open"].iloc[i + 1])
                    risk_pt = sl_px - e_est
                    if risk_pt > 0:
                        for lbl, mult in [("P1_PDHL_08R", 0.8), ("P2_PDHL_10R", 1.0), ("P3_PDHL_12R", 1.2)]:
                            tr = simulate_trade(day_df, i + 1, "SHORT", sl_px, e_est - mult * risk_pt)
                            if tr:
                                tr["symbol"] = symbol
                                out[lbl].append(tr)
                        taken_p = True

                elif o >= prev_low and l < prev_low * 0.9985 and c > prev_low and (c > o or dn_wick >= 0.30):
                    sl_px = l * 0.999
                    e_est = float(day_df["open"].iloc[i + 1])
                    risk_pt = e_est - sl_px
                    if risk_pt > 0:
                        for lbl, mult in [("P1_PDHL_08R", 0.8), ("P2_PDHL_10R", 1.0), ("P3_PDHL_12R", 1.2)]:
                            tr = simulate_trade(day_df, i + 1, "LONG", sl_px, e_est + mult * risk_pt)
                            if tr:
                                tr["symbol"] = symbol
                                out[lbl].append(tr)
                        taken_p = True

            # MODEL 3: HIGH-RVOL OPENING DRIVE WITH FIXED TARGET (09:20)
            if avg_v0_15 > 0 and v0 >= 2.0 * avg_v0_15 and r0 > 0:
                body_ratio = abs(c0 - o0) / r0
                if body_ratio >= 0.60:
                    e_est = float(day_df["open"].iloc[1])
                    if c0 < o0 and c0 < prev_close:
                        sl_px = h0 * 1.001
                        risk_pt = sl_px - e_est
                        if risk_pt > 0:
                            for lbl, mult in [("O1_ORB_08R", 0.8), ("O2_ORB_10R", 1.0), ("O3_ORB_15R", 1.5)]:
                                tr = simulate_trade(day_df, 1, "SHORT", sl_px, e_est - mult * risk_pt)
                                if tr:
                                    tr["symbol"] = symbol
                                    out[lbl].append(tr)
                    elif c0 > o0 and c0 > prev_close:
                        sl_px = l0 * 0.999
                        risk_pt = e_est - sl_px
                        if risk_pt > 0:
                            for lbl, mult in [("O1_ORB_08R", 0.8), ("O2_ORB_10R", 1.0), ("O3_ORB_15R", 1.5)]:
                                tr = simulate_trade(day_df, 1, "LONG", sl_px, e_est + mult * risk_pt)
                                if tr:
                                    tr["symbol"] = symbol
                                    out[lbl].append(tr)

        if v0 > 0:
            open_vols.append(v0)
        prev_high = float(day_df["high"].max())
        prev_low = float(day_df["low"].min())
        prev_close = float(day_df["close"].iloc[-1])

    return out


# ===================== REPORT =====================
def summarize(name: str, trades: list) -> str:
    if not trades:
        return f"{name:11s} | N:  0 | NO DATA"

    df = pd.DataFrame(trades).sort_values(["date", "entry_time", "symbol"])
    df = df.groupby("date", group_keys=False).head(MAX_TRADES_PER_DAY).reset_index(drop=True)

    n = len(df)
    raw_wr = 100.0 * (df["raw"] > 0).sum() / n
    raw_pos = float(df.loc[df["raw"] > 0, "raw"].sum())
    raw_neg = abs(float(df.loc[df["raw"] <= 0, "raw"].sum()))
    raw_pf = raw_pos / raw_neg if raw_neg > 0 else 9.99

    net_wr = 100.0 * (df["net"] > 0).sum() / n
    net_pos = float(df.loc[df["net"] > 0, "net"].sum())
    net_neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    net_pf = net_pos / net_neg if net_neg > 0 else 9.99

    net_p = float(df["net"].sum())
    chg = float(df["charges"].sum())
    eq = df["net"].cumsum()
    dd = float((eq - eq.cummax()).min())

    max_ls = cur_ls = 0
    for val in df["net"]:
        if val <= 0:
            cur_ls += 1
            max_ls = max(max_ls, cur_ls)
        else:
            cur_ls = 0

    tag = "PASS" if (n >= 80 and net_wr >= 60.0 and net_pf >= 1.35) else "FAIL"
    return (
        f"{name:11s} | N:{n:3d} | Raw:{raw_wr:4.1f}% PF{raw_pf:4.2f} | "
        f"Net:{net_wr:4.1f}% PF{net_pf:4.2f} Rs{net_p:+7.0f} | Chg:{chg:5.0f} | DD:{dd:6.0f} | LS:{max_ls:2d} | {tag}"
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
        print(f"[{idx:02d}/{len(SYMBOLS)}] {sym}: {len(df)} bars ({df['date_str'].nunique()} days)")
        res = run_symbol(sym, df)
        for k in VARIANTS:
            all_trades[k].extend(res[k])

    lines = [
        f"1Y NSE 5M INTRADAY V2 ({loaded}/{len(SYMBOLS)} stocks, {LOOKBACK_DAYS}d)",
        f"Cap Rs{CAPITAL:.0f} | Risk Rs{RISK_RS:.0f} | MaxPos Rs{MAX_POS_VAL:.0f} | Slip {SLIPPAGE_PCT*100:.3f}%/leg",
        "Gate: N>=80, NetWR>=60%, NetPF>=1.35",
        "-" * 95,
    ]
    for k in VARIANTS:
        lines.append(summarize(k, all_trades[k]))

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
