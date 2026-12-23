#!/usr/bin/env python3
"""
ALL-WEATHER PROFIT MACHINE — Track 2: Phase 1B Intraday 5m MIS Tournament
=========================================================================
Searches for profitable Intraday 5m MIS (5x leverage, Rs 0 DP, 0.025% sell-only STT)
engines specifically for BULL_TREND and CHOP_SIDEWAYS regimes, leaving BEAR_ACTIVE
100% free for LIVE S1_C1_WHIPSAW_ER20.

Key Production & Anti-Curvefit Standards:
  - Resumable FYERS v3 5m Downloader (90-day chunks, compressed .npz cache in bt_5m_cache/,
    55 req/min pacing with automatic -429 cooldown + graceful time-budget checkpointing).
  - Exact Indian MIS Friction: min(Rs 20, 0.03%)/leg brokerage + 18% GST + 0.025% sell STT
    + 0.008% exchange/stamp/SEBI + 0.06% round-trip slippage.
  - Strictly Causal 5m Execution: Signal on bar `t` close -> fill at bar `t+1` open;
    Stop-Loss evaluated before Target on every bar; mandatory 15:00 IST square-off.
  - Walk-Forward Split: First 67% In-Sample vs Last 33% Blind Out-of-Sample.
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

IST = timezone(timedelta(hours=5, minutes=30))
NIFTY_SYMBOL = "NSE:NIFTY50-INDEX"

START_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")
MIS_LEVERAGE = float(os.getenv("MIS_LEVERAGE", "4.5") or "4.5")   # Conservative cap inside 5x MIS
RISK_PER_TRADE_PCT = float(os.getenv("RISK_PER_TRADE_PCT", "0.012") or "0.012")  # 1.2% risk/trade
MAX_SLOTS = int(os.getenv("MAX_MIS_SLOTS", "2") or "2")
YEARS_5M = float(os.getenv("YEARS_5M", "2.0") or "2.0")           # 2.0Y (~500 trading days) fits 1 GH run
DATA_API_MAX_PER_MIN = int(os.getenv("DATA_API_MAX_PER_MIN", "52") or "52")
FETCH_TIME_BUDGET_MIN = float(os.getenv("FETCH_TIME_BUDGET_MIN", "42") or "42")

CACHE_5M_DIR = Path(os.getenv("BT_5M_CACHE_DIR", "bt_5m_cache"))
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
            json={"chat_id": chat_id, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception as exc:
        log(f"[TG WARN] {exc}")


# ---------------------------------------------------------------------------
# FYERS v3 TOTP AUTH & RESUMABLE 5m DOWNLOADER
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
        min_gap = 60.5 / float(max(10, self.max_per_min))
        if self._ts:
            elapsed = time.monotonic() - self._ts[-1]
            if elapsed < min_gap:
                time.sleep(min_gap - elapsed)
        self._ts.append(time.monotonic())
        self.calls += 1

    def fetch_history_chunks(self, fyers_sym: str, resolution: str, start_dt: datetime, end_dt: datetime, chunk_days: int) -> np.ndarray:
        """Returns structured 2D float64 array [ts, o, h, l, c, v] sorted & deduplicated."""
        merged: Dict[int, List[float]] = {}
        cur = start_dt
        retries = 0
        while cur <= end_dt:
            chunk_end = min(end_dt, cur + timedelta(days=chunk_days))
            self._pace()
            try:
                resp = self.fyers.history(
                    data={
                        "symbol": fyers_sym, "resolution": resolution, "date_format": "1",
                        "range_from": cur.strftime("%Y-%m-%d"), "range_to": chunk_end.strftime("%Y-%m-%d"),
                        "cont_flag": "1",
                    }
                )
            except Exception as exc:
                retries += 1
                if retries <= 3:
                    log(f"[NET RETRY] {fyers_sym}: {exc}")
                    time.sleep(5.0)
                    continue
                break
            if isinstance(resp, dict) and resp.get("code") == -429:
                log("[RATE LIMIT] Hit -429 -> cooling down 65s...")
                time.sleep(65.0)
                continue
            retries = 0
            for row in (resp.get("candles") or []) if isinstance(resp, dict) else []:
                ts = int(row[0])
                merged[ts] = [float(ts), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])]
            cur = chunk_end + timedelta(days=1)
        if not merged:
            return np.zeros((0, 6), dtype=np.float64)
        keys = sorted(merged.keys())
        return np.array([merged[k] for k in keys], dtype=np.float64)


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


def save_npz(path: Path, arr: np.ndarray) -> None:
    np.savez_compressed(
        path,
        ts=arr[:, 0].astype(np.int64),
        ohlcv=arr[:, 1:6].astype(np.float32),
    )


def load_npz(path: Path) -> np.ndarray:
    d = np.load(path)
    ts = d["ts"].astype(np.float64).reshape(-1, 1)
    ohlcv = d["ohlcv"].astype(np.float64)
    return np.hstack([ts, ohlcv])


def load_or_fetch_5m_dataset(force_refresh: bool = False) -> Tuple[np.ndarray, np.ndarray, Dict[str, np.ndarray], bool]:
    """
    Returns (nifty_daily_arr, nifty_5m_arr, stocks_5m_map, complete_flag).
    If time budget is hit mid-fetch, saves progress cleanly so next run resumes from cache!
    """
    CACHE_5M_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    end_dt = now_ist() - timedelta(days=1)
    start_5m = end_dt - timedelta(days=int(YEARS_5M * 365) + 15)
    start_daily = end_dt - timedelta(days=int(YEARS_5M * 365) + 160)

    nf_d_file = CACHE_5M_DIR / "NIFTY50_D.npz"
    nf_5m_file = CACHE_5M_DIR / "NIFTY50_5M.npz"

    nf_d = load_npz(nf_d_file) if (not force_refresh and nf_d_file.exists()) else np.zeros((0, 6))
    nf_5m = load_npz(nf_5m_file) if (not force_refresh and nf_5m_file.exists()) else np.zeros((0, 6))

    stocks_5m: Dict[str, np.ndarray] = {}
    missing: List[str] = []
    for sym in SECTOR_MAP:
        f = CACHE_5M_DIR / f"{sym}_5M.npz"
        if not force_refresh and f.exists():
            try:
                arr = load_npz(f)
                if len(arr) >= 2000:
                    stocks_5m[sym] = arr
                    continue
            except Exception:
                pass
        missing.append(sym)

    if len(nf_d) >= 200 and len(nf_5m) >= 2000 and len(stocks_5m) >= 115 and not force_refresh:
        log(f"[FAST 5M CACHE HIT] NiftyD({len(nf_d)}) + Nifty5m({len(nf_5m)}) + {len(stocks_5m)} stocks (0 API calls!)")
        return nf_d, nf_5m, stocks_5m, True

    client = build_fyers_client()
    if len(nf_d) < 200:
        log("[FETCH] Downloading NIFTY50 Daily for Macro Regime Gate...")
        nf_d = client.fetch_history_chunks(NIFTY_SYMBOL, "D", start_daily, end_dt, 340)
        if len(nf_d) > 0:
            save_npz(nf_d_file, nf_d)

    if len(nf_5m) < 2000:
        log(f"[FETCH] Downloading NIFTY50 5m ({YEARS_5M:.1f}Y)...")
        nf_5m = client.fetch_history_chunks(NIFTY_SYMBOL, "5", start_5m, end_dt, 90)
        if len(nf_5m) > 0:
            save_npz(nf_5m_file, nf_5m)

    log(f"[FETCH] Downloading 5m data ({YEARS_5M:.1f}Y) for {len(missing)} stocks (paced <= {DATA_API_MAX_PER_MIN}/min)...")
    complete = True
    for idx, sym in enumerate(missing, 1):
        elapsed_min = (time.monotonic() - t0) / 60.0
        if elapsed_min >= FETCH_TIME_BUDGET_MIN:
            log(f"[CHECKPOINT] Hit {FETCH_TIME_BUDGET_MIN:.0f}m time budget at {idx-1}/{len(missing)} stocks. Cache saved — re-run workflow to resume!")
            complete = False
            break
        arr = client.fetch_history_chunks(f"NSE:{sym}-EQ", "5", start_5m, end_dt, 90)
        if len(arr) < 1000 and sym in SYMBOL_ALIASES:
            arr = client.fetch_history_chunks(f"NSE:{SYMBOL_ALIASES[sym]}-EQ", "5", start_5m, end_dt, 90)
        if len(arr) >= 2000:
            stocks_5m[sym] = arr
            save_npz(CACHE_5M_DIR / f"{sym}_5M.npz", arr)
        if idx % 10 == 0 or idx == len(missing):
            log(f"[FETCH 5M] {idx}/{len(missing)} | ok={len(stocks_5m)} | calls={client.calls} | {elapsed_min:.1f}m elapsed")

    return nf_d, nf_5m, stocks_5m, complete


# ---------------------------------------------------------------------------
# STRUCTURING 5m DAY SLICES + ZERO-LOOKAHEAD MACRO REGIME & SECTOR BREADTH
# ---------------------------------------------------------------------------
def build_daily_regimes(nf_d: np.ndarray) -> Dict[str, str]:
    """
    Causal T-1 regime map: date `d` gets regime computed strictly from EOD `d-1` (no lookahead!).
    """
    dates = [datetime.fromtimestamp(int(r[0]), tz=IST).strftime("%Y-%m-%d") for r in nf_d]
    cl = nf_d[:, 4]
    out: Dict[str, str] = {}
    for i in range(51, len(dates)):
        # Use strictly up to i-1 for trading day dates[i]
        c_prev = cl[:i]
        sma20 = float(np.mean(c_prev[-20:]))
        sma50 = float(np.mean(c_prev[-50:]))
        er10 = abs(c_prev[-1] - c_prev[-11]) / (float(np.abs(np.diff(c_prev[-11:])).sum()) + 1e-9)
        bear = sma20 < sma50
        if bear and er10 >= 0.20:
            reg = "BEAR_ACTIVE"
        elif (not bear) and (c_prev[-1] > sma20):
            reg = "BULL_TREND"
        else:
            reg = "CHOP_SIDEWAYS"
        out[dates[i]] = reg
    return out


def slice_by_day(arr: np.ndarray) -> Dict[str, Dict[str, np.ndarray]]:
    """Groups 5m [ts, o, h, l, c, v] array into per-date dicts with HHMM integer array & VWAP."""
    if len(arr) == 0:
        return {}
    # Vectorized IST offset (+19800s)
    ist_ts = arr[:, 0].astype(np.int64) + 19800
    day_ids = ist_ts // 86400
    sec_in_day = ist_ts % 86400
    hhmm = ((sec_in_day // 3600) * 100 + ((sec_in_day % 3600) // 60)).astype(np.int32)

    # Filter regular NSE hours 09:15..15:25
    mask = (hhmm >= 915) & (hhmm <= 1525)
    arr = arr[mask]
    day_ids = day_ids[mask]
    hhmm = hhmm[mask]
    if len(arr) == 0:
        return {}

    uniq_days, start_idxs = np.unique(day_ids, return_index=True)
    out: Dict[str, Dict[str, np.ndarray]] = {}
    prev_close = np.nan
    or15_vol_hist: List[float] = []

    for k, did in enumerate(uniq_days):
        s_i = int(start_idxs[k])
        e_i = int(start_idxs[k + 1]) if (k + 1 < len(uniq_days)) else len(arr)
        sub = arr[s_i:e_i]
        hm = hhmm[s_i:e_i]
        if len(sub) < 30:
            continue
        d_str = datetime.fromtimestamp(int(sub[0, 0]), tz=IST).strftime("%Y-%m-%d")
        o, h, l, c, v = sub[:, 1], sub[:, 2], sub[:, 3], sub[:, 4], sub[:, 5]
        tp = (h + l + c) / 3.0
        cum_v = np.cumsum(v)
        cum_pv = np.cumsum(tp * v)
        vwap = np.where(cum_v > 0, cum_pv / np.maximum(cum_v, 1e-9), c)

        # Rolling intraday 5m ATR(14) & AvgVol(12)
        tr = h - l
        tr[1:] = np.maximum(tr[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
        cs_tr = np.cumsum(np.insert(tr, 0, 0.0))
        atr14 = np.empty_like(tr)
        for j in range(len(tr)):
            w = min(j + 1, 14)
            atr14[j] = (cs_tr[j + 1] - cs_tr[j + 1 - w]) / float(w)

        or15_mask = hm <= 925  # 09:15, 09:20, 09:25 (first 15m)
        or15_v = float(v[or15_mask].sum()) if np.any(or15_mask) else 0.0
        avg_or15_v = float(np.mean(or15_vol_hist[-10:])) if len(or15_vol_hist) >= 5 else np.nan
        rvol15 = (or15_v / avg_or15_v) if (not np.isnan(avg_or15_v) and avg_or15_v > 0) else 1.0

        out[d_str] = {
            "hm": hm, "o": o, "h": h, "l": l, "c": c, "v": v,
            "vwap": vwap, "atr14": atr14,
            "prev_c": float(prev_close) if not np.isnan(prev_close) else float(o[0]),
            "rvol15": float(rvol15),
        }
        prev_close = float(c[-1])
        if or15_v > 0:
            or15_vol_hist.append(or15_v)

    return out


# ---------------------------------------------------------------------------
# REAL INDIAN MIS FRICTION & SINGLE-TRADE PATH EVALUATOR
# ---------------------------------------------------------------------------
def mis_roundtrip_cost(entry_val: float, exit_val: float, side: str) -> float:
    brok_in = min(20.0, 0.0003 * entry_val)
    brok_out = min(20.0, 0.0003 * exit_val)
    brok = brok_in + brok_out
    sell_val = exit_val if side == "LONG" else entry_val
    buy_val = entry_val if side == "LONG" else exit_val
    stt = 0.00025 * sell_val
    txn = 0.0000325 * (entry_val + exit_val)
    sebi = 0.000001 * (entry_val + exit_val)
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brok + txn + sebi)
    slip = 0.0006 * ((entry_val + exit_val) * 0.5)
    return brok + stt + txn + sebi + stamp + gst + slip


def simulate_trade_path(
    day_data: Dict[str, np.ndarray],
    entry_bar: int,
    side: str,
    sl_px: float,
    target_px: Optional[float],
    be_trigger_r: float = 0.0,
    exit_hm: int = 1500,
) -> Optional[Dict[str, Any]]:
    """
    Strictly causal 5m trade simulation:
      - Enters at bar `entry_bar` Open (bar immediately following signal close).
      - Checks SL BEFORE Target on every bar.
      - Optional breakeven shift after bar achieves `be_trigger_r * risk` (applied to subsequent bars).
      - Mandatory square-off at `exit_hm` (15:00 IST).
    """
    hm = day_data["hm"]
    o, h, l, c = day_data["o"], day_data["h"], day_data["l"], day_data["c"]
    if entry_bar >= len(hm) - 1 or hm[entry_bar] >= exit_hm:
        return None
    en_px = float(o[entry_bar])
    if en_px <= 50.0:
        return None
    risk = (en_px - sl_px) if side == "LONG" else (sl_px - en_px)
    if risk <= 0 or (risk / en_px) < 0.0025 or (risk / en_px) > 0.035:
        return None

    cur_sl = sl_px
    be_armed = False
    for j in range(entry_bar, len(hm)):
        if hm[j] >= exit_hm:
            return {"en_px": en_px, "ex_px": float(o[j]), "en_hm": int(hm[entry_bar]), "ex_hm": int(hm[j]), "risk": risk, "reason": "EOD_1500"}
        if side == "LONG":
            if l[j] <= cur_sl:
                fill = min(float(o[j]), cur_sl) if j > entry_bar else cur_sl
                return {"en_px": en_px, "ex_px": fill, "en_hm": int(hm[entry_bar]), "ex_hm": int(hm[j]), "risk": risk, "reason": "BE_SL" if be_armed else "STOP_LOSS"}
            if target_px is not None and h[j] >= target_px:
                return {"en_px": en_px, "ex_px": float(target_px), "en_hm": int(hm[entry_bar]), "ex_hm": int(hm[j]), "risk": risk, "reason": "TARGET"}
            if be_trigger_r > 0 and (not be_armed) and h[j] >= (en_px + be_trigger_r * risk):
                cur_sl = en_px
                be_armed = True
        else:
            if h[j] >= cur_sl:
                fill = max(float(o[j]), cur_sl) if j > entry_bar else cur_sl
                return {"en_px": en_px, "ex_px": fill, "en_hm": int(hm[entry_bar]), "ex_hm": int(hm[j]), "risk": risk, "reason": "BE_SL" if be_armed else "STOP_LOSS"}
            if target_px is not None and l[j] <= target_px:
                return {"en_px": en_px, "ex_px": float(target_px), "en_hm": int(hm[entry_bar]), "ex_hm": int(hm[j]), "risk": risk, "reason": "TARGET"}
            if be_trigger_r > 0 and (not be_armed) and l[j] <= (en_px - be_trigger_r * risk):
                cur_sl = en_px
                be_armed = True

    return {"en_px": en_px, "ex_px": float(c[-1]), "en_hm": int(hm[entry_bar]), "ex_hm": int(hm[-1]), "risk": risk, "reason": "EOD_LAST"}


# ---------------------------------------------------------------------------
# 6 DISTINCT INTRADAY MIS CANDIDATE SCANNERS (BULL + CHOP ONLY; BEAR_ACTIVE OFF)
# ---------------------------------------------------------------------------
def run_phase1b_tournament(
    nf_d: np.ndarray,
    nf_5m: np.ndarray,
    stocks_5m: Dict[str, np.ndarray],
) -> Tuple[str, str]:
    regimes = build_daily_regimes(nf_d)
    nf_days = slice_by_day(nf_5m)
    sym_days = {s: slice_by_day(arr) for s, arr in stocks_5m.items()}

    # Common trading dates with Nifty 5m + Macro Regime + >= 40 stocks
    all_dates = sorted(
        d for d in nf_days.keys()
        if d in regimes and sum(1 for s in sym_days if d in sym_days[s]) >= min(40, max(10, len(sym_days) // 2))
    )
    if len(all_dates) < 30:
        raise RuntimeError(f"Too few aligned 5m trading days ({len(all_dates)}).")

    reg_counts: Dict[str, int] = {}
    for d in all_dates:
        reg_counts[regimes[d]] = reg_counts.get(regimes[d], 0) + 1
    log(
        f"[5M DATASET] {all_dates[0]} -> {all_dates[-1]} ({len(all_dates)}d, {len(sym_days)} stocks) | "
        + " | ".join(f"{k}:{v}d" for k, v in sorted(reg_counts.items()))
    )

    # Pre-index per-day sector breadth at 09:30 (bar 2) and 10:15 (bar 11)
    model_names = [
        "B2a_ORB15_RS_BULL",
        "B2b_VWAP_PB_BULL",
        "B2c_PM_HOD_BULL",
        "C2a_VWAP_SNAP_CHOP",
        "C2b_OPEN_FADE_CHOP",
        "C3_SEC_ORB30_CHOP",
    ]
    model_eq = {m: START_CAPITAL for m in model_names}
    model_peak = {m: START_CAPITAL for m in model_names}
    model_maxdd = {m: 0.0 for m in model_names}
    model_trades: Dict[str, List[Dict[str, Any]]] = {m: [] for m in model_names}

    def execute_day_candidates(model: str, d: str, cands: List[Tuple[float, str, str, int, float, Optional[float], float]]) -> None:
        """
        cands item: (rank_score, sym, side, entry_bar, sl_px, target_px, be_trigger_r)
        Enforces max MAX_SLOTS trades/day, max 1 per sector, realistic risk + MIS leverage sizing.
        """
        if not cands:
            return
        cands.sort(key=lambda x: -x[0])
        used_secs = set()
        taken = 0
        day_eq = model_eq[model]
        for _, sym, side, en_bar, sl_px, tgt_px, be_r in cands:
            if taken >= MAX_SLOTS:
                break
            sec = SECTOR_MAP.get(sym, "OTHER")
            if sec in used_secs:
                continue
            sim = simulate_trade_path(sym_days[sym][d], en_bar, side, sl_px, tgt_px, be_trigger_r=be_r)
            if sim is None:
                continue
            en_px, ex_px, risk = sim["en_px"], sim["ex_px"], sim["risk"]
            # Sizing: Risk-based capped by MIS margin per slot
            risk_budget = day_eq * RISK_PER_TRADE_PCT
            max_notional = (day_eq / float(MAX_SLOTS)) * MIS_LEVERAGE
            qty = min(int(risk_budget / risk), int(max_notional / en_px))
            if qty < 1:
                continue
            en_val = qty * en_px
            ex_val = qty * ex_px
            gross = ((ex_px - en_px) if side == "LONG" else (en_px - ex_px)) * qty
            cost = mis_roundtrip_cost(en_val, ex_val, side)
            net = gross - cost
            model_eq[model] += net
            model_peak[model] = max(model_peak[model], model_eq[model])
            dd = (model_eq[model] - model_peak[model]) / model_peak[model] * 100.0
            model_maxdd[model] = min(model_maxdd[model], dd)
            model_trades[model].append({
                "date": d, "sym": sym, "side": side, "gross": gross, "cost": cost, "net": net, "reason": sim["reason"]
            })
            used_secs.add(sec)
            taken += 1

    # Main chronological daily loop (100% causal)
    for d in all_dates:
        reg = regimes[d]
        if reg == "BEAR_ACTIVE":
            continue  # 100% reserved for LIVE S1

        nfd = nf_days[d]
        nf_hm = nfd["hm"]
        nf_pc = nfd["prev_c"]
        if nf_pc <= 0 or len(nf_hm) < 35:
            continue

        # Nifty return at 09:25 close (first 15m complete)
        i_925 = int(np.searchsorted(nf_hm, 925))
        if i_925 >= len(nf_hm):
            continue
        nf_ret_930 = (float(nfd["c"][i_925]) / nf_pc - 1.0) * 100.0

        # Compute sector breadth at 09:25 close (15m) & 10:10 close (mid-morning)
        sec_925: Dict[str, List[int]] = {}
        sec_1010: Dict[str, List[int]] = {}
        active_syms = [s for s in sym_days if d in sym_days[s] and len(sym_days[s][d]["hm"]) >= 35]
        for s in active_syms:
            sd = sym_days[s][d]
            sec = SECTOR_MAP.get(s, "OTHER")
            idx2 = min(2, len(sd["c"]) - 1)
            v2 = sec_925.setdefault(sec, [0, 0])
            v2[0] += int(sd["c"][idx2] > sd["prev_c"] and sd["c"][idx2] > sd["o"][0])
            v2[1] += 1
            idx11 = min(11, len(sd["c"]) - 1)
            v11 = sec_1010.setdefault(sec, [0, 0])
            v11[0] += int(sd["c"][idx11] > sd["prev_c"])
            v11[1] += 1

        sb_925 = {sec: (v[0] / v[1] if v[1] >= 3 else 0.5) for sec, v in sec_925.items()}
        sb_1010 = {sec: (v[0] / v[1] if v[1] >= 3 else 0.5) for sec, v in sec_1010.items()}

        c_b2a, c_b2b, c_b2c = [], [], []
        c_c2a, c_c2b, c_c3 = [], [], []

        for s in active_syms:
            sd = sym_days[s][d]
            hm, o, h, l, c, v, vwap, atr = sd["hm"], sd["o"], sd["h"], sd["l"], sd["c"], sd["v"], sd["vwap"], sd["atr14"]
            pc = sd["prev_c"]
            if pc <= 50.0:
                continue
            sec = SECTOR_MAP.get(s, "OTHER")
            gap_pct = (o[0] / pc - 1.0) * 100.0
            or15_h = float(np.max(h[:3]))
            or15_l = float(np.min(l[:3]))
            or30_h = float(np.max(h[:6]))
            or30_l = float(np.min(l[:6]))
            rvol15 = sd["rvol15"]

            # ---------------- BULL_TREND MODELS ----------------
            if reg == "BULL_TREND":
                # 1) B2a_ORB15_RS_BULL: Post-noise 15m breakout (09:30..11:15)
                if nf_ret_930 > 0.05 and (0.2 <= gap_pct <= 2.5) and sb_925.get(sec, 0.0) >= 0.60 and rvol15 >= 1.4:
                    for j in range(3, min(len(hm) - 1, 25)):  # 09:30..11:15
                        st_ret = (c[j] / pc - 1.0) * 100.0
                        if c[j] > or15_h and c[j] > vwap[j] and (st_ret - nf_ret_930) >= 0.5:
                            sl = max(or15_l, c[j] - 1.8 * atr[j])
                            score = rvol15 * (st_ret - nf_ret_930)
                            c_b2a.append((score, s, "LONG", j + 1, float(sl), None, 1.5))
                            break

                # 2) B2b_VWAP_PB_BULL: Strong morning leader pulls back to VWAP (09:45..13:00)
                if sb_925.get(sec, 0.0) >= 0.60 and (c[2] / pc - 1.0) * 100.0 >= 0.8:
                    for j in range(6, min(len(hm) - 1, 46)):  # 09:45..13:00
                        if l[j] <= vwap[j] * 1.002 and c[j] > vwap[j] and c[j] > o[j]:
                            sl = min(l[j], l[j - 1]) * 0.9985
                            en_est = c[j]
                            tgt = en_est + 2.2 * (en_est - sl)
                            c_b2b.append(((c[j] / pc - 1.0) * 100.0, s, "LONG", j + 1, float(sl), float(tgt), 1.2))
                            break

                # 3) B2c_PM_HOD_BULL: Afternoon HOD consolidation breakout (13:15..14:15)
                if sb_1010.get(sec, 0.0) >= 0.60:
                    for j in range(48, min(len(hm) - 1, 61)):  # 13:15..14:15
                        hod_prev = float(np.max(h[:j]))
                        avg_v12 = float(np.mean(v[max(0, j - 12) : j])) + 1e-9
                        if c[j] > hod_prev and c[j] > vwap[j] and (v[j] / avg_v12) >= 1.8 and (c[j] / pc - 1.0) * 100.0 >= 1.2:
                            sl = float(np.min(l[j - 3 : j + 1]))
                            c_b2c.append((v[j] / avg_v12, s, "LONG", j + 1, sl, None, 1.0))
                            break

            # ---------------- CHOP_SIDEWAYS MODELS ----------------
            elif reg == "CHOP_SIDEWAYS":
                # 4) C2a_VWAP_SNAP_CHOP: Midday exhaustion reversion back to VWAP (10:15..13:15)
                sec_b = sb_1010.get(sec, 0.5)
                for j in range(12, min(len(hm) - 1, 48)):  # 10:15..13:15
                    dev_pct = (c[j] / vwap[j] - 1.0) * 100.0
                    rng = max(h[j] - l[j], 1e-6)
                    # Overextended Long Fade -> Short back to VWAP (when sector isn't surging)
                    if dev_pct >= 1.8 and sec_b <= 0.60:
                        upper_wick = (h[j] - max(o[j], c[j])) / rng
                        if (upper_wick >= 0.35 or c[j] < o[j]) and c[j] < h[j - 1]:
                            sl = float(np.max(h[: j + 1])) * 1.0015
                            c_c2a.append((dev_pct, s, "SHORT", j + 1, sl, float(vwap[j]), 0.0))
                            break
                    # Overextended Drop Fade -> Long back to VWAP (when sector isn't crashing)
                    elif dev_pct <= -1.8 and sec_b >= 0.40:
                        lower_wick = (min(o[j], c[j]) - l[j]) / rng
                        if (lower_wick >= 0.35 or c[j] > o[j]) and c[j] > l[j - 1]:
                            sl = float(np.min(l[: j + 1])) * 0.9985
                            c_c2a.append((abs(dev_pct), s, "LONG", j + 1, sl, float(vwap[j]), 0.0))
                            break

                # 5) C2b_OPEN_FADE_CHOP: Morning 15m blow-off fade (09:35..11:00)
                ret15 = (c[2] / pc - 1.0) * 100.0
                if ret15 >= 2.3 and sb_925.get(sec, 0.5) <= 0.55:
                    for j in range(4, min(len(hm) - 1, 22)):
                        if c[j] < or15_l:
                            sl = float(np.max(h[: j + 1])) * 1.001
                            tgt = float(vwap[j]) if vwap[j] < c[j] * 0.995 else (c[j] - 1.8 * (sl - c[j]))
                            c_c2b.append((ret15, s, "SHORT", j + 1, sl, tgt, 1.0))
                            break
                elif ret15 <= -2.3 and sb_925.get(sec, 0.5) >= 0.45:
                    for j in range(4, min(len(hm) - 1, 22)):
                        if c[j] > or15_h:
                            sl = float(np.min(l[: j + 1])) * 0.999
                            tgt = float(vwap[j]) if vwap[j] > c[j] * 1.005 else (c[j] + 1.8 * (c[j] - sl))
                            c_c2b.append((abs(ret15), s, "LONG", j + 1, sl, tgt, 1.0))
                            break

                # 6) C3_SEC_ORB30_CHOP: Pure sector-leader breakout in chop (09:45..12:00)
                if sb_925.get(sec, 0.0) >= 0.75 and rvol15 >= 1.5:
                    for j in range(6, min(len(hm) - 1, 34)):
                        st_ret = (c[j] / pc - 1.0) * 100.0
                        if c[j] > or30_h and c[j] > vwap[j] and (st_ret - nf_ret_930) >= 1.0:
                            sl = max(or30_l, float(vwap[j]))
                            c_c3.append((st_ret - nf_ret_930, s, "LONG", j + 1, sl, None, 1.2))
                            break

        execute_day_candidates("B2a_ORB15_RS_BULL", d, c_b2a)
        execute_day_candidates("B2b_VWAP_PB_BULL", d, c_b2b)
        execute_day_candidates("B2c_PM_HOD_BULL", d, c_b2c)
        execute_day_candidates("C2a_VWAP_SNAP_CHOP", d, c_c2a)
        execute_day_candidates("C2b_OPEN_FADE_CHOP", d, c_c2b)
        execute_day_candidates("C3_SEC_ORB30_CHOP", d, c_c3)

    # Summarize with strict Walk-Forward split
    split_date = all_dates[int(len(all_dates) * 0.667)]
    header = (
        f"=== TRACK 2: PHASE 1B INTRADAY 5M MIS TOURNAMENT ({all_dates[0]} -> {all_dates[-1]} | OOS >= {split_date}) ===\n"
        f"{'Model':<21} | {'St':<4} | {'NetRs':>8} | {'Ret%':>6} | {'MaxDD':>6} | {'Trd':>4} | "
        f"{'WR%':>5} | {'PF':>5} | {'OOS_N':>5} | {'OOS_PF':>6} | {'OOS_Rs':>7} | {'CostRs':>7}"
    )
    sep = "-" * len(header.splitlines()[-1])
    lines = [header, sep]
    tg_lines = [f"⚡ <b>PHASE 1B: 5M MIS INTRADAY REPORT</b>\n{all_dates[0]}→{all_dates[-1]} | ₹{START_CAPITAL:,.0f} (4.5x MIS, Net)"]

    rows_out = []
    for m in model_names:
        ts = model_trades[m]
        oos_ts = [t for t in ts if t["date"] >= split_date]
        def _s(lst):
            if not lst:
                return {"n": 0, "net": 0.0, "cost": 0.0, "wr": 0.0, "pf": 0.0}
            nets = np.array([t["net"] for t in lst], dtype=float)
            gw, gl = float(nets[nets > 0].sum()), abs(float(nets[nets <= 0].sum()))
            pf = (gw / gl) if gl > 1e-9 else (9.99 if gw > 0 else 0.0)
            return {"n": len(lst), "net": float(nets.sum()), "cost": float(sum(t["cost"] for t in lst)), "wr": float((nets > 0).mean() * 100.0), "pf": pf}
        fs, os_ = _s(ts), _s(oos_ts)
        ret_pct = (model_eq[m] / START_CAPITAL - 1.0) * 100.0
        dd = model_maxdd[m]
        passed = (fs["n"] >= 50 and fs["net"] > 0 and fs["pf"] >= 1.25 and os_["n"] >= 15 and os_["net"] > 0 and os_["pf"] >= 1.15 and abs(dd) <= 18.0)
        rows_out.append((passed, os_["pf"], ret_pct, m, fs, os_, dd))

    rows_out.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    for passed, _, ret_pct, m, fs, os_, dd in rows_out:
        st = "PASS" if passed else "FAIL"
        lines.append(
            f"{m:<21} | {st:<4} | {fs['net']:>+8.0f} | {ret_pct:>+5.1f}% | {dd:>5.1f}% | {fs['n']:>4d} | "
            f"{fs['wr']:>4.1f}% | {fs['pf']:>5.2f} | {os_['n']:>5d} | {os_['pf']:>6.2f} | {os_['net']:>+7.0f} | {fs['cost']:>7.0f}"
        )
        icon = "✅" if passed else "❌"
        tg_lines.append(
            f"{icon} <b>{m}</b>: {ret_pct:+.1f}% (₹{fs['net']:+.0f}) | PF {fs['pf']:.2f} | OOS {os_['pf']:.2f} (₹{os_['net']:+.0f}) | DD {dd:.1f}%"
        )

    lines.append(sep)
    return "\n".join(lines), "\n".join(tg_lines)


def run_selftest() -> None:
    log("=== RUNNING PHASE 1B 5M INTRADAY SELF-TEST ===")
    rng = np.random.default_rng(101)
    # Generate 110 trading days of Daily Nifty + 5m bars (75 bars/day) for Nifty & 18 synthetic stocks
    cur = datetime(2025, 1, 1, 9, 15, tzinfo=IST)
    trade_days = []
    while len(trade_days) < 110:
        if cur.weekday() < 5:
            trade_days.append(cur)
        cur += timedelta(days=1)

    nf_d_rows, nf_5m_rows = [], []
    nf_px = 23000.0
    for idx, d0 in enumerate(trade_days):
        mu = 0.0035 if idx < 85 else -0.0002
        d_open = nf_px
        day_hi, day_lo = d_open, d_open
        for b in range(75):
            ts = int((d0 + timedelta(minutes=5 * b)).timestamp())
            r = rng.normal(mu / 75.0, 0.0012)
            o = nf_px
            c = o * (1.0 + r)
            h = max(o, c) * (1.0 + abs(rng.normal(0, 0.0006)))
            l = min(o, c) * (1.0 - abs(rng.normal(0, 0.0006)))
            nf_5m_rows.append([ts, o, h, l, c, 0.0])
            day_hi, day_lo, nf_px = max(day_hi, h), min(day_lo, l), c
        nf_d_rows.append([int(d0.timestamp()), d_open, day_hi, day_lo, nf_px, 0.0])

    stocks_5m: Dict[str, np.ndarray] = {}
    for sym in list(SECTOR_MAP.keys())[:18]:
        px = float(rng.uniform(300, 1500))
        rows = []
        for idx, d0 in enumerate(trade_days):
            gap = rng.normal(0.003, 0.008)
            px = max(80.0, px * (1.0 + gap))
            for b in range(75):
                ts = int((d0 + timedelta(minutes=5 * b)).timestamp())
                r = rng.normal(0.0, 0.0028)
                o = px
                c = max(80.0, o * (1.0 + r))
                h = max(o, c) * (1.0 + abs(rng.normal(0, 0.0015)))
                l = min(o, c) * (1.0 - abs(rng.normal(0, 0.0015)))
                v = float(rng.lognormal(9.5, 0.7))
                rows.append([ts, o, h, l, c, v])
                px = c
        stocks_5m[sym] = np.array(rows, dtype=np.float64)

    rep, _ = run_phase1b_tournament(np.array(nf_d_rows), np.array(nf_5m_rows), stocks_5m)
    print(rep)
    log("=== PHASE 1B 5M SELF-TEST PASSED ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Track 2: Phase 1B Intraday 5m MIS Tournament")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--refresh-data", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        run_selftest()
        sys.exit(0)

    nf_d, nf_5m, stocks_5m, complete = load_or_fetch_5m_dataset(force_refresh=args.refresh_data)
    if not complete and len(stocks_5m) < 80:
        msg = f"⏳ <b>5M Cache Checkpoint Saved</b> ({len(stocks_5m)}/123 stocks). Re-run workflow to finish remaining stocks!"
        log(msg)
        send_telegram(msg)
        sys.exit(0)

    rep_txt, tg_txt = run_phase1b_tournament(nf_d, nf_5m, stocks_5m)
    print("\n" + rep_txt + "\n", flush=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = now_ist().strftime("%Y%m%d_%H%M")
    (REPORT_DIR / f"phase1b_5m_mis_{ts_tag}.txt").write_text(rep_txt, encoding="utf-8")
    send_telegram(tg_txt)
