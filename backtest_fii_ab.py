#!/usr/bin/env python3
"""
TRACK 3D: FYERS GOLDBEES Chop Parking & Final All-Weather Certification Audit
=============================================================================
Reuses existing `bt_daily_cache/` (122 stocks + NIFTY50 = 0 API calls) and fetches ONLY
`NSE:GOLDBEES-EQ` (4 FYERS v3 API calls, ~7 seconds) if not already cached, saving it
into `bt_daily_cache/GOLDBEES.json` so GitHub Actions cache persists it automatically.

Audits Defensive Idle-Cash Parking Modes on top of certified M4 + Hygiene + FII<=70%:
  - P0_CASH_ONLY              : Idle cash earns 0%
  - P1_CHOP_LIQUID_6PCT       : Idle cash in CHOP_SIDEWAYS earns 6% p.a. (LIQUIDCASE proxy)
  - P2_CHOP_GOLD_RAW          : Idle cash in CHOP_SIDEWAYS parked in GOLDBEES
  - P3_CHOP_GOLD_ABOVE_50DMA  : Idle cash in CHOP_SIDEWAYS parked in GOLDBEES when Gold > 50DMA
  - P4_NONBEAR_IDLE_GOLD_50D  : Any idle cash (CHOP or FII-vetoed BULL) parked in GOLDBEES > 50DMA
  - P5_CHOP_GOLD50_ELSE_LIQ   : CHOP cash in GOLDBEES > 50DMA, else LIQUID 6%
  - P6_GOLD50_HYST_1X_COST    : Anti-whipsaw GOLDBEES (enter >50DMA*1.005, exit <50DMA*0.995)
  - P7_GOLD50_3D_CONFIRM_1X   : Same + 3-day non-bear confirmation (cuts 1-day flicker DP churn)
  - P7_GOLD50_3D_CONFIRM_2X   : 2x ETF friction stress test on P7

STRICT INVARIANT (Zero S1 Clash):
  On BEAR_ACTIVE, ALL equity AND gold positions liquidate at Close so 100% cash is free
  for LIVE S1_C1_WHIPSAW_ER20.
"""

from __future__ import annotations

import argparse
import base64
import bisect
import csv
import hashlib
import hmac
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
START_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")
YEARS_BACK = float(os.getenv("YEARS_BACK", "3.0") or "3.0")

# Real Indian Delivery (CNC) Friction Model (FYERS Rs 0 delivery brokerage)
CNC_VAR_COST_RT = 0.0020 + 0.00025 + 0.0010  # 0.325% (STT + misc + slippage)
CNC_DP_FLAT = 15.34                          # CDSL + FYERS DP + 18% GST per sell

# Real Gold ETF (GOLDBEES) Friction Model (0% equity STT; spread + slippage + exchange/stamp + DP)
ETF_VAR_COST_RT = 0.0008                     # 0.08% round-trip
ETF_DP_FLAT = 15.34                          # CDSL DP charge per sell
LIQUID_DAILY_YIELD = 0.060 / 252.0           # Conservative 6.0% p.a. net liquid yield

CACHE_DIR = Path(os.getenv("BT_DAILY_CACHE_DIR", "bt_daily_cache"))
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
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception as exc:
        log(f"[TG WARN] {exc}")


# ---------------------------------------------------------------------------
# FYERS v3 TOTP AUTO-LOGIN (ONLY FOR GOLDBEES 4-CALL FETCH IF NOT CACHED)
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
    log(f"[AUTH] FYERS v3 token ready for {full_client_id}.")
    return full_client_id, str(token)


def fetch_fyers_daily_symbol(fyers_sym: str) -> List[List[Any]]:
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

    fyers = fyersModel.FyersModel(client_id=cid, token=tok, is_async=False, log_path="")
    end_dt = now_ist() - timedelta(days=1)
    start_dt = end_dt - timedelta(days=int(YEARS_BACK * 365) + 160)
    merged: Dict[str, List[Any]] = {}
    cur = start_dt
    calls = 0
    while cur <= end_dt:
        chunk_end = min(end_dt, cur + timedelta(days=340))
        resp = fyers.history(
            data={
                "symbol": fyers_sym, "resolution": "D", "date_format": "1",
                "range_from": cur.strftime("%Y-%m-%d"), "range_to": chunk_end.strftime("%Y-%m-%d"),
                "cont_flag": "1",
            }
        )
        calls += 1
        if isinstance(resp, dict) and resp.get("code") == -429:
            time.sleep(65.0)
            continue
        for row in (resp.get("candles") or []) if isinstance(resp, dict) else []:
            d_str = datetime.fromtimestamp(row[0], tz=IST).strftime("%Y-%m-%d")
            merged[d_str] = [d_str, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])]
        cur = chunk_end + timedelta(days=1)
        time.sleep(1.6)
    rows = [merged[k] for k in sorted(merged.keys())]
    log(f"[FYERS FETCH] {fyers_sym}: {len(rows)} daily candles in {calls} API calls.")
    return rows


# ---------------------------------------------------------------------------
# DATA LOADERS
# ---------------------------------------------------------------------------
def rolling_mean(arr: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(arr), np.nan)
    if len(arr) < w:
        return out
    cs = np.cumsum(np.insert(arr, 0, 0.0))
    out[w - 1 :] = (cs[w:] - cs[:-w]) / float(w)
    return out


def load_daily_cache() -> Tuple[List[List[Any]], Dict[str, List[List[Any]]]]:
    nifty_file = CACHE_DIR / "NIFTY50.json"
    if not nifty_file.exists():
        raise RuntimeError(f"Missing {nifty_file}! Restore all-weather-daily-v1- cache first.")
    nf = json.loads(nifty_file.read_text(encoding="utf-8"))
    stocks: Dict[str, List[List[Any]]] = {}
    for s in SECTOR_MAP:
        f = CACHE_DIR / f"{s}.json"
        if f.exists():
            rows = json.loads(f.read_text(encoding="utf-8"))
            if len(rows) >= 250:
                stocks[s] = rows
    log(f"[FAST CACHE HIT] Loaded Nifty ({len(nf)}d) + {len(stocks)} stocks from {CACHE_DIR}/ (0 API calls).")
    return nf, stocks


def load_or_fetch_goldbees(force_gold_refresh: bool = False) -> Tuple[str, Dict[str, Dict[str, float]]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    gold_file = CACHE_DIR / "GOLDBEES.json"
    raw_rows: List[List[Any]] = []
    src_label = "CACHE:GOLDBEES"

    if not force_gold_refresh and gold_file.exists():
        try:
            raw_rows = json.loads(gold_file.read_text(encoding="utf-8"))
            if len(raw_rows) >= 250:
                log(f"[FAST CACHE HIT] Loaded GOLDBEES ({len(raw_rows)}d) from {gold_file} (0 API calls).")
        except Exception:
            raw_rows = []

    if len(raw_rows) < 250:
        for sym in ("NSE:GOLDBEES-EQ", "NSE:SETFGOLD-EQ", "NSE:HDFCGOLD-EQ"):
            try:
                rows = fetch_fyers_daily_symbol(sym)
                if len(rows) >= 250:
                    raw_rows = rows
                    src_label = f"FYERS:{sym}"
                    gold_file.write_text(json.dumps(rows), encoding="utf-8")
                    break
            except Exception as exc:
                log(f"[GOLD WARN] {sym} fetch failed: {exc}")

    if len(raw_rows) < 60:
        raise RuntimeError("Could not fetch GOLDBEES daily history from FYERS v3!")

    ds = [r[0] for r in raw_rows]
    cl = np.array([float(r[4]) for r in raw_rows], dtype=float)
    sma20 = rolling_mean(cl, 20)
    sma50 = rolling_mean(cl, 50)
    out: Dict[str, Dict[str, float]] = {}
    for i, d in enumerate(ds):
        out[d] = {
            "c": float(cl[i]),
            "sma20": float(sma20[i]) if not np.isnan(sma20[i]) else float(cl[i]),
            "sma50": float(sma50[i]) if not np.isnan(sma50[i]) else float(cl[i]),
        }
    return src_label, out


def load_fii_map(path: Path) -> Dict[str, Dict[str, float]]:
    if not path.exists():
        raise RuntimeError(f"Missing {path}! Ensure state/fii_oi_3y.csv is committed.")
    rows: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if not r.get("date"):
                continue
            rows.append({
                "date": r["date"].strip(),
                "fii_long_pct": float(r["fii_long_pct"]),
                "client_long_pct": float(r["client_long_pct"]),
                "fii_fut_net": float(r["fii_fut_net"]),
            })
    rows.sort(key=lambda x: x["date"])
    return {r["date"]: r for r in rows}


def prepare_panel(nifty_rows: List[List[Any]], stocks_data: Dict[str, List[List[Any]]]):
    nf_dates = [r[0] for r in nifty_rows]
    nf_c = np.array([float(r[4]) for r in nifty_rows], dtype=float)
    nf_s20, nf_s50 = rolling_mean(nf_c, 20), rolling_mean(nf_c, 50)
    regimes: Dict[str, str] = {}
    for i, d in enumerate(nf_dates):
        if i < 65:
            continue
        er10 = abs(nf_c[i] - nf_c[i - 10]) / (float(np.abs(np.diff(nf_c[i - 10 : i + 1])).sum()) + 1e-9)
        bear = nf_s20[i] < nf_s50[i]
        reg = "BEAR_ACTIVE" if (bear and er10 >= 0.20) else ("BULL_TREND" if (not bear and nf_c[i] > nf_s20[i]) else "CHOP_SIDEWAYS")
        regimes[d] = reg

    panel: Dict[str, Dict[str, Dict[str, float]]] = {}
    for sym, rows in stocks_data.items():
        if len(rows) < 130:
            continue
        sec = SECTOR_MAP.get(sym, "OTHER")
        ds = [r[0] for r in rows]
        op = np.array([float(r[1]) for r in rows], dtype=float)
        hi = np.array([float(r[2]) for r in rows], dtype=float)
        lo = np.array([float(r[3]) for r in rows], dtype=float)
        cl = np.array([float(r[4]) for r in rows], dtype=float)
        sma100 = rolling_mean(cl, 100)
        prev_c = np.roll(cl, 1)
        prev_c[0] = cl[0]
        atr14 = rolling_mean(np.maximum(hi - lo, np.maximum(np.abs(hi - prev_c), np.abs(lo - prev_c))), 14)
        for i in range(120, len(ds)):
            d = ds[i]
            if d not in regimes or cl[i] <= 50.0 or np.isnan(sma100[i]):
                continue
            panel.setdefault(d, {})[sym] = {
                "o": float(op[i]), "h": float(hi[i]), "l": float(lo[i]), "c": float(cl[i]),
                "sma100": float(sma100[i]), "atr_pct": float(atr14[i] / cl[i] * 100.0),
                "ret60": float((cl[i] / cl[i - 60] - 1.0) * 100.0),
                "ret120": float((cl[i] / cl[i - 120] - 1.0) * 100.0),
                "sec": sec,
            }
    dates = sorted(d for d in panel if len(panel[d]) >= 40)
    if len(dates) > 756:
        dates = dates[-756:]
    return dates, regimes, panel


# ---------------------------------------------------------------------------
# SIMULATOR (CERTIFIED M4 + HYGIENE + FII<=70% + DEFENSIVE PARKING)
# ---------------------------------------------------------------------------
def simulate_parking(
    name: str,
    dates: List[str],
    regimes: Dict[str, str],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    fii_map: Dict[str, Dict[str, float]],
    fii_dates: List[str],
    gold_map: Dict[str, Dict[str, float]],
    parking_mode: str = "cash",
    schedule_mode: str = "month_start",
    offset: int = 0,
    etf_cost_mult: float = 1.0,
) -> Dict[str, Any]:
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    gold_pos: Optional[Dict[str, Any]] = None
    sl_last_idx: Dict[str, int] = {}
    eq_trades: List[Dict[str, Any]] = []
    gold_trades: List[Dict[str, Any]] = []
    eq_curve: List[Tuple[str, float]] = []

    seen_months, seen_mids = set(), set()
    nonbear_streak = 0
    gold_dates = sorted(gold_map.keys())
    var_etf = ETF_VAR_COST_RT * etf_cost_mult
    dp_etf = ETF_DP_FLAT * etf_cost_mult

    def get_gold(d: str) -> Optional[Dict[str, float]]:
        if d in gold_map:
            return gold_map[d]
        pos = bisect.bisect_right(gold_dates, d) - 1
        return gold_map[gold_dates[pos]] if pos >= 0 else None

    def get_prior_fii(d: str) -> Optional[Dict[str, float]]:
        pos = bisect.bisect_left(fii_dates, d) - 1
        return fii_map[fii_dates[pos]] if pos >= 0 else None

    def close_eq(sym: str, d: str, px: float, reason: str) -> None:
        nonlocal cash
        p = positions.pop(sym)
        gross = (px - p["en_px"]) * p["qty"]
        cost = ((p["en_px"] * p["qty"] + px * p["qty"]) * 0.5 * CNC_VAR_COST_RT) + CNC_DP_FLAT
        net = gross - cost
        cash += (px * p["qty"]) - cost
        eq_trades.append({"sym": sym, "en_d": p["en_d"], "ex_d": d, "net": net, "cost": cost, "reason": reason})

    def sell_gold(d: str, px: float, reason: str) -> None:
        nonlocal cash, gold_pos
        if not gold_pos:
            return
        qty, en_px = gold_pos["qty"], gold_pos["en_px"]
        gross = (px - en_px) * qty
        cost = ((en_px * qty + px * qty) * 0.5 * var_etf) + dp_etf
        net = gross - cost
        cash += (px * qty) - cost
        gold_trades.append({
            "en_d": gold_pos["en_d"], "ex_d": d, "en_px": en_px, "ex_px": px,
            "qty": qty, "hold": gold_pos["hold"], "net": net, "cost": cost,
            "ret_pct": (net / (en_px * qty)) * 100.0, "reason": reason,
        })
        gold_pos = None

    def buy_gold(d: str, px: float, amount: float) -> None:
        nonlocal cash, gold_pos
        if px <= 1.0 or amount < 5000.0:
            return
        qty = int((amount * 0.995) / px)
        if qty < 1:
            return
        spend = qty * px
        if spend > cash:
            return
        cash -= spend
        gold_pos = {"qty": qty, "en_px": px, "en_d": d, "hold": 0}

    for idx, d in enumerate(dates):
        reg = regimes[d]
        nonbear_streak = (nonbear_streak + 1) if reg != "BEAR_ACTIVE" else 0
        bars = panel[d]
        gb = get_gold(d)
        fii = get_prior_fii(d)

        ym = d[:7]
        day_num = int(d[8:10])
        is_mstart = ym not in seen_months
        if is_mstart:
            seen_months.add(ym)
        is_mmid = (day_num >= 15) and (ym not in seen_mids)
        if is_mmid:
            seen_mids.add(ym)

        # Liquid accrual on idle cash in CHOP when applicable
        if reg == "CHOP_SIDEWAYS" and cash > 1000.0:
            if parking_mode == "chop_liquid":
                cash *= (1.0 + LIQUID_DAILY_YIELD)
            elif parking_mode == "chop_gold50_else_liq" and gold_pos is None:
                cash *= (1.0 + LIQUID_DAILY_YIELD)

        # 1) Daily Equity SL + Mandatory BEAR_ACTIVE Cash Handoff
        for sym in list(positions.keys()):
            p = positions[sym]
            b = bars.get(sym)
            if not b:
                continue
            sl_px = p["en_px"] * 0.88
            if b["l"] <= sl_px:
                close_eq(sym, d, min(b["o"], sl_px), "STOP_LOSS")
                sl_last_idx[sym] = idx
                continue
            if reg == "BEAR_ACTIVE":
                close_eq(sym, d, b["c"], "BEAR_HANDOFF")
                continue

        # Gold management: 100% CASH on BEAR_ACTIVE (zero S1 clash!)
        if gold_pos and gb:
            gold_pos["hold"] += 1
            if reg == "BEAR_ACTIVE":
                sell_gold(d, gb["c"], "BEAR_HANDOFF")
            elif parking_mode in ("chop_gold_50dma", "nonbear_gold_50dma", "chop_gold50_else_liq") and gb["c"] < gb["sma50"]:
                sell_gold(d, gb["c"], "BELOW_50DMA")
            elif parking_mode in ("gold_50dma_hyst", "gold_50dma_3d_confirm") and gb["c"] < (gb["sma50"] * 0.995):
                sell_gold(d, gb["c"], "BELOW_50DMA_HYST")

        # 2) Scheduled Monthly Equity Rebalance
        do_rebal = False
        if idx < len(dates) - 1 and reg != "BEAR_ACTIVE":
            if schedule_mode == "month_start":
                do_rebal = is_mstart
            elif schedule_mode == "month_mid":
                do_rebal = is_mmid
            elif schedule_mode == "bi_month":
                do_rebal = is_mstart or is_mmid
            elif schedule_mode == "modulo":
                do_rebal = ((idx - offset) % 21 == 0) and (idx >= offset)

        if do_rebal:
            ranked = sorted(
                ((s, (0.55 * b["ret120"] + 0.45 * b["ret60"]) / b["atr_pct"])
                 for s, b in bars.items()
                 if b["c"] > b["sma100"] and b["ret120"] > 5.0 and b["ret60"] > 0.0 and b["atr_pct"] > 0.5),
                key=lambda x: -x[1],
            )
            top12 = {s for s, _ in ranked[:12]}
            for sym in list(positions.keys()):
                b = bars.get(sym)
                if b and ((sym not in top12) or (b["c"] < b["sma100"])):
                    close_eq(sym, d, b["c"], "RANK_OR_MA")

            fii_ok = not bool(fii and fii["fii_long_pct"] > 70.0)
            if reg == "BULL_TREND" and fii_ok and len(positions) < 3:
                if gold_pos and gb:
                    sell_gold(d, gb["c"], "ROTATE_TO_BULL_EQ")
                used_secs = {bars[s]["sec"] for s in positions if s in bars}
                cur_eq = cash + sum(p["qty"] * bars.get(s, {"c": p["en_px"]})["c"] for s, p in positions.items())
                for sym, _ in ranked:
                    if len(positions) >= 3:
                        break
                    if sym in positions or (idx - sl_last_idx.get(sym, -999)) < 22:
                        continue
                    b = bars[sym]
                    if b["sec"] in used_secs or b["c"] > (cur_eq * 0.40):
                        continue
                    alloc = min(cash * 0.99, cur_eq / 3.0)
                    qty = int(alloc / b["c"])
                    if qty < 1:
                        continue
                    cash -= qty * b["c"]
                    used_secs.add(b["sec"])
                    positions[sym] = {"en_d": d, "en_px": b["c"], "qty": qty}

        # 3) Defensive Gold Parking for Idle Cash (strictly zero clash with BEAR_ACTIVE)
        if gb and idx < len(dates) - 1 and reg != "BEAR_ACTIVE" and gold_pos is None and cash >= 6000.0:
            can_buy_gold = False
            if parking_mode == "chop_gold_raw" and reg == "CHOP_SIDEWAYS":
                can_buy_gold = True
            elif parking_mode in ("chop_gold_50dma", "chop_gold50_else_liq") and reg == "CHOP_SIDEWAYS" and gb["c"] > gb["sma50"]:
                can_buy_gold = True
            elif parking_mode == "nonbear_gold_50dma" and gb["c"] > gb["sma50"]:
                can_buy_gold = True
            elif parking_mode == "gold_50dma_hyst" and gb["c"] > (gb["sma50"] * 1.005):
                can_buy_gold = True
            elif parking_mode == "gold_50dma_3d_confirm" and nonbear_streak >= 3 and gb["c"] > (gb["sma50"] * 1.005):
                can_buy_gold = True
            if can_buy_gold:
                buy_gold(d, gb["c"], cash)

        # Verify ZERO-CLASH invariant on BEAR_ACTIVE!
        if reg == "BEAR_ACTIVE":
            assert len(positions) == 0 and gold_pos is None, f"BEAR_ACTIVE leak on {d}!"

        mtm = cash + sum(p["qty"] * bars.get(s, {"c": p["en_px"]})["c"] for s, p in positions.items())
        if gold_pos and gb:
            mtm += gold_pos["qty"] * gb["c"]
        eq_curve.append((d, mtm))

    if dates:
        last_d = dates[-1]
        for sym in list(positions.keys()):
            b = panel[last_d].get(sym)
            close_eq(sym, last_d, b["c"] if b else positions[sym]["en_px"], "EOD_FINAL")
        if gold_pos:
            gb = get_gold(last_d)
            sell_gold(last_d, gb["c"] if gb else gold_pos["en_px"], "EOD_FINAL")

    return summarize(name, dates, eq_trades, gold_trades, eq_curve)


def window_mtm(eq_curve: List[Tuple[str, float]], start_d: str, end_d: str = "9999-12-31") -> Dict[str, float]:
    sub = [v for d, v in eq_curve if start_d <= d <= end_d]
    if len(sub) < 2:
        return {"ret": 0.0, "dd": 0.0}
    prev = [v for d, v in eq_curve if d < start_d]
    base = prev[-1] if prev else sub[0]
    arr = np.insert(np.array(sub, dtype=float), 0, base)
    peaks = np.maximum.accumulate(arr)
    dd = float(((arr - peaks) / peaks * 100.0).min())
    return {"ret": float((arr[-1] / base - 1.0) * 100.0), "dd": dd}


def summarize(name, dates, eq_trades, gold_trades, eq_curve) -> Dict[str, Any]:
    vals = np.array([v for _, v in eq_curve], dtype=float)
    peaks = np.maximum.accumulate(vals)
    max_dd = float(((vals - peaks) / peaks * 100.0).min())
    ret_pct = float((vals[-1] / START_CAPITAL - 1.0) * 100.0)
    calmar = (ret_pct / 3.0) / max(1.0, abs(max_dd))
    years = sorted({d[:4] for d in dates})
    yr_mtm = {y: window_mtm(eq_curve, f"{y}-01-01", f"{y}-12-31") for y in years}
    mid_d = dates[len(dates) // 2]
    oos12_d = dates[max(0, len(dates) - 250)]

    return {
        "name": name, "net": float(vals[-1] - START_CAPITAL), "ret_pct": ret_pct,
        "max_dd": max_dd, "calmar": calmar, "yr_mtm": yr_mtm,
        "h1": window_mtm(eq_curve, dates[0], mid_d),
        "h2": window_mtm(eq_curve, mid_d, dates[-1]),
        "oos12": window_mtm(eq_curve, oos12_d, dates[-1]),
        "g_n": len(gold_trades),
        "g_net": float(sum(t["net"] for t in gold_trades)),
        "g_cost": float(sum(t["cost"] for t in gold_trades)),
        "gold_trades": gold_trades,
    }


def run_gold_audit(nifty_rows, stocks_data, fii_map, gold_src: str, gold_map: Dict[str, Dict[str, float]]) -> Tuple[str, str]:
    dates, regimes, panel = prepare_panel(nifty_rows, stocks_data)
    fii_dates = sorted(fii_map.keys())
    years = sorted({d[:4] for d in dates})
    oos12_d = dates[max(0, len(dates) - 250)]
    yr_hdr = " | ".join(f"{y}%" for y in years)

    lines = [
        f"=== TRACK 3D: FYERS GOLDBEES CHOP PARKING & ALL-WEATHER AUDIT ({dates[0]} -> {dates[-1]}, {len(dates)}d) ===",
        f"Base Engine: M4 (CAL_MONTH_START, S=3, B=12, SL=12%, 100DMA, 22d CD, 40% Cap, FII<=70%) | Gold: {gold_src} ({len(gold_map)}d)",
        "",
        "[1] DEFENSIVE PARKING COMPARISON (100% CASH ON BEAR_ACTIVE FOR LIVE S1)",
        f"  {'Mode':<25} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Calm':>4} | {yr_hdr} | {'H1%':>6} | {'H2%':>6} | {'OOS12%':>6} | {'O12DD':>5} | {'GTrd':>4} | {'GNet':>6} | {'GCost':>5}",
        "  " + "-" * (108 + 8 * len(years)),
    ]

    modes = [
        ("P0_CASH_ONLY",             "cash",                  1.0),
        ("P1_CHOP_LIQUID_6PCT",      "chop_liquid",           1.0),
        ("P2_CHOP_GOLD_RAW",         "chop_gold_raw",         1.0),
        ("P3_CHOP_GOLD_ABOVE_50DMA", "chop_gold_50dma",       1.0),
        ("P4_NONBEAR_IDLE_GOLD_50D", "nonbear_gold_50dma",    1.0),
        ("P5_CHOP_GOLD50_ELSE_LIQ",  "chop_gold50_else_liq",  1.0),
        ("P6_GOLD50_HYST_1X_COST",   "gold_50dma_hyst",       1.0),
        ("P7_GOLD50_3D_CONFIRM_1X",  "gold_50dma_3d_confirm", 1.0),
        ("P7_GOLD50_3D_CONFIRM_2X",  "gold_50dma_3d_confirm", 2.0),
    ]
    res: Dict[str, Dict[str, Any]] = {}
    for lbl, pm, cm in modes:
        r = simulate_parking(lbl, dates, regimes, panel, fii_map, fii_dates, gold_map, parking_mode=pm, etf_cost_mult=cm)
        res[lbl] = r
        yr_s = " | ".join(f"{r['yr_mtm'][y]['ret']:>+5.1f}%" for y in years)
        lines.append(
            f"  {lbl:<25} | {r['net']:>+7.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | {r['calmar']:>4.2f} | {yr_s} | "
            f"{r['h1']['ret']:>+5.1f}% | {r['h2']['ret']:>+5.1f}% | {r['oos12']['ret']:>+5.1f}% | {r['oos12']['dd']:>4.1f}% | "
            f"{r['g_n']:>4d} | {r['g_net']:>+6.0f} | {r['g_cost']:>5.0f}"
        )

    # Gold Buy & Hold Reference
    g_curve = [(d, gold_map[d]["c"]) for d in dates if d in gold_map]
    g_3y = window_mtm(g_curve, dates[0], dates[-1])
    g_yrs = " | ".join(f"{y}:{window_mtm(g_curve, f'{y}-01-01', f'{y}-12-31')['ret']:+.1f}%" for y in years)
    g_12 = window_mtm(g_curve, oos12_d, dates[-1])
    lines.append(f"\n  [Benchmark] GOLDBEES Buy&Hold -> 3Y: {g_3y['ret']:+.1f}% (DD {g_3y['dd']:.1f}%) | {g_yrs} | OOS12: {g_12['ret']:+.1f}% (DD {g_12['dd']:.1f}%)")

    # [2] 21-OFFSET & REAL CALENDAR ANTI-LUCK STRESS TEST
    lines.append("\n[2] 21-OFFSET STRESS TEST: P0_CASH vs P3_CHOP_GOLD50 vs P7_GOLD50_3D_CONFIRM")
    off_data = {k: {"ret": [], "dd": [], "oos12": []} for k in ("cash", "chop_gold_50dma", "gold_50dma_3d_confirm")}
    for off in range(21):
        for pm in off_data:
            r = simulate_parking(pm, dates, regimes, panel, fii_map, fii_dates, gold_map, parking_mode=pm, schedule_mode="modulo", offset=off)
            off_data[pm]["ret"].append(r["ret_pct"])
            off_data[pm]["dd"].append(r["max_dd"])
            off_data[pm]["oos12"].append(r["oos12"]["ret"])
    for pm, lbl in (("cash", "P0_CASH_ONLY"), ("chop_gold_50dma", "P3_CHOP_GOLD_50DMA"), ("gold_50dma_3d_confirm", "P7_GOLD50_3D_CONF")):
        ra, da, oa = np.array(off_data[pm]["ret"]), np.array(off_data[pm]["dd"]), np.array(off_data[pm]["oos12"])
        imp = int(np.sum(ra > np.array(off_data["cash"]["ret"]))) if pm != "cash" else 0
        extra = f" | Beat Cash: {imp}/21" if pm != "cash" else ""
        lines.append(
            f"  {lbl:<20}: MedRet {np.median(ra):+5.1f}% (Min {ra.min():+5.1f}%/Max {ra.max():+5.1f}%) | "
            f"MedDD {np.median(da):5.1f}% | MedOOS12 {np.median(oa):+5.1f}%{extra}"
        )

    for cal_lbl, sm in (("1st of Month", "month_start"), ("15th of Month", "month_mid"), ("1st+15th", "bi_month")):
        r0 = simulate_parking("c", dates, regimes, panel, fii_map, fii_dates, gold_map, parking_mode="cash", schedule_mode=sm)
        r3 = simulate_parking("g3", dates, regimes, panel, fii_map, fii_dates, gold_map, parking_mode="chop_gold_50dma", schedule_mode=sm)
        r7 = simulate_parking("g7", dates, regimes, panel, fii_map, fii_dates, gold_map, parking_mode="gold_50dma_3d_confirm", schedule_mode=sm)
        lines.append(
            f"  Cal [{cal_lbl:<13}]: Cash {r0['ret_pct']:+5.1f}% (O12 {r0['oos12']['ret']:+5.1f}%) -> "
            f"ChopGold {r3['ret_pct']:+5.1f}% (O12 {r3['oos12']['ret']:+5.1f}%) | Gold3dConf {r7['ret_pct']:+5.1f}% (O12 {r7['oos12']['ret']:+5.1f}%)"
        )

    # [3] GOLD TRADE LEDGER (P7_GOLD50_3D_CONFIRM_1X)
    lines.append("\n[3] GOLD TRADE LEDGER (P7_GOLD50_3D_CONFIRM_1X)")
    for gt in res["P7_GOLD50_3D_CONFIRM_1X"]["gold_trades"]:
        lines.append(
            f"  {gt['en_d']}->{gt['ex_d']} | qty={gt['qty']:>4d} | {gt['en_px']:>6.2f}->{gt['ex_px']:>6.2f} | "
            f"{gt['hold']:>3d}d | Net {gt['net']:>+6.0f} ({gt['ret_pct']:>+5.1f}%) | {gt['reason']}"
        )

    p0 = res["P0_CASH_ONLY"]
    p1 = res["P1_CHOP_LIQUID_6PCT"]
    p3 = res["P3_CHOP_GOLD_ABOVE_50DMA"]
    p4 = res["P4_NONBEAR_IDLE_GOLD_50D"]
    p7 = res["P7_GOLD50_3D_CONFIRM_1X"]
    tg = (
        f"🥇 <b>TRACK 3D: FYERS GOLDBEES CHOP PARKING AUDIT</b>\n"
        f"Base M4+FII&lt;=70% | 100% Cash on BEAR_ACTIVE\n"
        f"• <b>Cash Only:</b> {p0['ret_pct']:+.1f}% (₹{p0['net']:+.0f}) | DD {p0['max_dd']:.1f}% | OOS12 {p0['oos12']['ret']:+.1f}%\n"
        f"• <b>CHOP Liquid 6%:</b> {p1['ret_pct']:+.1f}% (₹{p1['net']:+.0f}) | DD {p1['max_dd']:.1f}% | OOS12 {p1['oos12']['ret']:+.1f}%\n"
        f"• <b>CHOP Gold&gt;50D:</b> <b>{p3['ret_pct']:+.1f}%</b> (₹{p3['net']:+.0f}) | DD {p3['max_dd']:.1f}% | OOS12 <b>{p3['oos12']['ret']:+.1f}%</b> ({p3['g_n']}g)\n"
        f"• <b>All-Idle Gold&gt;50D:</b> <b>{p4['ret_pct']:+.1f}%</b> (₹{p4['net']:+.0f}) | DD {p4['max_dd']:.1f}% | OOS12 <b>{p4['oos12']['ret']:+.1f}%</b> ({p4['g_n']}g)\n"
        f"• <b>Gold 3d-Conf 1x:</b> <b>{p7['ret_pct']:+.1f}%</b> (₹{p7['net']:+.0f}) | DD {p7['max_dd']:.1f}% | OOS12 <b>{p7['oos12']['ret']:+.1f}%</b> ({p7['g_n']}g)\n"
        f"<i>Gold B&amp;H Ref: 3Y {g_3y['ret']:+.1f}% | OOS12 {g_12['ret']:+.1f}%</i>"
    )
    return "\n".join(lines), tg


def run_selftest() -> None:
    log("=== RUNNING TRACK 3D GOLDBEES AUDIT SELF-TEST ===")
    rng = np.random.default_rng(42)
    cur = datetime(2023, 6, 1, tzinfo=IST)
    dates: List[str] = []
    while len(dates) < 860:
        if cur.weekday() < 5:
            dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)

    nf, px = [], 20000.0
    fii_map: Dict[str, Dict[str, float]] = {}
    gold_raw = []
    gpx = 55.0
    for i, d in enumerate(dates):
        mu = 0.0008 if i < 360 else ((-0.0014 if i < 520 else 0.0002))
        c = px * (1.0 + rng.normal(mu, 0.008))
        nf.append([d, px, max(px, c) * 1.003, min(px, c) * 0.997, c, 0.0])
        px = c
        fl_pct = float(np.clip(52 + 26 * np.sin(i / 45.0) + rng.normal(0, 4), 12, 84))
        fii_map[d] = {"date": d, "fii_long_pct": fl_pct, "client_long_pct": 100.0 - fl_pct, "fii_fut_net": 0.0}
        gpx = gpx * (1.0 + rng.normal(0.0007, 0.006))
        gold_raw.append((d, gpx))

    g_cl = np.array([x[1] for x in gold_raw])
    g_s20, g_s50 = rolling_mean(g_cl, 20), rolling_mean(g_cl, 50)
    gold_map = {
        gold_raw[i][0]: {
            "c": float(g_cl[i]),
            "sma20": float(g_s20[i]) if not np.isnan(g_s20[i]) else float(g_cl[i]),
            "sma50": float(g_s50[i]) if not np.isnan(g_s50[i]) else float(g_cl[i]),
        }
        for i in range(len(gold_raw))
    }

    stocks: Dict[str, List[List[Any]]] = {}
    for k, s in enumerate(list(SECTOR_MAP.keys())[:45]):
        spx = float(rng.uniform(200, 1800))
        alpha = 0.0006 if k < 10 else -0.0001
        rows = []
        for i, d in enumerate(dates):
            nf_r = (nf[i][4] / nf[i - 1][4] - 1.0) if i > 0 else 0.0
            c = max(60.0, spx * (1.0 + 1.05 * nf_r + alpha + rng.normal(0, 0.013)))
            rows.append([d, spx, max(spx, c) * 1.007, min(spx, c) * 0.993, c, 1e5])
            spx = c
        stocks[s] = rows

    rep, _ = run_gold_audit(nf, stocks, fii_map, "SYNTH:GOLDBEES", gold_map)
    print(rep[:3500] + "\n... [selftest truncated] ...")
    log("=== TRACK 3D SELF-TEST PASSED (0 BEAR_ACTIVE leaks) ===")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Track 3D: FYERS GOLDBEES Chop Parking Audit")
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--refresh-data", action="store_true")
    args = p.parse_args()
    if args.selftest:
        run_selftest()
        sys.exit(0)

    nf, stocks = load_daily_cache()
    fii_map = load_fii_map(FII_CSV)
    gold_src, gold_map = load_or_fetch_goldbees(force_gold_refresh=args.refresh_data)
    rep, tg = run_gold_audit(nf, stocks, fii_map, gold_src, gold_map)
    print("\n" + rep + "\n", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = now_ist().strftime("%Y%m%d_%H%M")
    (REPORT_DIR / f"gold_chop_audit_{ts_tag}.txt").write_text(rep, encoding="utf-8")
    send_telegram(tg)
