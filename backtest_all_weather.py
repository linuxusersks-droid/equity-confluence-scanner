#!/usr/bin/env python3
"""
ALL-WEATHER PROFIT MACHINE — Phase 1A-v3: P2 Monthly Momentum Deep-Dive & Forensics
===================================================================================
Phase 1A-v2 Discovery:
  - P2_MONTHLY_MOM_TOP3 delivered +41.6% Net (+Rs 11,062, PF 1.67, WR 54.7%, Cost Rs 2,563),
    beating Nifty Regime Benchmark (+15.7%, +Rs 4,238) by 2.6x while staying 100% cash on BEAR_ACTIVE.
  - Missed strict PASS gate by a hair: MaxDD -18.7% (gate <=18%) & 2026 OOS -Rs 173 (when Nifty was flat).

Phase 1A-v3 Tests 8 Institutional Refinements Around P2 (Same 732d Window, 0 API Calls, ~3s):
  - Zero lookahead, real Indian CNC friction (0.325% + Rs 15.34 DP), mandatory BEAR_ACTIVE cash handoff.
  - Prints Year-by-Year (2024 / 2025 / 2026) PnL, Exit-Reason Breakdown, and OOS Stability.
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
# FEATURE, BREADTH & REGIME PRECOMPUTATION (STRICTLY ZERO LOOKAHEAD)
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
            "ret60": float((nf_c[i] / nf_c[i - 60] - 1.0) * 100.0),
            "breadth_50": 0.5,
            "breadth_100": 0.5,
        }

    panel: Dict[str, Dict[str, Dict[str, float]]] = {}
    b50_cnt: Dict[str, List[int]] = {}
    b100_cnt: Dict[str, List[int]] = {}

    for sym, rows in stocks_data.items():
        if len(rows) < 130:
            continue
        sec = SECTOR_MAP.get(sym, "OTHER")
        ds = [r[0] for r in rows]
        op = np.array([float(r[1]) for r in rows], dtype=float)
        hi = np.array([float(r[2]) for r in rows], dtype=float)
        lo = np.array([float(r[3]) for r in rows], dtype=float)
        cl = np.array([float(r[4]) for r in rows], dtype=float)

        sma20 = rolling_mean(cl, 20)
        sma50 = rolling_mean(cl, 50)
        sma100 = rolling_mean(cl, 100)

        prev_c = np.roll(cl, 1)
        prev_c[0] = cl[0]
        tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev_c), np.abs(lo - prev_c)))
        atr14 = rolling_mean(tr, 14)
        daily_rets = np.zeros(len(cl))
        daily_rets[1:] = (cl[1:] / np.maximum(cl[:-1], 1e-9)) - 1.0

        for i in range(120, len(ds)):
            d = ds[i]
            if d not in regimes:
                continue
            c = cl[i]
            pc = cl[i - 1]
            if c <= 50.0 or pc <= 0.0 or np.isnan(sma100[i]):
                continue
            ret60 = (c / cl[i - 60] - 1.0) * 100.0
            ret120 = (c / cl[i - 120] - 1.0) * 100.0
            ret120_skip10 = (cl[i - 10] / cl[i - 120] - 1.0) * 100.0
            ret120_skip20 = (cl[i - 20] / cl[i - 120] - 1.0) * 100.0
            ret60_skip10 = (cl[i - 10] / cl[i - 60] - 1.0) * 100.0
            atr_pct = (atr14[i] / c) * 100.0

            # Frog-in-the-pan / trend smoothness over 60d (pos_days fraction & ER60)
            win_r = daily_rets[i - 59 : i + 1]
            pos_frac60 = float(np.mean(win_r > 0))
            er60 = abs(cl[i] - cl[i - 60]) / (float(np.abs(np.diff(cl[i - 60 : i + 1])).sum()) + 1e-9)
            dd_from_120hi = (float(np.max(hi[i - 119 : i + 1])) - c) / float(np.max(hi[i - 119 : i + 1])) * 100.0

            panel.setdefault(d, {})[sym] = {
                "o": float(op[i]),
                "h": float(hi[i]),
                "l": float(lo[i]),
                "c": float(c),
                "sma20": float(sma20[i]),
                "sma50": float(sma50[i]),
                "sma100": float(sma100[i]),
                "atr14": float(atr14[i]),
                "atr_pct": float(atr_pct),
                "ret60": float(ret60),
                "ret120": float(ret120),
                "ret120_skip10": float(ret120_skip10),
                "ret120_skip20": float(ret120_skip20),
                "ret60_skip10": float(ret60_skip10),
                "pos_frac60": pos_frac60,
                "er60": float(er60),
                "dd_from_120hi": float(dd_from_120hi),
                "sec": sec,
            }
            c50 = b50_cnt.setdefault(d, [0, 0])
            c50[0] += int(c > sma50[i])
            c50[1] += 1
            c100 = b100_cnt.setdefault(d, [0, 0])
            c100[0] += int(c > sma100[i])
            c100[1] += 1

    for d in regimes:
        if d in b50_cnt and b50_cnt[d][1] > 0:
            regimes[d]["breadth_50"] = b50_cnt[d][0] / b50_cnt[d][1]
        if d in b100_cnt and b100_cnt[d][1] > 0:
            regimes[d]["breadth_100"] = b100_cnt[d][0] / b100_cnt[d][1]

    all_dates = sorted(d for d in panel.keys() if len(panel[d]) >= 50)
    if len(all_dates) > 756:
        all_dates = all_dates[-756:]
    return all_dates, regimes, panel


# ---------------------------------------------------------------------------
# P2-FAMILY ROTATION SIMULATOR (STRICT ZERO LOOKAHEAD & S1 CASH HANDOFF)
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
        "year": pos["entry_date"][:4], "qty": qty, "entry_px": en_px, "exit_px": exit_px,
        "gross": gross, "cost": cost, "net": net,
        "hold_days": pos["hold_days"], "reason": reason, "regime": pos["regime"],
    }
    return t, proceeds


def simulate_p2_variant(
    name: str,
    dates: List[str],
    regimes: Dict[str, Dict[str, Any]],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    score_fn,
    rebal_every: int = 21,
    max_slots: int = 3,
    rank_buffer: int = 8,
    exit_ma_key: str = "sma100",
    hard_sl_pct: float = 0.12,
    trail_dd_pct: float = 0.0,
    min_breadth_entry: float = 0.0,
    min_breadth_hold: float = 0.0,
    bull_entry_only: bool = False,
    reentry_cooldown_after_bear: int = 0,
    inv_vol_weight: bool = False,
) -> Dict[str, Any]:
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    trades: List[Dict[str, Any]] = []
    eq_curve: List[Tuple[str, float]] = []
    days_since_bear = 999
    last_rebal_idx = -999

    for idx, d in enumerate(dates):
        reg_info = regimes[d]
        reg = reg_info["regime"]
        b50 = reg_info["breadth_50"]
        bars = panel[d]

        if reg == "BEAR_ACTIVE":
            days_since_bear = 0
        else:
            days_since_bear += 1

        # 1) Daily Risk Checks + Mandatory BEAR_ACTIVE Cash Handoff for Live S1
        for sym in list(positions.keys()):
            pos = positions[sym]
            b = bars.get(sym)
            if not b:
                continue
            pos["hold_days"] += 1

            # Fixed or trailing stop checked against intraday low (using prior-day peak -> zero lookahead)
            sl_px = pos["entry_px"] * (1.0 - hard_sl_pct) if hard_sl_pct > 0 else 0.0
            if trail_dd_pct > 0:
                sl_px = max(sl_px, pos["peak_c"] * (1.0 - trail_dd_pct))
            if sl_px > 0 and b["l"] <= sl_px:
                t, proc = _finalize_trade(positions.pop(sym), d, min(b["o"], sl_px), "STOP_LOSS")
                cash += proc
                trades.append(t)
                continue

            if reg == "BEAR_ACTIVE":
                t, proc = _finalize_trade(positions.pop(sym), d, b["c"], "BEAR_HANDOFF")
                cash += proc
                trades.append(t)
                continue

            # Update peak at EOD for next day's trailing stop
            pos["peak_c"] = max(pos["peak_c"], b["c"])

        # 2) Scheduled Rebalance (or fresh post-bear deployment once cooldown cleared)
        is_rebal_day = (idx % rebal_every == 0)
        post_bear_deploy = (
            reentry_cooldown_after_bear > 0
            and len(positions) == 0
            and days_since_bear == reentry_cooldown_after_bear
            and (idx - last_rebal_idx) >= 5
        )
        if (is_rebal_day or post_bear_deploy) and (idx < len(dates) - 1) and reg != "BEAR_ACTIVE":
            last_rebal_idx = idx
            # Breadth collapse defensive exit
            if min_breadth_hold > 0 and b50 < min_breadth_hold:
                for sym in list(positions.keys()):
                    b = bars.get(sym)
                    if b:
                        t, proc = _finalize_trade(positions.pop(sym), d, b["c"], "BREADTH_EXIT")
                        cash += proc
                        trades.append(t)
            else:
                ranked = score_fn(bars)
                top_buffer_set = {s for s, _ in ranked[:rank_buffer]}

                # Exit holdings that broke trend MA or fell outside rank buffer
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

                # Entry permission checks (never enter during bear cooldown or stealth breadth collapse)
                can_enter = (
                    days_since_bear >= reentry_cooldown_after_bear
                    and (b50 >= min_breadth_entry)
                    and ((not bull_entry_only) or reg == "BULL_TREND")
                )
                if can_enter and len(positions) < max_slots:
                    used_secs = {bars[s]["sec"] for s in positions if s in bars}
                    chosen = []
                    for sym, _ in ranked:
                        if len(positions) + len(chosen) >= max_slots:
                            break
                        if sym in positions:
                            continue
                        b = bars[sym]
                        if b["sec"] in used_secs:
                            continue
                        used_secs.add(b["sec"])
                        chosen.append(sym)

                    if chosen:
                        cur_eq = cash + sum(p["qty"] * bars.get(s, {"c": p["entry_px"]})["c"] for s, p in positions.items())
                        if inv_vol_weight:
                            inv_vs = [1.0 / max(1.0, bars[s]["atr_pct"]) for s in chosen]
                            w_sum = sum(inv_vs)
                            weights = [iv / w_sum for iv in inv_vs]
                            open_frac = len(chosen) / float(max_slots)
                            budget = min(cash * 0.99, cur_eq * open_frac)
                            allocs = [budget * w for w in weights]
                        else:
                            allocs = [min(cash * 0.99, cur_eq / float(max_slots)) for _ in chosen]

                        for sym, alloc in zip(chosen, allocs):
                            b = bars[sym]
                            eff_alloc = min(cash * 0.99, alloc)
                            qty = int(eff_alloc / b["c"])
                            if qty < 1:
                                continue
                            cash -= qty * b["c"]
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


def summarize_metrics(
    name: str,
    dates: List[str],
    trades: List[Dict[str, Any]],
    eq_curve: List[Tuple[str, float]],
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

    # Year-by-year net PnL & trade count
    years = sorted({d[:4] for d in dates})
    yr_stats = {}
    for y in years:
        yt = [t for t in trades if t["year"] == y]
        yr_stats[y] = {"n": len(yt), "net": round(sum(t["net"] for t in yt), 0)}

    # Exit reason breakdown
    ex_reasons: Dict[str, Dict[str, float]] = {}
    for t in trades:
        r = t["reason"]
        ex_reasons.setdefault(r, {"n": 0, "net": 0.0})
        ex_reasons[r]["n"] += 1
        ex_reasons[r]["net"] += t["net"]

    full = calc(trades)
    oos = calc([t for t in trades if t["entry_date"] >= split_date])
    ret_pct = (float(eq_vals[-1]) / START_CAPITAL - 1.0) * 100.0
    calmar = (ret_pct / 3.0) / max(1.0, abs(max_dd))

    passed = (
        full["n"] >= 18
        and full["net"] > 0
        and full["pf"] >= 1.40
        and oos["n"] >= 5
        and oos["net"] > 0
        and oos["pf"] >= 1.25
        and abs(max_dd) <= 18.0
    )

    return {
        "name": name, "split_date": split_date, "final_eq": round(float(eq_vals[-1]), 1),
        "ret_pct": round(ret_pct, 2), "max_dd": round(max_dd, 2), "calmar": round(calmar, 2),
        "full": full, "oos": oos, "passed": passed,
        "yr_stats": yr_stats, "ex_reasons": ex_reasons, "trades": trades,
    }


def run_tournament_v3(nifty_rows: List[List[Any]], stocks_data: Dict[str, List[List[Any]]]) -> List[Dict[str, Any]]:
    dates, regimes, panel = prepare_market_panel(nifty_rows, stocks_data)
    log(f"[DATASET v3] {dates[0]} -> {dates[-1]} ({len(dates)}d) | Split OOS >= {dates[int(len(dates)*0.667)]}")

    # Scoring functions (all strictly causal, zero lookahead)
    def score_p2_base(bars):
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma100"] and b["ret120"] > 5.0 and b["ret60"] > 0.0 and b["atr_pct"] > 0.5:
                sc = (0.55 * b["ret120"] + 0.45 * b["ret60"]) / b["atr_pct"]
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    def score_skip10_mom(bars):
        # Classic Jegadeesh-Titman short-term reversal skip (ignore last 10 trading days spike)
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma100"] and b["ret120_skip10"] > 5.0 and b["ret60_skip10"] > 0.0 and b["atr_pct"] > 0.5:
                sc = (0.60 * b["ret120_skip10"] + 0.40 * b["ret60_skip10"]) / b["atr_pct"]
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    def score_quality_fip(bars):
        # Frog-in-the-Pan Quality Momentum: smooth steady winners beat noisy lottery spikes
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma100"] and b["ret120"] > 5.0 and b["ret60"] > 0.0 and b["dd_from_120hi"] <= 12.0:
                smooth = 0.5 + b["pos_frac60"] + b["er60"]
                sc = ((0.55 * b["ret120"] + 0.45 * b["ret60"]) / max(0.8, b["atr_pct"])) * smooth
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    def score_skip10_quality(bars):
        out = []
        for s, b in bars.items():
            if b["c"] > b["sma100"] and b["ret120_skip10"] > 5.0 and b["ret60"] > 0.0 and b["dd_from_120hi"] <= 12.0:
                smooth = 0.5 + b["pos_frac60"] + b["er60"]
                sc = ((0.60 * b["ret120_skip10"] + 0.40 * b["ret60_skip10"]) / max(0.8, b["atr_pct"])) * smooth
                out.append((s, sc))
        return sorted(out, key=lambda x: -x[1])

    results = [
        simulate_p2_variant(
            "M0_P2_BASELINE", dates, regimes, panel,
            score_fn=score_p2_base, rebal_every=21, max_slots=3, rank_buffer=8,
            exit_ma_key="sma100", hard_sl_pct=0.12,
        ),
        simulate_p2_variant(
            "M1_P2_SKIP10D_MOM", dates, regimes, panel,
            score_fn=score_skip10_mom, rebal_every=21, max_slots=3, rank_buffer=8,
            exit_ma_key="sma100", hard_sl_pct=0.12,
        ),
        simulate_p2_variant(
            "M2_P2_BREADTH_45", dates, regimes, panel,
            score_fn=score_p2_base, rebal_every=21, max_slots=3, rank_buffer=8,
            exit_ma_key="sma100", hard_sl_pct=0.12, min_breadth_entry=0.45, min_breadth_hold=0.30,
        ),
        simulate_p2_variant(
            "M3_P2_QUALITY_FIP", dates, regimes, panel,
            score_fn=score_quality_fip, rebal_every=21, max_slots=3, rank_buffer=8,
            exit_ma_key="sma100", hard_sl_pct=0.12,
        ),
        simulate_p2_variant(
            "M4_P2_BULL_EN_HOLD", dates, regimes, panel,
            score_fn=score_p2_base, rebal_every=21, max_slots=3, rank_buffer=10,
            exit_ma_key="sma100", hard_sl_pct=0.12, bull_entry_only=True,
        ),
        simulate_p2_variant(
            "M5_P2_TOP4_INVVOL", dates, regimes, panel,
            score_fn=score_p2_base, rebal_every=21, max_slots=4, rank_buffer=12,
            exit_ma_key="sma100", hard_sl_pct=0.12, inv_vol_weight=True,
        ),
        simulate_p2_variant(
            "M6_P2_TRAIL10_CD3", dates, regimes, panel,
            score_fn=score_p2_base, rebal_every=21, max_slots=3, rank_buffer=10,
            exit_ma_key="sma100", hard_sl_pct=0.10, trail_dd_pct=0.10, reentry_cooldown_after_bear=3,
        ),
        simulate_p2_variant(
            "M7_P2_COMBO_INST", dates, regimes, panel,
            score_fn=score_skip10_quality, rebal_every=21, max_slots=3, rank_buffer=10,
            exit_ma_key="sma100", hard_sl_pct=0.10, min_breadth_entry=0.45,
            min_breadth_hold=0.30, reentry_cooldown_after_bear=3, inv_vol_weight=True,
        ),
    ]

    results.sort(key=lambda r: (r["passed"], r["oos"]["pf"], r["ret_pct"]), reverse=True)
    return results


def format_report_v3(results: List[Dict[str, Any]]) -> Tuple[str, str]:
    header = (
        f"=== ALL-WEATHER PHASE 1A-v3: P2 MONTHLY MOMENTUM DEEP-DIVE (Rs {START_CAPITAL:,.0f} CNC Net) ===\n"
        f"{'Model':<20} | {'St':<4} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Calm':>4} | {'Trd':>3} | "
        f"{'Hold':>4} | {'WR%':>5} | {'PF':>5} | {'OOS_N':>5} | {'OOS_PF':>6} | {'OOS_Rs':>7} | {'Cost':>5}"
    )
    sep = "-" * len(header.splitlines()[-1])
    lines = [header, sep]
    tg_lines = [f"🏆 <b>PHASE 1A-v3: P2 MOMENTUM DEEP-DIVE</b>\nCap: ₹{START_CAPITAL:,.0f} | 100% Cash on BEAR_ACTIVE"]

    for r in results:
        st = "PASS" if r["passed"] else "FAIL"
        f_s, o_s = r["full"], r["oos"]
        lines.append(
            f"{r['name']:<20} | {st:<4} | {f_s['net']:>+7.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | "
            f"{r['calmar']:>4.2f} | {f_s['n']:>3d} | {f_s['avg_hold']:>3.0f}d | {f_s['wr']:>4.1f}% | {f_s['pf']:>5.2f} | "
            f"{o_s['n']:>5d} | {o_s['pf']:>6.2f} | {o_s['net']:>+7.0f} | {f_s['cost']:>5.0f}"
        )
        icon = "✅" if r["passed"] else "❌"
        yrs = " ".join(f"{y}:{v['net']:+.0f}" for y, v in sorted(r["yr_stats"].items()))
        tg_lines.append(
            f"{icon} <b>{r['name']}</b>: {r['ret_pct']:+.1f}% (₹{f_s['net']:+.0f}) | "
            f"PF {f_s['pf']:.2f} | OOS {o_s['pf']:.2f} (₹{o_s['net']:+.0f}) | DD {r['max_dd']:.1f}%\n"
            f"   <i>Years: {yrs}</i>"
        )

    lines.append(sep)
    lines.append("\n--- YEAR-BY-YEAR & EXIT-REASON FORENSICS (TOP 4 MODELS) ---")
    for r in results[:4]:
        yrs = " | ".join(f"{y}: Rs {v['net']:+.0f} ({v['n']}t)" for y, v in sorted(r["yr_stats"].items()))
        exs = " | ".join(f"{k}:{int(v['n'])}t(Rs {v['net']:+.0f})" for k, v in sorted(r["ex_reasons"].items()))
        lines.append(f"{r['name']}:")
        lines.append(f"  Yearly -> {yrs}")
        lines.append(f"  Exits  -> {exs}")

    return "\n".join(lines), "\n".join(tg_lines)


def run_selftest() -> None:
    log("=== RUNNING PHASE 1A-v3 OFFLINE SELF-TEST ===")
    rng = np.random.default_rng(11)
    n_days = 880
    cur = datetime(2023, 3, 1, tzinfo=IST)
    dates = []
    while len(dates) < n_days:
        if cur.weekday() < 5:
            dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)

    nf_rows = []
    px = 19000.0
    for i, d in enumerate(dates):
        mu, sig = (0.0008, 0.008) if i < 360 else ((-0.0016, 0.011) if i < 510 else (0.0005, 0.0085))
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
        alpha = 0.0007 if k < 10 else -0.0001
        rows = []
        for i, d in enumerate(dates):
            nf_r = (nf_rows[i][4] / nf_rows[i - 1][4] - 1.0) if i > 0 else 0.0
            r = 1.05 * nf_r + alpha + rng.normal(0, 0.012)
            o = s_px * (1.0 + rng.normal(0, 0.002))
            c = max(50.0, s_px * (1.0 + r))
            h = max(o, c) * (1.0 + abs(rng.normal(0, 0.007)))
            l = min(o, c) * (1.0 - abs(rng.normal(0, 0.007)))
            v = float(rng.lognormal(12.0, 0.5))
            rows.append([d, o, h, l, c, v])
            s_px = c
        stocks_data[sym] = rows

    results = run_tournament_v3(nf_rows, stocks_data)
    rep, _ = format_report_v3(results)
    print(rep)
    assert len(results) == 8
    for r in results:
        for t in r["trades"]:
            assert t["regime"] != "BEAR_ACTIVE", f"BEAR_ACTIVE leak in {r['name']}!"
    log("=== PHASE 1A-v3 SELF-TEST PASSED (8 models, zero BEAR_ACTIVE leaks) ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="All-Weather Phase 1A-v3: P2 Monthly Momentum Deep-Dive")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--refresh-data", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        run_selftest()
        sys.exit(0)

    nifty_rows, stocks_data = load_or_fetch_daily_dataset(force_refresh=args.refresh_data)
    results = run_tournament_v3(nifty_rows, stocks_data)
    rep_txt, tg_txt = format_report_v3(results)
    print("\n" + rep_txt + "\n", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = now_ist().strftime("%Y%m%d_%H%M")
    (REPORT_DIR / f"all_weather_phase1a_v3_{ts_tag}.txt").write_text(rep_txt, encoding="utf-8")
    summary_json = [{k: v for k, v in r.items() if k not in ("trades",)} for r in results]
    (REPORT_DIR / "latest_summary_v3.json").write_text(json.dumps(summary_json, indent=2), encoding="utf-8")
    send_telegram(tg_txt)
