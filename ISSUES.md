# 알려진 문제

고치면 여기서 지운다. 항목마다 확인한 방법을 적는다 — "추정" 은 코드만 읽은 것이다.
마지막 점검 2026-11-22 (FMP 전환 · dev/운영 백필 · 게이트 · 운영 화면 확인).

---

## 데이터 출처 (2026-11-22 FMP 전환 이후)

### D-1. 한국 종목 배당수익률이 의심스럽다 (삼성전자 8.93%)
- 한국 종목은 여전히 yfinance 다 (FMP Starter 는 미국만). `routers/ticker.py` 는 yfinance `dividendYield` 를 "이미 퍼센트" 로 보고 내보낸다 — 한국 종목에도 맞는지 실측이 없다. 미국 종목은 FMP 배당 이력 × 연간 횟수 ÷ 현재가로 다시 계산한다 (NVDA 0.80%, AAPL 0.32%).

### D-2. 차트의 과거 OHLC 가 호가 단위가 아니다
- 배당 반영 수정주가라 체결된 적 없는 값이 나온다 (삼성전자 ₩286,041). 미국도 FMP `dividend-adjusted` 로 같은 성질이다 (센트 단위라 덜 보일 뿐). 차트에 "수정주가" 표기를 하거나 OHLC 는 미조정으로 받는다.

### D-3. 인증 없는 시세 엔드포인트가 임의 티커로 공급원을 두드린다
- `/api/signals/regime` `/technical-chart` `/pairs-auto` `/signal-score` `/api/ticker/{t}/detail` `/api/portfolio/ticker-exists` 는 로그인 없이 임의 티커를 받는다. 미국은 이제 FMP 라 **키 하나의 분당 300회**를 모든 사용자가 나눠 쓴다 — 한 명이 없는 티커를 바꿔 가며 부르면 다른 사용자의 시세가 429 로 밀린다. 종목 상세 첫 조회가 FMP 5~6회다. 익명 IP 레이트리밋(`rate_limit_repo`)을 이 경로에도 붙일지 정한다.

### D-4. FMP 라이선스
- FMP 개인 플랜(Starter 포함) 약관은 개인·비상업 용도만 허용하고, 웹사이트에 데이터를 보여 주려면 별도 Data Display and Licensing Agreement 가 필요하다 (Terms §2.2.1–2.2.2). 운영자가 판단해 Starter 로 진행했다. 공개 서비스로 키우기 전에 FMP 영업에 확인한다.

### D-5. FMP 와 Yahoo 의 지표 정의 차이
- PEG(AAPL FMP 1.86 / Yahoo 2.82), EV/EBITDA, 당좌비율이 다르게 정의돼 있어 퀀트 점수의 밸류 팩터가 전환 전과 달라졌다. 애널리스트 '건수' 는 FMP 등급 집계라 Yahoo 의 애널리스트 수보다 크다 (화면·프롬프트는 "N건" 으로 표기). ETF(SPY) 는 P/E 가 비고 베타·시총이 생겼다.
- FMP 뉴스의 `publishedDate` 에는 시간대가 없다. 미 동부로 읽는다 (실측 정황은 맞지만 문서 근거 없음).

### D-6. Starter 가 막은 심볼은 yfinance 로 남아 있다
- WTI(CL=F), 천연가스(NG=F), 달러인덱스(DX-Y.NYB), 한국 전부. 국채 금리(^TNX ^IRX ^FVX ^TYX)는 FMP treasury-rates 의 **일별** 값이라 장중에는 변하지 않는다.

### D-7. 장외(프리·애프터마켓) 가격은 받지 않는다
- 예전과 같다. FMP `aftermarket-trade` 는 되지만 정규장 기준 등락과 섞이면 스냅샷이 어긋나 넣지 않았다 (`live_quotes` 주석).

---

## 열려 있음

### O-1. 5년보다 오래된 포트폴리오의 자산곡선은 '최근 5년' 기준이다
- DB 는 일봉을 5년만 둔다 (`price_source.RETENTION_YEARS`, 수집기가 매일 정리). 첫 거래가 그보다 앞서면 곡선과 TWRR 이 보관 범위 첫날에서 시작한다 — 첫 시점의 보유·현금은 맞지만 "누적 수익률" 이 실제로는 "5년 전부터" 다. 보관 범위에 가격이 하나도 없는 종목(오래전 상장폐지)의 매매 현금 효과는 곡선에서 빠진다. 2026-11 현재 해당 계정 없음. 화면 문구로 알릴지 정한다.

### O-0. `pfpstudio.io` 도메인이 존재하지 않는다
- 2026-11-22 `nslookup pfpstudio.io 8.8.8.8` → NXDOMAIN. `personalfinancialplatform.web.app` 은 정상. 도메인 등록 만료 또는 DNS 레코드 누락으로 보인다 (배포와 무관). 등록 기관과 Firebase Hosting 커스텀 도메인 설정을 확인한다.

### O-2. 비로그인 최적화 레이트리밋의 IP 는 호출자가 쓴 값이다
- `X-Forwarded-For` 의 **첫 값**을 IP 로 쓴다. 스크립트가 값을 바꿔 가며 보내면 IP 당 3회/시간은 우회되고, 실제 상한은 전체 60회/시간뿐이다. 비용 상한으로는 충분하지만 "한 사람" 을 막지는 못한다.
- Cloud Run 은 실제 피어를 **마지막**에 덧붙이므로, 마지막 홉(또는 Firebase Hosting 리라이트 경로면 뒤에서 두 번째)을 쓰면 위조가 안 된다. 경로별 홉 수를 실측한 뒤 바꾼다.
- 로그인 사용자는 이 경로에 횟수 제한이 없다 (관리자 `ai_enabled` 스위치는 이제 적용된다).

### O-3. 자산곡선의 마지막 점이 시간외 가격일 수 있다 (동작 변화, 결함은 아님)
- 실시간가 주입이 티커별 게이트로 바뀌면서(`live_prices._inject_live`), 04:00–20:00 ET / 08:30–18:00 KST 의 시간외 체결도 곡선 프레임의 당일 칸을 덮는다. `metrics` 의 총자산은 전부터 그렇게 했으므로 둘은 일치하지만, 곡선의 마지막 점이 "확정 종가" 라는 보장은 없어졌다. 화면에 '시간외' 표기를 할지 결정한다.

### O-4. `on_event` 가 deprecated 다
- `backend/main.py` 의 `@app.on_event("startup"/"shutdown")`. lifespan 으로 옮길 때 `on_startup` 을 직접 부르는 테스트 두 개를 같이 고친다.

### O-5. 큰 파일
- `pages/AlphaTerminal.tsx` 3,300줄, `LensReport.tsx` 1,780줄, `routers/portfolio.py` 1,380줄, `components/TickerDetailModal.tsx` 900줄, `routers/ticker.py` 690줄(라우터 안에 계산 로직). 병렬 협업의 소유 경로가 파일 단위라 두 사람이 같은 파일을 고치게 된다. 화면 단위 분할은 별도 작업으로 잡는다.

### O-6. `deploy.sh` 는 mac 전용 데모 스크립트다
- cloudflared 터널로 로컬 백엔드를 잠깐 공개하는 용도이고 `brew`·`pkill`·`venv/bin/python` 을 전제한다. 운영 배포(gcloud)와 무관하다. 쓰지 않으면 지운다.

### O-7. 옛 문서의 미해결
- 운영 Neon·관리자 계정 비밀번호 로테이션, `gcr.io` 옛 이미지 태그(`backend/.env` 포함) 정리, `naver-site-verification` 미등록.

---

## 코드 주석이 가리키는 옛 번호 (2026-11-16 이전 목록)

코드에 `ISSUES S-2` 처럼 남은 참조는 그날 목록의 번호다. 대응: S-1 테스트 계정 · S-2 비로그인 최적화 비용(→ O-2) ·
S-3 시세 엔드포인트 남용(→ D-3) · S-4/S-5 인증 우회 변수 · B-1 비로그인 "계산 실패" · B-2 배당수익률(→ D-1) ·
B-3 조정 OHLC(→ D-2) · B-4 한국 실시간가 미주입(→ O-3) · B-5/B-6 국면 패널 · B-7 모바일 · B-8 "펀드 정보" ·
B-9 /health · C 조용한 실패 · T-1 실DB 테스트(→ O-1) · T-2 write-guard 테스트 · T-3 setup.sh · T-4 on_event(→ O-4).

## 2026-11-22 에 해결한 것 (기록용)

- 장이 닫힌 시간에 옛 시세가 나가던 버그: 시세 캐시는 '가격이 움직일 수 있는 시간' 에만 갱신해서, 그 시간에 아무도 안 보면 주말 내내 옛 값이 나갔다 (운영 실측: S&P 500 목요일 값 7,306 ← 금요일 종가 6,910 / 종목 추가 폼 AAPL 78일 전 값 328.21 ← 342.56). 캐시 값이 그 시장의 마지막 종가 확정 시각(미 16:20 ET · 한 15:45 KST)보다 먼저 기록됐으면 한 번 다시 받는다 (`live_quotes._predates_last_close`).
- 미국 시세·재무를 FMP(Starter)로 전환. 일봉은 DB 증분 수집(수정주가 변경·얕은 이력·중간 구멍·거래량 누락을 감지해 5년치 교체), DB 보관 5년·매일 자동 정리. 실시간 시세는 DB 공유 캐시라 호출이 사용자 수가 아니라 종목 수에 비례.
- **운영 쓰기 락이 동작하지 않던 버그**: Neon pooler(PgBouncer 트랜잭션 모드)에서 세션 advisory lock 이 요청에 붙지 않아 동시 요청이 입금·보유를 중복 기록할 수 있었다 → 트랜잭션 락으로 교체 (dev 실측: pooler 실패 → 수정 후 통과).
- DB 에서 3y·7y·10y·max 를 읽으면 약 830일만 오던 버그.
- 베타 없음을 1.0 으로 채우던 것, ADR 시가총액 통화(TSM 이 TWD 로 표시), 최적화 프롬프트의 시총 $0.00 위장.
- Neon dev 브랜치 연결 (`DATABASE_URL_DEV` 비밀값, dev 표식). 실DB 테스트가 dev 에서 돈다.
- 최적화 프롬프트의 공매도 줄·규칙 삭제 (FMP 에 데이터 없음, 운영자 결정).

## 2026-11-16 에 해결한 것 (기록용)

- 테스트 계정: `test@gmail.com`(운영 Firebase·DB 에 존재하지 않음을 확인) 대신 **에뮬레이터 전용** `dev@pfp.local`. 비밀번호는 Secret Manager `TEST_USER_PASSWORD`, 리포에서 제거. `./seed-test-user.sh` 가 미국·한국 각 4종목 + 현금을 시드한다.
- `ALLOW_INSECURE_DEV_AUTH` 스위치와 `X-User-ID` 헤더 경로 삭제. 운영 런타임에서 `FIREBASE_AUTH_EMULATOR_HOST` / `ALLOW_INSECURE_DEV_AUTH` 가 있으면 기동 거부 (`main._refuse_unsafe_runtime`). Cloud Run 환경변수에 둘 다 없음을 확인.
- 비로그인 AI 최적화: IP 당 3회/시간 + 전체 60회/시간 (`anon_rate_limit` 테이블, 확인 불가 시 503). 관리자 `ai_enabled` 스위치가 이 경로에도 적용.
- `/api/health` 추가 (운영 도메인에서 닿는 상태 확인 주소).
- 종목 상세: 비로그인 "계산 실패" 오표시 → 안내 문구(`note_level`), "펀드 정보" → "종목 정보", 옛 recharts 차트 경로·`VITE_TICKER_CHART` 스위치 삭제.
- 한국 종목 실시간가가 자산곡선에 주입되지 않던 미국 전용 게이트 제거 (티커별·세션 날짜별).
- 조용히 실패하던 자리(`except: pass`) 전부에 로그. `save_prices_to_db` 가 DB 미연결로 0 을 돌려줄 때 로그.
- 시장 국면 패널: 지수 이름 표시, 세로축 도메인 고정; 모바일 390px 검색 버튼·지표 띠·마퀴 겹침.
- `setup.sh` 크로스플랫폼, 게이트를 파이프에 물리지 않음. `test_price_write_guard` 의 DB 의존 수정.
