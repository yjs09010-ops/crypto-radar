#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
crypto-radar / scanner.py
-------------------------
크립토 파생·수급 팩트 스캐너 (Bitget USDT-M 선물 + Coinbase 현물 BTC-USD 공개 API만 사용)

출력: data/latest.json  (원자적 교체)
부가: data/universe.json (이번 스캔에 쓰인 알트 40개 목록, 감사용)

매수/매도 추천 문구는 출력하지 않는다. 조건에 닿은 사실 수치만 기록한다.

사용:
    python3 crypto-radar/scanner.py
    python3 crypto-radar/scanner.py --config crypto-radar/config.json --out crypto-radar/data/latest.json
"""

import argparse
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

BITGET = "https://api.bitget.com"
COINBASE_TICKER = "https://api.exchange.coinbase.com/products/BTC-USD/ticker"
COINBASE_SPOT = "https://api.coinbase.com/v2/prices/BTC-USD/spot"

KST = timezone(timedelta(hours=9))
PRODUCT_TYPE = "USDT-FUTURES"
BAR_MS = 3600 * 1000

# USDT 마진 선물 중 '크립토 알트'가 아닌 것(스테이블·합성 달러) 제외 목록
STABLE_BASES = {
    "USDC", "USDT", "DAI", "FDUSD", "TUSD", "USDE", "PYUSD", "BUSD", "USDD",
    "USD1", "EURT", "EURC", "USDS", "USDG", "RLUSD", "USDP", "GUSD", "LUSD",
}

DEFAULTS = {
    "alt_universe_size": 40,
    "min_alt_volume_usd": 5_000_000,
    "min_top_volume_usd": 5_000_000,
    "surge_pct": 4.5,
    "volume_multiple": 3.5,
    "funding_alert_rate": 0.0015,
    "candle_limit": 300,
    "request_gap_s": 0.12,
    "telegram": {"bot_token": "", "chat_id": ""},
    "links": {
        "telegram_channel": "",   # 예: https://t.me/your_channel
        "referral": "",           # 예: https://www.bitget.com/referral/...
        "referral_label": "",
    },
}


# ---------------------------------------------------------------- utilities
def log(msg):
    ts = datetime.now(timezone.utc).astimezone(KST).strftime("%H:%M:%S")
    print(f"[{ts} KST] {msg}", file=sys.stderr, flush=True)


def deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def get_json(url, params=None, timeout=20, retries=3):
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "crypto-radar/1.0 (+fact-data)", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.7 * attempt)
    raise RuntimeError(f"GET failed {url}: {last_err}")


def f(x, default=None):
    try:
        if x is None or x == "":
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def r(x, nd=4):
    return None if x is None else round(float(x), nd)


def bitget_data(path, params):
    body = get_json(BITGET + path, params)
    if body.get("code") != "00000":
        raise RuntimeError(f"Bitget error {body.get('code')} {body.get('msg')} on {path}")
    return body.get("data") or []


def ema_series(closes, period):
    """SMA로 시드한 표준 EMA. 값이 period보다 적으면 None."""
    if len(closes) < period:
        return None
    k = 2.0 / (period + 1)
    e = sum(closes[:period]) / period
    for c in closes[period:]:
        e = c * k + e * (1 - k)
    return e


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(KST).isoformat()


def pct(a, b):
    if a is None or b in (None, 0):
        return None
    return (a - b) / b * 100.0


# ---------------------------------------------------------------- market data
def fetch_universe(cfg):
    """크립토 알트 유니버스: RWA(토큰화 주식·원자재)·스테이블·BTC 제외."""
    contracts = bitget_data("/api/v2/mix/market/contracts", {"productType": PRODUCT_TYPE})
    meta = {}
    for c in contracts:
        sym = c.get("symbol") or ""
        if not sym.endswith("USDT"):
            continue
        if c.get("symbolStatus") != "normal":
            continue
        if str(c.get("isRwa", "NO")).upper() == "YES":
            continue
        base = c.get("baseCoin") or sym[:-4]
        if base.upper() in STABLE_BASES:
            continue
        meta[sym] = c

    tickers = bitget_data("/api/v2/mix/market/tickers", {"productType": PRODUCT_TYPE})
    tmap = {}
    for t in tickers:
        sym = t.get("symbol")
        if sym in meta and f(t.get("lastPr"), 0) > 0:
            tmap[sym] = t

    alts = []
    btc_ticker = None
    for sym, t in tmap.items():
        vol = f(t.get("quoteVolume"), 0.0) or 0.0
        row = {
            "symbol": sym,
            "base": meta[sym].get("baseCoin") or sym[:-4],
            "volume_24h_usd": vol,
            "fund_interval_h": f(meta[sym].get("fundInterval"), 8.0) or 8.0,
            "ticker": t,
        }
        if sym == "BTCUSDT":
            btc_ticker = row
        else:
            alts.append(row)
    alts.sort(key=lambda x: -x["volume_24h_usd"])
    return alts, btc_ticker or {"symbol": "BTCUSDT", "ticker": {}, "fund_interval_h": 8.0}


def fetch_candles(symbol, limit, gap):
    """1H 캔들. [[ts, o, h, l, c, baseVol, quoteVol], ...] 오름차순."""
    data = bitget_data(
        "/api/v2/mix/market/candles",
        {"symbol": symbol, "productType": PRODUCT_TYPE, "granularity": "1H", "limit": limit},
    )
    time.sleep(gap)
    bars = []
    for row in data:
        try:
            bars.append({
                "t": int(row[0]),
                "o": float(row[1]),
                "h": float(row[2]),
                "l": float(row[3]),
                "c": float(row[4]),
                "v": float(row[6]) if len(row) > 6 else float(row[5]),
            })
        except (IndexError, TypeError, ValueError):
            continue
    bars.sort(key=lambda b: b["t"])
    return bars


def completed_bars(bars, now_ms):
    """아직 마감되지 않은 마지막 봉(진행 중) 제거."""
    return [b for b in bars if b["t"] + BAR_MS <= now_ms]


def coinbase_btc():
    """Coinbase BTC-USD 현물가. 실패 시 보조 엔드포인트, 그래도 실패하면 None."""
    try:
        d = get_json(COINBASE_TICKER, timeout=15, retries=2)
        return f(d.get("price")), "exchange-ticker"
    except Exception as e:
        log(f"Coinbase ticker 실패: {e}")
    try:
        d = get_json(COINBASE_SPOT, timeout=15, retries=2)
        return f((d.get("data") or {}).get("amount")), "v2-spot"
    except Exception as e:
        log(f"Coinbase v2 실패: {e}")
    return None, None


# ---------------------------------------------------------------- sections
def build_btc(btc_row, bars, cb_price, cfg):
    t = btc_row["ticker"]
    price = f(t.get("lastPr"))
    idx = f(t.get("indexPrice"))
    oi_coin = f(t.get("holdingAmount"))
    funding = f(t.get("fundingRate"))
    interval = btc_row["fund_interval_h"] or 8.0
    closes = [b["c"] for b in bars]

    ema50 = ema_series(closes, 50)
    ema200 = ema_series(closes, 200)
    trend = "flat"
    gap = None
    if ema50 is not None and ema200 is not None and ema200:
        gap = (ema50 - ema200) / ema200 * 100.0
        if gap > 0.05:
            trend = "up"
        elif gap < -0.05:
            trend = "down"

    last_bar = None
    if bars:
        b = bars[-1]
        last_bar = {
            "open_time_kst": iso(b["t"]),
            "close_time_kst": iso(b["t"] + BAR_MS),
            "change_pct": r((b["c"] - b["o"]) / b["o"] * 100.0, 3) if b["o"] else None,
            "close": r(b["c"], 4),
        }

    return {
        "symbol": "BTCUSDT",
        "price": r(price, 4),
        "change_24h_pct": r((f(t.get("change24h")) or 0) * 100.0, 3),
        "change_utc24h_pct": r((f(t.get("changeUtc24h")) or 0) * 100.0, 3),
        "high_24h": r(f(t.get("high24h")), 4),
        "low_24h": r(f(t.get("low24h")), 4),
        "quote_volume_24h_usd": r(f(t.get("quoteVolume")), 0),
        "funding_rate": r(funding, 6),
        "funding_annualized_pct": r(funding * (24.0 / interval) * 365.0 * 100.0, 2) if funding is not None else None,
        "funding_interval_h": interval,
        "open_interest_coin": r(oi_coin, 4),
        "open_interest_usd": r(oi_coin * price, 0) if (oi_coin and price) else None,
        "index_price": r(idx, 4),
        "perp_basis_pct": r(pct(price, idx), 4),
        "coinbase_price": r(cb_price, 4),
        "coinbase_premium_pct": r(pct(cb_price, idx if idx else price), 4),
        "ema50_1h": r(ema50, 4),
        "ema200_1h": r(ema200, 4),
        "ema_gap_pct": r(gap, 3),
        "trend": trend,
        "bars_used": len(bars),
        "last_closed_bar": last_bar,
        "as_of_kst": iso(int(t.get("ts") or time.time() * 1000)),
    }


def build_funding_extremes(universe, cfg):
    floor_usd = cfg["min_alt_volume_usd"]
    rows = []
    for u in universe:
        t = u["ticker"]
        vol = u["volume_24h_usd"]
        fr = f(t.get("fundingRate"))
        if fr is None or vol < floor_usd:
            continue
        interval = u["fund_interval_h"] or 8.0
        rows.append({
            "symbol": u["symbol"],
            "base": u["base"],
            "price": r(f(t.get("lastPr")), 6),
            "change_24h_pct": r((f(t.get("change24h")) or 0) * 100.0, 3),
            "volume_24h_usd": r(vol, 0),
            "funding_rate": r(fr, 6),
            "funding_rate_pct": r(fr * 100.0, 4),
            "funding_annualized_pct": r(fr * (24.0 / interval) * 365.0 * 100.0, 1),
            "funding_interval_h": interval,
            "funding_side": "longs_pay" if fr > 0 else ("shorts_pay" if fr < 0 else "neutral"),
        })
    rows.sort(key=lambda x: -abs(x["funding_rate"]))
    top = rows[:10]
    for i, row in enumerate(top, 1):
        row["rank"] = i
    return top, rows


def build_radar(universe, btc_trend, cfg):
    """직전 마감 1H 봉 ±surge_pct & 거래량 24h 평균 대비 volume_multiple배."""
    surge = cfg["surge_pct"]
    mult = cfg["volume_multiple"]
    limit = cfg["candle_limit"]
    gap = cfg["request_gap_s"]
    now_ms = int(time.time() * 1000)

    rows, failures, bars_used = [], [], {}
    for u in universe:
        sym = u["symbol"]
        try:
            bars = completed_bars(fetch_candles(sym, limit, gap), now_ms)
        except Exception as e:
            failures.append({"symbol": sym, "error": str(e)[:160]})
            log(f"캔들 실패 {sym}: {e}")
            continue
        bars_used[sym] = len(bars)
        if len(bars) < 26:
            continue
        last = bars[-1]
        prev = bars[-25:-1]          # 직전 24개 마감봉 = 24시간 평균 거래대금 기준
        base_vol = statistics.mean([b["v"] for b in prev]) if prev else 0
        if last["o"] <= 0 or base_vol <= 0:
            continue
        change = (last["c"] - last["o"]) / last["o"] * 100.0
        ratio = last["v"] / base_vol
        if abs(change) >= surge and ratio >= mult:
            direction = "up" if change > 0 else "down"
            match = (btc_trend == "up" and direction == "up") or (btc_trend == "down" and direction == "down")
            rows.append({
                "symbol": sym,
                "base": u["base"],
                "direction": direction,
                "change_pct": r(change, 3),
                "volume_ratio": r(ratio, 2),
                "bar_volume_usd": r(last["v"], 0),
                "avg_volume_24h_1h_usd": r(base_vol, 0),
                "volume_24h_usd": r(u["volume_24h_usd"], 0),
                "price": r(last["c"], 6),
                "bar_open_time_kst": iso(last["t"]),
                "bar_close_time_kst": iso(last["t"] + BAR_MS),
                "bar_open_ms": last["t"],
                "btc_trend_match": match,
                "btc_trend": btc_trend,
            })
    rows.sort(key=lambda x: (-(abs(x["change_pct"]) * x["volume_ratio"])))
    return rows, failures, bars_used


def build_top_lists(universe, btc_row, cfg):
    pool = list(universe)
    if btc_row and btc_row["ticker"]:
        pool = [btc_row] + pool
    floor_usd = cfg.get("min_top_volume_usd", 5_000_000)
    rows = []
    for u in pool:
        if u["volume_24h_usd"] < floor_usd:
            continue
        t = u["ticker"]
        hi, lo, op = f(t.get("high24h")), f(t.get("low24h")), f(t.get("open24h"))
        rows.append({
            "symbol": u["symbol"],
            "price": r(f(t.get("lastPr")), 6),
            "change_24h_pct": r((f(t.get("change24h")) or 0) * 100.0, 3),
            "volume_24h_usd": r(u["volume_24h_usd"], 0),
            "high_24h": r(hi, 6),
            "low_24h": r(lo, 6),
            "range_24h_pct": r((hi - lo) / lo * 100.0, 2) if (hi and lo) else None,
            "funding_rate_pct": r((f(t.get("fundingRate")) or 0) * 100.0, 4),
        })
    top_vol = sorted(rows, key=lambda x: -(x["volume_24h_usd"] or 0))[:10]
    top_range = sorted([x for x in rows if x["range_24h_pct"] is not None],
                       key=lambda x: -x["range_24h_pct"])[:10]
    for i, x in enumerate(top_vol, 1):
        x["rank"] = i
    for i, x in enumerate(top_range, 1):
        x["rank"] = i
    return top_vol, top_range


# ---------------------------------------------------------------- main
def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="크립토 파생·수급 팩트 스캐너")
    ap.add_argument("--config", default=os.path.join(here, "config.json"))
    ap.add_argument("--out", default=os.path.join(here, "data", "latest.json"))
    ap.add_argument("--no-universe", action="store_true", help="universe.json 저장 생략")
    args = ap.parse_args()

    cfg = dict(DEFAULTS)
    if args.config and os.path.exists(args.config):
        with open(args.config, encoding="utf-8") as fh:
            cfg = deep_merge(cfg, json.load(fh))

    started = time.time()
    log("스캔 시작")

    universe_all, btc_row = fetch_universe(cfg)
    log(f"크립토 USDT-M 심볼 {len(universe_all) + (1 if btc_row['ticker'] else 0)}개 "
        f"(RWA·스테이블 제외), 알트 {len(universe_all)}개")

    try:
        btc_bars = completed_bars(fetch_candles("BTCUSDT", cfg["candle_limit"], cfg["request_gap_s"]),
                                  int(time.time() * 1000))
    except Exception as e:
        log(f"BTC 캔들 실패 — 추세 판단 생략: {e}")
        btc_bars = []
    cb_price, cb_src = coinbase_btc()
    btc = build_btc(btc_row, btc_bars, cb_price, cfg)
    btc["coinbase_source"] = cb_src
    log(f"BTC {btc['price']} / 24h {btc['change_24h_pct']}% / 추세 {btc['trend']} / "
        f"코베프리미엄 {btc['coinbase_premium_pct']}%")

    funding_top, funding_all = build_funding_extremes(universe_all, cfg)

    n_alt = int(cfg["alt_universe_size"])
    watch = universe_all[:n_alt]
    radar, failures, bars_used = build_radar(watch, btc["trend"], cfg)
    log(f"1H 레이더 {len(radar)}건 / 캔들 스캔 {len(watch) - len(failures)}/{len(watch)}")

    top_vol, top_range = build_top_lists(universe_all, btc_row, cfg)

    # 텔레그램 알림 후보 (중복 제거는 telegram_sender.py가 담당)
    events = []
    for row in radar:
        events.append({
            "key": f"radar:{row['symbol']}:{row['bar_open_ms']}",
            "type": "radar",
            "symbol": row["symbol"],
            "metrics": {
                "change_pct": row["change_pct"],
                "volume_ratio": row["volume_ratio"],
                "btc_trend_match": row["btc_trend_match"],
            },
        })
    for row in funding_all:
        if abs(row["funding_rate"]) >= cfg["funding_alert_rate"]:
            period = int(time.time() // (row["funding_interval_h"] * 3600))
            events.append({
                "key": f"funding:{row['symbol']}:{row['funding_interval_h']}h:{period}",
                "type": "funding",
                "symbol": row["symbol"],
                "metrics": {
                    "funding_rate_pct": row["funding_rate_pct"],
                    "funding_annualized_pct": row["funding_annualized_pct"],
                    "funding_side": row["funding_side"],
                },
            })

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "generated_at_kst": datetime.now(timezone.utc).astimezone(KST).isoformat(timespec="seconds"),
        "generated_at_unix": int(started),
        "source": {
            "price": "Bitget USDT-M Futures public API (/api/v2/mix/market)",
            "spot_ref": "Coinbase BTC-USD",
            "coinbase_source": cb_src,
        },
        "params": {
            "surge_pct": cfg["surge_pct"],
            "volume_multiple": cfg["volume_multiple"],
            "min_alt_volume_usd": cfg["min_alt_volume_usd"],
            "min_top_volume_usd": cfg.get("min_top_volume_usd", 5_000_000),
            "funding_alert_rate_pct": round(cfg["funding_alert_rate"] * 100, 3),
            "alt_universe_size": n_alt,
        },
        "disclaimer": "팩트 데이터 전용. 매수·매도 추천이 아니며 투자 판단의 책임은 이용자에게 있습니다.",
        "links": cfg.get("links", {}),
        "btc": btc,
        "funding_extremes": funding_top,
        "funding_alerts": [row for row in funding_all
                           if abs(row["funding_rate"]) >= cfg["funding_alert_rate"]],
        "volatility_radar": radar,
        "top_volume": top_vol,
        "top_range": top_range,
        "events": events,
        "stats": {
            "symbols_total": len(universe_all) + (1 if btc_row["ticker"] else 0),
            "alts_tracked": len(watch),
            "funding_universe": sum(1 for u in universe_all if u["volume_24h_usd"] >= cfg["min_alt_volume_usd"]),
            "candle_ok": len(watch) - len(failures),
            "btc_candles": len(btc_bars),
            "candle_failed": failures,
            "radar_count": len(radar),
            "funding_extreme_count": len(funding_top),
            "funding_alert_count": sum(1 for e in events if e["type"] == "funding"),
            "bars_used_min": min(bars_used.values()) if bars_used else 0,
            "duration_ms": int((time.time() - started) * 1000),
        },
    }

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    tmp = args.out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, args.out)
    log(f"저장 완료 -> {args.out} ({os.path.getsize(args.out)/1024:.1f} KB, "
        f"{payload['stats']['duration_ms']}ms)")

    if not args.no_universe:
        uni_path = os.path.join(os.path.dirname(os.path.abspath(args.out)), "universe.json")
        with open(uni_path, "w", encoding="utf-8") as fh:
            json.dump({
                "generated_at": payload["generated_at"],
                "watchlist": [{"symbol": u["symbol"], "volume_24h_usd": r(u["volume_24h_usd"], 0)} for u in watch],
                "alts_available": len(universe_all),
            }, fh, ensure_ascii=False, indent=2)

    # 콘솔 요약
    print(f"\nBTC {btc['price']:,.1f} USDT | 24h {btc['change_24h_pct']:+.2f}% | "
          f"펀딩 {(btc['funding_rate'] or 0) * 100:.4f}% | "
          f"OI ${(btc['open_interest_usd'] or 0)/1e6:,.1f}M | 코베 프리미엄 {btc['coinbase_premium_pct']}% | 추세 {btc['trend']}")
    print(f"1H 급변동·거래량 폭발: {len(radar)}건")
    for row in radar[:10]:
        print(f"  {row['symbol']:<14} {row['change_pct']:+6.2f}%  vol {row['volume_ratio']:.2f}x  "
              f"BTC추세일치 {'O' if row['btc_trend_match'] else 'X'}")
    print(f"극단 펀딩비 Top10:")
    for row in funding_top:
        print(f"  {row['symbol']:<14} {row['funding_rate_pct']:+.4f}%/8h  연 {row['funding_annualized_pct']:+.0f}%  "
              f"${row['volume_24h_usd']/1e6:,.1f}M")
    print(f"\n완료: {args.out}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        log(f"치명적 오류: {e}")
        sys.exit(1)
