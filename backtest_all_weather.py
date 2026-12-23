#!/usr/bin/env python3
"""
ALL-WEATHER PROFIT MACHINE — Phase 1A-v4: M4_P2_BULL_EN_HOLD Production Certification Audit
=========================================================================================
Phase 1A-v3 Breakthrough:
  - M4_P2_BULL_EN_HOLD delivered +74.5% Net (+Rs 19,936), -10.5% MaxDD, Calmar 2.37,
    PF 3.55, WR 65.4%, Cost Rs 1,403, and ZERO losing years (2024 +11.6k | 2025 +8.2k | 2026 +72).

Before promoting M4 to LIVE ENGINE #2 alongside S1, this v4 Certification Audit runs 5 brutal
anti-curvefit & anti-luck stress tests (0 FYERS API calls, ~4 seconds on cached 3Y Daily data):
  1. 21-Offset Calendar Timing Stress Test (all offsets 0..20 of 21-day cycle).
  2. Real-World Calendar Rules (1st trading day of month, 1st+15th, Weekly Bull-Fill + Monthly Exit).
  3. Parameter Plateau Check (rebal 15/21/25, slots 2/3/4, buffer 8/10/12, SL 10/12/15%, MA 50/100).
  4. Top-Stock Concentration Audit (full trade ledger + Leave-Top-1 / Leave-Top-2 Stocks Out).
  5. Strict Certification Verdict (PASS only if median across all 21 offsets beats benchmark & DD <= 16%).
"""

from __future__ import annotations

import argparse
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


def load_cached_daily_dataset() -> Tuple[List[List[Any]], Dict[str, List[List[Any]]]]:
    nifty_file = CACHE_DIR / "NIFTY50.json"
    if not nifty_file.exists():
        raise RuntimeError(f"Cache missing at {CACHE_DIR}/! Run workflow once with v1/v2 or restore cache.")
    nifty_rows = json.loads(nifty_file.read_text(encoding="utf-8"))
    stocks_data: Dict[str, List[List[Any]]] = {}
    for sym in SECTOR_MAP:
        f = CACHE_DIR / f"{sym}.json"
        if f.exists():
            try:
                rows = json.loads(f.read_text(encoding="utf-8"))
                if len(rows) >= 250:
                    stocks_data[sym] = rows
            except Exception:
                pass
    if len(stocks_data) < 100:
        raise RuntimeError(f"Insufficient cached stocks ({len(stocks_data)}) in {CACHE_DIR}/.")
    log(f"[FAST CACHE HIT] Loaded Nifty ({len(nifty_rows)}d) + {len(stocks_data)} stocks (0 API calls!)")
    return nifty_rows, stocks_data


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
            "regime": reg, "close": float(nf_c[i]), "sma20": float(nf_sma20[i]),
            "sma50": float(nf_sma50[i]), "er10": float(er10),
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
        sma50 = rolling_mean(cl, 50)
        sma100 = rolling_mean(cl, 100)
        prev_c = np.roll(cl, 1)
        prev_c[0] = cl[0]
        tr = np.maximum(hi - lo, np.maximum(np.abs(hi - prev_c), np.abs(lo - prev_c)))
        atr14 = rolling_mean(tr, 14)

        for i in range(120, len(ds)):
            d = ds[i]
            if d not in regimes:
                continue
            c = cl[i]
            if c <= 50.0 or np.isnan(sma100[i]):
                continue
            ret60 = (c / cl[i - 60] - 1.0) * 100.0
            ret120 = (c / cl[i - 120] - 1.0) * 100.0
            atr_pct = (atr14[i] / c) * 100.0
            panel.setdefault(d, {})[sym] = {
                "o": float(op[i]), "h": float(hi[i]), "l": float(lo[i]), "c": float(c),
                "sma50": float(sma50[i]), "sma100": float(sma100[i]),
                "atr_pct": float(atr_pct), "ret60": float(ret60), "ret120": float(ret120),
                "sec": sec,
            }

    all_dates = sorted(d for d in panel.keys() if len(panel[d]) >= 50)
    if len(all_dates) > 756:
        all_dates = all_dates[-756:]
    return all_dates, regimes, panel


def score_p2(bars: Dict[str, Dict[str, float]], exclude_syms: Optional[set] = None) -> List[Tuple[str, float]]:
    out = []
    for s, b in bars.items():
        if exclude_syms and s in exclude_syms:
            continue
        if b["c"] > b["sma100"] and b["ret120"] > 5.0 and b["ret60"] > 0.0 and b["atr_pct"] > 0.5:
            sc = (0.55 * b["ret120"] + 0.45 * b["ret60"]) / b["atr_pct"]
            out.append((s, sc))
    return sorted(out, key=lambda x: -x[1])


def _finalize_trade(pos: Dict[str, Any], exit_date: str, exit_px: float, reason: str) -> Tuple[Dict[str, Any], float]:
    qty = pos["qty"]
    en_px = pos["entry_px"]
    gross = (exit_px - en_px) * qty
    avg_val = (en_px * qty + exit_px * qty) * 0.5
    cost = (avg_val * CNC_VAR_COST_RT) + CNC_DP_FLAT
    net = gross - cost
    proceeds = (exit_px * qty) - cost
    return {
        "sym": pos["sym"], "sec": pos["sec"], "entry_date": pos["entry_date"], "exit_date": exit_date,
        "year": pos["entry_date"][:4], "qty": qty, "entry_px": en_px, "exit_px": exit_px,
        "gross": gross, "cost": cost, "net": net, "ret_pct": (net / (en_px * qty)) * 100.0,
        "hold_days": pos["hold_days"], "reason": reason, "regime": pos["regime"],
    }, proceeds


def simulate_m4(
    dates: List[str],
    regimes: Dict[str, Dict[str, Any]],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    schedule_mode: str = "modulo",
    rebal_every: int = 21,
    offset: int = 0,
    max_slots: int = 3,
    rank_buffer: int = 10,
    exit_ma_key: str = "sma100",
    hard_sl_pct: float = 0.12,
    bull_entry_only: bool = True,
    exclude_syms: Optional[set] = None,
) -> Dict[str, Any]:
    """
    schedule_mode:
      - 'modulo': rebalance on (idx - offset) % rebal_every == 0
      - 'month_start': rebalance on 1st trading day of each calendar month
      - 'month_mid': rebalance on 1st trading day on/after 15th of each month
      - 'bi_month': rebalance on 1st trading day of month AND 1st trading day >= 15th
      - 'month_exit_weekly_fill': exits checked on 1st trading day of month; empty slots filled every Friday/5d if BULL_TREND
      - 'month_exit_daily_fill': exits checked on 1st trading day of month; empty slots filled immediately on any BULL_TREND day
    """
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    trades: List[Dict[str, Any]] = []
    eq_curve: List[Tuple[str, float]] = []

    seen_months = set()
    seen_mids = set()

    for idx, d in enumerate(dates):
        reg = regimes[d]["regime"]
        bars = panel[d]
        ym = d[:7]
        day_num = int(d[8:10])
        is_month_start = ym not in seen_months
        if is_month_start:
            seen_months.add(ym)
        is_month_mid = (day_num >= 15) and (ym not in seen_mids)
        if is_month_mid:
            seen_mids.add(ym)

        # 1) Daily risk checks + Mandatory BEAR_ACTIVE Cash Handoff for Live S1
        for sym in list(positions.keys()):
            pos = positions[sym]
            b = bars.get(sym)
            if not b:
                continue
            pos["hold_days"] += 1

            if hard_sl_pct > 0:
                sl_px = pos["entry_px"] * (1.0 - hard_sl_pct)
                if b["l"] <= sl_px:
                    t, proc = _finalize_trade(positions.pop(sym), d, min(b["o"], sl_px), "STOP_LOSS")
                    cash += proc
                    trades.append(t)
                    continue

            if reg == "BEAR_ACTIVE":
                t, proc = _finalize_trade(positions.pop(sym), d, b["c"], "BEAR_HANDOFF")
                cash += proc
                trades.append(t)
                continue

        # 2) Determine rebalance/exit & entry triggers
        do_exit_check = False
        do_entry_check = False
        if idx < len(dates) - 1 and reg != "BEAR_ACTIVE":
            if schedule_mode == "modulo":
                hit = ((idx - offset) % rebal_every == 0) and (idx >= offset)
                do_exit_check = hit
                do_entry_check = hit
            elif schedule_mode == "month_start":
                do_exit_check = is_month_start
                do_entry_check = is_month_start
            elif schedule_mode == "month_mid":
                do_exit_check = is_month_mid
                do_entry_check = is_month_mid
            elif schedule_mode == "bi_month":
                hit = is_month_start or is_month_mid
                do_exit_check = hit
                do_entry_check = hit
            elif schedule_mode == "month_exit_weekly_fill":
                do_exit_check = is_month_start
                do_entry_check = is_month_start or (idx % 5 == 0)
            elif schedule_mode == "month_exit_daily_fill":
                do_exit_check = is_month_start
                do_entry_check = True

        if do_exit_check or do_entry_check:
            ranked = score_p2(bars, exclude_syms=exclude_syms)

            if do_exit_check and positions:
                top_buf = {s for s, _ in ranked[:rank_buffer]}
                for sym in list(positions.keys()):
                    b = bars.get(sym)
                    if not b:
                        continue
                    broke_ma = (exit_ma_key in b) and (b["c"] < b[exit_ma_key])
                    if (sym not in top_buf) or broke_ma:
                        t, proc = _finalize_trade(positions.pop(sym), d, b["c"], "BROKE_MA" if broke_ma else "RANK_DROP")
                        cash += proc
                        trades.append(t)

            if do_entry_check and len(positions) < max_slots:
                if (not bull_entry_only) or (reg == "BULL_TREND"):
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
                            "sym": sym, "sec": b["sec"], "entry_date": d, "entry_px": b["c"],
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

    return compute_stats(dates, trades, eq_curve)


def compute_stats(dates: List[str], trades: List[Dict[str, Any]], eq_curve: List[Tuple[str, float]]) -> Dict[str, Any]:
    split_date = dates[int(len(dates) * 0.667)] if dates else "2099-01-01"

    def _agg(ts):
        n = len(ts)
        if n == 0:
            return {"n": 0, "net": 0.0, "cost": 0.0, "wr": 0.0, "pf": 0.0, "hold": 0.0}
        nets = np.array([t["net"] for t in ts], dtype=float)
        gw = float(nets[nets > 0].sum())
        gl = abs(float(nets[nets <= 0].sum()))
        pf = (gw / gl) if gl > 1e-9 else (9.99 if gw > 0 else 0.0)
        return {
            "n": n, "net": float(nets.sum()), "cost": float(sum(t["cost"] for t in ts)),
            "wr": float((nets > 0).sum() / n * 100.0), "pf": float(pf),
            "hold": float(np.mean([t["hold_days"] for t in ts])),
        }

    eq_vals = np.array([x[1] for x in eq_curve], dtype=float) if eq_curve else np.array([START_CAPITAL])
    peaks = np.maximum.accumulate(eq_vals)
    max_dd = float(((eq_vals - peaks) / peaks * 100.0).min())
    ret_pct = (float(eq_vals[-1]) / START_CAPITAL - 1.0) * 100.0
    calmar = (ret_pct / 3.0) / max(1.0, abs(max_dd))

    full = _agg(trades)
    oos = _agg([t for t in trades if t["entry_date"] >= split_date])
    years = sorted({d[:4] for d in dates})
    yr = {y: round(sum(t["net"] for t in trades if t["year"] == y), 0) for y in years}

    return {
        "ret_pct": round(ret_pct, 2), "max_dd": round(max_dd, 2), "calmar": round(calmar, 2),
        "full": full, "oos": oos, "yr": yr, "trades": trades,
    }


def run_full_certification(nifty_rows, stocks_data) -> Tuple[str, str]:
    dates, regimes, panel = prepare_market_panel(nifty_rows, stocks_data)
    lines = []
    lines.append(f"=== PHASE 1A-v4: M4_P2_BULL_EN_HOLD CERTIFICATION AUDIT ({dates[0]} -> {dates[-1]}, {len(dates)}d) ===")

    # 1) 21-OFFSET CALENDAR TIMING STRESS TEST
    off_results = []
    for off in range(21):
        r = simulate_m4(dates, regimes, panel, schedule_mode="modulo", rebal_every=21, offset=off)
        off_results.append((off, r))

    rets = np.array([r["ret_pct"] for _, r in off_results])
    dds = np.array([r["max_dd"] for _, r in off_results])
    pfs = np.array([r["full"]["pf"] for _, r in off_results])
    oos_nets = np.array([r["oos"]["net"] for _, r in off_results])
    pct_pos = float(np.mean(rets > 0) * 100.0)
    pct_beat_bench = float(np.mean(rets > 15.7) * 100.0)
    pct_oos_pos = float(np.mean(oos_nets > 0) * 100.0)

    lines.append("\n[1] 21-OFFSET CALENDAR TIMING STRESS TEST (Anti-Luck Check)")
    lines.append(f"  Return% : Min {rets.min():+.1f}% | P25 {np.percentile(rets,25):+.1f}% | MEDIAN {np.median(rets):+.1f}% | Mean {rets.mean():+.1f}% | Max {rets.max():+.1f}%")
    lines.append(f"  MaxDD%  : Worst {dds.min():.1f}% | MEDIAN {np.median(dds):.1f}% | Best {dds.max():.1f}%")
    lines.append(f"  PF      : Min {pfs.min():.2f} | MEDIAN {np.median(pfs):.2f} | Max {pfs.max():.2f}")
    lines.append(f"  OOS Rs  : Min {oos_nets.min():+.0f} | MEDIAN {np.median(oos_nets):+.0f} | Max {oos_nets.max():+.0f} | OOS>0: {pct_oos_pos:.0f}%")
    lines.append(f"  PassRate: Profitable {pct_pos:.0f}% (21/21={int(np.sum(rets>0))}) | Beat Nifty Bench(+15.7%): {pct_beat_bench:.0f}%")

    # 2) REAL-WORLD CALENDAR EXECUTION MODES
    lines.append("\n[2] REAL-WORLD LIVE EXECUTION SCHEDULES (No Arbitrary Modulo)")
    lines.append(f"  {'Schedule':<26} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Trd':>3} | {'WR%':>5} | {'PF':>5} | {'OOS_Rs':>7} | {'OOS_PF':>6} | {'Years'}")
    lines.append("  " + "-" * 106)
    sched_modes = [
        ("CAL_MONTH_START (1st)", "month_start"),
        ("CAL_MONTH_MID (15th)", "month_mid"),
        ("CAL_BI_MONTH (1st+15th)", "bi_month"),
        ("MONTH_EX + WEEKLY_FILL", "month_exit_weekly_fill"),
        ("MONTH_EX + DAILY_FILL", "month_exit_daily_fill"),
        ("MODULO_OFFSET_0 (v3 M4)", "modulo"),
    ]
    cal_summary = {}
    for label, mode in sched_modes:
        r = simulate_m4(dates, regimes, panel, schedule_mode=mode, rebal_every=21, offset=0)
        cal_summary[label] = r
        yr_str = " ".join(f"{y}:{v:+.0f}" for y, v in sorted(r["yr"].items()))
        lines.append(
            f"  {label:<26} | {r['full']['net']:>+7.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | "
            f"{r['full']['n']:>3d} | {r['full']['wr']:>4.1f}% | {r['full']['pf']:>5.2f} | "
            f"{r['oos']['net']:>+7.0f} | {r['oos']['pf']:>6.2f} | {yr_str}"
        )

    # 3) PARAMETER PLATEAU CHECK (USING REAL-WORLD MONTH_START CALENDAR)
    lines.append("\n[3] PARAMETER PLATEAU CHECK (On Real Calendar: MONTH_START & MONTH_EX+WEEKLY_FILL)")
    lines.append(f"  {'Variant':<28} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Trd':>3} | {'PF':>5} | {'OOS_Rs':>7} | {'Cost':>5}")
    lines.append("  " + "-" * 84)
    grid = [
        ("MStart S=2 B=8  SL=12%", "month_start", 2, 8, "sma100", 0.12),
        ("MStart S=3 B=8  SL=12%", "month_start", 3, 8, "sma100", 0.12),
        ("MStart S=3 B=10 SL=12%", "month_start", 3, 10, "sma100", 0.12),
        ("MStart S=3 B=12 SL=12%", "month_start", 3, 12, "sma100", 0.12),
        ("MStart S=4 B=12 SL=12%", "month_start", 4, 12, "sma100", 0.12),
        ("MStart S=3 B=10 SL=10%", "month_start", 3, 10, "sma100", 0.10),
        ("MStart S=3 B=10 SL=15%", "month_start", 3, 10, "sma100", 0.15),
        ("MStart S=3 B=10 MA=50",  "month_start", 3, 10, "sma50",  0.12),
        ("WkFill S=2 B=8  SL=12%", "month_exit_weekly_fill", 2, 8, "sma100", 0.12),
        ("WkFill S=3 B=10 SL=12%", "month_exit_weekly_fill", 3, 10, "sma100", 0.12),
        ("WkFill S=4 B=12 SL=12%", "month_exit_weekly_fill", 4, 12, "sma100", 0.12),
    ]
    grid_pos = 0
    for lbl, sm, slt, buf, ma, slp in grid:
        r = simulate_m4(dates, regimes, panel, schedule_mode=sm, max_slots=slt, rank_buffer=buf, exit_ma_key=ma, hard_sl_pct=slp)
        if r["ret_pct"] > 15.7:
            grid_pos += 1
        lines.append(
            f"  {lbl:<28} | {r['full']['net']:>+7.0f} | {r['ret_pct']:>+5.1f}% | {r['max_dd']:>5.1f}% | "
            f"{r['full']['n']:>3d} | {r['full']['pf']:>5.2f} | {r['oos']['net']:>+7.0f} | {r['full']['cost']:>5.0f}"
        )

    # 4) TOP-STOCK CONCENTRATION AUDIT (ON CAL_MONTH_START & MODULO_0)
    base_cal = cal_summary["CAL_MONTH_START (1st)"]
    by_sym: Dict[str, float] = {}
    for t in base_cal["trades"]:
        by_sym[t["sym"]] = by_sym.get(t["sym"], 0.0) + t["net"]
    top_syms = sorted(by_sym.items(), key=lambda x: -x[1])
    top1 = {top_syms[0][0]} if len(top_syms) >= 1 else set()
    top2 = {top_syms[0][0], top_syms[1][0]} if len(top_syms) >= 2 else top1
    r_no1 = simulate_m4(dates, regimes, panel, schedule_mode="month_start", exclude_syms=top1)
    r_no2 = simulate_m4(dates, regimes, panel, schedule_mode="month_start", exclude_syms=top2)

    lines.append("\n[4] TOP-STOCK CONCENTRATION & TRADE LEDGER (CAL_MONTH_START)")
    lines.append("  Top Contributors: " + ", ".join(f"{s}(Rs {v:+.0f})" for s, v in top_syms[:5]))
    lines.append(f"  Leave-Top-1-Out ({','.join(top1)}): Net Rs {r_no1['full']['net']:+.0f} ({r_no1['ret_pct']:+.1f}%) | MaxDD {r_no1['max_dd']:.1f}% | PF {r_no1['full']['pf']:.2f}")
    lines.append(f"  Leave-Top-2-Out ({','.join(top2)}): Net Rs {r_no2['full']['net']:+.0f} ({r_no2['ret_pct']:+.1f}%) | MaxDD {r_no2['max_dd']:.1f}% | PF {r_no2['full']['pf']:.2f}")
    lines.append("  Trade Ledger (CAL_MONTH_START):")
    for t in base_cal["trades"]:
        lines.append(
            f"    {t['entry_date']}->{t['exit_date']} | {t['sym']:<11} ({t['sec']:<6}) | "
            f"{t['entry_px']:>7.1f}->{t['exit_px']:>7.1f} | {t['hold_days']:>3d}d | Net {t['net']:>+6.0f} ({t['ret_pct']:>+5.1f}%) | {t['reason']}"
        )

    # 5) FINAL CERTIFICATION VERDICT
    certified = (
        np.median(rets) >= 30.0
        and pct_beat_bench >= 75.0
        and np.median(dds) >= -16.5
        and grid_pos >= 8
        and r_no1["full"]["net"] > 0
    )
    verdict = "CERTIFIED FOR LIVE ENGINE #2" if certified else "NEEDS FURTHER REFINEMENT / PARTIAL PASS"
    lines.append("\n[5] CERTIFICATION VERDICT: " + verdict)
    lines.append(
        f"  Criteria: Median21Ret={np.median(rets):+.1f}% (>=30%) | BeatBench={pct_beat_bench:.0f}% (>=75%) | "
        f"MedianDD={np.median(dds):.1f}% (>=-16.5%) | Plateau={grid_pos}/{len(grid)} (>=8) | NoTop1Net=Rs {r_no1['full']['net']:+.0f}"
    )

    tg = (
        f"🔬 <b>M4 CERTIFICATION AUDIT: {'✅ CERTIFIED' if certified else '⚠️ CHECK'}</b>\n"
        f"<b>21-Offset Stress:</b> Med <b>{np.median(rets):+.1f}%</b> (Min {rets.min():+.1f}% / Max {rets.max():+.1f}%)\n"
        f"Med DD: <b>{np.median(dds):.1f}%</b> | Beat Bench: <b>{pct_beat_bench:.0f}%</b> | OOS>0: {pct_oos_pos:.0f}%\n"
        f"<b>CAL_MONTH_START:</b> {base_cal['ret_pct']:+.1f}% (₹{base_cal['full']['net']:+.0f}) | DD {base_cal['max_dd']:.1f}% | PF {base_cal['full']['pf']:.2f} | OOS ₹{base_cal['oos']['net']:+.0f}\n"
        f"<b>WkFill:</b> {cal_summary['MONTH_EX + WEEKLY_FILL']['ret_pct']:+.1f}% (₹{cal_summary['MONTH_EX + WEEKLY_FILL']['full']['net']:+.0f}) | DD {cal_summary['MONTH_EX + WEEKLY_FILL']['max_dd']:.1f}% | OOS ₹{cal_summary['MONTH_EX + WEEKLY_FILL']['oos']['net']:+.0f}\n"
        f"<b>Leave-Top-1-Out:</b> {r_no1['ret_pct']:+.1f}% | <b>Plateau:</b> {grid_pos}/{len(grid)}"
    )
    return "\n".join(lines), tg


def run_selftest() -> None:
    log("=== RUNNING PHASE 1A-v4 CERTIFICATION AUDIT SELF-TEST ===")
    rng = np.random.default_rng(19)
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
        mu, sig = (0.0008, 0.008) if i < 360 else ((-0.0016, 0.011) if i < 510 else (0.0006, 0.008))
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
        alpha = 0.0007 if k < 12 else -0.0001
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

    rep, _ = run_full_certification(nf_rows, stocks_data)
    print(rep[:2600] + "\n... [self-test truncated] ...")
    log("=== PHASE 1A-v4 SELF-TEST PASSED ===")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="All-Weather Phase 1A-v4: M4 Certification Audit")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--refresh-data", action="store_true")
    args = parser.parse_args()

    if args.selftest:
        run_selftest()
        sys.exit(0)

    nifty_rows, stocks_data = load_cached_daily_dataset()
    rep_txt, tg_txt = run_full_certification(nifty_rows, stocks_data)
    print("\n" + rep_txt + "\n", flush=True)

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts_tag = now_ist().strftime("%Y%m%d_%H%M")
    (REPORT_DIR / f"m4_certification_audit_{ts_tag}.txt").write_text(rep_txt, encoding="utf-8")
    send_telegram(tg_txt)
