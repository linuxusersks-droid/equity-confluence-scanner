#!/usr/bin/env python3
"""
S1_C1_WHIPSAW_ER20 — Zero-Bottleneck FYERS v3 Standard Plan Live/Paper Scanner (v3)
===================================================================================
Strategy Lock : S1_C1_WHIPSAW_ER20 (123 NSE Cash Stocks | Bear-Only Morning Short)
Sizing Lock   : 08_2.0x_COMP_THROT10 (Base Rs 1,400 / Rs 800 | Dynamic Compounding | -10% DD -> 0.60x)
Auth          : Built-in FYERS v3 TOTP Auto-Login (FYERS_ID + FYERS_TOTP_KEY + FYERS_PIN +
                FYERS_APP_ID + FYERS_SECRET_KEY) + optional pre-generated FYERS_ACCESS_TOKEN.
API Guard     : Built for FYERS Free Standard Plan (50 req/min Data API | 50 symbols/Quotes batch)
Triggers      : Ready for cron-job.org webhooks (workflow_dispatch / repository_dispatch) & GitHub schedule
Safety        : DRY_RUN=1 by default (Paper-Trade + Telegram Alerts). Live order placement requires
                BOTH DRY_RUN=0 AND ENABLE_LIVE_ORDERS=YES_I_AM_SURE.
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
    fyersModel = None  # Allows offline --selftest without fyers-apiv3 installed

# ---------------------------------------------------------------------------
# TIMEZONE & CONFIG
# ---------------------------------------------------------------------------
IST = timezone(timedelta(hours=5, minutes=30))

START_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")
RISK_MULT = float(os.getenv("RISK_MULT", "2.0") or "2.0")          # 08_2.0x_COMP_THROT10 default
ENABLE_COMP = os.getenv("ENABLE_COMP", "1").strip() == "1"
THROT_DD = float(os.getenv("THROT_DD", "0.10") or "0.10")          # -10% DD -> 0.60x throttle
THROT_FACTOR = float(os.getenv("THROT_FACTOR", "0.60") or "0.60")
MIS_LEVERAGE = float(os.getenv("MIS_LEVERAGE", "5.0") or "5.0")
MAX_DAILY_SLOTS = int(os.getenv("MAX_DAILY_SLOTS", "3") or "3")
MAX_PER_SECTOR = int(os.getenv("MAX_PER_SECTOR", "2") or "2")

DRY_RUN = os.getenv("DRY_RUN", "1").strip() != "0"
ENABLE_LIVE_ORDERS = os.getenv("ENABLE_LIVE_ORDERS", "").strip() == "YES_I_AM_SURE"

STATE_DIR = Path(os.getenv("STATE_DIR", "state"))
CACHE_FILE = STATE_DIR / "premarket_cache.json"
EQUITY_FILE = STATE_DIR / "equity_state.json"
SIGNALS_FILE = STATE_DIR / "today_signals.json"
LAST_RUN_FILE = STATE_DIR / "last_run.json"
TOKEN_CACHE_FILE = STATE_DIR / "fyers_token_cache.json"

NIFTY_SYMBOL = "NSE:NIFTY50-INDEX"

# FYERS Standard Plan Data API cap: 5/sec, 50/min, 5000/day.
# Strictly paced at <= 38 req/min (1.58s spacing in bulk prep) with rolling 60s window guard.
DATA_API_MAX_PER_MIN = int(os.getenv("DATA_API_MAX_PER_MIN", "38") or "38")
QUOTES_BATCH_SIZE = 50

# Exact 123-stock NSE Cash universe mapped to sectors (same as 3-year backtest)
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

SYMBOL_ALIASES: Dict[str, str] = {
    "TATAMOTORS": "TMPV",
}


# ---------------------------------------------------------------------------
# UTILITIES
# ---------------------------------------------------------------------------
def now_ist() -> datetime:
    return datetime.now(IST)


def log(msg: str) -> None:
    ts = now_ist().strftime("%H:%M:%S")
    print(f"[{ts} IST] {msg}", flush=True)


def get_env_first(*names: str, default: str = "") -> str:
    for n in names:
        val = os.getenv(n, "").strip()
        if val:
            return val
    return default


def nse_tick(price: float) -> float:
    if price < 1000.0:
        return 0.05
    if price < 5000.0:
        return 0.10
    if price < 10000.0:
        return 0.50
    if price < 20000.0:
        return 1.00
    return 5.00


def tick_round(price: float, mode: str = "nearest") -> float:
    t = nse_tick(float(price))
    u = float(price) / t
    if mode == "up":
        return round(math.ceil(u - 1e-9) * t, 2)
    if mode == "down":
        return round(math.floor(u + 1e-9) * t, 2)
    return round(round(u) * t, 2)


def to_fyers_sym(sym: str) -> str:
    return f"NSE:{sym}-EQ"


def send_telegram(text: str) -> None:
    token = get_env_first("TELEGRAM_BOT_TOKEN", "TG_BOT_TOKEN", "BOT_TOKEN")
    chat_id = get_env_first("TELEGRAM_CHAT_ID", "TG_CHAT_ID", "CHAT_ID")
    if not token or not chat_id:
        log("[TELEGRAM SKIP] Telegram token/chat_id env vars not set.")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        r = requests.post(
            url,
            json={"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
        if r.status_code != 200:
            log(f"[TELEGRAM WARN] HTTP {r.status_code}: {r.text[:160]}")
    except Exception as exc:
        log(f"[TELEGRAM ERR] {exc}")


def load_equity_state() -> Dict[str, float]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    env_cur = os.getenv("CURRENT_CAPITAL", "").strip()
    env_peak = os.getenv("PEAK_CAPITAL", "").strip()

    st = {
        "start_capital": START_CAPITAL,
        "current_capital": START_CAPITAL,
        "peak_capital": START_CAPITAL,
    }
    if EQUITY_FILE.exists():
        try:
            data = json.loads(EQUITY_FILE.read_text(encoding="utf-8"))
            st["start_capital"] = float(data.get("start_capital", START_CAPITAL))
            st["current_capital"] = float(data.get("current_capital", START_CAPITAL))
            st["peak_capital"] = float(data.get("peak_capital", START_CAPITAL))
        except Exception:
            pass
    if env_cur:
        st["current_capital"] = float(env_cur)
    if env_peak:
        st["peak_capital"] = max(float(env_peak), st["current_capital"])
    else:
        st["peak_capital"] = max(st["peak_capital"], st["current_capital"])
    EQUITY_FILE.write_text(json.dumps(st, indent=2), encoding="utf-8")
    return st


def update_equity_state(new_capital: float) -> Dict[str, float]:
    st = load_equity_state()
    st["current_capital"] = round(float(new_capital), 2)
    st["peak_capital"] = round(max(float(st["peak_capital"]), float(new_capital)), 2)
    EQUITY_FILE.write_text(json.dumps(st, indent=2), encoding="utf-8")
    scale, throttled, dd_pct = compute_sizing_scale(st)
    log(
        f"[EQUITY UPDATED] Current=Rs {st['current_capital']:,.2f} | Peak=Rs {st['peak_capital']:,.2f} | "
        f"DD={dd_pct:.2f}% | Scale={scale:.2f}x | Throttled={throttled}"
    )
    return st


def compute_sizing_scale(eq: Dict[str, float]) -> Tuple[float, bool, float]:
    """Exact 08_2.0x_COMP_THROT10 dynamic sizing multiplier."""
    cur = max(1000.0, float(eq["current_capital"]))
    start = max(1000.0, float(eq["start_capital"]))
    peak = max(cur, float(eq["peak_capital"]))
    dd_pct = (cur - peak) / peak
    scale = (cur / start) if ENABLE_COMP else 1.0
    scale = min(max(scale, 0.40), 5.0)
    throttled = False
    if THROT_DD > 0 and dd_pct <= -THROT_DD:
        scale *= THROT_FACTOR
        throttled = True
    return scale, throttled, dd_pct * 100.0


def load_universe() -> Dict[str, str]:
    sym_file = os.getenv("SYMBOLS_FILE", "").strip()
    if sym_file and Path(sym_file).exists():
        custom = {}
        for line in Path(sym_file).read_text(encoding="utf-8").splitlines():
            s = line.strip().upper()
            if s and not s.startswith("#"):
                custom[s] = SECTOR_MAP.get(s, "OTHER")
        if custom:
            return custom
    return dict(SECTOR_MAP)


def already_ran_today(today_str: str) -> bool:
    if not LAST_RUN_FILE.exists():
        return False
    try:
        data = json.loads(LAST_RUN_FILE.read_text(encoding="utf-8"))
        return data.get("last_live_date") == today_str
    except Exception:
        return False


def mark_ran_today(today_str: str, status: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LAST_RUN_FILE.write_text(
        json.dumps({"last_live_date": today_str, "status": status, "ts_ist": now_ist().isoformat()}, indent=2),
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# FYERS v3 TOTP AUTO-LOGIN (RFC 6238 Pure-Python + Smart Redirect URI Match)
# ---------------------------------------------------------------------------
class FyersRateLimitError(RuntimeError):
    pass


class FyersAuthError(RuntimeError):
    pass


def generate_totp(secret_b32: str, for_time: Optional[float] = None, interval: int = 30, digits: int = 6) -> str:
    """RFC 6238 TOTP generator (zero external dependency, matches pyotp.TOTP exactly)."""
    cleaned = re.sub(r"\s+", "", secret_b32).upper()
    pad = (-len(cleaned)) % 8
    key = base64.b32decode(cleaned + ("=" * pad), casefold=True)
    t_now = time.time() if for_time is None else float(for_time)
    counter = int(t_now // interval)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def _discover_redirect_uris() -> List[str]:
    """
    Collects candidate redirect_uris in priority order:
      1. Explicit FYERS_REDIRECT_URI env var
      2. Any redirect_uri literal found in existing orb_strict_live.py (same repo!)
      3. Standard FYERS v3 defaults
    """
    uris: List[str] = []
    env_uri = get_env_first("FYERS_REDIRECT_URI", "REDIRECT_URI")
    if env_uri:
        uris.append(env_uri)

    # Auto-detect redirect_uri from existing orb_strict_live.py in repo if present
    for fname in ("orb_strict_live.py", "fyers_login.py", "login.py"):
        p = Path(fname)
        if p.exists():
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
                for m in re.findall(r"""redirect_uri["']?\s*[:=]\s*["'](https?://[^"'\s]+)["']""", txt, flags=re.I):
                    if m not in uris:
                        uris.append(m)
                for m in re.findall(r"""REDIRECT_URI\s*=\s*["'](https?://[^"'\s]+)["']""", txt):
                    if m not in uris:
                        uris.append(m)
            except Exception:
                pass

    defaults = [
        "https://trade.fyers.in/api-login/redirect-uri/index.html",
        "https://127.0.0.1/",
        "https://127.0.0.1",
        "https://127.0.0.1:5000/",
        "https://www.google.com/",
        "https://www.google.com",
        "https://localhost/",
    ]
    for d in defaults:
        if d not in uris:
            uris.append(d)
    return uris


def _normalize_client_id(raw_app_id: str) -> Tuple[str, str, str]:
    """Returns (full_client_id, app_id_prefix, app_type)."""
    raw = raw_app_id.strip()
    if "-" in raw:
        prefix, app_type = raw.rsplit("-", 1)
        return raw, prefix, app_type
    return f"{raw}-100", raw, "100"


def _load_cached_daily_token(today_str: str, client_id: str) -> Optional[str]:
    if not TOKEN_CACHE_FILE.exists():
        return None
    try:
        data = json.loads(TOKEN_CACHE_FILE.read_text(encoding="utf-8"))
        if data.get("date") == today_str and data.get("client_id") == client_id and data.get("access_token"):
            return str(data["access_token"])
    except Exception:
        pass
    return None


def _save_cached_daily_token(today_str: str, client_id: str, token: str) -> None:
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        TOKEN_CACHE_FILE.write_text(
            json.dumps({"date": today_str, "client_id": client_id, "access_token": token}, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def fyers_totp_auto_login(
    fy_id: str,
    totp_key: str,
    pin: str,
    raw_app_id: str,
    secret_key: str,
    session: Optional[requests.Session] = None,
) -> Tuple[str, str]:
    """
    Executes FYERS v3 headless TOTP login and returns (full_client_id, access_token).
    Matches FYERS Vagator v2 + API v3 flow used in automated GitHub Actions scanners.
    """
    sess = session or requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"})

    full_client_id, app_id_prefix, app_type = _normalize_client_id(raw_app_id)
    fy_id_b64 = base64.b64encode(fy_id.strip().encode("utf-8")).decode("utf-8")
    pin_b64 = base64.b64encode(pin.strip().encode("utf-8")).decode("utf-8")

    # Step 1: Send login OTP
    r1 = sess.post(
        "https://api-t2.fyers.in/vagator/v2/send_login_otp_v2",
        json={"fy_id": fy_id_b64, "app_id": "2"},
        timeout=20,
    ).json()
    req_key = r1.get("request_key")
    if not req_key:
        raise FyersAuthError(f"Step 1 send_login_otp_v2 failed: {r1}")

    # Wait if current 30s TOTP window is about to roll over (last 3 seconds)
    if session is None and (int(time.time()) % 30) >= 27:
        time.sleep(4.0)

    # Step 2: Verify TOTP
    otp_code = generate_totp(totp_key)
    r2 = sess.post(
        "https://api-t2.fyers.in/vagator/v2/verify_otp",
        json={"request_key": req_key, "otp": otp_code},
        timeout=20,
    ).json()
    req_key2 = r2.get("request_key")
    if not req_key2:
        raise FyersAuthError(f"Step 2 verify_otp failed: {r2}")

    # Step 3: Verify 4-digit PIN
    r3 = sess.post(
        "https://api-t2.fyers.in/vagator/v2/verify_pin_v2",
        json={"request_key": req_key2, "identity_type": "pin", "identifier": pin_b64},
        timeout=20,
    ).json()
    trade_token = (r3.get("data") or {}).get("access_token")
    if not trade_token:
        raise FyersAuthError(f"Step 3 verify_pin_v2 failed: {r3}")

    # Step 4: Get auth_code via /api/v3/token (probing redirect_uris cleanly)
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
                log(f"[AUTH] FYERS TOTP login auth_code obtained (redirect_uri={redir})")
                break
        last_err = f"redir={redir} -> {r4}"

    if not auth_code:
        raise FyersAuthError(f"Step 4 /api/v3/token failed (set FYERS_REDIRECT_URI if custom). Last: {last_err}")

    # Step 5: Exchange auth_code for API v3 access_token
    app_hash = hashlib.sha256(f"{full_client_id}:{secret_key.strip()}".encode("utf-8")).hexdigest()
    r5 = sess.post(
        "https://api-t1.fyers.in/api/v3/validate-authcode",
        json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code},
        timeout=20,
    ).json()
    access_token = r5.get("access_token")
    if not access_token:
        raise FyersAuthError(f"Step 5 validate-authcode failed: {r5}")

    log(f"[AUTH] FYERS v3 access_token generated successfully for {full_client_id}.")
    return full_client_id, str(access_token)


# ---------------------------------------------------------------------------
# FYERS RATE-LIMITED CLIENT WRAPPER
# ---------------------------------------------------------------------------
class SafeFyersClient:
    """
    Wraps FYERS v3 client with a strict rolling 60-second window limiter
    so we NEVER hit FYERS's 50 req/min cap (3 violations = full day ban).
    """

    def __init__(self, fyers_obj: Any, max_per_min: int = DATA_API_MAX_PER_MIN, min_gap_sec: float = 0.25):
        self.fyers = fyers_obj
        self.max_per_min = max_per_min
        self.min_gap_sec = min_gap_sec
        self._timestamps: List[float] = []
        self.call_count = 0

    def _pace(self, extra_gap: float = 0.0) -> None:
        now = time.monotonic()
        self._timestamps = [t for t in self._timestamps if (now - t) < 61.0]
        if len(self._timestamps) >= self.max_per_min:
            wait = 61.2 - (now - self._timestamps[0])
            if wait > 0:
                log(f"[RATE GUARD] Reached {self.max_per_min}/min soft cap. Sleeping {wait:.1f}s...")
                time.sleep(wait)
        if self._timestamps:
            gap = max(self.min_gap_sec, extra_gap)
            elapsed = time.monotonic() - self._timestamps[-1]
            if elapsed < gap:
                time.sleep(gap - elapsed)
        self._timestamps.append(time.monotonic())
        self.call_count += 1

    def _check_resp(self, resp: Any, ctx: str) -> Dict[str, Any]:
        if not isinstance(resp, dict):
            raise RuntimeError(f"{ctx}: unexpected response {resp!r}")
        code = resp.get("code")
        msg = str(resp.get("message", ""))
        if code == -429 or "rate limit" in msg.lower():
            raise FyersRateLimitError(f"FYERS -429 Rate Limit hit during {ctx}: {resp}")
        if code in (-15, -16, -17, -8) or ("token" in msg.lower() and resp.get("s") != "ok"):
            raise FyersAuthError(f"FYERS Auth/Token expired during {ctx}: {resp}")
        return resp

    def history(self, payload: Dict[str, Any], bulk_pace: bool = False) -> Dict[str, Any]:
        self._pace(extra_gap=1.58 if bulk_pace else 0.28)
        resp = self.fyers.history(data=payload)
        return self._check_resp(resp, f"history({payload.get('symbol')})")

    def quotes(self, symbols: List[str]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(symbols), QUOTES_BATCH_SIZE):
            batch = symbols[i : i + QUOTES_BATCH_SIZE]
            self._pace(extra_gap=0.30)
            resp = self.fyers.quotes(data={"symbols": ",".join(batch)})
            self._check_resp(resp, f"quotes(batch={len(batch)})")
            for item in resp.get("d", []) or []:
                n = item.get("n")
                v = item.get("v") or {}
                if n and item.get("s") == "ok":
                    out[n] = v
        return out

    def place_mis_short_and_sl(self, fyers_sym: str, qty: int, sl_px: float) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        if DRY_RUN or not ENABLE_LIVE_ORDERS:
            raise RuntimeError("Blocked: Live orders require DRY_RUN=0 and ENABLE_LIVE_ORDERS=YES_I_AM_SURE")
        entry_req = {
            "symbol": fyers_sym,
            "qty": int(qty),
            "type": 2,
            "side": -1,
            "productType": "INTRADAY",
            "limitPrice": 0,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
            "orderTag": "S1WHIPSAW",
        }
        r_en = self._check_resp(self.fyers.place_order(data=entry_req), f"place_order_entry({fyers_sym})")
        sl_req = {
            "symbol": fyers_sym,
            "qty": int(qty),
            "type": 3,
            "side": 1,
            "productType": "INTRADAY",
            "limitPrice": 0,
            "stopPrice": float(sl_px),
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
            "orderTag": "S1SLM",
        }
        r_sl = self._check_resp(self.fyers.place_order(data=sl_req), f"place_order_sl({fyers_sym})")
        return r_en, r_sl


def build_fyers_client(force_fresh_login: bool = False) -> SafeFyersClient:
    if fyersModel is None:
        raise RuntimeError("fyers-apiv3 is not installed. Run: pip install fyers-apiv3")

    raw_app_id = get_env_first("FYERS_APP_ID", "FYERS_CLIENT_ID", "CLIENT_ID")
    access_token = get_env_first("FYERS_ACCESS_TOKEN", "FYERS_TOKEN", "ACCESS_TOKEN")
    today_str = now_ist().strftime("%Y-%m-%d")

    if not raw_app_id:
        raise FyersAuthError("FYERS_APP_ID / FYERS_CLIENT_ID secret is missing.")

    full_client_id, _, _ = _normalize_client_id(raw_app_id)

    # Priority 1: Explicit static FYERS_ACCESS_TOKEN if provided
    if access_token and not force_fresh_login:
        if ":" in access_token:
            access_token = access_token.split(":", 1)[1].strip()
        raw = fyersModel.FyersModel(client_id=full_client_id, token=access_token, is_async=False, log_path="")
        return SafeFyersClient(raw)

    # Priority 2: Cached same-day auto-generated token
    if not force_fresh_login:
        cached_tok = _load_cached_daily_token(today_str, full_client_id)
        if cached_tok:
            log(f"[AUTH] Reusing cached same-day FYERS token for {full_client_id}.")
            raw = fyersModel.FyersModel(client_id=full_client_id, token=cached_tok, is_async=False, log_path="")
            return SafeFyersClient(raw)

    # Priority 3: Built-in FYERS v3 TOTP Auto-Login
    fy_id = get_env_first("FYERS_ID", "FYERS_USER_ID")
    totp_key = get_env_first("FYERS_TOTP_KEY", "TOTP_KEY")
    pin = get_env_first("FYERS_PIN", "PIN")
    secret_key = get_env_first("FYERS_SECRET_KEY", "SECRET_KEY")

    if fy_id and totp_key and pin and secret_key:
        full_client_id, fresh_token = fyers_totp_auto_login(fy_id, totp_key, pin, raw_app_id, secret_key)
        _save_cached_daily_token(today_str, full_client_id, fresh_token)
        raw = fyersModel.FyersModel(client_id=full_client_id, token=fresh_token, is_async=False, log_path="")
        return SafeFyersClient(raw)

    raise FyersAuthError(
        "Missing FYERS credentials: provide either FYERS_ACCESS_TOKEN OR all 5 TOTP secrets "
        "(FYERS_APP_ID, FYERS_SECRET_KEY, FYERS_ID, FYERS_PIN, FYERS_TOTP_KEY)."
    )


# ---------------------------------------------------------------------------
# STAGE 1: MACRO REGIME GATE (t-1 EOD NIFTY 50)
# ---------------------------------------------------------------------------
def evaluate_nifty_macro(client: SafeFyersClient, today_str: str) -> Dict[str, Any]:
    end_dt = datetime.strptime(today_str, "%Y-%m-%d") - timedelta(days=1)
    start_dt = end_dt - timedelta(days=130)
    resp = client.history(
        {
            "symbol": NIFTY_SYMBOL,
            "resolution": "D",
            "date_format": "1",
            "range_from": start_dt.strftime("%Y-%m-%d"),
            "range_to": end_dt.strftime("%Y-%m-%d"),
            "cont_flag": "1",
        }
    )
    candles = resp.get("candles") or []
    daily = []
    for row in candles:
        dt_str = datetime.fromtimestamp(row[0], tz=IST).strftime("%Y-%m-%d")
        if dt_str < today_str:
            daily.append((dt_str, float(row[4])))
    daily.sort(key=lambda x: x[0])
    if len(daily) < 50:
        raise RuntimeError(f"Insufficient Nifty daily candles ({len(daily)} < 50).")

    closes = [x[1] for x in daily]
    as_of = daily[-1][0]
    pc = closes[-1]
    sma20 = float(np.mean(closes[-20:]))
    sma50 = float(np.mean(closes[-50:]))
    er10 = abs(closes[-1] - closes[-11]) / (float(np.abs(np.diff(closes[-11:])).sum()) + 1e-9)
    bear = sma20 < sma50
    nf_5dn = pc < closes[-5]

    if not bear:
        regime = "BULL" if pc > sma20 else "CHOP"
        allow = False
        reason = f"Nifty 20DMA ({sma20:.1f}) >= 50DMA ({sma50:.1f}) -> {regime}"
    elif er10 < 0.20:
        regime = "BEAR_WHIPSAW"
        allow = False
        reason = f"ER10 ({er10:.3f}) < 0.20 -> Whipsaw/Chop Blocked"
    else:
        regime = "BEAR_ACTIVE"
        allow = True
        reason = f"20DMA ({sma20:.1f}) < 50DMA ({sma50:.1f}) & ER10 ({er10:.3f}) >= 0.20"

    return {
        "as_of_date": as_of,
        "pc": round(pc, 2),
        "sma20": round(sma20, 2),
        "sma50": round(sma50, 2),
        "er10": round(er10, 4),
        "bear": bear,
        "nf_5dn": nf_5dn,
        "regime": regime,
        "allow_trade": allow,
        "reason": reason,
    }


# ---------------------------------------------------------------------------
# STAGE 1B: PRE-MARKET BASELINE CACHE (1 CALL PER STOCK ON BEAR DAYS ONLY)
# ---------------------------------------------------------------------------
def _compute_stock_baseline_from_5m(candles: List[List[float]], today_str: str) -> Optional[Dict[str, Any]]:
    by_day: Dict[str, List[Tuple[str, float, float, float, float, float]]] = {}
    for row in candles:
        dt = datetime.fromtimestamp(row[0], tz=IST)
        d_s = dt.strftime("%Y-%m-%d")
        if d_s >= today_str:
            continue
        t_s = dt.strftime("%H:%M")
        by_day.setdefault(d_s, []).append((t_s, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))

    days = sorted(by_day.keys())
    if len(days) < 15:
        return None

    daily_bars = []
    v5_hist = []
    prev_c = None
    for d in days:
        bars = sorted(by_day[d], key=lambda x: x[0])
        hi = max(b[2] for b in bars)
        lo = min(b[3] for b in bars)
        cl = bars[-1][4]
        tr = (hi - lo) if prev_c is None else max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
        daily_bars.append({"d": d, "c": cl, "tr": tr})
        prev_c = cl
        if bars[0][0] == "09:15" and bars[0][5] > 0:
            v5_hist.append(bars[0][5])

    if len(daily_bars) < 15 or len(v5_hist) < 5:
        return None

    pc = daily_bars[-1]["c"]
    atr14 = float(np.mean([x["tr"] for x in daily_bars[-14:]]))
    v5_avg = float(np.mean(v5_hist[-14:]))
    stk_5dn = pc < daily_bars[-5]["c"]
    atr_pct = (atr14 / pc * 100.0) if pc > 0 else 0.0
    return {
        "as_of": daily_bars[-1]["d"],
        "pc": round(pc, 2),
        "atr14": round(atr14, 4),
        "atr_pct": round(atr_pct, 3),
        "v5_avg": round(v5_avg, 2),
        "stk_5dn": bool(stk_5dn),
    }


def load_or_build_premarket_cache(
    client: SafeFyersClient,
    universe: Dict[str, str],
    expected_as_of: str,
    today_str: str,
    force_refresh: bool = False,
) -> Dict[str, Dict[str, Any]]:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if not force_refresh and CACHE_FILE.exists():
        try:
            cached = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            min_ok = max(1, int(len(universe) * 0.70))
            if cached.get("as_of_date") == expected_as_of and len(cached.get("stocks", {})) >= min_ok:
                log(f"[CACHE HIT] Loaded {len(cached['stocks'])} stocks baseline for {expected_as_of} (0 API calls!)")
                return cached["stocks"]
        except Exception as exc:
            log(f"[CACHE WARN] Could not load cache: {exc}")

    log(f"[PREP START] Building baseline for {len(universe)} stocks (paced <= {DATA_API_MAX_PER_MIN}/min)...")
    end_dt = datetime.strptime(today_str, "%Y-%m-%d") - timedelta(days=1)
    start_dt = end_dt - timedelta(days=34)
    stocks_data: Dict[str, Dict[str, Any]] = {}
    failed: List[str] = []

    for idx, (sym, sec) in enumerate(universe.items(), 1):
        resolved_sym = sym
        f_sym = to_fyers_sym(sym)
        try:
            resp = client.history(
                {
                    "symbol": f_sym,
                    "resolution": "5",
                    "date_format": "1",
                    "range_from": start_dt.strftime("%Y-%m-%d"),
                    "range_to": end_dt.strftime("%Y-%m-%d"),
                    "cont_flag": "1",
                },
                bulk_pace=True,
            )
            candles = resp.get("candles") or []
            if not candles and sym in SYMBOL_ALIASES:
                alt = SYMBOL_ALIASES[sym]
                f_sym = to_fyers_sym(alt)
                resolved_sym = alt
                resp = client.history(
                    {
                        "symbol": f_sym,
                        "resolution": "5",
                        "date_format": "1",
                        "range_from": start_dt.strftime("%Y-%m-%d"),
                        "range_to": end_dt.strftime("%Y-%m-%d"),
                        "cont_flag": "1",
                    },
                    bulk_pace=True,
                )
                candles = resp.get("candles") or []
            base = _compute_stock_baseline_from_5m(candles, today_str)
            if base:
                base["sec"] = sec
                base["fyers_sym"] = f_sym
                base["sym"] = resolved_sym
                stocks_data[sym] = base
            else:
                failed.append(sym)
        except (FyersRateLimitError, FyersAuthError):
            raise
        except Exception as exc:
            log(f"[PREP WARN] {sym} failed: {exc}")
            failed.append(sym)

        if idx % 25 == 0 or idx == len(universe):
            log(f"[PREP] {idx}/{len(universe)} processed | ok={len(stocks_data)} | fail={len(failed)}")

    payload = {
        "as_of_date": expected_as_of,
        "built_at_ist": now_ist().isoformat(),
        "stocks": stocks_data,
        "failed": failed,
    }
    CACHE_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    log(f"[PREP DONE] Saved {len(stocks_data)} stocks to {CACHE_FILE} (API calls so far: {client.call_count})")
    return stocks_data


# ---------------------------------------------------------------------------
# STAGE 2: EXACT 09:20:03 IST SCAN (3 BATCH QUOTES + SHORTLIST HISTORY VERIFY)
# ---------------------------------------------------------------------------
def fetch_today_5m_candle(client: SafeFyersClient, fyers_sym: str, today_str: str, target_hhmm: str) -> Optional[Dict[str, float]]:
    resp = client.history(
        {
            "symbol": fyers_sym,
            "resolution": "5",
            "date_format": "1",
            "range_from": today_str,
            "range_to": today_str,
            "cont_flag": "1",
        },
        bulk_pace=False,
    )
    for row in resp.get("candles") or []:
        dt = datetime.fromtimestamp(row[0], tz=IST)
        if dt.strftime("%Y-%m-%d") == today_str and dt.strftime("%H:%M") == target_hhmm:
            return {
                "o": float(row[1]),
                "h": float(row[2]),
                "l": float(row[3]),
                "c": float(row[4]),
                "v": float(row[5]),
            }
    return None


def run_0920_scan(
    client: SafeFyersClient,
    macro: Dict[str, Any],
    baselines: Dict[str, Dict[str, Any]],
    today_str: str,
) -> Tuple[Optional[str], List[Dict[str, Any]], Dict[str, Any]]:
    # Step A: Nifty 09:15 candle check (1 API call)
    nf_bar = fetch_today_5m_candle(client, NIFTY_SYMBOL, today_str, "09:15")
    if not nf_bar:
        return "Nifty 09:15 candle not available yet (market holiday or API delay).", [], {}

    pc_nf = macro["pc"]
    gap_pct = (nf_bar["o"] - pc_nf) / pc_nf * 100.0
    chg920 = (nf_bar["c"] - pc_nf) / pc_nf * 100.0
    gap_whip = (gap_pct > 0.70 and nf_bar["c"] < nf_bar["o"]) or (gap_pct < -0.70 and nf_bar["c"] > nf_bar["o"])

    scan_meta = {
        "nf_gap_pct": round(gap_pct, 3),
        "nf_chg920": round(chg920, 3),
        "nf_gap_whip": gap_whip,
    }
    if gap_whip:
        return f"GAP-REVERSAL WHIPSAW BLOCK (Gap {gap_pct:+.2f}%, 09:15 reversed).", [], scan_meta
    if chg920 >= 0.20:
        return f"NIFTY STRENGTH BLOCK (09:20 chg {chg920:+.2f}% >= +0.20%).", [], scan_meta

    # Step B: Full universe 3-call Batch Quotes (~1 second) for Sector Consensus + Pre-Filter
    f_syms = [b["fyers_sym"] for b in baselines.values()]
    quotes = client.quotes(f_syms)

    sec_red: Dict[str, List[int]] = {}
    shortlist_keys: List[str] = []

    for sym, b in baselines.items():
        q = quotes.get(b["fyers_sym"])
        if not q:
            continue
        lp = float(q.get("lp") or 0.0)
        op = float(q.get("open_price") or 0.0)
        if lp <= 0 or op <= 0:
            continue
        rec = sec_red.setdefault(b["sec"], [0, 0])
        rec[0] += int(lp < b["pc"] and lp < op)
        rec[1] += 1

    for sym, b in baselines.items():
        if b["pc"] <= 100.0 or b["atr_pct"] < 2.2 or b["v5_avg"] <= 0:
            continue
        if not (macro["nf_5dn"] or b["stk_5dn"]):
            continue
        rc, tc = sec_red.get(b["sec"], [0, 0])
        if tc < 3 or (rc / tc) < 0.60:
            continue
        q = quotes.get(b["fyers_sym"])
        if not q:
            continue
        lp = float(q.get("lp") or 0.0)
        op = float(q.get("open_price") or 0.0)
        vol = float(q.get("volume") or 0.0)
        if lp <= op * 1.002 and (vol / b["v5_avg"]) >= 1.50:
            shortlist_keys.append(sym)

    log(f"[09:20 SCAN] Quotes ok={len(quotes)}/{len(f_syms)} | Pre-filtered shortlist={len(shortlist_keys)} stocks")

    # Step C: Exact 09:15 5-min Candle Confirmation (ONLY on shortlisted stocks!)
    verified: List[Dict[str, Any]] = []
    for sym in shortlist_keys:
        b = baselines[sym]
        bar = fetch_today_5m_candle(client, b["fyers_sym"], today_str, "09:15")
        if not bar:
            continue
        op0, hi0, lo0, cl0, v0 = bar["o"], bar["h"], bar["l"], bar["c"], bar["v"]
        rng0 = hi0 - lo0
        if rng0 <= 0 or cl0 >= op0:
            continue
        body_ratio = (op0 - cl0) / rng0
        if body_ratio < 0.45:
            continue
        rvol5 = v0 / b["v5_avg"]
        if rvol5 < 2.0:
            continue
        trig = tick_round(lo0, "down")
        sl = tick_round(hi0, "up")
        if sl <= trig:
            continue
        sl_pct = (sl - trig) / trig * 100.0
        if not (0.40 <= sl_pct <= 3.50):
            continue
        drop_atr = (b["pc"] - lo0) / b["atr14"]
        if drop_atr < 0.40:
            continue
        rc, tc = sec_red.get(b["sec"], [0, 1])
        verified.append(
            {
                "sym": b["sym"],
                "fyers_sym": b["fyers_sym"],
                "sec": b["sec"],
                "hi0": hi0,
                "lo0": lo0,
                "trig": trig,
                "sl": sl,
                "sl_pct": round(sl_pct, 2),
                "rvol": round(rvol5, 2),
                "body_pct": round(body_ratio * 100.0, 1),
                "drop_atr": round(drop_atr, 2),
                "sec_ratio": round(rc / tc * 100.0, 1),
                "both_5dn": bool(macro["nf_5dn"] and b["stk_5dn"]),
                "status": "WATCHING",
            }
        )

    eq = load_equity_state()
    scale, throttled, dd_pct = compute_sizing_scale(eq)
    avail_cap = float(eq["current_capital"])
    used_m = 0.0
    sc_cnt: Dict[str, int] = {}
    selected: List[Dict[str, Any]] = []

    for it in sorted(verified, key=lambda x: -x["rvol"]):
        if len(selected) >= MAX_DAILY_SLOTS:
            break
        if sc_cnt.get(it["sec"], 0) >= MAX_PER_SECTOR:
            continue
        base_r = 700.0 if it["both_5dn"] else 400.0
        risk_rs = base_r * RISK_MULT * scale
        rps = it["sl"] - it["trig"]
        ideal_qty = int(risk_rs / rps) if rps > 0 else 0
        if ideal_qty < 1:
            continue
        max_qty = int(((avail_cap - used_m) * MIS_LEVERAGE) / it["trig"])
        if max_qty < 1:
            continue
        qty = min(ideal_qty, max_qty)
        margin_req = (it["trig"] * qty) / MIS_LEVERAGE
        used_m += margin_req
        sc_cnt[it["sec"]] = sc_cnt.get(it["sec"], 0) + 1
        it["qty"] = qty
        it["capped"] = qty < ideal_qty
        it["risk_rs"] = round(qty * rps, 1)
        it["margin_req"] = round(margin_req, 1)
        selected.append(it)

    scan_meta.update(
        {
            "equity": round(avail_cap, 2),
            "scale": round(scale, 3),
            "throttled": throttled,
            "dd_pct": round(dd_pct, 2),
            "shortlisted": len(shortlist_keys),
            "verified": len(verified),
            "api_calls": client.call_count,
        }
    )
    return None, selected, scan_meta


# ---------------------------------------------------------------------------
# STAGE 3: LIVE MONITOR (EXACT 09:20-09:25 SL-CANCEL + 09:25-10:30 TRIGGER)
# ---------------------------------------------------------------------------
def check_0920_sl_breach_live(sig: Dict[str, Any], lp: float, day_high: float) -> bool:
    sl = float(sig["sl"])
    hi0 = float(sig["hi0"])
    if lp >= sl:
        return True
    if day_high > (hi0 + 1e-6) and day_high >= sl:
        return True
    return False


def verify_0920_candle_exact(client: SafeFyersClient, signals: List[Dict[str, Any]], today_str: str) -> None:
    for s in signals:
        if s["status"] != "WATCHING":
            continue
        bar_920 = fetch_today_5m_candle(client, s["fyers_sym"], today_str, "09:20")
        if bar_920 and bar_920["h"] >= float(s["sl"]):
            s["status"] = "CANCELLED_SL_0920"
            log(f"[CANCELLED EXACT 09:20] {s['sym']} 09:20 High {bar_920['h']} >= SL {s['sl']}")
            send_telegram(
                f"🚫 <b>SETUP CANCELLED (09:20 Candle High >= SL)</b>\n"
                f"Stock: <b>{s['sym']}</b> ({s['sec']})\n"
                f"09:20 High: <code>{bar_920['h']}</code> | SL: <code>{s['sl']}</code>\n"
                f"Exact backtest guard triggered. Skip trade."
            )


def monitor_signals(client: SafeFyersClient, signals: List[Dict[str, Any]], today_str: str) -> None:
    if not signals:
        return
    f_syms = [s["fyers_sym"] for s in signals]
    checked_0920_exact = False
    log(f"[MONITOR] Tracking {len(signals)} signal(s) until 10:30 IST (single batch quote / 10s)...")

    while True:
        now = now_ist()
        hhmm = now.strftime("%H:%M")
        hhmmss = now.strftime("%H:%M:%S")

        if (not checked_0920_exact) and hhmmss >= "09:25:03":
            verify_0920_candle_exact(client, signals, today_str)
            checked_0920_exact = True

        active = [s for s in signals if s["status"] == "WATCHING"]
        if not active:
            log("[MONITOR] All signals resolved (TRIGGERED or CANCELLED). Exiting monitor.")
            break
        if hhmm >= "10:30":
            for s in active:
                s["status"] = "EXPIRED_1030"
            send_telegram(
                f"<b>⏰ 10:30 IST — Entry Window Closed</b>\n"
                + "\n".join(f"• {s['sym']}: <code>{s['status']}</code>" for s in signals)
            )
            break

        try:
            qmap = client.quotes(f_syms)
        except FyersRateLimitError as exc:
            send_telegram(f"⚠️ <b>FYERS Rate Limit Guard</b>\n{exc}")
            break
        except Exception as exc:
            log(f"[MONITOR WARN] quotes error: {exc}")
            time.sleep(10)
            continue

        for s in active:
            q = qmap.get(s["fyers_sym"])
            if not q:
                continue
            lp = float(q.get("lp") or 0.0)
            day_hi = float(q.get("high_price") or lp)
            if lp <= 0:
                continue

            if hhmm < "09:25":
                if check_0920_sl_breach_live(s, lp, day_hi):
                    s["status"] = "CANCELLED_SL_0920"
                    log(f"[CANCELLED] {s['sym']} touched SL {s['sl']} before 09:25 (LTP={lp}, DayHigh={day_hi})")
                    send_telegram(
                        f"🚫 <b>SETUP CANCELLED (09:20-09:25 SL Touch)</b>\n"
                        f"Stock: <b>{s['sym']}</b> ({s['sec']})\n"
                        f"SL {s['sl']} breached before 09:25 (LTP: {lp}). Skip trade."
                    )
            else:
                if lp <= s["trig"]:
                    mode_tag = "PAPER (DRY_RUN)" if (DRY_RUN or not ENABLE_LIVE_ORDERS) else "LIVE ORDER"
                    s["status"] = "TRIGGERED"
                    s["fill_px"] = lp
                    s["fill_time"] = hhmmss
                    order_note = "Paper mode only — no broker order placed."
                    if (not DRY_RUN) and ENABLE_LIVE_ORDERS:
                        try:
                            r_en, r_sl = client.place_mis_short_and_sl(s["fyers_sym"], s["qty"], s["sl"])
                            order_note = f"Entry ID: {r_en.get('id')} | SL-M ID: {r_sl.get('id')}"
                        except Exception as exc:
                            order_note = f"❌ ORDER FAILED: {exc}"
                    log(f"[TRIGGERED] {s['sym']} SHORT @ {lp} (Trig {s['trig']}) | Qty {s['qty']} | SL {s['sl']}")
                    send_telegram(
                        f"🔴 <b>SHORT TRIGGERED [{mode_tag}]</b>\n"
                        f"Stock: <b>{s['sym']}</b> ({s['sec']})\n"
                        f"Trigger: <code>{s['trig']}</code> | LTP: <code>{lp}</code>\n"
                        f"SL-M: <code>{s['sl']}</code> ({s['sl_pct']}%)\n"
                        f"Qty: <b>{s['qty']}</b> | Risk: ₹{s['risk_rs']:.0f}\n"
                        f"Exit Rule: Hold till SL or <b>15:00 IST</b>\n"
                        f"{order_note}"
                    )

        STATE_DIR.mkdir(parents=True, exist_ok=True)
        SIGNALS_FILE.write_text(json.dumps({"date": today_str, "signals": signals}, indent=2), encoding="utf-8")
        time.sleep(10)


def sleep_until_ist(target_hhmmss: str) -> None:
    while True:
        now = now_ist()
        t = datetime.strptime(target_hhmmss, "%H:%M:%S").replace(
            year=now.year, month=now.month, day=now.day, tzinfo=IST
        )
        rem = (t - now).total_seconds()
        if rem <= 0:
            break
        log(f"[WAIT] Waiting {rem:.0f}s until {target_hhmmss} IST...")
        time.sleep(min(rem, 30.0))


# ---------------------------------------------------------------------------
# MAIN ENTRYPOINT
# ---------------------------------------------------------------------------
def _get_client_with_macro(today_str: str) -> Tuple[SafeFyersClient, Dict[str, Any]]:
    """Builds FYERS client; if cached token fails auth, automatically retries with fresh TOTP login."""
    client = build_fyers_client(force_fresh_login=False)
    try:
        macro = evaluate_nifty_macro(client, today_str)
        return client, macro
    except FyersAuthError:
        log("[AUTH] Cached/static token rejected — retrying with fresh TOTP auto-login...")
        client = build_fyers_client(force_fresh_login=True)
        macro = evaluate_nifty_macro(client, today_str)
        return client, macro


def run_eod_prep() -> None:
    try:
        tomorrow_str = (now_ist() + timedelta(days=1)).strftime("%Y-%m-%d")
        client, macro = _get_client_with_macro(tomorrow_str)
        universe = load_universe()
        log(f"[EOD CHECK] Regime for next session: {macro['regime']} | {macro['reason']}")
        if not macro["allow_trade"]:
            log("[EOD CHECK] Next session is BULL/CHOP — skipping 123-stock cache build (0 stock API calls).")
            return
        load_or_build_premarket_cache(client, universe, macro["as_of_date"], tomorrow_str, force_refresh=True)
        send_telegram(
            f"✅ <b>S1 EOD Cache Ready</b>\n"
            f"As-of: <code>{macro['as_of_date']}</code> | Regime: <b>{macro['regime']}</b>\n"
            f"ER10: <code>{macro['er10']}</code> | Tomorrow 09:20 scan needs ~10 API calls only."
        )
    except FyersAuthError as exc:
        log(f"[AUTH ERROR] {exc}")
        send_telegram(f"🔑 <b>FYERS TOTP Auto-Login Failed (EOD Prep)</b>\n<code>{exc}</code>")
        sys.exit(1)
    except FyersRateLimitError as exc:
        log(f"[RATE LIMIT ABORT] {exc}")
        send_telegram(f"🛑 <b>FYERS -429 Rate Limit Guard Aborted (EOD)</b>\n<code>{exc}</code>")
        sys.exit(1)


def run_live_morning(skip_wait: bool = False, force_rerun: bool = False) -> None:
    now = now_ist()
    today_str = now.strftime("%Y-%m-%d")
    mode_lbl = "PAPER (DRY_RUN=1)" if (DRY_RUN or not ENABLE_LIVE_ORDERS) else "LIVE EXECUTION"
    log(f"=== S1_C1_WHIPSAW_ER20 v3 | {today_str} | {mode_lbl} | RiskMult={RISK_MULT}x ===")

    if (not force_rerun) and already_ran_today(today_str):
        log(f"[SKIP] Already ran live scan for {today_str}. Use --force-rerun to override.")
        return

    if (not skip_wait) and now.strftime("%H:%M") >= "10:30":
        log("[SKIP] Current time >= 10:30 IST — morning entry window already closed.")
        return

    try:
        # Stage 1: Auth (TOTP auto-login) + Macro Gate (1 API call)
        client, macro = _get_client_with_macro(today_str)
        universe = load_universe()
        log(f"[MACRO] {macro['regime']} | {macro['reason']} | as_of={macro['as_of_date']}")

        if not macro["allow_trade"]:
            mark_ran_today(today_str, macro["regime"])
            send_telegram(
                f"🟡 <b>S1 NO TRADE TODAY ({today_str})</b>\n"
                f"Regime: <b>{macro['regime']}</b>\n"
                f"Reason: {macro['reason']}\n"
                f"Mode: {mode_lbl} | API calls used: {client.call_count}"
            )
            return

        # Stage 1B: Pre-market baseline cache
        baselines = load_or_build_premarket_cache(client, universe, macro["as_of_date"], today_str)

        if not skip_wait:
            sleep_until_ist("09:20:03")

        # Stage 2: Exact 09:20 Scan
        block_reason, signals, meta = run_0920_scan(client, macro, baselines, today_str)
        if block_reason:
            mark_ran_today(today_str, "BLOCKED_0920")
            log(f"[09:20 BLOCKED] {block_reason}")
            send_telegram(
                f"🟠 <b>S1 BLOCKED AT 09:20 ({today_str})</b>\n"
                f"{block_reason}\n"
                f"Nifty Gap: <code>{meta.get('nf_gap_pct', 0):+.2f}%</code> | "
                f"09:20 Chg: <code>{meta.get('nf_chg920', 0):+.2f}%</code>"
            )
            return

        if not signals:
            mark_ran_today(today_str, "ZERO_SIGNALS")
            log("[09:20 SCAN] 0 stocks passed all S1_C1_WHIPSAW_ER20 filters.")
            send_telegram(
                f"⚪ <b>S1 BEAR ACTIVE — 0 SIGNALS ({today_str})</b>\n"
                f"Nifty 09:20: <code>{meta['nf_chg920']:+.2f}%</code> | "
                f"Shortlist: {meta['shortlisted']} -> Verified: 0\n"
                f"API calls: {meta['api_calls']}"
            )
            return

        mark_ran_today(today_str, f"SIGNALS_{len(signals)}")

        throt_tag = " [⚠️ DD-THROTTLE 0.60x]" if meta["throttled"] else ""
        lines = [
            f"🎯 <b>S1_C1_WHIPSAW_ER20 SIGNALS ({today_str})</b>",
            f"Mode: <b>{mode_lbl}</b>{throt_tag}",
            f"Capital: ₹{meta['equity']:,.0f} | Scale: {meta['scale']:.2f}x | Nifty 09:20: {meta['nf_chg920']:+.2f}%",
            "────────────────────",
        ]
        for i, s in enumerate(signals, 1):
            cap_note = " (MIS-Cap)" if s["capped"] else ""
            tier = "STRONG" if s["both_5dn"] else "NORMAL"
            lines.append(
                f"<b>{i}. {s['sym']}</b> [{s['sec']} | {tier}]\n"
                f"   Short Below: <code>{s['trig']}</code> | SL: <code>{s['sl']}</code> ({s['sl_pct']}%)\n"
                f"   Qty: <b>{s['qty']}</b>{cap_note} | Risk: ₹{s['risk_rs']:.0f} | RVOL: {s['rvol']}x | SecRed: {s['sec_ratio']}%"
            )
        lines.append("────────────────────")
        lines.append("⏱️ 09:20-09:25 SL touch = Cancel | 09:25-10:30 = Entry | 15:00 = Exit")
        send_telegram("\n".join(lines))

        # Stage 3: Live Monitor until 10:30 IST
        monitor_signals(client, signals, today_str)

    except FyersAuthError as exc:
        log(f"[AUTH ERROR] {exc}")
        send_telegram(f"🔑 <b>FYERS TOTP Auto-Login Failed</b>\nCheck FYERS secrets / PIN / TOTP key.\n<code>{exc}</code>")
        sys.exit(1)
    except FyersRateLimitError as exc:
        log(f"[RATE LIMIT ABORT] {exc}")
        send_telegram(f"🛑 <b>FYERS -429 Rate Limit Guard Aborted</b>\nStopped safely to prevent daily block.\n<code>{exc}</code>")
        sys.exit(1)


# ---------------------------------------------------------------------------
# OFFLINE SELF-TEST (MOCK FYERS API + MOCK TOTP AUTO-LOGIN — ZERO REAL CALLS)
# ---------------------------------------------------------------------------
def run_selftest() -> None:
    import tempfile

    log("=== RUNNING OFFLINE MOCK SELF-TEST (v3) ===")

    # Test 0: RFC 6238 TOTP vector verification ("12345678901234567890" -> GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ)
    b32_rfc = base64.b32encode(b"12345678901234567890").decode("utf-8")
    assert generate_totp(b32_rfc, for_time=59, digits=6) == "287082"
    assert generate_totp(b32_rfc, for_time=1111111109, digits=6) == "081804"

    # Mock 5-step FYERS TOTP auto-login with redirect_uri retry
    class MockResp:
        def __init__(self, payload: Dict[str, Any]):
            self._p = payload
        def json(self) -> Dict[str, Any]:
            return self._p

    class MockSession:
        def __init__(self):
            self.headers: Dict[str, str] = {}
        def post(self, url: str, json: Dict[str, Any] = None, headers: Dict[str, str] = None, timeout: int = 20):
            if "send_login_otp_v2" in url:
                return MockResp({"s": "ok", "request_key": "rk_1"})
            if "verify_otp" in url:
                assert len(json["otp"]) == 6
                return MockResp({"s": "ok", "request_key": "rk_2"})
            if "verify_pin_v2" in url:
                return MockResp({"s": "ok", "data": {"access_token": "trade_tok_xyz"}})
            if "/api/v3/token" in url:
                if json["redirect_uri"] == "https://127.0.0.1/":
                    return MockResp({"s": "ok", "Url": "https://127.0.0.1/?s=ok&auth_code=AUTH_CODE_999"})
                return MockResp({"s": "error", "code": -400, "message": "redirect_uri mismatch"})
            if "validate-authcode" in url:
                assert json["code"] == "AUTH_CODE_999"
                return MockResp({"s": "ok", "access_token": "FINAL_FYERS_JWT_TOKEN"})
            raise AssertionError(f"Unexpected URL: {url}")

    cid, tok = fyers_totp_auto_login("XY12345", b32_rfc, "1234", "APP12345-100", "SECKEY", session=MockSession())
    assert cid == "APP12345-100" and tok == "FINAL_FYERS_JWT_TOKEN"
    log("[PASS 1/6] RFC 6238 TOTP + 5-step FYERS v3 Auto-Login + redirect_uri retry verified.")

    class MockFyers:
        def __init__(self, bear_mode: bool = True):
            self.bear_mode = bear_mode

        def history(self, data: Dict[str, Any]) -> Dict[str, Any]:
            sym = data["symbol"]
            res = data["resolution"]
            d_from = datetime.strptime(data["range_from"], "%Y-%m-%d").replace(tzinfo=IST)
            d_to = datetime.strptime(data["range_to"], "%Y-%m-%d").replace(tzinfo=IST)
            candles = []
            if sym == NIFTY_SYMBOL and res == "D":
                px = 25000.0
                cur = d_from
                idx = 0
                while cur <= d_to:
                    if cur.weekday() < 5:
                        drift = -0.0025 if (self.bear_mode and idx > 45) else 0.0015
                        px = px * (1.0 + drift)
                        ts = int(cur.replace(hour=9, minute=15).timestamp())
                        candles.append([ts, px, px * 1.003, px * 0.997, px, 0])
                        idx += 1
                    cur += timedelta(days=1)
                return {"s": "ok", "candles": candles}

            if sym == NIFTY_SYMBOL and res == "5":
                ts = int(d_to.replace(hour=9, minute=15).timestamp())
                return {"s": "ok", "candles": [[ts, 22400.0, 22410.0, 22320.0, 22340.0, 0]]}

            if res == "5" and data["range_from"] == data["range_to"]:
                ts915 = int(d_to.replace(hour=9, minute=15).timestamp())
                ts920 = int(d_to.replace(hour=9, minute=20).timestamp())
                hi920 = 989.0 if "INFY" in sym else 982.0
                return {
                    "s": "ok",
                    "candles": [
                        [ts915, 986.0, 988.0, 972.0, 974.0, 420000],
                        [ts920, 975.0, hi920, 973.0, 976.0, 150000],
                    ],
                }

            px = 1040.0
            cur = d_from
            while cur <= d_to:
                if cur.weekday() < 5:
                    px = px * 0.998
                    for m in (0, 5, 10):
                        ts = int((cur.replace(hour=9, minute=15) + timedelta(minutes=m)).timestamp())
                        hi = px * 1.016
                        lo = px * 0.984
                        vol = 120000 if m == 0 else 50000
                        candles.append([ts, px, hi, lo, px, vol])
                cur += timedelta(days=1)
            return {"s": "ok", "candles": candles}

        def quotes(self, data: Dict[str, Any]) -> Dict[str, Any]:
            syms = data["symbols"].split(",")
            return {
                "s": "ok",
                "d": [
                    {
                        "n": s,
                        "s": "ok",
                        "v": {"lp": 974.0, "open_price": 986.0, "high_price": 988.0, "low_price": 972.0, "volume": 420000},
                    }
                    for s in syms
                ],
            }

    global STATE_DIR, CACHE_FILE, EQUITY_FILE, SIGNALS_FILE, LAST_RUN_FILE, TOKEN_CACHE_FILE
    orig_state = STATE_DIR
    with tempfile.TemporaryDirectory() as td:
        STATE_DIR = Path(td)
        CACHE_FILE = STATE_DIR / "premarket_cache.json"
        EQUITY_FILE = STATE_DIR / "equity_state.json"
        SIGNALS_FILE = STATE_DIR / "today_signals.json"
        LAST_RUN_FILE = STATE_DIR / "last_run.json"
        TOKEN_CACHE_FILE = STATE_DIR / "fyers_token_cache.json"

        # 2. BULL gate
        c_bull = SafeFyersClient(MockFyers(bear_mode=False), max_per_min=1000, min_gap_sec=0.0)
        m_bull = evaluate_nifty_macro(c_bull, "2026-12-22")
        assert not m_bull["allow_trade"] and c_bull.call_count == 1
        log(f"[PASS 2/6] BULL gate blocked with 1 API call ({m_bull['regime']}).")

        # 3. BEAR cache build + cache hit
        c_bear = SafeFyersClient(MockFyers(bear_mode=True), max_per_min=1000, min_gap_sec=0.0)
        m_bear = evaluate_nifty_macro(c_bear, "2026-12-22")
        assert m_bear["allow_trade"]
        mini_univ = {k: SECTOR_MAP[k] for k in ["TCS", "INFY", "WIPRO", "HCLTECH", "HDFCBANK", "ICICIBANK", "SBIN"]}
        orig_hist = c_bear.history
        c_bear.history = lambda payload, bulk_pace=False: orig_hist(payload, bulk_pace=False)
        bases = load_or_build_premarket_cache(c_bear, mini_univ, m_bear["as_of_date"], "2026-12-22")
        calls_before = c_bear.call_count
        bases2 = load_or_build_premarket_cache(c_bear, mini_univ, m_bear["as_of_date"], "2026-12-22")
        assert len(bases) == len(mini_univ) and c_bear.call_count == calls_before
        log("[PASS 3/6] Cache build + Cache hit (0 API calls) verified.")

        # 4. 09:20 scan + sizing
        m_bear["pc"] = 22450.0
        blk, sigs, meta = run_0920_scan(c_bear, m_bear, bases2, "2026-12-22")
        assert blk is None and len(sigs) == 2
        log(f"[PASS 4/6] 09:20 Scan produced {len(sigs)} signals: {[(s['sym'], s['trig'], s['sl'], s['qty']) for s in sigs]}")

        # 5. Exact 09:20-09:25 SL-Cancel guard
        s_tcs = sigs[0]
        assert not check_0920_sl_breach_live(s_tcs, lp=975.0, day_high=988.0)
        assert check_0920_sl_breach_live(s_tcs, lp=988.0, day_high=988.0)
        assert check_0920_sl_breach_live(s_tcs, lp=980.0, day_high=988.10)
        verify_0920_candle_exact(c_bear, sigs, "2026-12-22")
        st_map = {s["sym"]: s["status"] for s in sigs}
        assert st_map["TCS"] == "WATCHING" and st_map["INFY"] == "CANCELLED_SL_0920"
        log(f"[PASS 5/6] 09:20-09:25 SL-Cancel exact guard verified: {st_map}")

        # 6. Duplicate-run guard
        assert not already_ran_today("2026-12-22")
        mark_ran_today("2026-12-22", "SIGNALS_2")
        assert already_ran_today("2026-12-22")
        log("[PASS 6/6] Duplicate-run guard verified.")

    STATE_DIR = orig_state
    log("=== ALL 6 SELF-TESTS PASSED ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="S1_C1_WHIPSAW_ER20 FYERS v3 Scanner (v3 with TOTP Auto-Login)")
    parser.add_argument("--mode", choices=["live", "eod_prep", "selftest"], default="live")
    parser.add_argument("--skip-wait", action="store_true", help="Do not wait for 09:20:03 IST")
    parser.add_argument("--force-rerun", action="store_true", help="Ignore same-day duplicate guard")
    parser.add_argument("--update-equity", type=float, default=None, help="Update current capital & peak")
    args = parser.parse_args()

    if args.update_equity is not None:
        update_equity_state(args.update_equity)
        sys.exit(0)
    if args.mode == "selftest":
        run_selftest()
    elif args.mode == "eod_prep":
        run_eod_prep()
    else:
        run_live_morning(skip_wait=args.skip_wait, force_rerun=args.force_rerun)
