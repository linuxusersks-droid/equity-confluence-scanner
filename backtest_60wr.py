#!/usr/bin/env python3
"""
1-Year Real NSE 5m Intraday Diagnostic V3 (Zero-EMA, Out-of-Sample H1/H2 Check)
Deep-dives ONLY the 2 statistically real edges from V2:
  - ORB_FIX  (Raw PF 1.49, Net +Rs 4,068 in V2)
  - GAP_FADE (Raw PF 1.39 in V2)
Splits LONG vs SHORT, adds Nifty 50 09:20 alignment, ranks top-2 by RVOL/Gap%,
and verifies H1 (first 6m) vs H2 (last 6m) consistency to block overfitting.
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
MAX_POS_VAL = float(os.getenv("MAX_POS_VAL", "40000"))
SLIPPAGE_PCT = float(os.getenv("SLIPPAGE_PCT", "0.00025"))
LOOKBACK_DAYS = int(os.getenv("LOOKBACK_DAYS", "350"))
REQUEST_DELAY = float(os.getenv("REQUEST_DELAY", "1.35"))
CACHE_DIR = Path(os.getenv("CACHE_DIR", "bt_cache"))
REDIRECT_URI = os.getenv(
    "FYERS_REDIRECT_URI",
    "https://trade.fyers.in/api-login/redirect-uri/index.html",
)

NIFTY_SYMBOL = "NSE:NIFTY50-INDEX"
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
            json={"request_key": r2["request_key"], "identity_type": "pin", "identifier": _b64(pin)},
            timeout=20,
        ).json()
        if r3.get("s") != "ok":
            r3 = sess.post(
                "https://api-t2.fyers.in/vagator/v2/verify_pin",
                json={"request_key": r2["request_key"], "identity_type": "pin", "identifier": pin},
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
                "fyers_id": fy_id, "app_id": app_base, "redirect_uri": REDIRECT_URI,
                "appType": app_type, "code_challenge": "", "state": "bt", "scope": "",
                "nonce": "", "response_type": "code", "create_cookie": True,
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
            json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code},
            timeout=20,
        ).json()
        if r5.get("s") != "ok":
            raise RuntimeError(f"Step 5 failed: {r5}")
        access_token = r5["access_token"]

    return fyersModel.FyersModel(client_id=client_id, token=access_token, is_async=False, log_path="")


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
            "symbol": symbol, "resolution": "5", "date_format": "1",
            "range_from": cur.strftime("%Y-%m-%d"), "range_to": nxt.strftime("%Y-%m-%d"),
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

    df = pd.DataFrame(all_candles, columns=["epoch", "open", "high", "low", "close", "volume"])
    df = df.drop_duplicates(subset=["epoch"]).sort_values("epoch").reset_index(drop=True)
    dt_ist = pd.to_datetime(df["epoch"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    df["dt"] = dt_ist
    df["date_str"] = df["dt"].dt.strftime("%Y-%m-%d")
    df["time_str"] = df["dt"].dt.strftime("%H:%M")
    df = df[(df["time_str"] >= "09:15") & (df["time_str"] <= "15:25")].reset_index(drop=True)
    df.to_csv(cache_file, index=False)
    return df


def build_nifty_context(nf_df: pd.DataFrame) -> dict:
    ctx = {}
    if nf_df.empty:
        return ctx
    prev_close = None
    for d, g in nf_df.groupby("date_str"):
        g = g.sort_values("dt")
        bar0 = g[g["time_str"] == "09:15"]
        if prev_close is not None and len(bar0) == 1:
            o0 = float(bar0["open"].iloc[0])
            c0 = float(bar0["close"].iloc[0])
            ctx[d] = {
                "chg_920": (c0 - prev_close) / prev_close,
                "bar0_red": c0 < o0,
                "bar0_green": c0 > o0,
            }
        prev_close = float(g["close"].iloc[-1])
    return ctx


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


def simulate_trade(day_df, entry_idx, side, sl_px, tgt_px, min_sl_pct=0.006, max_sl_pct=0.025):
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

    raw_exit = exit_px = None
    exit_reason = "EOD"

    for j in range(entry_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])

        if side == "LONG":
            if lo <= sl_px:
                raw_exit, exit_px, exit_reason = sl_px, sl_px * (1.0 - SLIPPAGE_PCT), "SL"
                break
            if hi >= tgt_px:
                raw_exit, exit_px, exit_reason = tgt_px, tgt_px * (1.0 - SLIPPAGE_PCT), "TGT"
                break
        else:
            if hi >= sl_px:
                raw_exit, exit_px, exit_reason = sl_px, sl_px * (1.0 + SLIPPAGE_PCT), "SL"
                break
            if lo <= tgt_px:
                raw_exit, exit_px, exit_reason = tgt_px, tgt_px * (1.0 + SLIPPAGE_PCT), "TGT"
                break

        if t_str >= "15:10":
            raw_exit = cl
            exit_px = cl * (1.0 - SLIPPAGE_PCT if side == "LONG" else 1.0 + SLIPPAGE_PCT)
            exit_reason = "EOD"
            break

    if raw_exit is None:
        cl = float(day_df["close"].iloc[-1])
        raw_exit = cl
        exit_px = cl * (1.0 - SLIPPAGE_PCT if side == "LONG" else 1.0 + SLIPPAGE_PCT)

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
        "side": side,
        "raw": raw_pnl,
        "charges": charges,
        "net": gross - charges,
        "reason": exit_reason,
    }


# ===================== DIAGNOSTIC GRID =====================
VARIANTS = [
    "ORB_SH_12R",    # ORB Short only, 1.2R
    "ORB_SH_15R",    # ORB Short only, 1.5R
    "ORB_SH_20R",    # ORB Short only, 2.0R
    "ORB_SH_NF15",   # ORB Short + Nifty Red/Neg, 1.5R
    "ORB_SH_NF20",   # ORB Short + Nifty Red/Neg, 2.0R
    "ORB_LN_15R",    # ORB Long only, 1.5R
    "ORB_LN_NF15",   # ORB Long + Nifty Green/Pos, 1.5R
    "ORB_ALL_20R",   # ORB Both + Nifty aligned, 2.0R
    "GAP_SH_10R",    # Gap-Up Fade Short, 1.0R
    "GAP_SH_15R",    # Gap-Up Fade Short, 1.5R
    "GAP_SH_NF12",   # Gap-Up Fade Short + Nifty 09:15 Red, 1.2R
    "GAP_SH_NF15",   # Gap-Up Fade Short + Nifty 09:15 Red, 1.5R
    "GAP_LN_10R",    # Gap-Down Fade Long, 1.0R
    "GAP_LN_15R",    # Gap-Down Fade Long, 1.5R
    "GAP_LN_NF15",   # Gap-Down Fade Long + Nifty 09:15 Green, 1.5R
    "GAP_ALL_15R",   # Gap Fade Both (no Nifty filter), 1.5R
]


def run_symbol(symbol: str, df: pd.DataFrame, nf_ctx: dict):
    out = {k: [] for k in VARIANTS}
    dates = sorted(df["date_str"].unique())
    if len(dates) < 25:
        return out

    day_groups = {d: g.sort_values("dt").reset_index(drop=True) for d, g in df.groupby("date_str")}
    open_vols = []
    prev_close = None

    for d in dates:
        day_df = day_groups[d]
        if len(day_df) < 20:
            if len(day_df):
                prev_close = float(day_df["close"].iloc[-1])
            continue

        bar0 = day_df[day_df["time_str"] == "09:15"]
        v0 = float(bar0["volume"].iloc[0]) if len(bar0) else 0.0
        avg_v0_15 = float(np.mean(open_vols[-15:])) if len(open_vols) >= 10 else 0.0
        nf = nf_ctx.get(d, {})
        nf_bear = nf.get("bar0_red", False) or (nf.get("chg_920", 0.0) <= 0.0)
        nf_bull = nf.get("bar0_green", False) or (nf.get("chg_920", 0.0) >= 0.0)
        nf_bar0_red = nf.get("bar0_red", False)
        nf_bar0_grn = nf.get("bar0_green", False)

        if prev_close is not None and len(bar0) == 1:
            o0 = float(bar0["open"].iloc[0])
            h0 = float(bar0["high"].iloc[0])
            l0 = float(bar0["low"].iloc[0])
            c0 = float(bar0["close"].iloc[0])
            r0 = h0 - l0
            gap_pct = (o0 - prev_close) / prev_close
            e_est = float(day_df["open"].iloc[1])

            # 1. HIGH-RVOL OPENING DRIVE (ranked by RVOL)
            if avg_v0_15 > 0 and v0 >= 2.0 * avg_v0_15 and r0 > 0:
                rvol = v0 / avg_v0_15
                body_ratio = abs(c0 - o0) / r0
                if body_ratio >= 0.60:
                    if c0 < o0 and c0 < prev_close:
                        sl_px = h0 * 1.001
                        rk = sl_px - e_est
                        if rk > 0:
                            for lbl, mult, cond in [
                                ("ORB_SH_12R", 1.2, True),
                                ("ORB_SH_15R", 1.5, True),
                                ("ORB_SH_20R", 2.0, True),
                                ("ORB_SH_NF15", 1.5, nf_bear),
                                ("ORB_SH_NF20", 2.0, nf_bear),
                                ("ORB_ALL_20R", 2.0, nf_bear),
                            ]:
                                if cond:
                                    tr = simulate_trade(day_df, 1, "SHORT", sl_px, e_est - mult * rk)
                                    if tr:
                                        tr["symbol"], tr["score"] = symbol, rvol
                                        out[lbl].append(tr)
                    elif c0 > o0 and c0 > prev_close:
                        sl_px = l0 * 0.999
                        rk = e_est - sl_px
                        if rk > 0:
                            for lbl, mult, cond in [
                                ("ORB_LN_15R", 1.5, True),
                                ("ORB_LN_NF15", 1.5, nf_bull),
                                ("ORB_ALL_20R", 2.0, nf_bull),
                            ]:
                                if cond:
                                    tr = simulate_trade(day_df, 1, "LONG", sl_px, e_est + mult * rk)
                                    if tr:
                                        tr["symbol"], tr["score"] = symbol, rvol
                                        out[lbl].append(tr)

            # 2. OPENING GAP FADE (ranked by abs(gap_pct))
            if 0.008 <= abs(gap_pct) <= 0.025 and r0 > 0:
                if gap_pct > 0 and c0 < o0:
                    sl_px = h0 * 1.001
                    rk = sl_px - e_est
                    if rk > 0:
                        for lbl, mult, cond in [
                            ("GAP_SH_10R", 1.0, True),
                            ("GAP_SH_15R", 1.5, True),
                            ("GAP_SH_NF12", 1.2, nf_bar0_red),
                            ("GAP_SH_NF15", 1.5, nf_bar0_red),
                            ("GAP_ALL_15R", 1.5, True),
                        ]:
                            if cond:
                                tr = simulate_trade(day_df, 1, "SHORT", sl_px, e_est - mult * rk)
                                if tr:
                                    tr["symbol"], tr["score"] = symbol, abs(gap_pct)
                                    out[lbl].append(tr)
                elif gap_pct < 0 and c0 > o0:
                    sl_px = l0 * 0.999
                    rk = e_est - sl_px
                    if rk > 0:
                        for lbl, mult, cond in [
                            ("GAP_LN_10R", 1.0, True),
                            ("GAP_LN_15R", 1.5, True),
                            ("GAP_LN_NF15", 1.5, nf_bar0_grn),
                            ("GAP_ALL_15R", 1.5, True),
                        ]:
                            if cond:
                                tr = simulate_trade(day_df, 1, "LONG", sl_px, e_est + mult * rk)
                                if tr:
                                    tr["symbol"], tr["score"] = symbol, abs(gap_pct)
                                    out[lbl].append(tr)

        if v0 > 0:
            open_vols.append(v0)
        prev_close = float(day_df["close"].iloc[-1])

    return out


# ===================== REPORT WITH H1/H2 SPLIT =====================
def summarize(name: str, trades: list, mid_date: str) -> str:
    if not trades:
        return f"{name:11s} | N:  0 | NO DATA"

    df = pd.DataFrame(trades).sort_values(["date", "score"], ascending=[True, False])
    df = df.groupby("date", group_keys=False).head(MAX_TRADES_PER_DAY).reset_index(drop=True)

    n = len(df)
    raw_wr = 100.0 * (df["raw"] > 0).sum() / n
    net_wr = 100.0 * (df["net"] > 0).sum() / n
    net_pos = float(df.loc[df["net"] > 0, "net"].sum())
    net_neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    net_pf = net_pos / net_neg if net_neg > 0 else 9.99
    net_p = float(df["net"].sum())

    eq = df["net"].cumsum()
    dd = float((eq - eq.cummax()).min())
    max_ls = cur_ls = 0
    for val in df["net"]:
        if val <= 0:
            cur_ls += 1
            max_ls = max(max_ls, cur_ls)
        else:
            cur_ls = 0

    h1 = float(df.loc[df["date"] < mid_date, "net"].sum())
    h2 = float(df.loc[df["date"] >= mid_date, "net"].sum())
    df["ym"] = df["date"].str.slice(0, 7)
    m_pnl = df.groupby("ym")["net"].sum()
    gm = f"{int((m_pnl > 0).sum())}/{len(m_pnl)}"

    both_pos = (h1 > 0) and (h2 > 0)
    tag = "OK ✅" if (n >= 50 and net_pf >= 1.35 and both_pos) else ("MIXED" if net_p > 0 else "FAIL")
    return (
        f"{name:11s} | N:{n:3d} | WR:{net_wr:4.1f}% (R{raw_wr:4.1f}) | PF:{net_pf:4.2f} | "
        f"Net:{net_p:+7.0f} | H1:{h1:+6.0f} H2:{h2:+6.0f} | GM:{gm:5s} | DD:{dd:6.0f} | LS:{max_ls:2d} | {tag}"
    )


def send_telegram(text: str):
    tok = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    for i in range(0, len(text), 3800):
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": text[i:i + 3800]},
            timeout=20,
        )


def main():
    fyers = get_fyers_client()
    nf_df = fetch_symbol_5m(fyers, NIFTY_SYMBOL, LOOKBACK_DAYS)
    nf_ctx = build_nifty_context(nf_df)
    print(f"[NIFTY] Loaded {len(nf_df)} bars ({len(nf_ctx)} regime days)")

    all_dates = sorted(nf_ctx.keys())
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-06-15"

    all_trades = {k: [] for k in VARIANTS}
    loaded = 0
    for idx, sym in enumerate(SYMBOLS, 1):
        df = fetch_symbol_5m(fyers, sym, LOOKBACK_DAYS)
        if df.empty:
            print(f"[{idx:02d}/{len(SYMBOLS)}] {sym}: EMPTY")
            continue
        loaded += 1
        print(f"[{idx:02d}/{len(SYMBOLS)}] {sym}: {len(df)} bars ({df['date_str'].nunique()} days)")
        res = run_symbol(sym, df, nf_ctx)
        for k in VARIANTS:
            all_trades[k].extend(res[k])

    lines = [
        f"1Y NSE 5M DIAGNOSTIC V3 ({loaded}/{len(SYMBOLS)} stocks | Split: {mid_date})",
        f"Cap Rs{CAPITAL:.0f} | Risk Rs{RISK_RS:.0f} | MaxPos Rs{MAX_POS_VAL:.0f} | Top-2 by RVOL/Gap",
        "Gate: N>=50, NetPF>=1.35, BOTH H1>0 & H2>0 (No Overfit)",
        "-" * 108,
    ]
    for k in VARIANTS:
        lines.append(summarize(k, all_trades[k], mid_date))

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
