#!/usr/bin/env python3
"""
ALL-WEATHER PROFIT MACHINE — Phase 1A-v2: Low-Turnover Positional & Swing Tournament
====================================================================================
Built from Phase 1A Forensic Audit:
  - Phase 1A proved short-term CNC (150-280 trades) had positive GROSS edge (+Rs 8k to +Rs 12k)
    but was structurally killed by Indian Delivery friction (0.325% + Rs 15.34 DP = Rs 6k-15k drag).
  - Phase 1A-v2 tests 8 LOW-TURNOVER institutional-style CNC models (20-80 trades over 3Y)
    that slash tax/DP drag by 70-85% while keeping 100% ZERO CONFLICT with LIVE S1 (cash on BEAR_ACTIVE).

Zero-API Fast Reuse:
  - Automatically reuses the cached 3Y Daily dataset (`bt_daily_cache/`, >=115 stocks -> 0 API calls, ~5s run).
  - Real Indian CNC Cost Model: 0.20% STT + 0.025% misc + 0.10% slippage + Rs 15.34 DP/sell.
  - Strict Walk-Forward Split: First 2 Years (IS) vs Last 1 Year (Blind OOS) + Nifty Regime Benchmark.
"""

from __future__ import annotations

import argparse
import base64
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

# ---------------------------------------------------------------------------
# CONFIG & UNIVERSE
# ---------------------------------------------------------------------------
IST = timezone(timedelta(hours=5, minutes=30))
NIFTY_SYMBOL = "NSE:NIFTY50-INDEX"

START_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")
YEARS_BACK = float(os.getenv("YEARS_BACK", "3.0") or "3.0")
DATA_API_MAX_PER_MIN = int(os.getenv("DATA_API_MAX_PER_MIN", "38") or "38")

# Real Indian Delivery (CNC) Friction Model (FYERS Rs 0 delivery brokerage)
CNC_VAR_COST_RT = 0.0020 + 0.00025 + 0.0010  # 0.325% round-trip (STT + misc + slippage)
CNC_DP_FLAT = 15.34                          # CDSL + FYERS DP + GST per sell trade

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
# UTILITIES & FYERS AUTH (FALLBACK ONLY IF CACHE MISSING)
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
    counter = int((time.time() if for_time is None else float(for_time)) // interval)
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
                time.sleep(wait)
        if self._ts:
            elapsed = time.monotonic() - self._ts[-1]
            if elapsed < 1.56:
                time.sleep(1.56 - elapsed)
        self._ts.append(time.monotonic())
        self.calls += 1

    def fetch_daily_3y(self, fyers_sym: str, start_dt: datetime, end_dt: datetime) -> List[List[Any]]:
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
                time.sleep(65.0)
                continue
            for row in (resp.get("candles") or []) if isinstance(resp, dict) else []:
                d_str = datetime.fromtimestamp(row[0], tz=IST).strftime("%Y-%m-%d")
                merged[d_str] = [d_str, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])]
            cur = chunk_end + timedelta(days=1)
        return [merged[k] for k in sorted(merged.keys())]


def build_fyers_client() -> RateLimitedFyers:
    if fyersModel is None:
        raise RuntimeError("fyers-apiv3 not installed.")
    raw_app_id = get_env_first("FYERS_APP_ID", "FYERS_CLIENT_ID")
    access_token = get_env_first("FYERS_ACCESS_TOKEN", "FYERS_TOKEN")
    cid, _, _ = _normalize_client_id(raw_app_id)
    if access_token:
        if ":" in access_token:
            access_token = access_token.split(":", 1)[1].strip()
        return RateLimitedFyers(fyersModel.FyersModel(client_id=cid, token=access_token, is_async=False, log_path=""))
    cid, tok = fyers_totp_auto_login(
        get_env_first("FYERS_ID", "FYERS_USER_ID"),
        get_env_first("FYERS_TOTP_KEY", "TOTP_KEY"),
        get_env_first("FYERS_PIN", "PIN"),
        raw_app_id,
        get_env_first("FYERS_SECRET_KEY", "SECRET_KEY"),
    )
    return RateLimitedFyers(fyersModel.FyersModel(client_id=cid, token=tok, is_async=False, log_path=""))


def load_or_fetch_daily_dataset(force_refresh: bool = False) -> Tuple[List[List[Any]], Dict[str, List[List[Any]]]]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    end_dt = now_ist() - timedelta(days=1)
    start_dt = end_dt - timedelta(days=int(YEARS_BACK * 365) + 160)

    nifty_file = CACHE_DIR / "NIFTY50.json"
    nifty_rows = json.loads(nifty_file.read_text(encoding="utf-8")) if (not force_refresh and nifty_file.exists()) else []
    stocks_data: Dict[str, List[List[Any]]] = {}
    missing_syms: List[str] = []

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

    # Smart cache reuse: if >= 115 stocks + Nifty already cached, skip API login completely (0 calls!)
    if not force_refresh and len(nifty_rows) >= 250 and len(stocks_data) >= 115:
        log(f"[FAST CACHE HIT] Nifty ({len(nifty_rows)}d) + {len(stocks_data)} stocks loaded from {CACHE_DIR}/ (0 API calls!)")
        return nifty_rows, stocks_data

    client = build_fyers_client()
    if len(nifty_rows) < 250:
        nifty_rows = client.fetch_daily_3y(NIFTY_SYMBOL, start_dt, end_dt)
        nifty_file.write_text(json.dumps(nifty_rows), encoding="utf-8")

    for idx, sym in enumerate(missing_syms, 1):
        rows = client.fetch_daily_3y(f"NSE:{sym}-EQ", start_dt, end_dt)
        if len(rows) < 100 and sym in SYMBOL_ALIASES:
            rows = client.fetch_daily_3y(f"NSE:{SYMBOL_ALIASES[sym]}-EQ", start_dt, end_dt)
        if len(rows) >= 250:
            stocks_data[sym] = rows
            (CACHE_DIR / f"{sym}.json").write_text(json.dumps(rows), encoding="utf-8")
        if idx % 20 == 0 or idx == len(missing_syms):
            log(f"[FETCH] {idx}/{len(missing_syms)} | ok={len(stocks_data)} | calls={client.calls}")

    return nifty_rows, stocks_data


# ---------------------------------------------------------------------------
# FEATURE & REGIME PRECOMPUTATION (ZERO LOOKAHEAD)
# ---------------------------------------------------------------------------
def rolling_mean(arr: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(arr), np.nan)
    if len(arr) < w:
        return out
    cs = np.cumsum(np.insert(arr, 0, 0.0))
    out[w - 1 :] = (cs[w:] - cs[:-w]) / float(w)
    return out


def prepare_market_panel(
    nifty_rows: List[List[Any]], stocks_data: Dict[str, List[List[Any]]]
) -> Tuple[List[str], Dict[str, Dict[str, Any]], Dict[str, Dict[str, Dict[str, float]]]]:
    nf_dates = [r[0] for r in nifty_rows]
    nf_c = np.array([float(r[4]) for r in nifty_rows], dtype=float)
    nf_sma20 = rolling_mean(nf_c, 20)
    nf_sma50 = rolling_mean(nf_c, 50)

    regimes: Dict[str, Dict[str, Any]] = {}
    for i, d in enumerate(nf_dates):
        if i < 65:
            continue
        er10 = abs(nf_c[i] - nf_c[i - 10]) / (float(np.abs(np.diff(nf_c[i - 10 : i + 1])).sum()) + 1e-9)
        bear = nf_sma20[i] < nf_sma50[i]
        if bear and er10 >= 0.20:
            reg = "BEAR_ACTIVE"
        elif (not bear) and nf_c[i] > nf_sma20[i]:
            reg = "BULL_TREND"
        else:
            reg = "CHOP_SIDEWAYS"
        regimes[d] = {
            "regime": reg,
            "close": float(nf_c[i]),
            "sma20": float(nf_sma20[i]),
            "sma50": float(nf_sma50[i]),
            "above_50": bool(nf_c[i] > nf_sma50[i]),
            "er10": float(er10),
            "ret20": float((nf_c[i] / nf_c[i - 20] - 1.0) * 100.0),
            "ret60": float((nf_c[i] / nf_c[i - 60] - 1.0) * 100.0),
        }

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
        vol = np.array([float(r[5]) for r in rows], dtype=float)

        sma20 = rolling_mean(cl, 20)
        sma50 = rolling_mean(cl, 50)
        sma100 = rolling_mean(cl, 100)
        vavg20 = rolling_mean(vol, 20)

        prev_c = np.roll(cl, 1)
        prev_c[0] = cl[0]
        tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev_c), np.abs(lo - prev_c)))
        atr5 = rolling_mean(tr, 5)
        atr14 = rolling_mean(tr, 14)
        atr20 = rolling_mean(tr, 20)

        for i in range(120, len(ds)):
            d = ds[i]
            if d not in regimes:
                continue
            c = cl[i]
            pc = cl[i - 1]
            if c <= 50.0 or pc <= 0.0 or np.isnan(sma100[i]) or np.isnan(vavg20[i]) or vavg20[i] <= 0:
                continue
            rng = hi[i] - lo[i]
            ibs = ((c - lo[i]) / rng) if rng > 1e-9 else 0.5
            ret20 = (c / cl[i - 20] - 1.0) * 100.0
            ret60 = (c / cl[i - 60] - 1.0) * 100.0
            ret120 = (c / cl[i - 120] - 1.0) * 100.0
            atr_pct = (atr14[i] / c) * 100.0
            er20 = abs(cl[i] - cl[i - 20]) / (float(np.abs(np.diff(cl[i - 20 : i + 1])).sum()) + 1e-9)
            hi20_prev = float(np.max(hi[i - 20 : i]))
            hi55_prev = float(np.max(hi[i - 55 : i]))
            hi60_cur = float(np.max(hi[i - 59 : i + 1]))

            panel.setdefault(d, {})[sym] = {
                "o": float(op[i]),
                "h": float(hi[i]),
                "l": float(lo[i]),
                "c": float(c),
                "pc": float(pc),
                "sma20": float(sma20[i]),
                "sma50": float(sma50[i]),
                "sma100": float(sma100[i]),
                "atr5": float(atr5[i]),
                "atr14": float(atr14[i]),
                "atr20": float(atr20[i]),
                "atr_pct": float(atr_pct),
                "ibs": float(ibs),
                "day_ret": float((c / pc - 1.0) * 100.0),
                "ret20": float(ret20),
                "ret60": float(ret60),
                "ret120": float(ret120),
                "rs60": float(ret60 - regimes[d]["ret60"]),
                "er20": float(er20),
                "rvol20": float(vol[i] / vavg20[i]),
                "hi20_prev": hi20_prev,
                "hi55_prev": hi55_prev,
                "dist_hi60": float((hi60_cur - c) / hi60_cur * 100.0) if hi60_cur > 0 else 99.0,
                "sec": sec,
            }

    all_dates = sorted(d for d in panel.keys() if len(panel[d]) >= 50)
    if len(all_dates) > 756:
        all_dates = all_dates[-756:]
    return all_dates, regimes, panel


# ---------------------------------------------------------------------------
# SIMULATORS: (A) ROTATION WITH RANK BUFFER  |  (B) EVENT-DRIVEN POSITIONAL SWING
# ---------------------------------------------------------------------------
def _finalize_trade(pos: Dict[str, Any], exit_date: str, exit_px: float, reason: str) -> Tuple[Dict[str, Any], float]:
    qty = pos["qty"]
    en_px = pos["entry_px"]
    gross = (exit_px - en_px) * qty
    avg_val = (en_px * qty + exit_px * qty) * 0.5
    cost = (avg_val * CNC_VAR_COST_RT) + CNC_DP_FLAT
    net = gross - cost
    proceeds = (exit_px * qty) - cost
    t = {
        "sym": pos["sym"], "entry_date": pos["entry_date"], "exit_date": exit_date,
        "qty": qty, "entry_px": en_px, "exit_px": exit_px,
        "gross": gross, "cost": cost, "net": net,
        "hold_days": pos["hold_days"], "reason": reason, "regime": pos["regime"],
    }
    return t, proceeds


def simulate_rotation(
    name: str,
    dates: List[str],
    regimes: Dict[str, Dict[str, Any]],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    rebal_every: int,
    max_slots: int,
    rank_buffer: int,
    score_fn,
    allow_regime_fn,
    exit_ma_key: str = "sma50",
    hard_sl_pct: float = 0.10,
) -> Dict[str, Any]:
    """
    Institutional-style Cross-Sectional Rotation with Rank Buffer (anti-churn):
      - Checks catastrophe SL & BEAR_ACTIVE cash handoff daily.
      - Rebalances only every `rebal_every` trading days (5=Weekly, 10=Bi-Weekly, 15=3W, 21=Monthly).
      - Keeps existing holdings if still within `rank_buffer` and above `exit_ma_key` (slashes STT/DP drag!).
    """
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    trades: List[Dict[str, Any]] = []
    eq_curve: List[Tuple[str, float]] = []

    for idx, d in enumerate(dates):
        reg_info = regimes[d]
        reg = reg_info["regime"]
        bars = panel[d]

        # Daily risk checks & BEAR_ACTIVE handoff
        for sym in list(positions.keys()):
            pos = positions[sym]
            b = bars.get(sym)
            if not b:
                continue
            pos["hold_days"] += 1
            pos["peak_c"] = max(pos["peak_c"], b["c"])

            # Catastrophe hard stop-loss
            if hard_sl_pct > 0:
                sl_px = pos["entry_px"] * (1.0 - hard_sl_pct)
                if b["l"] <= sl_px:
                    t, proc = _finalize_trade(positions.pop(sym), d, min(b["o"], sl_px), "HARD_SL")
                    cash += proc
                    trades.append(t)
                    continue

            # Mandatory S1 Handoff: go 100% cash on BEAR_ACTIVE
            if reg == "BEAR_ACTIVE":
                t, proc = _finalize_trade(positions.pop(sym), d, b["c"], "BEAR_HANDOFF")
                cash += proc
                trades.append(t)
                continue

        # Scheduled Rebalance Day
        if (idx % rebal_every == 0) and (idx < len(dates) - 1):
            if not allow_regime_fn(reg_info):
                # Defensive regime exit
                for sym in list(positions.keys()):
                    b = bars.get(sym)
                    if b:
                        t, proc = _finalize_trade(positions.pop(sym), d, b["c"], "REGIME_FLAT")
                        cash += proc
                        trades.append(t)
            else:
                ranked = score_fn(bars)  # list of (sym, score) sorted descending
                top_buffer_set = {s for s, _ in ranked[:rank_buffer]}

                # Exit only holdings that broke trend or fell outside rank buffer
                for sym in list(positions.keys()):
                    b = bars.get(sym)
                    if not b:
                        continue
                    broke_ma = (exit_ma_key in b) and (b["c"] < b[exit_ma_key])
                    if (sym not in top_buffer_set) or broke_ma:
                        reason = "BROKE_MA" if broke_ma else "RANK_DROP"
                        t, proc = _finalize_trade(positions.pop(sym), d, b["c"], reason)
                        cash += proc
                        trades.append(t)

                # Fill open slots from top ranked (max 1 per sector if max_slots >= 2)
                used_secs = {bars[s]["sec"] for s in positions if s in bars}
                for sym, _ in ranked:
                    if len(positions) >= max_slots:
                        break
                    if sym in positions:
                        continue
                    b = bars[sym]
                    if max_slots >= 2 and b["sec"] in used_secs:
                        continue
                    cur_eq = cash + sum(p["qty"] * bars.get(s, {"c": p["entry_px"]})["c"] for s, p in positions.items())
                    alloc = min(cash * 0.99, cur_eq / float(max_slots))
                    qty = int(alloc / b["c"])
                    if qty < 1:
                        continue
                    cash -= qty * b["c"]
                    used_secs.add(b["sec"])
                    positions[sym] = {
                        "sym": sym, "entry_date": d, "entry_px": b["c"], "peak_c": b["c"],
                        "qty": qty, "hold_days": 0, "regime": reg,
                    }

        mtm = cash + sum(p["qty"] * bars.get(s, {"c": p["entry_px"]})["c"] for s, p in positions.items())
        eq_curve.append((d, mtm))

    if dates and positions:
        last_d = dates[-1]
        for sym in list(positions.keys()):
            b = panel[last_d].get(sym)
            t, proc = _finalize_trade(positions.pop(sym), last_d, b["c"] if b else 0.0, "EOD_FINAL")
            cash += proc
            trades.append(t)

    return summarize_metrics(name, dates, trades, eq_curve)


def simulate_positional_swing(
    name: str,
    dates: List[str],
    regimes: Dict[str, Dict[str, Any]],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    entry_fn,
    max_slots: int = 2,
    atr_trail_mult: float = 2.5,
    exit_ma_key: Optional[str] = "sma20",
) -> Dict[str, Any]:
    """Event-driven breakout / pullback swing with Chandelier ATR trailing stop (no early time cap)."""
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    trades: List[Dict[str, Any]] = []
    eq_curve: List[Tuple[str, float]] = []

    for idx, d in enumerate(dates):
        reg_info = regimes[d]
        reg = reg_info["regime"]
        bars = panel[d]

        # 1) Manage open positions
        for sym in list(positions.keys()):
            pos = positions[sym]
            b = bars.get(sym)
            if not b:
                continue
            pos["hold_days"] += 1

            # Check existing stop-loss (set using t-1 info, zero lookahead)
            if pos["trail_sl"] > 0 and b["l"] <= pos["trail_sl"]:
                t, proc = _finalize_trade(positions.pop(sym), d, min(b["o"], pos["trail_sl"]), "TRAIL_SL")
                cash += proc
                trades.append(t)
                continue

            if reg == "BEAR_ACTIVE":
                t, proc = _finalize_trade(positions.pop(sym), d, b["c"], "BEAR_HANDOFF")
                cash += proc
                trades.append(t)
                continue

            if exit_ma_key and pos["hold_days"] >= 3 and b["c"] < b[exit_ma_key]:
                t, proc = _finalize_trade(positions.pop(sym), d, b["c"], f"BELOW_{exit_ma_key.upper()}")
                cash += proc
                trades.append(t)
                continue

            # Ratchet Chandelier Stop upward at EOD for next trading day
            pos["peak_c"] = max(pos["peak_c"], b["c"])
            new_sl = pos["peak_c"] - (atr_trail_mult * b["atr14"])
            pos["trail_sl"] = max(pos["trail_sl"], new_sl)

        # 2) New EOD entries
        if reg != "BEAR_ACTIVE" and len(positions) < max_slots and idx < len(dates) - 1:
            cands = entry_fn(reg_info, bars)
            used_secs = {bars[s]["sec"] for s in positions if s in bars}
            for sym, _ in cands:
                if len(positions) >= max_slots:
                    break
                if sym in positions:
                    continue
                b = bars[sym]
                if max_slots >= 2 and b["sec"] in used_secs:
                    continue
                cur_eq = cash + sum(p["qty"] * bars.get(s, {"c": p["entry_px"]})["c"] for s, p in positions.items())
                alloc = min(cash * 0.99, cur_eq / float(max_slots))
                qty = int(alloc / b["c"])
                if qty < 1:
                    continue
                cash -= qty * b["c"]
                used_secs.add(b["sec"])
                init_sl = b["c"] - (atr_trail_mult * b["atr14"])
                positions[sym] = {
                    "sym": sym, "entry_date": d, "entry_px": b["c"], "peak_c": b["c"],
                    "trail_sl": init_sl, "qty": qty, "hold_days": 0, "regime": reg,
                }

        mtm = cash + sum(p["qty"] * bars.get(s, {"c": p["entry_px"]})["c"] for s, p in positions.items())
        eq_curve.append((d, mtm))

    if dates and positions:
        last_d = dates[-1]
        for sym in list(positions.keys()):
            b = panel[last_d].get(sym)
            t, proc = _finalize_trade(positions.pop(sym), last_d, b["c"] if b else 0.0, "EOD_FINAL")
            cash += proc
            trades.append(t)

    return summarize_metrics(name, dates, trades, eq_curve)


def simulate_nifty_regime_benchmark(dates: List[str], regimes: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """Benchmark: Buy NIFTY50 proxy when regime != BEAR_ACTIVE, go to Cash on BEAR_ACTIVE."""
    cash = START_CAPITAL
    in_pos = False
    entry_px = 0.0
    entry_d = ""
    qty_units = 0.0
    hold_d = 0
    trades: List[Dict[str, Any]] = []
    eq_curve: List[Tuple[str, float]] = []

    for idx, d in enumerate(dates):
        reg = regimes[d]["regime"]
        px = regimes[d]["close"]
        if in_pos:
            hold_d += 1
            if reg == "BEAR_ACTIVE" or idx == len(dates) - 1:
                gross = (px - entry_px) * qty_units
                cost = (px * qty_units * 0.0012) + CNC_DP_FLAT  # ETF proxy friction
                net = gross - cost
                cash = (px * qty_units) - cost
                trades.append({
                    "sym": "NIFTY_ETF", "entry_date": entry_d, "exit_date": d,
                    "qty": 1, "entry_px": entry_px, "exit_px": px,
                    "gross": gross, "cost": cost, "net": net, "hold_days": hold_d,
                    "reason": "BEAR_HANDOFF", "regime": "NON_BEAR",
                })
                in_pos = False
        elif reg != "BEAR_ACTIVE" and idx < len(dates) - 1:
            qty_units = cash / px
            entry_px = px
            entry_d = d
            hold_d = 0
            in_pos = True
            cash = 0.0
        mtm = (qty_units * px) if in_pos else cash
        eq_curve.append((d, mtm))

    return summarize_metrics("P8_BENCH_NIFTY_REGIME", dates, trades, eq_curve, is_benchmark=True)


def summarize_metrics(
    name: str,
    dates: List[str],
    trades: List[Dict[str, Any]],
    eq_curve: List[Tuple[str, float]],
    is_benchmark: bool = False,
) -> Dict[str, Any]:
    split_idx = int(len(dates) * 0.667)
    split_date = dates[split_idx] if dates else "2099-01-01"

    def calc(t_list: List[Dict[str, Any]]) -> Dict[str, float]:
        n = len(t_list)
        if n == 0:
            return {"n": 0, "net": 0.0, "gross": 0.0, "cost": 0.0, "wr": 0.0, "pf": 0.0, "avg_hold": 0.0}
        nets = np.array([t["net"] for t in t_list], dtype=float)
        gw = float(nets[nets > 0].sum())
        gl = abs(float(nets[nets <= 0].sum()))
        pf = (gw / gl) if gl > 1e-9 else (9.99 if gw > 0 else 0.0)
        return {
            "n": n,
            "net": float(nets.sum()),
            "gross": float(sum(t["gross"] for t in t_list)),
            "cost": float(sum(t["cost"] for t in t_list)),
            "wr": float((nets > 0).sum() / n * 100.0),
            "pf": float(pf),
            "avg_hold": float(np.mean([t["hold_days"] for t in t_list])),
        }

    eq_vals = np.array([x[1] for x in eq_curve], dtype=float) if eq_curve else np.array([START_CAPITAL])
    peaks = np.maximum.accumulate(eq_vals)
    max_dd = float(((eq_vals - peaks) / peaks * 100.0).min())

    full = calc(trades)
    oos = calc([t for t in trades if t["entry_date"] >= split_date])
    ret_pct = (float(eq_vals[-1]) / START_CAPITAL - 1.0) * 100.0

    # Strict Low-Turnover Positional Pass Gate
    passed = (
        (not is_benchmark)
        and full["n"] >= 18
        and full["net"] > 0
        and full["pf"] >= 1.40
        and oos["n"] >= 5
        and oos["net"] > 0
        and oos["pf"] >= 1.25
        and abs(max_dd) <= 18.0
    )

    return {
        "name": name, "split_date": split_date, "final_eq": round(float(eq_vals[-1]), 1),
        "ret_pct": round(ret_pct, 2), "max_dd": round(max_dd, 2),
        "full": full, "oos": oos, "passed": passed, "is_benchmark": is_benchmark,
        "trades": trades,
    }


# ---------------------------------------------------------------------------
# RUN 8 LOW-TURNOVER POSITIONAL & SWING CANDIDATES
# ---------------------------------------------------------------------------
def run_tournament_v2(nifty_rows: List[List[Any]], stocks_data: Dict[str, List[List[Any]]]) -> List[Dict[str, Any]]:
    dates, regimes, panel = prepare_market_panel(nifty_rows, stocks_data)
    reg_dist: Dict[str, int] = {}
    for d in dates:
        reg_dist[regimes[d]["regime"]] = reg_dist.get(regimes[d]["regime"], 0) + 1
    tot = max(1, len(dates))
    log(
        f"[DATASET v2] {dates[0]} -> {dates[-1]} ({len(dates)}d) | "
        + " | ".join(f"{k}:{v}d({v/tot*100:.0f}%)" for k, v in sorted(reg_dist.items()))
    )

    # Score helpers
    def score_vol_adj_mom_60_20(bars):
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma50"] and b["c"] > b["sma100"] and b["ret60"] > 2.0 and b["atr_pct"] > 0.5:
                sc = (0.65 * b["ret60"] + 0.35 * b["ret20"]) / b["atr_pct"]
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    def score_vol_adj_mom_120_60(bars):
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma100"] and b["ret120"] > 5.0 and b["ret60"] > 0.0 and b["atr_pct"] > 0.5:
                sc = (0.55 * b["ret120"] + 0.45 * b["ret60"]) / b["atr_pct"]
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    def score_rs_leader_tight(bars):
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma20"] > b["sma50"] and b["dist_hi60"] <= 6.0 and b["rs60"] > 3.0:
                sc = b["rs60"] / max(1.0, b["atr_pct"])
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    def score_lowvol_smooth(bars):
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma50"] > b["sma100"] and b["ret60"] > 4.0 and b["atr_pct"] <= 3.0:
                sc = (b["er20"] * 10.0 + b["ret60"] * 0.25) / max(0.8, b["atr_pct"])
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    # Swing entry helpers
    def entry_turtle_55(reg_info, bars):
        if reg_info["regime"] != "BULL_TREND":
            return []
        cands = []
        for s, b in bars.items():
            if b["c"] > b["hi55_prev"] and b["c"] > b["sma50"] and b["rvol20"] >= 1.3 and b["ibs"] >= 0.65:
                cands.append((s, b["rs60"] / max(1.0, b["atr_pct"])))
        return sorted(cands, key=lambda x: -x[1])

    def entry_vcp_breakout(reg_info, bars):
        if reg_info["regime"] == "BEAR_ACTIVE" or not reg_info["above_50"]:
            return []
        cands = []
        for s, b in bars.items():
            if (
                b["c"] > b["sma50"] > b["sma100"]
                and b["atr20"] > 0 and (b["atr5"] / b["atr20"]) < 0.85
                and b["c"] > b["hi20_prev"] and b["rvol20"] >= 1.4 and b["ibs"] >= 0.65
            ):
                cands.append((s, b["rs60"]))
        return sorted(cands, key=lambda x: -x[1])

    def entry_pullback_20dma(reg_info, bars):
        if reg_info["regime"] != "BULL_TREND":
            return []
        cands = []
        for s, b in bars.items():
            dist_20 = abs(b["l"] - b["sma20"]) / b["sma20"] * 100.0
            if (
                b["ret60"] >= 10.0 and b["sma20"] > b["sma50"] > b["sma100"]
                and dist_20 <= 1.5 and b["c"] > b["sma20"] and b["c"] > b["o"] and b["ibs"] >= 0.60
            ):
                cands.append((s, b["rs60"]))
        return sorted(cands, key=lambda x: -x[1])

    results = [
        simulate_rotation(
            "P1_BIWEEK_MOM_TOP2", dates, regimes, panel,
            rebal_every=10, max_slots=2, rank_buffer=6,
            score_fn=score_vol_adj_mom_60_20,
            allow_regime_fn=lambda r: r["regime"] != "BEAR_ACTIVE" and r["above_50"],
            exit_ma_key="sma50", hard_sl_pct=0.10,
        ),
        simulate_rotation(
            "P2_MONTHLY_MOM_TOP3", dates, regimes, panel,
            rebal_every=21, max_slots=3, rank_buffer=8,
            score_fn=score_vol_adj_mom_120_60,
            allow_regime_fn=lambda r: r["regime"] != "BEAR_ACTIVE",
            exit_ma_key="sma100", hard_sl_pct=0.12,
        ),
        simulate_rotation(
            "P3_WEEKLY_1SLOT_RS", dates, regimes, panel,
            rebal_every=5, max_slots=1, rank_buffer=5,
            score_fn=score_rs_leader_tight,
            allow_regime_fn=lambda r: r["regime"] == "BULL_TREND",
            exit_ma_key="sma20", hard_sl_pct=0.08,
        ),
        simulate_rotation(
            "P6_LOWVOL_TREND_TOP2", dates, regimes, panel,
            rebal_every=15, max_slots=2, rank_buffer=8,
            score_fn=score_lowvol_smooth,
            allow_regime_fn=lambda r: r["regime"] != "BEAR_ACTIVE",
            exit_ma_key="sma50", hard_sl_pct=0.09,
        ),
        simulate_positional_swing(
            "P4_TURTLE_55D_ATR", dates, regimes, panel,
            entry_fn=entry_turtle_55, max_slots=2, atr_trail_mult=2.5, exit_ma_key="sma20",
        ),
        simulate_positional_swing(
            "P5_VCP_BASE_BREAK", dates, regimes, panel,
            entry_fn=entry_vcp_breakout, max_slots=2, atr_trail_mult=2.5, exit_ma_key="sma20",
        ),
        simulate_positional_swing(
            "P7_20DMA_PULLBACK_LEG", dates, regimes, panel,
            entry_fn=entry_pullback_20dma, max_slots=2, atr_trail_mult=2.5, exit_ma_key="sma50",
        ),
        simulate_nifty_regime_benchmark(dates, regimes),
    ]

    results.sort(key=lambda r: (r["passed"], not r["is_benchmark"], r["ret_pct"]), reverse=True)
    return results


def format_report_v2(results: List[Dict[str, Any]]) -> Tuple[str, str]:
    header = (
        f"=== ALL-WEATHER PHASE 1A-v2 LOW-TURNOVER POSITIONAL (Rs {START_CAPITAL:,.0f} CNC Net) ===\n"
        f"{'Model':<22} | {'St':<4} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Trd':>3} | "
        f"{'Hold':>4} | {'WR%':>5} | {'PF':>5} | {'OOS_N':>5} | {'OOS_PF':>6} | {'OOS_Rs':>7} | {'GrossRs':>7} | {'CostRs':>6}"
    )
    sep = "-" * len(header.splitlines()[-1])
    lines = [header, sep]
    tg_lines = [f"🏆 <b>ALL-WEATHER PHASE 1A-v2 (LOW-TURNOVER CNC)</b>\nCap: ₹{START_CAPITAL:,.0f} | Cash on BEAR_ACTIVE"]

    for r in results:
        st = "BNCH" if r["is_benchmark"] else ("PASS" if r["passed"] else "FAIL")
        f_s, o_s = r["full"], r["oos"]
        lines.append(
            f"{r['name']:<22} | {st:<4} | {f_s['net']:>+7.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | "
            f"{f_s['n']:>3d} | {f_s['avg_hold']:>3.0f}d | {f_s['wr']:>4.1f}% | {f_s['pf']:>5.2f} | "
            f"{o_s['n']:>5d} | {o_s['pf']:>6.2f} | {o_s['net']:>+7.0f} | {f_s['gross']:>+7.0f} | {f_s['cost']:>6.0f}"
        )
        icon = "📊" if r["is_benchmark"] else ("✅" if r["passed"] else "❌")
        tg_lines.append(
            f"{icon} <b>{r['name']}</b>: {r['ret_pct']:+.1f}% (₹{f_s['net']:+.0f}) | "
            f"PF {f_s['pf']:.2f} | OOS ₹{o_s['net']:+.0f} ({o_s['pf']:.2f}) | DD {r['max_dd']:.1f}% | Cost ₹{f_s['cost']:.0f}"
        )

    lines.append(sep)
    return "\n".join(lines), "\n".join(tg_lines)


# ---------------------------------------------------------------------------
# OFFLINE SYNTHETIC SELF-TEST
# ---------------------------------------------------------------------------
def run_selftest() -> None:
    log("=== RUNNING PHASE 1A-v2 OFFLINE SELF-TEST ===")
    rng = np.random.default_rng(7)
    n_days = 900
    cur = datetime(2023, 3, 1, tzinfo=IST)
    dates = []
    while len(dates) < n_days:
        if cur.weekday() < 5:
            dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)

    nf_rows = []
    px = 18000.0
    for i, d in enumerate(dates):
        mu, sig = (0.0008, 0.008) if i < 360 else ((-0.0017, 0.011) if i < 510 else (0.0006, 0.0085))
        r = rng.normal(mu, sig)
        o = px * (1.0 + rng.normal(0, 0.002))
        c = px * (1.0 + r)
        h = max(o, c) * (1.0 + abs(rng.normal(0, 0.004)))
        l = min(o, c) * (1.0 - abs(rng.normal(0, 0.004)))
        nf_rows.append([d, o, h, l, c, 0.0])
        px = c

    stocks_data: Dict[str, List[List[Any]]] = {}
    for k, sym in enumerate(list(SECTOR_MAP.keys())[:60]):
        s_px = float(rng.uniform(250, 2200))
        alpha = 0.0006 if k < 10 else -0.0001  # Persistent leaders
        rows = []
        for i, d in enumerate(dates):
            nf_r = (nf_rows[i][4] / nf_rows[i - 1][4] - 1.0) if i > 0 else 0.0
            r = 1.05 * nf_r + alpha + rng.normal(0, 0.013)
            o = s_px * (1.0 + rng.normal(0, 0.002))
            c = max(50.0, s_px * (1.0 + r))
            h = max(o, c) * (1.0 + abs(rng.normal(0, 0.007)))
            l = min(o, c) * (1.0 - abs(rng.normal(0, 0.007)))
            v = float(rng.lognormal(12.0, 0.5))
            rows.append([d, o, h, l, c, v])
            s_px = c
        stocks_data[sym] = rows

    results = run_tournament_v2(nf_rows, stocks_data)
    rep, _ = format_report_v2(results)
    print(rep)
    assert len(results) == 8
    for r in results:
        for t in r["trades"]:
            assert t["regime"] != "BEAR_ACTIVE", f"BEAR_ACTIVE leak in {r['name']}!"
    log("=== PHASE 1A-v2 SELF-TEST PASSED (8 models, zero BEAR_ACTIVE leaks) ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="All-Weather Phase 1A-v2 Low-Turnover Positional Tournament")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--refresh-data", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        run_selftest()
        sys.exit(0)

    nifty_rows, stocks_data = load_or_fetch_daily_dataset(force_refresh=args.refresh_data)
    results = run_tournament_v2(nifty_rows, stocks_data)
    rep_txt, tg_txt = format_report_v2(results)
    print("\n" + rep_txt + "\n", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = now_ist().strftime("%Y%m%d_%H%M")
    (REPORT_DIR / f"all_weather_phase1a_v2_{ts_tag}.txt").write_text(rep_txt, encoding="utf-8")
    summary_json = [{k: v for k, v in r.items() if k not in ("trades",)} for r in results]
    (REPORT_DIR / "latest_summary_v2.json").write_text(json.dumps(summary_json, indent=2), encoding="utf-8")
    send_telegram(tg_txt)
