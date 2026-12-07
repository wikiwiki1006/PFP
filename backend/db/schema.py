"""
backend/db/schema.py
──────────────────────
테이블 DDL 정의. 기동할 때마다 실행되며 멱등이다.

예전에는 여기서 `pfp/data/*.json` 과 `outputs/*.md` 를 DB 로 옮기는 1회성
마이그레이션(`_migrate_json`)도 돌렸다. 인증이 붙기 전, 사용자가 한 명이고
데이터가 파일에 있던 시절의 코드다. 제거한 이유는 세 가지가 동시에 막고
있었기 때문이다:

  1. 그 코드는 `ON CONFLICT(user_id, ticker)` 로 upsert 했는데, 거기 맞는
     유니크 제약이 더는 없다. 아래 DO 블록이 `holdings` 기본키를
     `(user_id, market, ticker)` 3컬럼으로 바꾼다. 실제로 실행하면
     `no unique or exclusion constraint matching the ON CONFLICT
     specification` 로 죽는다.
  2. 전부 `user_id='default'` 로 넣는데 `fk_holdings_user` 가 `users` 를
     참조한다. 그 행이 없는 DB 에서는 FK 위반으로 죽고, 있는 DB 에서는
     스킵 가드(`holdings WHERE user_id='default'`)에 걸려 애초에 들어오지
     않는다. 성공하는 경로가 없다.
  3. 설령 들어갔어도 조회 경로가 전부 토큰의 uid 로 거르므로(CLAUDE.md §1.2)
     `'default'` 행은 어떤 사용자에게도 보이지 않는다.

원본도 남아 있지 않다 — `pfp/data/` 는 리포에 존재하지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time

from backend.db import get_conn, is_available

logger = logging.getLogger(__name__)

_DDL = """
-- 사용자 테이블
--   id = Firebase UID. 비밀번호는 저장하지 않는다 (Firebase Auth 가 관리 — 이메일 가입·로그인 때
--   서버를 거쳐 Firebase 로 전달만 된다).
--   보관하는 개인정보: 이메일(카카오는 없을 수 있음) · 닉네임(name) · 아이디(username) · 가입 공급자
--   · 이메일 인증 여부 · 프로필 사진 주소(소셜 가입, 메뉴 아바타) · 가입·마지막 로그인 시각 · 기본 시장
--   · 약관 동의 기록 · 만 14세 확인 시각. 가입 화면 고지(AuthModal)·개인정보 처리방침과 같아야 한다 —
--   컬럼을 늘리면 그 둘도 고친다.
CREATE TABLE IF NOT EXISTS users (
    id          TEXT PRIMARY KEY,
    name        TEXT,
    email       TEXT,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS provider      TEXT;   -- google | password | naver | kakao
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified BOOLEAN DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS photo_url     TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS disabled      BOOLEAN DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS username      TEXT;
-- 나이: 2026-12-02 부터 받지 않는다. 가입 완료 창에서 선택 입력으로 받았지만 쓰는 곳이 한 군데도
-- 없었다 — 쓰지 않는 개인정보는 받지 않는다(최소 수집, 개인정보 보호법 제16조). 이미 받은 값은
-- 기동 때마다 비운다(멱등 — 두 번째부터는 0행).
-- 컬럼을 DROP 하지 않는 이유: 병렬 작업 창들과 배포 중의 옛 인스턴스가 같은 DB 를 쓰는데, 옛 코드의
-- users_repo.get_user 는 `SELECT ..., age` 를 한다. 컬럼이 사라지면 그 조회가 예외 → None 이 되어
-- 옛 코드 쪽 로그인 화면이 프로필을 잃는다. 모든 창·배포가 이 커밋 뒤로 넘어간 다음에 DROP 해도 된다.
ALTER TABLE users ADD COLUMN IF NOT EXISTS age           SMALLINT;
UPDATE users SET age = NULL WHERE age IS NOT NULL;
-- 가입 동의 기록 (2026-12-02). 가입 경로(routers/auth 의 signup · social/register)만 채운다.
--   terms_version      동의한 이용약관 버전 (routers/auth.TERMS_VERSION 과 같은 형식, 예 '2026-12-02')
--   terms_agreed_at    그 동의 시각
--   age14_confirmed_at '만 14세 이상입니다' 확인 시각
-- 이 날 전에 가입한 계정은 셋 다 NULL 이다 — 동의 기록이 없다는 사실 그대로다.
ALTER TABLE users ADD COLUMN IF NOT EXISTS terms_version      TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS terms_agreed_at    TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS age14_confirmed_at TIMESTAMPTZ;
-- 관리자 권한. 일반 가입 경로로는 절대 설정되지 않고, 시드 스크립트로만 부여한다.
-- 권한을 토큰(Firebase custom claims)이 아니라 DB 에 두는 이유는, 토큰은 갱신 전까지
-- 옛 값을 들고 있어 권한 회수가 즉시 반영되지 않기 때문이다.
ALTER TABLE users ADD COLUMN IF NOT EXISTS is_admin      BOOLEAN NOT NULL DEFAULT FALSE;
-- 로그인 후 처음 열릴 시장. 사용자가 프로필에서 고른다.
-- 기본값을 US 로 둔 이유는 기존 사용자의 보유 종목이 전부 미국 종목이라,
-- 값이 없던 계정이 갑자기 빈 한국 화면으로 열리면 데이터가 사라진 것처럼 보인다.
ALTER TABLE users ADD COLUMN IF NOT EXISTS default_market TEXT NOT NULL DEFAULT 'US';
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(LOWER(email)) WHERE email IS NOT NULL;
-- 아이디는 로그인 식별자다. 대소문자를 구분하면 'Foo' 와 'foo' 가 다른 계정이 되어
-- 사용자가 혼란스럽고 사칭에도 쓰일 수 있으므로, 소문자 기준으로 유일성을 건다.
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users(LOWER(username)) WHERE username IS NOT NULL;

-- 사이트 전역 설정 (관리자만 변경).
--   AI 기능은 호출마다 외부 API 비용이 나간다. 비용이 급증하거나 키를 갈아끼우는
--   동안 서비스를 통째로 내리지 않고 기능만 끌 수 있어야 해서 스위치를 둔다.
--   키-값 한 줄짜리 테이블이라 설정이 늘어도 마이그레이션이 필요 없다.
CREATE TABLE IF NOT EXISTS site_settings (
    key        TEXT PRIMARY KEY,
    value      JSONB NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    updated_by TEXT
);

-- 심층 분석 사용 기록.
--   관리자가 '24시간 1회' 제한을 켰을 때 판단 근거가 된다. 잡 저장소는 메모리라
--   서버가 재시작되면 사라지고, reports 테이블은 취소·실패한 시도를 남기지 않아
--   횟수 계산에 쓸 수 없다. 그래서 시도 자체를 따로 기록한다.
--   used_at 에 인덱스를 두는 이유는 조회가 늘 "최근 N시간" 범위이기 때문이다.
CREATE TABLE IF NOT EXISTS deep_analysis_usage (
    id       BIGSERIAL PRIMARY KEY,
    user_id  TEXT NOT NULL,
    kind     TEXT NOT NULL,           -- equity_research | industry_research | macro_scenario
    used_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_deep_usage_user_time
    ON deep_analysis_usage(user_id, used_at DESC);

-- 백그라운드 잡 상태.
--   전에는 프로세스 메모리에만 있었다. Cloud Run 은 인스턴스를 여러 개 띄우고
--   세션 고정도 없어서, 생성은 A 인스턴스에서 도는데 폴링이 B 로 가면
--   "잡을 찾을 수 없습니다" 가 떴다 — 사용자에게는 리포트가 증발한 것으로 보인다.
--   DB 에 두면 어느 인스턴스가 받아도 같은 상태를 본다. 재시작도 견딘다.
--
--   cancelled 를 status 와 별도 컬럼으로 두는 이유: 작업 스레드는 이 값만
--   짧은 주기로 확인하면 되고, 결과(result)까지 매번 읽어 올 필요가 없다.
CREATE TABLE IF NOT EXISTS jobs (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,              -- reports | macro | optimizer
    user_id    TEXT,
    status     TEXT NOT NULL,              -- pending | done | error | cancelled
    result     JSONB,
    message    TEXT,
    cancelled  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- 오래된 잡 청소용
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at);

-- ── 시장 구분 (US / KR) ──────────────────────────────────────────────────────
--   미국과 한국 자산을 완전히 분리해 다룬다. 한 포트폴리오에 원화·달러 종목이
--   섞이면 평가액이 `800,000 + 2,300` 처럼 단위 없이 더해져 수익률·비중·최적화가
--   전부 무의미해진다. 화면도 시장별로 갈리므로 조회는 항상 market 을 건다.
--
--   테이블을 복제하지 않고 컬럼으로 나눈 이유: 복제하면 스키마가 두 벌이 되어
--   이후 모든 변경을 두 번 해야 한다. 사용자에게는 완전히 별개로 보이면서
--   유지보수는 한 벌로 끝난다.
--
--   기존 데이터는 전부 미국 종목이므로 US 로 채운다(DEFAULT 'US').
ALTER TABLE holdings  ADD COLUMN IF NOT EXISTS market TEXT NOT NULL DEFAULT 'US';
ALTER TABLE trade_log ADD COLUMN IF NOT EXISTS market TEXT NOT NULL DEFAULT 'US';
ALTER TABLE reports   ADD COLUMN IF NOT EXISTS market TEXT NOT NULL DEFAULT 'US';

-- 같은 사용자가 두 시장에서 같은 티커를 가질 수 있어야 한다.
-- (예: 미국 계좌의 005930 ADR 과 한국 계좌의 005930.KS 는 별개 자산)
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'holdings_pkey') THEN
        IF NOT EXISTS (
            SELECT 1 FROM pg_index i
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
            WHERE i.indrelid = 'holdings'::regclass AND i.indisprimary AND a.attname = 'market'
        ) THEN
            ALTER TABLE holdings DROP CONSTRAINT holdings_pkey;
            ALTER TABLE holdings ADD PRIMARY KEY (user_id, market, ticker);
        END IF;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_trade_log_user_market_date
    ON trade_log(user_id, market, trade_date DESC);
CREATE INDEX IF NOT EXISTS idx_reports_user_market
    ON reports(user_id, market, created_at DESC);

-- 탈퇴한 사용자가 남긴 공용 리포트의 작성자 자리.
--   공용 리서치(scope='shared')는 종목·산업 분석이라 특정 개인의 것이 아니고
--   다른 사용자들이 캐시로 재사용한다. 그래서 탈퇴 시 지우지 않고 작성자만
--   이 행으로 옮긴다.
--   reports.user_id 는 NOT NULL 이고 users 를 참조하므로, 이 행이 실제로
--   있어야 한다. 없으면 익명화가 FK 위반으로 실패하고 **탈퇴 전체가 롤백된다** —
--   실제로 그래서 탈퇴가 계속 실패하고 DB 행만 남는 계정이 쌓였다.
--   이메일이 없으므로 로그인·가입 경로에 걸리지 않는다.
INSERT INTO users (id, name, email)
VALUES ('__deleted__', '(탈퇴한 사용자)', NULL)
ON CONFLICT (id) DO NOTHING;

-- 개인 데이터는 사용자 삭제 시 함께 지워져야 한다 (탈퇴 요구 대응).
-- 기존 테이블에 FK 가 없으므로 소급 적용한다.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_holdings_user') THEN
        ALTER TABLE holdings  ADD CONSTRAINT fk_holdings_user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_trade_log_user') THEN
        ALTER TABLE trade_log ADD CONSTRAINT fk_trade_log_user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_reports_user') THEN
        ALTER TABLE reports   ADD CONSTRAINT fk_reports_user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
    END IF;
END $$;

-- 보유 종목 (사용자별)
CREATE TABLE IF NOT EXISTS holdings (
    user_id     TEXT NOT NULL DEFAULT 'default',
    ticker      TEXT NOT NULL,
    qty         NUMERIC NOT NULL DEFAULT 0,
    avg_cost    NUMERIC NOT NULL DEFAULT 0,
    sector      TEXT NOT NULL DEFAULT 'Other',
    updated_at  TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (user_id, ticker)
);

-- 거래 이력 (사용자별)
CREATE TABLE IF NOT EXISTS trade_log (
    id          SERIAL PRIMARY KEY,
    user_id     TEXT NOT NULL DEFAULT 'default',
    trade_date  DATE NOT NULL,
    ticker      TEXT NOT NULL,
    trade_type  TEXT NOT NULL,
    qty         NUMERIC NOT NULL,
    price       NUMERIC,
    memo        TEXT,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_trade_log_user_date
    ON trade_log(user_id, trade_date DESC);

-- 금액·수량 컬럼을 NUMERIC 으로 (ISSUES P-15, 2026-11-27).
--   재생(cash_ledger)은 Decimal 로 계산·반올림하는데 float8 에 저장하면 그 값이 다시
--   이진수로 깎였다 — ₩10조 입출금 뒤 현금이 1755999.099609375 로 남았던 컬럼이다.
--   옛 값은 **가장 짧은 십진 표기**(float8 → text, extra_float_digits=1 이면 PG12+ 의
--   기본 출력)로 옮긴다. 파이썬 `cash_ledger.dec()`(`repr`)와 같은 규칙이라 화면이
--   보던 값 그대로다. `::numeric` 직접 캐스트는 15자리로 잘라 다른 값을 만든다.
--   이미 NUMERIC 이면 아무것도 안 한다 (멱등). 이 컬럼에 기대는 뷰·인덱스는 없다
--   (인덱스는 user_id·market·trade_date·id 뿐 — 2026-11-27 dev 에서 확인).
DO $$
DECLARE
    c record;
BEGIN
    PERFORM set_config('extra_float_digits', '1', true);
    FOR c IN
        SELECT table_name AS t, column_name AS col FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND ((table_name = 'holdings'  AND column_name IN ('qty', 'avg_cost'))
            OR (table_name = 'trade_log' AND column_name IN ('qty', 'price')))
          AND data_type = 'double precision'
    LOOP
        EXECUTE format('ALTER TABLE %I ALTER COLUMN %I TYPE NUMERIC USING %I::text::numeric',
                       c.t, c.col, c.col);
    END LOOP;
END $$;

-- 거래 행의 출처 표식 (2026-11-27). 서버가 만든 행을 **메모 문자열이 아니라** 이 값으로
-- 알아본다 — 메모는 사용자가 고칠 수 있고, 사용자가 같은 글자를 직접 쓸 수도 있다.
--   'user'          사용자 입력으로 생긴 행 (매수·매도·✎ 정정·/setup 의 매수)
--   'registration'  보유 등록 매수 (POST /holdings/{티커}) — 체결이 아니라 기록이다 (holdings_returns)
--   'reconcile'     옛 계정 정합화 (`cash_ledger.reconciliation_records`)
--   'seed'          예전 /setup 최초 입금이 함께 치른 이른 매수 — 현금 삭제(2026-12-03) 뒤 새로 만들지
--                   않는다. 남은 행은 보통 매수와 같다
--   NULL            표식이 생기기 전의 행
-- 현금 행(CASH 입출금)과 그 표식은 아래 `purge_cash_records` 가 지운다.
ALTER TABLE trade_log ADD COLUMN IF NOT EXISTS origin TEXT;

-- 시장 가격 캐시 (일별 종가) — 공통 데이터
CREATE TABLE IF NOT EXISTS market_prices (
    ticker      TEXT NOT NULL,
    price_date  DATE NOT NULL,
    close_price DOUBLE PRECISION NOT NULL,
    updated_at  TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (ticker, price_date)
);
-- (ticker, price_date DESC) 보조 인덱스는 기본키와 같은 열이라 지웠다 — `drop_redundant_indexes`.
-- 일별 거래량. 트레이딩 신호 1차 필터(당일 거래량 vs 20일 평균)에 쓴다.
-- 종가와 같은 (ticker, price_date) 행에 붙이며, 없으면 NULL — 기존 종가 소비자는 영향 없다.
ALTER TABLE market_prices ADD COLUMN IF NOT EXISTS volume DOUBLE PRECISION;

-- 실시간 시장 스냅샷 (1분마다 갱신) — 공통 데이터
CREATE TABLE IF NOT EXISTS market_snapshot (
    ticker          TEXT PRIMARY KEY,
    price           DOUBLE PRECISION,
    change_1d       DOUBLE PRECISION,
    change_1d_pct   DOUBLE PRECISION,
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);

-- 공통 데이터 캐시 (macro, doom_radar, sector 등 유형별 TTL)
CREATE TABLE IF NOT EXISTS common_cache (
    cache_type  TEXT PRIMARY KEY,
    data        JSONB NOT NULL,
    updated_at  TIMESTAMPTZ DEFAULT NOW(),
    expires_at  TIMESTAMPTZ
);

-- 생성된 레포트 (사용자별)
CREATE TABLE IF NOT EXISTS reports (
    id          SERIAL PRIMARY KEY,
    user_id     TEXT NOT NULL DEFAULT 'default',
    report_type TEXT NOT NULL,
    filename    TEXT NOT NULL UNIQUE,
    content     TEXT NOT NULL,
    metadata    JSONB DEFAULT '{}',
    created_at  TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_reports_user_type
    ON reports(user_id, report_type, created_at DESC);

-- 공용/개인 구분 및 재사용 키
--   scope='shared'  : 종목·산업 리서치. 분석 대상이 같으면 누가 만들었든 동일한 결과이므로
--                     최초 1인이 생성한 것을 전체 사용자가 공유한다 (중복 생성·비용 방지).
--   scope='private' : 매크로 시나리오처럼 사용자 프롬프트에 종속된 결과. 공유 불가.
--   subject_key     : 재사용 판정 키. 종목=티커, 산업=industry_id. 그 외 NULL.
ALTER TABLE reports ADD COLUMN IF NOT EXISTS scope       TEXT DEFAULT 'private';
ALTER TABLE reports ADD COLUMN IF NOT EXISTS subject_key TEXT;

-- filename 의 전역 UNIQUE 를 **scope 별 부분 유니크**로 바꾼다.
--
-- 라우터가 만드는 이름에는 사용자 식별자가 없다:
--     daily_brief_{date}.md            macro_{date}_{event_slug}.json
-- 그래서 같은 날 두 번째 사용자의 저장이 첫 사용자의 행을 덮었다.
-- `ON CONFLICT(filename) DO UPDATE` 가 user_id 는 안 바꾸므로
-- **행은 첫 사용자 것으로 남고 내용만 두 번째 사용자 것이 된다.** 실측:
--
--     A 저장 → id=91  user_id=A  content='A 의 보유·손익'
--     B 저장 → id=91  user_id=A  content='B 의 보유·손익'   ← A 가 B 의 손익을 연다
--
-- 일일 브리핑은 그 사용자의 보유와 손익을 담는다. 그리고 B 는 자기 리포트를
-- 목록에서 보지도 못한다 (list_reports 는 작성자 본인 것만 돌려준다).
-- 날짜가 바뀌는 것 말고는 막는 게 없었다 — 엣지 케이스가 아니라 정상 경로다.
--
-- scope='shared'(종목·산업 리서치)의 전역 유일성은 **의도된 설계**다.
-- 같은 대상이면 누가 만들었든 같은 결과이므로 한 행을 공유해 중복 생성과
-- 비용을 막는다. 그래서 그쪽은 그대로 두고 private 만 사용자별로 가른다.
--
-- market 도 키에 넣는다. `daily_brief_{date}.md` 에는 시장이 없어서 같은
-- 사용자의 미국·한국 브리핑이 같은 날 서로를 덮었다 (§1.1).
--
-- 기존 행은 전부 filename 이 유일하므로 더 넓은 키에서도 유일하다 —
-- 제약을 넓히는 것이라 이관이 필요 없다.
--
--- 공용 키에는 분석 등급도 들어간다. `lens_{ticker}_{date}.md` 는 분 단위라
--- 등급을 담지 않아서, 같은 분에 들어온 남의 **기본** 요청이 내 **심층** 행을
--- 덮었다. 심층은 `deep_analysis_usage` 로 하루 한 번이고 할당량은 저장 전에
--- 소비되므로, 그날치 심층이 통째로 사라진 뒤 다시 받지도 못한다.
--- 조회(`find_fresh_shared_report`)는 이미 등급을 정체성에 넣고 있었다 —
--- 저장 키만 몰랐다. 같은 식을 써서 두 사본을 맞춘다.
ALTER TABLE reports DROP CONSTRAINT IF EXISTS reports_filename_key;
CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_shared_filename_tier
    ON reports(market, filename, (COALESCE(metadata->>'model_tier', 'basic')))
    WHERE scope = 'shared';
--- 넓은 키를 먼저 만들고 좁은 옛 키를 지운다. 남겨 두면 옛 키가 먼저 걸려
--- 유니크 위반이 나고 저장이 실패한다.
DROP INDEX IF EXISTS idx_reports_shared_filename;
CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_private_filename
    ON reports(user_id, market, filename) WHERE scope <> 'shared';
CREATE INDEX IF NOT EXISTS idx_reports_shared_lookup
    ON reports(report_type, subject_key, created_at DESC)
    WHERE scope = 'shared';

-- AI 분석 결과 캐시 (사용자별 — 지금은 AI 포트폴리오 피드백, routers/macro.py)
--   보유 종목에서 계산한 내용이라 개인 데이터다. users FK 가 없어 탈퇴 때는 users_repo.delete_user 가
--   같은 트랜잭션으로 지우고, 만료 행은 수집기가 reports_repo.purge_expired_analysis 로 지운다.
CREATE TABLE IF NOT EXISTS analysis_cache (
    id              SERIAL PRIMARY KEY,
    user_id         TEXT NOT NULL DEFAULT 'default',
    analysis_type   TEXT NOT NULL,
    cache_key       TEXT NOT NULL,
    result          JSONB NOT NULL,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    expires_at      TIMESTAMPTZ,
    UNIQUE(user_id, analysis_type, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_analysis_cache_lookup
    ON analysis_cache(user_id, analysis_type, cache_key);

-- 상장 티커 유니버스 (NASDAQ + NYSE 계열 전 종목)
-- 출처: NASDAQ Trader SymDir (nasdaqlisted.txt / otherlisted.txt) — 공개·무제한
CREATE TABLE IF NOT EXISTS ticker_universe (
    ticker       TEXT PRIMARY KEY,
    name         TEXT,
    exchange     TEXT,           -- NASDAQ | NYSE | NYSE MKT | NYSE ARCA | BATS | IEX
    is_etf       BOOLEAN DEFAULT FALSE,
    sector       TEXT,
    industry     TEXT,
    tier         SMALLINT DEFAULT 3,   -- 1=실시간 스트리밍, 2=자주, 3=순환
    active       BOOLEAN DEFAULT TRUE,
    listed_seen  DATE DEFAULT CURRENT_DATE,
    updated_at   TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ticker_universe_tier
    ON ticker_universe(tier, active);
CREATE INDEX IF NOT EXISTS idx_ticker_universe_exchange
    ON ticker_universe(exchange) WHERE active;

-- 종목 분석 결과 캐시 (하루 1회 계산 → 전 사용자 공유)
--   퀀트 스코어·패닉 점수·국면·VaR·성과 등은 일봉 기반이라 하루 단위로만 의미가 바뀐다.
--   최초 호출자가 계산해 저장하면 그날 나머지 호출은 DB 에서 즉시 읽는다.
--   optimizer(포트폴리오 맥락)는 사용자마다 다르므로 여기 넣지 않고 매 요청 계산한다.
CREATE TABLE IF NOT EXISTS ticker_analytics (
    ticker      TEXT NOT NULL,
    period      TEXT NOT NULL,          -- '1y' 등 조회 기간
    payload     JSONB NOT NULL,         -- 공용 응답 본문
    computed_at TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (ticker, period)
);
CREATE INDEX IF NOT EXISTS idx_ticker_analytics_fresh
    ON ticker_analytics(ticker, period, computed_at DESC);

-- market_snapshot 확장: 거래량·고저·세션 구분·수집 경로
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS volume       DOUBLE PRECISION;
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS day_high     DOUBLE PRECISION;
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS day_low      DOUBLE PRECISION;
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS prev_close   DOUBLE PRECISION;
-- regular | pre | post | closed24h : 이 값이 어느 세션의 가격인지
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS session      TEXT;
-- ws(스트리밍) | poll(배치) | close(종가)
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS source       TEXT;
CREATE INDEX IF NOT EXISTS idx_market_snapshot_updated
    ON market_snapshot(updated_at DESC);

-- 비로그인 호출자의 IP 단위 레이트 리밋 기록 (db/rate_limit_repo.py).
--   비로그인 AI 최적화는 계정이 없어 `deep_analysis_usage` 로 셀 수 없다. 시도
--   한 건을 한 행으로 남기고 "최근 N초" 안의 행 수를 센다. 메모리에 두지 않는
--   이유는 jobs 와 같다 — Cloud Run 인스턴스마다 따로 세면 한도가 인스턴스 수만큼
--   곱해진다. bucket 은 엔드포인트 구분('optimizer_ai' 등).
--   인덱스 둘: IP 당 한도는 (bucket, ip, hit_at), 전체 한도는 (bucket, hit_at) 로 센다.
CREATE TABLE IF NOT EXISTS anon_rate_limit (
    id      BIGSERIAL PRIMARY KEY,
    bucket  TEXT NOT NULL,
    ip      TEXT NOT NULL,
    hit_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_anon_rate_limit_ip_time
    ON anon_rate_limit(bucket, ip, hit_at DESC);
CREATE INDEX IF NOT EXISTS idx_anon_rate_limit_bucket_time
    ON anon_rate_limit(bucket, hit_at DESC);
"""


# ── 현금 기록 정리 (운영자 결정 2026-12-03 — 현금 개념 삭제) ─────────────────────
#
# 입금·출금·현금 잔고가 없어졌다. 남은 현금 기록을 지운다. **어떤 행이 '현금 전용' 인가** 는
# 옛 재생 규칙(`cash_ledger.replay_ledger`, 2026-12-02 판)에서 그대로 읽었다:
#   · 티커가 CASH 인 행은 유형과 출처에 상관없이 현금만 움직였다 — 재생이 `if t == "CASH": … continue`
#     로 보유 계산 전에 빠져나갔다. 사용자 입출금 · /setup 시드 입금(origin 'seed') · 보유 등록 짝
#     입금('registration') · 현금만 맞추던 '원장 정정'(origin 'reconcile', 메모 '원장 정정') 이 전부 여기다.
#   · '원장 정정' 중 **종목 행**(유형 ADJUST, 메모 '원장 정정 — 기존 보유값 유지')은 수량·원가를
#     옮긴다 — 지우면 보유가 바뀐다. 남긴다. ADD/SOLD 는 현금과 보유를 같이 움직였다 — 보유 쪽만
#     남으면 되므로 남긴다.
#   · holdings 의 CASH 행은 현금 잔고 캐시였다.
# 티커 비교는 재생의 정규화(`str.upper().strip()`)와 같은 모양으로 — 앞뒤 공백·탭·줄바꿈을 걷고
# 대문자로 (`portfolio_repo.CASH_ROW_SQL`). 지우기 전후 모든 사용자의 보유(수량·원가)가 같은 것은
# backend/tests/test_cash_purge.py 가 실DB(개발 브랜치)에서 트랜잭션 안에서 지워 보고 대조한다.
#
# 지우기 전에 한 가지를 옮긴다: 표식(origin)이 생기기 전의 **보유 등록 매수**는 같은 날·같은 금액의
# '{티커} 보유 등록' 입금과 짝이어야 등록으로 읽혔다 (price_series 의 옛 `_registration_pairs`).
# 입금이 지워지면 짝을 다시 찾을 수 없으므로 그 매수에 origin='registration' 을 먼저 단다 — 등록은
# '이미 갖고 있다' 는 신고라 그날 평단→종가 차이를 하루 수익으로 세지 않는다 (`holdings_returns`).
# 최초 입금에 포함됐던 이른 매수의 메모 꼬리표('최초 입금에 포함')도 뗀다 — 가리키던 입금이 없다.
#
# 멱등이다: 두 번째부터는 모든 문장이 0행이다. `_DDL` 과 따로 둔 이유: pytest 의 conftest 는 `_DDL`
# 을 여러 창이 함께 쓰는 개발 브랜치에 적용한다 — 데이터 삭제가 거기 섞이면 테스트 한 번에 공유 DB 의
# 기록이 사라진다. 앱 기동(`init_schema`)은 둘 다 돌린다.

def _cash_purge_statements() -> list[tuple[str, str]]:
    from backend.db.portfolio_repo import CASH_ROW_SQL
    cash = CASH_ROW_SQL
    d_cash = CASH_ROW_SQL.replace("ticker", "d.ticker")
    b_cash = CASH_ROW_SQL.replace("ticker", "b.ticker")
    suffix = " 보유 등록"
    return [
        ("registration_marked", f"""
            UPDATE trade_log b SET origin = 'registration'
             WHERE b.origin IS NULL
               AND upper(btrim(b.trade_type)) IN ('ADD', 'BUY')
               AND NOT ({b_cash})
               AND EXISTS (
                   SELECT 1 FROM trade_log d
                    WHERE d.user_id = b.user_id AND d.market = b.market
                      AND d.trade_date = b.trade_date
                      AND {d_cash}
                      AND upper(btrim(d.trade_type)) = 'DEPOSIT'
                      AND d.origin IS NULL
                      AND btrim(d.memo) LIKE '%{suffix}'
                      AND upper(btrim(left(btrim(d.memo), -{len(suffix)})))
                          = upper(btrim(b.ticker))
                      AND abs(d.qty - b.qty * b.price)
                          <= CASE WHEN b.market = 'KR' THEN 0.5 ELSE 0.005 END)
        """),
        ("early_tag_removed", f"""
            UPDATE trade_log
               SET memo = NULLIF(btrim(replace(replace(memo, ' · 최초 입금에 포함', ''),
                                               '최초 입금에 포함', '')), '')
             WHERE memo LIKE '%최초 입금에 포함%'
               AND (origin IS NULL OR origin = 'seed')
               AND NOT ({cash})
        """),
        ("cash_trades_deleted", f"DELETE FROM trade_log WHERE {cash}"),
        ("cash_holdings_deleted", f"DELETE FROM holdings WHERE {cash}"),
    ]


def purge_cash_records(cur) -> dict[str, int]:
    """현금 기록을 지운다 (위 설명). 문장별 행 수를 돌려준다 — 커밋은 호출자가 한다."""
    counts: dict[str, int] = {}
    for name, sql in _cash_purge_statements():
        cur.execute(sql)
        counts[name] = cur.rowcount
    return counts


# ── 카카오 계정 정리 (운영자 결정 2026-12-04) ─────────────────────────────────────────────
# 카카오 로그인을 없앴다(routers/auth). 카카오로 가입한 계정(uid 'kakao:<id>')은 다시 로그인할 길이 없으므로
# 개인 데이터를 **탈퇴와 같은 범위로** 지운다 — `users_repo.delete_user` 를 그대로 부른다: users 행(→ CASCADE 로
# holdings·trade_log·개인 reports) · FK 없는 analysis_cache·jobs·창 지난 deep_analysis_usage, 공용 리포트는
# 작성자만 익명화. 창 안의 이용 기록은 탈퇴와 같이 남아 `usage_repo.purge_orphan_usage` 가 지운다.
# 멱등이다(두 번째부터는 대상 0명). `_DDL` 과 따로 두는 이유는 현금 정리와 같다 — conftest 가 `_DDL` 을
# 공유 개발 브랜치에 적용한다. Firebase 인증 계정(kakao:*)은 여기서 지우지 않는다(DB 계층 · 보고 참고).
KAKAO_UID_PREFIX = "kakao:"


# ── 중복 인덱스 정리 (2026-12-04) ──────────────────────────────────────────────
#
# market_prices 의 `idx_market_prices_ticker (ticker, price_date DESC)` 는 기본키
# `(ticker, price_date)` 와 같은 열이다. B-tree 는 거꾸로도 읽으므로 DESC 가 따로 필요 없다.
# 개발 브랜치 실측(121만 행): 두 인덱스가 각 65MB(표 본체 95MB) — 일봉을 쓸 때마다 둘 다 고치고
# shared_buffers(233MB)를 나눠 먹는다. 한 트랜잭션 안에서 지워 보고(되돌림) 주요 질의 8개의 계획을
# 비교했다: 전부 같은 모양(Bitmap Index Scan → 기본키)·같은 시간대(1y 8종목 1.62→1.52ms, 마지막 날짜
# 120종목 63.8→63.6ms, 5y 8종목 6.92→7.06ms). 마지막 날짜 질의(LATERAL … ORDER BY price_date DESC
# LIMIT 1)도 기본키를 거꾸로 읽는 Index Only Scan 이다.
#
# `_DDL` 과 따로 둔다 — conftest 가 `_DDL` 을 여러 창이 쓰는 개발 브랜치에 적용한다. DROP INDEX 는
# 표에 배타 잠금을 잡으므로, 오래 걸리는 질의가 있으면 기다리지 않고(lock_timeout) 다음 기동에 다시
# 한다 — 그동안 읽기가 줄을 서지 않게. 이미 없으면 아무것도 잠그지 않는다 (멱등).
_REDUNDANT_INDEXES = ("idx_market_prices_ticker",)
_DROP_INDEX_LOCK_TIMEOUT = "2s"


def drop_redundant_indexes() -> list[str]:
    """중복 인덱스를 지운다. 지운 이름 목록 (이미 없으면 빈 목록). 실패는 예외 — 호출자가 로그로 남긴다."""
    dropped: list[str] = []
    with get_conn() as conn:
        with conn.cursor() as cur:
            for name in _REDUNDANT_INDEXES:
                cur.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{name}",))
                if not cur.fetchone()[0]:
                    continue
                cur.execute(f"SET LOCAL lock_timeout = '{_DROP_INDEX_LOCK_TIMEOUT}'")
                cur.execute(f"DROP INDEX IF EXISTS public.{name}")
                dropped.append(name)
    return dropped


def purge_kakao_accounts() -> dict[str, int]:
    """카카오 가입 계정의 개인 데이터를 지운다. 지운 수를 돌려준다 — 실패는 `failed` 로 센다(예외 아님).

    대상 목록을 읽지 못하면 예외를 올린다 — 호출자(init_schema)가 로그로 남긴다.
    """
    from backend.db.users_repo import delete_user
    p = KAKAO_UID_PREFIX
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM users WHERE left(id, %s) = %s ORDER BY id", (len(p), p))
            uids = [r[0] for r in cur.fetchall()]
            if not uids:
                return {"users": 0}
            # CASCADE 로 함께 지워지는 행 수 — delete_user 는 세지 않으므로 로그용으로 미리 센다.
            cur.execute("SELECT (SELECT COUNT(*) FROM holdings WHERE left(user_id, %s) = %s),"
                        "       (SELECT COUNT(*) FROM trade_log WHERE left(user_id, %s) = %s)",
                        (len(p), p, len(p), p))
            holdings, trades = cur.fetchone()
    out = {"users": 0, "failed": 0, "holdings": int(holdings), "trade_log": int(trades),
           "shared_reports_anonymized": 0, "analysis_cache_deleted": 0, "jobs_deleted": 0,
           "usage_rows_deleted": 0}
    for uid in uids:
        r = delete_user(uid)
        if "error" in r:
            out["failed"] += 1                   # 원인은 delete_user 가 로그로 남겼다
            continue
        out["users"] += int(bool(r.get("deleted")))
        for k in ("shared_reports_anonymized", "analysis_cache_deleted", "jobs_deleted",
                  "usage_rows_deleted"):
            out[k] += int(r.get(k) or 0)
    return out


# ── DDL 적용: 이미 적용됐으면 잠그지 않는다, 적용할 때는 잠금 대기에 상한 (2026-12-08) ──────────
#
# `_DDL` 의 ALTER TABLE 은 `ADD COLUMN IF NOT EXISTS` 여도 **열이 있는지 보기 전에** 그 표의
# ACCESS EXCLUSIVE 를 요청한다. 긴 트랜잭션(수집기의 일봉 저장, 오래 걸리는 조회)이 그 표를 쥐고
# 있으면 ALTER 는 기다리고, PostgreSQL 은 **뒤에 온 모든 조회를 그 ALTER 뒤에 줄 세운다** —
# 스케일아웃·배포 때 새 인스턴스 하나가 기동하는 것만으로 서비스 전체가 멈출 수 있었다.
#
# 그래서 두 가지:
#   1) `_DDL` 원문의 SHA-256 을 `site_settings.schema_ddl_hash` 에 남긴다. 기동 때 저장된 해시가
#      지금 코드의 해시와 같으면 DDL 을 아예 돌리지 않는다 — 해시 확인은 잠금을 다투지 않는 SELECT
#      하나다. 해시 기록은 DDL 과 **같은 트랜잭션**이라, DDL 이 실패하면 해시도 남지 않는다.
#      해시가 없는 DB(이 코드가 처음 배포되는 운영 DB 포함)는 한 번 DDL 을 돌려 해시를 남긴다.
#   2) 실제로 돌릴 때는 `SET LOCAL lock_timeout` 을 건다. 잠금을 못 얻으면 그 트랜잭션은 통째로
#      롤백되고(반쪽 적용 없음), 짧게 쉬고 다시 시도한다. 끝내 못 얻으면 logger.error 와 False —
#      `init_schema` 의 계약 그대로다. 기동은 멈추지 않는다(main.on_startup 이 로그만 남긴다).
#      줄을 서는 조회가 기다리는 시간도 한 번에 lock_timeout 까지로 묶인다.
#
# 인스턴스 여럿이 동시에 기동하면 `pg_advisory_xact_lock(hashtext('init_schema'))` 로 한 줄로
# 세운다(이 대기에도 lock_timeout 이 걸린다). 락을 얻은 뒤 해시를 **다시** 본다 — 앞 인스턴스가
# 막 적용했으면 뒤 인스턴스는 표 잠금을 하나도 잡지 않고 끝난다.
#
# 해시는 원문 그대로라 `_DDL` 의 주석만 고쳐도 다음 기동에 DDL 이 한 번 더 돈다 — 멱등이고 잠금
# 대기에 상한이 있으므로 그대로 둔다(주석을 걷어내는 파서가 문자열 안의 '--' 를 잘못 읽는 쪽이 더 위험).
# 해시를 믿는다는 것은 "누가 DB 를 손으로 고치지 않았다" 를 믿는다는 뜻이다 — 손으로 열·인덱스를
# 지웠다면 `DELETE FROM site_settings WHERE key = 'schema_ddl_hash'` 뒤 재기동하면 다시 맞춘다.
# 현금·카카오 정리와 중복 인덱스 정리는 해시와 무관하게 매 기동 돈다 — 앞 둘은 행 잠금뿐이라 조회를
# 줄 세우지 않고, 배포 중 옛 리비전이 쓴 행까지 치우려면 매번 돌아야 한다. 인덱스 정리는 이미 없으면
# 아무것도 잠그지 않고 자기 lock_timeout 이 있다.
SCHEMA_HASH_KEY = "schema_ddl_hash"
_SCHEMA_LOCK_KEY = "init_schema"
_DDL_LOCK_TIMEOUT = "3s"
# 시도 사이 대기(초). 길이 + 1 번 시도한다 — 최악이어도 기동이 15초 남짓 늦어질 뿐이다.
_DDL_RETRY_WAITS: tuple[float, ...] = (1.0, 3.0)
# 다시 해 볼 만한 실패: 잠금 대기 초과 · 교착(다른 창의 conftest 가 같은 DDL 을 잠금 순서 없이 돌린다).
_RETRYABLE_PGCODES = {"55P03": "잠금 대기 초과", "40P01": "교착"}


def ddl_hash() -> str:
    """지금 코드의 `_DDL` 해시 (SHA-256 hex)."""
    return hashlib.sha256(_DDL.encode("utf-8")).hexdigest()


def _stored_ddl_hash(cur) -> str | None:
    """DB 에 기록된 DDL 해시. 표나 행이 없으면 None. 조회 실패는 예외 그대로."""
    cur.execute("SELECT to_regclass('public.site_settings') IS NOT NULL")
    if not cur.fetchone()[0]:
        return None
    # jsonb 문자열을 텍스트로 꺼낸다 (`#>> '{}'`) — 드라이버의 jsonb 해석에 기대지 않는다.
    cur.execute("SELECT value #>> '{}' FROM site_settings WHERE key = %s", (SCHEMA_HASH_KEY,))
    row = cur.fetchone()
    return row[0] if row else None


def _apply_ddl_once(target: str) -> bool:
    """한 트랜잭션: 잠금 상한 → 기동 직렬화 락 → 해시 재확인 → DDL → 해시 기록.

    DDL 을 실제로 돌렸으면 True, 그사이 다른 인스턴스가 적용해 건너뛰었으면 False.
    실패는 예외 그대로 — 트랜잭션은 get_conn 이 롤백한다.
    """
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SET LOCAL lock_timeout = '{_DDL_LOCK_TIMEOUT}'")
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (_SCHEMA_LOCK_KEY,))
            if _stored_ddl_hash(cur) == target:
                return False
            cur.execute(_DDL)
            cur.execute(
                "INSERT INTO site_settings (key, value, updated_by, updated_at) "
                "VALUES (%s, %s::jsonb, %s, NOW()) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
                "updated_by = EXCLUDED.updated_by, updated_at = NOW()",
                (SCHEMA_HASH_KEY, json.dumps(target), "init_schema"),
            )
    return True


def apply_ddl() -> bool:
    """`_DDL` 을 맞춘다. 이미 같은 DDL 이 적용돼 있으면 잠금 없이 True. 실패는 logger.error + False."""
    target = ddl_hash()
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                # site_settings 는 이 DDL 이 ALTER 하지 않지만, 혹시라도 줄을 서지 않게 상한을 건다.
                cur.execute(f"SET LOCAL lock_timeout = '{_DDL_LOCK_TIMEOUT}'")
                stored = _stored_ddl_hash(cur)
    except Exception as e:
        # 모르면 '다르다' 로 친다 — 아래 DDL 경로가 실패하면 거기서 False 가 난다.
        logger.warning(f"스키마 해시 확인 실패 — DDL 을 적용해 본다: {e}")
        stored = None
    if stored == target:
        # 문구 앞머리를 적용 때와 같게 둔다 — 배포 확인(CLAUDE.md §6)이 이 문장을 찾는다.
        logger.info("DB 스키마 초기화 완료 — 같은 DDL 이 이미 적용돼 있어 생략 (해시 %s)", target[:12])
        return True

    waits = list(_DDL_RETRY_WAITS)
    attempts = 0
    while True:
        attempts += 1
        try:
            ran = _apply_ddl_once(target)
        except Exception as e:
            reason = _RETRYABLE_PGCODES.get(getattr(e, "pgcode", None) or "")
            if reason is None:
                logger.error(f"스키마 초기화 오류: {e}")
                return False
            if not waits:
                logger.error(
                    f"스키마 적용 포기 — {attempts}번 시도 모두 {reason} (lock_timeout "
                    f"{_DDL_LOCK_TIMEOUT}). 긴 트랜잭션이 표를 쥐고 있다. 다음 기동·재연결 때 다시 "
                    f"시도한다: {e}"
                )
                return False
            wait = waits.pop(0)
            logger.warning(f"스키마 적용 {attempts}번째 시도 {reason} — {wait:.0f}초 뒤 다시: {e}")
            time.sleep(wait)
            continue
        if ran:
            logger.info("DB 스키마 초기화 완료 (해시 %s → %s)",
                        (stored or "없음")[:12], target[:12])
        else:
            logger.info("DB 스키마 초기화 완료 — 다른 인스턴스가 방금 적용했다 (해시 %s)", target[:12])
        return True


def init_schema() -> bool:
    """DDL 실행 (멱등) + 현금 기록 정리 (멱등). 기동할 때마다 돌아도 안전하다.

    **적용됐는지를 반환한다.** 예전에는 반환값이 없고 예외를 삼켜서, 불러도
    적용 여부를 알 수 없었다 — 실패해도 앱은 정상 기동하고 로그 한 줄만
    남는다. 그 상태에서 새 코드가 옛 스키마를 만나면 그 경로의 쓰기가
    통째로 죽는데(`no unique or exclusion constraint matching the ON CONFLICT
    specification`), 증상은 한참 뒤에 "저장이 안 된다" 로 나타난다. §1.3(c) 다.

    지금도 예외를 올리지는 않는다 — 기동을 막으면 DB 순단 한 번에 배포가
    멈춘다. 대신 호출자가 실패를 **볼 수 있게** 한다. 현금 정리는 DDL 과 다른
    트랜잭션이다 — 정리가 실패해도 스키마는 적용된 채로 남고 False 를 준다. 그동안
    남은 현금 행은 읽기(`portfolio_repo`)가 거르므로 화면·계산에 나오지 않는다.

    DDL 은 `apply_ddl` 로 돈다 — 같은 DDL 이 이미 적용돼 있으면 표 잠금 없이 건너뛰고, 적용할 때는
    잠금 대기에 상한(lock_timeout)과 재시도가 있다. 끝내 잠금을 못 얻으면 False 다.
    """
    if not is_available():
        logger.error("DB 미연결 — 스키마를 적용하지 못했다")
        return False
    # 이미 같은 DDL 이 적용돼 있으면 표 잠금을 하나도 잡지 않는다. 적용할 때는 잠금 대기에 상한이 있다
    # (위 `apply_ddl` 설명). 실패는 apply_ddl 이 이미 logger.error 로 남겼다.
    if not apply_ddl():
        return False
    # 중복 인덱스 정리도 스키마 적용 여부와 무관하다 — 잠금을 못 잡으면 다음 기동에 다시 한다.
    try:
        dropped = drop_redundant_indexes()
        if dropped:
            logger.warning("중복 인덱스를 지웠다: %s", ", ".join(dropped))
    except Exception as e:
        logger.warning(f"중복 인덱스 정리 실패 — 다음 기동에 다시 시도한다: {e}")
    # 카카오 계정 정리는 스키마 적용 여부와 무관하다 — 실패해도 반환값을 바꾸지 않고 다음 기동에 다시 돈다.
    try:
        kakao = purge_kakao_accounts()
        if kakao.get("users") or kakao.get("failed"):
            log = logger.error if kakao.get("failed") else logger.warning
            log("카카오 가입 계정 정리 (운영자 결정 2026-12-04 — 카카오 로그인 삭제): %s", kakao)
    except Exception as e:
        logger.error(f"카카오 가입 계정 정리 실패 — 다음 기동에 다시 시도한다: {e}")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                counts = purge_cash_records(cur)
        if any(counts.values()):
            logger.warning("현금 기록 정리 (운영자 결정 2026-12-03): %s", counts)
        return True
    except Exception as e:
        logger.error(f"현금 기록 정리 실패 — 남은 현금 행은 읽기에서 거른다: {e}")
        return False
