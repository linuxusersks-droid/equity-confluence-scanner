import base64
import hashlib
import math
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd
import pyotp
import requests

IST = timezone(timedelta(hours=5, minutes=30))
COLS = ["ts", "open", "high", "low", "close", "volume"]

DAYS = int(os.getenv("DAYS", "300") or "300")
CACHE_DIR = os.getenv("CACHE_DIR", "bt_cache_5m") or "bt_cache_5m"
NIFTY_LOT = int(os.getenv("NIFTY_LOT", "75") or "75")
BNF_LOT = int(os.getenv("BNF_LOT", "30") or "30")
RISK_FREE = 0.065
NIFTY_SLIP = float(os.getenv("NIFTY_SLIP", "0.004") or "0.004")
BNF_SLIP = float(os.getenv("BNF_SLIP", "0.005") or "0.005")
SEND_TG = os.getenv("SEND_TG", "1").strip() == "1"


def send_telegram(msg):
    if not SEND_TG:
        return
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
            timeout=15,
        )
        if r.status_code != 200:
            print(f"Telegram HTTP {r.status_code}: {r.text}")
    except Exception as e:
        print(f"Telegram error: {e}")


def _safe_json(resp, step_name):
    try:
        return resp.json()
    except Exception:
        raise RuntimeError(f"{step_name} non-JSON HTTP {resp.status_code}: {resp.text[:200]}")


def get_fyers_token():
    app_id = os.environ["FYERS_APP_ID"].strip()
    secret_key = os.environ["FYERS_SECRET_KEY"].strip()
    fy_id = os.environ["FYERS_ID"].strip()
    pin = os.environ["FYERS_PIN"].strip()
    totp_key = os.environ["FYERS_TOTP_KEY"].strip()

    s = requests.Session()
    b64 = lambda x: base64.b64encode(x.encode()).decode()

    r1 = _safe_json(
        s.post("https://api-t2.fyers.in/vagator/v2/send_login_otp_v2", json={"fy_id": b64(fy_id), "app_id": "2"}, timeout=20),
        "Fyers OTP init",
    )
    req_key = r1.get("request_key")
    if not req_key:
        raise RuntimeError(f"Fyers OTP init failed: {r1}")

    if int(time.time()) % 30 >= 28:
        time.sleep(3)

    r2 = _safe_json(
        s.post("https://api-t2.fyers.in/vagator/v2/verify_otp", json={"request_key": req_key, "otp": pyotp.TOTP(totp_key).now()}, timeout=20),
        "Fyers TOTP verify",
    )
    req_key = r2.get("request_key")
    if not req_key:
        raise RuntimeError(f"Fyers TOTP verify failed: {r2}")

    r3 = _safe_json(
        s.post("https://api-t2.fyers.in/vagator/v2/verify_pin_v2", json={"request_key": req_key, "identity_type": "pin", "identifier": b64(pin)}, timeout=20),
        "Fyers PIN verify",
    )
    bearer = (r3.get("data") or {}).get("access_token")
    if not bearer:
        raise RuntimeError(f"Fyers PIN verify failed: {r3}")

    app_prefix = app_id.split("-")[0]
    app_type = app_id.split("-")[1] if "-" in app_id else "100"
    redirs = [os.getenv("FYERS_REDIRECT_URI").strip()] if os.getenv("FYERS_REDIRECT_URI") else []
    redirs += [
        "https://trade.fyers.in/api-login/redirect-uri/index.html",
        "https://www.google.com", "https://www.google.com/",
        "https://127.0.0.1:5000", "https://127.0.0.1", "https://fyers.in",
    ]
    auth_code, last_err = None, None
    for redir in redirs:
        try:
            r4 = _safe_json(
                s.post(
                    "https://api-t1.fyers.in/api/v3/token",
                    headers={"Authorization": f"Bearer {bearer}"},
                    json={
                        "fyers_id": fy_id, "app_id": app_prefix, "redirect_uri": redir, "appType": app_type,
                        "code_challenge": "", "state": "None", "scope": "", "nonce": "",
                        "response_type": "code", "create_cookie": True,
                    },
                    allow_redirects=False, timeout=20,
                ),
                f"Fyers token ({redir})",
            )
            qs = parse_qs(urlparse(r4.get("Url") or "").query)
            if "auth_code" in qs:
                auth_code = qs["auth_code"][0]
                break
            last_err = r4
        except Exception as e:
            last_err = str(e)
    if not auth_code:
        raise RuntimeError(f"Fyers auth_code failed: {last_err}")

    app_hash = hashlib.sha256(f"{app_id}:{secret_key}".encode()).hexdigest()
    r5 = _safe_json(
        s.post("https://api-t1.fyers.in/api/v3/validate-authcode", json={"grant_type": "authorization_code", "appIdHash": app_hash, "code": auth_code}, timeout=20),
        "Fyers validate-authcode",
    )
    token = r5.get("access_token")
    if not token:
        raise RuntimeError(f"Fyers token exchange failed: {r5}")
    return token


def fetch_chunked_5m(fyers, fy_sym, end_dt, total_days=DAYS):
    all_candles = []
    cur_end = end_dt
    start_limit = end_dt - timedelta(days=total_days)
    while cur_end > start_limit:
        cur_start = max(start_limit, cur_end - timedelta(days=90))
        req = {
            "symbol": fy_sym, "resolution": "5", "date_format": "0",
            "range_from": str(int(cur_start.timestamp())),
            "range_to": str(int(cur_end.timestamp())), "cont_flag": "1",
        }
        for attempt in range(3):
            time.sleep(0.35)
            try:
                resp = fyers.history(data=req)
                if isinstance(resp, dict) and resp.get("s") == "ok":
                    all_candles.extend(resp.get("candles") or [])
                    break
                if isinstance(resp, dict) and resp.get("s") == "no_data":
                    break
            except Exception:
                pass
            time.sleep(1.0 * (attempt + 1))
        cur_end = cur_start - timedelta(minutes=5)
    if not all_candles:
        return None
    return pd.DataFrame(all_candles, columns=COLS).drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def load_or_download(fyers, fname, fy_sym, end_dt):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, f"{fname}.csv.gz")
    if os.path.exists(path):
        try:
            df = pd.read_csv(path)
            if len(df) > 200:
                print(f"Loaded {fname} from cache ({len(df)} bars, 0 API calls)")
                return df
        except Exception:
            pass
    if fyers is None:
        return None
    print(f"Downloading {fy_sym} ({DAYS}d 5m candles, ~4 API calls)...")
    df = fetch_chunked_5m(fyers, fy_sym, end_dt, total_days=DAYS)
    if df is not None and not df.empty:
        df.to_csv(path, index=False, compression="gzip")
        print(f"Saved {fname} to cache ({len(df)} bars)")
    return df


# ---------------- Black-Scholes + Exact Greeks (Delta, Gamma, Theta, Vega) ----------------
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / 1.4142135623730951))


def _npdf(x):
    return math.exp(-0.5 * x * x) / 2.5066282746310002


def bs_price_and_greeks(S, K, T_years, sigma, opt_type="PE", r=RISK_FREE):
    if T_years <= 1e-6:
        px = max(0.05, (K - S) if opt_type == "PE" else (S - K))
        delta = (-1.0 if S < K else 0.0) if opt_type == "PE" else (1.0 if S > K else 0.0)
        return px, delta, 0.0, 0.0, 0.0
    sqT = math.sqrt(T_years)
    sig_sqT = max(1e-6, sigma * sqT)
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T_years) / sig_sqT
    d2 = d1 - sig_sqT
    nd1 = _npdf(d1)
    disc = math.exp(-r * T_years)

    if opt_type == "CE":
        px = max(0.05, S * _ncdf(d1) - K * disc * _ncdf(d2))
        delta = _ncdf(d1)
        theta_yr = -(S * nd1 * sigma) / (2.0 * sqT) - r * K * disc * _ncdf(d2)
    else:
        px = max(0.05, K * disc * _ncdf(-d2) - S * _ncdf(-d1))
        delta = _ncdf(d1) - 1.0
        theta_yr = -(S * nd1 * sigma) / (2.0 * sqT) + r * K * disc * _ncdf(-d2)

    gamma = nd1 / (S * sig_sqT)
    vega_per_1pct = (S * nd1 * sqT) * 0.01
    theta_day = theta_yr / 252.0
    return px, delta, gamma, theta_day, vega_per_1pct


def intraday_t_years(dte_days, smin):
    rem_day = max(0.02, (930.0 - float(smin)) / 375.0)
    return max(0.05, float(dte_days - 1) + rem_day) / 252.0


def nifty_dte(dt):
    return {0: 3, 1: 2, 2: 5, 3: 4, 4: 3}.get(dt.weekday(), 3)


def bnf_dte(dt):
    rem_cal = max(0, 28 - dt.day)
    dte = int(round(rem_cal * 5.0 / 7.0))
    return dte if dte >= 4 else (dte + 21)


def calc_opt_charges(entry_prem, exit_prem, qty, slip_pct):
    buy_val = entry_prem * qty
    sell_val = exit_prem * qty
    turnover = buy_val + sell_val
    gross = (exit_prem - entry_prem) * qty

    brok = 40.0
    stt = 0.0010 * sell_val
    exch = 0.0003503 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brok + exch + sebi)
    slip = buy_val * slip_pct
    cost = brok + stt + exch + sebi + stamp + gst + slip
    return gross - cost, cost


# ---------------- Data Preparation & Real India VIX Lookup ----------------
def prepare_index_data(raw_df):
    if raw_df is None or raw_df.empty:
        return None, None
    df = raw_df[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["ym"] = t.dt.strftime("%Y-%m")
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)
    if df.empty:
        return None, None

    daily = df.groupby("date").agg(
        ym=("ym", "first"),
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)
    tr = pd.concat([
        daily["d_high"] - daily["d_low"],
        (daily["d_high"] - daily["prev_close"]).abs(),
        (daily["d_low"] - daily["prev_close"]).abs(),
    ], axis=1).max(axis=1)
    daily["atr14"] = tr.shift(1).rolling(14, min_periods=7).mean()
    daily["atr_pct"] = (daily["atr14"] / daily["prev_close"].replace(0, np.nan)) * 100.0
    daily["fallback_iv"] = ((daily["atr_pct"] / 100.0) * 0.65 * math.sqrt(252.0) * 1.15).clip(0.11, 0.35)

    by_day = {}
    for dt, grp in df.groupby("date"):
        by_day[dt] = dict(
            ym=str(grp["ym"].iloc[0]),
            o=grp["open"].to_numpy(dtype=float),
            h=grp["high"].to_numpy(dtype=float),
            l=grp["low"].to_numpy(dtype=float),
            c=grp["close"].to_numpy(dtype=float),
            smin=grp["smin"].to_numpy(dtype=int),
        )
    return daily, by_day


def build_vix_lookup(vix_raw):
    lookup = {}
    if vix_raw is None or vix_raw.empty:
        return lookup
    df = vix_raw[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    for dt, sm, cl in zip(df["date"], df["smin"], df["close"]):
        if float(cl) > 5.0:
            lookup[(dt, int(sm))] = float(cl) / 100.0
    return lookup


def get_bar_iv(dt, sm, fallback_iv, vix_lookup, iv_mult=1.0):
    v = vix_lookup.get((dt, int(sm)))
    if v is not None:
        return max(0.09, min(0.55, v * iv_mult))
    frac = max(0.0, min(1.0, (780.0 - float(sm)) / (780.0 - 555.0)))
    return max(0.09, min(0.55, fallback_iv * iv_mult + 0.008 * frac))


# ---------------- Signal Scanner & Greeks-Exact Option Simulator ----------------
def collect_index_signals(daily_df, by_day, tf="ORB5", side_filter="BOTH", min_body=0.45):
    sigs = []
    end_sm = 555 if tf == "ORB5" else 565
    cutoff_sm = 625 if tf == "ORB5" else 660

    for dt in sorted(daily_df.index.tolist()):
        dr = daily_df.loc[dt]
        pc, fb_iv = dr["prev_close"], dr["fallback_iv"]
        if pd.isna(pc) or pd.isna(fb_iv) or float(pc) <= 0:
            continue
        bars = by_day.get(dt)
        if bars is None or len(bars["c"]) < 15:
            continue
        o, h, l, c, smin = bars["o"], bars["h"], bars["l"], bars["c"], bars["smin"]
        matches = np.where(smin == end_sm)[0]
        if len(matches) == 0:
            continue
        i_end = int(matches[0])
        if i_end >= len(c) - 3:
            continue

        or_o, or_c = float(o[0]), float(c[i_end])
        or_h, or_l = float(np.max(h[:i_end + 1])), float(np.min(l[:i_end + 1]))
        or_rng = or_h - or_l
        if or_rng <= 0 or (abs(or_c - or_o) / or_rng) < min_body:
            continue

        side = "SHORT" if or_c < or_o else "LONG"
        if side_filter != "BOTH" and side != side_filter:
            continue

        entry = or_l if side == "SHORT" else or_h
        sl = or_h if side == "SHORT" else or_l
        sl_pct = abs(entry - sl) / entry * 100.0
        if not (0.12 <= sl_pct <= 1.35):
            continue

        trig_idx = None
        for k in range(i_end + 1, len(c) - 1):
            if smin[k] > cutoff_sm:
                break
            if (side == "SHORT" and l[k] <= entry) or (side == "LONG" and h[k] >= entry):
                trig_idx = k
                break
        if trig_idx is not None:
            sigs.append(dict(
                date=dt, ym=bars["ym"], smin=int(smin[trig_idx]),
                side=side, entry=entry, sl=sl, fb_iv=float(fb_iv),
                bars=bars, trig_idx=trig_idx,
            ))
    return sigs


def sim_index_option(sig, is_bnf, vix_lookup, hold_mins, strike_mode="ATM", opt_sl_pct=None, opt_tgt_pct=None):
    dt = sig["date"]
    bars = sig["bars"]
    t_idx = sig["trig_idx"]
    side = sig["side"]
    entry_spot = sig["entry"]
    sl_spot = sig["sl"]
    opt_type = "PE" if side == "SHORT" else "CE"

    step = 100.0 if is_bnf else 50.0
    qty = BNF_LOT if is_bnf else NIFTY_LOT
    slip_pct = BNF_SLIP if is_bnf else NIFTY_SLIP
    iv_mult = 1.15 if is_bnf else 1.00
    dte = bnf_dte(dt) if is_bnf else nifty_dte(dt)

    atm_k = round(entry_spot / step) * step
    if strike_mode == "1-ITM":
        K = (atm_k + step) if opt_type == "PE" else (atm_k - step)
    else:
        K = atm_k

    ent_sm = int(bars["smin"][t_idx])
    ent_iv = get_bar_iv(dt, ent_sm, sig["fb_iv"], vix_lookup, iv_mult=iv_mult)
    ent_t = intraday_t_years(dte, ent_sm)
    ent_prem, d0, g0, th0, vg0 = bs_price_and_greeks(entry_spot, K, ent_t, ent_iv, opt_type)

    sl_prem = ent_prem * (1.0 - opt_sl_pct) if opt_sl_pct is not None else None
    tgt_prem = ent_prem * (1.0 + opt_tgt_pct) if opt_tgt_pct is not None else None
    max_exit_sm = min(915, ent_sm + hold_mins)

    exit_spot = float(bars["c"][-1])
    exit_sm = int(bars["smin"][-1])
    exit_iv = get_bar_iv(dt, exit_sm, sig["fb_iv"], vix_lookup, iv_mult=iv_mult)
    exit_prem = None

    for j in range(t_idx, len(bars["c"])):
        sm = int(bars["smin"][j])
        hi, lo, cl = float(bars["h"][j]), float(bars["l"][j]), float(bars["c"][j])
        iv_j = get_bar_iv(dt, sm, sig["fb_iv"], vix_lookup, iv_mult=iv_mult)
        t_j = intraday_t_years(dte, sm)

        if (side == "SHORT" and hi >= sl_spot) or (side == "LONG" and lo <= sl_spot):
            exit_spot, exit_sm, exit_iv = sl_spot, sm, iv_j
            exit_prem, _, _, _, _ = bs_price_and_greeks(exit_spot, K, t_j, iv_j, opt_type)
            if sl_prem is not None:
                exit_prem = max(exit_prem, sl_prem)
            break

        if sl_prem is not None:
            adv_spot = hi if side == "SHORT" else lo
            worst_p, _, _, _, _ = bs_price_and_greeks(adv_spot, K, t_j, iv_j, opt_type)
            if worst_p <= sl_prem:
                exit_spot, exit_sm, exit_iv, exit_prem = adv_spot, sm, iv_j, sl_prem
                break

        if tgt_prem is not None:
            fav_spot = lo if side == "SHORT" else hi
            best_p, _, _, _, _ = bs_price_and_greeks(fav_spot, K, t_j, iv_j, opt_type)
            if best_p >= tgt_prem:
                exit_spot, exit_sm, exit_iv, exit_prem = fav_spot, sm, iv_j, tgt_prem
                break

        if sm >= max_exit_sm:
            exit_spot, exit_sm, exit_iv = cl, sm, iv_j
            exit_prem, _, _, _, _ = bs_price_and_greeks(exit_spot, K, t_j, iv_j, opt_type)
            break

    if exit_prem is None:
        exit_prem, _, _, _, _ = bs_price_and_greeks(exit_spot, K, intraday_t_years(dte, exit_sm), exit_iv, opt_type)

    dS = exit_spot - entry_spot
    dt_days = max(0.0, (exit_sm - ent_sm) / 375.0)
    d_iv_pct = (exit_iv - ent_iv) * 100.0
    dg_pts = d0 * dS + 0.5 * g0 * (dS * dS)
    th_pts = th0 * dt_days
    vg_pts = vg0 * d_iv_pct

    net_rs, cost_rs = calc_opt_charges(ent_prem, exit_prem, qty, slip_pct=slip_pct)
    return dict(
        date=dt, ym=sig["ym"], smin=sig["smin"],
        net_pts=(net_rs / qty), net_rs=net_rs, cost_rs=cost_rs,
        outlay=ent_prem * qty, dg_pts=dg_pts, th_pts=th_pts, vg_pts=vg_pts,
    )


def evaluate_set(sigs, label, is_bnf, vix_lookup, hold_mins, strike_mode="ATM", opt_sl=None, opt_tgt=None):
    rows = [
        sim_index_option(s, is_bnf, vix_lookup, hold_mins, strike_mode, opt_sl, opt_tgt)
        for s in sigs
    ]
    if len(rows) < 20:
        return None
    df = pd.DataFrame(rows).sort_values(["date", "smin"]).reset_index(drop=True)
    n = len(df)
    arr = df["net_rs"].to_numpy(dtype=float)

    def _m(x):
        tot = float(x.sum())
        gp = float(x[x > 0].sum())
        gl = float(-x[x < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(x)
        dd = float(np.max(np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:] - eq))
        return tot, pf, dd

    tot, pf, dd = _m(arr)
    split = int(n * 0.60)
    is_t, _, _ = _m(arr[:split])
    oos_t, oos_pf, _ = _m(arr[split:])
    wr = float((arr > 0).mean() * 100.0)
    ms = df.groupby("ym")["net_rs"].sum()
    grn = f"{int((ms > 0).sum())}/{len(ms)}"
    passed = (n >= 40 and tot > 0 and is_t > 0 and oos_t > 0 and pf >= 1.25 and oos_pf >= 1.05 and int((ms > 0).sum()) >= math.ceil(len(ms) * 0.70))

    return dict(
        label=label, stat="PASS" if passed else "FAIL", trd=n, wr=round(wr, 1),
        pf=round(pf, 2), oos=round(oos_pf, 2), grn=grn,
        pts=round(float(df["net_pts"].sum()), 1),
        net=int(round(tot)), dd=int(round(dd)), rdd=round(tot / max(dd, 1.0), 2),
        worst=int(round(float(np.min(arr)))), outlay=int(round(float(df["outlay"].mean()))),
        avg_dg=round(float(df["dg_pts"].mean()), 1),
        avg_th=round(float(df["th_pts"].mean()), 1),
        avg_vg=round(float(df["vg_pts"].mean()), 1),
    )


def main():
    from fyers_apiv3 import fyersModel

    now = datetime.now(IST)
    need_dl = any(
        not os.path.exists(os.path.join(CACHE_DIR, f"{fn}.csv.gz"))
        for fn in ["NIFTY50", "NIFTYBANK", "INDIAVIX"]
    )
    fyers = None
    if need_dl:
        app_id = os.environ["FYERS_APP_ID"].strip()
        token = get_fyers_token()
        fyers = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")

    n_raw = load_or_download(fyers, "NIFTY50", "NSE:NIFTY50-INDEX", now)
    b_raw = load_or_download(fyers, "NIFTYBANK", "NSE:NIFTYBANK-INDEX", now)
    v_raw = load_or_download(fyers, "INDIAVIX", "NSE:INDIAVIX-INDEX", now)

    n_daily, n_byday = prepare_index_data(n_raw)
    b_daily, b_byday = prepare_index_data(b_raw)
    vix_lookup = build_vix_lookup(v_raw)

    print(
        f"\nDATA READY -> Nifty50: {len(n_daily) if n_daily is not None else 0}d | "
        f"BankNifty: {len(b_daily) if b_daily is not None else 0}d | "
        f"Real India VIX 5m bars: {len(vix_lookup)} | Lots: NIFTY={NIFTY_LOT}, BNF={BNF_LOT}\n"
    )

    hdr = f"{'INDEX OPTION VARIANT (Real VIX + Greeks)':<41} | {'STAT':<4} | {'TRD':>3} | {'WIN%':>5} | {'PF':>4} | {'OOS':>4} | {'GRN':>5} | {'NET PTS':>7} | {'NET ₹':>9} | {'MAX DD':>7} | {'1LOT ₹':>6} | {'D+G/Th/Vg':>11}"

    all_res = []
    for idx_name, is_bnf, ddf, bdict in [
        ("NIFTY 50 WEEKLY OPTIONS", False, n_daily, n_byday),
        ("BANK NIFTY MONTHLY OPTIONS", True, b_daily, b_byday),
    ]:
        if ddf is None or not bdict:
            print(f"Skipping {idx_name} (data unavailable).")
            continue
        s5_both  = collect_index_signals(ddf, bdict, "ORB5",  "BOTH")
        s5_short = collect_index_signals(ddf, bdict, "ORB5",  "SHORT")
        s5_long  = collect_index_signals(ddf, bdict, "ORB5",  "LONG")
        s15_both = collect_index_signals(ddf, bdict, "ORB15", "BOTH")
        s15_sh   = collect_index_signals(ddf, bdict, "ORB15", "SHORT")
        s15_lg   = collect_index_signals(ddf, bdict, "ORB15", "LONG")

        configs = [
            (f"{idx_name[:5]} ORB5  BOTH  | ATM   | 10m Hold",          s5_both,  10, "ATM",   None, None),
            (f"{idx_name[:5]} ORB5  BOTH  | ATM   | 15m Hold",          s5_both,  15, "ATM",   None, None),
            (f"{idx_name[:5]} ORB5  BOTH  | 1-ITM | 15m Hold",          s5_both,  15, "1-ITM", None, None),
            (f"{idx_name[:5]} ORB5  BOTH  | ATM   | 15m -15/+20%",      s5_both,  15, "ATM",   0.15, 0.20),
            (f"{idx_name[:5]} ORB5  BOTH  | ATM   | 30m Hold",          s5_both,  30, "ATM",   None, None),
            (f"{idx_name[:5]} ORB5  BOTH  | ATM   | EOD Hold",         s5_both, 360, "ATM",   None, None),
            (f"{idx_name[:5]} ORB5  SHORT | ATM   | 15m Hold",          s5_short, 15, "ATM",   None, None),
            (f"{idx_name[:5]} ORB5  LONG  | ATM   | 15m Hold",          s5_long,  15, "ATM",   None, None),
            (f"{idx_name[:5]} ORB15 BOTH  | ATM   | 10m Hold",          s15_both, 10, "ATM",   None, None),
            (f"{idx_name[:5]} ORB15 BOTH  | ATM   | 15m Hold",          s15_both, 15, "ATM",   None, None),
            (f"{idx_name[:5]} ORB15 BOTH  | 1-ITM | 15m Hold",          s15_both, 15, "1-ITM", None, None),
            (f"{idx_name[:5]} ORB15 BOTH  | ATM   | 15m -15/+20%",      s15_both, 15, "ATM",   0.15, 0.20),
            (f"{idx_name[:5]} ORB15 BOTH  | ATM   | 30m Hold",          s15_both, 30, "ATM",   None, None),
            (f"{idx_name[:5]} ORB15 BOTH  | ATM   | EOD Hold",         s15_both,360, "ATM",   None, None),
            (f"{idx_name[:5]} ORB15 SHORT | ATM   | 15m Hold",          s15_sh,   15, "ATM",   None, None),
            (f"{idx_name[:5]} ORB15 LONG  | ATM   | 15m Hold",          s15_lg,   15, "ATM",   None, None),
        ]

        print("=" * len(hdr))
        print(f"PART — {idx_name} (1 Lot = {BNF_LOT if is_bnf else NIFTY_LOT} Qty, Slip = {(BNF_SLIP if is_bnf else NIFTY_SLIP)*100:.1f}%)")
        print("=" * len(hdr))
        print(hdr)
        print("-" * len(hdr))
        for lbl, sigs, hm, sm, osl, otgt in configs:
            r = evaluate_set(sigs, lbl, is_bnf, vix_lookup, hm, sm, osl, otgt)
            if r:
                all_res.append(r)
                g_str = f"{r['avg_dg']:+.0f}/{r['avg_th']:+.0f}/{r['avg_vg']:+.0f}"
                print(
                    f"{r['label']:<41} | {r['stat']:<4} | {r['trd']:>3} | {r['wr']:>4.1f}% | {r['pf']:>4.2f} | "
                    f"{r['oos']:>4.2f} | {r['grn']:>5} | {r['pts']:>+7.1f} | {r['net']:>+9d} | {r['dd']:>7d} | ₹{r['outlay']:>5d} | {g_str:>11}"
                )
        print("=" * len(hdr) + "\n")

    all_res.sort(key=lambda x: (0 if x["stat"] == "PASS" else 1, -x["net"]))
    tg = [
        "⚡ <b>NIFTY &amp; BANK NIFTY 10-15m OPTION BUYING (Real VIX)</b>",
        f"Passed: <b>{sum(1 for x in all_res if x['stat']=='PASS')}</b> / {len(all_res)}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for r in all_res[:6]:
        ic = "✅" if r["stat"] == "PASS" else "❌"
        tg.append(
            f"{ic} <b>{r['label']}</b>\n"
            f"   WR {r['wr']}% ({r['trd']} trd) | PF <b>{r['pf']}</b> | OOS <b>{r['oos']}</b> | Grn {r['grn']}\n"
            f"   Net: <b>{r['pts']:+.0f} pts (₹{r['net']:+d})</b> | DD: ₹{r['dd']}"
        )
    send_telegram("\n".join(tg))


if __name__ == "__main__":
    main()
