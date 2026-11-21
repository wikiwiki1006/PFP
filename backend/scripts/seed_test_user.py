"""
scripts/seed_test_user.py
─────────────────────────
로컬 개발용 고정 테스트 계정(dev@pfp.local)을 **인증 에뮬레이터**에 만들고,
미국·한국 포트폴리오를 채운다.

    ./seed-test-user.sh        # 보통은 이걸로 — 비밀번호를 Secret Manager 에서 받는다

    # 직접 부를 때. 둘 다 프로세스 환경으로만 넘기고 파일에 적지 않는다 (§7.8).
    FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:9099 TEST_USER_PASSWORD=... \\
        python -m backend.scripts.seed_test_user

왜 고정 계정을 쓰나
    Firebase 프로젝트는 로컬과 운영이 같고 DB 만 다르다. 로컬에서 아무 이메일로나
    가입하면 실서비스 계정과 같은 공간에 쌓이고, 운영에 이미 있는 이메일로는
    가입도 안 된다. 계정 하나를 미리 만들어 두고 로컬 테스트는 항상 그걸로 한다.

    이 주소는 routers/auth.py 의 _is_reserved 에 올라 있어 아무도 회원가입으로
    만들 수 없다. 운영에서 누가 같은 주소를 시도해도 정리 로직이 이 계정을
    지우지 않는다 — 지워지면 로컬 로그인이 조용히 망가진다.

이 스크립트가 거부하는 것 — 전부 **닫는** 쪽이다 (§1.3(c))
    · 운영 런타임(K_SERVICE/GAE_ENV). 로컬 전용 스크립트다.
    · 인증 에뮬레이터가 없는 실행. 계정은 에뮬레이터에만 있어야 한다. 공유
      Firebase 프로젝트에 만들면 그게 곧 운영 계정이다 — 예전 test@gmail.com 이
      그랬고, 그 비밀번호는 리포에 평문으로 있었다 (ISSUES S-1).
    · TEST_USER_PASSWORD 없음. 코드에 기본 비밀번호를 두지 않는다.
    · 운영 DB 로 보이는 접속. backend/.env 의 CONNECTION_STRING(Neon 실데이터,
      §7.4) 호스트나 PFP_PROD_DB_HOST 와 같으면 거부한다. CONNECTION_STRING 은
      호스트만 **파싱**하고 절대 접속하지 않는다.
    · 개발 DB 표식이 없는 원격 DB. site_settings 의 db_role 이 JSON 문자열
      "dev" 여야 한다 (backend/scripts/mark_dev_db.py 가 찍는다). 로컬
      (localhost/127.0.0.1/::1)만 표식 없이 통과한다.

여러 번 실행해도 안전하다. 인증 계정은 있으면 비밀번호만 맞추고, users 행은
upsert, 포트폴리오는 **이 계정의** 해당 시장 보유·거래만 지우고 다시 넣는다
(POST /api/portfolio/setup 의 replace=true 와 같은 경로·같은 함수).
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from dotenv import dotenv_values

from backend.db import get_conn, init_pool, is_available
from backend.db import users_repo
from backend.db.portfolio_repo import (
    add_trade, get_holdings, save_holding, user_write_lock, wipe_portfolio,
)
from backend.db.schema import init_schema
from backend.routers.auth import LOCAL_TEST_EMAIL
from backend.services.auth import init_firebase

logger = logging.getLogger(__name__)

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# 시드할 포트폴리오. 두 시장 모두 넣는다 — 한쪽만 있으면 시장 전환 뒤 화면이
# 비어서 "전환이 안 된 것" 과 구별되지 않는다.
#
# 섹터는 고정값이다. 등록 API 는 yfinance 로 섹터를 채우는데(백그라운드), 시드는
# 결정적이어야 하고 네트워크에 나가서도 안 된다 — yfinance 는 IP 단위로 막아
# 한 창이 걸리면 다섯 창이 같이 죽는다 (§7.7).
FIRST_DATE = "2026-01-05"
SEED_PORTFOLIOS: dict[str, dict[str, Any]] = {
    "US": {
        "cash": 10_000.0,
        "holdings": [
            # (티커, 수량, 매수단가, 섹터)
            ("AAPL", 10, 180.0, "Technology"),
            ("MSFT", 5,  400.0, "Technology"),
            ("NVDA", 8,  120.0, "Technology"),
            ("AMZN", 6,  180.0, "Consumer Discretionary"),
        ],
    },
    "KR": {
        "cash": 5_000_000.0,
        "holdings": [
            ("005930.KS", 20, 70_000.0,  "Technology"),              # 삼성전자
            ("000660.KS", 5,  180_000.0, "Technology"),              # SK하이닉스
            ("373220.KS", 3,  400_000.0, "Industrials"),             # LG에너지솔루션
            ("035420.KS", 10, 200_000.0, "Communication Services"),  # NAVER
        ],
    },
}


# ── 거부 판정 (접속 전에 끝난다) ─────────────────────────────────────────────

def _is_managed_runtime(env: Mapping[str, str]) -> bool:
    return bool(env.get("K_SERVICE") or env.get("GAE_ENV"))


def _host_of(dsn: str) -> Optional[str]:
    """접속 문자열에서 호스트만 꺼낸다. 접속하지 않는다.

    URL 형(postgresql://user:pass@host:port/db?...)과 키=값 형(host=... port=...)
    둘 다 받는다. 비밀번호에 '@' 가 들어 있어도 **마지막** '@' 뒤를 본다
    (backend.db._dsn_label 과 같은 방식). 소문자로 돌려주므로 비교는 그대로 한다.
    """
    s = (dsn or "").strip()
    if not s:
        return None
    if "://" in s:
        rest = s.split("://", 1)[1]
        hostport = re.sub(r"^.*@", "", rest).split("/", 1)[0].split("?", 1)[0]
        hostport = hostport.split(",", 1)[0]            # 다중 호스트면 첫 번째
        if hostport.startswith("["):                     # IPv6: [::1]:5432
            host = hostport[1:].split("]", 1)[0]
        else:
            host = hostport.rsplit(":", 1)[0] if ":" in hostport else hostport
        return host.strip().lower() or None
    m = re.search(r"(?:^|\s)host=([^\s]+)", s)
    return m.group(1).strip().lower() if m else None


def _configured_db_host(env: Mapping[str, str]) -> str:
    """backend.db._dsn() 과 같은 우선순위로 '지금 붙을 호스트' 를 알아낸다.

    backend.db 가 import 시점에 backend/.env 를 os.environ 에 올리므로, env 에
    os.environ 을 주면 파일의 DB_HOST/DATABASE_URL 도 여기서 보인다.
    """
    url = (env.get("DATABASE_URL") or "").strip()
    if url:
        return _host_of(url) or ""
    return (env.get("DB_HOST") or "localhost").strip().lower()


def _production_db_hosts(env: Mapping[str, str], env_file: Path = _ENV_FILE) -> set[str]:
    """운영으로 간주할 DB 호스트들. CONNECTION_STRING 은 **파싱만** 한다.

    backend/.env 의 CONNECTION_STRING 은 Neon 실데이터를 가리킨다 (§7.4). 코드가
    그 변수를 읽지 않는 것이 안전장치인데, 이 스크립트도 접속에는 쓰지 않는다 —
    '거기가 어디인지' 를 알아 거부하는 데만 쓴다.
    """
    hosts: set[str] = set()
    candidates = [env.get("CONNECTION_STRING") or ""]
    try:
        candidates.append((dotenv_values(env_file) or {}).get("CONNECTION_STRING") or "")
    except Exception as e:
        # 파일을 못 읽으면 운영 호스트를 모르는 채 진행하게 된다. 아래 db_role
        # 표식 검사가 남아 있어 열리지는 않지만, 그 사실은 남긴다.
        logger.warning(f"{env_file} 을 읽지 못해 CONNECTION_STRING 호스트를 모른다: {e}")
    for c in candidates:
        h = _host_of(c)
        if h:
            hosts.add(h)
    prod = (env.get("PFP_PROD_DB_HOST") or "").strip().lower()
    if prod:
        hosts.add(prod)
    return hosts


def _db_role_is_dev(value: Any) -> bool:
    """site_settings.db_role 값이 개발 표식("dev")인가.

    JSONB 는 psycopg2 가 이미 풀어서 준다 (→ 'dev'). 혹시 JSON 원문('"dev"')으로
    오는 드라이버·경로가 있어도 같은 뜻으로 읽는다. 그 밖의 값·None 은 전부
    '표식 없음' 이다 — 모르는 값을 통과시키지 않는다.
    """
    if value == "dev":
        return True
    if isinstance(value, str):
        try:
            return json.loads(value) == "dev"
        except ValueError:
            return False
    return False


def _refuse(msg: str) -> int:
    print(f"✗ {msg}", file=sys.stderr)
    return 1


# ── 포트폴리오 ────────────────────────────────────────────────────────────────

def _seed_portfolio(uid: str, market: str, spec: dict[str, Any]) -> dict:
    """POST /api/portfolio/setup (replace=true) 와 같은 순서로 기록한다.

    routers/portfolio.py setup_portfolio 가 부르는 함수들을 같은 순서로 부른다 —
    쓰기 락 → 비우기 → ① 시드 입금(매수금 + 현금) → ② 종목 매수 → ③ 현금 확정.
    raw SQL 로 넣지 않는 이유: 그 경로가 바뀌면(컬럼·잔고 규칙) 시드만 옛 모양으로
    남아 "시드 계정에서만 나는 버그" 가 된다.

    지우는 범위는 **이 계정의 이 시장**뿐이다 (wipe_portfolio 가 user_id·market
    으로 좁힌다). 다른 사용자·다른 시장은 건드리지 않는다.
    """
    cash = float(spec["cash"])
    rows = [{"ticker": t, "q": float(q), "price": float(p), "sector": s}
            for t, q, p, s in spec["holdings"]]
    invested = sum(r["q"] * r["price"] for r in rows)

    with user_write_lock(uid):
        wiped = wipe_portfolio(uid, market=market)

        # ① 시드 입금 — 매수금 전액 + 남은 현금. 이게 없으면 매수마다 잔고가 음수다.
        add_trade({"date": FIRST_DATE, "ticker": "CASH", "type": "DEPOSIT",
                   "q": round(invested + cash, 2), "price": 1.0,
                   "memo": "포트폴리오 등록"}, uid, market=market)
        save_holding("CASH", round(invested + cash, 2), 1.0, "Cash", uid, market=market)

        # ② 종목 매수
        for r in rows:
            add_trade({"date": FIRST_DATE, "ticker": r["ticker"], "type": "ADD",
                       "q": r["q"], "price": r["price"], "memo": "포트폴리오 등록"},
                      uid, market=market)
            save_holding(r["ticker"], r["q"], r["price"], r["sector"], uid, market=market)

        # ③ 현금은 입력값 그대로
        save_holding("CASH", round(cash, 2), 1.0, "Cash", uid, market=market)
    return wiped


def _fmt_holdings(holdings: dict) -> str:
    parts = []
    for t in sorted(holdings, key=lambda k: (k == "CASH", k)):
        h = holdings[t] or {}
        q = float(h.get("q", 0) or 0)
        if t == "CASH":
            parts.append(f"CASH {q:,.2f}")
        else:
            parts.append(f"{t} {q:g} @ {float(h.get('avg', 0) or 0):,.2f}")
    return ", ".join(parts) if parts else "(없음)"


# ── 본체 ──────────────────────────────────────────────────────────────────────

def main(env: Optional[Mapping[str, str]] = None) -> int:
    env = os.environ if env is None else env

    # (a) 로컬 전용 — 운영 런타임이면 아무것도 하지 않는다.
    if _is_managed_runtime(env):
        return _refuse("운영 환경(K_SERVICE/GAE_ENV)에서는 실행할 수 없습니다. "
                       "로컬 개발용 스크립트입니다.")

    emu = (env.get("FIREBASE_AUTH_EMULATOR_HOST") or "").strip()
    if not emu:
        return _refuse(
            "FIREBASE_AUTH_EMULATOR_HOST 가 없습니다. 이 계정은 로컬 인증 에뮬레이터에만 "
            "만듭니다 — 공유 Firebase 프로젝트에 만들면 그게 곧 운영 계정입니다.\n"
            "  ./auth-emulator.sh 로 에뮬레이터를 띄운 뒤 ./seed-test-user.sh 를 돌리세요 "
            "(변수는 프로세스 환경으로만, 파일에 적지 않습니다 — CLAUDE.md §7.8).")

    # (b) 비밀번호는 환경변수로만. 코드에 기본값을 두지 않는다.
    password = env.get("TEST_USER_PASSWORD") or ""
    if not password:
        return _refuse(
            "TEST_USER_PASSWORD 가 없습니다. 비밀번호는 리포에 두지 않습니다 — "
            "./seed-test-user.sh 가 Secret Manager(TEST_USER_PASSWORD)에서 받아 넘깁니다.")

    # (c-1) 접속하기 **전에** 설정상의 호스트부터 본다. 운영 호스트면 연결조차 안 한다.
    prod_hosts = _production_db_hosts(env)
    configured = _configured_db_host(env)
    if configured and configured in prod_hosts:
        return _refuse(
            f"DB 호스트({configured})가 운영 DB 와 같습니다. 테스트 계정·시드 포트폴리오를 "
            f"실데이터에 넣지 않습니다. backend/.env 의 DB_HOST/DATABASE_URL 을 창 전용 "
            f"DB 로 맞추세요 (CLAUDE.md §7.4).")

    if not is_available():
        init_pool()
    if not is_available():
        return _refuse("DB에 연결할 수 없습니다. 로컬 PostgreSQL 이 켜져 있는지, "
                       "backend/.env 의 DB_* 가 맞는지 확인하세요.")
    if not init_schema():
        # 스키마가 안 맞으면 아래 쓰기가 통째로 죽거나(§7.4) site_settings 조회
        # 자체가 실패한다. 반쯤 들어간 시드를 남기지 않는다.
        return _refuse("DB 스키마 적용에 실패했습니다 (로그 참고). 시드를 진행하지 않습니다.")

    # (c-2) 실제로 붙은 곳을 다시 확인한다 — 설정과 실제가 다를 수 있다.
    # inet_server_addr() 로 판단하지 않는다: 도커 포트매핑 때문에 컨테이너 내부 IP 가
    # 나와 로컬을 원격으로 오판한다. conn.info.host 를 본다 (§7.4).
    try:
        with get_conn() as conn:
            actual_host = (conn.info.host or "").strip().lower()
            dbname = conn.info.dbname
            with conn.cursor() as cur:
                cur.execute("SELECT value FROM site_settings WHERE key = 'db_role'")
                row = cur.fetchone()
    except Exception as e:
        logger.error(f"접속 대상 확인 실패: {e}", exc_info=True)
        return _refuse(f"붙은 DB 가 어디인지 확인하지 못했습니다 ({e}). 모르는 채로 쓰지 않습니다.")
    role = row[0] if row else None

    if actual_host in prod_hosts:
        return _refuse(f"실제 접속 호스트({actual_host})가 운영 DB 입니다. 중단합니다.")
    if actual_host not in _LOCAL_HOSTS and not _db_role_is_dev(role):
        return _refuse(
            f"원격 DB({actual_host}/{dbname})에 개발 표식이 없습니다 "
            f"(site_settings.db_role={role!r}, 기대값 \"dev\"). 개발용 DB 가 맞다면 "
            f"backend/scripts/mark_dev_db.py 로 표식을 찍은 뒤 다시 돌리세요.")

    # 에뮬레이터 모드에서는 firebase_admin 이 가짜 자격증명(EmulatorAdminCredentials)을
    # 스스로 쓰므로 서비스 계정 파일이 없어도 된다.
    if not init_firebase():
        return _refuse("Firebase Admin SDK 를 초기화할 수 없습니다.")
    from firebase_admin import auth as fb_auth

    # 0) DB 에 이미 이 계정이 있으면 **그 uid 를 그대로 쓴다.**
    #
    # 예전에는 인증 계정을 uid 없이 만들어(무작위 uid) 그 uid 로 DB 행을 upsert 했다.
    # 그런데 각 창 DB 는 개발 데이터 사본이라 이 주소의 행이 이미 있을 수 있고,
    # users.email 에 UNIQUE 인덱스(idx_users_email)가 걸려 있어 새 uid 의 행은
    # 들어가지 못한다 → "DB 행을 만들지 못했습니다" 로 끝났다. 에뮬레이터를
    # 재시작할 때마다 시드가 실패하는 셈이었다.
    # 기존 uid 를 쓰면 그 계정의 보유·거래가 그대로 이어진다 (로그인 세션의 uid 는
    # DB 행의 uid 다 — routers/auth.py login 의 _custom_token_for(account["uid"])).
    existing = users_repo.find_by_email(LOCAL_TEST_EMAIL)
    want_uid = existing["uid"] if existing else None

    # 1) 인증 계정 — 있으면 비밀번호만 맞춘다
    try:
        try:
            rec = fb_auth.get_user_by_email(LOCAL_TEST_EMAIL)
            fb_auth.update_user(rec.uid, password=password)
            created = False
            if want_uid and rec.uid != want_uid:
                # 로그인은 DB uid 로 세션을 만들므로 동작은 한다. 다만 두 저장소가
                # 다른 uid 를 들고 있다는 사실은 남긴다 — 나중에 헷갈리는 원인이 된다.
                print(f"! 인증 계정 uid({rec.uid})가 DB uid({want_uid})와 다릅니다. "
                      f"로그인은 DB uid 로 됩니다.", file=sys.stderr)
        except fb_auth.UserNotFoundError:
            kwargs: dict[str, Any] = dict(email=LOCAL_TEST_EMAIL, password=password,
                                          display_name="테스트", email_verified=True)
            if want_uid:
                kwargs["uid"] = want_uid
            rec = fb_auth.create_user(**kwargs)
            created = True
    except Exception as e:
        # 에뮬레이터가 안 떠 있거나 주소가 틀린 경우가 대부분이다. 트레이스백만
        # 남기면 원인을 못 찾으므로 어디에 붙으려 했는지 같이 적는다.
        logger.error(f"인증 에뮬레이터({emu}) 호출 실패: {e}", exc_info=True)
        return _refuse(f"인증 에뮬레이터({emu})에 계정을 만들지 못했습니다: {e}\n"
                       f"  ./auth-emulator.sh 가 떠 있는지 확인하세요.")

    # 2) users 행 — 이게 있어야 '가입한 계정' 으로 인정된다. uid 기준 upsert 라
    #    이미 있으면 같은 행을 갱신한다 (uid 가 다르면 UNIQUE(email) 에 걸린다).
    row_uid = want_uid or rec.uid
    users_repo.upsert_user(
        uid=row_uid, email=LOCAL_TEST_EMAIL, name="테스트",
        provider="password", email_verified=True, photo_url=None,
        username="devuser",
    )
    if not users_repo.get_user(row_uid):
        return _refuse("DB 행을 만들지 못했습니다.")

    # 3) 포트폴리오 — 두 시장 모두, 이 계정 것만 갈아 끼운다.
    for market, spec in SEED_PORTFOLIOS.items():
        wiped = _seed_portfolio(row_uid, market, spec)
        if wiped.get("holdings") or wiped.get("trades"):
            print(f"  {market}: 기존 보유 {wiped['holdings']}건·거래 {wiped['trades']}건을 "
                  f"지우고 다시 넣었습니다.")

    print(f"✓ 로컬 테스트 계정 {'생성' if created else '갱신'} 완료 (에뮬레이터 {emu})")
    print(f"  이메일 : {LOCAL_TEST_EMAIL}")
    print(f"  UID    : {row_uid}" + ("  (DB 기존 행 재사용)" if existing else ""))
    print(f"  DB     : {actual_host}/{dbname}"
          + ("" if actual_host in _LOCAL_HOSTS else "  (db_role=dev)"))
    for market in SEED_PORTFOLIOS:
        print(f"  {market:<3}    : {_fmt_holdings(get_holdings(row_uid, market=market))}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(name)s: %(message)s")
    raise SystemExit(main())
