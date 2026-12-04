"""
backend/db/portfolio_repo.py
──────────────────────────────
holdings / trade_log 사용자별 CRUD. 읽기·쓰기 모두 DB 전용이다.

예전에는 읽기에 파일 폴백이 있었다 — DB 가 없거나 조회가 실패하면
`pfp/data/holdings.json` · `trade_log.json` 을 읽어 돌려줬다. 인증이 붙기 전,
사용자가 한 명이던 시절의 로컬 개발 편의다. 제거한 이유:

  1. 그 파일에는 `user_id` 도 `market` 도 없다. 폴백이 도는 순간 **모든
     사용자가 같은 파일 하나를 자기 포트폴리오로 받고** 미국·한국 구분도
     사라진다. CLAUDE.md §1.1 과 §1.2 를 동시에 어긴다.
  2. 파일이 없을 때 돌려주던 빈 값이 더 위험하다. 보유·거래 변경은 전부
     read-modify-write 다 (`user_write_lock` 주석 참고) — 읽어서 계산한 뒤
     절대값으로 덮어쓴다. 조회가 일시적으로 실패해 `{}` 가 돌아오면 그 다음
     쓰기가 **보유를 지운다.** 커넥션 단위 오류는 다음 커넥션에서 회복되므로
     읽기만 실패하고 쓰기는 성공하는 조합이 실제로 가능하다.
  3. 실패와 "보유 없음" 이 구분되지 않는다(§1.3). 화면은 빈 포트폴리오를
     정상으로 그리므로 사용자에게는 데이터가 사라진 것으로 보인다.
  4. 원본이 없다. `pfp/data/` 는 리포에 존재하지 않는다. 남은 건 `.gitignore`
     의 경로 두 줄뿐인데 그게 오히려 위험하다 — 누가 그 파일을 만들면 잠복이
     그대로 유출로 바뀐다.

그래서 DB 를 못 읽으면 빈 값 대신 예외를 올린다. `get_conn()` 이 이미 3회
재시도와 풀 재초기화를 하므로, 여기까지 올라온 예외는 그 사다리가 전부
실패했다는 뜻이다. 조용히 비우는 것보다 500 이 정직하다.
"""
from __future__ import annotations

import logging
import math
from contextlib import contextmanager
from decimal import Decimal

from backend.db import get_conn, is_available, require_uid

logger = logging.getLogger(__name__)


# ── 금액·수량 컬럼 경계 (ISSUES P-15, 2026-11-27) ──────────────────────────────
#
# `holdings.qty/avg_cost` · `trade_log.qty/price` 는 NUMERIC 이다 (db/schema.py).
# 예전 float8 은 재생이 Decimal 로 맞춘 값을 저장하면서 다시 이진수로 깎았다.
#
# 쓰기: Decimal 은 그대로, 그 밖의 숫자는 **가장 짧은 십진 표기**(`repr`)로 —
#   `cash_ledger.dec()` 와 같은 규칙이다. 화면·재생이 읽는 십진수가 그대로 저장된다.
#   유한하지 않은 값은 거절한다 (NUMERIC 은 NaN 을 받지만, 그건 저장이 아니라 오염이다).
# 읽기: float 로 돌려준다. 이 값을 쓰는 쪽(라우터·곡선·지표·JSON)이 전부 float
#   산술이라 Decimal 을 그대로 흘리면 `float * Decimal` 이 TypeError 다. 재생은 받은
#   float 를 다시 `repr` 로 읽으므로, 유효숫자 15자리 이내의 값(₩10조 = 14자리,
#   $10조의 센트까지 = 16자리도 이 구간의 float 간격이 1센트보다 좁아 같은 값)은
#   저장값과 같은 십진수로 돌아온다.

def _num_in(x, what: str):
    """쓰기 경계 — NUMERIC 에 넣을 Decimal. None 은 None (trade_log.price 는 NULL 허용)."""
    if x is None:
        return None
    if isinstance(x, Decimal):
        if not x.is_finite():
            raise ValueError(f"{what} 이(가) 유한하지 않다: {x!r}")
        return x
    f = float(x)
    if not math.isfinite(f):
        raise ValueError(f"{what} 이(가) 유한하지 않다: {x!r}")
    return Decimal(repr(f))


def _num_out(x):
    """읽기 경계 — NUMERIC(Decimal) → float. 옛 float8 DB 에서도 그대로 동작한다."""
    return None if x is None else float(x)


# 거래 행의 출처 (`trade_log.origin`). 서버가 만든 행을 메모가 아니라 이 값으로 가른다.
ORIGIN_USER = "user"
# 보유 등록 (POST /holdings/{티커}) 의 매수 — '이미 갖고 있다' 는 신고라 그날 체결가 손익이 없다
# (`holdings_returns` 가 기록으로 다룬다). 예전에는 같은 금액의 입금과 짝이었다 (현금 삭제로 입금은 없다).
ORIGIN_REGISTRATION = "registration"
ORIGIN_RECONCILE = "reconcile"           # 옛 계정 정합화 (`cash_ledger.reconciliation_records`)
# 예전 /setup 최초 입금이 함께 치른 이른 매수. 현금이 없어진 뒤(2026-12-03) 새로 만들지 않는다 —
# 이미 있는 행의 값으로만 남는다 (보통 매수와 같다).
ORIGIN_SEED = "seed"
TRADE_ORIGINS = (ORIGIN_USER, ORIGIN_REGISTRATION, ORIGIN_RECONCILE, ORIGIN_SEED)

# 예전 현금 기록의 행. 읽기는 이 행을 돌려주지 않는다 — 현금은 없다 (운영자 결정 2026-12-03).
# 남은 행은 `db/schema.py` 의 정리 문장(`purge_cash_records`)이 같은 조건으로 지운다. 그 전에
# (정리가 실패했을 때) 읽어도 화면·계산에 현금이 되살아나지 않게 읽는 쪽에서 한 번 더 거른다.
# 비교는 재생의 정규화(`str.upper().strip()`)와 같은 모양 — 앞뒤 공백·탭·줄바꿈(\x0b 포함)을 걷는다.
CASH_ROW_SQL = r"upper(btrim(ticker, E' \t\r\n\f\x0b')) = 'CASH'"
_NOT_CASH = f"NOT ({CASH_ROW_SQL})"


# ── Holdings ───────────────────────────────────────────────────────────────────

def get_holdings(user_id: "str | None" = None, market: str = "US") -> dict:
    """{ ticker: {q, avg, sector} } 반환. 해당 시장 보유분만 — 예전 현금 행(CASH)은 빼고.

    market 을 안 주면 미국이다. 프론트가 시장을 보내지 않는 옛 요청도
    기존과 똑같이 동작하게 하기 위한 기본값이다.

    DB 를 못 읽으면 예외를 올린다 (모듈 docstring 참고). 빈 dict 는 "보유
    없음" 이라는 뜻으로만 쓴다."""
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError("DB 미연결 — 보유 종목을 읽을 수 없다")

    with get_conn() as conn:
        with conn.cursor() as cur:
            return _read_holdings(cur, user_id, market)


def _read_holdings(cur, user_id: str, market: str) -> dict:
    cur.execute(
        "SELECT ticker, qty, avg_cost, sector "
        f"FROM holdings WHERE user_id=%s AND market=%s AND {_NOT_CASH}",
        (user_id, market),
    )
    return {r[0]: {"q": _num_out(r[1]), "avg": _num_out(r[2]), "sector": r[3]} for r in cur.fetchall()}


def save_holding(
    ticker: str,
    qty: float,
    avg_cost: float,
    sector: str = "Other",
    user_id: "str | None" = None,
    market: str = "US",
):
    """종목 upsert. DB 를 못 쓰면 예외를 올린다.

    예전에는 DB 미연결일 때 로그만 남기고 조용히 반환했다. 호출자에게는 저장
    성공과 구별되지 않아서, 사용자는 종목 추가 버튼을 누르고 200 을 받고
    아무것도 저장되지 않았다 (§1.3)."""
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError(f"DB 미연결 — {ticker} 을(를) 저장할 수 없다")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO holdings(user_id, market, ticker, qty, avg_cost, sector, updated_at)
                       VALUES(%s,%s,%s,%s,%s,%s,NOW())
                       ON CONFLICT(user_id, market, ticker) DO UPDATE
                       SET qty=EXCLUDED.qty, avg_cost=EXCLUDED.avg_cost,
                           sector=EXCLUDED.sector, updated_at=NOW()""",
                    (user_id, market, ticker, _num_in(qty, "수량"), _num_in(avg_cost, "평균 단가"),
                     sector or "Other"),
                )
    except Exception as e:
        logger.error(f"DB save_holding({ticker}) 실패: {e}")
        raise


@contextmanager
def user_write_lock(user_id: "str | None" = None):
    """사용자별 쓰기 직렬화 (PostgreSQL advisory lock).

    보유·거래 변경은 전부 read-modify-write 다 (읽어서 계산한 뒤 절대값으로 덮어씀).
    save_holding 은 `SET qty=EXCLUDED.qty` 라 원자적이지 않으므로, 동시에 들어온
    두 매수가 같은 수량을 읽고 같은 값을 써서 한 건이 통째로 사라진다
    (제출 버튼 더블클릭만으로 재현). 핸들러 전체를 사용자 단위로 직렬화한다.

    **락 커넥션이 곧 그 요청의 트랜잭션이다** (2026-11-23, ISSUES P-9). 락을 잡은
    커넥션을 이 스레드의 트랜잭션으로 등록하므로(`backend.db.transaction` 설명)
    블록 안의 repo 함수는 전부 같은 커넥션에서 세이브포인트로 돈다. 블록이 정상
    종료하면 COMMIT, 예외(HTTPException 포함)면 ROLLBACK — 둘 다 락도 함께 푼다.
    그래서 거래 기록·원장 재생·보유 갱신 중 하나라도 실패하면 **아무것도 남지
    않는다.** 예전에는 쿼리마다 커넥션을 따로 꺼내 각자 커밋해서, 등록 도중
    끊기면 반쪽 포트폴리오가 남았고 쓰기 요청 하나가 커넥션을 두 개 쥐었다.
    COMMIT 이 실패하면 예외를 올린다 — 저장 안 된 쓰기가 200 을 받으면 안 된다.

    느린 네트워크 작업(티커 존재 확인·시세 조회)은 이 블록 **밖에서** 먼저 한다.
    블록 안에서 기다리면 그동안 그 사용자의 다른 쓰기가 전부 줄을 선다.

    락은 **트랜잭션 단위**(pg_advisory_xact_lock)다. 예전에는 autocommit 세션
    락(pg_advisory_lock)이었는데, 운영 DB 주소가
    Neon **pooler**(PgBouncer 트랜잭션 모드)라서 문장 하나가 끝나면 서버 쪽 연결이
    풀로 돌아가 **락이 이 요청에 붙어 있지 않았다.** dev 브랜치에서 실측했다:
    pooler 주소로는 동시 PUT 두 건이 입금을 두 번 기록했고(test_holdings_write_race),
    관찰자 세션에 락이 보이지 않았다(test_lock_survives_pool_reset). 직결 주소에서는
    통과했다. 열린 트랜잭션 동안은 PgBouncer 가 서버 연결을 고정하므로 트랜잭션
    락은 두 주소에서 똑같이 동작한다.
    DB 미연결이면 아무것도 하지 않는다 — 직렬화할 쓰기 자체가 없다. 이 블록
    안의 쓰기 함수가 전부 그 상태에서 예외를 올리기 때문이다.

    **락을 못 잡으면 요청을 거절한다** (`WriteLockUnavailable` → 503).
    예전에는 경고만 남기고 락 없이 진행했다. 가용성을 택한 판단이었는데,
    락 획득이 실패하는 주된 원인이 풀 고갈이고 풀 고갈은 동시 요청이 몰렸다는
    뜻이다 — 즉 **경쟁이 실제로 터지는 바로 그 순간에만 보호가 사라졌다.**
    잃은 매매는 되돌릴 수 없고 사용자에게 보이지도 않는 반면, 503 은 다시
    누르면 된다.
    """
    user_id = require_uid(user_id)
    import backend.db as _db

    key = f"pfp:{user_id}"

    # 이미 이 스레드의 트랜잭션 안이면(재진입 — 예: `transaction()` 안에서 다시
    # 락을 요청) 같은 커넥션에 락을 한 번 더 건다. 트랜잭션 락은 같은 세션에서
    # 중첩되고 그 트랜잭션이 끝날 때 함께 풀린다. 커밋은 바깥이 한다.
    amb = _db.ambient_connection()
    if amb is not None:
        with amb.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (key,))
        yield
        return

    # 이 블록이 쓸 풀을 고정한다. 전역을 나중에 다시 읽으면 안 된다 —
    # 도중에 `_try_reinit_pool()` 이 돌면 전역이 새 풀로 바뀌고, 거기에 옛
    # 커넥션을 반납하면 `trying to put unkeyed connection` 이 난다. 그러면
    # 그 커넥션이 옛 풀의 `_used` 에 영영 남아 옛 풀 자체가 GC 되지 않는다.
    # 예전에는 재초기화가 `closeall()` 을 해서 이 결함이 가려져 있었다.
    pool = _db._pool
    if pool is None:
        yield
        return

    conn = None
    try:
        # get_conn 과 같은 검증된 꺼내기 (ping · 죽은 유휴 커넥션은 버리고 다음 것). 예전에는
        # pool.getconn() 을 바로 써서, 쉬는 동안 끊긴 유휴 커넥션을 받으면 아래 락 문장이 실패해
        # 503 이었다 — 남겨 두는 유휴가 8개라 쉬고 난 뒤 쓰기가 연속 8번 503 (검증 2026-11-30).
        # ping 이 연 트랜잭션 안에서 바로 락을 건다 — 트랜잭션 락 그대로다.
        conn = _db.checkout(pool)
        if conn is None:
            raise RuntimeError("살아 있는 커넥션을 얻지 못했다")
        if conn.autocommit:
            conn.autocommit = False
        with conn.cursor() as cur:
            # 트랜잭션이 열린 채로 남는다 — 그게 락을 쥐고 있는 방법이다.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (key,))
    except Exception as e:
        from backend.db import WriteLockUnavailable
        logger.error(f"user_write_lock({user_id}) 획득 실패, 요청을 거절한다: {e}")
        if conn is not None:
            try:
                conn.rollback()
            except Exception as rb_err:
                logger.warning(f"user_write_lock({user_id}) 롤백 실패: {rb_err}")
            try:
                pool.putconn(conn)
            except Exception as put_err:
                logger.warning(f"user_write_lock({user_id}) 커넥션 반납 실패: {put_err}")
            conn = None
        raise WriteLockUnavailable(
            "요청이 몰려 지금 처리할 수 없습니다. 잠시 후 다시 시도해 주세요."
        ) from e

    def _release() -> None:
        try:
            # 빌릴 때 켠 autocommit 을 되돌린다. 풀은 커넥션 상태를
            # 정리해주지 않으므로, 이대로 반납하면 다음에 이 커넥션을 받는
            # 쪽이 트랜잭션 없이 돌게 된다.
            if not conn.closed:
                conn.autocommit = False
        except Exception as e:
            logger.warning(f"user_write_lock({user_id}) autocommit 복원 실패: {e}")
        try:
            pool.putconn(conn)
        except Exception as e:
            logger.warning(f"user_write_lock({user_id}) 커넥션 반납 실패: {e}")

    _db._enter_ambient(conn)
    try:
        yield
    except BaseException:
        _db._exit_ambient()
        try:
            # 롤백이 곧 해제다 (트랜잭션 락). 블록에서 쓴 것도 전부 사라진다.
            conn.rollback()
        except Exception as e:
            # 커넥션이 끊겼으면 락도, 쓰던 것도 이미 사라졌다. 다만 조용히
            # 넘기지 않는다 — 이 줄이 곧 "직렬화가 언제 끊겼는가" 의 단서다.
            logger.warning(f"user_write_lock({user_id}) 롤백 실패: {e}")
        _release()
        raise
    _db._exit_ambient()
    try:
        conn.commit()
    except Exception as e:
        # 커밋이 안 됐으면 블록의 쓰기는 하나도 남지 않았다. 성공 응답을 내보내면
        # 사용자는 저장된 줄 안다 — 실패로 올린다 (다시 시도하면 되는 상태라 503).
        logger.error(f"user_write_lock({user_id}) 커밋 실패 — 이 요청의 쓰기는 "
                     f"저장되지 않았다: {e}")
        try:
            conn.rollback()
        except Exception as rb_err:
            logger.warning(f"user_write_lock({user_id}) 커밋 실패 뒤 롤백 실패: {rb_err}")
        _release()
        from backend.db import DBUnavailable
        raise DBUnavailable(
            "변경을 저장하지 못했습니다. 잠시 후 다시 시도해 주세요."
        ) from e
    _release()


def update_holding_sector(ticker: str, sector: str, user_id: "str | None" = None,
                          market: str = "US") -> bool:
    """섹터만 갱신. 수량·평단은 건드리지 않는다.

    /auto-sector 와 백그라운드 섹터 조회는 yfinance 응답을 수 초간 기다리는데,
    그동안 사용자가 매매하면 save_holding 으로 스냅샷 전체를 되쓰면서 그 매매가
    되돌아간다. 섹터만 UPDATE 하면 동시에 기록된 수량·평단이 보존된다.
    행이 없으면(그사이 삭제됨) False — 삭제된 종목을 되살리지 않는다.

    DB 미연결이면 예외를 올린다. 반면 쿼리가 실패했을 때는 False 를 유지한다 —
    §1.3 이 허용하는 "가용성 때문에 여는" 쪽이고, 판단 근거는 이렇다: 이 함수는
    /auto-sector 와 등록 직후 백그라운드에서 **여러 종목을 훑으며** 호출된다.
    한 종목의 쿼리 실패로 예외를 올리면 나머지 종목의 섹터까지 통째로 못 채운다.
    섹터가 'Other' 로 남는 것은 사용자 데이터를 잃는 게 아니고, 실패는
    logger.error 로 남는다. 두 경로가 갈리는 것을 알고 그렇게 둔 것이다.
    """
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError(f"DB 미연결 — {ticker} 섹터를 갱신할 수 없다")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE holdings SET sector=%s, updated_at=NOW() "
                    "WHERE user_id=%s AND market=%s AND ticker=%s",
                    (sector or "Other", user_id, market, ticker),
                )
                return cur.rowcount > 0
    except Exception as e:
        logger.error(f"DB update_holding_sector({ticker}) 실패: {e}")
        return False


def delete_holding(ticker: str, user_id: "str | None" = None, with_trades: bool = False,
                   market: str = "US"):
    """보유 종목 삭제. with_trades=True 일 때만 거래 이력도 함께 삭제.

    save_holding 과 같다 — DB 미연결이면 삭제된 척하지 않고 예외를 올린다."""
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError(f"DB 미연결 — {ticker} 을(를) 삭제할 수 없다")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM holdings WHERE user_id=%s AND market=%s AND ticker=%s",
                    (user_id, market, ticker),
                )
                if with_trades:
                    cur.execute(
                        "DELETE FROM trade_log WHERE user_id=%s AND market=%s AND ticker=%s",
                        (user_id, market, ticker),
                    )
    except Exception as e:
        logger.error(f"DB delete_holding({ticker}) 실패: {e}")
        raise


# ── Trade Log ──────────────────────────────────────────────────────────────────

def get_trade_log(user_id: "str | None" = None, market: str = "US") -> list[dict]:
    """[{id, date, ticker, type, q, price, memo, origin}, ...] 반환.

    `origin` 은 행의 출처(`TRADE_ORIGINS`) — 표식이 생기기 전의 행은 None 이다.

    get_holdings 와 같다 — DB 를 못 읽으면 빈 목록 대신 예외를 올린다.
    거래 이력이 비어 보이면 그 위에서 계산하는 보유 재생·수익률이 전부
    조용히 틀어진다. 예전 현금 행(CASH)은 돌려주지 않는다 (`CASH_ROW_SQL`)."""
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError("DB 미연결 — 거래 이력을 읽을 수 없다")

    with get_conn() as conn:
        with conn.cursor() as cur:
            return _read_trade_log(cur, user_id, market)


def get_ledger(user_id: "str | None" = None, market: str = "US") -> "tuple[dict, list[dict]]":
    """(`get_holdings`, `get_trade_log`) 를 **커넥션 하나**로 — 분석 엔드포인트(/metrics·/equity-curve·
    /period-returns·/holdings-detail)가 둘 다 읽는다. 따로 읽으면 왕복(질의+커밋)이 두 벌이다.
    값과 실패 규칙은 두 함수와 같다 (DB 를 못 읽으면 예외)."""
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError("DB 미연결 — 보유 종목·거래 이력을 읽을 수 없다")
    with get_conn() as conn:
        with conn.cursor() as cur:
            return _read_holdings(cur, user_id, market), _read_trade_log(cur, user_id, market)


def ledger_tickers(market: str, limit: int = 500) -> "list[str]":
    """그 시장에서 **누군가의 원장에 나온 종목** — 지금 보유가 먼저, 그다음 거래 기록에만 있는 종목
    (매도 완료). 사용자 구분 없이 종목 기호만 모은다 (수집기의 보유 종목 목록 `_held_tickers` 와 같은
    성격). 체결가 종가·분할 이력 미리 받기(`services/ledger_prewarm`)가 쓴다. 실패는 예외."""
    if not is_available():
        raise RuntimeError("DB 미연결 — 원장 종목을 읽을 수 없다")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT t, MIN(rank) FROM (
                    SELECT upper(btrim(ticker)) AS t, 0 AS rank FROM holdings
                     WHERE market=%s AND {_NOT_CASH} AND qty > 0
                    UNION ALL
                    SELECT upper(btrim(ticker)) AS t, 1 AS rank FROM trade_log
                     WHERE market=%s AND {_NOT_CASH}
                ) u WHERE t <> '' GROUP BY t ORDER BY MIN(rank), t LIMIT %s""",
            (market, market, int(limit)),
        )
        return [r[0] for r in cur.fetchall()]


def _read_trade_log(cur, user_id: str, market: str) -> list[dict]:
    cur.execute(
        f"""SELECT id, trade_date, ticker, trade_type, qty, price, memo, origin
           FROM trade_log WHERE user_id=%s AND market=%s AND {_NOT_CASH}
           ORDER BY trade_date ASC, id ASC""",
        (user_id, market),
    )
    rows = cur.fetchall()
    return [
        {
            "id":     r[0],
            "date":   str(r[1]),
            "ticker": r[2],
            "type":   r[3],
            "q":      _num_out(r[4]),
            "price":  _num_out(r[5]),
            "memo":   r[6],
            "origin": r[7],
        }
        for r in rows
    ]


def update_trade_by_id(trade_id: int, record: dict, user_id: "str | None" = None,
                       market: str = "US") -> bool:
    """거래 내역 수정. 성공 시 True, **그런 거래가 없으면** False.

    False 의 뜻을 하나로 좁혔다. 예전에는 DB 미연결·쿼리 실패도 False 였는데,
    호출자(`routers/portfolio.py`)가 그걸 404 "거래 내역 없음" 으로 바꾼다.
    DB 가 흔들리는 동안 사용자는 자기 거래가 사라졌다는 말을 듣고, 새로고침하면
    그대로 있다. 실패는 실패로 올린다 (§1.3).

    `origin` 은 record 에 있을 때만 바꾼다 (없으면 그대로). 유형·종목을 바꾼 수정은 호출자가
    'user' 로 내린다 — 서버가 만든 행의 표식이 사용자의 새 거래에 남지 않게 (2026-11-30)."""
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError("DB 미연결 — 거래 이력을 수정할 수 없다")
    origin = record.get("origin")
    if origin is not None and origin not in TRADE_ORIGINS:
        raise ValueError(f"알 수 없는 거래 출처: {origin!r}")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE trade_log
                       SET trade_date=%s, ticker=%s, trade_type=%s, qty=%s, price=%s, memo=%s,
                           origin=COALESCE(%s, origin)
                       WHERE id=%s AND user_id=%s AND market=%s""",
                    (
                        record.get("date"),
                        record.get("ticker"),
                        record.get("type"),
                        _num_in(record.get("q", 0), "수량"),
                        _num_in(record.get("price"), "단가"),
                        record.get("memo"),
                        origin,
                        trade_id,
                        user_id,
                        market,
                    ),
                )
                return cur.rowcount > 0
    except Exception as e:
        logger.error(f"DB update_trade_by_id({trade_id}) 실패: {e}")
        raise


def delete_trade_by_id(trade_id: int, user_id: "str | None" = None,
                       market: str = "US") -> bool:
    """거래 내역 삭제. 성공 시 True, **그런 거래가 없으면** False.

    update_trade_by_id 와 같다 — False 는 "그런 거래가 없다" 만 뜻한다."""
    user_id = require_uid(user_id)
    if not is_available():
        raise RuntimeError("DB 미연결 — 거래 이력을 삭제할 수 없다")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM trade_log WHERE id=%s AND user_id=%s AND market=%s",
                    (trade_id, user_id, market),
                )
                return cur.rowcount > 0
    except Exception as e:
        logger.error(f"DB delete_trade_by_id({trade_id}) 실패: {e}")
        raise


def add_trade(record: dict, user_id: "str | None" = None, market: str = "US") -> int:
    """거래 1건 추가. 새 행의 id 를 돌려준다. DB 를 못 쓰면 예외를 올린다.

    save_holding 과 같은 이유다 — 조용히 반환하면 기록되지 않은 매매가 200 을
    받는다. 그 뒤 보유 재계산이 없는 거래 위에서 돈다.

    id 를 돌려주는 이유: 원장 재생은 같은 날짜 안에서 id 순으로 정렬한다
    (`cash_ledger.replay_ledger`). 방금 넣은 거래가 재생 순서의 어디에 서는지
    호출자가 알 수 있어야 한다.

    `record["origin"]` 이 없으면 'user' 다 — 서버가 만드는 행(보유 등록 짝·정합화)만
    자기 표식을 단다. NULL 로 두지 않는 이유: NULL 은 '표식 전의 옛 행' 이라 읽는 쪽이
    메모로 판정하는데, 사용자가 입금 메모에 '원장 정정' 이라고 쓰면 그게 정정으로 읽혔다."""
    user_id = require_uid(user_id)
    origin = record.get("origin") or ORIGIN_USER
    if origin not in TRADE_ORIGINS:
        raise ValueError(f"모르는 거래 출처: {origin!r}")
    if not is_available():
        raise RuntimeError("DB 미연결 — 거래 이력을 저장할 수 없다")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO trade_log
                           (user_id, market, trade_date, ticker, trade_type, qty, price, memo,
                            origin)
                       VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       RETURNING id""",
                    (
                        user_id,
                        market,
                        record["date"],
                        record["ticker"],
                        record["type"],
                        _num_in(record["q"], "수량"),
                        _num_in(record.get("price"), "단가"),
                        record.get("memo"),
                        origin,
                    ),
                )
                row = cur.fetchone()
                return int(row[0]) if row else 0
    except Exception as e:
        logger.error(f"DB add_trade({record.get('ticker')}) 실패: {e}")
        raise


# 사용자 CRUD 는 `backend/db/users_repo.py` 에 있다. 여기 있던 list_users /
# create_user 는 호출자가 리포 전체에 하나도 없는 화석이라 지웠다. list_users 는
# DB 미연결 시 `{"id": "default", "name": "Default User"}` 를 **지어내서**
# 돌려주기까지 했다 — 없는 사용자를 있는 것처럼 만드는 §1.3 결함이다.


def wipe_portfolio(user_id: str, market: str = "US") -> dict:
    """사용자의 한 시장 포트폴리오를 전부 삭제한다.

    '포트폴리오 새로 등록하기' 전용이다. 종목을 하나씩 지우면 그 사이 상태가
    반쯤 남아 잔고 계산이 어긋나므로, 한 트랜잭션에서 통째로 비운다.

    market 으로 범위를 반드시 좁힌다. 미국·한국은 별개의 포트폴리오라
    한쪽을 새로 등록한다고 다른 쪽까지 지워서는 안 된다.

    예전에는 DB 미연결이나 빈 user_id 에서 `{"holdings": 0, "trades": 0}` 을
    돌려줬다. 로그도 없었다. 호출자에게는 "지울 게 없어서 0건" 과 구별되지
    않으므로, 새로 등록하기가 옛 포트폴리오를 그대로 둔 채 진행된다 (§1.3).
    """
    if not user_id:
        raise ValueError("wipe_portfolio 에 user_id 가 없다")
    if not is_available():
        raise RuntimeError("DB 미연결 — 포트폴리오를 비울 수 없다")
    try:
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM trade_log WHERE user_id=%s AND market=%s",
                        (user_id, market))
            trades = cur.rowcount
            cur.execute("DELETE FROM holdings WHERE user_id=%s AND market=%s",
                        (user_id, market))
            holdings = cur.rowcount
        return {"holdings": holdings, "trades": trades}
    except Exception as e:
        logger.error(f"wipe_portfolio({user_id}) 실패: {e}")
        raise
