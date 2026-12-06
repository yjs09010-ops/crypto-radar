#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
crypto-radar / telegram_sender.py
---------------------------------
data/latest.json 에서 '검증된 조건 충족' 알림만 골라 Telegram Bot API로 보낸다.
- 1H 급변동 + 거래량 폭발 신호 (봉 단위 1회)
- 극단 펀딩비 (|펀딩비| >= 임계값, 펀딩 주기 단위 1회)

중복 방지: data/telegram_state.json 에 보낸 key를 기록한다.
문구는 사실 수치만 담는다. 매수/매도 추천 없음.

사용:
    python3 crypto-radar/telegram_sender.py --dry-run      # 전송 없이 메시지 미리보기
    python3 crypto-radar/telegram_sender.py                # 실제 전송
    python3 crypto-radar/telegram_sender.py --test         # 연결 테스트 메시지 1건
    python3 crypto-radar/telegram_sender.py --force        # 중복 무시하고 재전송

자격증명 우선순위:
    환경변수 TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID  >  config.json 의 telegram.bot_token / chat_id
"""

import argparse
import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

KST = timezone(timedelta(hours=9))
ET = timezone(timedelta(hours=-5))  # 미국 동부 표준시(EST)
STATE_TTL_DAYS = 14
MAX_MSG = 3800


def log(msg):
    print(f"[telegram] {msg}", file=sys.stderr, flush=True)


def load_json(path, default):
    if not path or not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def save_json_atomic(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def parse_kst(iso_str):
    try:
        return datetime.fromisoformat(iso_str)
    except (TypeError, ValueError):
        return None


def fmt_time(iso_str, fmt="%m-%d %H:%M"):
    dt = parse_kst(iso_str)
    if not dt:
        return "-"
    return dt.astimezone(KST).strftime(fmt)


def fmt_et(iso_str):
    dt = parse_kst(iso_str)
    if not dt:
        return "-"
    return dt.astimezone(ET).strftime("%m-%d %H:%M")


def usd(x):
    if x is None:
        return "-"
    x = float(x)
    if abs(x) >= 1e9:
        return f"${x/1e9:,.2f}B"
    if abs(x) >= 1e6:
        return f"${x/1e6:,.1f}M"
    if abs(x) >= 1e3:
        return f"${x/1e3:,.0f}K"
    return f"${x:,.0f}"


def num(x, nd=6):
    if x is None:
        return "-"
    x = float(x)
    if abs(x) >= 1000:
        return f"{x:,.1f}"
    if abs(x) >= 1:
        return f"{x:,.3f}".rstrip("0").rstrip(".")
    return f"{x:.{nd}f}".rstrip("0").rstrip(".")


def signed(x, nd=2):
    return "-" if x is None else f"{x:+.{nd}f}"


# ---------------------------------------------------------------- messages
TREND_KO = {"up": "상승 (EMA50 > EMA200)", "down": "하락 (EMA50 < EMA200)", "flat": "중립 (EMA50 ≈ EMA200)"}
SIDE_KO = {
    "longs_pay": "롱이 숏에 지급 (+)",
    "shorts_pay": "숏이 롱에 지급 (−)",
    "neutral": "0",
}


def radar_message(rows, btc_trend, data):
    lines = [
        "⚡ <b>1H 급변동 · 거래량 폭발</b>",
        "",
        f"BTC 추세(1H): <b>{TREND_KO.get(btc_trend, btc_trend)}</b>",
        "",
    ]
    matched = sum(1 for r in rows if r.get("btc_trend_match"))
    for i, r in enumerate(rows, 1):
        sym = html.escape(r.get("symbol", "?"))
        arrow = "▲" if r.get("direction") == "up" else "▼"
        mark = "✓ 일치" if r.get("btc_trend_match") else "✗ 불일치"
        lines.append(
            f"{i}. <b>{sym}</b> {arrow} {signed(r.get('change_pct'))}% · 거래량 <b>{float(r.get('volume_ratio') or 0):.2f}x</b>"
        )
        lines.append(
            f"    가격 {num(r.get('price'))} · 봉 {usd(r.get('bar_volume_usd'))}"
            f" (1H평균 {usd(r.get('avg_volume_24h_1h_usd'))})"
        )
        lines.append(f"    BTC 추세 {mark} · 24h 거래대금 {usd(r.get('volume_24h_usd'))}")
        lines.append("")
    lines.append(f"🕒 봉 마감 {fmt_time(rows[0].get('bar_close_time_kst'))} KST "
                 f"({fmt_et(rows[0].get('bar_close_time_kst'))} ET)")
    lines.append(f"출처: Bitget USDT-M · Coinbase BTC-USD · BTC 추세 일치 {matched}/{len(rows)}건")
    lines.append("※ 사실 데이터이며 매수·매도 추천이 아닙니다.")
    return "\n".join(lines)


def funding_message(rows, threshold_pct, data):
    interval = rows[0].get("funding_interval_h", 8)
    lines = [
        "🔥 <b>극단 펀딩비</b>",
        "",
        f"기준: |펀딩비| ≥ {threshold_pct:.3f}% / {int(interval)}시간",
        "",
    ]
    for i, r in enumerate(rows, 1):
        sym = html.escape(r.get("symbol", "?"))
        lines.append(
            f"{i}. <b>{sym}</b> {signed(r.get('funding_rate_pct'), 4)}% "
            f"· 연환산 {signed(r.get('funding_annualized_pct'), 0)}%"
        )
        lines.append(
            f"    {SIDE_KO.get(r.get('funding_side'), '')} · 24h {signed(r.get('change_24h_pct'))}%"
            f" · 거래대금 {usd(r.get('volume_24h_usd'))}"
        )
        lines.append("")
    lines.append(f"🕒 {fmt_time(data.get('generated_at_kst', ''))} KST "
                 f"({fmt_et(data.get('generated_at_kst', ''))} ET)")
    lines.append("출처: Bitget USDT-M 펀딩비 (거래대금 $5M 이상 크립토 알트)")
    lines.append("※ 사실 데이터이며 매수·매도 추천이 아닙니다.")
    return "\n".join(lines)


def split_message(text, limit=MAX_MSG):
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for block in text.split("\n\n"):
        candidate = (cur + "\n\n" + block).strip() if cur else block
        if len(candidate) > limit and cur:
            chunks.append(cur)
            cur = block
        else:
            cur = candidate
    if cur:
        chunks.append(cur)
    return chunks


# ---------------------------------------------------------------- telegram
def tg_send(token, chat_id, text, dry_run=False):
    if dry_run:
        print("\n" + "─" * 60)
        print(f"[DRY-RUN] chat_id={chat_id or '(미설정)'} · {len(text)}자")
        print("─" * 60)
        print(text)
        print("─" * 60)
        return {"ok": True, "dry_run": True}

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }).encode()
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(url, data=payload, method="POST")
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if e.code == 429 and attempt < 3:
                try:
                    wait = int(json.loads(body).get("parameters", {}).get("retry_after", 3))
                except Exception:
                    wait = 3
                log(f"rate limited, {wait}s 대기")
                time.sleep(wait)
                continue
            return {"ok": False, "http_error": e.code, "body": body[:400]}
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < 3:
                time.sleep(1.5 * attempt)
                continue
            return {"ok": False, "error": str(e)[:300]}
    return {"ok": False, "error": "unknown"}


# ---------------------------------------------------------------- main
def main():
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="crypto-radar 텔레그램 팩트 알림 발송")
    ap.add_argument("--config", default=os.path.join(here, "config.json"))
    ap.add_argument("--latest", default=os.path.join(here, "data", "latest.json"))
    ap.add_argument("--state", default=os.path.join(here, "data", "telegram_state.json"))
    ap.add_argument("--dry-run", action="store_true", help="전송하지 않고 메시지 미리보기")
    ap.add_argument("--test", action="store_true", help="연결 테스트 메시지만 전송")
    ap.add_argument("--force", action="store_true", help="중복 키 무시")
    ap.add_argument("--max-alerts", type=int, default=8, help="한 종류당 최대 알림 건수")
    args = ap.parse_args()

    cfg = load_json(args.config, {})
    tg = cfg.get("telegram", {}) or {}
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or tg.get("bot_token") or ""
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or tg.get("chat_id") or ""

    data = load_json(args.latest, None)
    if data is None:
        log(f"latest.json 없음: {args.latest} — 먼저 scanner.py 실행")
        return 2

    if args.test:
        text = ("✅ <b>crypto-radar 연결 테스트</b>\n\n"
                f"이 메시지가 보이면 알림 설정이 정상입니다.\n"
                f"스캔 시각 {fmt_time(data.get('generated_at_kst', ''))} KST")
        res = tg_send(token, chat_id, text, dry_run=args.dry_run)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1

    if not args.dry_run and (not token or not chat_id):
        log("bot_token/chat_id 미설정 — config.json 의 telegram 항목을 채우거나 "
            "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID 환경변수를 지정하세요. (미리보기는 --dry-run)")
        return 2

    threshold = float((data.get("params") or {}).get("funding_alert_rate_pct", 0.15))
    radar_by_sym = {r["symbol"]: r for r in (data.get("volatility_radar") or [])}
    funding_by_sym = {r["symbol"]: r for r in
                      (data.get("funding_alerts") or data.get("funding_extremes") or [])}
    event_keys = {}
    for ev in data.get("events") or []:
        if ev.get("type") in ("radar", "funding"):
            event_keys[(ev["type"], ev.get("symbol"))] = ev.get("key")

    radar_rows, funding_rows = [], []
    for ev in data.get("events") or []:
        if ev.get("type") == "radar" and ev.get("symbol") in radar_by_sym:
            radar_rows.append(radar_by_sym[ev["symbol"]])
        elif ev.get("type") == "funding" and ev.get("symbol") in funding_by_sym:
            funding_rows.append(funding_by_sym[ev["symbol"]])

    radar_rows = radar_rows[: args.max_alerts]
    funding_rows = funding_rows[: args.max_alerts]

    state = load_json(args.state, {"sent": {}})
    sent = state.get("sent", {}) or {}
    now = time.time()

    messages = []  # (keys, text, kind)
    if radar_rows:
        keys = [event_keys.get(("radar", r["symbol"])) or f"radar:{r['symbol']}:{r.get('bar_open_ms')}"
                for r in radar_rows]
        messages.append((keys, radar_message(radar_rows, data.get("btc", {}).get("trend", "flat"), data), "radar"))
    if funding_rows:
        keys = [event_keys.get(("funding", r["symbol"])) or f"funding:{r['symbol']}" for r in funding_rows]
        messages.append((keys, funding_message(funding_rows, threshold, data), "funding"))

    if not messages:
        log("새 알림 없음 (조건 충족 신호 0건)")
        if args.dry_run:
            print("새 알림 없음 — 미리보기로 보낼 메시지가 없습니다.")
        return 0

    exit_code = 0
    sent_now = []
    for keys, text, kind in messages:
        fresh = keys if args.force else [k for k in keys if k not in sent]
        if not fresh:
            log(f"{kind}: 모두 이미 발송된 신호 (중복)")
            continue
        ok_all = True
        for chunk in split_message(text):
            res = tg_send(token, chat_id, chunk, dry_run=args.dry_run)
            ok = bool(res.get("ok"))
            ok_all = ok_all and ok
            log(f"{kind} {'미리보기' if args.dry_run else '전송'} → ok={ok}"
                + ("" if ok else f" {str(res)[:200]}"))
        if ok_all:
            if args.dry_run:
                print(f"[DRY-RUN] {kind}: {len(fresh)}건 (state 미기록)")
            else:
                for k in fresh:
                    sent[k] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                sent_now.extend(fresh)
        else:
            exit_code = 1

    # 오래된 키 정리 + 저장 (dry-run 은 상태를 바꾸지 않는다)
    if not args.dry_run and sent_now:
        cutoff = now - STATE_TTL_DAYS * 86400
        pruned = {}
        for k, v in sent.items():
            try:
                ts = datetime.fromisoformat(v).timestamp()
            except (TypeError, ValueError):
                ts = now
            if ts >= cutoff:
                pruned[k] = v
        state["sent"] = pruned
        state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_json_atomic(args.state, state)
        log(f"state 저장: {args.state} (누적 {len(pruned)}키, 이번 {len(sent_now)}건)")
        print(f"전송 완료 {len(sent_now)}건")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
