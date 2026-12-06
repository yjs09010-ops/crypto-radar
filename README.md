# 📡 크립토 파생·수급 레이더

Bitget USDT-M 무기한 선물과 Coinbase 현물 BTC-USD의 **공개 API만** 써서 파생·수급 수치를 정리하는 팩트 데이터 파이프라인입니다.
매수·매도 추천 문구는 넣지 않습니다. 조건에 닿은 사실과 수치만 보여줍니다.

| 구성 | 내용 |
|---|---|
| `scanner.py` | 시세·펀딩·OI·캔들을 받아 4개 섹션을 계산 → `data/latest.json` 원자적 저장 |
| `telegram_sender.py` | 새 1H 급변동 신호 / 극단 펀딩비만 골라 중복 없이 텔레그램 전송 (`--dry-run` 지원) |
| `index.html` | `data/latest.json`을 fetch하는 다크모드 정적 대시보드 |
| `config.json` | 임계값·텔레그램·배너 링크 설정 |

```
crypto-radar/
├── scanner.py
├── telegram_sender.py
├── config.json
├── index.html
└── data/
    ├── latest.json          # 스캔 결과 (대시보드가 읽는 파일)
    ├── universe.json        # 이번 스캔에 쓰인 알트 40개 (감사용)
    └── telegram_state.json  # 발송 이력 (중복 방지, 14일 보관)
```

의존성 없음. Python 3.8+ 표준 라이브러리만 씁니다.

---

## 1. 빠른 실행

```bash
# 1) 스캔 (약 10~15초, 요청 44건)
python3 crypto-radar/scanner.py

# 2) 텔레그램 미리보기 (전송 안 함)
python3 crypto-radar/telegram_sender.py --dry-run

# 3) 대시보드 로컬 확인 (file:// 은 fetch 가 막히므로 서버로 열기)
python3 -m http.server 8080 --directory crypto-radar
#   → http://localhost:8080
```

성공하면 `data/latest.json`이 생기고 콘솔에 BTC 요약·레이더·펀딩 Top10이 찍힙니다.

```
BTC 46,255.6 USDT | 24h +7.40% | 펀딩 0.0041% | OI $1,659.7M | 코베 프리미엄 -0.088% | 추세 down
1H 급변동·거래량 폭발: 0건
극단 펀딩비 Top10:
  CKBUSDT        -0.5638%/8h  연 -617%  $24.7M
  WLDUSDT        -0.0371%/8h  연 -41%  $8.3M
  ...
```

---

## 2. 무엇을 계산하나

### 유니버스
Bitget `/api/v2/mix/market/contracts` + `/tickers`에서 USDT 마진 무기한 심볼을 받아 다음을 제외합니다.

- 토큰화 주식·ETF·원자재: `isRwa = YES` (예: NVDAUSDT, XAUUSDT, QQQUSDT) — 크립토 알트가 아니므로 제외
- 스테이블·합성 달러: USDC, DAI, FDUSD, USDe 등
- `symbolStatus != normal`

남은 크립토 심볼은 BTC 포함 460여 개. 그중 **24h 거래대금 상위 40개 알트**를 1H 캔들 감시 대상으로 씁니다 (`alt_universe_size`).

### a) BTC 요약
| 항목 | 계산 |
|---|---|
| 현재가 | `lastPr` |
| 24h 변동 | `change24h × 100` |
| 펀딩비 | `fundingRate` (해당 펀딩 주기, 대부분 8시간) + 연환산 |
| 미결제약정 | `holdingAmount × lastPr` (USD) |
| 코인베이스 프리미엄 | `(Coinbase BTC-USD − Bitget indexPrice) / indexPrice × 100` |
| PERP 기초 | `(lastPr − indexPrice) / indexPrice × 100` |
| 1H 추세 | 마감 1H 봉 300개, EMA50·EMA200 (SMA 시드 표준 EMA). 갭 ±0.05% 초과면 상승/하락, 아니면 중립 |

### b) 극단 펀딩비 Top 10
24h 거래대금 **$5M 이상 크립토 알트** 중 `|fundingRate|` 상위 10개. 연환산은 `rate × (24 / 펀딩주기h) × 365 × 100`.

부호 표기: `+` = 롱이 숏에 지급(롱 과열), `−` = 숏이 롱에 지급(숏 과열).

### c) 1H 급변동 + 거래량 폭발 레이더
- **직전에 마감된** 1H 봉만 사용합니다. 진행 중인 봉은 제외(봉의 `open_time + 1h ≤ now`).
- 변동: `(종가 − 시가) / 시가 × 100` ≥ ±4.5%
- 거래량 배수: `해당 봉 거래대금 / 직전 24개 마감봉 평균 거래대금` ≥ 3.5배
- `btc_trend_match`: 상승 봉 + BTC 상승 추세, 또는 하락 봉 + BTC 하락 추세일 때 `true`

### d) 24h 변동폭 / 거래대금 Top 10
- 변동폭: `(high24h − low24h) / low24h × 100`
- 두 목록 모두 24h 거래대금 $5M 이상, BTC 포함 (`min_top_volume_usd`)

임계값은 전부 `config.json`에서 바꿉니다.

```json
{
  "alt_universe_size": 40,
  "min_alt_volume_usd": 5000000,
  "min_top_volume_usd": 5000000,
  "surge_pct": 4.5,
  "volume_multiple": 3.5,
  "funding_alert_rate": 0.0015
}
```

`funding_alert_rate`는 비율 단위입니다. `0.0015` = 0.15%/펀딩주기.

---

## 3. `data/latest.json` 구조

```jsonc
{
  "generated_at": "2026-12-06T23:11:00+00:00",
  "generated_at_kst": "2026-12-07T08:11:00+09:00",
  "params": { "surge_pct": 4.5, "volume_multiple": 3.5, "min_alt_volume_usd": 5000000, ... },
  "links": { "telegram_channel": "", "referral": "" },
  "btc": { "price": 46255.6, "change_24h_pct": 7.4, "funding_rate": 0.000041,
           "funding_annualized_pct": 4.6, "open_interest_usd": 1659700000,
           "coinbase_premium_pct": -0.088, "ema50_1h": 46027.7, "ema200_1h": 52294.4,
           "trend": "down", "last_closed_bar": { "change_pct": -1.55, ... } },
  "funding_extremes":  [ { "rank": 1, "symbol": "CKBUSDT", "funding_rate_pct": -0.5638,
                           "funding_annualized_pct": -617.0, "funding_side": "shorts_pay", ... } ],
  "funding_alerts":    [ ... ],      // 임계값(0.15%) 초과 전체 — 텔레그램 대상
  "volatility_radar":  [ { "symbol": "SOLUSDT", "change_pct": -5.12, "volume_ratio": 4.81,
                           "btc_trend_match": true, "bar_open_ms": 1796594400000, ... } ],
  "top_volume": [ ... ], "top_range": [ ... ],
  "events": [ { "key": "radar:SOLUSDT:1796594400000", "type": "radar", "symbol": "SOLUSDT" } ],
  "stats": { "alts_tracked": 40, "candle_ok": 40, "candle_failed": [], "duration_ms": 11400 }
}
```

`events[].key`가 텔레그램 중복 제거 키입니다. 레이더는 봉 시작 시각 단위, 펀딩은 펀딩 주기 단위로 한 번만 나갑니다.

---

## 4. 텔레그램 연결

1. 텔레그램에서 **@BotFather** → `/newbot` → 봇 이름 지정 → **토큰** 받기 (`123456:ABC...`)
2. 알림 받을 **개인 채팅**을 봇과 시작하거나, 채널/그룹이면 봇을 **관리자로 초대**(채널은 '게시' 권한 필요)
3. `chat_id` 확인 — 봇에게 아무 메시지나 한 번 보낸 뒤:

```bash
curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates" | python3 -m json.tool
# result[].message.chat.id  → 개인 123456789, 채널 -1001234567890
```

4. `config.json`에 넣기 (cron에서 쓸 때는 이 방법 권장):

```json
"telegram": { "bot_token": "123456:ABC...", "chat_id": "-1001234567890" }
```

또는 환경변수 `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (환경변수가 우선).

5. 테스트:

```bash
python3 crypto-radar/telegram_sender.py --test --dry-run   # 문구만 확인
python3 crypto-radar/telegram_sender.py --test             # 실제 1건 발송
python3 crypto-radar/telegram_sender.py --dry-run          # 이번 스캔 알림 미리보기
```

### 발송 규칙
- 새 1H 급변동 신호 1건 이상 → 한 메시지로 묶어 전송 (최대 8건, `--max-alerts`)
- 극단 펀딩비(≥0.15%) 1건 이상 → 별도 메시지
- 이미 보낸 키는 `data/telegram_state.json`에 기록 → 재전송 안 함 (`--force`로 무시)
- 14일 지난 키는 자동 정리, 429 응답은 `retry_after`만큼 대기 후 재시도

미리보기 예:

```
🔥 <b>극단 펀딩비</b>

기준: |펀딩비| ≥ 0.150% / 8시간

1. <b>CKBUSDT</b> -0.5638% · 연환산 -617%
    숏이 롱에 지급 (−) · 24h -23.72% · 거래대금 $24.7M

🕒 12-07 08:06 KST (12-06 18:06 ET)
※ 사실 데이터이며 매수·매도 추천이 아닙니다.
```

---

## 5. 스케줄링

1H 봉 기준이므로 **매시 정각 직후** 한 번 돌리면 됩니다. 스캔 1회 요청은 43건, 10~15초.

### cron
```cron
# 매시 2분: 스캔 → 알림
2 * * * * cd /srv/crypto-radar && /usr/bin/python3 scanner.py >> data/scanner.log 2>&1 && /usr/bin/python3 telegram_sender.py >> data/telegram.log 2>&1
```

### systemd timer
```ini
# /etc/systemd/system/crypto-radar.service
[Unit]
Description=crypto-radar scan
[Service]
Type=oneshot
WorkingDirectory=/srv/crypto-radar
ExecStart=/usr/bin/python3 scanner.py
ExecStartPost=/usr/bin/python3 telegram_sender.py

# /etc/systemd/system/crypto-radar.timer
[Unit]
Description=crypto-radar hourly
[Timer]
OnCalendar=*:02
Persistent=true
[Install]
WantedBy=timers.target
```

```bash
systemctl enable --now crypto-radar.timer
```

### GitHub Actions (서버 없이 돌릴 때)
GitHub Pages와 함께 쓰려면 스캔 결과를 저장소에 커밋해야 합니다. 1시간 주기 예시 (저장소 루트에 이 프로젝트 파일이 있는 기준):

```yaml
# .github/workflows/update.yml
name: crypto-radar scan
on:
  schedule: [{ cron: "2 * * * *" }]
  workflow_dispatch:
permissions:
  contents: write
concurrency: { group: crypto-radar-scan, cancel-in-progress: false }
jobs:
  scan:
    runs-on: ubuntu-latest
    env:
      TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
      TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: python3 scanner.py
      - if: env.TELEGRAM_BOT_TOKEN != '' && env.TELEGRAM_CHAT_ID != ''
        run: python3 telegram_sender.py
      - run: |
          git config user.name  "crypto-radar-bot"
          git config user.email "actions@users.noreply.github.com"
          git add -A data/
          git diff --cached --quiet || (git commit -m "data: scan $(date -u +%FT%TZ)" && git push)
```

> `telegram_state.json`도 같이 커밋해야 다음 실행에서 같은 신호를 다시 보내지 않습니다.
> Actions의 cron은 수 분 늦게 뜰 수 있습니다. 1H 신호에는 문제 없습니다.
> 텔레그램 시크릿(`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`)이 비어 있으면 알림 단계만 건너뛰고 스캔·커밋은 그대로 돕니다.

---

## 6. 대시보드 배포

`index.html`은 같은 폴더 기준 `data/latest.json`을 읽습니다. 페이지와 `data/`가 같은 경로에 있어야 합니다.

### GitHub Pages
1. 저장소에 `index.html`, `data/latest.json` 푸시 (이 저장소는 루트 기준으로 배포되어 있음)
2. Settings → Pages → Source: **Deploy from a branch** → 브랜치 `main`, 폴더 `/ (root)`
3. `https://<계정>.github.io/<저장소>/` 로 접속

배포된 주소

| 항목 | URL |
|---|---|
| 저장소 | https://github.com/yjs09010-ops/crypto-radar |
| 대시보드 (GitHub Pages) | https://yjs09010-ops.github.io/crypto-radar/ |
| 원본 데이터 | https://yjs09010-ops.github.io/crypto-radar/data/latest.json |
| Actions 실행 기록 | https://github.com/yjs09010-ops/crypto-radar/actions/workflows/update.yml |

> Pages 반영에 1~2분 걸릴 수 있습니다. Actions가 `data/latest.json`을 커밋하면 대시보드는 다음 방문 때 새 값을 읽습니다.

### 다른 정적 호스팅
Cloudflare Pages, Netlify, S3 등 무엇이든 `index.html` + `data/latest.json`을 같은 구조로 올리면 됩니다. 스캔은 cron이 도는 아무 곳에서나 돌리고, 결과 파일만 올리면 됩니다.

### 로컬
```bash
python3 -m http.server 8080 --directory crypto-radar
```
`file://`로 직접 열면 브라우저가 fetch를 막아 "데이터 로드 실패"가 뜹니다. 위처럼 서버로 여세요.

### 배너 자리
`config.json`의 `links`를 채우면 대시보드 하단 배너 두 개가 자동으로 연결됩니다.

```json
"links": {
  "telegram_channel": "https://t.me/your_channel",
  "referral": "https://www.bitget.com/referral/...",
  "referral_label": "Bitget 가입"
}
```

비워두면 "링크 미설정"으로 표시됩니다.

---

## 7. 한계와 주의

- **공개 API만 사용**: API 키가 필요 없고 주문 권한도 없습니다. 스캔은 읽기 전용입니다.
- **알트 유니버스 40개**: 24h 거래대금 상위 40개만 1H 캔들을 봅니다. 41위 이하에서 터지는 급등락은 잡지 못합니다. 넓히려면 `alt_universe_size`를 올리세요(1개당 1요청, 0.12초 간격).
- **최대 1시간 지연**: 신호는 마감된 봉 기준이라 봉이 끝난 뒤에야 잡힙니다. 실시간 틱 감시가 아닙니다.
- **펀딩비는 현재 구간 값**: 다음 펀딩 시점 예측이 아니라 거래소가 공표한 현재 펀딩비입니다.
- **코인베이스 프리미엄 기준**: Bitget `indexPrice`(현물 지수) 대비입니다. 거래소·지수 산출 방식에 따라 수치가 조금 다를 수 있습니다.
- **RWA 제외**: 토큰화 주식·원자재는 크립토 알트가 아니므로 유니버스에서 뺍니다.
- **법적 고지**: 이 도구는 사실 데이터 정리 도구입니다. 투자자문·매매 추천이 아니며, 손익 책임은 이용자에게 있습니다. 무료 공개 배포 시 각 플랫폼 정책과 관할 규제를 확인하세요.

---

## 8. 문제 해결

| 증상 | 원인 / 해결 |
|---|---|
| `latest.json 없음` | `scanner.py`를 먼저 실행 |
| `bot_token/chat_id 미설정` | `config.json`의 `telegram` 항목 채우거나 환경변수 지정 (미리보기는 `--dry-run`) |
| 텔레그램 `400 chat not found` | `chat_id` 오타, 또는 봇이 채팅방에 초대되지 않음 |
| 텔레그램 `429` | 자동 재시도 내장. 반복되면 `--max-alerts`를 줄이기 |
| 대시보드 "데이터 로드 실패" | `file://` 로 열었거나 `data/latest.json` 경로가 다름 → 정적 서버 사용 |
| `Bitget error 4xxxx` | 공개 API 일시 제한. `request_gap_s`를 0.2 이상으로 올리고 재실행 |
| 캔들 일부 실패 | `stats.candle_failed`에 남고 나머지는 정상 계산. 네트워크 재시도 후 재실행 |

---

## 9. 파일 실행 옵션

```bash
python3 scanner.py --config config.json --out data/latest.json
python3 telegram_sender.py --config config.json --latest data/latest.json \
        --state data/telegram_state.json [--dry-run] [--test] [--force] [--max-alerts 8]
```

> 참고: 이 파이프라인은 GitHub 공개 저장소(`yjs09010-ops/crypto-radar`)로 배포되어 GitHub Pages 대시보드와 1시간 주기 Actions 스캔이 돌고 있습니다. 텔레그램 `bot_token`은 코드·설정에 넣지 말고 저장소 시크릿(`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`)으로 등록하세요.
