#!/usr/bin/env python3
"""
ALL-WEATHER PROFIT MACHINE — Track 2 (Phase 1B-v2): 5m MIS Deep-Dive & CHOP Short Discovery
===========================================================================================
Phase 1B-v1 Forensic Findings (195 trading days: 2026-03-09 -> 2026-12-22, 122 stocks cached):
  - B2a_ORB15_RS_BULL was the ONLY net-positive model (+Rs 970, +3.6%, MaxDD -4.6%,
    WR 50.0%, PF 1.38, OOS +Rs 215 / PF 1.11) on just 51 BULL_TREND days!
  - Tight-SL models (B2b, B2c, C2a) were destroyed by MIS Cost-to-Risk ratio:
    Rs 75-81 round-trip cost on Rs 324 risk (25% of 1R lost to friction per trade!).
  - C2b_OPEN_FADE_CHOP had 60% WR & -3.0% DD (small sample, slightly negative after cost).
  - CHOP_SIDEWAYS (73 days) was never tested for S1-style Weak-Sector SHORT breakdowns!

Phase 1B-v2 runs in ~5 seconds with ZERO FYERS API calls using the saved `bt_5m_cache/`
(ensure `refresh_data` is FALSE!) and tests 8 targeted models + full side/regime forensics.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import requests

IST = timezone(timedelta(hours=5, minutes=30))
START_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")
MIS_LEVERAGE = float(os.getenv("MIS_LEVERAGE", "4.5") or "4.5")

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


def load_npz(path: Path) -> np.ndarray:
    d = np.load(path)
    ts = d["ts"].astype(np.float64).reshape(-1, 1)
    ohlcv = d["ohlcv"].astype(np.float64)
    return np.hstack([ts, ohlcv])


def load_cached_5m() -> Tuple[np.ndarray, np.ndarray, Dict[str, np.ndarray]]:
    nf_d_f = CACHE_5M_DIR / "NIFTY50_D.npz"
    nf_5m_f = CACHE_5M_DIR / "NIFTY50_5M.npz"
    if not (nf_d_f.exists() and nf_5m_f.exists()):
        raise RuntimeError(f"5m cache missing at {CACHE_5M_DIR}/! Ensure refresh_data=false and cache exists.")
    nf_d = load_npz(nf_d_f)
    nf_5m = load_npz(nf_5m_f)
    stocks: Dict[str, np.ndarray] = {}
    for sym in SECTOR_MAP:
        f = CACHE_5M_DIR / f"{sym}_5M.npz"
        if f.exists():
            try:
                arr = load_npz(f)
                if len(arr) >= 2000:
                    stocks[sym] = arr
            except Exception:
                pass
    nf_min = datetime.fromtimestamp(int(nf_5m[0, 0]), tz=IST).strftime("%Y-%m-%d")
    nf_max = datetime.fromtimestamp(int(nf_5m[-1, 0]), tz=IST).strftime("%Y-%m-%d")
    st_mins = sorted(datetime.fromtimestamp(int(a[0, 0]), tz=IST).strftime("%Y-%m-%d") for a in stocks.values())
    med_min = st_mins[len(st_mins) // 2] if st_mins else "N/A"
    log(f"[FAST 5M CACHE HIT] NiftyD({len(nf_d)}) | Nifty5m({nf_min}..{nf_max}) | {len(stocks)} stocks (median start {med_min}) | 0 API calls!")
    return nf_d, nf_5m, stocks


def build_daily_regimes(nf_d: np.ndarray) -> Dict[str, str]:
    """Strictly causal T-1 regime map (day `d` uses EOD <= `d-1`)."""
    dates = [datetime.fromtimestamp(int(r[0]), tz=IST).strftime("%Y-%m-%d") for r in nf_d]
    cl = nf_d[:, 4]
    out: Dict[str, str] = {}
    for i in range(51, len(dates)):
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


def slice_by_day(arr: np.ndarray) -> Dict[str, Dict[str, Any]]:
    if len(arr) == 0:
        return {}
    ist_ts = arr[:, 0].astype(np.int64) + 19800
    day_ids = ist_ts // 86400
    sec_in_day = ist_ts % 86400
    hhmm = ((sec_in_day // 3600) * 100 + ((sec_in_day % 3600) // 60)).astype(np.int32)

    mask = (hhmm >= 915) & (hhmm <= 1525)
    arr, day_ids, hhmm = arr[mask], day_ids[mask], hhmm[mask]
    if len(arr) == 0:
        return {}

    uniq_days, start_idxs = np.unique(day_ids, return_index=True)
    out: Dict[str, Dict[str, Any]] = {}
    prev_close = np.nan
    or5_v_hist: List[float] = []
    or15_v_hist: List[float] = []

    for k, _ in enumerate(uniq_days):
        s_i = int(start_idxs[k])
        e_i = int(start_idxs[k + 1]) if (k + 1 < len(uniq_days)) else len(arr)
        sub, hm = arr[s_i:e_i], hhmm[s_i:e_i]
        if len(sub) < 30:
            continue
        d_str = datetime.fromtimestamp(int(sub[0, 0]), tz=IST).strftime("%Y-%m-%d")
        o, h, l, c, v = sub[:, 1], sub[:, 2], sub[:, 3], sub[:, 4], sub[:, 5]
        tp = (h + l + c) / 3.0
        cum_v = np.cumsum(v)
        vwap = np.where(cum_v > 0, np.cumsum(tp * v) / np.maximum(cum_v, 1e-9), c)

        tr = h - l
        tr[1:] = np.maximum(tr[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
        cs_tr = np.cumsum(np.insert(tr, 0, 0.0))
        atr14 = np.array([(cs_tr[j + 1] - cs_tr[max(0, j + 1 - 14)]) / float(min(j + 1, 14)) for j in range(len(tr))])

        or5_v = float(v[0])
        or15_v = float(v[:3].sum())
        avg_or5 = float(np.mean(or5_v_hist[-10:])) if len(or5_v_hist) >= 5 else np.nan
        avg_or15 = float(np.mean(or15_v_hist[-10:])) if len(or15_v_hist) >= 5 else np.nan
        rvol5 = (or5_v / avg_or5) if (not np.isnan(avg_or5) and avg_or5 > 0) else 1.0
        rvol15 = (or15_v / avg_or15) if (not np.isnan(avg_or15) and avg_or15 > 0) else 1.0

        out[d_str] = {
            "hm": hm, "o": o, "h": h, "l": l, "c": c, "v": v,
            "vwap": vwap, "atr14": atr14,
            "prev_c": float(prev_close) if not np.isnan(prev_close) else float(o[0]),
            "rvol5": float(rvol5), "rvol15": float(rvol15),
        }
        prev_close = float(c[-1])
        if or5_v > 0:
            or5_v_hist.append(or5_v)
        if or15_v > 0:
            or15_v_hist.append(or15_v)

    return out


def mis_roundtrip_cost(entry_val: float, exit_val: float, side: str) -> float:
    brok = min(20.0, 0.0003 * entry_val) + min(20.0, 0.0003 * exit_val)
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
    day_data: Dict[str, Any],
    entry_bar: int,
    side: str,
    sl_px: float,
    target_px: Optional[float],
    be_trigger_r: float = 0.0,
    min_sl_pct: float = 0.0025,
    max_sl_pct: float = 0.035,
    exit_hm: int = 1500,
) -> Optional[Dict[str, Any]]:
    hm = day_data["hm"]
    o, h, l, c = day_data["o"], day_data["h"], day_data["l"], day_data["c"]
    if entry_bar >= len(hm) - 1 or hm[entry_bar] >= exit_hm:
        return None
    en_px = float(o[entry_bar])
    if en_px <= 50.0:
        return None
    risk = (en_px - sl_px) if side == "LONG" else (sl_px - en_px)
    sl_pct = risk / en_px
    if risk <= 0 or sl_pct < min_sl_pct or sl_pct > max_sl_pct:
        return None

    cur_sl = sl_px
    be_armed = False
    for j in range(entry_bar, len(hm)):
        if hm[j] >= exit_hm:
            return {"en_px": en_px, "ex_px": float(o[j]), "risk": risk, "reason": "EOD_1500"}
        if side == "LONG":
            if l[j] <= cur_sl:
                fill = min(float(o[j]), cur_sl) if j > entry_bar else cur_sl
                return {"en_px": en_px, "ex_px": fill, "risk": risk, "reason": "BE_SL" if be_armed else "STOP_LOSS"}
            if target_px is not None and h[j] >= target_px:
                return {"en_px": en_px, "ex_px": float(target_px), "risk": risk, "reason": "TARGET"}
            if be_trigger_r > 0 and (not be_armed) and h[j] >= (en_px + be_trigger_r * risk):
                cur_sl = en_px
                be_armed = True
        else:
            if h[j] >= cur_sl:
                fill = max(float(o[j]), cur_sl) if j > entry_bar else cur_sl
                return {"en_px": en_px, "ex_px": fill, "risk": risk, "reason": "BE_SL" if be_armed else "STOP_LOSS"}
            if target_px is not None and l[j] <= target_px:
                return {"en_px": en_px, "ex_px": float(target_px), "risk": risk, "reason": "TARGET"}
            if be_trigger_r > 0 and (not be_armed) and l[j] <= (en_px - be_trigger_r * risk):
                cur_sl = en_px
                be_armed = True

    return {"en_px": en_px, "ex_px": float(c[-1]), "risk": risk, "reason": "EOD_LAST"}


def run_phase1b_v2(nf_d: np.ndarray, nf_5m: np.ndarray, stocks_5m: Dict[str, np.ndarray]) -> Tuple[str, str]:
    regimes = build_daily_regimes(nf_d)
    nf_days = slice_by_day(nf_5m)
    sym_days = {s: slice_by_day(arr) for s, arr in stocks_5m.items()}

    all_dates = sorted(
        d for d in nf_days.keys()
        if d in regimes and sum(1 for s in sym_days if d in sym_days[s]) >= min(40, max(10, len(sym_days) // 2))
    )
    reg_cnts: Dict[str, int] = {}
    for d in all_dates:
        reg_cnts[regimes[d]] = reg_cnts.get(regimes[d], 0) + 1
    log(
        f"[5M v2 DATASET] {all_dates[0]} -> {all_dates[-1]} ({len(all_dates)}d, {len(sym_days)} stocks) | "
        + " | ".join(f"{k}:{v}d" for k, v in sorted(reg_cnts.items()))
    )

    model_cfgs = [
        ("V1_B2a_BASE_1.2R",     0.012, 2, 0.0025),
        ("V2_B2a_BULL_OPT_2R",   0.020, 2, 0.0060),
        ("V3_ORB15_LONG_B+C",    0.020, 2, 0.0060),
        ("V4_CHOP_SHORT_S1LITE", 0.020, 2, 0.0060),
        ("V5_CHOP_SHORT_EARLY",  0.020, 2, 0.0060),
        ("V6_DUAL_ORB15_B+C",    0.020, 2, 0.0060),
        ("V7_CHOP_FADE_2R",      0.020, 2, 0.0060),
        ("V8_BULL_ORB5_EARLY",   0.020, 2, 0.0060),
    ]
    model_names = [c[0] for c in model_cfgs]
    cfg_map = {c[0]: c for c in model_cfgs}
    eq = {m: START_CAPITAL for m in model_names}
    peak = {m: START_CAPITAL for m in model_names}
    maxdd = {m: 0.0 for m in model_names}
    trades: Dict[str, List[Dict[str, Any]]] = {m: [] for m in model_names}

    def run_day_slot(m: str, d: str, reg: str, cands: List[Tuple[float, str, str, int, float, Optional[float], float]]) -> None:
        if not cands:
            return
        _, risk_pct, max_slots, min_sl_pct = cfg_map[m]
        cands.sort(key=lambda x: -x[0])
        used_secs = set()
        taken = 0
        day_eq = eq[m]
        for _, sym, side, en_bar, sl_px, tgt_px, be_r in cands:
            if taken >= max_slots:
                break
            sec = SECTOR_MAP.get(sym, "OTHER")
            if sec in used_secs:
                continue
            sim = simulate_trade_path(sym_days[sym][d], en_bar, side, sl_px, tgt_px, be_trigger_r=be_r, min_sl_pct=min_sl_pct)
            if sim is None:
                continue
            en_px, ex_px, risk = sim["en_px"], sim["ex_px"], sim["risk"]
            qty = min(int((day_eq * risk_pct) / risk), int(((day_eq / float(max_slots)) * MIS_LEVERAGE) / en_px))
            if qty < 1:
                continue
            en_val, ex_val = qty * en_px, qty * ex_px
            gross = ((ex_px - en_px) if side == "LONG" else (en_px - ex_px)) * qty
            cost = mis_roundtrip_cost(en_val, ex_val, side)
            net = gross - cost
            eq[m] += net
            peak[m] = max(peak[m], eq[m])
            maxdd[m] = min(maxdd[m], (eq[m] - peak[m]) / peak[m] * 100.0)
            trades[m].append({
                "date": d, "reg": reg, "sym": sym, "side": side,
                "en_px": en_px, "ex_px": ex_px, "qty": qty,
                "gross": gross, "cost": cost, "net": net, "reason": sim["reason"],
            })
            used_secs.add(sec)
            taken += 1

    for d in all_dates:
        reg = regimes[d]
        if reg == "BEAR_ACTIVE":
            continue  # 100% reserved for LIVE S1

        nfd = nf_days[d]
        nf_hm, nf_pc = nfd["hm"], nfd["prev_c"]
        if nf_pc <= 0 or len(nf_hm) < 35:
            continue
        nf_ret_920 = (float(nfd["c"][0]) / nf_pc - 1.0) * 100.0
        nf_ret_930 = (float(nfd["c"][min(2, len(nf_hm) - 1)]) / nf_pc - 1.0) * 100.0

        active_syms = [s for s in sym_days if d in sym_days[s] and len(sym_days[s][d]["hm"]) >= 35]

        sec_g5: Dict[str, List[int]] = {}
        sec_r5: Dict[str, List[int]] = {}
        sec_g15: Dict[str, List[int]] = {}
        sec_r15: Dict[str, List[int]] = {}
        for s in active_syms:
            sd = sym_days[s][d]
            sec = SECTOR_MAP.get(s, "OTHER")
            c0, o0, pc, c2 = sd["c"][0], sd["o"][0], sd["prev_c"], sd["c"][2]
            g5 = sec_g5.setdefault(sec, [0, 0]); g5[0] += int(c0 > pc and c0 > o0); g5[1] += 1
            r5 = sec_r5.setdefault(sec, [0, 0]); r5[0] += int(c0 < pc and c0 < o0); r5[1] += 1
            g15 = sec_g15.setdefault(sec, [0, 0]); g15[0] += int(c2 > pc and c2 > o0); g15[1] += 1
            r15 = sec_r15.setdefault(sec, [0, 0]); r15[0] += int(c2 < pc and c2 < o0); r15[1] += 1

        sb_g5 = {k: (v[0] / v[1] if v[1] >= 3 else 0.0) for k, v in sec_g5.items()}
        sb_r5 = {k: (v[0] / v[1] if v[1] >= 3 else 0.0) for k, v in sec_r5.items()}
        sb_g15 = {k: (v[0] / v[1] if v[1] >= 3 else 0.0) for k, v in sec_g15.items()}
        sb_r15 = {k: (v[0] / v[1] if v[1] >= 3 else 0.0) for k, v in sec_r15.items()}

        buckets: Dict[str, List] = {m: [] for m in model_names}

        for s in active_syms:
            sd = sym_days[s][d]
            hm, o, h, l, c, vwap, atr = sd["hm"], sd["o"], sd["h"], sd["l"], sd["c"], sd["vwap"], sd["atr14"]
            pc = sd["prev_c"]
            if pc <= 50.0:
                continue
            sec = SECTOR_MAP.get(s, "OTHER")
            gap_pct = (o[0] / pc - 1.0) * 100.0
            or5_h, or5_l = float(h[0]), float(l[0])
            or15_h, or15_l = float(np.max(h[:3])), float(np.min(l[:3]))
            rvol5, rvol15 = sd["rvol5"], sd["rvol15"]

            # --- V1 & V2: B2a_ORB15_RS_BULL ---
            if reg == "BULL_TREND" and nf_ret_930 > 0.05 and (0.2 <= gap_pct <= 2.5) and sb_g15.get(sec, 0.0) >= 0.60 and rvol15 >= 1.4:
                for j in range(3, min(len(hm) - 1, 25)):
                    st_ret = (c[j] / pc - 1.0) * 100.0
                    if c[j] > or15_h and c[j] > vwap[j] and (st_ret - nf_ret_930) >= 0.5:
                        sl = max(or15_l, c[j] - 1.8 * atr[j])
                        sc = rvol15 * (st_ret - nf_ret_930)
                        buckets["V1_B2a_BASE_1.2R"].append((sc, s, "LONG", j + 1, float(sl), None, 1.5))
                        if j <= 21:
                            buckets["V2_B2a_BULL_OPT_2R"].append((sc, s, "LONG", j + 1, float(sl), None, 1.5))
                        break

            # --- V3 & V6 (Long Leg): ORB15_RS Long in BULL + Green-Nifty CHOP ---
            if (reg == "BULL_TREND" and nf_ret_930 > 0.05) or (reg == "CHOP_SIDEWAYS" and nf_ret_930 > 0.15):
                if (0.2 <= gap_pct <= 2.5) and sb_g15.get(sec, 0.0) >= 0.65 and rvol15 >= 1.4:
                    for j in range(3, min(len(hm) - 1, 22)):
                        st_ret = (c[j] / pc - 1.0) * 100.0
                        if c[j] > or15_h and c[j] > vwap[j] and (st_ret - nf_ret_930) >= 0.55:
                            sl = max(or15_l, c[j] - 1.8 * atr[j])
                            sc = rvol15 * (st_ret - nf_ret_930)
                            buckets["V3_ORB15_LONG_B+C"].append((sc, s, "LONG", j + 1, float(sl), None, 1.5))
                            buckets["V6_DUAL_ORB15_B+C"].append((sc, s, "LONG", j + 1, float(sl), None, 1.5))
                            break

            # --- V4 & V6 (Short Leg): S1-Lite Weak-Sector OR15 Short in CHOP ---
            if reg == "CHOP_SIDEWAYS" and nf_ret_930 < -0.15 and (-2.5 <= gap_pct <= -0.1) and sb_r15.get(sec, 0.0) >= 0.65 and rvol15 >= 1.4:
                for j in range(3, min(len(hm) - 1, 22)):
                    st_ret = (c[j] / pc - 1.0) * 100.0
                    if c[j] < or15_l and c[j] < vwap[j] and (st_ret - nf_ret_930) <= -0.55:
                        sl = min(or15_h, c[j] + 1.8 * atr[j])
                        sc = rvol15 * abs(st_ret - nf_ret_930)
                        buckets["V4_CHOP_SHORT_S1LITE"].append((sc, s, "SHORT", j + 1, float(sl), None, 1.5))
                        buckets["V6_DUAL_ORB15_B+C"].append((sc, s, "SHORT", j + 1, float(sl), None, 1.5))
                        break

            # --- V5: Early 09:20 S1-Style Panic Short in Red CHOP ---
            if reg == "CHOP_SIDEWAYS" and nf_ret_920 < -0.20 and (-2.5 <= gap_pct <= -0.2) and sb_r5.get(sec, 0.0) >= 0.70 and rvol5 >= 1.5:
                for j in range(1, min(len(hm) - 1, 15)):
                    st_ret = (c[j] / pc - 1.0) * 100.0
                    if c[j] < or5_l and c[j] < vwap[j] and (st_ret - nf_ret_920) <= -0.60:
                        sl = min(or5_h, c[j] + 1.8 * atr[j])
                        sc = rvol5 * abs(st_ret - nf_ret_920)
                        buckets["V5_CHOP_SHORT_EARLY"].append((sc, s, "SHORT", j + 1, float(sl), None, 1.5))
                        break

            # --- V7: Refined C2b Morning Blow-off Fade in CHOP ---
            if reg == "CHOP_SIDEWAYS":
                ret15 = (c[2] / pc - 1.0) * 100.0
                if ret15 >= 2.0 and sb_g15.get(sec, 0.5) <= 0.55:
                    for j in range(4, min(len(hm) - 1, 22)):
                        if c[j] < or15_l:
                            sl = float(np.max(h[: j + 1])) * 1.001
                            tgt = c[j] - 1.8 * (sl - c[j])
                            buckets["V7_CHOP_FADE_2R"].append((ret15, s, "SHORT", j + 1, sl, float(tgt), 1.0))
                            break
                elif ret15 <= -2.0 and sb_r15.get(sec, 0.5) <= 0.55:
                    for j in range(4, min(len(hm) - 1, 22)):
                        if c[j] > or15_h:
                            sl = float(np.min(l[: j + 1])) * 0.999
                            tgt = c[j] + 1.8 * (c[j] - sl)
                            buckets["V7_CHOP_FADE_2R"].append((abs(ret15), s, "LONG", j + 1, sl, float(tgt), 1.0))
                            break

            # --- V8: Early 09:20 ORB5 Long in BULL_TREND ---
            if reg == "BULL_TREND" and nf_ret_920 > 0.10 and (0.2 <= gap_pct <= 2.5) and sb_g5.get(sec, 0.0) >= 0.65 and rvol5 >= 1.5:
                for j in range(1, min(len(hm) - 1, 15)):
                    st_ret = (c[j] / pc - 1.0) * 100.0
                    if c[j] > or5_h and c[j] > vwap[j] and (st_ret - nf_ret_920) >= 0.50:
                        sl = max(or5_l, c[j] - 1.8 * atr[j])
                        buckets["V8_BULL_ORB5_EARLY"].append((rvol5 * (st_ret - nf_ret_920), s, "LONG", j + 1, float(sl), None, 1.5))
                        break

        for m in model_names:
            run_day_slot(m, d, reg, buckets[m])

    split_d = all_dates[int(len(all_dates) * 0.667)]
    header = (
        f"=== PHASE 1B-v2: 5M MIS DEEP-DIVE ({all_dates[0]} -> {all_dates[-1]} | OOS >= {split_d}) ===\n"
        f"{'Model':<21} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Trd':>3} | {'WR%':>5} | {'PF':>5} | "
        f"{'OOS_N':>5} | {'OOS_PF':>6} | {'OOS_Rs':>7} | {'Gross':>7} | {'Cost':>6} | {'C/Trd':>5}"
    )
    sep = "-" * len(header.splitlines()[-1])
    lines = [header, sep]
    tg_lines = [f"⚡ <b>PHASE 1B-v2 (5M MIS DEEP-DIVE)</b>\n{all_dates[0]}→{all_dates[-1]} ({len(all_dates)}d, 0 API calls)"]

    def _agg(ts):
        if not ts:
            return {"n": 0, "net": 0.0, "gross": 0.0, "cost": 0.0, "wr": 0.0, "pf": 0.0}
        nets = np.array([t["net"] for t in ts], dtype=float)
        gw, gl = float(nets[nets > 0].sum()), abs(float(nets[nets <= 0].sum()))
        pf = (gw / gl) if gl > 1e-9 else (9.99 if gw > 0 else 0.0)
        return {
            "n": len(ts), "net": float(nets.sum()), "gross": float(sum(t["gross"] for t in ts)),
            "cost": float(sum(t["cost"] for t in ts)), "wr": float((nets > 0).mean() * 100.0), "pf": pf,
        }

    ranked = []
    for m in model_names:
        fs = _agg(trades[m])
        os_ = _agg([t for t in trades[m] if t["date"] >= split_d])
        ret_pct = (eq[m] / START_CAPITAL - 1.0) * 100.0
        ranked.append((fs["pf"], ret_pct, m, fs, os_, maxdd[m]))
    ranked.sort(key=lambda x: (x[1] > 0 and x[4]["net"] > 0, x[0], x[1]), reverse=True)

    for _, ret_pct, m, fs, os_, dd in ranked:
        cpt = (fs["cost"] / fs["n"]) if fs["n"] > 0 else 0.0
        lines.append(
            f"{m:<21} | {fs['net']:>+7.0f} | {ret_pct:>+5.1f}% | {dd:>5.1f}% | {fs['n']:>3d} | {fs['wr']:>4.1f}% | {fs['pf']:>5.2f} | "
            f"{os_['n']:>5d} | {os_['pf']:>6.2f} | {os_['net']:>+7.0f} | {fs['gross']:>+7.0f} | {fs['cost']:>6.0f} | {cpt:>5.0f}"
        )
        icon = "✅" if (fs["net"] > 0 and os_["net"] > 0 and fs["pf"] >= 1.25) else ("🟡" if fs["net"] > 0 else "❌")
        tg_lines.append(
            f"{icon} <b>{m}</b>: {ret_pct:+.1f}% (₹{fs['net']:+.0f}) | PF {fs['pf']:.2f} | OOS {os_['pf']:.2f} (₹{os_['net']:+.0f}) | DD {dd:.1f}% | {fs['n']}t"
        )

    lines.append(sep)
    lines.append("\n--- SIDE & REGIME FORENSICS (TOP 3 MODELS) ---")
    for _, _, m, _, _, _ in ranked[:3]:
        ts = trades[m]
        by_side, by_reg, by_rsn = {}, {}, {}
        for t in ts:
            for d_map, key in ((by_side, t["side"]), (by_reg, t["reg"]), (by_rsn, t["reason"])):
                d_map.setdefault(key, [0, 0.0])
                d_map[key][0] += 1
                d_map[key][1] += t["net"]
        lines.append(f"{m} ({len(ts)} trades):")
        lines.append("  Side  -> " + " | ".join(f"{k}:{v[0]}t(Rs {v[1]:+.0f})" for k, v in sorted(by_side.items())))
        lines.append("  Reg   -> " + " | ".join(f"{k}:{v[0]}t(Rs {v[1]:+.0f})" for k, v in sorted(by_reg.items())))
        lines.append("  Exits -> " + " | ".join(f"{k}:{v[0]}t(Rs {v[1]:+.0f})" for k, v in sorted(by_rsn.items())))

    return "\n".join(lines), "\n".join(tg_lines)


def run_selftest() -> None:
    log("=== RUNNING PHASE 1B-v2 SELF-TEST ===")
    rng = np.random.default_rng(202)
    cur = datetime(2026, 1, 1, 9, 15, tzinfo=IST)
    tdays = []
    while len(tdays) < 120:
        if cur.weekday() < 5:
            tdays.append(cur)
        cur += timedelta(days=1)

    nf_d, nf_5m, day_dirs = [], [], []
    px = 24000.0
    for i, d0 in enumerate(tdays):
        d_dir = 0.0040 if i < 82 else (-0.0055 if (i % 2 == 0) else 0.0050)
        day_dirs.append(d_dir)
        d_o, d_h, d_l = px, px, px
        for b in range(75):
            ts = int((d0 + timedelta(minutes=5 * b)).timestamp())
            o = px
            drift = (d_dir / 6.0) if b < 10 else 0.0
            c = o * (1.0 + drift + rng.normal(0.0, 0.0006))
            h, l = max(o, c) * 1.0005, min(o, c) * 0.9995
            nf_5m.append([ts, o, h, l, c, 0.0])
            d_h, d_l, px = max(d_h, h), min(d_l, l), c
        nf_d.append([int(d0.timestamp()), d_o, d_h, d_l, px, 0.0])

    stocks = {}
    for sym in list(SECTOR_MAP.keys())[:24]:
        spx = float(rng.uniform(250, 1800))
        rows = []
        for i, d0 in enumerate(tdays):
            b_dir = day_dirs[i]
            spx = max(80.0, spx * (1.0 + b_dir * 1.8 + rng.normal(0.0, 0.002)))
            for b in range(75):
                ts = int((d0 + timedelta(minutes=5 * b)).timestamp())
                o = spx
                drift = (0.0025 if b_dir > 0 else -0.0025) if b < 12 else rng.normal(0.0, 0.001)
                c = max(80.0, o * (1.0 + drift + rng.normal(0.0, 0.0016)))
                h, l = max(o, c) * 1.0015, min(o, c) * 0.9985
                vol_mult = 2.8 if (b < 3 and i % 2 == 0) else 1.0
                rows.append([ts, o, h, l, c, float(rng.lognormal(9.5, 0.3) * vol_mult)])
                spx = c
        stocks[sym] = np.array(rows, dtype=np.float64)

    rep, _ = run_phase1b_v2(np.array(nf_d), np.array(nf_5m), stocks)
    print(rep)
    log("=== PHASE 1B-v2 SELF-TEST PASSED ===")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--selftest", action="store_true")
    p.add_argument("--refresh-data", action="store_true")
    args = p.parse_args()
    if args.selftest:
        run_selftest()
        sys.exit(0)
    nf_d, nf_5m, stocks = load_cached_5m()
    rep, tg = run_phase1b_v2(nf_d, nf_5m, stocks)
    print("\n" + rep + "\n", flush=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = now_ist().strftime("%Y%m%d_%H%M")
    (REPORT_DIR / f"phase1b_v2_{ts_tag}.txt").write_text(rep, encoding="utf-8")
    send_telegram(tg)
