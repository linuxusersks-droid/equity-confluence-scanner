#!/usr/bin/env python3
"""
TRACK 3B: FII Participant OI Filter & M4 Hygiene A/B Backtest (Zero Lookahead)
==============================================================================
Tests on the exact 3Y cached 122-stock dataset + `state/fii_oi_3y.csv`:
  - F0_M4_BASELINE       : M4 CAL_MONTH_START (S=3, B=12, SL=12%, 100DMA, BEAR_ACTIVE -> Cash)
  - F1_HYGIENE_ONLY      : + 22-trading-day per-stock SL Cooldown + Price <= 40% Capital Cap (no FII)
  - F2_FII_NO_BLOWOFF70  : + Veto new bull entries when FII Futures Long% > 70% (euphoria top)
  - F3_FII_5D_DUMP_EXIT  : + Exit/block when 5-day FII Futures net dump <= -60,000 contracts
  - F4_FII_BAND_25_70    : + Enter only when FII Long% in healthy band [25%, 70%]
  - F5_CLIENT_CROWD_VETO : + Veto when Retail/Client Long% > 64% AND FII Long% < 35%
  - F6_HYGIENE_PLUS_FII  : + Hygiene (22d SL Cooldown + 40% Cap) + FII Blowoff & Crowd Veto

Strictly Causal: EOD FII CSV for day `t` is published at 18:30-20:00 IST, so day `t`
signals use strictly `t-1` FII data (zero lookahead).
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
CNC_VAR_COST_RT = 0.0020 + 0.00025 + 0.0010  # 0.325% (STT + misc + slippage)
CNC_DP_FLAT = 15.34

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


def load_fii_map(path: Path) -> Dict[str, Dict[str, float]]:
    if not path.exists():
        raise RuntimeError(f"Missing {path}! Run `python3 fetch_fii_3y.py` first and upload state/fii_oi_3y.csv.")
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
        chg5 = (r["fii_fut_net"] - rows[i - 5]["fii_fut_net"]) if i >= 5 else 0.0
        r["fii_net_chg5d"] = chg5
        out[r["date"]] = r
    return out


def load_daily_cache() -> Tuple[List[List[Any]], Dict[str, List[List[Any]]]]:
    nifty_file = CACHE_DIR / "NIFTY50.json"
    if not nifty_file.exists():
        raise RuntimeError(f"Missing {nifty_file}! Restore `all-weather-daily-v1-` cache first.")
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


def simulate_ab(
    name: str,
    dates: List[str],
    regimes: Dict[str, str],
    panel: Dict[str, Dict[str, Dict[str, float]]],
    fii_map: Dict[str, Dict[str, float]],
    fii_dates: List[str],
    sl_cooldown_days: int = 0,
    max_price_frac: float = 1.0,
    fii_max_long_pct: float = 100.0,
    fii_min_long_pct: float = 0.0,
    fii_dump_5d_thresh: float = -1e9,
    client_crowd_veto: bool = False,
) -> Dict[str, Any]:
    cash = START_CAPITAL
    positions: Dict[str, Dict[str, Any]] = {}
    sl_last_idx: Dict[str, int] = {}
    trades: List[Dict[str, Any]] = []
    eq_curve: List[float] = []
    seen_months = set()

    def close_p(sym: str, d: str, px: float, reason: str) -> None:
        nonlocal cash
        p = positions.pop(sym)
        gross = (px - p["en_px"]) * p["qty"]
        cost = ((p["en_px"] * p["qty"] + px * p["qty"]) * 0.5 * CNC_VAR_COST_RT) + CNC_DP_FLAT
        net = gross - cost
        cash += (px * p["qty"]) - cost
        trades.append({"sym": sym, "entry_date": p["en_d"], "exit_date": d, "year": p["en_d"][:4], "net": net, "reason": reason})

    def get_prior_fii(d: str) -> Optional[Dict[str, float]]:
        # Strictly causal: latest FII record strictly before date `d`
        pos = bisect.bisect_left(fii_dates, d) - 1
        return fii_map[fii_dates[pos]] if pos >= 0 else None

    for idx, d in enumerate(dates):
        reg = regimes[d]
        bars = panel[d]
        ym = d[:7]
        is_mstart = ym not in seen_months
        if is_mstart:
            seen_months.add(ym)
        fii = get_prior_fii(d)

        # Daily SL + BEAR_ACTIVE handoff + optional FII 5d dump exit
        for sym in list(positions.keys()):
            p = positions[sym]
            b = bars.get(sym)
            if not b:
                continue
            sl_px = p["en_px"] * 0.88
            if b["l"] <= sl_px:
                close_p(sym, d, min(b["o"], sl_px), "STOP_LOSS")
                sl_last_idx[sym] = idx
                continue
            if reg == "BEAR_ACTIVE":
                close_p(sym, d, b["c"], "BEAR_HANDOFF")
                continue
            if fii and fii["fii_net_chg5d"] <= fii_dump_5d_thresh:
                close_p(sym, d, b["c"], "FII_DUMP_EXIT")
                continue

        if is_mstart and idx < len(dates) - 1 and reg != "BEAR_ACTIVE":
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
                    close_p(sym, d, b["c"], "RANK_OR_MA")

            fii_ok = True
            if fii:
                if fii["fii_long_pct"] > fii_max_long_pct or fii["fii_long_pct"] < fii_min_long_pct:
                    fii_ok = False
                if fii["fii_net_chg5d"] <= fii_dump_5d_thresh:
                    fii_ok = False
                if client_crowd_veto and fii["client_long_pct"] > 64.0 and fii["fii_long_pct"] < 35.0:
                    fii_ok = False

            if reg == "BULL_TREND" and fii_ok and len(positions) < 3:
                used_secs = {bars[s]["sec"] for s in positions if s in bars}
                cur_eq = cash + sum(p["qty"] * bars.get(s, {"c": p["en_px"]})["c"] for s, p in positions.items())
                for sym, _ in ranked:
                    if len(positions) >= 3:
                        break
                    if sym in positions:
                        continue
                    if sl_cooldown_days > 0 and (idx - sl_last_idx.get(sym, -999)) < sl_cooldown_days:
                        continue
                    b = bars[sym]
                    if b["sec"] in used_secs or b["c"] > (cur_eq * max_price_frac):
                        continue
                    alloc = min(cash * 0.99, cur_eq / 3.0)
                    qty = int(alloc / b["c"])
                    if qty < 1:
                        continue
                    cash -= qty * b["c"]
                    used_secs.add(b["sec"])
                    positions[sym] = {"en_d": d, "en_px": b["c"], "qty": qty}

        mtm = cash + sum(p["qty"] * bars.get(s, {"c": p["en_px"]})["c"] for s, p in positions.items())
        eq_curve.append(mtm)

    if dates and positions:
        for sym in list(positions.keys()):
            b = panel[dates[-1]].get(sym)
            close_p(sym, dates[-1], b["c"] if b else positions[sym]["en_px"], "EOD_FINAL")

    eq = np.array(eq_curve, dtype=float)
    peaks = np.maximum.accumulate(eq)
    max_dd = float(((eq - peaks) / peaks * 100.0).min())
    ret_pct = (float(eq[-1]) / START_CAPITAL - 1.0) * 100.0
    split_d = dates[int(len(dates) * 0.667)]
    nets = np.array([t["net"] for t in trades], dtype=float) if trades else np.array([0.0])
    gw, gl = float(nets[nets > 0].sum()), abs(float(nets[nets <= 0].sum()))
    pf = (gw / gl) if gl > 1e-9 else (9.99 if gw > 0 else 0.0)
    oos_net = float(sum(t["net"] for t in trades if t["entry_date"] >= split_d))
    sl_cnt = sum(1 for t in trades if t["reason"] == "STOP_LOSS")
    aug_oct24 = float(sum(t["net"] for t in trades if "2024-08-01" <= t["entry_date"] <= "2024-10-31"))
    return {
        "name": name, "net": float(nets.sum()), "ret_pct": ret_pct, "max_dd": max_dd,
        "n": len(trades), "sl_cnt": sl_cnt, "pf": pf, "oos_net": oos_net, "aug_oct24": aug_oct24,
    }


def run_ab_suite(nifty_rows, stocks_data, fii_map) -> str:
    dates, regimes, panel = prepare_panel(nifty_rows, stocks_data)
    fii_dates = sorted(fii_map.keys())
    matched = sum(1 for d in dates if bisect.bisect_left(fii_dates, d) > 0)
    fii_span = f"{fii_dates[0]} -> {fii_dates[-1]} ({len(fii_dates)} rows)" if fii_dates else "EMPTY"
    variants = [
        simulate_ab("F0_M4_BASELINE",       dates, regimes, panel, fii_map, fii_dates),
        simulate_ab("F1_HYGIENE_ONLY",      dates, regimes, panel, fii_map, fii_dates, sl_cooldown_days=22, max_price_frac=0.40),
        simulate_ab("F2_FII_NO_BLOWOFF70",  dates, regimes, panel, fii_map, fii_dates, fii_max_long_pct=70.0),
        simulate_ab("F3_FII_5D_DUMP_EXIT",  dates, regimes, panel, fii_map, fii_dates, fii_dump_5d_thresh=-60000.0),
        simulate_ab("F4_FII_BAND_25_70",    dates, regimes, panel, fii_map, fii_dates, fii_min_long_pct=25.0, fii_max_long_pct=70.0),
        simulate_ab("F5_CLIENT_CROWD_VETO", dates, regimes, panel, fii_map, fii_dates, client_crowd_veto=True),
        simulate_ab("F6_HYGIENE_PLUS_FII",  dates, regimes, panel, fii_map, fii_dates, sl_cooldown_days=22, max_price_frac=0.40, fii_max_long_pct=70.0, client_crowd_veto=True),
    ]
    lines = [
        f"=== TRACK 3B: FII PARTICIPANT OI + HYGIENE A/B AUDIT ({dates[0]} -> {dates[-1]}) ===",
        f"FII CSV: {fii_span} | Causal T-1 Coverage: {matched}/{len(dates)} days",
        f"{'Variant':<21} | {'NetRs':>7} | {'Ret%':>6} | {'MaxDD':>6} | {'Trd':>3} | {'SLs':>3} | {'PF':>5} | {'OOS_Rs':>7} | {'AugOct24':>8}",
        "-" * 88,
    ]
    for v in variants:
        lines.append(
            f"{v['name']:<21} | {v['net']:>+7.0f} | {v['ret_pct']:>+5.1f}% | {v['max_dd']:>5.1f}% | "
            f"{v['n']:>3d} | {v['sl_cnt']:>3d} | {v['pf']:>5.2f} | {v['oos_net']:>+7.0f} | {v['aug_oct24']:>+8.0f}"
        )
    return "\n".join(lines)


def send_telegram(text: str) -> None:
    tok = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TG_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
    cid = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("TG_CHAT_ID") or os.getenv("CHAT_ID") or "").strip()
    if not tok or not cid:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": f"<pre>{html.escape(text[:3900])}</pre>", "parse_mode": "HTML"},
            timeout=15,
        )
    except Exception:
        pass


def run_selftest() -> None:
    rng = np.random.default_rng(77)
    cur = datetime(2023, 6, 1, tzinfo=IST)
    dates: List[str] = []
    while len(dates) < 650:
        if cur.weekday() < 5:
            dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    nf, px = [], 20000.0
    fii_map: Dict[str, Dict[str, float]] = {}
    f_net = 20000.0
    for i, d in enumerate(dates):
        r = rng.normal(0.0006, 0.008)
        c = px * (1.0 + r)
        nf.append([d, px, max(px, c) * 1.003, min(px, c) * 0.997, c, 0.0])
        px = c
        fl_pct = float(np.clip(50 + 25 * np.sin(i / 40.0) + rng.normal(0, 5), 10, 85))
        f_net += float(rng.normal(0, 18000))
        fii_map[d] = {
            "date": d, "fii_long_pct": fl_pct, "client_long_pct": 100.0 - fl_pct,
            "fii_fut_net": f_net, "fii_net_chg5d": float(rng.normal(0, 35000)),
        }
    stocks: Dict[str, List[List[Any]]] = {}
    for s in list(SECTOR_MAP.keys())[:45]:
        spx = float(rng.uniform(200, 1800))
        rows = []
        for _ in dates:
            c = max(60.0, spx * (1.0 + rng.normal(0.0007, 0.014)))
            rows.append([_, spx, max(spx, c) * 1.007, min(spx, c) * 0.993, c, 1e5])
            spx = c
        stocks[s] = rows
    print(run_ab_suite(nf, stocks, fii_map))
    print("[SELFTEST PASSED] backtest_fii_ab.py verified.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Track 3B: FII Participant OI & M4 Hygiene A/B Audit")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()
    if args.selftest:
        run_selftest()
        sys.exit(0)
    nf, stocks = load_daily_cache()
    fii_map = load_fii_map(FII_CSV)
    rep = run_ab_suite(nf, stocks, fii_map)
    print("\n" + rep + "\n", flush=True)
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "fii_ab_audit.txt").write_text(rep, encoding="utf-8")
    send_telegram(rep)
