#!/usr/bin/env python3
"""
ALL-WEATHER ENGINE #2 — B1_M4_BULL_MOMENTUM + P3_GOLDBEES LIVE SCANNER
======================================================================
MANUAL EXECUTION ONLY — Strictly READ-ONLY FYERS v3 scanner + Telegram alerts.
ZERO order placement APIs exist anywhere in this script.

Certified Strategy Rules (3Y Audited: +131.5% Net | -12.8% MaxDD | Calmar 3.42):
  1. BEAR_ACTIVE  (Nifty 20DMA < 50DMA & ER10 >= 0.20):
       -> MANDATORY EXIT ALL (CNC Stocks + GOLDBEES) -> 100% Cash for LIVE S1_C1_WHIPSAW_ER20.
  2. BULL_TREND   (Nifty 20DMA >= 50DMA & Close > 20DMA):
       -> Rebalance on 1st trading day of each calendar month (or when --force-rebalance):
          - Rank 122 NSE stocks by (0.55*Ret120 + 0.45*Ret60) / ATR14_pct
            (Filter: Close > 100DMA, Ret120 > 5%, Ret60 > 0%, ATR% > 0.5%, Close > Rs 50).
          - SELL held stock if dropped outside Top-12 OR Close < 100DMA.
          - BUY up to 3 slots (max 1/sector, Price <= 40% portfolio equity, 22-trading-day SL cooldown)
            ONLY IF causal T-1 FII Index Futures Long% <= 70.0% (euphoria guard).
          - If GOLDBEES is held and new Bull equity slot(s) open -> SELL GOLDBEES first to fund equity.
       -> Daily Check (every trading day): Hard -12% Stop-Loss check on all held stocks.
  3. CHOP_SIDEWAYS (all other days):
       -> Hold existing Bull stocks (no new equity buys; daily -12% SL still active).
       -> P3 Defensive Parking: If idle cash >= Rs 6,000 and no GOLDBEES held and
          GOLDBEES Close > 50DMA -> BUY NSE:GOLDBEES-EQ.
       -> If GOLDBEES held and Close < 50DMA -> SELL GOLDBEES to Cash.

Usage:
  python3 b1_bull_mom_live.py                         # Daily 15:05 IST live scan
  python3 b1_bull_mom_live.py --force-rebalance       # Force rebalance check today (e.g. initial deploy)
  python3 b1_bull_mom_live.py --dry-run               # Scan without modifying state files
  python3 b1_bull_mom_live.py --record-buy SYMBOL QTY PRICE
  python3 b1_bull_mom_live.py --record-sell SYMBOL PRICE [--reason STOP_LOSS|RANK_OR_MA|BEAR_HANDOFF|MANUAL]
  python3 b1_bull_mom_live.py --set-cash AMOUNT
  python3 b1_bull_mom_live.py --selftest              # Offline end-to-end verification
"""

from __future__ import annotations

import argparse
import base64
import bisect
import csv
import hashlib
import hmac
import html
import io
import json
import os
import re
import struct
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import numpy as np
import requests

try:
    from fyers_apiv3 import fyersModel
except ImportError:
    fyersModel = None

IST = timezone(timedelta(hours=5, minutes=30))

# Locked Certified Parameters
DEFAULT_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")
MAX_SLOTS = 3
RANK_BUFFER = 12
HARD_SL_PCT = 0.12          # -12% hard stop-loss
SL_COOLDOWN_CAL_DAYS = 32   # ~22 NSE trading days
MAX_PRICE_FRAC = 0.40       # Single share <= 40% of total portfolio equity
FII_MAX_LONG_PCT = 70.0     # T-1 FII Index Futures Long% euphoria cap
MIN_GOLD_CASH = 6000.0      # Minimum idle cash to park in GOLDBEES
DATA_API_MAX_PER_MIN = int(os.getenv("DATA_API_MAX_PER_MIN", "48") or "48")

NIFTY_SYMBOL = "NSE:NIFTY50-INDEX"
GOLD_SYMBOL = "NSE:GOLDBEES-EQ"

CACHE_DIR = Path(os.getenv("BT_DAILY_CACHE_DIR", "bt_daily_cache"))
STATE_FILE = Path(os.getenv("B1_STATE_FILE", "state/b1_portfolio_state.json"))
TRADE_LOG_CSV = Path(os.getenv("B1_TRADE_LOG_CSV", "state/b1_trade_log.csv"))
FII_CSV = Path(os.getenv("FII_CSV_PATH", "state/fii_oi_3y.csv"))
REPORT_DIR = Path(os.getenv("BT_REPORT_DIR", "bt_reports"))

SECTOR_MAP: Dict[str, str] = {
    "HDFCBANK":"BANK","ICICIBANK":"BANK","SBIN":"BANK","KOTAKBANK":"BANK","AXISBANK":"BANK","INDUSINDBK":"BANK",
    "PNB":"BANK","BANKBARODA":"BANK","BANKINDIA":"BANK","CANBK":"BANK","UNIONBANK":"BANK","IDFCFIRSTB":"BANK",
    "FEDERALBNK":"BANK","AUBANK":"BANK","BANDHANBNK":"BANK","IOB":"BANK",
    "BAJFINANCE":"FIN","BAJAJFINSV":"FIN","SBILIFE":"FIN","HDFCLIFE":"FIN","CHOLAFIN":"FIN",
    "SHRIRAMFIN":"FIN","MUTHOOTFIN":"FIN","PFC":"FIN","RECLTD":"FIN",
    "TCS":"IT","INFY":"IT","HCLTECH":"IT","WIPRO":"IT","TECHM":"IT","PERSISTENT":"IT","COFORGE":"IT","ECLERX":"IT",
    "LTIM":"IT","MPHASIS":"IT","LTTS":"IT","KPITTECH":"IT","OFSS":"IT","CYIENT":"IT",
    "MARUTI":"AUTO","M&M":"AUTO","EICHERMOT":"AUTO","HEROMOTOCO":"AUTO","TVSMOTOR":"AUTO",
    "TATAMOTORS":"AUTO","BAJAJ-AUTO":"AUTO","ASHOKLEY":"AUTO","MOTHERSON":"AUTO","BOSCHLTD":"AUTO","TIINDIA":"AUTO","EXIDEIND":"AUTO",
    "SUNPHARMA":"PHARMA","DRREDDY":"PHARMA","CIPLA":"PHARMA","LUPIN":"PHARMA",
    "APOLLOHOSP":"PHARMA","DIVISLAB":"PHARMA","BIOCON":"PHARMA","AUROPHARMA":"PHARMA","ALKEM":"PHARMA","TORNTPHARM":"PHARMA","MAXHEALTH":"PHARMA",
    "TATASTEEL":"METAL","JSWSTEEL":"METAL","HINDALCO":"METAL","VEDL":"METAL","COALINDIA":"METAL",
    "NMDC":"METAL","NATIONALUM":"METAL","SAIL":"METAL","JINDALSTEL":"METAL","APLAPOLLO":"METAL",
    "RELIANCE":"ENERGY","ONGC":"ENERGY","BPCL":"ENERGY","NTPC":"ENERGY","POWERGRID":"ENERGY",
    "IOC":"ENERGY","GAIL":"ENERGY","TATAPOWER":"ENERGY","SJVN":"ENERGY","NHPC":"ENERGY","ADANIGREEN":"ENERGY","ATGL":"ENERGY",
    "ITC":"FMCG","HINDUNILVR":"FMCG","NESTLEIND":"FMCG","ASIANPAINT":"FMCG",
    "DABUR":"FMCG","GODREJCP":"FMCG","MARICO":"FMCG","BRITANNIA":"FMCG","VBL":"FMCG","COLPAL":"FMCG","TATACONSUM":"FMCG","JUBLFOOD":"FMCG",
    "TITAN":"CONS","TRENT":"CONS","DIXON":"CONS","IRCTC":"CONS",
    "ULTRACEMCO":"CEMENT","GRASIM":"CEMENT","AMBUJACEM":"CEMENT",
    "LT":"INFRA","ADANIENT":"INFRA","ADANIPORTS":"INFRA","DLF":"INFRA","BEL":"INFRA","HAL":"INFRA",
    "POLYCAB":"INFRA","LINDEINDIA":"INFRA","BHARTIARTL":"INFRA","SIEMENS":"INFRA","ABB":"INFRA",
    "CGPOWER":"INFRA","HAVELLS":"INFRA","MAZDOCK":"INFRA","RVNL":"INFRA","IRFC":"INFRA",
    "LODHA":"REALTY","OBEROIRLTY":"REALTY","PRESTIGE":"REALTY","GODREJPROP":"REALTY",
}

SYMBOL_ALIASES: Dict[str, str] = {"TATAMOTORS": "TMPV"}

NSE_FII_URLS = [
    "https://nsearchives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv",
    "https://archives.nseindia.com/content/nsccl/fao_participant_oi_{ddmmyyyy}.csv",
]

FII_FIELDS = [
    "date",
    "fii_fut_long", "fii_fut_short", "fii_fut_net", "fii_long_pct",
    "client_fut_long", "client_fut_short", "client_long_pct",
    "dii_fut_net", "pro_fut_net",
    "fii_call_net", "fii_put_net",
]


def now_ist() -> datetime:
    return datetime.now(IST)


def log(msg: str) -> None:
    print(f"[{now_ist().strftime('%H:%M:%S')} IST] {msg}", flush=True)


def get_env_first(*names: str, default: str = "") -> str:
    for n in names:
        val = os.getenv(n, "").strip()
        if val:
            return val
    return default


def send_telegram(text: str) -> None:
    tok = get_env_first("TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN", "BOT_TOKEN")
    cid = get_env_first("TELEGRAM_CHAT_ID", "TG_CHAT_ID", "CHAT_ID")
    if not tok or not cid:
        log("[TG INFO] Telegram env not set; skipping push.")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
        if r.status_code != 200:
            log(f"[TG WARN] HTTP {r.status_code}: {r.text[:200]}")
    except Exception as exc:
        log(f"[TG WARN] {exc}")


# ---------------------------------------------------------------------------
# PERSISTENT PORTFOLIO STATE & MANUAL FILL RECORDING
# ---------------------------------------------------------------------------
def default_state() -> Dict[str, Any]:
    return {
        "version": "B1_M4_P3_v1",
        "execution_mode": "MANUAL_ALERTS_ONLY",
        "start_capital": DEFAULT_CAPITAL,
        "cash": DEFAULT_CAPITAL,
        "positions": {},       # sym -> {"qty": int, "entry_px": float, "entry_date": "YYYY-MM-DD", "sector": str}
        "gold_pos": None,      # None or {"qty": int, "entry_px": float, "entry_date": "YYYY-MM-DD"}
        "sl_cooldowns": {},    # sym -> "YYYY-MM-DD" (cooldown_until calendar date)
        "last_rebalance_month": "",
        "last_regime": "",
        "last_scan_date": "",
        "updated_at_ist": "",
    }


def load_state(path: Path = STATE_FILE) -> Dict[str, Any]:
    if not path.exists():
        return default_state()
    raw = json.loads(path.read_text(encoding="utf-8"))
    st = default_state()
    st.update(raw)
    if not isinstance(st.get("positions"), dict):
        st["positions"] = {}
    if not isinstance(st.get("sl_cooldowns"), dict):
        st["sl_cooldowns"] = {}
    return st


def save_state(state: Dict[str, Any], path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at_ist"] = now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
    path.write_text(json.dumps(state, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def append_trade_log(row: Dict[str, Any], path: Path = TRADE_LOG_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["date", "action", "symbol", "qty", "entry_px", "exit_px", "gross_pnl", "est_cost", "net_pnl", "reason"]
    write_hdr = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if write_hdr:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in fields})


def record_manual_buy(symbol: str, qty: int, price: float, trade_date: Optional[str] = None, state_path: Path = STATE_FILE, log_path: Path = TRADE_LOG_CSV) -> str:
    sym = symbol.strip().upper().replace("NSE:", "").replace("-EQ", "")
    if qty <= 0 or price <= 0:
        raise ValueError("qty and price must be > 0")
    d = trade_date or now_ist().strftime("%Y-%m-%d")
    st = load_state(state_path)
    spend = qty * price
    if sym == "GOLDBEES":
        gp = st.get("gold_pos")
        if gp:
            tot_q = int(gp["qty"]) + qty
            avg_px = (float(gp["entry_px"]) * int(gp["qty"]) + spend) / tot_q
            st["gold_pos"] = {"qty": tot_q, "entry_px": round(avg_px, 2), "entry_date": gp["entry_date"]}
        else:
            st["gold_pos"] = {"qty": qty, "entry_px": round(price, 2), "entry_date": d}
    else:
        pos = st["positions"].get(sym)
        if pos:
            tot_q = int(pos["qty"]) + qty
            avg_px = (float(pos["entry_px"]) * int(pos["qty"]) + spend) / tot_q
            st["positions"][sym] = {
                "qty": tot_q, "entry_px": round(avg_px, 2), "entry_date": pos["entry_date"],
                "sector": SECTOR_MAP.get(sym, "OTHER"),
            }
        else:
            st["positions"][sym] = {
                "qty": qty, "entry_px": round(price, 2), "entry_date": d,
                "sector": SECTOR_MAP.get(sym, "OTHER"),
            }
        st["last_rebalance_month"] = d[:7]

    st["cash"] = round(max(0.0, float(st["cash"]) - spend), 2)
    save_state(st, state_path)
    append_trade_log({
        "date": d, "action": "BUY", "symbol": sym, "qty": qty,
        "entry_px": round(price, 2), "exit_px": "", "gross_pnl": "", "est_cost": "", "net_pnl": "", "reason": "MANUAL_FILL",
    }, log_path)
    return f"Recorded BUY {sym} x{qty} @ Rs {price:.2f} (Spend Rs {spend:,.0f} | Cash left Rs {st['cash']:,.0f})"


def record_manual_sell(symbol: str, price: float, reason: str = "MANUAL", trade_date: Optional[str] = None, state_path: Path = STATE_FILE, log_path: Path = TRADE_LOG_CSV) -> str:
    sym = symbol.strip().upper().replace("NSE:", "").replace("-EQ", "")
    if price <= 0:
        raise ValueError("price must be > 0")
    d = trade_date or now_ist().strftime("%Y-%m-%d")
    st = load_state(state_path)
    is_gold = (sym == "GOLDBEES")

    if is_gold:
        gp = st.get("gold_pos")
        if not gp:
            raise RuntimeError("No GOLDBEES position found in state.")
        qty, en_px = int(gp["qty"]), float(gp["entry_px"])
        st["gold_pos"] = None
        var_rate = 0.0008
    else:
        pos = st["positions"].pop(sym, None)
        if not pos:
            raise RuntimeError(f"No equity position for {sym} found in state.")
        qty, en_px = int(pos["qty"]), float(pos["entry_px"])
        var_rate = 0.00325
        if reason.upper() == "STOP_LOSS":
            cd_until = (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=SL_COOLDOWN_CAL_DAYS)).strftime("%Y-%m-%d")
            st["sl_cooldowns"][sym] = cd_until

    gross = (price - en_px) * qty
    est_cost = ((en_px * qty + price * qty) * 0.5 * var_rate) + 15.34
    net = gross - est_cost
    st["cash"] = round(float(st["cash"]) + (price * qty) - est_cost, 2)
    save_state(st, state_path)
    append_trade_log({
        "date": d, "action": "SELL", "symbol": sym, "qty": qty,
        "entry_px": round(en_px, 2), "exit_px": round(price, 2),
        "gross_pnl": round(gross, 2), "est_cost": round(est_cost, 2), "net_pnl": round(net, 2),
        "reason": reason.upper(),
    }, log_path)
    return f"Recorded SELL {sym} x{qty} @ Rs {price:.2f} | Net Rs {net:+,.0f} ({reason.upper()}) | Cash Rs {st['cash']:,.0f}"


def set_manual_cash(amount: float, state_path: Path = STATE_FILE) -> str:
    if amount < 0:
        raise ValueError("cash cannot be negative")
    st = load_state(state_path)
    st["cash"] = round(float(amount), 2)
    save_state(st, state_path)
    return f"Updated strategy cash to Rs {st['cash']:,.2f}"


# ---------------------------------------------------------------------------
# NSE FII PARTICIPANT OI LOADER + BEST-EFFORT INCREMENTAL SYNC
# ---------------------------------------------------------------------------
def parse_nse_fii_csv(raw_text: str, date_str: str) -> Optional[Dict[str, Any]]:
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    h_idx = -1
    for i, ln in enumerate(lines[:5]):
        low = ln.lower()
        if "client type" in low and "future index long" in low:
            h_idx = i
            break
    if h_idx < 0:
        return None
    reader = csv.reader(io.StringIO("\n".join(lines[h_idx:])))
    headers = [h.strip().lower() for h in next(reader)]

    def cidx(needle: str) -> int:
        for i, h in enumerate(headers):
            if needle in h:
                return i
        return -1

    it, ifl, ifs = cidx("client type"), cidx("future index long"), cidx("future index short")
    icl, ics, ipl, ips = cidx("option index call long"), cidx("option index call short"), cidx("option index put long"), cidx("option index put short")
    if min(it, ifl, ifs) < 0:
        return None

    def _n(row: List[str], idx: int) -> int:
        if idx < 0 or idx >= len(row):
            return 0
        try:
            return int(float(row[idx].replace(",", "").strip()))
        except ValueError:
            return 0

    roles: Dict[str, Dict[str, int]] = {}
    for row in reader:
        if not row or len(row) <= max(it, ifl, ifs):
            continue
        r = row[it].strip().upper()
        if r in ("FII", "DII", "PRO", "CLIENT"):
            roles[r] = {"fl": _n(row, ifl), "fs": _n(row, ifs), "cl": _n(row, icl), "cs": _n(row, ics), "pl": _n(row, ipl), "ps": _n(row, ips)}
    if "FII" not in roles or "CLIENT" not in roles:
        return None
    fii, cli = roles["FII"], roles["CLIENT"]
    dii, pro = roles.get("DII", {"fl": 0, "fs": 0}), roles.get("PRO", {"fl": 0, "fs": 0})
    f_tot = fii["fl"] + fii["fs"]
    c_tot = cli["fl"] + cli["fs"]
    if f_tot <= 0:
        return None
    return {
        "date": date_str,
        "fii_fut_long": fii["fl"], "fii_fut_short": fii["fs"], "fii_fut_net": fii["fl"] - fii["fs"],
        "fii_long_pct": round(fii["fl"] / f_tot * 100.0, 2),
        "client_fut_long": cli["fl"], "client_fut_short": cli["fs"],
        "client_long_pct": round((cli["fl"] / c_tot * 100.0) if c_tot > 0 else 50.0, 2),
        "dii_fut_net": dii["fl"] - dii["fs"], "pro_fut_net": pro["fl"] - pro["fs"],
        "fii_call_net": fii["cl"] - fii["cs"], "fii_put_net": fii["pl"] - fii["ps"],
    }


def load_and_refresh_fii(today_str: str, csv_path: Path = FII_CSV, allow_web_sync: bool = True) -> Tuple[Optional[Dict[str, Any]], int]:
    """
    Returns (latest_t_minus_1_fii_record, staleness_calendar_days).
    Best-effort refreshes last 7 calendar days from NSE archives if stale; never crashes on NSE 403.
    """
    rows_by_d: Dict[str, Dict[str, Any]] = {}
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("date"):
                    rows_by_d[r["date"].strip()] = r

    today_dt = datetime.strptime(today_str, "%Y-%m-%d")
    prior_dates = sorted(d for d in rows_by_d if d < today_str)
    latest_d = prior_dates[-1] if prior_dates else ""
    stale_days = (today_dt - datetime.strptime(latest_d, "%Y-%m-%d")).days if latest_d else 999

    if allow_web_sync and stale_days > 1:
        sess = requests.Session()
        sess.headers.update({
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "text/csv,text/plain,*/*",
            "Referer": "https://www.nseindia.com/all-reports-derivatives",
        })
        added = 0
        for back in range(1, min(stale_days + 1, 10)):
            dt = today_dt - timedelta(days=back)
            if dt.weekday() >= 5:
                continue
            ds = dt.strftime("%Y-%m-%d")
            if ds in rows_by_d:
                continue
            ddmmyyyy = dt.strftime("%d%m%Y")
            for tmpl in NSE_FII_URLS:
                try:
                    resp = sess.get(tmpl.format(ddmmyyyy=ddmmyyyy), timeout=8)
                    if resp.status_code == 200 and "Client Type" in resp.text:
                        parsed = parse_nse_fii_csv(resp.text, ds)
                        if parsed:
                            rows_by_d[ds] = parsed
                            added += 1
                            break
                except Exception:
                    continue
        if added > 0:
            csv_path.parent.mkdir(parents=True, exist_ok=True)
            with csv_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=FII_FIELDS)
                w.writeheader()
                for d in sorted(rows_by_d.keys()):
                    w.writerow(rows_by_d[d])
            log(f"[FII SYNC] Added {added} fresh NSE FII rows to {csv_path}.")
            prior_dates = sorted(d for d in rows_by_d if d < today_str)
            latest_d = prior_dates[-1] if prior_dates else ""
            stale_days = (today_dt - datetime.strptime(latest_d, "%Y-%m-%d")).days if latest_d else 999

    if not latest_d:
        return None, 999
    rec = rows_by_d[latest_d]
    return {
        "date": latest_d,
        "fii_long_pct": float(rec["fii_long_pct"]),
        "client_long_pct": float(rec.get("client_long_pct", 50.0)),
        "fii_fut_net": float(rec.get("fii_fut_net", 0.0)),
    }, stale_days


# ---------------------------------------------------------------------------
# READ-ONLY FYERS v3 CLIENT (TOTP AUTH + INCREMENTAL CACHE + BATCH QUOTES)
# ---------------------------------------------------------------------------
def generate_totp(secret_b32: str, interval: int = 30, digits: int = 6) -> str:
    cleaned = re.sub(r"\s+", "", secret_b32).upper()
    pad = (-len(cleaned)) % 8
    key = base64.b32decode(cleaned + ("=" * pad), casefold=True)
    counter = int(time.time() // interval)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def _normalize_client_id(raw_app_id: str) -> Tuple[str, str, str]:
    raw = raw_app_id.strip()
    if "-" in raw:
        prefix, app_type = raw.rsplit("-", 1)
        return raw, prefix, app_type
    return f"{raw}-100", raw, "100"


def _discover_redirect_uris() -> List[str]:
    uris: List[str] = []
    env_uri = get_env_first("FYERS_REDIRECT_URI", "REDIRECT_URI")
    if env_uri:
        uris.append(env_uri)
    for d in (
        "https://trade.fyers.in/api-login/redirect-uri/index.html",
        "https://127.0.0.1/",
        "https://127.0.0.1",
        "https://127.0.0.1:5000/",
        "https://www.google.com/",
        "https://localhost/",
    ):
        if d not in uris:
            uris.append(d)
    return uris


def fyers_totp_auto_login(fy_id: str, totp_key: str, pin: str, raw_app_id: str, secret_key: str) -> Tuple[str, str]:
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"})
    full_client_id, app_id_prefix, app_type = _normalize_client_id(raw_app_id)
    fy_id_b64 = base64.b64encode(fy_id.strip().encode("utf-8")).decode("utf-8")
    pin_b64 = base64.b64encode(pin.strip().encode("utf-8")).decode("utf-8")

    r1 = sess.post("https://api-t2.fyers.in/vagator/v2/send_login_otp_v2", json={"fy_id": fy_id_b64, "app_id": "2"}, timeout=20).json()
    req_key = r1.get("request_key")
    if not req_key:
        raise RuntimeError(f"TOTP step 1 failed: {r1}")
    if (int(time.time()) % 30) >= 27:
        time.sleep(4.0)
    r2 = sess.post("https://api-t2.fyers.in/vagator/v2/verify_otp", json={"request_key": req_key, "otp": generate_totp(totp_key)}, timeout=20).json()
    req_key2 = r2.get("request_key")
    if not req_key2:
        raise RuntimeError(f"TOTP step 2 failed: {r2}")
    r3 = sess.post(
        "https://api-t2.fyers.in/vagator/v2/verify_pin_v2",
        json={"request_key": req_key2, "identity_type": "pin", "identifier": pin_b64},
        timeout=20,
    ).json()
    trade_token = (r3.get("data") or {}).get("access_token")
    if not trade_token:
        raise RuntimeError(f"TOTP step 3 failed: {r3}")
    auth_code = None
    for redir in _discover_redirect_uris():
        r4 = sess.post(
            "https://api-t1.fyers.in/api/v3/token",
            headers={"Authorization": f"Bearer {trade_token}"},
            json={
                "fyers_id": fy_id.strip(), "app_id": app_id_prefix, "redirect_uri": redir,
                "appType": app_type, "code_challenge": "", "state": "None", "scope": "",
                "nonce": "", "response_type": "code", "create_cookie": True,
            },
            timeout=20,
        ).json()
        url_str = r4.get("Url") or r4.get("url") or ""
        if url_str:
            qs = parse_qs(urlparse(url_str).query)
            if qs.get("auth_code"):
                auth_code = qs["auth_code"][0]
                break
    if not auth_code:
        raise RuntimeError("TOTP step 4 failed.")
    app_hash = hashlib.sha256(f"{full_client_id}:{secret_key.strip()}".encode("utf-8")).hexdigest()
    r5 = sess.post(
        "https://api-t1.fyers.in/api/v3/validate-authcode",
        json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code},
        timeout=20,
    ).json()
    token = r5.get("access_token")
    if not token:
        raise RuntimeError(f"TOTP step 5 failed: {r5}")
    log(f"[AUTH] Read-only FYERS v3 token ready for {full_client_id}.")
    return full_client_id, str(token)


class ReadOnlyFyersData:
    def __init__(self, fyers_obj: Any, max_per_min: int = DATA_API_MAX_PER_MIN):
        self.fyers = fyers_obj
        self.max_per_min = max_per_min
        self._ts: List[float] = []
        self.calls = 0

    def _pace(self) -> None:
        now = time.monotonic()
        self._ts = [t for t in self._ts if (now - t) < 61.0]
        if len(self._ts) >= self.max_per_min:
            wait = 61.2 - (now - self._ts[0])
            if wait > 0:
                time.sleep(wait)
        min_gap = 60.5 / float(max(10, self.max_per_min))
        if self._ts:
            elapsed = time.monotonic() - self._ts[-1]
            if elapsed < min_gap:
                time.sleep(min_gap - elapsed)
        self._ts.append(time.monotonic())
        self.calls += 1

    def fetch_daily_range(self, fyers_sym: str, start_dt: datetime, end_dt: datetime) -> List[List[Any]]:
        merged: Dict[str, List[Any]] = {}
        cur = start_dt
        while cur <= end_dt:
            chunk_end = min(end_dt, cur + timedelta(days=340))
            self._pace()
            resp = self.fyers.history(
                data={
                    "symbol": fyers_sym, "resolution": "D", "date_format": "1",
                    "range_from": cur.strftime("%Y-%m-%d"), "range_to": chunk_end.strftime("%Y-%m-%d"),
                    "cont_flag": "1",
                }
            )
            if isinstance(resp, dict) and resp.get("code") == -429:
                log("[RATE LIMIT] Hit -429 -> cooling down 65s...")
                time.sleep(65.0)
                continue
            for row in (resp.get("candles") or []) if isinstance(resp, dict) else []:
                d_str = datetime.fromtimestamp(row[0], tz=IST).strftime("%Y-%m-%d")
                merged[d_str] = [d_str, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])]
            cur = chunk_end + timedelta(days=1)
        return [merged[k] for k in sorted(merged.keys())]

    def fetch_live_quotes(self, fyers_syms: List[str]) -> Dict[str, Dict[str, float]]:
        """Batch live quotes (50 symbols/call -> 3 API calls for entire 124-symbol universe!)."""
        out: Dict[str, Dict[str, float]] = {}
        for i in range(0, len(fyers_syms), 50):
            batch = fyers_syms[i : i + 50]
            self._pace()
            try:
                resp = self.fyers.quotes(data={"symbols": ",".join(batch)})
            except Exception as exc:
                log(f"[QUOTES WARN] batch {i}: {exc}")
                continue
            for item in (resp.get("d") or []) if isinstance(resp, dict) else []:
                n = item.get("n") or ""
                v = item.get("v") or {}
                lp = float(v.get("lp") or 0.0)
                if lp <= 0:
                    continue
                op = float(v.get("open_price") or lp)
                hi = float(v.get("high_price") or max(op, lp))
                lo = float(v.get("low_price") or min(op, lp))
                vol = float(v.get("volume") or 0.0)
                out[n] = {"o": op, "h": hi, "l": lo, "c": lp, "v": vol}
        return out

    def fetch_broker_snapshot(self) -> Dict[str, Any]:
        """Read-only broker holdings + available cash check for reconciliation banner."""
        snap: Dict[str, Any] = {"ok": False, "avail_cash": None, "holdings": {}}
        try:
            f_resp = self.fyers.funds()
            for item in (f_resp.get("fund_limit") or []) if isinstance(f_resp, dict) else []:
                title = str(item.get("title") or "").lower()
                if "available balance" in title or "clear balance" in title:
                    snap["avail_cash"] = float(item.get("equityAmount") or 0.0)
                    break
            h_resp = self.fyers.holdings()
            for h in (h_resp.get("holdings") or []) if isinstance(h_resp, dict) else []:
                raw_sym = str(h.get("symbol") or "").replace("NSE:", "").replace("-EQ", "").strip().upper()
                qty = int(h.get("quantity") or 0) + int(h.get("t1Quantity") or 0)
                if raw_sym and qty > 0:
                    snap["holdings"][raw_sym] = {"qty": qty, "avg_px": float(h.get("costPrice") or 0.0)}
            snap["ok"] = True
        except Exception as exc:
            log(f"[BROKER SNAP WARN] {exc}")
        return snap


def build_fyers_client() -> ReadOnlyFyersData:
    if fyersModel is None:
        raise RuntimeError("fyers-apiv3 not installed.")
    raw_app_id = get_env_first("FYERS_APP_ID", "FYERS_CLIENT_ID")
    access_token = get_env_first("FYERS_ACCESS_TOKEN", "FYERS_TOKEN")
    cid, _, _ = _normalize_client_id(raw_app_id)
    if access_token:
        if ":" in access_token:
            access_token = access_token.split(":", 1)[1].strip()
        tok = access_token
    else:
        cid, tok = fyers_totp_auto_login(
            get_env_first("FYERS_ID", "FYERS_USER_ID"),
            get_env_first("FYERS_TOTP_KEY", "TOTP_KEY"),
            get_env_first("FYERS_PIN", "PIN"),
            raw_app_id,
            get_env_first("FYERS_SECRET_KEY", "SECRET_KEY"),
        )
    return ReadOnlyFyersData(fyersModel.FyersModel(client_id=cid, token=tok, is_async=False, log_path=""))


def load_and_update_market_data(client: ReadOnlyFyersData, today_str: str) -> Tuple[List[List[Any]], List[List[Any]], Dict[str, List[List[Any]]], bool]:
    """
    Loads 3Y EOD history from `bt_daily_cache/`, incrementally refreshes any missing
    completed EOD days (< today) in 1 tiny call/stock, saves clean EOD cache, and
    appends TODAY'S live 15:05 IST candle in memory via batch `quotes()` (3 calls!).
    Returns (nifty_rows, gold_rows, stocks_rows, is_market_live_today).
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    today_dt = datetime.strptime(today_str, "%Y-%m-%d")
    yest_dt = today_dt - timedelta(days=1)
    yest_str = yest_dt.strftime("%Y-%m-%d")
    min_hist_start = today_dt - timedelta(days=260)  # Need >=130 trading days (~200 cal days)

    def _sync_one(cache_name: str, fyers_sym: str, alt_sym: Optional[str] = None) -> Tuple[List[List[Any]], str]:
        f = CACHE_DIR / f"{cache_name}.json"
        rows: List[List[Any]] = []
        used_sym = fyers_sym
        if f.exists():
            try:
                rows = [r for r in json.loads(f.read_text(encoding="utf-8")) if r[0] < today_str]
            except Exception:
                rows = []
        last_d = rows[-1][0] if rows else ""
        need_fetch = False
        if len(rows) < 130:
            fetch_from = min_hist_start
            need_fetch = True
        else:
            last_dt = datetime.strptime(last_d, "%Y-%m-%d")
            cur = last_dt + timedelta(days=1)
            while cur <= yest_dt:
                if cur.weekday() < 5:
                    need_fetch = True
                    break
                cur += timedelta(days=1)
            fetch_from = last_dt - timedelta(days=2)

        if need_fetch:
            new_rows = client.fetch_daily_range(fyers_sym, fetch_from, yest_dt)
            if len(new_rows) == 0 and alt_sym:
                new_rows = client.fetch_daily_range(alt_sym, fetch_from, yest_dt)
                if len(new_rows) > 0:
                    used_sym = alt_sym
            merged = {r[0]: r for r in rows}
            for r in new_rows:
                if r[0] < today_str:
                    merged[r[0]] = r
            rows = [merged[k] for k in sorted(merged.keys())]
            if rows:
                f.write_text(json.dumps(rows), encoding="utf-8")
        return rows, used_sym

    log("[DATA] Syncing EOD cache (< today) for Nifty, GOLDBEES & 123 stocks...")
    nifty_eod, _ = _sync_one("NIFTY50", NIFTY_SYMBOL)
    gold_eod, _ = _sync_one("GOLDBEES", GOLD_SYMBOL)
    stocks_eod: Dict[str, List[List[Any]]] = {}
    resolved_fyers: Dict[str, str] = {}
    for sym in SECTOR_MAP:
        alt = f"NSE:{SYMBOL_ALIASES[sym]}-EQ" if sym in SYMBOL_ALIASES else None
        r, u_sym = _sync_one(sym, f"NSE:{sym}-EQ", alt)
        if len(r) >= 125:
            stocks_eod[sym] = r
            resolved_fyers[sym] = u_sym
    log(f"[DATA] EOD cache ready: Nifty({len(nifty_eod)}d), GOLDBEES({len(gold_eod)}d), {len(stocks_eod)} stocks | API calls={client.calls}")

    # Fetch live 15:05 IST intraday candle via batch quotes (only 3 API calls!)
    quote_syms = [NIFTY_SYMBOL, GOLD_SYMBOL] + [resolved_fyers[s] for s in stocks_eod]
    quotes = client.fetch_live_quotes(quote_syms)

    # Detect NSE holiday: if Nifty quote open == 0 or Nifty quote identical to prev close AND stock vols are 0
    is_live_today = False
    nf_q = quotes.get(NIFTY_SYMBOL)
    if nf_q and today_dt.weekday() < 5:
        total_eq_vol = sum(q["v"] for k, q in quotes.items() if k not in (NIFTY_SYMBOL, GOLD_SYMBOL))
        if total_eq_vol > 100000:
            is_live_today = True

    def _append_live(eod_rows: List[List[Any]], q: Optional[Dict[str, float]]) -> List[List[Any]]:
        out = [list(r) for r in eod_rows]
        if is_live_today and q and q["c"] > 0:
            out.append([today_str, q["o"], q["h"], q["l"], q["c"], q["v"]])
        return out

    nifty_live = _append_live(nifty_eod, quotes.get(NIFTY_SYMBOL))
    gold_live = _append_live(gold_eod, quotes.get(GOLD_SYMBOL))
    stocks_live: Dict[str, List[List[Any]]] = {}
    for sym, eod_rows in stocks_eod.items():
        stocks_live[sym] = _append_live(eod_rows, quotes.get(resolved_fyers[sym]))

    log(f"[QUOTES] Received {len(quotes)} live quotes | NSE Trading Today={is_live_today} | Total API calls={client.calls}")
    return nifty_live, gold_live, stocks_live, is_live_today


# ---------------------------------------------------------------------------
# PURE STRATEGY DECISION ENGINE (ZERO SIDE-EFFECTS, 100% UNIT-TESTABLE)
# ---------------------------------------------------------------------------
def evaluate_live_signals(
    today_str: str,
    nifty_rows: List[List[Any]],
    gold_rows: List[List[Any]],
    stocks_rows: Dict[str, List[List[Any]]],
    state: Dict[str, Any],
    fii_rec: Optional[Dict[str, Any]],
    fii_stale_days: int,
    force_rebalance: bool = False,
) -> Dict[str, Any]:
    if len(nifty_rows) < 60:
        raise RuntimeError(f"Insufficient Nifty rows ({len(nifty_rows)}).")
    if len(gold_rows) < 55:
        raise RuntimeError(f"Insufficient GOLDBEES rows ({len(gold_rows)}).")

    eval_date = nifty_rows[-1][0]
    nf_c = np.array([float(r[4]) for r in nifty_rows], dtype=float)
    nf_close = float(nf_c[-1])
    nf_sma20 = float(np.mean(nf_c[-20:]))
    nf_sma50 = float(np.mean(nf_c[-50:]))
    nf_er10 = float(abs(nf_c[-1] - nf_c[-11]) / (float(np.abs(np.diff(nf_c[-11:])).sum()) + 1e-9))

    bear = nf_sma20 < nf_sma50
    if bear and nf_er10 >= 0.20:
        regime = "BEAR_ACTIVE"
    elif (not bear) and (nf_close > nf_sma20):
        regime = "BULL_TREND"
    else:
        regime = "CHOP_SIDEWAYS"

    g_c = np.array([float(r[4]) for r in gold_rows], dtype=float)
    gold_close = float(g_c[-1])
    gold_sma50 = float(np.mean(g_c[-50:]))
    gold_above_50 = gold_close > gold_sma50

    # Compute indicators & ranking for all 122 stocks
    stock_metrics: Dict[str, Dict[str, Any]] = {}
    ranked: List[Tuple[str, float]] = []
    for sym, rows in stocks_rows.items():
        if len(rows) < 121:
            continue
        hi = np.array([float(r[2]) for r in rows[-125:]], dtype=float)
        lo = np.array([float(r[3]) for r in rows[-125:]], dtype=float)
        cl = np.array([float(r[4]) for r in rows[-125:]], dtype=float)
        c_now = float(cl[-1])
        l_now = float(lo[-1])
        sma100 = float(np.mean(cl[-100:]))
        tr = np.maximum(hi[1:] - lo[1:], np.maximum(np.abs(hi[1:] - cl[:-1]), np.abs(lo[1:] - cl[:-1])))
        atr14 = float(np.mean(tr[-14:]))
        atr_pct = (atr14 / c_now * 100.0) if c_now > 0 else 0.0
        ret60 = (c_now / float(cl[-61]) - 1.0) * 100.0
        ret120 = (c_now / float(cl[-121]) - 1.0) * 100.0
        eligible = (c_now > 50.0 and c_now > sma100 and ret120 > 5.0 and ret60 > 0.0 and atr_pct > 0.5)
        score = ((0.55 * ret120 + 0.45 * ret60) / atr_pct) if eligible else -1e9
        stock_metrics[sym] = {
            "c": c_now, "l": l_now, "sma100": sma100, "atr_pct": atr_pct,
            "ret60": ret60, "ret120": ret120, "score": score, "eligible": eligible,
            "sec": SECTOR_MAP.get(sym, "OTHER"),
        }
        if eligible:
            ranked.append((sym, score))

    ranked.sort(key=lambda x: -x[1])
    rank_pos = {s: i + 1 for i, (s, _) in enumerate(ranked)}
    top12_set = {s for s, _ in ranked[:RANK_BUFFER]}

    # Portfolio MTM Valuation
    cash = float(state.get("cash", DEFAULT_CAPITAL))
    positions: Dict[str, Dict[str, Any]] = dict(state.get("positions") or {})
    gold_pos: Optional[Dict[str, Any]] = state.get("gold_pos")
    sl_cooldowns: Dict[str, str] = dict(state.get("sl_cooldowns") or {})

    eq_val = 0.0
    holdings_summary = []
    for sym, p in positions.items():
        m = stock_metrics.get(sym)
        ltp = m["c"] if m else float(p["entry_px"])
        day_lo = m["l"] if m else ltp
        val = int(p["qty"]) * ltp
        eq_val += val
        sl_px = float(p["entry_px"]) * (1.0 - HARD_SL_PCT)
        pnl_pct = (ltp / float(p["entry_px"]) - 1.0) * 100.0
        holdings_summary.append({
            "sym": sym, "qty": int(p["qty"]), "entry_px": float(p["entry_px"]),
            "ltp": ltp, "day_lo": day_lo, "sl_px": sl_px, "pnl_pct": pnl_pct,
            "rank": rank_pos.get(sym, 999), "above_100dma": bool(m["c"] > m["sma100"]) if m else True,
            "sec": SECTOR_MAP.get(sym, "OTHER"),
        })

    gold_val = (int(gold_pos["qty"]) * gold_close) if gold_pos else 0.0
    total_equity = cash + eq_val + gold_val

    actions: List[Dict[str, Any]] = []
    notes: List[str] = []

    # Simulate projected cash & open slots after recommended sells so BUY sizing is exact
    proj_cash = cash
    surviving_syms = set(positions.keys())
    proj_gold_held = gold_pos is not None

    # STEP 1: Mandatory BEAR_ACTIVE Cash Handoff for LIVE S1
    if regime == "BEAR_ACTIVE":
        for h in holdings_summary:
            actions.append({
                "side": "SELL", "symbol": h["sym"], "qty": h["qty"], "price": h["ltp"],
                "reason": "BEAR_HANDOFF (Free 100% cash for LIVE S1)",
            })
            proj_cash += h["qty"] * h["ltp"]
            surviving_syms.discard(h["sym"])
        if gold_pos:
            actions.append({
                "side": "SELL", "symbol": "GOLDBEES", "qty": int(gold_pos["qty"]), "price": gold_close,
                "reason": "BEAR_HANDOFF (Free 100% cash for LIVE S1)",
            })
            proj_cash += gold_val
            proj_gold_held = False
        if not actions:
            notes.append("BEAR_ACTIVE: Already 100% Cash — S1 Bear Engine has full margin.")

    else:
        # STEP 2: Daily Hard -12% Stop-Loss Check on Equity Holdings
        for h in holdings_summary:
            if h["ltp"] <= h["sl_px"] or h["day_lo"] <= h["sl_px"]:
                trigger = "LTP <= SL" if h["ltp"] <= h["sl_px"] else f"Intraday Low {h['day_lo']:.1f} breached SL"
                actions.append({
                    "side": "SELL", "symbol": h["sym"], "qty": h["qty"], "price": h["ltp"],
                    "reason": f"STOP_LOSS (-12% @ {h['sl_px']:.1f}; {trigger})",
                })
                proj_cash += h["qty"] * h["ltp"]
                surviving_syms.discard(h["sym"])

        # STEP 3: Daily GOLDBEES 50DMA Trend Check
        if proj_gold_held and (not gold_above_50):
            actions.append({
                "side": "SELL", "symbol": "GOLDBEES", "qty": int(gold_pos["qty"]), "price": gold_close,
                "reason": f"GOLD_BELOW_50DMA ({gold_close:.2f} < {gold_sma50:.2f})",
            })
            proj_cash += gold_val
            proj_gold_held = False

        # STEP 4: Calendar Month-Start Rebalance Check
        cur_ym = eval_date[:7]
        last_rm = str(state.get("last_rebalance_month") or "")
        is_rebal_day = force_rebalance or (cur_ym != last_rm)

        if is_rebal_day:
            # 4a. Rank/100DMA exits on surviving holdings
            for h in holdings_summary:
                if h["sym"] not in surviving_syms:
                    continue
                if (h["sym"] not in top12_set) or (not h["above_100dma"]):
                    why = "Rank > 12" if (h["sym"] not in top12_set) else "Close < 100DMA"
                    actions.append({
                        "side": "SELL", "symbol": h["sym"], "qty": h["qty"], "price": h["ltp"],
                        "reason": f"MONTH_REBAL ({why}; Rank #{h['rank']})",
                    })
                    proj_cash += h["qty"] * h["ltp"]
                    surviving_syms.discard(h["sym"])

            # 4b. New Bull Entries (STRICTLY BULL_TREND + T-1 FII <= 70%)
            fii_pct = fii_rec["fii_long_pct"] if fii_rec else None
            fii_vetoed = (fii_pct is not None) and (fii_pct > FII_MAX_LONG_PCT)

            if regime == "BULL_TREND":
                if len(surviving_syms) < MAX_SLOTS:
                    if fii_vetoed:
                        notes.append(f"FII EUPHORIA VETO: T-1 FII Long% = {fii_pct:.1f}% (> 70%) -> New Bull buys BLOCKED.")
                    else:
                        # If gold is held and we have equity slots to fill, liquidate gold first
                        if proj_gold_held and gold_pos:
                            actions.append({
                                "side": "SELL", "symbol": "GOLDBEES", "qty": int(gold_pos["qty"]), "price": gold_close,
                                "reason": "ROTATE_TO_BULL_EQUITY (Fund new M4 slots)",
                            })
                            proj_cash += gold_val
                            proj_gold_held = False

                        used_secs = {SECTOR_MAP.get(s, "OTHER") for s in surviving_syms}
                        slots_to_fill = MAX_SLOTS - len(surviving_syms)
                        filled = 0
                        for sym, sc in ranked:
                            if filled >= slots_to_fill:
                                break
                            if sym in surviving_syms:
                                continue
                            cd_until = sl_cooldowns.get(sym, "")
                            if cd_until and eval_date < cd_until:
                                notes.append(f"Skipped {sym}: SL cooldown active until {cd_until}.")
                                continue
                            m = stock_metrics[sym]
                            if m["sec"] in used_secs:
                                continue
                            if m["c"] > (total_equity * MAX_PRICE_FRAC):
                                continue
                            alloc = min(proj_cash * 0.99, total_equity / float(MAX_SLOTS))
                            qty = int(alloc / m["c"])
                            if qty < 1:
                                continue
                            sl_px = m["c"] * (1.0 - HARD_SL_PCT)
                            actions.append({
                                "side": "BUY", "symbol": sym, "qty": qty, "price": m["c"],
                                "sl_px": sl_px, "sector": m["sec"], "rank": rank_pos[sym], "score": sc,
                                "reason": f"M4_BULL_ENTRY (Rank #{rank_pos[sym]}, {m['sec']}, SL {sl_px:.1f})",
                            })
                            proj_cash -= qty * m["c"]
                            used_secs.add(m["sec"])
                            surviving_syms.add(sym)
                            filled += 1
            else:
                notes.append("CHOP_SIDEWAYS: Rebalance checked (exits only; new Bull equity buys paused).")

        # STEP 5: P3 CHOP Defensive Gold Parking (strictly CHOP_SIDEWAYS + Gold > 50DMA)
        if regime == "CHOP_SIDEWAYS" and (not proj_gold_held) and gold_above_50 and proj_cash >= MIN_GOLD_CASH:
            g_qty = int((proj_cash * 0.995) / gold_close)
            if g_qty >= 1:
                actions.append({
                    "side": "BUY", "symbol": "GOLDBEES", "qty": g_qty, "price": gold_close,
                    "reason": f"P3_CHOP_GOLD_PARK (Gold {gold_close:.2f} > 50DMA {gold_sma50:.2f})",
                })
                proj_cash -= g_qty * gold_close
                proj_gold_held = True
        elif regime == "CHOP_SIDEWAYS" and (not proj_gold_held) and (not gold_above_50) and proj_cash >= MIN_GOLD_CASH:
            notes.append(f"CHOP_SIDEWAYS: Idle cash Rs {proj_cash:,.0f} stays in CASH (GOLDBEES {gold_close:.2f} < 50DMA {gold_sma50:.2f}).")

    if fii_stale_days > 5:
        notes.append(f"FII CSV is {fii_stale_days}d old — run `python3 fetch_fii_3y.py --days 10` in Termux & upload state/fii_oi_3y.csv.")

    top5_preview = [
        {"rank": i + 1, "sym": s, "sec": stock_metrics[s]["sec"], "c": stock_metrics[s]["c"], "score": sc}
        for i, (s, sc) in enumerate(ranked[:5])
    ]

    return {
        "eval_date": eval_date,
        "regime": regime,
        "nifty": {"close": nf_close, "sma20": nf_sma20, "sma50": nf_sma50, "er10": nf_er10},
        "gold": {"close": gold_close, "sma50": gold_sma50, "above_50": gold_above_50},
        "fii": fii_rec,
        "fii_stale_days": fii_stale_days,
        "total_equity": total_equity,
        "cash": cash,
        "holdings": holdings_summary,
        "gold_pos": gold_pos,
        "actions": actions,
        "notes": notes,
        "top5": top5_preview,
        "is_rebal_checked": (regime != "BEAR_ACTIVE") and (force_rebalance or (eval_date[:7] != str(state.get("last_rebalance_month") or ""))),
    }


def format_reports(res: Dict[str, Any], broker_snap: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    reg = res["regime"]
    nf = res["nifty"]
    g = res["gold"]
    fii = res["fii"]
    actions = res["actions"]

    reg_emoji = {"BULL_TREND": "🟢", "CHOP_SIDEWAYS": "🟡", "BEAR_ACTIVE": "🔴"}.get(reg, "⚪")
    fii_str = f"{fii['fii_long_pct']:.1f}% ({fii['date']})" if fii else "MISSING"
    fii_flag = "🚫 VETO (>70%)" if (fii and fii["fii_long_pct"] > FII_MAX_LONG_PCT) else "✅ OK"

    # Console / Artifact Report
    c_lines = [
        f"=== B1 ALL-WEATHER LIVE SCAN ({res['eval_date']} | MANUAL EXECUTION) ===",
        f"Regime : {reg} | Nifty={nf['close']:.1f} (20D={nf['sma20']:.1f}, 50D={nf['sma50']:.1f}, ER10={nf['er10']:.2f})",
        f"Gold   : GOLDBEES={g['close']:.2f} (50D={g['sma50']:.2f}, {'ABOVE' if g['above_50'] else 'BELOW'})",
        f"FII T-1: Long%={fii_str} -> {fii_flag} (stale={res['fii_stale_days']}d)",
        f"Capital: Total=Rs {res['total_equity']:,.0f} | Cash=Rs {res['cash']:,.0f} | EqSlots={len(res['holdings'])}/{MAX_SLOTS} | Gold={'YES' if res['gold_pos'] else 'NO'}",
        "",
        "--- ACTIONABLE ORDERS (PLACE MANUALLY IN FYERS BEFORE 15:25 IST) ---",
    ]
    if not actions:
        c_lines.append("  NO ACTION TODAY — HOLD CURRENT STATE.")
    else:
        for a in actions:
            val = a["qty"] * a["price"]
            c_lines.append(f"  [{a['side']}] {a['symbol']} x{a['qty']} @ ~Rs {a['price']:.2f} (Val Rs {val:,.0f}) | {a['reason']}")

    if res["holdings"]:
        c_lines.append("\n--- CURRENT EQUITY HOLDINGS ---")
        for h in res["holdings"]:
            c_lines.append(
                f"  {h['sym']:<12} x{h['qty']:<4d} | En {h['entry_px']:>8.2f} -> LTP {h['ltp']:>8.2f} ({h['pnl_pct']:>+5.1f}%) | "
                f"SL {h['sl_px']:>8.2f} | Rank #{h['rank']}"
            )
    if res["gold_pos"]:
        gp = res["gold_pos"]
        gpnl = (g["close"] / float(gp["entry_px"]) - 1.0) * 100.0
        c_lines.append(f"  GOLDBEES     x{int(gp['qty']):<4d} | En {float(gp['entry_px']):>8.2f} -> LTP {g['close']:>8.2f} ({gpnl:>+5.1f}%)")

    c_lines.append("\n--- TOP 5 M4 MOMENTUM LEADERS ---")
    for t in res["top5"]:
        c_lines.append(f"  #{t['rank']} {t['sym']:<12} ({t['sec']:<6}) | LTP {t['c']:>8.2f} | Score {t['score']:.2f}")

    if res["notes"]:
        c_lines.append("\n--- NOTES ---")
        for n in res["notes"]:
            c_lines.append(f"  * {n}")

    # Compact Mobile Telegram HTML
    hdr_tag = "🚨 ACTION REQUIRED" if actions else "📋 HOLD / NO ACTION"
    tg_lines = [
        f"{reg_emoji} <b>B1 ALL-WEATHER ({res['eval_date']}) — {hdr_tag}</b>",
        f"<b>Regime:</b> {reg} | Nifty <code>{nf['close']:.0f}</code> (ER10 {nf['er10']:.2f})",
        f"<b>Gold:</b> <code>{g['close']:.2f}</code> ({'&gt;50D ✅' if g['above_50'] else '&lt;50D ❌'}) | <b>FII T-1:</b> <code>{html.escape(fii_str)}</code> {fii_flag}",
        f"<b>Portfolio:</b> ₹{res['total_equity']:,.0f} (Cash ₹{res['cash']:,.0f} | Slots {len(res['holdings'])}/{MAX_SLOTS})",
        "",
    ]
    if not actions:
        tg_lines.append("✅ <b>NO ORDER TODAY</b> — Keep existing positions/cash as is.")
    else:
        tg_lines.append("⚡ <b>MANUAL CNC ORDERS (Before 15:25 IST):</b>")
        for a in actions:
            em = "🔴 SELL" if a["side"] == "SELL" else "🟢 BUY"
            val = a["qty"] * a["price"]
            tg_lines.append(
                f"{em} <b>{html.escape(a['symbol'])}</b> × <code>{a['qty']}</code> @ ~₹{a['price']:.2f} (₹{val:,.0f})\n"
                f"   <i>{html.escape(a['reason'])}</i>"
            )

    if res["holdings"] or res["gold_pos"]:
        tg_lines.append("\n📦 <b>Tracked Holdings:</b>")
        for h in res["holdings"]:
            tg_lines.append(f"• {html.escape(h['sym'])} ×{h['qty']}: ₹{h['ltp']:.1f} ({h['pnl_pct']:+.1f}% | SL ₹{h['sl_px']:.1f} | #{h['rank']})")
        if res["gold_pos"]:
            gp = res["gold_pos"]
            gpnl = (g["close"] / float(gp["entry_px"]) - 1.0) * 100.0
            tg_lines.append(f"• GOLDBEES ×{int(gp['qty'])}: ₹{g['close']:.2f} ({gpnl:+.1f}%)")

    top3_txt = " | ".join(f"#{t['rank']} {t['sym']}" for t in res["top5"][:3])
    tg_lines.append(f"\n🏆 <b>Top-3 Mom:</b> {html.escape(top3_txt)}")

    if broker_snap and broker_snap.get("ok"):
        bc = broker_snap.get("avail_cash")
        bh = ", ".join(f"{k}×{v['qty']}" for k, v in sorted(broker_snap["holdings"].items())) or "None"
        tg_lines.append(f"🏦 <b>FYERS Live:</b> Cash ₹{bc:,.0f} | CNC: {html.escape(bh[:120])}" if bc is not None else f"🏦 <b>FYERS CNC:</b> {html.escape(bh[:120])}")

    if res["notes"]:
        tg_lines.append("\n⚠️ " + " | ".join(html.escape(n) for n in res["notes"][:3]))

    return "\n".join(c_lines), "\n".join(tg_lines)


# ---------------------------------------------------------------------------
# COMPREHENSIVE OFFLINE SELF-TEST (COVERS ALL 5 LIVE SCENARIOS)
# ---------------------------------------------------------------------------
def run_selftest() -> None:
    log("=== RUNNING B1 LIVE SCANNER END-TO-END SELF-TEST ===")
    rng = np.random.default_rng(99)
    cur = datetime(2026, 4, 1, tzinfo=IST)
    dates = []
    while len(dates) < 160:
        if cur.weekday() < 5:
            dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)

    def make_series(drift_end: str) -> Tuple[List[List[Any]], List[List[Any]], Dict[str, List[List[Any]]]]:
        nf, px = [], 24000.0
        gold, gpx = [], 100.0
        for i, d in enumerate(dates):
            if drift_end == "BULL":
                r = 0.0018 if i >= 100 else 0.0005
                gr = 0.001
            elif drift_end == "CHOP":
                r = -0.0020 if i >= 152 else 0.0015  # Close < SMA20 while SMA20 >= SMA50 -> CHOP
                gr = 0.0025
            else:  # BEAR
                r = -0.0060 if i >= 120 else 0.0005
                gr = 0.001
            c = px * (1.0 + r)
            nf.append([d, px, max(px, c) * 1.002, min(px, c) * 0.998, c, 0.0])
            px = c
            gc = gpx * (1.0 + gr)
            gold.append([d, gpx, gc * 1.002, gc * 0.998, gc, 1e5])
            gpx = gc
        stocks = {}
        test_syms = [
            'HDFCBANK','ICICIBANK','SBIN','BAJFINANCE','MUTHOOTFIN','TCS','INFY','HCLTECH',
            'MARUTI','M&M','SUNPHARMA','DIVISLAB','TATASTEEL','NATIONALUM','RELIANCE','HAL','TRENT','BEL'
        ]
        for k, sym in enumerate(test_syms):
            spx = 400.0 + k * 25.0
            rows = []
            for i, d in enumerate(dates):
                c = spx * (1.0 + (0.0035 - k * 0.0001) + rng.normal(0, 0.004))
                rows.append([d, spx, max(spx, c) * 1.005, min(spx, c) * 0.995, c, 1e5])
                spx = c
            stocks[sym] = rows
        return nf, gold, stocks

    today_d = dates[-1]

    # Scenario 1: BULL Month-Start normal BUY (FII 45% OK)
    nf, gold, stocks = make_series("BULL")
    st1 = default_state()
    r1 = evaluate_live_signals(today_d, nf, gold, stocks, st1, {"date": dates[-2], "fii_long_pct": 45.0}, 1)
    assert r1["regime"] == "BULL_TREND", f"Expected BULL_TREND, got {r1['regime']}"
    buys1 = [a for a in r1["actions"] if a["side"] == "BUY"]
    assert len(buys1) == 3, f"Expected 3 buys, got {len(buys1)}"
    assert len({a["sector"] for a in buys1}) == 3, "Sector cap violated!"
    log(f"[TEST 1 PASS] BULL Month-Start -> 3 diversified BUYs: {[b['symbol'] for b in buys1]}")

    # Scenario 2: BULL Month-Start with FII Euphoria Veto (74% > 70%)
    r2 = evaluate_live_signals(today_d, nf, gold, stocks, st1, {"date": dates[-2], "fii_long_pct": 74.0}, 1)
    assert len(r2["actions"]) == 0, f"Expected FII veto to block buys, got {r2['actions']}"
    log("[TEST 2 PASS] FII > 70% Euphoria Veto blocked all new Bull entries.")

    # Scenario 3: CHOP_SIDEWAYS + Gold > 50DMA -> BUY GOLDBEES
    nf_c, gold_c, stocks_c = make_series("CHOP")
    r3 = evaluate_live_signals(today_d, nf_c, gold_c, stocks_c, st1, {"date": dates[-2], "fii_long_pct": 45.0}, 1)
    assert r3["regime"] == "CHOP_SIDEWAYS", f"Expected CHOP_SIDEWAYS, got {r3['regime']}"
    assert len(r3["actions"]) == 1 and r3["actions"][0]["symbol"] == "GOLDBEES" and r3["actions"][0]["side"] == "BUY"
    log("[TEST 3 PASS] CHOP_SIDEWAYS -> BUY GOLDBEES parked idle cash.")

    # Scenario 4: BEAR_ACTIVE -> Mandatory SELL ALL (Equity + GOLDBEES) for Live S1
    nf_b, gold_b, stocks_b = make_series("BEAR")
    st4 = default_state()
    st4["cash"] = 2000.0
    st4["positions"] = {"HDFCBANK": {"qty": 5, "entry_px": 1600.0, "entry_date": dates[-20], "sector": "BANK"}}
    st4["gold_pos"] = {"qty": 100, "entry_px": 105.0, "entry_date": dates[-10]}
    r4 = evaluate_live_signals(today_d, nf_b, gold_b, stocks_b, st4, {"date": dates[-2], "fii_long_pct": 25.0}, 1)
    assert r4["regime"] == "BEAR_ACTIVE", f"Expected BEAR_ACTIVE, got {r4['regime']}"
    sells4 = {a["symbol"] for a in r4["actions"] if a["side"] == "SELL"}
    assert sells4 == {"HDFCBANK", "GOLDBEES"}, f"Expected full liquidation, got {sells4}"
    log("[TEST 4 PASS] BEAR_ACTIVE -> Mandatory EXIT ALL (Equity + GOLDBEES) for LIVE S1.")

    # Scenario 5: Manual record-buy / record-sell + SL cooldown state persistence
    tmp_st = Path("_selftest_b1_state.json")
    tmp_lg = Path("_selftest_b1_log.csv")
    try:
        tmp_st.unlink(missing_ok=True); tmp_lg.unlink(missing_ok=True)
        m1 = record_manual_buy("TRENT", 2, 4000.0, "2026-12-01", tmp_st, tmp_lg)
        m2 = record_manual_sell("TRENT", 3480.0, "STOP_LOSS", "2026-12-10", tmp_st, tmp_lg)
        st_chk = load_state(tmp_st)
        assert "TRENT" not in st_chk["positions"] and "TRENT" in st_chk["sl_cooldowns"]
        log(f"[TEST 5 PASS] {m1} | {m2} | Cooldown until {st_chk['sl_cooldowns']['TRENT']}")
    finally:
        tmp_st.unlink(missing_ok=True); tmp_lg.unlink(missing_ok=True)

    # Scenario 6: Daily Hard -12% Stop-Loss alert on held stock
    st6 = default_state()
    st6["cash"] = 18000.0
    st6["last_rebalance_month"] = today_d[:7]
    cur_px_hdfc = stocks["HDFCBANK"][-1][4]
    st6["positions"] = {"HDFCBANK": {"qty": 10, "entry_px": cur_px_hdfc / 0.85, "entry_date": dates[-15], "sector": "BANK"}}
    r6 = evaluate_live_signals(today_d, nf, gold, stocks, st6, {"date": dates[-2], "fii_long_pct": 45.0}, 1)
    assert len(r6["actions"]) == 1 and r6["actions"][0]["side"] == "SELL" and "STOP_LOSS" in r6["actions"][0]["reason"]
    log(f"[TEST 6 PASS] Daily -12% Hard SL alert fired: {r6['actions'][0]['reason']}")

    c_txt, tg_txt = format_reports(r1)
    assert len(tg_txt) < 3900
    print("\n--- SAMPLE CONSOLE REPORT ---")
    print(c_txt)
    log("=== ALL 6 SELF-TESTS PASSED ===")


def main() -> None:
    p = argparse.ArgumentParser(description="Engine #2: B1 M4 Bull Momentum + P3 Gold Live Scanner (Manual Alerts)")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="Do not update state file")
    p.add_argument("--force-rebalance", action="store_true", help="Force monthly rebalance check today")
    p.add_argument("--record-buy", nargs=3, metavar=("SYMBOL", "QTY", "PRICE"))
    p.add_argument("--record-sell", nargs=2, metavar=("SYMBOL", "PRICE"))
    p.add_argument("--reason", default="MANUAL", help="Reason for --record-sell (STOP_LOSS, RANK_OR_MA, BEAR_HANDOFF, MANUAL)")
    p.add_argument("--set-cash", type=float, default=None)
    p.add_argument("--reset-state", action="store_true")
    args = p.parse_args()

    if args.selftest:
        run_selftest()
        return

    if args.reset_state:
        st = default_state()
        save_state(st)
        msg = f"🔄 B1 state reset to Cash ₹{st['cash']:,.0f} (0 positions)."
        log(msg)
        send_telegram(msg)
        return

    if args.set_cash is not None:
        msg = set_manual_cash(args.set_cash)
        log(msg)
        send_telegram(f"💰 <b>B1 State Update:</b> {html.escape(msg)}")
        return

    if args.record_buy:
        sym, qty_s, px_s = args.record_buy
        msg = record_manual_buy(sym, int(float(qty_s)), float(px_s))
        log(msg)
        send_telegram(f"🟢 <b>B1 Fill Recorded:</b> {html.escape(msg)}")
        return

    if args.record_sell:
        sym, px_s = args.record_sell
        msg = record_manual_sell(sym, float(px_s), reason=args.reason)
        log(msg)
        send_telegram(f"🔴 <b>B1 Exit Recorded:</b> {html.escape(msg)}")
        return

    today_str = now_ist().strftime("%Y-%m-%d")
    state = load_state()
    fii_rec, fii_stale = load_and_refresh_fii(today_str, FII_CSV, allow_web_sync=True)
    client = build_fyers_client()
    nifty_rows, gold_rows, stocks_rows, is_live_today = load_and_update_market_data(client, today_str)

    if not is_live_today and not args.force_rebalance and not args.dry_run:
        log("[HOLIDAY/CLOSED] NSE appears closed today (low/zero live equity volume). Running EOD check on latest completed candle.")

    broker_snap = client.fetch_broker_snapshot()
    res = evaluate_live_signals(
        today_str, nifty_rows, gold_rows, stocks_rows, state, fii_rec, fii_stale,
        force_rebalance=args.force_rebalance,
    )
    c_txt, tg_txt = format_reports(res, broker_snap)
    print("\n" + c_txt + "\n", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / f"b1_live_scan_{now_ist().strftime('%Y%m%d_%H%M')}.txt").write_text(c_txt, encoding="utf-8")

    if not args.dry_run:
        state["last_regime"] = res["regime"]
        state["last_scan_date"] = res["eval_date"]
        # Mark month rebalance checked ONLY if no unexecuted month-start BUY/SELL actions remain
        if res["is_rebal_checked"] and not any(a["reason"].startswith(("M4_BULL", "MONTH_REBAL")) for a in res["actions"]):
            state["last_rebalance_month"] = res["eval_date"][:7]
        save_state(state)

    send_telegram(tg_txt)


if __name__ == "__main__":
    main()
