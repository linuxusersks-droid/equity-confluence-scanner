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
NIFTY_LOT = int(os.getenv("NIFTY_LOT", "65") or "65")
OPT_SELL_STT = float(os.getenv("OPT_SELL_STT", "0.0015") or "0.0015")
BASE_SLIP = float(os.getenv("BASE_SLIP", "0.004") or "0.004")
STRESS_SLIP = float(os.getenv("STRESS_SLIP", "0.008") or "0.008")
RISK_FREE = 0.065
SEND_TG = os.getenv("SEND_TG", "1").strip() == "1"

HEAVYWEIGHTS = [
    "HDFCBANK", "RELIANCE", "ICICIBANK", "INFY", "TCS",
    "LT", "ITC", "SBIN", "BHARTIARTL", "KOTAKBANK", "AXISBANK",
]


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


# ---------------- Black-Scholes & 2026 Updated F&O Cost Model ----------------
def _ncdf(x):
    return 0.5 * (1.0 + math.erf(x / 1.4142135623730951))


def bs_pe_price(S, K, T_years, sigma, r=RISK_FREE):
    if T_years <= 1e-6:
        return max(0.05, K - S)
    sqT = math.sqrt(T_years)
    sig_sqT = max(1e-6, sigma * sqT)
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T_years) / sig_sqT
    d2 = d1 - sig_sqT
    return max(0.05, K * math.exp(-r * T_years) * _ncdf(-d2) - S * _ncdf(-d1))


def intraday_t_years(dte_days, smin):
    rem_day = max(0.02, (930.0 - float(smin)) / 375.0)
    return max(0.05, float(dte_days - 1) + rem_day) / 252.0


def nifty_dte(dt):
    return {0: 3, 1: 2, 2: 5, 3: 4, 4: 3}.get(dt.weekday(), 3)


def calc_opt_net_2026(entry_prem, exit_prem, qty=NIFTY_LOT, slip_pct=BASE_SLIP):
    buy_val = entry_prem * qty
    sell_val = exit_prem * qty
    turnover = buy_val + sell_val
    gross = (exit_prem - entry_prem) * qty

    brok = 40.0
    stt = OPT_SELL_STT * sell_val
    exch = 0.0003503 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_val
    gst = 0.18 * (brok + exch + sebi)
    slip = buy_val * slip_pct
    cost = brok + stt + exch + sebi + stamp + gst + slip
    return gross - cost, cost


# ---------------- Nifty Proxy-VWAP & Real India VIX Builder ----------------
def build_heavyweight_turnover_map():
    tv_series = None
    loaded = 0
    for sym in HEAVYWEIGHTS:
        path = os.path.join(CACHE_DIR, f"{sym}.csv.gz")
        if not os.path.exists(path):
            continue
        try:
            df = pd.read_csv(path, usecols=["ts", "close", "volume"]).drop_duplicates("ts")
            s = pd.Series((df["close"].astype(float) * df["volume"].astype(float)).to_numpy(), index=df["ts"].to_numpy())
            tv_series = s if tv_series is None else tv_series.add(s, fill_value=0.0)
            loaded += 1
        except Exception:
            continue
    print(f"Proxy-VWAP volume weights built from {loaded}/{len(HEAVYWEIGHTS)} cached Nifty heavyweights (0 API calls)")
    return tv_series.to_dict() if tv_series is not None else {}


def prepare_nifty_and_vix(n_raw, v_raw, tv_map):
    df = n_raw[COLS].drop_duplicates("ts").sort_values("ts").copy()
    t = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    df["date"] = t.dt.date
    df["ym"] = t.dt.strftime("%Y-%m")
    df["smin"] = t.dt.hour * 60 + t.dt.minute
    df = df[(df["smin"] >= 555) & (df["smin"] <= 925)].reset_index(drop=True)

    spot_v = df["volume"].astype(float)
    if float(spot_v.sum()) > 0:
        w = spot_v.replace(0, 1.0)
    elif tv_map:
        w = df["ts"].map(tv_map).fillna(1.0).astype(float).replace(0, 1.0)
    else:
        w = pd.Series(1.0, index=df.index)

    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    df["vwap"] = (tp * w).groupby(df["date"]).cumsum() / w.groupby(df["date"]).cumsum()

    daily = df.groupby("date").agg(
        ym=("ym", "first"),
        d_open=("open", "first"),
        d_high=("high", "max"),
        d_low=("low", "min"),
        d_close=("close", "last"),
    ).sort_index()
    daily["prev_close"] = daily["d_close"].shift(1)
    daily["gap_pct"] = (daily["d_open"] - daily["prev_close"]) / daily["prev_close"].replace(0, np.nan) * 100.0
    tr = pd.concat([
        daily["d_high"] - daily["d_low"],
        (daily["d_high"] - daily["prev_close"]).abs(),
        (daily["d_low"] - daily["prev_close"]).abs(),
    ], axis=1).max(axis=1)
    daily["atr14"] = tr.shift(1).rolling(14, min_periods=7).mean()
    daily["fb_iv"] = ((daily["atr14"] / daily["prev_close"].replace(0, np.nan)) * 0.65 * math.sqrt(252.0) * 1.15).clip(0.11, 0.35)

    by_day = {}
    for dt, grp in df.groupby("date"):
        by_day[dt] = dict(
            ym=str(grp["ym"].iloc[0]),
            o=grp["open"].to_numpy(dtype=float),
            h=grp["high"].to_numpy(dtype=float),
            l=grp["low"].to_numpy(dtype=float),
            c=grp["close"].to_numpy(dtype=float),
            vw=grp["vwap"].to_numpy(dtype=float),
            smin=grp["smin"].to_numpy(dtype=int),
        )

    vix_bar = {}
    vix_daily_prev = {}
    if v_raw is not None and not v_raw.empty:
        vdf = v_raw[COLS].drop_duplicates("ts").sort_values("ts").copy()
        vt = pd.to_datetime(vdf["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
        vdf["date"] = vt.dt.date
        vdf["smin"] = vt.dt.hour * 60 + vt.dt.minute
        vdf = vdf[(vdf["smin"] >= 555) & (vdf["smin"] <= 925)]
        for dt, sm, cl in zip(vdf["date"], vdf["smin"], vdf["close"]):
            if float(cl) > 5.0:
                vix_bar[(dt, int(sm))] = float(cl) / 100.0
        vd = vdf.groupby("date")["close"].last().sort_index().shift(1)
        for dt, val in vd.items():
            if pd.notna(val) and float(val) > 5.0:
                vix_daily_prev[dt] = float(val) / 100.0

    return daily, by_day, vix_bar, vix_daily_prev


def get_iv(dt, sm, fb_iv, vix_bar):
    v = vix_bar.get((dt, int(sm)))
    if v is not None:
        return max(0.09, min(0.55, v))
    frac = max(0.0, min(1.0, (780.0 - float(sm)) / (780.0 - 555.0)))
    return max(0.09, min(0.55, fb_iv + 0.008 * frac))


# ---------------- Filtered Nifty PE-Only ORB5 Backtester ----------------
def run_pe_variant(
    daily, by_day, vix_bar, vix_prev, label,
    hold_mins=10, strike_mode="ATM", min_body=0.45, cutoff_sm=625,
    require_vwap=False, gap_min=-9.9, gap_max=9.9,
    vix_min=0.0, vix_max=99.0, vix_rising_open=False, vix_above_prev=False,
):
    rows = []
    for dt in sorted(daily.index.tolist()):
        dr = daily.loc[dt]
        pc, gap, fb_iv = dr["prev_close"], dr["gap_pct"], dr["fb_iv"]
        if pd.isna(pc) or pd.isna(gap) or pd.isna(fb_iv):
            continue
        gap = float(gap)
        if not (gap_min <= gap <= gap_max):
            continue

        bars = by_day.get(dt)
        if bars is None or len(bars["c"]) < 15 or bars["smin"][0] != 555:
            continue

        o, h, l, c, vw, smin = bars["o"], bars["h"], bars["l"], bars["c"], bars["vw"], bars["smin"]
        or_rng = float(h[0] - l[0])
        if or_rng <= 0 or c[0] >= o[0] or ((o[0] - c[0]) / or_rng) < min_body:
            continue

        entry_spot, sl_spot = float(l[0]), float(h[0])
        sl_pct = (sl_spot - entry_spot) / entry_spot * 100.0
        if not (0.12 <= sl_pct <= 1.20):
            continue

        trig_idx = None
        for k in range(1, len(c) - 1):
            if smin[k] > cutoff_sm:
                break
            if l[k] <= entry_spot:
                trig_idx = k
                break
        if trig_idx is None:
            continue

        ent_sm = int(smin[trig_idx])
        if require_vwap:
            prev_vw = float(vw[trig_idx - 1])
            if not (c[0] < vw[0] and entry_spot < prev_vw):
                continue

        ent_iv = get_iv(dt, ent_sm, float(fb_iv), vix_bar)
        vix_val = ent_iv * 100.0
        if not (vix_min <= vix_val <= vix_max):
            continue

        open_iv = get_iv(dt, 555, float(fb_iv), vix_bar)
        if vix_rising_open and ent_iv <= open_iv:
            continue

        prev_v = vix_prev.get(dt)
        if vix_above_prev and (prev_v is None or ent_iv <= prev_v):
            continue

        dte = nifty_dte(dt)
        atm_k = round(entry_spot / 50.0) * 50.0
        K = (atm_k + 50.0) if strike_mode == "1-ITM" else atm_k

        ent_prem = bs_pe_price(entry_spot, K, intraday_t_years(dte, ent_sm), ent_iv)
        max_exit_sm = min(915, ent_sm + hold_mins)
        exit_prem = None

        for j in range(trig_idx, len(c)):
            sm = int(smin[j])
            iv_j = get_iv(dt, sm, float(fb_iv), vix_bar)
            t_j = intraday_t_years(dte, sm)

            if float(h[j]) >= sl_spot:
                exit_prem = bs_pe_price(sl_spot, K, t_j, iv_j)
                break

            if sm >= max_exit_sm:
                exit_prem = bs_pe_price(float(c[j]), K, t_j, iv_j)
                break

        if exit_prem is None:
            sm_last = int(smin[-1])
            exit_prem = bs_pe_price(float(c[-1]), K, intraday_t_years(dte, sm_last), get_iv(dt, sm_last, float(fb_iv), vix_bar))

        net_base, _ = calc_opt_net_2026(ent_prem, exit_prem, NIFTY_LOT, BASE_SLIP)
        net_stress, _ = calc_opt_net_2026(ent_prem, exit_prem, NIFTY_LOT, STRESS_SLIP)
        rows.append(dict(
            date=dt, ym=bars["ym"], smin=ent_sm,
            net_base=net_base, net_stress=net_stress,
            pts_base=net_base / NIFTY_LOT, outlay=ent_prem * NIFTY_LOT,
        ))

    if len(rows) < 10:
        return dict(
            label=label, stat="LOW_N", trd=len(rows), wr=0.0, pf=0.0, oos=0.0,
            grn="0/0", tot_pts=0.0, avg_pts=0.0, net=0, stress=0, dd=0, rdd=0.0, no_top3=0, outlay=0,
        )

    df = pd.DataFrame(rows).sort_values(["date", "smin"]).reset_index(drop=True)
    n = len(df)
    arr = df["net_base"].to_numpy(dtype=float)
    st_arr = df["net_stress"].to_numpy(dtype=float)

    def _m(x):
        tot = float(x.sum())
        gp = float(x[x > 0].sum())
        gl = float(-x[x < 0].sum())
        pf = (gp / gl) if gl > 0 else (9.99 if gp > 0 else 0.0)
        eq = np.cumsum(x)
        dd = float(np.max(np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:] - eq))
        return tot, pf, dd

    tot, pf, dd = _m(arr)
    st_tot, _, _ = _m(st_arr)
    split = int(n * 0.60)
    is_t, _, _ = _m(arr[:split])
    oos_t, oos_pf, _ = _m(arr[split:])
    wr = float((arr > 0).mean() * 100.0)
    ms = df.groupby("ym")["net_base"].sum()
    grn_m, tot_m = int((ms > 0).sum()), len(ms)
    tot_pts = float(df["pts_base"].sum())
    avg_pts = tot_pts / n
    rdd = tot / max(dd, 1.0)
    no_top3 = float(np.sort(arr)[:-3].sum()) if n > 3 else 0.0

    passed = (
        n >= 25 and avg_pts >= 8.0 and rdd >= 2.50 and oos_pf >= 1.15
        and is_t > 0 and oos_t > 0 and st_tot > 0 and grn_m >= math.ceil(tot_m * 0.65)
    )
    return dict(
        label=label, stat="PASS" if passed else "FAIL", trd=n, wr=round(wr, 1),
        pf=round(pf, 2), oos=round(oos_pf, 2), grn=f"{grn_m}/{tot_m}",
        tot_pts=round(tot_pts, 1), avg_pts=round(avg_pts, 2),
        net=int(round(tot)), stress=int(round(st_tot)),
        dd=int(round(dd)), rdd=round(rdd, 2), no_top3=int(round(no_top3)),
        outlay=int(round(float(df["outlay"].mean()))),
    )


def main():
    from fyers_apiv3 import fyersModel

    now = datetime.now(IST)
    need_dl = any(not os.path.exists(os.path.join(CACHE_DIR, f"{fn}.csv.gz")) for fn in ["NIFTY50", "INDIAVIX"])
    fyers = None
    if need_dl:
        app_id = os.environ["FYERS_APP_ID"].strip()
        token = get_fyers_token()
        fyers = fyersModel.FyersModel(client_id=app_id, token=token, log_path="")

    n_raw = load_or_download(fyers, "NIFTY50", "NSE:NIFTY50-INDEX", now)
    v_raw = load_or_download(fyers, "INDIAVIX", "NSE:INDIAVIX-INDEX", now)
    if n_raw is None:
        raise RuntimeError("NIFTY50 data missing.")

    tv_map = build_heavyweight_turnover_map()
    daily, by_day, vix_bar, vix_prev = prepare_nifty_and_vix(n_raw, v_raw, tv_map)
    print(f"READY -> Nifty50: {len(daily)}d | Real India VIX 5m bars: {len(vix_bar)} | Lot={NIFTY_LOT} | Sell STT={OPT_SELL_STT*100:.2f}%\n")

    specs = [
        ("01. BASELINE: Raw PE | 5m Hold | ATM",            5,  "ATM",   0.45, 625, False, -9.9,  9.9,  0.0, 99.0, False, False),
        ("02. BASELINE: Raw PE | 10m Hold | ATM",          10,  "ATM",   0.45, 625, False, -9.9,  9.9,  0.0, 99.0, False, False),
        ("03. BASELINE: Raw PE | 10m Hold | 1-ITM",        10,  "1-ITM", 0.45, 625, False, -9.9,  9.9,  0.0, 99.0, False, False),
        ("04. VWAP Only | 5m Hold | ATM",                   5,  "ATM",   0.45, 625, True,  -9.9,  9.9,  0.0, 99.0, False, False),
        ("05. VWAP Only | 10m Hold | ATM",                 10,  "ATM",   0.45, 625, True,  -9.9,  9.9,  0.0, 99.0, False, False),
        ("06. GAP Mild (-0.6% to +0.2%) | 10m",            10,  "ATM",   0.45, 625, False, -0.60, 0.20, 0.0, 99.0, False, False),
        ("07. GAP Flat/Up (>= -0.25%) | 10m",              10,  "ATM",   0.45, 625, False, -0.25, 9.9,  0.0, 99.0, False, False),
        ("08. GAP Up Fail (>= +0.10%) | 10m",              10,  "ATM",   0.45, 625, False,  0.10, 9.9,  0.0, 99.0, False, False),
        ("09. GAP Red Open (<= 0.00%) | 10m",              10,  "ATM",   0.45, 625, False, -9.9,  0.00, 0.0, 99.0, False, False),
        ("10. VIX >= 13.0 | 10m Hold | ATM",               10,  "ATM",   0.45, 625, False, -9.9,  9.9, 13.0, 99.0, False, False),
        ("11. VIX >= 14.0 | 10m Hold | ATM",               10,  "ATM",   0.45, 625, False, -9.9,  9.9, 14.0, 99.0, False, False),
        ("12. VIX Rising (> 09:15 Open) | 10m",            10,  "ATM",   0.45, 625, False, -9.9,  9.9,  0.0, 99.0, True,  False),
        ("13. VIX Green (> Prev Close) | 10m",             10,  "ATM",   0.45, 625, False, -9.9,  9.9,  0.0, 99.0, False, True),
        ("14. VWAP + VIX Green (>Prev) | 10m",             10,  "ATM",   0.45, 625, True,  -9.9,  9.9,  0.0, 99.0, False, True),
        ("15. VWAP + VIX Rising (>Open) | 10m",            10,  "ATM",   0.45, 625, True,  -9.9,  9.9,  0.0, 99.0, True,  False),
        ("16. VWAP + VIX >= 13.0 | 10m",                   10,  "ATM",   0.45, 625, True,  -9.9,  9.9, 13.0, 99.0, False, False),
        ("17. VWAP + GAP Mild (-0.6..+0.2) | 10m",         10,  "ATM",   0.45, 625, True,  -0.60, 0.20, 0.0, 99.0, False, False),
        ("18. VWAP + GAP Flat/Up (>=-0.25) | 10m",         10,  "ATM",   0.45, 625, True,  -0.25, 9.9,  0.0, 99.0, False, False),
        ("19. ALL3: VWAP + GAP Mild + VIX>=13 | 10m",      10,  "ATM",   0.45, 625, True,  -0.60, 0.20,13.0, 99.0, False, False),
        ("20. ALL3: VWAP + GAP Mild + VIX>Prev | 10m",     10,  "ATM",   0.45, 625, True,  -0.60, 0.20, 0.0, 99.0, False, True),
        ("21. ALL3: VWAP + GAP>=-0.25 + VIX>Prev | 5m",     5,  "ATM",   0.45, 625, True,  -0.25, 9.9,  0.0, 99.0, False, True),
        ("22. ALL3: VWAP + GAP>=-0.25 + VIX>Prev | 10m",   10,  "ATM",   0.45, 625, True,  -0.25, 9.9,  0.0, 99.0, False, True),
        ("23. FastCut 10:00 + VWAP + VIX>Prev | 10m",      10,  "ATM",   0.45, 600, True,  -9.9,  9.9,  0.0, 99.0, False, True),
        ("24. StrongBody>=55% + VWAP + VIX>=13 | 10m",     10,  "ATM",   0.55, 625, True,  -9.9,  9.9, 13.0, 99.0, False, False),
    ]

    res_list = [
        run_pe_variant(
            daily, by_day, vix_bar, vix_prev, lbl,
            hold_mins=hm, strike_mode=st, min_body=mb, cutoff_sm=cut,
            require_vwap=vw, gap_min=gmn, gap_max=gmx,
            vix_min=vmn, vix_max=vmx, vix_rising_open=vro, vix_above_prev=vrp,
        )
        for lbl, hm, st, mb, cut, vw, gmn, gmx, vmn, vmx, vro, vrp in specs
    ]

    res_list.sort(key=lambda x: (0 if x["stat"] == "PASS" else 1, -x["avg_pts"], -x["rdd"]))

    hdr = f"{'NIFTY PE-ONLY FINAL TEST (Lot=65, 0.15% STT)':<44} | {'STAT':<5} | {'TRD':>3} | {'WIN%':>5} | {'PF':>4} | {'OOS':>4} | {'GRN':>5} | {'AVG PT':>6} | {'NET ₹':>8} | {'STRESS':>8} | {'DD ₹':>6} | {'R/DD':>4} | {'NoTop3':>7}"
    print("=" * len(hdr))
    print("GATE: Avg >= +8.0 pts/trade | Ret/DD >= 2.50 | OOS PF >= 1.15 | Trades >= 25 | Stress(0.8% slip) > 0")
    print("=" * len(hdr))
    print(hdr)
    print("-" * len(hdr))
    for r in res_list:
        print(
            f"{r['label']:<44} | {r['stat']:<5} | {r['trd']:>3} | {r['wr']:>4.1f}% | {r['pf']:>4.2f} | "
            f"{r['oos']:>4.2f} | {r['grn']:>5} | {r['avg_pts']:>+6.2f} | {r['net']:>+8d} | {r['stress']:>+8d} | "
            f"{r['dd']:>6d} | {r['rdd']:>4.2f} | {r['no_top3']:>+7d}"
        )
    print("=" * len(hdr))

    passed = [r for r in res_list if r["stat"] == "PASS"]
    verdict = f"PASSED: {len(passed)}/{len(res_list)}" if passed else "VERDICT: 0 PASSED -> PAUSE OPTION BUYING & FOCUS ON EQUITY ORB5_PRO!"
    print(f"\n>>> {verdict}\n")

    tg = [
        f"🎯 <b>NIFTY PE-ONLY FINAL TEST (Lot=65 | 0.15% STT)</b>",
        f"Gate: ≥+8 pts/trd &amp; Ret/DD ≥ 2.5 | <b>{verdict}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for r in (passed[:5] if passed else res_list[:5]):
        ic = "✅" if r["stat"] == "PASS" else "❌"
        tg.append(
            f"{ic} <b>{r['label']}</b>\n"
            f"   Trd {r['trd']} | WR {r['wr']}% | PF <b>{r['pf']}</b> | OOS <b>{r['oos']}</b> | Avg: <b>{r['avg_pts']:+.2f} pts</b>\n"
            f"   Net: <b>₹{r['net']:+d}</b> (Stress ₹{r['stress']:+d}) | DD ₹{r['dd']} | R/DD <b>{r['rdd']}</b>"
        )
    send_telegram("\n".join(tg))


if __name__ == "__main__":
    main()
