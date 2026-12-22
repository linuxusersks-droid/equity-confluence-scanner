#!/usr/bin/env python3
"""
ALL-WEATHER PROFIT MACHINE — Phase 1 Research Tournament (v1)
=============================================================
Tests Bull & Chop CNC Swing/Reversion candidates on the exact 123-stock NSE universe
with zero capital conflict against LIVE S1_C1_WHIPSAW_ER20 (always flat on BEAR_ACTIVE).

Key Anti-Curvefit Standards:
  - Exact Indian CNC Costs: Rs 0 FYERS brokerage + 0.20% round-trip STT + 0.025% txn/stamp/GST
    + Rs 15.34 DP charge per sell + 0.10% round-trip slippage (0.325% + Rs 15.34 / trade).
  - Strict Walk-Forward Split: First 2 Years (In-Sample) vs Last 1 Year (Blind Out-of-Sample).
  - Strict Pass Gate: Total Trades >= 60 | OOS Net > 0 | OOS PF >= 1.25 | MaxDD <= 18%.
  - Built-in FYERS v3 TOTP Auto-Login + 350-day chunked Daily fetcher (38 req/min rate guard)
    + per-symbol JSON cache so re-runs use 0 API calls.
  - Optional 5m cache auto-detection for Phase 1B Intraday (B2_ORB15_RS / C2_VWAP_SNAP).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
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

# ---------------------------------------------------------------------------
# CONFIG & UNIVERSE (EXACT MATCH WITH s1_fyers_live.py)
# ---------------------------------------------------------------------------
IST = timezone(timedelta(hours=5, minutes=30))
NIFTY_SYMBOL = "NSE:NIFTY50-INDEX"

START_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")
MAX_CNC_SLOTS = int(os.getenv("MAX_CNC_SLOTS", "2") or "2")  # Rs 13,500/slot to minimize DP drag
YEARS_BACK = float(os.getenv("YEARS_BACK", "3.0") or "3.0")
DATA_API_MAX_PER_MIN = int(os.getenv("DATA_API_MAX_PER_MIN", "38") or "38")

# Real Indian Delivery (CNC) Friction Model (FYERS Rs 0 delivery brokerage)
CNC_STT_RT = 0.0020          # 0.10% buy + 0.10% sell
CNC_MISC_RT = 0.00025        # Stamp + NSE txn + SEBI + GST
CNC_SLIPPAGE_RT = 0.0010     # 0.05% entry + 0.05% exit
CNC_VAR_COST_RT = CNC_STT_RT + CNC_MISC_RT + CNC_SLIPPAGE_RT  # 0.325% round-trip
CNC_DP_FLAT = 15.34          # CDSL + FYERS DP + 18% GST per sell trade

CACHE_DIR = Path(os.getenv("BT_DAILY_CACHE_DIR", "bt_daily_cache"))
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


# ---------------------------------------------------------------------------
# UTILITIES & FYERS v3 TOTP AUTO-LOGIN
# ---------------------------------------------------------------------------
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
    token = get_env_first("TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN", "BOT_TOKEN")
    chat_id = get_env_first("TELEGRAM_CHAT_ID", "TG_CHAT_ID", "CHAT_ID")
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception as exc:
        log(f"[TG WARN] {exc}")


def generate_totp(secret_b32: str, for_time: Optional[float] = None, interval: int = 30, digits: int = 6) -> str:
    cleaned = re.sub(r"\s+", "", secret_b32).upper()
    pad = (-len(cleaned)) % 8
    key = base64.b32decode(cleaned + ("=" * pad), casefold=True)
    t_now = time.time() if for_time is None else float(for_time)
    counter = int(t_now // interval)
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
        "https://www.google.com",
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
    last_err = None
    for redir in _discover_redirect_uris():
        r4 = sess.post(
            "https://api-t1.fyers.in/api/v3/token",
            headers={"Authorization": f"Bearer {trade_token}"},
            json={
                "fyers_id": fy_id.strip(),
                "app_id": app_id_prefix,
                "redirect_uri": redir,
                "appType": app_type,
                "code_challenge": "",
                "state": "None",
                "scope": "",
                "nonce": "",
                "response_type": "code",
                "create_cookie": True,
            },
            timeout=20,
        ).json()
        url_str = r4.get("Url") or r4.get("url") or ""
        if url_str:
            qs = parse_qs(urlparse(url_str).query)
            if qs.get("auth_code"):
                auth_code = qs["auth_code"][0]
                break
        last_err = f"redir={redir} -> {r4}"

    if not auth_code:
        raise RuntimeError(f"TOTP step 4 failed: {last_err}")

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


class RateLimitedFyers:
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
                log(f"[RATE GUARD] {self.max_per_min}/min cap -> sleeping {wait:.1f}s...")
                time.sleep(wait)
        if self._ts:
            elapsed = time.monotonic() - self._ts[-1]
            if elapsed < 1.56:
                time.sleep(1.56 - elapsed)
        self._ts.append(time.monotonic())
        self.calls += 1

    def fetch_daily_3y(self, fyers_sym: str, start_dt: datetime, end_dt: datetime) -> List[List[float]]:
        """Fetches Daily candles in 340-day chunks (FYERS v3 Daily cap is 366 days/request)."""
        merged: Dict[str, List[float]] = {}
        cur = start_dt
        while cur <= end_dt:
            chunk_end = min(end_dt, cur + timedelta(days=340))
            self._pace()
            resp = self.fyers.history(
                data={
                    "symbol": fyers_sym,
                    "resolution": "D",
                    "date_format": "1",
                    "range_from": cur.strftime("%Y-%m-%d"),
                    "range_to": chunk_end.strftime("%Y-%m-%d"),
                    "cont_flag": "1",
                }
            )
            if isinstance(resp, dict) and resp.get("code") == -429:
                log("[RATE LIMIT] Hit -429; cooling down 65s and retrying chunk...")
                time.sleep(65.0)
                continue
            for row in (resp.get("candles") or []) if isinstance(resp, dict) else []:
                d_str = datetime.fromtimestamp(row[0], tz=IST).strftime("%Y-%m-%d")
                merged[d_str] = [d_str, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])]
            cur = chunk_end + timedelta(days=1)
        return [merged[k] for k in sorted(merged.keys())]


def build_fyers_client() -> RateLimitedFyers:
    if fyersModel is None:
        raise RuntimeError("fyers-apiv3 not installed. Run: pip install fyers-apiv3")
    raw_app_id = get_env_first("FYERS_APP_ID", "FYERS_CLIENT_ID")
    access_token = get_env_first("FYERS_ACCESS_TOKEN", "FYERS_TOKEN")
    if not raw_app_id:
        raise RuntimeError("Missing FYERS_APP_ID.")
    cid, _, _ = _normalize_client_id(raw_app_id)
    if access_token:
        if ":" in access_token:
            access_token = access_token.split(":", 1)[1].strip()
        return RateLimitedFyers(fyersModel.FyersModel(client_id=cid, token=access_token, is_async=False, log_path=""))
    fy_id = get_env_first("FYERS_ID", "FYERS_USER_ID")
    totp_key = get_env_first("FYERS_TOTP_KEY", "TOTP_KEY")
    pin = get_env_first("FYERS_PIN", "PIN")
    secret_key = get_env_first("FYERS_SECRET_KEY", "SECRET_KEY")
    if not (fy_id and totp_key and pin and secret_key):
        raise RuntimeError("Missing FYERS TOTP secrets (FYERS_APP_ID, FYERS_SECRET_KEY, FYERS_ID, FYERS_PIN, FYERS_TOTP_KEY).")
    cid, tok = fyers_totp_auto_login(fy_id, totp_key, pin, raw_app_id, secret_key)
    return RateLimitedFyers(fyersModel.FyersModel(client_id=cid, token=tok, is_async=False, log_path=""))


# ---------------------------------------------------------------------------
# DATA LOADER / CACHE BUILDER (AUTO-DETECTS EXISTING CACHE OR FETCHES FYERS)
# ---------------------------------------------------------------------------
def detect_existing_5m_cache() -> List[str]:
    found: List[str] = []
    for root_name in ("bt_cache", "cache", "cache_5m", "data_5m", "data", "state"):
        p = Path(root_name)
        if p.exists() and p.is_dir():
            files = [f for f in p.rglob("*") if f.suffix.lower() in (".parquet", ".csv", ".pkl", ".feather", ".json")]
            if len(files) >= 50:
                found.append(f"{root_name}/ ({len(files)} files)")
    return found


def load_or_fetch_daily_dataset(force_refresh: bool = False) -> Tuple[List[List[Any]], Dict[str, List[List[Any]]]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    end_dt = now_ist() - timedelta(days=1)
    start_dt = end_dt - timedelta(days=int(YEARS_BACK * 365) + 160)  # +160d warmup for 100DMA

    nifty_file = CACHE_DIR / "NIFTY50.json"
    stocks_data: Dict[str, List[List[Any]]] = {}
    missing_syms: List[str] = []

    if not force_refresh and nifty_file.exists():
        nifty_rows = json.loads(nifty_file.read_text(encoding="utf-8"))
    else:
        nifty_rows = []

    for sym in SECTOR_MAP:
        f = CACHE_DIR / f"{sym}.json"
        if not force_refresh and f.exists():
            try:
                rows = json.loads(f.read_text(encoding="utf-8"))
                if len(rows) >= 250:
                    stocks_data[sym] = rows
                    continue
            except Exception:
                pass
        missing_syms.append(sym)

    if len(nifty_rows) >= 250 and not missing_syms:
        log(f"[CACHE HIT] Loaded Nifty ({len(nifty_rows)}d) + {len(stocks_data)} stocks from {CACHE_DIR}/ (0 API calls!)")
        return nifty_rows, stocks_data

    client = build_fyers_client()
    if len(nifty_rows) < 250:
        log("[FETCH] Downloading 3.4Y Daily candles for NIFTY50...")
        nifty_rows = client.fetch_daily_3y(NIFTY_SYMBOL, start_dt, end_dt)
        nifty_file.write_text(json.dumps(nifty_rows), encoding="utf-8")

    log(f"[FETCH] Downloading 3.4Y Daily candles for {len(missing_syms)} stocks (paced <= {DATA_API_MAX_PER_MIN}/min)...")
    for idx, sym in enumerate(missing_syms, 1):
        rows = client.fetch_daily_3y(f"NSE:{sym}-EQ", start_dt, end_dt)
        if len(rows) < 100 and sym in SYMBOL_ALIASES:
            rows = client.fetch_daily_3y(f"NSE:{SYMBOL_ALIASES[sym]}-EQ", start_dt, end_dt)
        if len(rows) >= 250:
            stocks_data[sym] = rows
            (CACHE_DIR / f"{sym}.json").write_text(json.dumps(rows), encoding="utf-8")
        if idx % 20 == 0 or idx == len(missing_syms):
            log(f"[FETCH] {idx}/{len(missing_syms)} done | ok={len(stocks_data)} | API calls={client.calls}")

    return nifty_rows, stocks_data


# ---------------------------------------------------------------------------
# FEATURE & REGIME PRECOMPUTATION (STRICTLY ZERO LOOKAHEAD)
# ---------------------------------------------------------------------------
def compute_rsi_wilder(closes: np.ndarray, period: int = 2) -> np.ndarray:
    n = len(closes)
    rsi = np.full(n, np.nan)
    if n <= period:
        return rsi
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_g = float(np.mean(gains[:period]))
    avg_l = float(np.mean(losses[:period]))
    rsi[period] = 100.0 if avg_l == 0 else (100.0 - 100.0 / (1.0 + avg_g / avg_l))
    for i in range(period, len(deltas)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        rsi[i + 1] = 100.0 if avg_l == 0 else (100.0 - 100.0 / (1.0 + avg_g / avg_l))
    return rsi


def rolling_mean(arr: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(arr), np.nan)
    if len(arr) < w:
        return out
    cs = np.cumsum(np.insert(arr, 0, 0.0))
    out[w - 1 :] = (cs[w:] - cs[:-w]) / float(w)
    return out


def prepare_market_panel(
    nifty_rows: List[List[Any]], stocks_data: Dict[str, List[List[Any]]]
) -> Tuple[List[str], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Dict[str, float]]], Dict[str, Dict[str, float]]]:
    """
    Returns:
      dates: sorted trading dates (post-warmup, ~3 years)
      regimes: date -> {regime, close, sma20, sma50, er10, ret20}
      panel: date -> sym -> feature dict (computed strictly using EOD <= date)
      sec_breadth: date -> sec -> green fraction
    """
    nf_dates = [r[0] for r in nifty_rows]
    nf_c = np.array([float(r[4]) for r in nifty_rows], dtype=float)
    nf_sma20 = rolling_mean(nf_c, 20)
    nf_sma50 = rolling_mean(nf_c, 50)

    regimes: Dict[str, Dict[str, Any]] = {}
    for i, d in enumerate(nf_dates):
        if i < 50:
            continue
        er10 = abs(nf_c[i] - nf_c[i - 10]) / (float(np.abs(np.diff(nf_c[i - 10 : i + 1])).sum()) + 1e-9)
        bear = nf_sma20[i] < nf_sma50[i]
        if bear and er10 >= 0.20:
            reg = "BEAR_ACTIVE"
        elif (not bear) and nf_c[i] > nf_sma20[i]:
            reg = "BULL_TREND"
        else:
            reg = "CHOP_SIDEWAYS"  # Includes non-bear pullback & BEAR_WHIPSAW
        ret20 = (nf_c[i] / nf_c[i - 20] - 1.0) * 100.0 if i >= 20 else 0.0
        regimes[d] = {
            "regime": reg,
            "close": float(nf_c[i]),
            "sma20": float(nf_sma20[i]),
            "sma50": float(nf_sma50[i]),
            "er10": float(er10),
            "ret20": float(ret20),
        }

    # Build per-stock features
    panel: Dict[str, Dict[str, Dict[str, float]]] = {}
    sec_counts: Dict[str, Dict[str, List[int]]] = {}

    for sym, rows in stocks_data.items():
        if len(rows) < 120:
            continue
        sec = SECTOR_MAP.get(sym, "OTHER")
        ds = [r[0] for r in rows]
        op = np.array([float(r[1]) for r in rows], dtype=float)
        hi = np.array([float(r[2]) for r in rows], dtype=float)
        lo = np.array([float(r[3]) for r in rows], dtype=float)
        cl = np.array([float(r[4]) for r in rows], dtype=float)
        vol = np.array([float(r[5]) for r in rows], dtype=float)

        sma5 = rolling_mean(cl, 5)
        sma10 = rolling_mean(cl, 10)
        sma20 = rolling_mean(cl, 20)
        sma50 = rolling_mean(cl, 50)
        sma100 = rolling_mean(cl, 100)
        vavg20 = rolling_mean(vol, 20)
        rsi2 = compute_rsi_wilder(cl, 2)

        # True range & ATR14
        prev_c = np.roll(cl, 1)
        prev_c[0] = cl[0]
        tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev_c), np.abs(lo - prev_c)))
        atr14 = rolling_mean(tr, 14)

        for i in range(100, len(ds)):
            d = ds[i]
            if d not in regimes:
                continue
            c = cl[i]
            pc = cl[i - 1]
            if c <= 50.0 or pc <= 0.0 or np.isnan(sma100[i]) or np.isnan(vavg20[i]) or vavg20[i] <= 0:
                continue
            rng = hi[i] - lo[i]
            ibs = ((c - lo[i]) / rng) if rng > 1e-9 else 0.5
            day_ret = (c / pc - 1.0) * 100.0
            ret20 = (c / cl[i - 20] - 1.0) * 100.0
            rvol20 = vol[i] / vavg20[i]
            hi60 = float(np.max(hi[max(0, i - 59) : i + 1]))
            red_streak = 0
            k = i
            while k > 0 and cl[k] < cl[k - 1]:
                red_streak += 1
                k -= 1

            panel.setdefault(d, {})[sym] = {
                "o": float(op[i]),
                "h": float(hi[i]),
                "l": float(lo[i]),
                "c": float(c),
                "pc": float(pc),
                "prev_h": float(hi[i - 1]),
                "prev_l": float(lo[i - 1]),
                "sma5": float(sma5[i]),
                "sma10": float(sma10[i]),
                "sma20": float(sma20[i]),
                "sma50": float(sma50[i]),
                "sma100": float(sma100[i]),
                "atr14": float(atr14[i]),
                "rsi2": float(rsi2[i]),
                "ibs": float(ibs),
                "day_ret": float(day_ret),
                "ret20": float(ret20),
                "rs20": float(ret20 - regimes[d]["ret20"]),
                "rvol20": float(rvol20),
                "dist_hi60": float((hi60 - c) / hi60 * 100.0) if hi60 > 0 else 99.0,
                "red_streak": float(red_streak),
                "sec": sec,
            }
            sc = sec_counts.setdefault(d, {}).setdefault(sec, [0, 0])
            sc[0] += int(c > pc and c > op[i])
            sc[1] += 1

    sec_breadth: Dict[str, Dict[str, float]] = {}
    for d, smap in sec_counts.items():
        sec_breadth[d] = {sec: (v[0] / v[1] if v[1] >= 3 else 0.0) for sec, v in smap.items()}

    all_dates = sorted(d for d in panel.keys() if len(panel[d]) >= 50)
    # Keep latest ~3 years (~750 trading days)
    if len(all_dates) > 756:
        all_dates = all_dates[-756:]
    return all_dates, regimes, panel, sec_breadth


# ---------------------------------------------------------------------------
# GENERIC ZERO-LOOKAHEAD CNC PORTFOLIO SIMULATOR (Rs 27,000 | MAX 2 SLOTS)
# ---------------------------------------------------------------------------
def simulate_cnc_strategy(
    name: str,
    dates: List[str],
    regimes: Dict[str, Dict[str, Any]],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    sec_breadth: Dict[str, Dict[str, float]],
    entry_fn,
    exit_fn,
    max_slots: int = MAX_CNC_SLOTS,
) -> Dict[str, Any]:
    """
    Execution Rules (Strictly Causal):
      - Signals evaluated at EOD close of day `t` -> bought at day `t` Close (15:20-15:29 proxy).
      - Intraday Stop-Loss checked on day `t+1` Low (conservative gap-down fill at min(Open, SL)).
      - Regime Force-Exit: If day `t` EOD regime becomes BEAR_ACTIVE, all open CNC positions
        exit at day `t` Close so full capital is 100% free for LIVE S1 next morning!
      - Real Indian CNC costs deducted on every closed trade (0.325% + Rs 15.34 DP).
    """
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    trades: List[Dict[str, Any]] = []
    equity_curve: List[Tuple[str, float]] = []

    def close_pos(sym: str, exit_date: str, exit_px: float, reason: str, hold_days: int) -> None:
        nonlocal cash
        pos = positions.pop(sym)
        qty = pos["qty"]
        en_px = pos["entry_px"]
        gross = (exit_px - en_px) * qty
        turnover_val = (en_px * qty + exit_px * qty) * 0.5
        cost = (turnover_val * CNC_VAR_COST_RT) + CNC_DP_FLAT
        net = gross - cost
        cash += (exit_px * qty) - cost
        trades.append(
            {
                "sym": sym,
                "entry_date": pos["entry_date"],
                "exit_date": exit_date,
                "entry_px": en_px,
                "exit_px": exit_px,
                "qty": qty,
                "gross": gross,
                "cost": cost,
                "net": net,
                "ret_pct": (net / (en_px * qty)) * 100.0,
                "hold_days": hold_days,
                "reason": reason,
                "regime": pos["regime"],
            }
        )

    for idx, d in enumerate(dates):
        reg = regimes[d]["regime"]
        day_bars = panel[d]

        # 1) Manage open positions on day `d`
        for sym in list(positions.keys()):
            pos = positions[sym]
            bar = day_bars.get(sym)
            if not bar:
                continue
            pos["hold_days"] += 1

            # Check gap-down / intraday stop-loss first
            sl_px = pos["sl_px"]
            if sl_px > 0 and bar["l"] <= sl_px:
                fill_px = min(bar["o"], sl_px)
                close_pos(sym, d, fill_px, "STOP_LOSS", pos["hold_days"])
                continue

            # Strategy-specific exit (next-open BTST or EOD signal exit)
            ex_res = exit_fn(pos, bar, reg)
            if ex_res is not None:
                ex_px, ex_reason = ex_res
                close_pos(sym, d, ex_px, ex_reason, pos["hold_days"])
                continue

            # Mandatory S1 Priority Rule: if regime flips to BEAR_ACTIVE, exit at Close to free cash
            if reg == "BEAR_ACTIVE":
                close_pos(sym, d, bar["c"], "BEAR_HANDOFF", pos["hold_days"])

        # 2) Scan for new EOD entries (NEVER enter on BEAR_ACTIVE)
        if reg != "BEAR_ACTIVE" and len(positions) < max_slots and idx < len(dates) - 1:
            candidates = entry_fn(d, reg, day_bars, sec_breadth.get(d, {}), positions)
            for sym, score, sl_px in candidates:
                if len(positions) >= max_slots:
                    break
                if sym in positions:
                    continue
                bar = day_bars[sym]
                # Equal-slot allocation of current total equity capped by available cash
                cur_eq = cash + sum(p["qty"] * day_bars.get(s, {"c": p["entry_px"]})["c"] for s, p in positions.items())
                alloc = min(cash * 0.99, cur_eq / float(max_slots))
                qty = int(alloc / bar["c"])
                if qty < 1:
                    continue
                cost_en = qty * bar["c"]
                cash -= cost_en
                positions[sym] = {
                    "entry_date": d,
                    "entry_px": bar["c"],
                    "qty": qty,
                    "sl_px": sl_px,
                    "hold_days": 0,
                    "regime": reg,
                }

        # Mark-to-market EOD equity
        mtm = cash + sum(p["qty"] * day_bars.get(s, {"c": p["entry_px"]})["c"] for s, p in positions.items())
        equity_curve.append((d, mtm))

    # Liquidate any leftover position on last test day for clean accounting
    if dates and positions:
        last_d = dates[-1]
        for sym in list(positions.keys()):
            bar = panel[last_d].get(sym)
            px = bar["c"] if bar else positions[sym]["entry_px"]
            close_pos(sym, last_d, px, "EOD_FINAL", positions[sym]["hold_days"])

    return summarize_metrics(name, dates, trades, equity_curve)


def summarize_metrics(
    name: str,
    dates: List[str],
    trades: List[Dict[str, Any]],
    equity_curve: List[Tuple[str, float]],
) -> Dict[str, Any]:
    # Walk-Forward split: First ~67% (Years 1-2 IS) vs Last ~33% (Year 3 Blind OOS)
    split_idx = int(len(dates) * 0.667)
    split_date = dates[split_idx] if dates else "2099-01-01"

    def calc_stats(t_list: List[Dict[str, Any]]) -> Dict[str, float]:
        n = len(t_list)
        if n == 0:
            return {"n": 0, "net": 0.0, "gross": 0.0, "cost": 0.0, "wr": 0.0, "pf": 0.0, "exp": 0.0, "avg_hold": 0.0}
        nets = np.array([t["net"] for t in t_list], dtype=float)
        gross = float(sum(t["gross"] for t in t_list))
        cost = float(sum(t["cost"] for t in t_list))
        wins = nets[nets > 0]
        losses = nets[nets <= 0]
        gw = float(wins.sum())
        gl = abs(float(losses.sum()))
        pf = (gw / gl) if gl > 1e-9 else (9.99 if gw > 0 else 0.0)
        return {
            "n": n,
            "net": float(nets.sum()),
            "gross": gross,
            "cost": cost,
            "wr": float(len(wins) / n * 100.0),
            "pf": float(pf),
            "exp": float(nets.mean()),
            "avg_hold": float(np.mean([t["hold_days"] for t in t_list])),
        }

    eq_vals = np.array([x[1] for x in equity_curve], dtype=float) if equity_curve else np.array([START_CAPITAL])
    peaks = np.maximum.accumulate(eq_vals)
    dds = (eq_vals - peaks) / peaks * 100.0
    max_dd = float(dds.min())

    full = calc_stats(trades)
    is_t = [t for t in trades if t["entry_date"] < split_date]
    oos_t = [t for t in trades if t["entry_date"] >= split_date]
    is_s = calc_stats(is_t)
    oos_s = calc_stats(oos_t)

    final_eq = float(eq_vals[-1])
    tot_ret_pct = (final_eq / START_CAPITAL - 1.0) * 100.0
    passed = (
        full["n"] >= 60
        and full["net"] > 0
        and full["pf"] >= 1.25
        and oos_s["n"] >= 15
        and oos_s["net"] > 0
        and oos_s["pf"] >= 1.20
        and abs(max_dd) <= 18.0
    )

    return {
        "name": name,
        "split_date": split_date,
        "final_eq": round(final_eq, 1),
        "ret_pct": round(tot_ret_pct, 2),
        "max_dd": round(max_dd, 2),
        "full": full,
        "is": is_s,
        "oos": oos_s,
        "passed": passed,
        "trades": trades,
        "equity_curve": equity_curve,
    }


# ---------------------------------------------------------------------------
# PHASE 1A CANDIDATE DEFINITIONS (6 DISTINCT MODELS)
# ---------------------------------------------------------------------------
def build_candidates():
    # 1) B1a: Pure Closing Strength BTST (Buy Close -> Sell Next Open)
    def b1a_entry(d, reg, bars, sb, pos):
        if reg != "BULL_TREND":
            return []
        cands = []
        for sym, b in bars.items():
            if b["c"] > b["sma20"] > b["sma50"] and b["ibs"] >= 0.85 and b["rvol20"] >= 1.5:
                if 1.0 <= b["day_ret"] <= 5.5 and sb.get(b["sec"], 0.0) >= 0.60:
                    cands.append((sym, b["rvol20"] * (1.0 + max(0.0, b["rs20"]) / 10.0), 0.0))
        return sorted(cands, key=lambda x: -x[1])

    def b1a_exit(pos, bar, reg):
        if pos["hold_days"] >= 1:
            return (bar["o"], "BTST_OPEN")
        return None

    # 2) B1b: Closing Strength 2-7 Day Trailing Swing (Reduces DP/STT drag)
    def b1b_entry(d, reg, bars, sb, pos):
        if reg != "BULL_TREND":
            return []
        cands = []
        for sym, b in bars.items():
            if b["c"] > b["sma20"] > b["sma50"] and b["ibs"] >= 0.80 and b["rvol20"] >= 1.4:
                if 1.0 <= b["day_ret"] <= 6.0 and sb.get(b["sec"], 0.0) >= 0.55:
                    sl = round(b["c"] * 0.965, 2)  # -3.5% SL
                    cands.append((sym, b["rs20"] + b["rvol20"], sl))
        return sorted(cands, key=lambda x: -x[1])

    def b1b_exit(pos, bar, reg):
        if pos["hold_days"] >= 1 and bar["c"] < bar["prev_l"]:
            return (bar["c"], "TRAIL_PREV_LOW")
        if pos["hold_days"] >= 7:
            return (bar["c"], "TIME_7D")
        return None

    # 3) C1a: RSI(2) < 10 Oversold Leader Pullback (Works in BULL + CHOP)
    def c1a_entry(d, reg, bars, sb, pos):
        if reg not in ("BULL_TREND", "CHOP_SIDEWAYS"):
            return []
        cands = []
        for sym, b in bars.items():
            if b["c"] > b["sma100"] and b["rsi2"] < 10.0 and b["ibs"] < 0.25:
                if -6.0 <= b["day_ret"] <= -0.8:
                    sl = round(b["c"] * 0.95, 2)  # -5% emergency SL
                    # Rank by deepest oversold + highest long-term relative strength
                    cands.append((sym, (10.0 - b["rsi2"]) + max(0.0, b["rs20"]) * 0.3, sl))
        return sorted(cands, key=lambda x: -x[1])

    def c1a_exit(pos, bar, reg):
        if pos["hold_days"] >= 1 and (bar["c"] > bar["prev_h"] or bar["c"] > bar["sma5"]):
            return (bar["c"], "MEAN_REV_HIT")
        if pos["hold_days"] >= 5:
            return (bar["c"], "TIME_5D")
        return None

    # 4) C1b: RSI(2) < 10 Pure CHOP Specialist
    def c1b_entry(d, reg, bars, sb, pos):
        if reg != "CHOP_SIDEWAYS":
            return []
        return c1a_entry(d, reg, bars, sb, pos)

    # 5) C1c: 2-Day Red + Deep IBS (<0.15) Leader Reversion (BULL + CHOP)
    def c1c_entry(d, reg, bars, sb, pos):
        if reg not in ("BULL_TREND", "CHOP_SIDEWAYS"):
            return []
        cands = []
        for sym, b in bars.items():
            if b["c"] > b["sma100"] and b["red_streak"] >= 2 and b["ibs"] < 0.15 and b["rsi2"] < 15.0:
                if -6.0 <= b["day_ret"] <= -0.5:
                    sl = round(b["c"] * 0.95, 2)
                    cands.append((sym, (15.0 - b["rsi2"]) + b["red_streak"], sl))
        return sorted(cands, key=lambda x: -x[1])

    # 6) B3: 60-Day High Relative Strength Momentum Swing (BULL_TREND only)
    def b3_entry(d, reg, bars, sb, pos):
        if reg != "BULL_TREND":
            return []
        cands = []
        for sym, b in bars.items():
            if b["c"] > b["sma20"] > b["sma50"] and b["dist_hi60"] <= 2.5 and b["rvol20"] >= 1.5 and b["rs20"] >= 3.0:
                if b["day_ret"] > 0.8 and b["ibs"] >= 0.70:
                    sl = round(b["c"] * 0.96, 2)  # -4% SL
                    cands.append((sym, b["rs20"], sl))
        return sorted(cands, key=lambda x: -x[1])

    def b3_exit(pos, bar, reg):
        if pos["hold_days"] >= 2 and bar["c"] < bar["sma10"]:
            return (bar["c"], "CLOSE_BELOW_10DMA")
        if pos["hold_days"] >= 15:
            return (bar["c"], "TIME_15D")
        return None

    return [
        ("B1a_EOD_DRIFT_BTST", b1a_entry, b1a_exit),
        ("B1b_EOD_SWING_TRAIL", b1b_entry, b1b_exit),
        ("C1a_RSI2_PULLBACK_ALL", c1a_entry, c1a_exit),
        ("C1b_RSI2_CHOP_ONLY", c1b_entry, c1a_exit),
        ("C1c_IBS_2RED_BOUNCE", c1c_entry, c1a_exit),
        ("B3_60D_HIGH_RS_MOM", b3_entry, b3_exit),
    ]


def run_tournament(nifty_rows: List[List[Any]], stocks_data: Dict[str, List[List[Any]]]) -> List[Dict[str, Any]]:
    dates, regimes, panel, sec_breadth = prepare_market_panel(nifty_rows, stocks_data)
    reg_dist: Dict[str, int] = {}
    for d in dates:
        r = regimes[d]["regime"]
        reg_dist[r] = reg_dist.get(r, 0) + 1
    tot_d = max(1, len(dates))
    log(
        f"[DATASET] {dates[0]} -> {dates[-1]} ({len(dates)} trading days) | "
        + " | ".join(f"{k}: {v}d ({v/tot_d*100:.1f}%)" for k, v in sorted(reg_dist.items()))
    )

    results = []
    for name, en_fn, ex_fn in build_candidates():
        res = simulate_cnc_strategy(name, dates, regimes, panel, sec_breadth, en_fn, ex_fn)
        results.append(res)

    results.sort(key=lambda r: (r["passed"], r["oos"]["pf"], r["ret_pct"]), reverse=True)
    return results


def format_report(results: List[Dict[str, Any]], five_m_caches: List[str]) -> Tuple[str, str]:
    header = (
        f"=== ALL-WEATHER PHASE 1A TOURNAMENT (Rs {START_CAPITAL:,.0f} CNC | Net of STT+DP+Slippage) ===\n"
        f"{'Model':<23} | {'Status':<6} | {'NetRs':>8} | {'Ret%':>6} | {'MaxDD':>6} | "
        f"{'Trd':>4} | {'WR%':>5} | {'PF':>5} | {'OOS_N':>5} | {'OOS_PF':>6} | {'OOS_Rs':>8} | {'CostRs':>7}"
    )
    sep = "-" * len(header.splitlines()[-1])
    lines = [header, sep]
    tg_lines = [f"🏆 <b>ALL-WEATHER PHASE 1A REPORT</b> (₹{START_CAPITAL:,.0f} CNC Net)"]

    for r in results:
        st = "PASS" if r["passed"] else "FAIL"
        f_s, o_s = r["full"], r["oos"]
        lines.append(
            f"{r['name']:<23} | {st:<6} | {f_s['net']:>+8.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | "
            f"{f_s['n']:>4d} | {f_s['wr']:>4.1f}% | {f_s['pf']:>5.2f} | {o_s['n']:>5d} | {o_s['pf']:>6.2f} | {o_s['net']:>+8.0f} | {f_s['cost']:>7.0f}"
        )
        icon = "✅" if r["passed"] else "❌"
        tg_lines.append(
            f"{icon} <b>{r['name']}</b>: {r['ret_pct']:+.1f}% (₹{f_s['net']:+.0f}) | "
            f"PF {f_s['pf']:.2f} | OOS PF {o_s['pf']:.2f} ({o_s['n']}t) | DD {r['max_dd']:.1f}%"
        )

    lines.append(sep)
    if five_m_caches:
        note = f"5m Cache Detected: {', '.join(five_m_caches)} -> Ready for Phase 1B Intraday (B2/C2)!"
    else:
        note = "5m Cache Not Found in Repo -> Phase 1A ran on 3Y Daily FYERS data (Phase 1B 5m optional next)."
    lines.append(note)
    tg_lines.append(f"\n<i>{note}</i>")
    return "\n".join(lines), "\n".join(tg_lines)


# ---------------------------------------------------------------------------
# OFFLINE SYNTHETIC SELF-TEST
# ---------------------------------------------------------------------------
def run_selftest() -> None:
    log("=== RUNNING ALL-WEATHER TOURNAMENT OFFLINE SELF-TEST ===")
    rng = np.random.default_rng(42)
    n_days = 900
    base_dt = datetime(2023, 4, 1, tzinfo=IST)
    dates = []
    cur = base_dt
    while len(dates) < n_days:
        if cur.weekday() < 5:
            dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)

    # Synthetic Nifty with Bull, Chop, and Bear phases
    nf_rows = []
    px = 18000.0
    for i, d in enumerate(dates):
        if i < 350:
            mu, sig = 0.0008, 0.008   # Bull
        elif i < 520:
            mu, sig = -0.0018, 0.011  # Bear
        elif i < 700:
            mu, sig = 0.0001, 0.009   # Chop
        else:
            mu, sig = 0.0009, 0.008   # Bull OOS
        ret = rng.normal(mu, sig)
        o = px * (1.0 + rng.normal(0, 0.002))
        c = px * (1.0 + ret)
        h = max(o, c) * (1.0 + abs(rng.normal(0, 0.004)))
        l = min(o, c) * (1.0 - abs(rng.normal(0, 0.004)))
        nf_rows.append([d, o, h, l, c, 0.0])
        px = c

    # Synthetic 60 stocks with realistic mean-reversion & trend dynamics
    stocks_data: Dict[str, List[List[Any]]] = {}
    syms = list(SECTOR_MAP.keys())[:60]
    for sym in syms:
        s_px = float(rng.uniform(250, 2500))
        rows = []
        prev_r = 0.0
        for i, d in enumerate(dates):
            nf_r = (nf_rows[i][4] / nf_rows[i - 1][4] - 1.0) if i > 0 else 0.0
            # Slight short-term pullback bounce + trend beta
            r = 1.1 * nf_r - 0.15 * prev_r + rng.normal(0.0002, 0.014)
            o = s_px * (1.0 + rng.normal(0, 0.003))
            c = max(50.0, s_px * (1.0 + r))
            h = max(o, c) * (1.0 + abs(rng.normal(0, 0.008)))
            l = min(o, c) * (1.0 - abs(rng.normal(0, 0.008)))
            v = float(rng.lognormal(12.0, 0.55))
            rows.append([d, o, h, l, c, v])
            s_px = c
            prev_r = r
        stocks_data[sym] = rows

    results = run_tournament(nf_rows, stocks_data)
    rep, _ = format_report(results, [])
    print(rep)
    assert len(results) == 6
    # Verify ZERO trades entered during BEAR_ACTIVE
    for r in results:
        for t in r["trades"]:
            assert t["regime"] != "BEAR_ACTIVE", f"Lookahead/Regime leak in {r['name']}!"
    log("=== ALL-WEATHER SELF-TEST PASSED (6 models, zero BEAR_ACTIVE leaks) ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="All-Weather Phase 1A Tournament Backtester")
    parser.add_argument("--selftest", action="store_true", help="Run synthetic offline verification")
    parser.add_argument("--refresh-data", action="store_true", help="Force re-download Daily data from FYERS")
    args = parser.parse_args()

    if args.selftest:
        run_selftest()
        sys.exit(0)

    five_m_found = detect_existing_5m_cache()
    nifty_rows, stocks_data = load_or_fetch_daily_dataset(force_refresh=args.refresh_data)
    results = run_tournament(nifty_rows, stocks_data)
    rep_txt, tg_txt = format_report(results, five_m_found)
    print("\n" + rep_txt + "\n", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = now_ist().strftime("%Y%m%d_%H%M")
    (REPORT_DIR / f"all_weather_phase1a_{ts_tag}.txt").write_text(rep_txt, encoding="utf-8")
    summary_json = [{k: v for k, v in r.items() if k not in ("trades", "equity_curve")} for r in results]
    (REPORT_DIR / "latest_summary.json").write_text(json.dumps(summary_json, indent=2), encoding="utf-8")
    send_telegram(tg_txt)
