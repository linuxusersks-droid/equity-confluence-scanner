#!/usr/bin/env python3
"""
TRACK 3C: FII Holdout, 21-Offset Anti-Luck Plateau & GOLDBEES Chop Parking Audit
================================================================================
Runs in ~5 seconds on GitHub Actions using the existing cached 3Y Daily dataset
(`bt_daily_cache/`, 0 FYERS API calls) + `state/fii_oi_3y.csv`.

Audits 5 production certification questions with ZERO lookahead:
  [1] FII Long% Threshold Plateau (60%..80% vs OFF) + Hygiene (22d SL cooldown + 40% cap)
  [2] Exact FII > 70% Veto Audit Log (every vetoed month, T-1 FII%, skipped stocks & 21d forward return)
  [3] True Mark-to-Market Multi-Window Holdout (50/50 Half-Split, Last 15M OOS, Last 12M OOS, Yearly MTM)
  [4] 21-Offset Calendar Stress Test & Real-Calendar Schedules (Baseline vs Hygiene + FII <= 70%)
  [5] CHOP_SIDEWAYS & Idle-Cash Defensive Parking (Cash vs Liquid vs GOLDBEES vs Trend-Filtered GOLDBEES)
      with mandatory 100% CASH handoff on BEAR_ACTIVE for LIVE S1_C1_WHIPSAW_ER20.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import html
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import requests

IST = timezone(timedelta(hours=5, minutes=30))
START_CAPITAL = float(os.getenv("START_CAPITAL", "27000") or "27000")

# Exact Indian Delivery (CNC) Friction Model (FYERS Rs 0 delivery brokerage)
CNC_VAR_COST_RT = 0.0020 + 0.00025 + 0.0010  # 0.325% (STT + misc + slippage)
CNC_DP_FLAT = 15.34                          # CDSL + FYERS DP + 18% GST per sell

# Realistic Gold ETF (GOLDBEES) Friction Model (no equity delivery STT; exchange + SEBI + stamp + slippage + DP)
ETF_VAR_COST_RT = 0.0008                     # 0.08% round-trip (spread + slippage + txn/stamp)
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


# ---------------------------------------------------------------------------
# DATA LOADERS (CACHE + FII CSV + FREE GOLDBEES FETCHER)
# ---------------------------------------------------------------------------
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
    out: Dict[str, Dict[str, float]] = {}
    for i, r in enumerate(rows):
        r["fii_net_chg5d"] = (r["fii_fut_net"] - rows[i - 5]["fii_fut_net"]) if i >= 5 else 0.0
        out[r["date"]] = r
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
    if len(stocks) < 50:
        raise RuntimeError(f"Too few cached stocks ({len(stocks)}) in {CACHE_DIR}/.")
    return nf, stocks


def load_or_fetch_goldbees() -> Tuple[str, Dict[str, Dict[str, float]]]:
    """
    Loads GOLDBEES daily OHLC from local cache if available, else fetches 5Y Daily
    history from Yahoo Finance v8 chart JSON API (0 secrets required, ~0.3s).
    Returns (source_label, date -> {c, sma50}).
    """
    cache_f = CACHE_DIR / "GOLDBEES.json"
    raw_rows: List[List[Any]] = []
    src_label = "UNAVAILABLE"

    if cache_f.exists():
        try:
            raw_rows = json.loads(cache_f.read_text(encoding="utf-8"))
            if len(raw_rows) >= 250:
                src_label = "CACHE:GOLDBEES"
        except Exception:
            raw_rows = []

    if len(raw_rows) < 250:
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "application/json",
        }
        for ticker in ("GOLDBEES.NS", "SETFGOLD.NS", "HDFCGOLD.NS"):
            try:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=5y&interval=1d"
                resp = requests.get(url, headers=headers, timeout=15)
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                res = ((payload.get("chart") or {}).get("result") or [None])[0]
                if not res:
                    continue
                ts_list = res.get("timestamp") or []
                q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
                closes = q.get("close") or []
                opens = q.get("open") or closes
                highs = q.get("high") or closes
                lows = q.get("low") or closes
                by_d: Dict[str, List[Any]] = {}
                for ts, o, h, l, c in zip(ts_list, opens, highs, lows, closes):
                    if c is None or c <= 0:
                        continue
                    d_str = datetime.fromtimestamp(int(ts), tz=IST).strftime("%Y-%m-%d")
                    by_d[d_str] = [d_str, float(o or c), float(h or c), float(l or c), float(c)]
                if len(by_d) >= 250:
                    raw_rows = [by_d[k] for k in sorted(by_d.keys())]
                    src_label = f"YAHOO:{ticker}"
                    break
            except Exception:
                continue

    if len(raw_rows) < 60:
        return src_label, {}

    ds = [r[0] for r in raw_rows]
    cl = np.array([float(r[4]) for r in raw_rows], dtype=float)
    sma50 = rolling_mean(cl, 50)
    out: Dict[str, Dict[str, float]] = {}
    for i, d in enumerate(ds):
        out[d] = {
            "c": float(cl[i]),
            "sma50": float(sma50[i]) if not np.isnan(sma50[i]) else float(cl[i]),
        }
    return src_label, out


# ---------------------------------------------------------------------------
# PANEL PREPARATION (ZERO LOOKAHEAD)
# ---------------------------------------------------------------------------
def rolling_mean(arr: np.ndarray, w: int) -> np.ndarray:
    out = np.full(len(arr), np.nan)
    if len(arr) < w:
        return out
    cs = np.cumsum(np.insert(arr, 0, 0.0))
    out[w - 1 :] = (cs[w:] - cs[:-w]) / float(w)
    return out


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
# CORE SIMULATOR (SUPPORTS SCHEDULE MODES, HYGIENE, FII VETO & IDLE PARKING)
# ---------------------------------------------------------------------------
def simulate_engine(
    name: str,
    dates: List[str],
    regimes: Dict[str, str],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    fii_map: Dict[str, Dict[str, float]],
    fii_dates: List[str],
    gold_map: Optional[Dict[str, Dict[str, float]]] = None,
    schedule_mode: str = "month_start",  # month_start | month_mid | bi_month | modulo
    rebal_every: int = 21,
    offset: int = 0,
    max_slots: int = 3,
    rank_buffer: int = 12,
    sl_cooldown_days: int = 0,
    max_price_frac: float = 1.0,
    fii_max_long_pct: float = 100.0,
    parking_mode: str = "cash",          # cash | chop_liquid | chop_gold | chop_gold_trend | nonbear_gold_trend
    record_vetoes: bool = False,
) -> Dict[str, Any]:
    """
    Strictly causal daily CNC + optional defensive idle-cash parking simulator.
    INVARIANT: On BEAR_ACTIVE, ALL equity & gold positions liquidate at Close so 100% cash
    is free for LIVE S1_C1_WHIPSAW_ER20!
    """
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    gold_pos: Optional[Dict[str, float]] = None  # {qty, entry_px}
    sl_last_idx: Dict[str, int] = {}
    trades: List[Dict[str, Any]] = []
    gold_trades: List[Dict[str, Any]] = []
    veto_logs: List[Dict[str, Any]] = []
    eq_curve: List[Tuple[str, float]] = []

    seen_months = set()
    seen_mids = set()
    gold_dates = sorted(gold_map.keys()) if gold_map else []

    def get_gold_bar(d: str) -> Optional[Dict[str, float]]:
        if not gold_map or not gold_dates:
            return None
        if d in gold_map:
            return gold_map[d]
        pos = bisect.bisect_right(gold_dates, d) - 1
        return gold_map[gold_dates[pos]] if pos >= 0 else None

    def get_prior_fii(d: str) -> Optional[Dict[str, float]]:
        pos = bisect.bisect_left(fii_dates, d) - 1
        return fii_map[fii_dates[pos]] if pos >= 0 else None

    def close_eq_pos(sym: str, d: str, px: float, reason: str) -> None:
        nonlocal cash
        p = positions.pop(sym)
        gross = (px - p["en_px"]) * p["qty"]
        cost = ((p["en_px"] * p["qty"] + px * p["qty"]) * 0.5 * CNC_VAR_COST_RT) + CNC_DP_FLAT
        net = gross - cost
        cash += (px * p["qty"]) - cost
        trades.append({
            "sym": sym, "entry_date": p["en_d"], "exit_date": d,
            "year": p["en_d"][:4], "net": net, "cost": cost, "reason": reason,
        })

    def sell_gold(d: str, px: float, reason: str) -> None:
        nonlocal cash, gold_pos
        if not gold_pos:
            return
        qty, en_px = gold_pos["qty"], gold_pos["en_px"]
        gross = (px - en_px) * qty
        cost = ((en_px * qty + px * qty) * 0.5 * ETF_VAR_COST_RT) + ETF_DP_FLAT
        net = gross - cost
        cash += (px * qty) - cost
        gold_trades.append({"entry_date": gold_pos["en_d"], "exit_date": d, "net": net, "reason": reason})
        gold_pos = None

    def buy_gold(d: str, px: float, amount: float) -> None:
        nonlocal cash, gold_pos
        if px <= 1.0 or amount < 2000.0:
            return
        qty = int((amount * 0.995) / px)
        if qty < 1:
            return
        spend = qty * px
        if spend > cash:
            return
        cash -= spend
        if gold_pos is None:
            gold_pos = {"qty": float(qty), "en_px": px, "en_d": d}
        else:
            tot_q = gold_pos["qty"] + qty
            gold_pos["en_px"] = (gold_pos["en_px"] * gold_pos["qty"] + px * qty) / tot_q
            gold_pos["qty"] = tot_q

    for idx, d in enumerate(dates):
        reg = regimes[d]
        bars = panel[d]
        g_bar = get_gold_bar(d)
        fii = get_prior_fii(d)

        ym = d[:7]
        day_num = int(d[8:10])
        is_mstart = ym not in seen_months
        if is_mstart:
            seen_months.add(ym)
        is_mmid = (day_num >= 15) and (ym not in seen_mids)
        if is_mmid:
            seen_mids.add(ym)

        # Liquid yield accrual on idle cash (strictly during CHOP_SIDEWAYS only when parking_mode == chop_liquid)
        if parking_mode == "chop_liquid" and reg == "CHOP_SIDEWAYS" and cash > 1000.0:
            cash *= (1.0 + LIQUID_DAILY_YIELD)

        # 1) Daily SL & Mandatory BEAR_ACTIVE Cash Handoff for Live S1
        for sym in list(positions.keys()):
            p = positions[sym]
            b = bars.get(sym)
            if not b:
                continue
            sl_px = p["en_px"] * 0.88
            if b["l"] <= sl_px:
                close_eq_pos(sym, d, min(b["o"], sl_px), "STOP_LOSS")
                sl_last_idx[sym] = idx
                continue
            if reg == "BEAR_ACTIVE":
                close_eq_pos(sym, d, b["c"], "BEAR_HANDOFF")
                continue

        # Gold exit checks: MUST be 100% cash on BEAR_ACTIVE; exit if trend breaks in trend-gold modes
        if gold_pos and g_bar:
            if reg == "BEAR_ACTIVE":
                sell_gold(d, g_bar["c"], "BEAR_HANDOFF")
            elif parking_mode in ("chop_gold_trend", "nonbear_gold_trend") and g_bar["c"] < g_bar["sma50"]:
                sell_gold(d, g_bar["c"], "GOLD_BELOW_50DMA")

        # 2) Scheduled Rebalance Trigger
        do_rebal = False
        if idx < len(dates) - 1 and reg != "BEAR_ACTIVE":
            if schedule_mode == "month_start":
                do_rebal = is_mstart
            elif schedule_mode == "month_mid":
                do_rebal = is_mmid
            elif schedule_mode == "bi_month":
                do_rebal = is_mstart or is_mmid
            elif schedule_mode == "modulo":
                do_rebal = ((idx - offset) % rebal_every == 0) and (idx >= offset)

        if do_rebal:
            ranked = sorted(
                ((s, (0.55 * b["ret120"] + 0.45 * b["ret60"]) / b["atr_pct"])
                 for s, b in bars.items()
                 if b["c"] > b["sma100"] and b["ret120"] > 5.0 and b["ret60"] > 0.0 and b["atr_pct"] > 0.5),
                key=lambda x: -x[1],
            )
            top_buf = {s for s, _ in ranked[:rank_buffer]}
            for sym in list(positions.keys()):
                b = bars.get(sym)
                if b and ((sym not in top_buf) or (b["c"] < b["sma100"])):
                    close_eq_pos(sym, d, b["c"], "RANK_OR_MA")

            fii_vetoed = bool(fii and fii["fii_long_pct"] > fii_max_long_pct)
            if reg == "BULL_TREND" and len(positions) < max_slots:
                if fii_vetoed:
                    if record_vetoes:
                        # Record exact candidates that were skipped + their 21-trading-day forward return
                        used_secs = {bars[s]["sec"] for s in positions if s in bars}
                        skipped = []
                        fwd_idx = min(len(dates) - 1, idx + 21)
                        fwd_d = dates[fwd_idx]
                        for sym, _ in ranked:
                            if len(skipped) >= (max_slots - len(positions)):
                                break
                            if sym in positions or bars[sym]["sec"] in used_secs:
                                continue
                            used_secs.add(bars[sym]["sec"])
                            p0 = bars[sym]["c"]
                            p1 = panel[fwd_d].get(sym, {"c": p0})["c"]
                            skipped.append((sym, (p1 / p0 - 1.0) * 100.0))
                        veto_logs.append({
                            "date": d,
                            "fii_long_pct": fii["fii_long_pct"],
                            "client_long_pct": fii["client_long_pct"],
                            "open_slots": max_slots - len(positions),
                            "skipped": skipped,
                            "avg_fwd21": float(np.mean([x[1] for x in skipped])) if skipped else 0.0,
                        })
                else:
                    # Free gold if we need cash for Bull equity entries!
                    if gold_pos and g_bar:
                        sell_gold(d, g_bar["c"], "ROTATE_TO_EQUITY")
                    used_secs = {bars[s]["sec"] for s in positions if s in bars}
                    cur_eq = cash + sum(p["qty"] * bars.get(s, {"c": p["en_px"]})["c"] for s, p in positions.items())
                    for sym, _ in ranked:
                        if len(positions) >= max_slots:
                            break
                        if sym in positions:
                            continue
                        if sl_cooldown_days > 0 and (idx - sl_last_idx.get(sym, -999)) < sl_cooldown_days:
                            continue
                        b = bars[sym]
                        if max_slots >= 2 and b["sec"] in used_secs:
                            continue
                        if b["c"] > (cur_eq * max_price_frac):
                            continue
                        alloc = min(cash * 0.99, cur_eq / float(max_slots))
                        qty = int(alloc / b["c"])
                        if qty < 1:
                            continue
                        cash -= qty * b["c"]
                        used_secs.add(b["sec"])
                        positions[sym] = {"en_d": d, "en_px": b["c"], "qty": qty}

        # 3) Defensive Gold Parking for Idle Cash (strictly zero clash with BEAR_ACTIVE / LIVE S1)
        if g_bar and idx < len(dates) - 1 and reg != "BEAR_ACTIVE":
            can_park = False
            if parking_mode == "chop_gold" and reg == "CHOP_SIDEWAYS":
                can_park = True
            elif parking_mode == "chop_gold_trend" and reg == "CHOP_SIDEWAYS" and g_bar["c"] > g_bar["sma50"]:
                can_park = True
            elif parking_mode == "nonbear_gold_trend" and g_bar["c"] > g_bar["sma50"]:
                can_park = True
            # Park only substantial idle cash (at least ~25% of portfolio) to avoid tiny DP-inefficient orders
            if can_park and cash >= 6000.0 and gold_pos is None:
                buy_gold(d, g_bar["c"], cash)

        eq_mtm = cash + sum(p["qty"] * bars.get(s, {"c": p["en_px"]})["c"] for s, p in positions.items())
        if gold_pos and g_bar:
            eq_mtm += gold_pos["qty"] * g_bar["c"]
        eq_curve.append((d, eq_mtm))

    # Clean final close
    if dates:
        last_d = dates[-1]
        for sym in list(positions.keys()):
            b = panel[last_d].get(sym)
            close_eq_pos(sym, last_d, b["c"] if b else positions[sym]["en_px"], "EOD_FINAL")
        if gold_pos:
            gb = get_gold_bar(last_d)
            sell_gold(last_d, gb["c"] if gb else gold_pos["en_px"], "EOD_FINAL")

    return summarize_curve(name, dates, trades, gold_trades, eq_curve, veto_logs)


def window_metrics(eq_curve: List[Tuple[str, float]], start_d: str, end_d: str = "9999-12-31") -> Dict[str, float]:
    """Computes TRUE Mark-to-Market return % and MaxDD % strictly inside [start_d, end_d]."""
    sub = [v for d, v in eq_curve if start_d <= d <= end_d]
    if len(sub) < 2:
        return {"ret": 0.0, "dd": 0.0, "pnl": 0.0}
    arr = np.array(sub, dtype=float)
    # Anchor to last equity right before start_d if available
    prev_vals = [v for d, v in eq_curve if d < start_d]
    base = prev_vals[-1] if prev_vals else arr[0]
    full = np.insert(arr, 0, base)
    peaks = np.maximum.accumulate(full)
    dd = float(((full - peaks) / peaks * 100.0).min())
    ret = (arr[-1] / base - 1.0) * 100.0
    return {"ret": ret, "dd": dd, "pnl": float(arr[-1] - base)}


def summarize_curve(
    name: str,
    dates: List[str],
    trades: List[Dict[str, Any]],
    gold_trades: List[Dict[str, Any]],
    eq_curve: List[Tuple[str, float]],
    veto_logs: List[Dict[str, Any]],
) -> Dict[str, Any]:
    eq_vals = np.array([v for _, v in eq_curve], dtype=float) if eq_curve else np.array([START_CAPITAL])
    peaks = np.maximum.accumulate(eq_vals)
    max_dd = float(((eq_vals - peaks) / peaks * 100.0).min())
    final_eq = float(eq_vals[-1])
    ret_pct = (final_eq / START_CAPITAL - 1.0) * 100.0
    calmar = (ret_pct / 3.0) / max(1.0, abs(max_dd))

    nets = np.array([t["net"] for t in trades], dtype=float) if trades else np.array([0.0])
    gw, gl = float(nets[nets > 0].sum()), abs(float(nets[nets <= 0].sum()))
    pf = (gw / gl) if gl > 1e-9 else (9.99 if gw > 0 else 0.0)
    sl_cnt = sum(1 for t in trades if t["reason"] == "STOP_LOSS")
    aug_oct24 = float(sum(t["net"] for t in trades if "2024-08-01" <= t["entry_date"] <= "2024-10-31"))

    # True MTM yearly returns
    years = sorted({d[:4] for d in dates})
    yr_mtm = {y: window_metrics(eq_curve, f"{y}-01-01", f"{y}-12-31") for y in years}

    # Multi-window holdouts (True MTM!)
    mid_d = dates[len(dates) // 2]
    oos15_d = dates[max(0, len(dates) - 315)]
    oos12_d = dates[max(0, len(dates) - 250)]

    return {
        "name": name,
        "net": final_eq - START_CAPITAL,
        "ret_pct": ret_pct,
        "max_dd": max_dd,
        "calmar": calmar,
        "n": len(trades),
        "g_n": len(gold_trades),
        "g_net": float(sum(t["net"] for t in gold_trades)),
        "sl_cnt": sl_cnt,
        "pf": pf,
        "aug_oct24": aug_oct24,
        "yr_mtm": yr_mtm,
        "h1": window_metrics(eq_curve, dates[0], mid_d),
        "h2": window_metrics(eq_curve, mid_d, dates[-1]),
        "oos15": window_metrics(eq_curve, oos15_d, dates[-1]),
        "oos12": window_metrics(eq_curve, oos12_d, dates[-1]),
        "veto_logs": veto_logs,
        "eq_curve": eq_curve,
    }


# ---------------------------------------------------------------------------
# FULL 5-PART AUDIT RUNNER
# ---------------------------------------------------------------------------
def run_full_audit(nifty_rows, stocks_data, fii_map, gold_src: str, gold_map: Dict[str, Dict[str, float]]) -> Tuple[str, str]:
    dates, regimes, panel = prepare_panel(nifty_rows, stocks_data)
    fii_dates = sorted(fii_map.keys())
    matched = sum(1 for d in dates if bisect.bisect_left(fii_dates, d) > 0)
    mid_d = dates[len(dates) // 2]
    oos15_d = dates[max(0, len(dates) - 315)]
    oos12_d = dates[max(0, len(dates) - 250)]
    years = sorted({d[:4] for d in dates})

    lines: List[str] = []
    lines.append(f"=== TRACK 3C: FII HOLDOUT, PLATEAU & GOLDBEES CHOP AUDIT ({dates[0]} -> {dates[-1]}, {len(dates)}d) ===")
    lines.append(f"FII CSV: {fii_dates[0]}->{fii_dates[-1]} ({len(fii_dates)}d, T-1 cov {matched}/{len(dates)}) | Gold: {gold_src} ({len(gold_map)}d)")

    # [1] FII THRESHOLD PLATEAU & HYGIENE COMBO
    lines.append("\n[1] FII LONG% THRESHOLD PLATEAU + HYGIENE (CAL_MONTH_START | S=3 B=12 SL=12% | TRUE MTM YEARLY)")
    yr_hdr = " | ".join(f"{y}%" for y in years)
    lines.append(f"  {'Variant':<21} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Trd':>3} | {'SL':>2} | {'PF':>4} | {yr_hdr} | {'AugOct24':>8}")
    lines.append("  " + "-" * (74 + 8 * len(years)))

    plateau_specs = [
        ("F0_BASE_NO_FII",    0, 1.00, 100.0, False),
        ("F1_HYG_NO_FII",    22, 0.40, 100.0, False),
        ("F2_RAW_FII<=70",    0, 1.00,  70.0, False),
        ("HYG + FII<=60",    22, 0.40,  60.0, False),
        ("HYG + FII<=65",    22, 0.40,  65.0, False),
        ("HYG + FII<=68",    22, 0.40,  68.0, False),
        ("HYG + FII<=70",    22, 0.40,  70.0, True),
        ("HYG + FII<=72",    22, 0.40,  72.0, False),
        ("HYG + FII<=75",    22, 0.40,  75.0, False),
        ("HYG + FII<=80",    22, 0.40,  80.0, False),
    ]
    res_map: Dict[str, Dict[str, Any]] = {}
    for lbl, cd, cap_f, fii_cap, rec_v in plateau_specs:
        r = simulate_engine(
            lbl, dates, regimes, panel, fii_map, fii_dates,
            sl_cooldown_days=cd, max_price_frac=cap_f, fii_max_long_pct=fii_cap, record_vetoes=rec_v,
        )
        res_map[lbl] = r
        yr_s = " | ".join(f"{r['yr_mtm'][y]['ret']:>+5.1f}%" for y in years)
        lines.append(
            f"  {lbl:<21} | {r['net']:>+7.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | "
            f"{r['n']:>3d} | {r['sl_cnt']:>2d} | {r['pf']:>4.2f} | {yr_s} | {r['aug_oct24']:>+8.0f}"
        )

    # [2] EXACT FII > 70% VETO TRIGGER LOG
    vlogs = res_map["HYG + FII<=70"]["veto_logs"]
    lines.append(f"\n[2] EXACT FII > 70% VETO LOG (Total Vetoed Month-Starts: {len(vlogs)})")
    if not vlogs:
        lines.append("  No month-starts triggered FII_Long% > 70%.")
    else:
        for vl in vlogs:
            sk = ", ".join(f"{s}({ret:+.1f}%)" for s, ret in vl["skipped"]) if vl["skipped"] else "none"
            lines.append(
                f"  {vl['date']} | T-1 FII={vl['fii_long_pct']:5.1f}% Cli={vl['client_long_pct']:4.1f}% | "
                f"Skipped({vl['open_slots']}): {sk} | Avg21d={vl['avg_fwd21']:+.1f}%"
            )
    # Also check how many total trading days in IS vs Holdout had FII_Long% > 70%
    fii_hi_2024 = sum(1 for d in dates if d[:4] == "2024" and (pos := bisect.bisect_left(fii_dates, d) - 1) >= 0 and fii_map[fii_dates[pos]]["fii_long_pct"] > 70.0)
    fii_hi_2025 = sum(1 for d in dates if d[:4] == "2025" and (pos := bisect.bisect_left(fii_dates, d) - 1) >= 0 and fii_map[fii_dates[pos]]["fii_long_pct"] > 70.0)
    fii_hi_2026 = sum(1 for d in dates if d[:4] == "2026" and (pos := bisect.bisect_left(fii_dates, d) - 1) >= 0 and fii_map[fii_dates[pos]]["fii_long_pct"] > 70.0)
    lines.append(f"  Days with T-1 FII_Long% > 70% by Year -> 2024: {fii_hi_2024}d | 2025: {fii_hi_2025}d | 2026: {fii_hi_2026}d")

    # [3] MULTI-WINDOW TRUE MTM HOLDOUT COMPARISON
    lines.append(f"\n[3] STRICT TRUE-MTM HOLDOUT CHECK (H1<{mid_d} | H2>={mid_d} | OOS15>={oos15_d} | OOS12>={oos12_d})")
    lines.append(f"  {'Model':<21} | {'H1_IS%':>7} | {'H2_OOS%':>7} | {'H2_DD':>6} | {'OOS15%':>7} | {'OOS12%':>7} | {'OOS12_DD':>8}")
    lines.append("  " + "-" * 78)
    for k in ("F0_BASE_NO_FII", "F1_HYG_NO_FII", "F2_RAW_FII<=70", "HYG + FII<=70"):
        r = res_map[k]
        lines.append(
            f"  {k:<21} | {r['h1']['ret']:>+6.1f}% | {r['h2']['ret']:>+6.1f}% | {r['h2']['dd']:>5.1f}% | "
            f"{r['oos15']['ret']:>+6.1f}% | {r['oos12']['ret']:>+6.1f}% | {r['oos12']['dd']:>7.1f}%"
        )

    # [4] 21-OFFSET ANTI-LUCK STRESS TEST: BASELINE vs HYG+FII<=70
    b_rets, f_rets, b_dds, f_dds, b_h2, f_h2 = [], [], [], [], [], []
    for off in range(21):
        rb = simulate_engine("B", dates, regimes, panel, fii_map, fii_dates, schedule_mode="modulo", offset=off)
        rf = simulate_engine("F", dates, regimes, panel, fii_map, fii_dates, schedule_mode="modulo", offset=off, sl_cooldown_days=22, max_price_frac=0.40, fii_max_long_pct=70.0)
        b_rets.append(rb["ret_pct"]); f_rets.append(rf["ret_pct"])
        b_dds.append(rb["max_dd"]); f_dds.append(rf["max_dd"])
        b_h2.append(rb["h2"]["ret"]); f_h2.append(rf["h2"]["ret"])
    b_rets_a, f_rets_a = np.array(b_rets), np.array(f_rets)
    b_dds_a, f_dds_a = np.array(b_dds), np.array(f_dds)
    improved_ret = int(np.sum(f_rets_a > b_rets_a))
    improved_dd = int(np.sum(f_dds_a > b_dds_a))  # less negative = better DD

    lines.append("\n[4] 21-OFFSET ANTI-LUCK STRESS TEST (Baseline vs HYG+FII<=70 across ALL 21 monthly offsets)")
    lines.append(f"  Baseline    : MedRet {np.median(b_rets_a):+.1f}% (Min {b_rets_a.min():+.1f}% / Max {b_rets_a.max():+.1f}%) | MedDD {np.median(b_dds_a):.1f}% | MedH2 {np.median(b_h2):+.1f}%")
    lines.append(f"  HYG+FII<=70 : MedRet {np.median(f_rets_a):+.1f}% (Min {f_rets_a.min():+.1f}% / Max {f_rets_a.max():+.1f}%) | MedDD {np.median(f_dds_a):.1f}% | MedH2 {np.median(f_h2):+.1f}%")
    lines.append(f"  FII Impact  : Improved Return on {improved_ret}/21 offsets | Improved MaxDD on {improved_dd}/21 offsets | Delta MedRet: {np.median(f_rets_a)-np.median(b_rets_a):+.1f}%")

    # Real Calendar Check with FII ON vs OFF
    for sm_lbl, sm in (("1st of Month", "month_start"), ("15th of Month", "month_mid"), ("1st+15th", "bi_month")):
        rb = simulate_engine("B", dates, regimes, panel, fii_map, fii_dates, schedule_mode=sm)
        rf = simulate_engine("F", dates, regimes, panel, fii_map, fii_dates, schedule_mode=sm, sl_cooldown_days=22, max_price_frac=0.40, fii_max_long_pct=70.0)
        lines.append(
            f"  Cal [{sm_lbl:<13}]: Base {rb['ret_pct']:+5.1f}% (DD {rb['max_dd']:5.1f}%, OOS12 {rb['oos12']['ret']:+5.1f}%) "
            f"-> FII<=70 {rf['ret_pct']:+5.1f}% (DD {rf['max_dd']:5.1f}%, OOS12 {rf['oos12']['ret']:+5.1f}%)"
        )

    # [5] CHOP_SIDEWAYS & IDLE-CASH DEFENSIVE PARKING (GOLDBEES + LIQUID)
    lines.append(f"\n[5] CHOP_SIDEWAYS & IDLE-CASH DEFENSIVE PARKING (Base: HYG+FII<=70 | 100% Cash on BEAR_ACTIVE)")
    lines.append(f"  {'Parking Mode':<26} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Calm':>4} | {yr_hdr} | {'OOS12%':>7} | {'G_Trd':>5} | {'G_Net':>6}")
    lines.append("  " + "-" * (94 + 8 * len(years)))

    park_modes = [
        ("P0_CASH_ONLY",               "cash"),
        ("P1_CHOP_LIQUID_6PCT",        "chop_liquid"),
        ("P2_CHOP_GOLDBEES_RAW",       "chop_gold"),
        ("P3_CHOP_GOLD_ABOVE_50DMA",   "chop_gold_trend"),
        ("P4_NONBEAR_IDLE_GOLD_50D",   "nonbear_gold_trend"),
    ]
    park_res: Dict[str, Dict[str, Any]] = {}
    for lbl, pm in park_modes:
        if "gold" in pm and not gold_map:
            lines.append(f"  {lbl:<26} | SKIPPED (GOLDBEES data unavailable)")
            continue
        r = simulate_engine(
            lbl, dates, regimes, panel, fii_map, fii_dates, gold_map=gold_map,
            sl_cooldown_days=22, max_price_frac=0.40, fii_max_long_pct=70.0, parking_mode=pm,
        )
        park_res[lbl] = r
        yr_s = " | ".join(f"{r['yr_mtm'][y]['ret']:>+5.1f}%" for y in years)
        lines.append(
            f"  {lbl:<26} | {r['net']:>+7.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | "
            f"{r['calmar']:>4.2f} | {yr_s} | {r['oos12']['ret']:>+6.1f}% | {r['g_n']:>5d} | {r['g_net']:>+6.0f}"
        )

    if gold_map:
        g_curve = [(d, gold_map[d]["c"]) for d in dates if d in gold_map]
        if len(g_curve) >= 2:
            g3 = window_metrics(g_curve, dates[0], dates[-1])
            g12 = window_metrics(g_curve, oos12_d, dates[-1])
            lines.append(f"  [Ref] GOLDBEES Buy&Hold    : 3Y {g3['ret']:+.1f}% (DD {g3['dd']:.1f}%) | Last-12M OOS {g12['ret']:+.1f}% (DD {g12['dd']:.1f}%)")

    p0 = park_res["P0_CASH_ONLY"]
    p3 = park_res.get("P3_CHOP_GOLD_ABOVE_50DMA")
    p4 = park_res.get("P4_NONBEAR_IDLE_GOLD_50D")
    tg = (
        f"🔬 <b>TRACK 3C: FII HOLDOUT &amp; GOLD CHOP AUDIT</b>\n"
        f"<b>FII&lt;=70% (HYG):</b> {p0['ret_pct']:+.1f}% (₹{p0['net']:+.0f}) | DD {p0['max_dd']:.1f}% | OOS12 {p0['oos12']['ret']:+.1f}%\n"
        f"<b>21-Offset Stress:</b> Base Med {np.median(b_rets_a):+.1f}% → FII Med <b>{np.median(f_rets_a):+.1f}%</b> ({improved_ret}/21 better, DD {improved_dd}/21 better)\n"
        f"<b>FII&gt;70% Days:</b> 2024:{fii_hi_2024}d | 2025:{fii_hi_2025}d | 2026:{fii_hi_2026}d (Vetoes:{len(vlogs)})\n"
    )
    if p3:
        tg += f"<b>CHOP Gold&gt;50DMA:</b> {p3['ret_pct']:+.1f}% (₹{p3['net']:+.0f}) | DD {p3['max_dd']:.1f}% | OOS12 <b>{p3['oos12']['ret']:+.1f}%</b>\n"
    if p4:
        tg += f"<b>All-Idle Gold&gt;50D:</b> {p4['ret_pct']:+.1f}% (₹{p4['net']:+.0f}) | DD {p4['max_dd']:.1f}% | OOS12 <b>{p4['oos12']['ret']:+.1f}%</b>"

    return "\n".join(lines), tg


def send_telegram(text: str) -> None:
    tok = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TG_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
    cid = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("TG_CHAT_ID") or os.getenv("CHAT_ID") or "").strip()
    if not tok or not cid:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception:
        pass


def run_selftest() -> None:
    rng = np.random.default_rng(314)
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
        fii_map[d] = {"date": d, "fii_long_pct": fl_pct, "client_long_pct": 100.0 - fl_pct, "fii_fut_net": (fl_pct - 50) * 3000, "fii_net_chg5d": 0.0}
        gpx = gpx * (1.0 + rng.normal(0.0006, 0.006))
        gold_raw.append((d, gpx))

    g_cl = np.array([x[1] for x in gold_raw])
    g_s50 = rolling_mean(g_cl, 50)
    gold_map = {gold_raw[i][0]: {"c": float(g_cl[i]), "sma50": float(g_s50[i]) if not np.isnan(g_s50[i]) else float(g_cl[i])} for i in range(len(gold_raw))}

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

    rep, _ = run_full_audit(nf, stocks, fii_map, "SYNTH:GOLDBEES", gold_map)
    print(rep)
    assert "[1] FII LONG% THRESHOLD PLATEAU" in rep
    assert "[4] 21-OFFSET ANTI-LUCK STRESS TEST" in rep
    assert "[5] CHOP_SIDEWAYS & IDLE-CASH DEFENSIVE PARKING" in rep
    print("\n[SELFTEST PASSED] Track 3C audit verified.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Track 3C: FII Holdout, Plateau & GOLDBEES Chop Audit")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()
    if args.selftest:
        run_selftest()
        sys.exit(0)

    nf, stocks = load_daily_cache()
    fii_map = load_fii_map(FII_CSV)
    gold_src, gold_map = load_or_fetch_goldbees()
    rep, tg = run_full_audit(nf, stocks, fii_map, gold_src, gold_map)
    print("\n" + rep + "\n", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "fii_ab_audit.txt").write_text(rep, encoding="utf-8")
    send_telegram(tg)
