"""
backend/db/__init__.py
──────────────────────
PostgreSQL 연결 풀 + 편의 실행 헬퍼.
DB 연결 실패 시 is_available() = False 로 앱이 파일 폴백 모드로 동작.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time as _time
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent.parent / ".env")

logger = logging.getLogger(__name__)

try:
    import psycopg2
    from psycopg2.pool import PoolError, ThreadedConnectionPool
    from psycopg2.extras import RealDictCursor
    _PSYCOPG2_OK = True
except ImportError:
    _PSYCOPG2_OK = False

    class PoolError(Exception):      # type: ignore[no-redef]
        """psycopg2 가 없을 때의 자리표시자 — 아래 except 절이 참조한다."""

_pool: Optional[Any] = None
# 재초기화를 한 번에 하나만 하게 한다. 여러 스레드가 동시에 실패하면 다 같이
# 여기로 들어오는데, 각자 풀을 만들면 풀마다 minconn 만큼 커넥션이 새로 열린다.
_reinit_lock = threading.Lock()


class DBBusy(RuntimeError):
    """지금은 처리할 수 없지만 **다시 시도하면 되는** 상태.

    고장이 아니라 혼잡이다. 그래서 500(우리가 망가졌다)이 아니라 503 으로
    번역돼야 한다 — 500 은 사용자에게 재시도해도 되는지를 알려주지 않는다.
    `main.py` 의 예외 핸들러가 이 계열을 503 + `str(exc)` 로 내려보낸다.
    """


class PoolExhausted(DBBusy):
    """풀에 남은 커넥션이 없다. **커넥션 장애가 아니라 백프레셔다.**

    둘을 구분하는 이유는 대응이 정반대이기 때문이다. 커넥션이 죽었으면 풀을
    새로 만드는 게 맞지만, 고갈은 새 풀을 만들어도 똑같이 만석이 된다 —
    동시 요청 수가 줄어야 풀린다. 그런데 재초기화는 `closeall()` 을 하므로
    **진행 중인 다른 요청들의 커넥션까지 끊는다.** 즉 부하 스파이크 하나가
    그 순간의 모든 트랜잭션을 죽이는 구조였다.

    advisory lock 이 세션 단위라 피해가 더 크다. `portfolio_repo.user_write_lock`
    이 쥐고 있던 락이 `closeall()` 로 함께 풀리는데, 재초기화를 유발한 요청
    하나만 에러를 받고 나머지는 **락이 사라진 줄도 모른 채 계속 진행한다.**
    (실측: 풀을 채운 뒤 pg_locks 를 관찰하니 advisory lock 이 1 → 0 이 됐다.)
    """


class WriteLockUnavailable(DBBusy):
    """사용자별 쓰기 락을 잡지 못했다.

    예전에는 못 잡아도 그냥 진행했다(가용성 우선). 그런데 락 획득이 실패하는
    주된 원인이 풀 고갈이고, **풀이 고갈됐다는 건 동시 요청이 몰렸다는 뜻이라
    바로 그때가 경쟁이 실제로 터지는 순간이다.** 가장 위험한 지점에서만
    보호가 사라지는 셈이었다.

    유실은 되돌릴 수 없고 사용자가 알지도 못한다. 503 은 다시 누르면 된다.
    """


class DBUnavailable(DBBusy):
    """DB 에 연결할 수 없다 (풀이 없거나 재연결에 실패했다).

    예전에는 `RuntimeError("DB 풀 미초기화")` 였고 500 으로 나갔다. 일시 장애는
    다시 시도하면 되는 상태이므로 503 이다 (`main.py` 핸들러).
    """


# ── 자동 재연결 ───────────────────────────────────────────────────────────────
#
# 풀을 한 번 잃으면(기동 때 연결 실패, 재초기화 실패) `_pool` 이 None 으로
# 굳고, 그 뒤로는 DB 가 돌아와도 프로세스를 재시작할 때까지 "DB 미연결" 이었다
# (2026-11-22 23:20–23:49 Neon 장애 뒤 실측, ISSUES Q-40). 이제 요청이 올 때
# 일정 간격으로 다시 붙어 본다.
#
# 앱 기동(main.on_startup)이 켤 때만 동작한다. pytest 의 대부분은 DB 없이
# `is_available() == False` 에 기대고, 소켓 가드는 libpq 를 못 막아서
# (CLAUDE.md §4) 여기서 몰래 붙으면 느려지거나 실DB 에 닿는다.
_auto_reconnect = False
_on_reconnect: Optional[Any] = None
_last_reconnect_try = 0.0
_RECONNECT_EVERY = float(os.getenv("DB_RECONNECT_EVERY", "15"))
# 죽은 호스트에 붙느라 요청이 수십 초 멈추지 않게 한다 (장애 중 /api/health 가
# 60초 넘게 응답하지 않았다). TCP keepalive 는 이미 열린 커넥션이 죽은 것을
# 약 1분 안에 알아채게 한다.
_CONNECT_KW = {
    "connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "5")),
    "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3,
}


def enable_auto_reconnect(on_reconnect=None) -> None:
    """앱 기동 때 한 번 부른다. `on_reconnect` 는 풀을 새로 얻었을 때 부를 함수
    (기동 때 못 한 스키마 적용 등 — 이미 했으면 그 함수가 알아서 건너뛴다).
    예외는 로그만 남긴다."""
    global _auto_reconnect, _on_reconnect
    _auto_reconnect = True
    _on_reconnect = on_reconnect


def _maybe_reconnect() -> bool:
    """풀이 있으면 True. 없으면 간격을 지켜 **한 스레드만** 다시 만들어 본다.

    다른 스레드가 이미 연결을 시도 중이면 기다리지 않고 False 를 돌려준다.
    기다리게 하면 장애 중 모든 요청이 connect_timeout 만큼 줄을 서고, 앞사람이
    실패하면 다음 사람이 또 시도해 스레드풀이 마른다 — 이 기능이 고치려던 '장애 중
    서버 정지' 를 다시 만든다. 시도 시각은 연결을 시도하기 전에 찍는다.
    """
    global _last_reconnect_try
    if _pool is not None:
        return True
    if not _auto_reconnect or not _PSYCOPG2_OK:
        return False
    import time
    now = time.time()
    if now - _last_reconnect_try < _RECONNECT_EVERY:
        return False
    if not _reinit_lock.acquire(blocking=False):
        return False
    try:
        if _pool is not None:
            return True
        _last_reconnect_try = now
        if not init_pool():
            return False
    finally:
        _reinit_lock.release()
    logger.warning("DB 연결 복구 — 풀을 다시 만들었다.")
    if _on_reconnect is not None:
        try:
            _on_reconnect()
        except Exception as e:
            logger.error(f"DB 재연결 후속 작업 실패: {e}")
    return True


def _dsn() -> str:
    """psycopg2 연결 문자열.

    DATABASE_URL 이 있으면 그것을 우선한다 — Neon·Cloud Run 등 관리형 환경은
    호스트/포트를 나눠 주지 않고 하나의 URL 로 제공한다.
    없으면 기존 DB_HOST/DB_PORT... 조합으로 폴백해 로컬 개발을 그대로 지원한다.
    """
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        # psycopg2 는 channel_binding 파라미터를 인식하지 못해 연결이 실패한다.
        # Neon 이 붙여 주는 값이므로 제거한다 (sslmode=require 로 암호화는 유지).
        url = re.sub(r"[?&]channel_binding=[^&]*", "", url)
        if "sslmode=" not in url:
            url += ("&" if "?" in url else "?") + "sslmode=require"
        return url

    host = os.getenv("DB_HOST", "localhost")
    # 원격 연결 시 SSL 필수, 로컬 localhost 연결 시 불필요
    is_remote = host != "localhost" and host != "127.0.0.1"
    ssl_part  = "sslmode=require " if is_remote else ""
    return (
        f"host={host} "
        f"port={os.getenv('DB_PORT', '5432')} "
        f"dbname={os.getenv('DB_NAME', 'postgres')} "
        f"user={os.getenv('DB_USER', 'postgres')} "
        f"password={os.getenv('DB_PASSWORD', '')} "
        f"{ssl_part}"
        # connect_timeout·keepalive 는 _CONNECT_KW 한 곳에서만 정한다 (풀을 만들 때
        # kwargs 가 DSN 값을 덮으므로 여기 적은 값은 효과가 없었다).
    ).strip()


def _dsn_label() -> str:
    """로그에 찍을 접속 대상. 비밀번호는 뺀다.

    예전에는 DATABASE_URL 로 접속해도 로그에 DB_HOST 값을 찍었다. 그래서
    운영 DB 에 붙여 놓고도 'localhost' 로 보여, 어디에 연결됐는지 확인할 방법이
    없었다. 실제로 쓰는 DSN 을 그대로 보여준다.
    """
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        host = re.sub(r"^.*@", "", url).split("/")[0].split("?")[0]
        return f"DATABASE_URL → {host}"
    return f"{os.getenv('DB_HOST', 'localhost')}:{os.getenv('DB_PORT', '5432')}/{os.getenv('DB_NAME', 'postgres')}"


def _pool_keep_idle(minconn: int, maxconn: int) -> int:
    """반납된 커넥션을 닫지 않고 남겨 둘 수. `DB_POOL_KEEP_IDLE`(기본 8), [minconn, maxconn] 로 자른다."""
    raw = os.getenv("DB_POOL_KEEP_IDLE", "").strip()
    try:
        keep = int(raw) if raw else _DEFAULT_KEEP_IDLE
    except ValueError:
        logger.warning("DB_POOL_KEEP_IDLE=%r 는 정수가 아니다 — 기본 %d 을 쓴다", raw, _DEFAULT_KEEP_IDLE)
        keep = _DEFAULT_KEEP_IDLE
    return max(int(minconn), min(int(maxconn), keep))


# 반납된 커넥션을 몇 개까지 열어 둘까 (2026-11-30).
#
# psycopg2 의 풀은 `minconn` 을 두 가지로 쓴다 — 기동 때 미리 여는 수, 그리고 **반납 때 열어 두는
# 상한**(`_putconn`: 유휴가 minconn 이상이면 돌려받은 커넥션을 닫는다). minconn=2 였으므로 동시에
# 3개 이상을 쓰는 순간마다 그 넘는 만큼을 닫고, 다음 요청이 Neon pooler 에 TLS 연결을 새로 맺었다
# (리뷰 2026-11-27 실측: 뉴스 한 번 새 연결 65개 · DB 적중만으로 5.1초 → minconn 16 에서 8개 · 0.9초).
#
# 8 의 근거: 요청 하나가 동시에 여는 폭이 가장 넓은 곳이 8 이다 (portfolio_optimizer 의 종목별 조회
# max_workers=8, 실적 펼침 8 — 뉴스 12 폭은 이제 묶음 문장이라 커넥션을 키마다 열지 않는다).
# Cloud Run 은 cpu=2 라 파이썬 스레드가 실제로 동시에 DB 를 기다리는 수는 그 정도에서 막힌다.
# 상한(maxconn 80)은 그대로다 — 열어 두는 수만 바꾼다. 유휴 커넥션은 Neon pooler(PgBouncer 트랜잭션
# 모드) 쪽 클라이언트 연결이라 서버 연결을 붙잡지 않는다. 인스턴스 5 × 8 = 40 은 pooler 한도에 비해 작다.
# 이 수는 **워커마다**다 — 요청 하나의 펼침 폭은 그 요청을 받은 프로세스 안의 일이라 워커 수로 나누지
# 않는다. 워커 2개(WEB_CONCURRENCY=2)면 5 × 2 × 8 = 80 (pooler 클라이언트 연결 한도 10000 에 비해 작다).
# 기동 때는 여전히 minconn(2)만 연다 — 나머지는 쓰일 때 열리고, 반납 뒤에 남는다 (기동 지연 없음).
# 바꾸려면 Secret/환경변수 `DB_POOL_KEEP_IDLE`. 오래 쉰 유휴 커넥션이 죽어 있으면 get_conn 이 그것만
# 버리고 다음 것을 쓴다 (아래 '죽은 유휴 커넥션').
_DEFAULT_KEEP_IDLE = 8

# 프로세스(워커)당 커넥션 상한의 기본값. 워커가 여럿이어도 나누지 않는다 (`default_pool_max`).
_DEFAULT_POOL_MAX = 80

# 잘못된 WEB_CONCURRENCY 경고는 값마다 한 번만 — web_workers 는 기동·정비 여러 곳에서 불린다.
_warned_bad_workers: set = set()


def web_workers(env: "Optional[Any]" = None) -> int:
    """이 컨테이너의 uvicorn 워커(프로세스) 수 — `WEB_CONCURRENCY` (Dockerfile 이 정하고 uvicorn 도
    같은 변수로 `--workers` 를 정한다). 없거나 잘못된 값이면 1.

    워커가 여럿일 때만 하는 일(기동 정비를 컨테이너에서 한 번, 프로세스 안 스케줄러 끄기, FMP 속도 조절
    나누기)이 이 값을 본다 (2026-12-08). `services/fmp._workers` 가 같은 규칙을 따로 갖고 있다
    (fmp 가 db 를 import 하지 않게 — 테스트가 둘을 대조한다).
    """
    raw = ((env if env is not None else os.environ).get("WEB_CONCURRENCY") or "").strip()
    if not raw:
        return 1
    try:
        n = int(raw)
    except ValueError:
        if raw not in _warned_bad_workers:
            _warned_bad_workers.add(raw)
            logger.warning("WEB_CONCURRENCY=%r 는 정수가 아니다 — 워커 1개로 본다", raw)
        return 1
    return max(1, n)


def default_pool_max(env: "Optional[Any]" = None) -> int:
    """이 프로세스의 커넥션 상한 — `DB_POOL_MAX`(기본 80), 하한 4. **워커 수로 나누지 않는다.**

    풀은 프로세스마다 따로 생기므로 워커 2개면 인스턴스 합계가 160 이 된다. 그래도 나누지 않는 이유
    (리뷰 2026-12-08): 커넥션을 쓰는 쪽도 전부 프로세스마다 따로다 — 동기 엔드포인트의 스레드풀
    (anyio 기본 40), 요청 안에서 펼치는 풀(ticker 상세 16+8, shared_cache·market_data·splits 8~12폭),
    잡 스레드. 그리고 요청은 커널 accept 로 나뉘어 고르게 가지 않아 한 워커에 거의 다 몰릴 수 있다.
    40 으로 나누면 여유가 80/40 에서 40/40 으로 줄어 PoolExhausted(503)가 가까워진다. 반면 나눠서
    얻는 것은 없다 — Neon pooler(PgBouncer 트랜잭션 모드) 클라이언트 연결 한도는 10000 이고 서버 연결은
    pooler 의 풀 크기가 묶는다 (인스턴스 5 × 워커 2 × 80 = 800 — 아래 docstring 의 Neon 900 보다도 작다).
    줄이려면 `pg_stat_activity` 로 워커당 동시 커넥션을 먼저 잰다 (init_pool docstring).
    """
    e = env if env is not None else os.environ
    raw = (e.get("DB_POOL_MAX") or "").strip()
    try:
        n = int(raw) if raw else _DEFAULT_POOL_MAX
    except ValueError:
        logger.warning("DB_POOL_MAX=%r 는 정수가 아니다 — 기본 %d 을 쓴다", raw, _DEFAULT_POOL_MAX)
        n = _DEFAULT_POOL_MAX
    return max(4, n)


def init_pool(minconn: int = 2, maxconn: Optional[int] = None) -> bool:
    """연결 풀 초기화. 성공 시 True, 실패 시 False(파일 폴백).

    minconn 은 기동 때 여는 수다. 반납 뒤 열어 두는 수는 `_pool_keep_idle` (위 주석).

    maxconn 기본값은 Cloud Run 의 인스턴스당 동시 요청 수(40)의 **두 배**다.
    이보다 작으면 요청은 스레드풀에 올라갔는데 커넥션이 없어 대기하게 되고,
    동시 접속이 늘수록 그 대기가 그대로 응답 지연이 된다.
    DB(Neon) 는 900 연결까지 받으므로 5 인스턴스 × 80 = 400 은 여유가 있다.

    **두 배를 정한 근거는 이제 없다 (2026-11-23).** 예전에는 쓰기 요청이
    커넥션을 두 개 쥐었다 — `portfolio_repo.user_write_lock` 이 advisory lock 용
    하나를 블록 끝까지 쥐고, 그 안의 쿼리가 `get_conn()` 으로 또 하나를 꺼냈다
    (실측: 요청 1건 = 커넥션 2개). 지금은 락 커넥션이 그 요청의 **트랜잭션
    자체**다 (아래 "요청 단위 트랜잭션"): 블록 안의 `get_conn()` 은 같은 커넥션을
    세이브포인트로 돌려준다. 그래서 쓰기도 1요청 = 1커넥션이다.

    값(80)은 아직 되돌리지 않았다. 요청 밖에서 커넥션을 쓰는 것(잡 스레드·섹터
    조회 스레드·수집기)이 얼마나 되는지 잰 적이 없어서, 줄였을 때 고갈이 나는지
    모른다. 줄이려면 `pg_stat_activity` 로 인스턴스당 동시 커넥션을 먼저 잰다 —
    그 전까지 80 은 "근거 있는 값" 이 아니라 "여유" 다.

    **80 은 워커(프로세스)당이다 (2026-12-08).** 워커가 여럿이면(`WEB_CONCURRENCY`) 풀도 워커마다
    하나라 인스턴스 합계는 워커 수만큼 커진다 — 나누지 않는 이유는 `default_pool_max`.
    """
    global _pool
    if maxconn is None:
        maxconn = default_pool_max()
    if not _PSYCOPG2_OK:
        logger.warning("psycopg2 미설치 → 파일 폴백 모드")
        return False
    try:
        pool = ThreadedConnectionPool(minconn, maxconn, dsn=_dsn(), **_CONNECT_KW)
        # 생성자는 minconn 개를 연 뒤로 minconn 을 '반납 때 남겨 둘 상한' 으로만 쓴다.
        keep = _pool_keep_idle(minconn, maxconn)
        pool.minconn = keep
        _pool = pool
        logger.info(
            f"PostgreSQL 연결 풀 초기화 완료 ({_dsn_label()}, 최대 {maxconn} 커넥션, "
            f"유휴 {keep}개까지 유지)"
        )
        return True
    except Exception as e:
        logger.warning(f"PostgreSQL 연결 실패 → 파일 폴백 모드: {e}")
        _pool = None
        return False


def require_uid(user_id: "str | None") -> str:
    """개인 데이터 조회·기록에 쓸 사용자 ID. 없으면 **거절한다.**

    §1.2 는 `"default"` 같은 상수 사용자 ID 를 금지한다. 그런데 리포 저장소
    함수 12개가 `user_id: str = "default"` 를 기본 인자로 갖고 있었다. 지금은
    인자를 빠뜨리는 호출자가 없지만(AST 로 backend/ 전체 확인), 그 기본값이
    있는 한 다음에 누가 빠뜨리면 **조용히 공용 버킷을 읽고 쓴다** — 예외도
    로그도 없이 남의 보유 종목이 화면에 뜬다.

    기본값을 그냥 없애면 `sector`·`ttl_hours` 처럼 앞에 기본값 인자가 있는
    세 함수에서 문법 오류가 난다. 그래서 자리와 호출 규약은 그대로 두고
    **값을 안 주면 실패**하게 만든다. 잠복을 즉시 드러나는 실패로 바꾼다.

    `pfp_main` 의 holdings 에 `user_id='default'` 행이 4개 남아 있다 —
    인증 도입 전 데이터다. 이 함수는 그 값을 새로 만들지 않는다.
    """
    uid = (user_id or "").strip()
    if not uid:
        raise ValueError(
            "user_id 가 필요합니다. 개인 데이터는 토큰에서 얻은 uid 로만 조회합니다 "
            "(CLAUDE.md §1.2). 호출부에서 uid 를 넘기세요."
        )
    if uid == "default":
        raise ValueError(
            "user_id='default' 는 쓰지 않습니다 — 모든 사용자가 같은 버킷을 "
            "공유하게 됩니다 (CLAUDE.md §1.2)."
        )
    return uid


def is_available() -> bool:
    """DB 풀이 활성 상태인지 확인. 풀을 잃었으면 간격을 두고 다시 붙어 본다
    (앱 기동이 `enable_auto_reconnect` 를 켠 경우).

    이 스레드가 이미 트랜잭션 커넥션을 쥐고 있으면(아래 "요청 단위 트랜잭션")
    그걸로 충분하다 — 블록 도중 다른 스레드가 풀을 갈아끼워도 이 요청의 쿼리는
    쥐고 있는 커넥션으로 간다."""
    return _pool is not None or ambient_connection() is not None or _maybe_reconnect()


# ── 요청 단위 트랜잭션 (ambient) ──────────────────────────────────────────────
#
# 포트폴리오 쓰기는 "거래 기록 → 원장 재생 → 검증 → 보유 갱신" 이 **한
# 트랜잭션**이어야 한다 (ISSUES P-9, 운영자 결정 2026-11-23 원장 단일화).
# 예전에는 repo 함수마다 `get_conn()` 으로 커넥션을 따로 꺼내 각자 커밋했다.
# 그래서 등록 도중 끊기면 시드 입금만 남은 반쪽 포트폴리오가 남았고, 등록 중에
# 다른 요청이 그 반쪽을 읽었다 (P-9 재현: 현금 = 입금 전액, 거래는 SPY 하나).
#
# repo 함수의 시그니처를 전부 바꾸지 않고 묶는 방법이 이것이다: 트랜잭션을 연
# 쪽이 커넥션을 **스레드 로컬**에 등록하고, 그 스레드의 `get_conn()` 은 새
# 커넥션 대신 그 커넥션을 **세이브포인트**로 감싸 돌려준다.
#   · 블록이 성공하면 RELEASE, 예외면 ROLLBACK TO — 그리고 예외는 그대로 올린다.
#     repo 함수가 예외를 잡아 False 를 돌려주는 경우(`update_holding_sector`)에도
#     바깥 트랜잭션은 계속 쓸 수 있는 상태로 남는다.
#   · 바깥 트랜잭션의 COMMIT/ROLLBACK 은 **연 쪽만** 한다. repo 코드가 직접
#     `conn.commit()` 을 불러도(settings_repo 등) 바깥을 커밋하지 않도록 프록시가
#     그 호출을 세이브포인트 단위로 바꾼다.
# 스레드 로컬이라 백그라운드 스레드(섹터 조회)는 합류하지 않는다 — 그쪽은 자기
# 커넥션으로 커밋된 행만 본다. 그래서 새 행을 고치는 백그라운드 작업은 바깥
# 트랜잭션이 **커밋된 뒤에** 시작해야 한다 (routers/portfolio.py 참고).
_ambient = threading.local()


def ambient_connection():
    """이 스레드가 지금 쥐고 있는 트랜잭션 커넥션. 없으면 None."""
    return getattr(_ambient, "conn", None)


def _enter_ambient(conn) -> None:
    """트랜잭션 커넥션을 이 스레드에 등록한다. 이미 있으면 거부 — 두 트랜잭션이
    한 스레드에서 엇갈리면 어느 쪽이 무엇을 커밋하는지 알 수 없다."""
    if getattr(_ambient, "conn", None) is not None:
        raise RuntimeError("이 스레드에는 이미 열린 트랜잭션이 있다")
    _ambient.conn = conn
    _ambient.depth = 0


def _exit_ambient() -> None:
    _ambient.conn = None
    _ambient.depth = 0


class _JoinedConn:
    """바깥 트랜잭션에 합류한 커넥션의 대리자.

    `commit()` 은 바깥을 커밋하지 않는다 — 이 블록의 세이브포인트를 확정하고
    새로 연다(이후 `rollback()` 은 그 지점까지만 되돌린다). `rollback()` 은 이
    블록의 세이브포인트로 되돌린다. 나머지 속성은 실제 커넥션으로 넘긴다.
    """

    def __init__(self, conn, savepoint: str):
        self._conn = conn
        self._sp = savepoint

    def commit(self) -> None:
        with self._conn.cursor() as cur:
            cur.execute(f"RELEASE SAVEPOINT {self._sp}")
            cur.execute(f"SAVEPOINT {self._sp}")

    def rollback(self) -> None:
        with self._conn.cursor() as cur:
            cur.execute(f"ROLLBACK TO SAVEPOINT {self._sp}")

    def __getattr__(self, name):
        return getattr(self._conn, name)


@contextmanager
def _joined(conn):
    """바깥 트랜잭션 안의 한 블록. 세이브포인트로 감싼다."""
    depth = getattr(_ambient, "depth", 0) + 1
    _ambient.depth = depth
    sp = f"pfp_sp_{depth}"
    try:
        with conn.cursor() as cur:
            cur.execute(f"SAVEPOINT {sp}")
        try:
            yield _JoinedConn(conn, sp)
        except BaseException:
            try:
                with conn.cursor() as cur:
                    cur.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    cur.execute(f"RELEASE SAVEPOINT {sp}")
            except Exception as e:
                # 되돌리기도 실패했으면 커넥션이 상한 것이다. 바깥 트랜잭션은 어차피
                # 커밋에 실패해 전체가 롤백된다 — 원래 예외를 덮지 않고 남긴다.
                logger.warning(f"세이브포인트 {sp} 되돌리기 실패: {e}")
            raise
        else:
            with conn.cursor() as cur:
                cur.execute(f"RELEASE SAVEPOINT {sp}")
    finally:
        _ambient.depth = depth - 1


@contextmanager
def transaction():
    """블록 전체를 한 트랜잭션으로 묶는다. 성공하면 COMMIT, 예외면 ROLLBACK.

    블록 안에서 부르는 repo 함수의 `get_conn()` 은 전부 이 커넥션으로 간다.
    이미 이 스레드에 트랜잭션이 있으면(예: `user_write_lock` 안) 새로 열지 않고
    세이브포인트로 합류한다 — 커밋은 바깥이 한다.
    """
    if ambient_connection() is not None:
        with get_conn() as conn:
            yield conn
        return
    with get_conn() as conn:          # 커밋·롤백·반납은 get_conn 이 한다
        _enter_ambient(conn)
        try:
            yield conn
        finally:
            _exit_ambient()


# ── 개발 DB 표식 ───────────────────────────────────────────────────────────────
#
# 개발용 DB(Neon 개발 브랜치·로컬 도커)는 site_settings 에 `db_role = "dev"`
# 행을 갖는다. 운영에는 그 행이 없다. Neon 브랜치는 운영과 호스트 모양도
# DB 이름도 같아서 연결 정보만으로는 구별이 안 되므로, 테스트·시드 스크립트는
# 원격 호스트에 붙었을 때 이 행이 'dev' 일 때만 진행한다. 행이 없으면 '모름'
# 이고 모름은 거절이다 (§1.3(c)). 호스트 이름을 코드에 박지 않는 이유이기도
# 하다 — 브랜치를 새로 파도 코드를 고칠 필요가 없다.
# 행을 쓰는 쪽은 backend/scripts/mark_dev_db.py 다 (운영 호스트면 거부한다).
DB_ROLE_KEY = "db_role"


def db_role(conn) -> Optional[str]:
    """`site_settings.db_role` 의 값. 행이나 테이블이 없으면 None.

    psycopg2 는 jsonb 를 파이썬 값으로 풀어 주므로 보통 str 이 온다. 풀지 않은
    JSON 원문('"dev"')이 와도 같은 답을 내도록 한 번 더 디코드한다. 문자열이
    아닌 값은 'dev' 가 아니라는 사실이 메시지에 보이도록 JSON 원문으로 돌려준다.
    조회 자체가 실패하면 예외를 그대로 올린다 — None 은 '없음' 이지 '실패' 가
    아니다.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.site_settings') IS NOT NULL")
        if not cur.fetchone()[0]:
            return None
        cur.execute("SELECT value FROM site_settings WHERE key = %s", (DB_ROLE_KEY,))
        row = cur.fetchone()
    if row is None:
        return None
    from backend.db.jsonb import decode_jsonb
    value = decode_jsonb(row[0])
    return value if isinstance(value, str) else json.dumps(value)


def set_db_role(conn, role: str, updated_by: str) -> bool:
    """`db_role` 행을 upsert 한다. 값이 바뀌었으면 True, 이미 같았으면 False.

    멱등이다. **가드가 아니라 표식을 쓰는 손이다** — 운영이 아님을 확인하는
    것은 호출자 몫이다 (mark_dev_db.py 가 운영 호스트와 대조한다).
    """
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO site_settings(key, value, updated_by) VALUES (%s, %s::jsonb, %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
            "updated_at = NOW(), updated_by = EXCLUDED.updated_by "
            "WHERE site_settings.value IS DISTINCT FROM EXCLUDED.value",
            (DB_ROLE_KEY, json.dumps(role), updated_by),
        )
        return cur.rowcount == 1


def _try_reinit_pool() -> bool:
    """풀이 죽었을 때 재초기화 시도. 성공 시 True.

    **커넥션이 실제로 죽었을 때만 부른다.** 고갈에는 부르지 않는다 —
    PoolExhausted 의 설명 참고.

    ## 옛 풀을 닫지 않는다

    예전에는 `closeall()` 을 했다. 그건 지금 나가 있는 커넥션까지 전부 끊는다.
    advisory lock 은 세션 단위라 락을 쥔 요청의 락이 함께 풀리는데, 재초기화를
    유발한 요청 하나만 예외를 받고 나머지는 **락이 사라진 줄도 모른 채 임계구역을
    계속 실행한다.** 복구 동작이 아직 멀쩡한 요청의 상호배제를 깨뜨린 셈이다.

    지금은 새 풀만 만들고 옛 풀은 참조를 놓는다. 남는 비용을 재봤다
    (`pg_stat_activity` 로 서버 쪽을 직접 셈):

    - 옛 풀의 **유휴** 커넥션 — 참조가 끊기는 즉시 refcount 로 닫힌다.
    - 옛 풀에서 **나가 있던** 커넥션 — 살아남는다. 그런데 이건 누수가 아니다.
      진행 중인 요청의 것이고, `closeall()` 을 하던 때에도 같은 수가 존재했다.
      차이는 "요청이 끝나면 반납" 이냐 "지금 강제로 끊음" 이냐뿐이다.

    즉 옛 동작은 아무도 요구하지 않은 커넥션 수 보장을 위해 상호배제를 팔고
    있었다. 상한도 문제되지 않는다 — 재초기화가 **성공**했다는 건 DB 는 멀쩡한데
    풀의 커넥션이 상했다는 뜻이고, 그 커넥션들은 이미 서버 쪽에서 죽어 있어
    연결 수에 잡히지 않는다. DB 자체가 안 되면 아래 `init_pool()` 이 실패해
    새 풀조차 안 생긴다.

    반납 대상이 어긋나지 않아야 성립한다 — `get_conn` 과 `user_write_lock` 은
    시작 시점의 풀을 고정해 두고 거기로 되돌린다. 전역을 다시 읽으면 새 풀에
    옛 커넥션을 넣어 실패하고, 그 커넥션이 옛 풀에 영영 남아 **그때는 진짜
    누수가 된다.**
    """
    global _pool
    old = _pool
    with _reinit_lock:
        # 기다리는 사이 다른 스레드가 이미 갈아끼웠으면 또 만들지 않는다.
        # 풀마다 minconn 만큼 커넥션을 새로 열기 때문에 중복은 그대로 비용이다.
        if _pool is not old:
            return _pool is not None

        in_use = 0
        try:
            in_use = len(old._used) if old is not None else 0   # type: ignore[union-attr]
        except Exception:
            pass
        logger.warning(
            f"DB 연결 풀 재초기화 시도 중... 옛 풀은 닫지 않는다 "
            f"(나가 있는 커넥션 {in_use}개는 각 요청이 끝나면 반납된다)."
        )
        # 이것도 '재연결 시도' 다 — 시각을 찍어 두지 않으면 실패 직후 다른 요청들이
        # _maybe_reconnect 로 곧바로 또 붙어 본다 (장애 중 연결 시도가 겹친다).
        global _last_reconnect_try
        import time
        _last_reconnect_try = time.time()
        try:
            _pool = None
            return init_pool()
        except Exception as e:
            logger.error(f"DB 풀 재초기화 실패: {e}")
            return False


def _is_exhaustion(e: BaseException) -> bool:
    """이 예외가 '풀에 남은 게 없다'인가, 아니면 커넥션 장애인가.

    메시지 문자열로 가르지 않는다. `PoolError` 는 고갈 말고 "pool is closed"
    에도 쓰이는데, 그쪽은 진짜로 재초기화가 필요한 상태다. 풀 객체의 `closed`
    를 직접 보는 편이 문구 변경에 흔들리지 않는다.
    """
    if not isinstance(e, PoolError):
        return False
    try:
        return not _pool.closed      # type: ignore[union-attr]
    except Exception:
        return False


def _idle_count(pool) -> int:
    """풀에 지금 남아 있는 유휴 커넥션 수 (psycopg2 풀의 `_pool` 목록). 모르면 0."""
    try:
        return len(pool._pool)
    except Exception:
        return 0


# 방금 쓰고 돌려받은 커넥션은 ping 을 건너뛴다 (2026-12-04).
#
# ping(`SELECT 1`)은 트랜잭션 안에서 나간다 — get_conn() 한 번이 BEGIN → SELECT 1 → 본 문장 → COMMIT,
# 왕복 넷이었다(로컬→Neon 왕복 약 70ms, 운영 Cloud Run→Neon 약 5ms). 몇 초 전에 문장을 끝까지 치르고
# 정상 반납된 커넥션은 살아 있다고 보고 셋으로 줄인다. ping 이 지키려던 것은 '오래 쉬는 동안 pooler·
# 네트워크가 끊은 유휴 커넥션' 이다 (위 '죽은 유휴 커넥션' · TCP keepalive 30초) — 그건 이 창보다
# 훨씬 오래 쉰 커넥션에서 생기고, 그런 커넥션은 지금처럼 ping 을 거친다.
#   · 표시는 get_conn 이 **정상 반납**할 때만 단다 (커밋 성공). 예외로 끝난 커넥션·user_write_lock
#     이 직접 돌려준 커넥션은 표시가 없어 다음 꺼내기에서 ping 한다.
#   · 표시는 한 번 쓰면 지운다 — 꺼낸 뒤에는 다시 반납될 때까지 없다.
#   · 약한 참조로 든다 — 닫혀 사라진 커넥션의 표시가 같은 주소의 새 객체에 붙지 않게.
# 그 몇 초 안에 커넥션이 끊긴 드문 경우에는 그 요청의 첫 문장이 연결 오류로 실패한다 (ping 을 거쳤다면
# 새 커넥션으로 바꿔 줬다). 끄려면 `DB_PING_SKIP_SEC=0`.
def _ping_skip_sec() -> float:
    try:
        return max(0.0, float(os.getenv("DB_PING_SKIP_SEC", "5")))
    except ValueError:
        return 5.0


_returned_ok: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_returned_lock = threading.Lock()


def _mark_returned_ok(conn) -> None:
    try:
        with _returned_lock:
            _returned_ok[conn] = _time.monotonic()
    except TypeError:
        pass      # 약한 참조를 못 다는 객체(테스트 대역 등) — 표시 없이 다음에 ping 한다


def _recently_returned(conn) -> bool:
    """방금 정상 반납된 커넥션인가. 표시는 읽으면서 지운다."""
    try:
        with _returned_lock:
            at = _returned_ok.pop(conn, None)
    except TypeError:
        return False
    window = _ping_skip_sec()
    return at is not None and window > 0 and _time.monotonic() - at < window


def checkout(pool):
    """풀에서 **살아 있는** 커넥션 하나 (트랜잭션 모드, ping 통과). get_conn 과 user_write_lock 이 같이 쓴다.

    커넥션 장애는 재시도하고, 마지막엔 풀을 새로 만든다. 고갈은 PoolExhausted 로 올린다.
    돌려받은 쪽이 반납(`pool.putconn`)한다. user_write_lock 이 예전처럼 `pool.getconn()` 을 바로
    쓰면 죽은 유휴 커넥션을 그대로 받아 락 문장에서 실패했다 — 유휴 8개면 쉬고 난 뒤 쓰기가
    연속 8번 503 이었다 (검증 2026-11-30).
    """
    import time
    conn = None
    # 죽은 유휴 커넥션: 풀은 반납된 커넥션을 최대 _pool_keep_idle 개 남겨 둔다. 오래 쉬는
    # 동안 pooler·네트워크가 그것들을 끊었으면 꺼내는 것마다 ping 이 실패한다 — 그건 DB 장애가
    # 아니라 유휴 커넥션이 낡은 것이다. 남겨 둔 수만큼은 시도 횟수를 쓰지 않고 버린 뒤 다음 것을
    # 꺼낸다 (유휴가 2개이던 때는 3번 시도 안에 새 커넥션에 닿았지만, 8개면 죽은 유휴 3개만으로
    # 풀 재초기화 + 그 요청 실패가 됐다).
    # 건너뛰는 것은 **유휴에서 꺼낸** 커넥션뿐이고, 들어올 때 유휴 수만큼이다. 새로 연 커넥션의
    # ping 실패는 진짜 장애로 센다 — minconn 으로 셌을 때는 '연결은 되는데 문장이 다 실패하는'
    # 장애에서 요청 하나가 새 연결을 9개씩 열었다 (검증 2026-11-30, 예전 3개).
    stale_left = _idle_count(pool)
    attempt = 0
    while attempt < 3:
        from_idle = False
        try:
            from_idle = _idle_count(pool) > 0
            conn = pool.getconn()
            # 끊긴 커넥션 감지 후 교체
            if conn.closed:
                pool.putconn(conn, close=True)
                conn = None
                if from_idle and stale_left > 0:
                    stale_left -= 1
                    continue
                time.sleep(0.2)
                attempt += 1
                continue
            # 풀은 커넥션 상태를 되돌려주지 않는다. 빌려 간 쪽이 autocommit 을
            # 켜고 반납하면 그대로 다음 사람에게 간다 (`user_write_lock` 이
            # 실제로 그랬다). 그 커넥션에서는 아래 `rollback()` 이 아무 일도
            # 하지 않아 여러 문장짜리 쓰기가 조용히 원자성을 잃는다.
            # 트랜잭션 스코프 락(pg_advisory_xact_lock)도 문장 하나 만에 풀린다.
            if conn.autocommit:
                conn.autocommit = False
            if from_idle and _recently_returned(conn):
                break         # 몇 초 전에 정상 반납된 커넥션 — ping 생략 (위 `_ping_skip_sec`)
            # 간단한 ping으로 연결 유효성 검증
            with conn.cursor() as _cur:
                _cur.execute("SELECT 1")
            break
        except Exception as e:
            dead_idle = from_idle and conn is not None and _PSYCOPG2_OK and isinstance(
                e, (psycopg2.OperationalError, psycopg2.InterfaceError))
            if conn is not None:
                try:
                    pool.putconn(conn, close=True)
                except Exception:
                    pass
                conn = None
            if dead_idle and stale_left > 0:
                stale_left -= 1
                continue
            exhausted = _is_exhaustion(e)
            if attempt < 2:
                # 고갈이어도 잠깐은 기다려 본다 — 다른 요청이 끝나면 자리가 난다.
                time.sleep(0.3)
            elif exhausted:
                maxconn = getattr(pool, "maxconn", "?")
                logger.error(
                    f"DB 커넥션 풀 고갈 (maxconn={maxconn}). 풀은 그대로 두고 "
                    f"요청을 거절한다 — 재초기화해도 새 풀이 똑같이 만석이 되고, "
                    f"진행 중인 다른 요청의 커넥션과 advisory lock 만 끊긴다."
                )
                raise PoolExhausted(
                    "DB 커넥션이 부족해 요청을 처리하지 못했다"
                ) from e
            else:
                # 커넥션이 실제로 죽은 경우에만 풀 전체 재초기화
                if _try_reinit_pool():
                    raise RuntimeError("풀 재초기화 완료, 다음 요청에서 재시도") from e
                raise
            attempt += 1
    return conn


@contextmanager
def get_conn():
    """풀에서 커넥션을 꺼내 컨텍스트 매니저로 제공. 완료 시 commit, 예외 시 rollback.

    커넥션 장애는 재시도하고, 마지막엔 풀을 새로 만든다. **고갈은 그 경로로
    보내지 않고 PoolExhausted 로 올린다** — 이유는 그 예외의 설명에 있다.

    이 스레드에 열린 트랜잭션이 있으면(`transaction()`·`user_write_lock`) 새
    커넥션을 꺼내지 않고 **그 커넥션을 세이브포인트로** 돌려준다. 커밋은 그
    트랜잭션을 연 쪽이 한다 (위 "요청 단위 트랜잭션").
    """
    amb = ambient_connection()
    if amb is not None:
        with _joined(amb) as joined:
            yield joined
        return

    pool = _pool          # 이 요청이 쓸 풀을 고정한다. 도중에 다른 스레드가
                          # 재초기화하면 전역 _pool 이 바뀌는데, 그때 새 풀에
                          # 옛 커넥션을 반납하면 "unkeyed connection" 이 난다.
    if pool is None and _maybe_reconnect():
        pool = _pool
    if pool is None:
        raise DBUnavailable("데이터베이스에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.")
    conn = checkout(pool)
    ok = False
    try:
        yield conn
        conn.commit()
        ok = True
    except Exception:
        try:
            conn.rollback()
        except Exception as e:
            # 끊긴 커넥션의 rollback 은 또 실패한다 — 원래 예외를 덮지 않는다.
            logger.warning(f"롤백 실패 (커넥션이 끊긴 듯): {e}")
        raise
    finally:
        if conn is not None:
            if ok and not conn.closed:
                _mark_returned_ok(conn)
            try:
                pool.putconn(conn)
            except Exception as e:
                # 반납 실패로 본래 결과·예외를 덮어쓰지 않는다. 커넥션 하나가
                # 새는 것보다 요청 결과가 바뀌는 쪽이 나쁘다.
                logger.warning(f"커넥션 반납 실패: {e}")


def execute(sql: str, params=None, fetch: str = "none") -> Any:
    """단일 쿼리 편의 함수. fetch: 'none' | 'one' | 'all'"""
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, params)
            if fetch == "one":
                return cur.fetchone()
            elif fetch == "all":
                return cur.fetchall()
            return None


def executemany(sql: str, params_list: list):
    """배치 INSERT/UPDATE 편의 함수."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, params_list)


def close_pool():
    """풀을 닫는다. 자동 재연결도 끈다 — 끄지 않으면 종료 중에 남은 잡 스레드가
    `is_available()` 을 부르는 순간 새 풀을 열고 스키마 DDL 까지 돌린다."""
    global _pool, _auto_reconnect
    _auto_reconnect = False
    if _pool:
        _pool.closeall()
        _pool = None
