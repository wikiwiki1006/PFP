# ZOOPZOOP (PFP) — 개발 안내

개인 투자 관리 플랫폼. 미국·한국 두 시장을 **완전히 분리해서** 다룬다.

| | |
|---|---|
| 운영 | https://zoopzoop.ai.kr (2026-12-01 연결, 가비아 DNS → Firebase Hosting 커스텀 도메인, www 는 루트로 리다이렉트). Firebase 기본 주소 https://personalfinancialplatform.web.app 도 같은 사이트다. `pfpstudio.io` 는 2026-11-22 부터 NXDOMAIN — 쓰지 않는다 |
| 백엔드 | FastAPI → Cloud Run `pfp-backend` (asia-southeast1). Firebase Hosting 이 `/api/**` 를 리라이트 |
| 프론트 | React 18 + TypeScript + Vite → Firebase Hosting |
| DB | PostgreSQL (Neon). 로컬은 도커 postgres 5433 |
| 인증 | Firebase Auth (이메일/비밀번호 · 구글 · 네이버 — 카카오는 2026-12-04 삭제). 로그인 도메인 zoopzoop.ai.kr. 서버는 ID 토큰 서명만 믿는다 |
| 외부 | FMP(미국 시세·재무, Starter) · yfinance(한국·FMP 가 막은 심볼) · FRED · 한국은행 ECOS · Open DART · 공공데이터포털(금융위) · NAVER API HUB(뉴스) · Perplexity · Anthropic |

알려진 결함 목록은 [ISSUES.md](ISSUES.md) 에 있다. 고치면 거기서 지운다.

---

## 1. 구조

```
backend/
  main.py              앱 조립 · 운영 런타임 안전 가드(_refuse_unsafe_runtime) · startup(DB 풀 → 스키마 → 잡 정리)
                       · /health 와 /api/health (같은 함수 — 운영 도메인은 /api/** 만 Cloud Run 으로 간다)
  routers/             HTTP 경계. 인증·검증만 하고 로직은 services 로
    auth portfolio market macro signals optimizer reports ticker admin internal
    _errors.py         사용자용 문장 / 내부 예외 분리 (detail 에 str(e) 금지)
  services/
    markets.py         ★ 시장 정의의 단일 출처 (통화·지수·섹터 ETF·FRED·접미사)
    market_calendar.py ★ 거래일·장중 판정 (미국 규칙 / 한국 관측 기반)
    live_quotes.py     온디맨드 실시간 시세 (60초 캐시, market_snapshot 에만 기록)
    live_prices.py     포트폴리오 프레임에 실시간가 주입
    price_series.py    일변동률 primitive ("마지막 두 실제 관측치")
    shared_cache.py    공용 데이터 한 번만 받기 (메모리 → DB common_cache → 출처, 인스턴스 간 lease) — §3
    ex_dividend.py     보유 행 '배당락' 표시 (수정주가와 같은 출처, 모르면 null)
    kr_valuation.py    한국 P/E·PBR·재무 (DART TTM 지배주주 순이익·자본 ÷ 금융위 시총, 실패 시 야후)
    opendart.py        Open DART (재무·업종코드·배당)   datagokr.py  공공데이터포털 금융위 시세·상장·ETF/ETN (T+1)
    ksic_sector.py     DART 업종코드(KSIC) → GICS 섹터 (모호한 코드는 None → 야후)
    market_data.py     지수·섹터·FRED·뉴스·실적 + 프로세스 TTL 캐시
    korea_macro.py     한국은행 ECOS      korea_universe.py  KOSPI200+KOSDAQ150 · 종목명
    ticker_universe.py NASDAQ/NYSE 상장 목록 (NASDAQ Trader SymDir)
    trading_signals.py SMA/MACD/RSI 스캔 · 기술 차트 · 페어 탐색 · ER 국면
    portfolio_calculator.py  지표·보유 표           holdings_returns.py  보유 종목 평가손익 곡선·일별 수익률·기간 막대
    quant_metrics.py  퀀트/패닉 점수               splits.py         분할 이력·재생 환산
    portfolio_optimizer.py   Black-Litterman + AI 뷰  cash_ledger.py    원장 재생·보유 재계산 (현금 없음)
    report_writer.py   종목·산업 리포트   ai_analysis.py  매크로 시나리오 에이전트 (직접 / AI PICK)
    daily_report.py    전날 브리핑 (섹션 1 코드 지표 · 섹션 2 종목 공용 뉴스 요약)   intraday_report.py  장중 브리핑
    brief_digest.py    브리핑 섹션 3 — 시장 공용 '빅 이벤트'·'화제' (개인 데이터 없음)
    perplexity.py      뉴스 검색          disclaimer.py  법정 고지
    headline_ko.py     미국 기사 제목 한국어 번역 (Haiku 5.5, 제목 단위 공용 캐시 news_title_ko:v1:US, 요청은 1.5초만 기다리고 원문으로)
    job_store.py       잡 상태 (DB, 소유자 검사, 취소)   auth.py  토큰 검증 · 기능 게이트
  db/
    schema.py          DDL 전부. 기동 시 자동 적용(멱등). init_schema() 는 True/False 를 준다
    __init__.py        커넥션 풀 · DBBusy(→503)       market_cache.py  시세 캐시 + ★ market_prices 유일 기록 지점
    portfolio_repo reports_repo users_repo usage_repo settings_repo ai_view_cache ticker_analytics_repo
    rate_limit_repo.py 비로그인 IP 레이트리밋 (anon_rate_limit)   __init__.py 의 db_role()  개발 DB 표식
    scheduler.py       수집 로직 (Cloud Scheduler 가 /api/internal/collect-prices 로 호출)
  scripts/             seed_test_user(에뮬레이터 계정 + 두 시장 시드 포트폴리오) · seed_admin · mark_dev_db(개발 DB 표식)
  tests/               pytest. 대부분 모킹이고 실DB 는 conftest 의 live_db 픽스처만

frontend/src/
  App.tsx              라우트 5개 + /privacy·/terms + /auth/naver/callback
  api/index.ts         axios. 인터셉터가 모든 요청에 Bearer 토큰 + market 을 붙인다
  lib/market.ts        ★ 현재 시장 + 통화 포맷터 (formatPrice/formatCompact/formatAxisPrice/formatMoney)
  lib/marketStorage.ts 시장별 sessionStorage (잡 상태 격리)   lib/useMarket.ts  시장 변경 구독
  lib/chartProvider.ts 종목 차트는 두 경로뿐: 미국 보통주 모양=TradingView 위젯, 그 밖=lightweight-charts
                       (옛 recharts 경로와 VITE_TICKER_CHART 스위치는 2026-11 에 지웠다 — 되돌리려면 git 이력)
  lib/demoData.ts      비로그인 미리보기 예시 (시장별 접근자 함수)
  pages/               AlphaTerminal(/terminal) MacroScenario(/macro) Optimizer(/optimizer)
                       TimingEngine(/timing) LensReport(/lens)
  components/          TickerDetailModal · timing/* · auth/* · portfolio/SetupWizard · admin/AdminPanel
  styles/              light-theme.css 는 scripts/gen-light-theme.py 가 생성, manual 은 손으로
frontend/e2e/          node --test. unit/ 은 순수 함수, browser/ 는 dev 서버 필요
```

DB 테이블: `users` `holdings` `trade_log` `reports` `jobs` `market_prices` `market_snapshot`
`common_cache` `analysis_cache` `ticker_universe` `ticker_analytics` `site_settings` `deep_analysis_usage`

API 는 전부 `/api/<그룹>/…`. 프론트가 부르는 경로가 전부 살아 있는지
`backend/tests/test_frontend_calls_live_routes.py` 가 TS 파서로 대조한다 —
엔드포인트를 지우거나 이름을 바꾸면 이 테스트가 호출부를 찾아 준다.

긴 작업(브리핑·리포트·시나리오·최적화)은 전부 **잡**이다: POST `/…/start` → `job_id` →
GET `/…/job/{id}` 폴링 → DELETE 로 취소. Firebase Hosting→Cloud Run 경로가 60초에 끊기므로
동기 엔드포인트는 만들지 않는다.

---

## 2. 반드시 지킬 규칙

전부 실제 사고에서 나왔다. 바꾸려면 §8 의 절차를 따른다.

### 2.1 시장 분리 — 조회에 `market` 을 빼먹지 않는다

달러와 원이 한 포트폴리오에 섞이면 평가액이 단위 없이 더해져 수익률·비중·최적화가 무의미해진다.

- `holdings` / `trade_log` / `reports` 는 `market` 컬럼(`'US'`|`'KR'`)으로 나뉜다. `holdings` PK 는 `(user_id, market, ticker)`.
- 라우터는 `market: str = Depends(market_param)` 로 받아 그대로 아래로 넘긴다.
- **캐시 키에도 시장을 넣는다** (`signal_scan:{market}`, `opt_ctx_{sym}_{uid}_{market}`). 안 넣으면 한국 요청이 미국 결과를 받는다 — 서버 메모리 캐시는 브라우저 새로고침으로도 안 지워진다.
- 벤치마크는 `markets.benchmark_for(market)` (US `^GSPC`, KR `^KS11`). 하드코딩하면 한국 베타·알파가 영구 null 이 된다.
- 시장을 추가할 때: `markets.py` 의 `MarketSpec` → 라우터 `market_param` → 캐시 키 → 프론트 `MARKETS`. 그다음 `pytest backend/tests/test_market_isolation.py`.

### 2.2 개인 데이터 격리

- 상수 사용자 ID(`"default"`) 금지. 모든 개인 데이터는 토큰의 `uid` 로만 조회한다. 경로·쿼리의 사용자 식별자는 믿지 않는다.
- 잡 조회는 소유자가 다르면 **404** (403 은 잡의 존재를 흘린다). 관리자 라우트도 비관리자에게 404.
- `optional_user` 엔드포인트에서 비로그인은 `ANONYMOUS` 소유자다 — `None` 을 넘기면 job_store 가 "검사 생략" 으로 읽는다.
- **개인 데이터에는 모델을 쓰지 않고, 개인 화면에는 평가·권유를 쓰지 않는다** (운영자 결정 2026-12-08 — 투자자문업 위험 제거, 2026-11-30 결정을 대체).
  개인 보유·거래로 만드는 화면은 시스템이 계산한 **지표만** 보여 준다. AI 가 쓰는 해석·이벤트는 시장·종목 단위 키의 **공용 콘텐츠**(모든 이용자에게 같음)로만 만든다.
  - AI 피드백은 삭제했다(저장분은 `schema.purge_analyst_feedback` 가 기동 때 지운다). 최적화의 '포트폴리오에서 불러오기'도 없앴다. 종목 상세의 '내 포트폴리오 내 위치'(관측값만)는 유지.
  - 브리핑(2026-12-09 운영자 요청으로 축약): 섹션 1 은 코드 문장 — 손익·기준 지수 대비·최고 상승/최대 하락·기여 상하위만(`daily_report.snapshot_section`), 섹션 2 는 뉴스가 있는 **모든** 보유 종목의 공용 '왜 움직였나' 요약(`brief_why:v3`·`brief_intra_news:v2`), 섹션 3 은 시장 공용 빅 이벤트·화제 **최대 3개**(`brief_digest`, `brief_events:v2`·`brief_hot:v2`). 섹션 안내 문구는 없앴다(고지·AI 표기는 유지).
    표현은 `OBJECTIVE_TONE_RULE` + `check_objective_tone` — 위반하면 한 번 다시 만들고, 그래도 남으면 그 문장·줄을 빼고 경고한다. 섹션 2 는 `NEWS_CAUSE_TONE_RULE`(`news_cause=True`) — 보도에 기댄 등락 배경은 쓰고, 보도가 없으면 원인을 지어내지 않는다.
  - 직접 시나리오는 산업·요인 설명만(종목 입력·종목 판정·전략·최종 판정 없음, 사후 점검 `check_direct_scope`). **AI PICK(주간 공용)은 그대로** — 프롬프트 해시 테스트가 고정한다.
  - 화면 라벨은 지표 서술: 퀀트·공포 라벨에 매수/매도/주의/위험 없음, 모멘텀 스캔은 조건을 충족한 종목만(빈자리를 채우지 않음), 최적화 AI 뷰는 '모델 입력 가정·반영 비율'. 회귀 검사는 `test_neutral_wording.py`·`e2e/unit/landingScope.test.mjs`.
  - 유료화하면 AI PICK·리포트·스캔은 유사투자자문업 신고 대상이고, 이용자 입력에 답하는 기능(직접 시나리오)을 유료로 주면 투자자문업 등록 영역이다 — 유료화 전에 다시 검토한다.
  - 리포트·브리핑·시나리오 끝에는 `disclaimer.py`/`Disclaimer.tsx` 의 고지와 AI 생성물 표기가 붙고 두 사본은 같이 고친다.
- 외부 API 비용이 나가는 경로는 전부 관리자 스위치 `ai_enabled`(`services/auth.ai_enabled_for`) 를 지난다 — 로그인 필수 경로는 `ai_feature_user`, 비로그인 허용 경로(`/api/optimizer/ai-optimize-job`)는 직접 부른다. 비로그인은 거기에 **IP 레이트리밋**(3회/시간/IP + 전체 60회/시간, `db/rate_limit_repo.py`)이 붙고, 확인이 불가능하면 503 으로 닫는다. 새 비로그인 AI 경로를 열면 둘 다 붙인다.
- 사용자별 쓰기 락 `user_write_lock` 은 **트랜잭션 락**이어야 한다. DB 주소가 Neon pooler(PgBouncer 트랜잭션 모드)라 세션 락은 요청에 붙지 않는다 — 실제로 운영에서 락이 동작하지 않고 있었다. 새 advisory lock 도 `pg_advisory_xact_lock` 으로 쓴다. 락 블록 안의 `get_conn()` 은 **락 커넥션을 그대로**(savepoint 로) 쓴다 — 블록 전체가 한 트랜잭션이라 중간 실패 시 반쪽 기록이 남지 않는다. 느린 네트워크 일(티커 확인·시세 조회)은 락을 잡기 **전에** 한다.
- 토큰 **폐기 확인**은 성공 결과를 60초(≤ 토큰 exp) 기억한다 (운영자 결정 2026-12-04, 요청당 0.25초). 서명·만료는 매 요청 로컬 검증. 다른 곳에서 폐기된 토큰은 워커(프로세스)당 최대 60초 통과하고, 우리 탈퇴는 즉시 지운다 (`services/auth`).
- 서버가 토큰 없이 신원을 믿는 경로는 **없다.** `ALLOW_INSECURE_DEV_AUTH`/`X-User-Id` 는 2026-11 에 제거했다. 운영 런타임(K_SERVICE/GAE_ENV)에 그 변수나 `FIREBASE_AUTH_EMULATOR_HOST` 가 있으면 `main.py` 가 기동을 거부한다 — 에뮬레이터 모드는 토큰 서명 검증을 건너뛰기 때문이다.

### 2.3 실패는 신호를 남긴다

가장 자주, 가장 비싸게 반복된 결함. **뭔가 실패했는데 호출자에게는 성공처럼 보인다.**

- **계산 불가를 값으로 위장하지 않는다.** `0%` 는 보합이지 '모름' 이 아니다. 값이 없으면 `None` 을 돌려주고 화면은 `—` 를 그린다. `?? 0` 을 붙이지 않는다. (사고: 섹터 1M/3M/6M 이 데이터 없음인데 전부 `0.0` → "모든 섹터가 보합")
- **예외를 삼키고 그럴듯한 값을 돌려주지 않는다.** `except: pass` 금지, 최소 `logger.warning`. (사고: TWRR 보정이 `except: pass` 안에 있어 왜곡된 수익률이 정상처럼 떴다)
- **안전장치는 실패 시 닫는다** (락·할당량·권한·격리). 가용성 때문에 열어야 하면 주석에 이유를 적고 열렸다는 사실을 로그로 남긴다. 예: `users_repo.is_admin` 은 예외 시 `logger.error` + `False`. (사고: 할당량 기록이 `except: pass` 라 DB 가 죽으면 전 사용자 무제한)
- `print()` 는 로그가 아니다. 모듈에 로거가 없으면 먼저 만든다.
- 빈 값을 실패로 취급하지 않는다. `if holdings:` 는 보유 없는 사용자를 실패 경로로 보낸다 → `is not None`. 빈 포트폴리오는 400 이 아니라 200 + 빈 값 + `is_empty` 다.
- 사용자에게 보내는 `detail` 은 `routers/_errors.py` 를 거친다 — 내부 예외 문자열은 로그로만, 응답에는 "무엇을 하면 되는지" 만.
- 판단 기준: `try` 로 감쌌으면 **"이게 실패한 채로 계속 가면 누가 언제 알게 되는가?"** 답이 "청구서를 보고" 면 틀렸다.

### 2.4 통화 표기

| | 미국 | 한국 |
|---|---|---|
| 주가 | `$231.45` | `₩71,900` (소수점 없음) |
| 큰 금액 | `$4.20T` / `$850.00M` | `₩4.20조` / `₩3.40억` / `₩850만` |

- 프론트는 `lib/market.ts` 의 포맷터만 쓴다. `$` 리터럴 금지. 통화는 화면 시장이 아니라 **티커**로 정한다 (`chartProvider.priceMarketOf`) — 미국 화면에서 한국 종목을 열어도 원화다.
- 백엔드 리포트는 `report_writer._fmt_amount/_fmt_price`. 통화는 yfinance 응답(`currency`, `financialCurrency`)에서 읽는다.
- **원화에 `B` 를 쓰지 않는다.** LLM 이 달러로 읽어 삼성전자 매출이 1,300배로 서술됐다.
- 예외: 상단 마퀴의 WTI·BTC 같은 글로벌 지표는 `$`.
- 프론트/백엔드가 같은 규칙을 구현하는 자리(포맷·반올림·캘린더)는 **실제 node 에 물어 대조한다**. 손으로 옮긴 전사본과 비교하면 자기 읽기만 검증된다 (`toFixed` 는 `.5` 를 올리고 파이썬 `format` 은 짝수로 내린다 — `Decimal(x).quantize(ROUND_HALF_UP)` 이 `toFixed` 다. 화면 금액 포맷(`toLocaleString`)은 **가장 짧은 십진 표현**을 반올림하므로 사용자가 입력한 금액은 `Decimal(repr(x))` 로 읽어야 화면과 같다 — 1.005 는 toLocaleString 1.01, toFixed 1.00).

### 2.5 시장 캘린더 (`services/market_calendar.py`)

- 미국 휴장일은 NYSE 규칙으로 계산하고, 규칙 밖 임시 휴장(2025-01-09 카터 애도일 등)은 `_US_ADHOC_CLOSURES` 표에 둔다 — 새 임시 휴장이 발표되면 그 표에 추가한다. 시간대가 붙은 시각은 ET 로 바꿔 판정한다(`_as_et`). 확정 전에 받은 일봉·거래량 캐시는 `seconds_until_settle(ticker)` 로 확정 시각에 만료된다. **한국은 설·추석이 음력이라 규칙으로 못 구한다** — 실제 거래가 있었던 날을 시세에서 읽어 만든다 (`_krx_trading_days`).
- 한국 소스는 `_KRX_CALENDAR_SOURCES` 의 **합집합**이다. 지수 하나만 보면 야후 피드 구멍이 휴장일이 되고, 그날 종가가 **영구히** 거부된다 (2026-09-10 사고). 소스끼리 어긋나면 경고를 남긴다.
- 오늘도 캘린더에 들어 있다. 캘린더(`last_completed_kr_session()`)는 15:30 KST 에 오늘로 넘어가지만, **종가 확정은 `market_calendar.last_settled_kr_session()` / `is_kr_day_settled()` 가 16:00 KST(`KR_SETTLE_AT`)로 판단한다** — 야후 한국 일봉은 동시호가 결과가 약 20분 늦어 16:00 전 같은 날 봉은 동시호가 전 값이다. 저장 가드·신선도·거래량 신선도·기준일·하루 등락 뒤처짐·신호 점수·상세 '장중' 표지가 모두 이 함수를 쓴다. 미국 확정 시각은 `us_close_datetime()`(조기 폐장일 13:00 ET — 추수감사절 다음 날·7/3·12/24). 장중 게이트는 `is_kr_extended_hours()`.
- 캐시 3단: 프로세스 10분 → DB 2시간 → 소스. DB 캐시 키에는 소스 구성이 들어간다.
- 외부 계약이 바뀌면 그걸 전제로 한 가드도 같이 바뀐다 (야후가 장중 Close 를 주기 시작한 것, `dividendYield` 가 이미 퍼센트인 것).

### 2.6 시세 저장은 한 곳으로만 — DB 는 5년, 증분으로 채운다

`market_cache.save_prices_to_db()` 가 `market_prices` 의 **유일한 SQL 기록 지점**이다. 여기서 비거래일 행과 종가 미확정 당일 행(미국 마감 16:00 ET·조기 폐장일 13:00 ET / 한국 16:00 KST)을 거른다. `get_stale_tickers` 는 한국 마지막 행이 그 세션 16:00 KST 전에 기록됐으면(`updated_at`) 다시 받는다 — 간격을 두 배씩 늘려 최대 4회(`_KR_REPAIR_MAX`) 뒤 경고하고 멈춘다. 그런 행을 거래량 없이 덮으면 upsert 가 거래량을 NULL 로 비워 거래량 재수집이 잡는다. 호출자가 `ffill` 된 프레임을 넘겨도 위조 종가가 저장되지 않게 하려는 구조다. 다른 곳에 `INSERT INTO market_prices` 를 추가하지 않는다.
실시간가(`live_quotes`)는 `market_snapshot` 에만 쓴다. 한국 시세의 전일종가·마감 후 가격은 **미조정 일봉**에서 온다 — Yahoo 한국 1분봉은 14:59 에서 끝나 동시호가가 빠진다 (`_settle_kr_with_daily`, 같은 날 일봉은 16:00 KST 이후에만 공식 종가로 믿는다).
DB 를 채우는 쪽은 `services/price_source.refresh_prices` 다 (수집기·`get_close_df` 가 부른다). 미국은 마지막 저장일 7일 전부터만 받고, 겹친 날짜 값이 바뀌었으면(배당·분할) · 이력이 얕거나 중간이 비었으면 · 거래량이 듬성하면 5년치를 받아 **통째로 교체**한다(`save_prices_to_db(replace_tickers=)`). 보관은 5년 — 그 앞은 요청도 저장도 하지 않고 수집기가 하루 한 번 지운다. FMP treasury-rates 는 한 요청에 90일만 주므로 나눠 받는다 (모르고 받으면 조용히 잘린다).
일괄 정렬은 `python -m backend.scripts.backfill_prices --target dev|prod` (운영은 `--yes-production`, dev 표식을 보고 대상을 두 번 확인한다).

### 2.7 실시간 수집 시간대는 시장마다 다르다

`live_quotes._can_move(ticker)` / `market_calendar.price_can_move(ticker)`:
미국 주식 04:00–20:00 ET · 한국 `.KS/.KQ/^KS11` 08:30–18:00 KST 평일 · 환율은 주말 휴장(금 17:00 → 일 17:00 ET) 밖 · 암호화폐·선물 항상.
두 장은 겹치지 않는다(KRX 09:00 KST = 20:00 ET). "미국이냐 아니냐" 로만 가르면 한국 종목이 24시간 자산 취급을 받아 밤새 yfinance 를 두드린다. 게이트는 **티커별**로 건다 — 포트폴리오 하나에 두 시장이 섞일 수 있다.
장부 프레임에 실시간가를 넣는 `live_prices._inject_live` 도 티커별이다: 한국 종목은 KST 날짜 칸, 그 밖은 ET 날짜 칸에, 그 칸만 덮는다 (행 전체를 지우면 같은 날짜의 다른 시장 종가까지 날아간다). 프레임 전체를 미국 장중 여부로 막던 버그가 있었다.

### 2.8 비동기 함수에서 블로킹 I/O 금지

`async def` 는 이벤트 루프에서 돈다. 그 안에서 `verify_id_token`·yfinance·DB 를 부르면 서버 전체가 멈춘다 (실측 동시 100명 10.6s → 1.3s). 인증 의존성은 전부 동기 `def` 다. 무거운 일은 `def` 엔드포인트(스레드풀) 또는 잡 스레드에서.

### 2.9 보유는 거래 내역을 재생한 결과다 (원장 단일화 2026-11-23 · 현금 삭제 2026-12-03)

`holdings` 테이블은 **캐시**다. 진실은 `trade_log` 이고, 보유는 `cash_ledger` 의 재생 함수 하나로만 만든다.
**현금 개념은 없다** (운영자 결정 2026-12-03) — 입출금·현금 잔고·현금 부족 검사가 없고, 옛 현금 기록은 `schema.purge_cash_records`(`_DDL` 과 분리, 기동 시 1회)가 지웠다.
모든 포트폴리오 쓰기는 "입력 검증 → 거래 기록 → 전체 재생 → **모든 시점에** 보유 ≥ 0 검사 → holdings 동기화" 를
한 트랜잭션(§2.2 의 락 블록)으로 한다. 재생이 새 위반을 만들면 전부 되돌리고 400 이다.
예전에는 엔드포인트마다 holdings 를 증분으로 고쳐, 거래 날짜를 고치면 현금이 생기고 ✎ 수정이 다음 재생 때 조용히 되돌아갔다 (ISSUES P-1·P-2·P-3).
- ✎ 수정은 `ADJUST` 거래(수량 Δ, `price` = 원가 Δ 합계)로 남긴다. 사용자는 ADJUST/UPDATE 를 직접 만들 수 없다.
- holdings 에 직접 `save_holding` 으로 수량을 쓰지 않는다. 옛 계정은 첫 쓰기 때 재생과 다른 만큼을 '원장 정정' 거래로 먼저 메운다 (화면 값 유지).
- **수익률은 보유 종목만** 본다. 선 그래프는 그날 보유 종목 평가손익률(매매한 날 점프하는 게 정상), 1D·1W·1M·기간 막대·베타·변동성은
  보유 종목 일별 시간가중 수익률 r_t(매수·매도 점프 제외) — 정의는 `holdings_returns` docstring.
- **가격 단위는 체결가**(배당 미반영·분할 반영 종가, `raw_close`) 다. `market_prices` 의 수정 종가를 그대로 쓰면 배당주에서 가짜 손익이 생긴다(2026-12-04 검증).
- **거래는 그날 단위로 기록하고, 재생 때 `services/splits` 로 지금 단위로 환산한다**(수량×R, 단가÷R, R = 거래일 뒤 분할 누적 비율). close-on 은 그날 실제 가격을 준다.
  분할 이력을 못 받으면 '분할 없음' 으로 위장하지 않고 응답 `split_unavailable` 에 싣는다.
- **미국 스핀오프는 원가 배분**(2026-12-04) — 스핀오프일에 원가 × f(가격 출처의 조정 비율), 그 전 가격은 실제 체결가로 되돌린다. 신설 회사 주식은 장부에 넣지 않는다. 사건은 재생 일정에만 있고 원장에 저장하지 않는다 (`services/splits`·`cash_ledger.with_spinoffs`).
- 가격을 못 받은 보유는 마지막 DB 종가, 없으면 원가로 평가하고(`price_source`) 수익률은 `None`.
- **장중 장부는 증분 재생이다** (2026-12-08). 마지막 행 앞(n−2)까지의 상태를 체크포인트로 두고, 장중 틱은 마지막 행만 다시 돈다.
  체크포인트가 맞는지는 시계·쓰기 이벤트가 아니라 **루프가 읽는 입력의 내용 지문**(분할 환산 뒤 일정 · 체결가 변환·스핀오프 뒤 px · 종목·s0·시장)으로 정한다 — 과거 거래·가격·분할이 바뀌면 처음부터.
  루프가 새 입력을 읽게 바꾸면 지문에도 넣는다(`holdings_returns` '증분 재생' 절, `test_book_incremental_equivalence.py`). 운영 확인: 로그 "장부 증분 재생 (지난 N초)", 그림자 검증 `PFP_BOOK_SHADOW_RATE`(0~1, 기본 0).
- 최적화는 종목당 비중 **최대 70%** (`portfolio_optimizer.MAX_SINGLE_WEIGHT`, 운영자 결정) — 모든 카드 공통.
- 최적화 BL 출발점은 **기준 지수 대비 CAPM 균형수익률** π = rf + (0.67β+0.33)·ERP (ERP 미국 5.0% · 한국 5.5%, `_EQUITY_RISK_PREMIUM`, 2026-12-02).
  입력 종목을 '시장' 으로 보던 시총 균형수익률은 NVDA 출발점이 44~66% 로 부풀고 함께 담은 종목에 따라 바뀌어 버렸다. 네 카드의 기대수익·변동성은
  **같은 잣대**(BL 사후 · 같은 공분산 · 표시 비중)로 잰다 — 비중이 같으면 숫자도 같다. 과거 평균 기준 값은 `expected_return_hist` 로 따로. 최대수익은 비중 상한 아래에서 구한다(`_max_return_under_bounds`).
  무위험이자율은 두 시장 모두 **국채 3년** — 미국 미 국채 3년(FMP → FRED DGS3, 없으면 대체값 4%) · 한국 국고채 3년(ECOS, 없으면 기준금리 → 대체값 3%).
  응답 `risk_free.source` 가 출처를 말한다(`_risk_free_for`). 화면이 보내는 `risk_free_rate` 는 쓰지 않는다.

---

## 3. 데이터 출처와 수집

| 데이터 | 출처 | 비고 |
|---|---|---|
| 미국 시세·재무 | **FMP** stable API (Starter: 분당 300, 미국만) | `services/fmp.py` 가 속도 조절(인스턴스당 초당 5·분당 200 — 워커가 여럿이면 나눠 쓴다: 분당 내림·초당 올림)·429 재시도·402(플랜 밖)는 재시도 안 함. 티커별 출처는 `price_source.route()` 한 곳 — Starter 실측 매핑(^TNX 류는 treasury-rates, CL=F·NG=F·DXY 는 yfinance). 키는 Secret `FMP_API_KEY`, 없으면 전부 yfinance (pytest 는 conftest 가 키를 지운다). FMP ratios 는 분수 — 경계에서 Yahoo 단위로 바꾼다 |
| 한국 시세 | yfinance | IP 단위 레이트리밋 — 창 여럿이 같이 두드리면 전부 막힌다 |
| 한국 재무·P/E·PBR | **Open DART** (`DART_API_KEY`, 하루 약 2만 회, status 020 = 한도) | `kr_valuation` — 연결 우선·없으면 별도, 최근 4분기(TTM) 지배주주 순이익·자본. 시가총액(보통+우선)은 금융위. 금융업은 매출·영업이익이 None 이 정상(info 로그). 실패하면 야후 |
| 미국 매크로 | FRED (키 불필요) | |
| 한국 매크로 | 한국은행 ECOS | `KOREA_BANK_API_KEY`. 실업률도 ECOS(901Y027 계절조정, 2026-12-04 — FRED 는 두 달 늦어 대체로만) |
| 한국 변동성지수 VKOSPI | CNBC quote `.KSVKOSPI` → 인베스팅 historical-data 페이지 | 야후·네이버에 없다. 인베스팅 API 는 Cloudflare 챌린지로 막혔다(2026-12-04). 둘 다 비공식 경로 |
| 한국 종목 목록·시총·종목명·ETF/ETN | **공공데이터포털 금융위원회** V2 API (`DATA_GO_KR_API_KEY`, 64자 hex 키 — %인코딩 키는 미등록) | `services/datagokr.py`. **T+1** — 다음 영업일 13시 뒤 갱신이라 '전 영업일 기준'. 화면·리포트에 출처 줄(`lib/dataSources.ts`)을 단다. **공공누리 4유형**(출처표시·상업적 이용금지·변경금지) — 광고·유료화 전에 다시 본다(ISSUES). 상장 목록은 실패하면 KIND(해외 IP 403) |
| 한국 섹터 | **Open DART** `company.json` 업종코드(KSIC) | `ksic_sector` 가 GICS 로 접는다. 두 섹터에 걸치는 코드·일반 지주회사는 None → 야후 단건이 채운다(금융지주는 상호로 금융). 종목 덮어쓰기는 GICS 근거가 있을 때만. 수집기 경로만 출처를 부른다. 네이버 금융 비공식 경로는 2026-12-09 에 전부 걷어냈다(네이버 검수 사유) — 다시 쓰지 않는다 |
| 미국 상장 목록 | NASDAQ Trader SymDir | |
| 뉴스 | 미국 FMP · 한국 **NAVER API HUB** 뉴스 검색 · 리포트 근거는 Perplexity | 네이버 검색 API 신규 신청은 2026-07-31 부터 개발자센터가 아니라 네이버 클라우드 API HUB (`NAVER_API_HUB_CLIENT_ID/SECRET`, 헤더 `X-NCP-APIGW-API-KEY-ID/KEY`, 응답 Content-Type 이 text/plain). 실패하면 Yahoo 로 내려간다 |
| AI | Anthropic | 스트리밍, 잡 취소 지원 |

**막힌 경로**: KRX MDC(`data.krx.co.kr`, 브라우저 세션 필요) · KRX KIND(해외 IP 403 — Cloud Run 싱가포르에서 안 됨).

**수집은 Cloud Scheduler 가 바깥에서 깨운다** (`/api/internal/collect-prices`, OIDC 검증,
`SCHEDULER_SERVICE_ACCOUNT`·`SCHEDULER_AUDIENCE`). 미국 S&P500 과 한국 350종목을 20분 주기로,
`max_tickers=120` 씩 나눠 받는다 — 한 번에 다 받다 타임아웃되면 아무것도 안 남는다.
각 호출: 일봉 종가·거래량 → 매매신호 스캔 → 페어 사전계산 → **개인정보 보관 기한 정리**
(만료 `analysis_cache` · 24시간 지난 `jobs` · 비로그인 IP `anon_rate_limit` · 탈퇴자의 창 지난 `deep_analysis_usage` ·
Firebase 에 없는 고아 users 행(운영만, 5건 상한)). 이 정리는 `/privacy` 처리방침이 약속한 보관 기간의 근거다 —
수집 경로를 바꾸거나 끄면 처리방침 문구도 같이 본다 (2026-12-02).

**시장 시나리오 프리셋은 매주 갱신한다** (`services/scenario_presets.py`, 2026-12-01). Cloud Scheduler 잡 `pfp-refresh-scenario-presets`
(월 00:00 KST) 가 `/api/internal/refresh-scenario-presets?market=ALL` 을 부른다 — Perplexity·네이버로 그 주 사건을 모아 Anthropic 이
시장별 8개(제목·설명·프롬프트·근거)를 만들고, 검증(8개·한국어·과장어 금지·근거 21일 이내)을 통과한 것만 `common_cache`
`scenario_presets:v1:{US|KR}` 에 저장한다(직전 주는 `:prev`). `ai_enabled` 가 꺼져 있으면 부르지 않는다. 실패하면 옛 세트를 유지하고
500 으로 스케줄러가 재시도한다. 화면은 `GET /api/macro/presets` 를 읽고, 세트가 없으면 `lib/macroScenario.ts` 의 기본 8개를 쓴다.

프로세스 내 스케줄러(`ENABLE_SCHEDULER`)는 **운영·로컬 모두 기본 꺼짐**이다. Cloud Run 은 CPU 스로틀링과
다중 인스턴스 때문에 못 믿고, 로컬은 창마다 같은 수집이 돌아 yfinance 에 같이 막힌다.
수집 경로를 시험할 때만 `./dev.sh --scheduler` 로, 한 번에 한 창만.

장중 실시간은 요청 시점에 처리된다(`live_quotes`, 60초 캐시). 일봉은 캘린더 가드 때문에 장 마감 후에 들어온다 — 의도된 동작.

**공용 데이터는 한 번만 받는다 (`services/shared_cache.get_or_fetch`, 2026-11-27).** Cloud Run 은 인스턴스가 여럿이라
프로세스 메모리 캐시는 인스턴스 수 × 워커 수만큼 외부 호출을 곱한다. 사용자와 무관한 공용 데이터(종목 일봉·재무·뉴스·실적·매크로·섹터)는
메모리 → DB `common_cache` → 출처 순으로 읽고, 동시에 몰린 요청은 키별 락(프로세스 안)과 `lease:<키>` 행(워커·인스턴스 사이)으로 한 번만 받는다.
한국 실시간가도 같은 lease 로 한 곳에서만 받는다 (`live_quotes._kr_lease_*`, yfinance IP 차단 대비, 2026-12-08).
- 키에는 **시장을 넣는다**(§2.1). **개인 데이터는 공용 키에 넣지 않는다**(§2.2 — `opt_ctx_{sym}_{uid}` 같은 사용자 키는 이 경로 밖).
- 실패는 값으로 저장하지 않는다 — `<키>::neg` 로 짧게(`neg_ttl`)만 기억한다. 일부만 실패한 값은 `ttl_of` 로 짧게(§2.3). 빈 결과(뉴스 0건)는 실패가 아니다.
- 확정 전 봉은 짧은 TTL 로만, `market_prices` 와 24h 본문 캐시에는 쓰지 않는다(§2.6).
- 만료 24시간이 지난 행은 `SHARED_PREFIXES + OTHER_CACHE_PREFIXES` 접두사만 지운다 — 새 공용 캐시 접두사를 만들면 거기에 넣는다.
- 다중 행 문장(`try_lease_many` 등)은 키를 정렬해 잠근다 — 인스턴스끼리 교착하지 않게.
- DB 풀은 기동 때 2개만 열고, 반납된 연결을 `DB_POOL_KEEP_IDLE`(기본 8)개까지 남긴다(풀은 워커마다 따로, 최대 `DB_POOL_MAX` 80) — psycopg2 풀은 `minconn` 을 넘는 반납 연결을 닫아 병렬 경로마다 TLS 연결을 새로 열었다.

---

## 4. 개발

```bash
./setup.sh                 # 새 머신 1회: venv · node_modules · backend/.env (gcloud auth login 먼저)
./auth-emulator.sh         # 인증 에뮬레이터 (창 하나에서 한 번) → ./seed-test-user.sh 로 dev@pfp.local 시드
./dev.sh --auth-emulator   # 백엔드 :8000 + 프론트 :3000, 수집 꺼짐. DB 는 Neon 개발 브랜치가 기본 (아래)
./dev.sh --slot N --db-branch <이름> --auth-emulator   # 병렬 창, 로컬 도커 DB (§5)
```

**DB.** 로컬 개발과 pytest 는 운영 DB 의 **Neon 브랜치**(같은 데이터, 운영과 격리)에 붙는다.
연결 문자열은 Secret Manager `DATABASE_URL_DEV` 에 있고 `setup.sh` 가 `backend/.env` 의 `DATABASE_URL` 로 적는다
(`dev.sh` 는 환경변수 `DATABASE_URL_DEV` → `db-targets.env` 의 `PFP_DB_neon` → 그 비밀값 순으로 찾는다).
브랜치는 운영과 호스트 모양·DB 이름이 같아 연결 정보로는 구별이 안 되므로 **표식**으로 가른다:
`site_settings.db_role = "dev"` — `python -m backend.scripts.mark_dev_db` 가 쓰고(운영 호스트면 거부), pytest 의
`conftest.decide_db_target` 과 시드 스크립트는 원격 DB 에 그 표식이 있을 때만 쓴다. 운영(Secret `DATABASE_URL`)은
`./dev.sh --prod-db` 로만, 조회 전용. 로컬 도커 postgres(5433, `pfp_*`)는 `--db-branch` 로 여전히 쓸 수 있다.

venv 인터프리터는 macOS/Linux `venv/bin/python`, Windows `venv/Scripts/python.exe`. 언제나 `<python> -m uvicorn`
으로 부른다 (`venv/bin/uvicorn` 의 셔뱅은 옛 경로라 깨져 있다). 아래 `$PY` 는 그 경로다.

**게이트 — 커밋·배포 전 필수**

```bash
PYTHONPATH=$PWD $PY -m pytest backend/tests -q     # pytest 는 requirements-dev.txt
cd frontend && npm run build                       # 타입체크는 tsc -b 로만 유효
```

- **게이트 명령을 파이프에 물리지 마라.** `npm run build 2>&1 | tail` 의 종료코드는 `tail` 것이라 깨진 빌드가 통과로 읽힌다. `cmd > log 2>&1; echo $?`.
- `npx tsc --noEmit -p tsconfig.json` 은 솔루션 config 라 아무것도 검사하지 않는다.
- 실DB 테스트(advisory lock·격리 등)는 `backend/.env` 가 가리키는 DB — Neon 개발 브랜치(표식 필요) 또는 로컬 도커 `pfp_*` — 에 붙는다. 못 붙으면 skip 이 아니라 **ERROR** 다 — 의도된 것이다. `postgres` 템플릿과 표식 없는 원격 DB(= 운영일 수 있다)는 거부한다.
- 테스트는 바깥 네트워크를 막는다(`conftest.py`). 조용히 인터넷을 타던 테스트 18개가 폴백에 흡수돼 통과하고 있었다. **이 가드는 psycopg2 를 못 막는다** — libpq 가 C 에서 소켓을 연다 (실측: 가드 아래서 외부 호스트에 `psycopg2.connect` 를 걸면 거부가 아니라 타임아웃). DB 쪽 안전장치는 소켓 가드가 아니라 `decide_db_target` 의 표식 검사다.
- `uvicorn --reload` 를 믿지 마라. Windows 에서 조용히 안 돈다(로그는 리로드했다고 말하는데 안 했다). **백엔드를 고쳤으면 dev.sh 를 다시 띄운다.**
- DB 연결을 잃으면 요청이 올 때 15초 간격으로 한 스레드만 다시 붙는다 (`db._maybe_reconnect`, 앱 기동이 켠다). 예전에는 재시작 전까지 "DB 미연결" 로 굳었다. pytest 는 `conftest._no_db_auto_reconnect` 가 꺼 둔다 — 소켓 가드가 libpq 를 못 막으므로 몰래 붙으면 안 된다. 가입 확인이 DB 를 못 읽으면 403(미가입)이 아니라 503 이다.
- 프론트 단위 검사: `cd frontend && node --test "e2e/unit/**/*.test.mjs"` (pytest 의 `test_frontend_unit_suite` 가 같이 돌린다). 브라우저 검사 `e2e/browser` 는 dev 서버가 떠 있어야 하고 게이트에 넣지 않는다.
- **브라우저로 확인한다.** 코드만 봐서는 안 보이는 버그가 반복됐다(전환 시 재조회 0건, 5일 묵은 지수). Playwright 는 devDependency 이고 **브라우저 바이너리는 받지 않는다** — `chromium.launch({ channel: 'chrome' })` 로 설치된 Chrome 을 쓴다. 스크립트는 `NODE_PATH=frontend/node_modules` 로 돌린다.
- 일괄 치환은 구문을 깨뜨린다. 바꾼 뒤 `python -c "import ast; ast.parse(open(f).read())"` 로 확인한다. BSD `sed` 는 `\b` 가 없다.
- 운영 DB 에 직접 붙지 않는다. 스키마 변경은 `schema.py` 에 넣어 기동 시 적용한다.
- 로컬 로그인은 **인증 에뮬레이터**의 고정 계정 `dev@pfp.local` 만 쓴다. Firebase 프로젝트가 운영과 같아서 에뮬레이터 없이 계정을 만들면 실서비스 계정이 된다 (`seed_test_user.py` 는 에뮬레이터가 없으면 거부한다). 비밀번호는 리포에 없다 — Secret Manager `TEST_USER_PASSWORD` 를 `./seed-test-user.sh` 가 받아 넘기고, 브라우저 검사는 `export E2E_PASSWORD="$(gcloud secrets versions access latest --secret=TEST_USER_PASSWORD --project=personalfinancialplatform)"`. 시드는 미국(AAPL·MSFT·NVDA·AMZN)·한국(삼성전자·SK하이닉스·LG에너지솔루션·NAVER) 각 4종목(첫날 실제 종가, 현금 없음)을 `POST /api/portfolio/setup` 과 같은 함수로 넣는다.
- 종목 상세의 `quant.optimizer.note_level`('info' | 'error' | null)이 안내와 실패를 가르는 계약이다. 화면은 문장을 대조하지 않고 이 값으로 색을 고른다.

### 함정

- `init_firebase()` 는 자격증명이 없어도 `True` 를 준다(지연 검증). "Firebase Admin 초기화 완료" 로그를 정상 신호로 읽지 마라 — 실패는 첫 `verify_id_token` 에서 난다.
- 로그 문자열에 `—`·`→` 가 많다. Windows cp949 콘솔에서 레코드가 통째로 버려지는 것을 `backend/__init__.py` 가 UTF-8 재설정으로 막는다. 거기 둔 이유가 있다 — main 을 거치지 않는 pytest·스크립트도 덮어야 해서.
- `backend/.env` 의 `CONNECTION_STRING` 은 Neon 실데이터다. 코드는 `DATABASE_URL` 만 읽고 `CONNECTION_STRING` 은 읽지 않는다 — **그 이름 불일치가 안전장치다.** 승격시키지 마라. 운영 DB 는 `./dev.sh --prod-db` 로만, 조회 전용.
- `FIREBASE_AUTH_EMULATOR_HOST` 를 파일에 쓰지 마라. 이 변수가 보이면 firebase_admin 은 토큰 **서명 검증을 건너뛴다**. `dev.sh --auth-emulator` 와 `seed-test-user.sh` 가 프로세스 환경으로만 넘기고, 운영 런타임에서는 `main.py` 가 이 변수를 보면 기동을 거부한다 (`deploy.sh` 의 가드는 cloudflared 경로만 봐서 gcloud 배포를 못 막았다).
- Cloud Run 에 `FIREBASE_AUTH_EMULATOR_HOST`·`ALLOW_INSECURE_DEV_AUTH` 가 없는 것은 2026-11-16 에 `gcloud run services describe` 로 확인했다. 기동 가드가 재확인 수단이다.

---

## 5. 병렬 에이전트 협업

Claude Code 세션 여러 개가 역할을 나눠 동시에 개발할 때의 규약. 혼자면 이 절은 무시하고 `./dev.sh` 만 쓴다.
병렬로 들어가는 순간 **워킹트리·포트·DB** 가 충돌한다. 셋 다 갈라야 병렬이다.

```bash
./worktree-setup.sh <역할> <슬롯>     # ../pfp-<역할> 워크트리, agent/<역할> 브랜치, 포트 8000+N/3000+N
./auth-emulator.sh && ./seed-test-user.sh   # 인증 에뮬레이터는 창 하나에서 한 번만 (다섯이 공유)
./dev.sh --slot N --db-branch <역할> --auth-emulator
```

| 역할 | 워크트리 | 슬롯 | 소유 경로 |
|---|---|---|---|
| 통합 (main) | `PFP/` | 0 | `CLAUDE.md` `README.md` `ISSUES.md` `*.sh` `requirements*.txt` `frontend/package.json` `lib/market.ts` `services/markets.py` · main 병합 전담 |
| 기능 개발 | `pfp-develop/` | 1 | `frontend/src/pages/` `frontend/src/components/` `backend/routers/` |
| DB 관리 | `pfp-dbmanage/` | 2 | `backend/db/` `backend/services/cash_ledger.py` |
| 테스트 | `pfp-test/` | 3 | `backend/tests/` `frontend/e2e/` |
| 리포트 품질 | `pfp-reportmanage/` | 4 | `report_writer.py` `ai_analysis.py` `daily_report.py` |
| 최적화 | `pfp-programoptimize/` | 5 | `quant_metrics.py` `portfolio_*.py` |

- **한 경로는 한 에이전트만 고친다.** 남의 경로가 필요하면 통합에 요청한다. 통합이 담당 창에 전달한다.
- **대화는 별 구조.** 역할 창은 통합하고만 말한다(`SendMessage`). 세션 이름은 재시작하면 바뀌니 보내기 전에 `ListAgents`. 보고는 네 줄: `브랜치 @해시 / 건드린 경로 / 테스트 결과 / 요청`.
- **DB 는 창마다 하나.** 기본은 Neon 개발 브랜치(§4)인데 여러 창이 같은 브랜치에 쓰면 서로 덮으므로, 병렬에서는 창마다 Neon 브랜치를 따로 파거나 로컬 도커 DB(`pfp_main` `pfp_develop` `pfp_dbmanage` `pfp_test` `pfp_reportmanage` `pfp_programoptimize`, `postgres` 는 템플릿)를 `--db-branch` 로 쓴다. 연결 문자열은 `db-targets.env`(gitignore, `PFP_DB_<이름>`) 에 있고 `dev.sh` 만 읽는다 — `pytest`·`python -c` 는 `backend/.env` 의 `DATABASE_URL`/`DB_*` 로 붙으므로 **두 곳 다** 자기 DB 로 맞춘다. 로컬 도커는 `sslmode=disable` 이 필요하다(SSL 이 없다). 운영 본 브랜치에는 어떤 창도 붙지 않는다.
- **스키마 변경은 창 수만큼 따로 적용된다.** `schema.py` 커밋을 받아도 내 DB 는 옛 스키마다. pytest 는 conftest 가 적용하지만 운영 기동·스크립트는 직접 돌린다 (`init_schema()` 반환값을 본다). 증상은 `no unique or exclusion constraint matching the ON CONFLICT specification` — 그 경로의 쓰기가 통째로 죽는다.
- **venv 와 node_modules 는 심볼릭 링크로 공유된다.** 한 창의 `pip install` 이 전 창에 즉시 반영된다. 패키지는 통합만 건드리고 전 창에 알린다. `.env` 는 복사본이라 키를 회전하면 전부 고친다.
- **수집은 꺼 둔다** (§3). 포트가 겹치면 `strictPort` 로 즉시 실패한다 — 의도된 것. 포트를 물고 있는 고아는 `taskkill //PID <pid> //T //F` (`//T` 를 빼면 `--reload` 자식이 소켓을 물고 남는다).
- Windows Git Bash: `ln -s` 는 `MSYS=winsymlinks:nativestrict` 없이는 조용히 복사본을 만든다. `lsof`·`pkill` 이 없다 → `netstat`·`taskkill`.

**병합**

- `main` 에 직접 커밋하지 않는다. 작업 단위마다, 최소 하루 두 번 main 으로 합치고 각 창이 `git rebase main`.
- 핸드오프 전 게이트(§4)를 통과시킨다. 통과 못 하면 보고하지 않는다.
- **남의 테스트가 setup 단계에서 깨지면 "닿는 방법" 까지만 고친다** (monkeypatch 대상·언팩 형태·import). assert 문구·기대값·케이스 추가/삭제는 소유자 몫이다 — diff 에 assert 줄이 있는가로 판정한다. 같은 커밋에 넣고 사후 통지한다. 예외: xfail 마커처럼 스스로 제거를 요구하는 장치는 그 요구를 따른다.
- 게이트가 두 브랜치에 걸쳐 있으면 ① 빨간 원인이 자기 코드가 아니고 ② 자기 커밋이 먼저 있어야 소유 창이 고칠 수 있고 ③ 통합이 둘을 같이 받아 초록을 확인할 때만 빨간 채로 커밋하고, 커밋 메시지 첫 줄에 표시한다.
- 병합 후 `pytest backend/tests/test_market_isolation.py` 를 돌린다.

---

## 6. 배포

프론트만 바뀌었으면 2번만 한다.

```bash
# 1) 백엔드
TAG="rel-$(date +%Y%m%d-%H%M)"
gcloud builds submit --tag "gcr.io/personalfinancialplatform/pfp-backend:$TAG" .
gcloud run deploy pfp-backend --region asia-southeast1 --image "gcr.io/personalfinancialplatform/pfp-backend:$TAG" --quiet

# 2) 프론트
cd frontend && npm run build && cd .. && npx firebase-tools deploy --only hosting
```

- 스키마는 기동 시 `init_schema()` 가 적용한다. 로그에 `DB 스키마 초기화 완료` 가 찍히는지 본다.
  `_DDL` 이 지난번과 같으면(`site_settings.schema_ddl_hash`) 표를 잠그지 않고 `… 생략 (해시 …)` 으로 끝난다 (2026-12-08).
  DB 를 손으로 고쳤거나 해시 이전 리비전으로 롤백했다가 다시 올릴 때는 그 행을 지우고 재기동해야 DDL 이 다시 돈다.
- 운영은 컨테이너마다 uvicorn **워커 2개**다 (`WEB_CONCURRENCY=2`, Cloud Run 환경변수, 2026-12-08). Dockerfile 기본값은 1 이다.
  요금은 인스턴스 크기·시간으로 매겨져 워커 수와 무관하고, 1개일 때 2 vCPU 중 하나가 GIL 로 놀았다. 메모리는 워커 1개 때 최대 29%.
  바꾸거나 되돌릴 때는 `gcloud run services update pfp-backend --region asia-southeast1 --update-env-vars=WEB_CONCURRENCY=1`
  (`--set-env-vars` 금지). 워커마다 메모리 캐시·DB 풀(80)·잡 스레드가 따로고, FMP·yfinance 한도는 워커 수로 나눈다. 기동 정비는 컨테이너에서 한 번.
- 환경변수는 Secret Manager. `gcloud run deploy --set-env-vars` 는 **기존 값을 전부 날린다** → `--update-secrets`.
- `.dockerignore` 의 비밀값 패턴은 `**/.env` 여야 한다(`backend/.env` 가 이미지에 들어간 적이 있다. 옛 태그에는 아직 남아 있다).
- `/api/**` 응답은 `Cache-Control: no-store` 다 (`firebase.json` + `main.py` 미들웨어 둘 다). Hosting 이 기본 10분 캐시를 해서 고친 뒤에도 옛 응답이 나가고 사용자 데이터가 섞일 수 있었다.
- 배포 뒤 상태 확인은 `https://zoopzoop.ai.kr/api/health` (`{"status","db","snapshot_fresh"}`). `/health` 는 Hosting 이 Cloud Run 으로 넘기지 않아 밖에서는 404 다.
- `deploy.sh` 는 운영 배포가 아니다 — 로컬 백엔드를 cloudflared 터널로 잠깐 공개하는 데모용이다.
- **검색 노출 구조 (2026-12-04).** 라우트마다 정적 HTML(`frontend/scripts/postbuild.mjs` + `src/seo/prerender.tsx`)에 h1·본문·canonical·JSON-LD 가 들어간다 —
  네이버는 JS 렌더링 전 정적 HTML 로 먼저 색인한다. **새 SPA 라우트**는 `seoRoutes.ts` ROUTE_META · `seoContent.ts` · `public/sitemap.xml` 에 넣어야 한다
  (firebase.json 의 리라이트가 알려진 경로만 받으므로, 빠뜨리면 운영에서 404). `e2e/unit/seoStatic.test.mjs` 가 어긋남을 잡는다.
  로그인 콜백은 `/auth/**` 아래에 둔다. `/assets` 파일 이름에 해시가 있어야 1년 immutable 캐시를 받는다. 없는 주소는 진짜 404(`404.html`, noindex)다.

---

## 7. 작업 방식

- 고치기 전에 §2 의 사고를 읽는다. 규칙의 이유를 모르는 채 걷어내면 그 사고가 돌아온다.
- 증상이 원인을 가리키지 않는 경우가 많다("내 테스트가 이상하게 깨진다" = 옛 스키마, "캐시가 안 지워진다" = 서버 메모리 캐시). 자기 코드를 의심하기 전에 환경을 확인한다.
- 숫자 기준값(`163 passed`)을 문서·스크립트에 박지 않는다. 조용히 낡는다. 재는 방법을 적는다.
- 두 구현이 같은지 볼 때는 진짜 런타임에 묻는다 (§2.4).

## 8. 규칙은 증거로 바꾼다

이 문서는 그때까지 알던 최선이지 진리가 아니다. **코드를 읽어보니 규칙이 서술하는 상황이 더는 없다 / 규칙대로 했더니 문제가 생겼다 / 같은 목적을 더 잘 달성하는 방법을 찾았고 왜 나은지 말할 수 있다** 면 바꾼다. "보통은 이렇게 한다", "더 깔끔하다", 이유를 모르겠어서 — 는 근거가 아니다.

절차: 역할 창은 편집하지 않고 통합에 근거와 함께 제안한다. 통합이 반영하고 **무엇을 보고 바꿨는지** 남긴다. `CLAUDE.md` 편집은 통합만 한다(다섯 창이 전부 규칙을 추가하고 싶어해 매 병합마다 충돌했다).
