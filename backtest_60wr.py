#!/usr/bin/env python3
"""
FINAL STRESS TEST V4 — Real 1-Year NSE 5m Data (Zero-EMA)
Stress-tests V3 winners before live deployment:
  1. Slippage Stress : 0.025%/leg (Base), 0.05%/leg (Heavy), 0.10%/leg (Brutal 0.20% RT)
  2. Outlier Test    : Net P&L & PF AFTER removing top-3 biggest winning trades
  3. Exit Split      : % TGT vs % SL vs % EOD (checks RMS square-off exposure)
  4. Plateau Check   : RVOL (1.8x/2.0x/2.2x) & Body (55%/60%/65%) robustness
  5. Monthly Table   : Month-by-month Net P&L for ORB_LN_15R vs ORB_ALL_15R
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


def simulate_trade(day_df, entry_idx, side, sl_px, tgt_px, slip_pct, min_sl_pct=0.006, max_sl_pct=0.025):
    if entry_idx >= len(day_df) - 1:
        return None
    raw_entry = float(day_df["open"].iloc[entry_idx])

    if side == "LONG":
        if raw_entry <= sl_px or raw_entry >= tgt_px:
            return None
        sl_dist = raw_entry - sl_px
        entry_px = raw_entry * (1.0 + slip_pct)
    else:
        if raw_entry >= sl_px or raw_entry <= tgt_px:
            return None
        sl_dist = sl_px - raw_entry
        entry_px = raw_entry * (1.0 - slip_pct)

    sl_pct = sl_dist / raw_entry
    if sl_pct < min_sl_pct or sl_pct > max_sl_pct:
        return None

    qty = min(int(RISK_RS // sl_dist), int(MAX_POS_VAL // raw_entry))
    if qty < 1:
        return None

    exit_px = None
    exit_reason = "EOD"

    for j in range(entry_idx, len(day_df)):
        row = day_df.iloc[j]
        t_str = row["time_str"]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])

        if side == "LONG":
            if lo <= sl_px:
                exit_px, exit_reason = sl_px * (1.0 - slip_pct), "SL"
                break
            if hi >= tgt_px:
                exit_px, exit_reason = tgt_px * (1.0 - slip_pct), "TGT"
                break
        else:
            if hi >= sl_px:
                exit_px, exit_reason = sl_px * (1.0 + slip_pct), "SL"
                break
            if lo <= tgt_px:
                exit_px, exit_reason = tgt_px * (1.0 + slip_pct), "TGT"
                break

        if t_str >= "15:10":
            exit_px = cl * (1.0 - slip_pct if side == "LONG" else 1.0 + slip_pct)
            exit_reason = "EOD"
            break

    if exit_px is None:
        cl = float(day_df["close"].iloc[-1])
        exit_px = cl * (1.0 - slip_pct if side == "LONG" else 1.0 + slip_pct)

    if side == "LONG":
        gross = (exit_px - entry_px) * qty
        charges = fyers_intraday_charges(qty, entry_px, exit_px)
    else:
        gross = (entry_px - exit_px) * qty
        charges = fyers_intraday_charges(qty, exit_px, entry_px)

    return {
        "date": day_df["date_str"].iloc[0],
        "side": side,
        "charges": charges,
        "net": gross - charges,
        "reason": exit_reason,
    }


# ===================== STRESS RUNNER =====================
def collect_trades(symbol_dfs: dict, nf_ctx: dict, mode: str, slip_pct: float,
                   rvol_min: float = 2.0, body_min: float = 0.60, rr: float = 1.5):
    trades = []
    for sym, df in symbol_dfs.items():
        dates = sorted(df["date_str"].unique())
        if len(dates) < 25:
            continue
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

            if prev_close is not None and len(bar0) == 1:
                o0 = float(bar0["open"].iloc[0])
                h0 = float(bar0["high"].iloc[0])
                l0 = float(bar0["low"].iloc[0])
                c0 = float(bar0["close"].iloc[0])
                r0 = h0 - l0
                gap_pct = (o0 - prev_close) / prev_close
                e_est = float(day_df["open"].iloc[1])

                orb_taken = False
                if avg_v0_15 > 0 and v0 >= rvol_min * avg_v0_15 and r0 > 0:
                    rvol = v0 / avg_v0_15
                    body_ratio = abs(c0 - o0) / r0
                    if body_ratio >= body_min:
                        if c0 > o0 and c0 > prev_close and nf_bull:
                            sl_px = l0 * 0.999
                            rk = e_est - sl_px
                            if rk > 0:
                                tr = simulate_trade(day_df, 1, "LONG", sl_px, e_est + rr * rk, slip_pct)
                                if tr:
                                    tr["symbol"], tr["score"] = sym, rvol
                                    trades.append(tr)
                                    orb_taken = True
                        elif mode == "ORB_ALL" and c0 < o0 and c0 < prev_close and nf_bear:
                            sl_px = h0 * 1.001
                            rk = sl_px - e_est
                            if rk > 0:
                                tr = simulate_trade(day_df, 1, "SHORT", sl_px, e_est - rr * rk, slip_pct)
                                if tr:
                                    tr["symbol"], tr["score"] = sym, rvol
                                    trades.append(tr)
                                    orb_taken = True

                if mode == "COMBO" and not orb_taken and 0.008 <= gap_pct <= 0.025 and r0 > 0 and c0 < o0:
                    sl_px = h0 * 1.001
                    rk = sl_px - e_est
                    if rk > 0:
                        tr = simulate_trade(day_df, 1, "SHORT", sl_px, e_est - rr * rk, slip_pct)
                        if tr:
                            tr["symbol"], tr["score"] = sym, gap_pct * 50.0
                            trades.append(tr)

            if v0 > 0:
                open_vols.append(v0)
            prev_close = float(day_df["close"].iloc[-1])

    if not trades:
        return pd.DataFrame()
    df_t = pd.DataFrame(trades).sort_values(["date", "score"], ascending=[True, False])
    return df_t.groupby("date", group_keys=False).head(MAX_TRADES_PER_DAY).reset_index(drop=True)


def calc_metrics(df: pd.DataFrame, mid_date: str) -> dict:
    if df.empty:
        return {"n": 0}
    n = len(df)
    wr = 100.0 * (df["net"] > 0).sum() / n
    pos = float(df.loc[df["net"] > 0, "net"].sum())
    neg = abs(float(df.loc[df["net"] <= 0, "net"].sum()))
    pf = pos / neg if neg > 0 else 9.99
    net = float(df["net"].sum())
    eq = df["net"].cumsum()
    dd = float((eq - eq.cummax()).min())

    max_ls = cur_ls = 0
    for v in df["net"]:
        if v <= 0:
            cur_ls += 1
            max_ls = max(max_ls, cur_ls)
        else:
            cur_ls = 0

    h1 = float(df.loc[df["date"] < mid_date, "net"].sum())
    h2 = float(df.loc[df["date"] >= mid_date, "net"].sum())

    df_no3 = df.sort_values("net", ascending=False).iloc[3:] if n > 10 else df
    net_no3 = float(df_no3["net"].sum())
    pos_no3 = float(df_no3.loc[df_no3["net"] > 0, "net"].sum())
    neg_no3 = abs(float(df_no3.loc[df_no3["net"] <= 0, "net"].sum()))
    pf_no3 = pos_no3 / neg_no3 if neg_no3 > 0 else 9.99

    tgt_pct = 100.0 * (df["reason"] == "TGT").sum() / n
    sl_pct = 100.0 * (df["reason"] == "SL").sum() / n
    eod_pct = 100.0 * (df["reason"] == "EOD").sum() / n

    ym_pnl = df.groupby(df["date"].str.slice(0, 7))["net"].sum()
    gm = f"{int((ym_pnl > 0).sum())}/{len(ym_pnl)}"

    return {
        "n": n, "wr": wr, "pf": pf, "net": net, "dd": dd, "ls": max_ls,
        "h1": h1, "h2": h2, "gm": gm, "net_no3": net_no3, "pf_no3": pf_no3,
        "tgt_pct": tgt_pct, "sl_pct": sl_pct, "eod_pct": eod_pct, "ym_pnl": ym_pnl,
    }


def fmt_row(label: str, m: dict) -> str:
    if m.get("n", 0) == 0:
        return f"{label:20s} | NO TRADES"
    ok = "PASS" if (m["pf"] >= 1.25 and m["h1"] > 0 and m["h2"] > 0 and m["net_no3"] > 0) else "WARN"
    return (
        f"{label:20s} | N:{m['n']:3d} | WR:{m['wr']:4.1f}% | PF:{m['pf']:4.2f} | Net:{m['net']:+7.0f} | "
        f"H1:{m['h1']:+6.0f} H2:{m['h2']:+6.0f} | NoTop3:{m['net_no3']:+6.0f}(PF{m['pf_no3']:4.2f}) | "
        f"DD:{m['dd']:6.0f} | LS:{m['ls']:2d} | {ok}"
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
    all_dates = sorted(nf_ctx.keys())
    mid_date = all_dates[len(all_dates) // 2] if all_dates else "2026-06-24"

    symbol_dfs = {}
    for idx, sym in enumerate(SYMBOLS, 1):
        df = fetch_symbol_5m(fyers, sym, LOOKBACK_DAYS)
        if not df.empty:
            symbol_dfs[sym] = df
            print(f"[{idx:02d}/{len(SYMBOLS)}] {sym}: {len(df)} bars")

    lines = [
        f"FINAL STRESS TEST V4 ({len(symbol_dfs)}/30 stocks | Split: {mid_date})",
        "Gate: PF>=1.25, H1>0, H2>0, Profitable even WITHOUT Top-3 trades",
        "=" * 114,
        "1) SLIPPAGE STRESS (0.025% Base | 0.05% Heavy | 0.10%/leg = 0.20% RT Brutal)",
        "-" * 114,
    ]

    primary_dfs = {}
    configs = [
        ("ORB_LN_15R", "ORB_LN", 1.5),
        ("ORB_LN_20R", "ORB_LN", 2.0),
        ("ORB_ALL_15R", "ORB_ALL", 1.5),
        ("ORB_ALL_20R", "ORB_ALL", 2.0),
        ("COMBO_LN15+GAPSH15", "COMBO", 1.5),
    ]
    for name, mode, rr in configs:
        for slip, stag in [(0.00025, "0.025%"), (0.0005, "0.05%"), (0.0010, "0.10%")]:
            df_t = collect_trades(symbol_dfs, nf_ctx, mode, slip_pct=slip, rr=rr)
            m = calc_metrics(df_t, mid_date)
            lines.append(fmt_row(f"{name}@{stag}", m))
            if slip == 0.0005:
                primary_dfs[name] = (df_t, m)

    lines.append("=" * 114)
    lines.append("2) EXIT BREAKDOWN @ 0.05%/leg (Checks RMS Auto-Square-Off Exposure)")
    for name in ["ORB_LN_15R", "ORB_ALL_15R", "ORB_ALL_20R"]:
        _, m = primary_dfs[name]
        if m.get("n", 0) > 0:
            lines.append(
                f"{name:14s} | TGT:{m['tgt_pct']:4.1f}% | SL:{m['sl_pct']:4.1f}% | "
                f"EOD(15:10):{m['eod_pct']:4.1f}% | GreenMonths:{m['gm']}"
            )

    lines.append("=" * 114)
    lines.append("3) PARAMETER PLATEAU CHECK @ 0.05%/leg (No Overfit Check)")
    for rv, bd in [(1.8, 0.55), (1.8, 0.60), (2.0, 0.60), (2.2, 0.60), (2.0, 0.65)]:
        m_ln = calc_metrics(
            collect_trades(symbol_dfs, nf_ctx, "ORB_LN", 0.0005, rvol_min=rv, body_min=bd, rr=1.5),
            mid_date,
        )
        m_al = calc_metrics(
            collect_trades(symbol_dfs, nf_ctx, "ORB_ALL", 0.0005, rvol_min=rv, body_min=bd, rr=1.5),
            mid_date,
        )
        lines.append(
            f"RVOL>={rv:.1f} Body>={int(bd*100)}% | "
            f"LN15: N{m_ln.get('n',0):3d} PF{m_ln.get('pf',0):4.2f} Net{m_ln.get('net',0):+6.0f} | "
            f"ALL15: N{m_al.get('n',0):3d} PF{m_al.get('pf',0):4.2f} Net{m_al.get('net',0):+6.0f}"
        )

    lines.append("=" * 114)
    lines.append("4) MONTHLY NET P&L @ 0.05%/leg (ORB_LN_15R vs ORB_ALL_15R)")
    ym_ln = primary_dfs["ORB_LN_15R"][1].get("ym_pnl", pd.Series(dtype=float))
    ym_al = primary_dfs["ORB_ALL_15R"][1].get("ym_pnl", pd.Series(dtype=float))
    all_ym = sorted(set(ym_ln.index).union(set(ym_al.index)))
    for ym in all_ym:
        v1 = ym_ln.get(ym, 0.0)
        v2 = ym_al.get(ym, 0.0)
        lines.append(f"{ym} | ORB_LN_15R: Rs{v1:+7.0f} | ORB_ALL_15R: Rs{v2:+7.0f}")

    report = "\n".join(lines)
    print("\n" + report)
    send_telegram(report)


if __name__ == "__main__":
    main()
