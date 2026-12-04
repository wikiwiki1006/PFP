"""
backend/db/market_cache.py
────────────────────────────
공통 시장 데이터 DB 캐시.

- market_prices   : 일별 종가 (2년치, 모든 사용자 공통)
- market_snapshot : 현재가 + 등락률 (1분마다 갱신)
- common_cache    : macro, doom_radar, sector 등 JSON 형태 공통 데이터
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

import os
import threading

import pandas as pd

from backend.db import get_conn, is_available

logger = logging.getLogger(__name__)

# yfinance 동시 다운로드 허용 수.
#
# 예전에는 Lock 이었다. yfinance 가 내부적으로 SQLite(타임존·쿠키 캐시)를 쓰고
# 동시 접근에서 "database is locked" 가 나며, threads=True 로 두면 fd 가 금방
# 고갈되기 때문이다. 다만 배타 락은 **모든 사용자의 시세 조회를 한 줄로 세운다** —
# A 가 받는 동안 B 는 통째로 기다린다. 동시 접속이 늘면 그대로 병목이 된다.
#
# 세마포어로 바꿔 여러 건이 동시에 나가되 총량은 묶어 둔다. 배치 안에서는
# 여전히 threads=False 라 배치 하나가 여는 소켓 수는 그대로다.
# 값은 환경변수로 조절할 수 있게 해 두었다 — 인스턴스 사양이 바뀌면 같이 조정한다.
_YF_CONCURRENCY = max(1, int(os.getenv("YF_CONCURRENCY", "4")))
_yf_sem = threading.BoundedSemaphore(_YF_CONCURRENCY)


def _yf_cache_db_has_tables(path: str) -> bool:
    """sqlite 파일에 테이블이 하나라도 있으면 True. 열 수 없어도 손상으로 간주해 False."""
    import sqlite3
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            cur = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'")
            return cur.fetchone()[0] > 0
        finally:
            conn.close()
    except Exception:
        return False


def _repair_yf_cache_dir(cache_dir: str) -> None:
    """yfinance 타임존/쿠키/ISIN 캐시(sqlite, peewee) 손상 복구.

    비정상 종료(강제 kill 등)로 WAL 체크포인트가 유실되면 .db 파일은 남아 있는데
    테이블이 하나도 없는 상태가 될 수 있다. yfinance 는 이를 스스로 감지하지 않고
    'no such table: _tz_kv' 를 그대로 던진다 — 그리고 파일이 이미 존재하니 다시
    만들지도 않아, 한 번 이 상태가 되면 재시작해도 영구히 재발한다(실제로 겪은 버그:
    백엔드 프로세스를 강제 종료했더니 이후 모든 종목 검색이 이 오류로 깨졌다).
    시작 시 sqlite3 표준 라이브러리만으로 가볍게 확인해, 손상됐으면 지워서
    yfinance 가 다음 접근에서 깨끗하게 새로 만들게 한다.
    """
    for name in ("tkr-tz.db", "cookies.db", "isin-tkr.db"):
        path = os.path.join(cache_dir, name)
        if not os.path.isfile(path) or _yf_cache_db_has_tables(path):
            continue
        for suffix in ("", "-shm", "-wal"):
            try:
                os.remove(path + suffix)
            except OSError:
                pass
        logger.warning(f"yfinance 캐시 손상 감지 → 재생성: {path}")


class _SafeYfCache:
    """yfinance 의 sqlite 캐시(tz·cookie·isin) 하나를 감싸 **동시 사용에서 예외가 새지 않게** 한다.

    yfinance 1.4.1 의 캐시는 peewee SqliteDatabase(WAL, 스레드마다 연결, busy 대기 5초)다.
    여러 스레드(poll_quotes 의 풀 · FMP 풀 · 요청 스레드)가 같이 쓰면, 쓰기 잠금을 쥔 스레드가
    5초 넘게 멈출 때(Cloud Run 의 CPU 스로틀링) 나머지는 `OperationalError: database is locked`
    를 받는다. yfinance 는 그 예외를 잡지 않아 **시세 조회 자체가 실패**했다 (운영 2026-12 로그
    `poll_quotes 시세 실패 1/3종목 (예: CL=F: OperationalError: database is locked)` 이틀에 두 번).
    쿠키 캐시는 '지우고 넣기' 가 트랜잭션 밖이라 두 스레드가 겹치면 `IntegrityError` 도 난다
    (스트레스 재현: 16스레드×20회 → 21건).

    여기서 하는 일 (캐시는 속도를 위한 것이라, 캐시가 안 되면 출처에 다시 물으면 된다):
      - 이 프로세스 안의 접근을 잠금 하나로 줄 세운다 → 스레드끼리 sqlite 잠금을 다투지 않는다.
        잠금은 `_LOCK_WAIT` 초까지만 기다리고, 못 얻으면 캐시 없이 간다(lookup=없음, store=건너뜀).
      - sqlite 예외는 로그를 남기고 같은 식으로 흡수한다 (§2.3 — 조용히 삼키지 않는다).
      - tz·isin 은 값이 바뀌지 않는 문자열이라 메모리에도 둔다 → 데운 뒤에는 sqlite 를 안 탄다.
        쿠키는 조회 시각 기준 'age' 를 돌려주므로 메모리에 두지 않는다.
    """
    _LOCK_WAIT = 2.0

    def __init__(self, inner, name: str, memo: bool):
        self._inner = inner
        self._name = name
        self._memo: dict | None = {} if memo else None
        self._lock = threading.Lock()

    def _call(self, op: str, *args):
        if not self._lock.acquire(timeout=self._LOCK_WAIT):
            logger.warning("yfinance %s 캐시 잠금 %.0f초 대기 초과 — 캐시 없이 진행 (%s %s)",
                           self._name, self._LOCK_WAIT, op, args[:1])
            return None
        try:
            return getattr(self._inner, op)(*args)
        except Exception as e:   # peewee OperationalError('database is locked') · IntegrityError …
            logger.warning("yfinance %s 캐시 %s 실패 — 캐시 없이 진행: %s: %s",
                           self._name, op, type(e).__name__, e)
            return None
        finally:
            self._lock.release()

    def lookup(self, key):
        if self._memo is not None and key in self._memo:
            return self._memo[key]
        value = self._call("lookup", key)
        if self._memo is not None and value is not None:
            self._memo[key] = value
        return value

    def store(self, key, value):
        if self._memo is not None:
            if value is None:
                self._memo.pop(key, None)
            else:
                self._memo[key] = value
        self._call("store", key, value)

    def __getattr__(self, item):          # dummy · tz_db 같은 나머지 속성은 원본 것
        return getattr(self._inner, item)


def _install_safe_yf_caches() -> bool:
    """yfinance 캐시 관리자 셋에 `_SafeYfCache` 를 끼운다. 끼웠으면 True.

    yfinance 내부 이름(`cache._TzCacheManager._tz_cache` 등)에 기대므로, 버전이 바뀌어
    이름이 없으면 끼우지 않고 경고를 남긴다 — 그때는 위 결함이 돌아온다.
    """
    from yfinance import cache as _c
    slots = (("_TzCacheManager", "_tz_cache", "_TzCache", "tz", True),
             ("_CookieCacheManager", "_Cookie_cache", "_CookieCache", "cookie", False),
             ("_ISINCacheManager", "_isin_cache", "_ISINCache", "isin", True))
    for mgr_name, attr, cls_name, label, memo in slots:
        mgr, cls = getattr(_c, mgr_name, None), getattr(_c, cls_name, None)
        if mgr is None or cls is None or not hasattr(mgr, attr):
            logger.warning("yfinance 캐시 구조가 예상과 다르다 (%s.%s 없음) — 동시 사용 보호를 "
                           "끼우지 못했다. 'database is locked' 가 시세 실패로 다시 나올 수 있다",
                           mgr_name, attr)
            return False
        current = getattr(mgr, attr)
        if isinstance(current, _SafeYfCache):
            continue
        with _c._cache_init_lock:
            setattr(mgr, attr, _SafeYfCache(current if current is not None else cls(), label, memo))
    return True


# 타임존 캐시를 쓰기 가능한 곳으로 고정한다. 지정하지 않으면 홈 디렉터리에
# 만들려 하는데, 컨테이너에서는 그게 실패하거나 인스턴스마다 달라진다.
_TZ_CACHE_DIR = os.getenv("YF_TZ_CACHE_DIR", "/tmp/py-yfinance")
try:
    import yfinance as _yf_mod
    os.makedirs(_TZ_CACHE_DIR, exist_ok=True)
    _repair_yf_cache_dir(_TZ_CACHE_DIR)
    _yf_mod.set_tz_cache_location(_TZ_CACHE_DIR)
except Exception:
    # 캐시를 못 쓰면 yfinance 가 매번 출처에 물을 뿐 동작에는 지장이 없다 — 그래도 남긴다(§2.3).
    logger.warning("yfinance 캐시 위치 설정 실패 (%s) — 기본 위치/캐시 없이 진행",
                   _TZ_CACHE_DIR, exc_info=True)
try:
    _install_safe_yf_caches()
except Exception:
    logger.warning("yfinance 캐시 동시 사용 보호 설치 실패", exc_info=True)


def _yf_download_batched(
    tickers: list[str],
    period: str,
    batch_size: int = 50,
    inter_batch_sleep: float = 0.0,
    **kwargs,
) -> pd.DataFrame:
    """
    대량 티커를 batch_size 단위로 나눠 다운로드.
    각 배치는 _yf_sem 슬롯을 잡고 threads=False 로 실행해 fd 고갈을 방지한다.
    슬롯이 여러 개라 서로 다른 요청의 배치는 동시에 나간다.
    inter_batch_sleep > 0 이면 배치 사이에 슬립 — 스케줄러처럼 티커가 많은 작업이
    슬롯을 계속 붙들지 않게 해, 사용자 요청이 끼어들 틈을 준다.
    반환값은 Close 가격만 포함하는 DataFrame.
    """
    import yfinance as yf
    frames: list[pd.DataFrame] = []
    for i in range(0, len(tickers), batch_size):
        batch = tickers[i : i + batch_size]
        try:
            with _yf_sem:
                data = yf.download(
                    batch, period=period, progress=False,
                    auto_adjust=True, threads=False, **kwargs
                )
            if data.empty:
                continue
            close = (
                data["Close"]
                if isinstance(data.columns, pd.MultiIndex)
                else data
            )
            frames.append(close)
        except Exception as e:
            logger.warning(f"배치 다운로드 실패 (sample: {batch[:3]}): {e}")
        if inter_batch_sleep > 0 and i + batch_size < len(tickers):
            time.sleep(inter_batch_sleep)
    return pd.concat(frames, axis=1) if frames else pd.DataFrame()


def _yf_download_ohlcv_batched(
    tickers: list[str],
    period: str,
    batch_size: int = 50,
    inter_batch_sleep: float = 0.0,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """`_yf_download_batched` 와 동일한 배치/세마포어 구조.

    다른 점은 같은 응답에서 Close 와 Volume 을 함께 꺼내 `(close_df, volume_df)` 로
    반환한다는 것뿐이다. 트레이딩 신호 스캔이 거래량을 필요로 하는데, 종가 수집과
    별도로 한 번 더 내려받으면 yfinance 호출이 두 배가 되므로 한 응답에서 같이 처리한다.
    """
    import yfinance as yf
    close_frames: list[pd.DataFrame] = []
    vol_frames:   list[pd.DataFrame] = []
    for i in range(0, len(tickers), batch_size):
        batch = tickers[i : i + batch_size]
        try:
            with _yf_sem:
                data = yf.download(
                    batch, period=period, progress=False,
                    auto_adjust=True, threads=False, **kwargs
                )
            if data.empty:
                continue
            if isinstance(data.columns, pd.MultiIndex):
                lvl0 = data.columns.get_level_values(0)
                if "Close"  in lvl0: close_frames.append(data["Close"])
                if "Volume" in lvl0: vol_frames.append(data["Volume"])
            else:
                # 단일 티커 응답 — 컬럼이 평면
                if "Close" in data.columns:
                    close_frames.append(data[["Close"]].rename(columns={"Close": batch[0]}))
                if "Volume" in data.columns:
                    vol_frames.append(data[["Volume"]].rename(columns={"Volume": batch[0]}))
        except Exception as e:
            logger.warning(f"OHLCV 배치 다운로드 실패 (sample: {batch[:3]}): {e}")
        if inter_batch_sleep > 0 and i + batch_size < len(tickers):
            time.sleep(inter_batch_sleep)
    close_df = pd.concat(close_frames, axis=1) if close_frames else pd.DataFrame()
    vol_df   = pd.concat(vol_frames,   axis=1) if vol_frames   else pd.DataFrame()
    return close_df, vol_df


# DB 는 최근 5년만 보관한다 (price_source.RETENTION_YEARS, 수집기가 매일 지운다).
# 그래서 5년보다 긴 기간은 전부 '보관된 전체' 와 같다.
#
# 예전에는 3y·7y·10y·max 가 이 표에 없어 기본값 800일로 떨어졌다. 최적화(3~10년),
# 자산곡선(max), 기술 차트(3y)가 긴 기간을 **요청해 놓고 830일만 읽고** 있었다 —
# 받기는 깊게 받고 읽기는 짧게 읽어 화면이 조용히 짧은 데이터로 계산됐다.
_PERIOD_DAYS: dict[str, int] = {
    "1d": 2, "5d": 10, "1mo": 40, "3mo": 100,
    "6mo": 200, "1y": 400, "2y": 800, "3y": 1170, "5y": 2000,
    "7y": 2000, "10y": 2000, "max": 2000,
}
_STALE_HOURS = 12   # 가격 이력 재수집 기준 (시간)


def _kr_settled_session():
    """한국의 마지막 **확정** 세션 — 오늘은 16:00 KST 뒤에만 든다.

    `market_data.last_session_for` 와 같은 함수(`market_calendar.last_settled_kr_session`)를
    부른다. 저장 가드·신선도 판정이 15:30(`last_completed_kr_session`)을 쓰는 동안, 15:30~16:00
    에 받은 야후 일봉(동시호가 전 값)이 그날 종가로 저장되고 22시간 동안 '최신' 으로 남았다 —
    운영 11-27 삼성전자 DB 178,800 · 공식 179,100 (2026-11-27 시세 검토 #1).
    """
    from backend.services.market_calendar import last_settled_kr_session
    return last_settled_kr_session()


def _written_before_kr_settle(price_date, written_at) -> bool:
    """그 세션의 행이 확정 시각(그날 16:00 KST) 전에 기록됐는가 — 동시호가 전 값일 수 있다.

    가드가 16:00 으로 바뀐 뒤에는 새로 생기지 않는다. 그 전에 15:30~16:00 사이에 저장된 행을
    `get_stale_tickers` 가 한 번 다시 받게 하는 데 쓴다 (다시 받으면 updated_at 이 새로 찍혀
    다시는 걸리지 않는다). 시각을 모르면 False — 다시 받을 근거가 없다.
    """
    if price_date is None or written_at is None:
        return False
    from backend.services.market_calendar import kr_settle_datetime
    if written_at.tzinfo is None:
        written_at = written_at.replace(tzinfo=timezone.utc)
    return written_at < kr_settle_datetime(price_date)


def _pre_settle_volume_sql(kr_tickers: list[str]) -> str:
    """`save_prices_to_db` upsert 의 조건식 — 덮어쓰는 기존 행이 한국 종목이고 그 세션 확정
    시각(그날 16:00 KST) **전에** 기록됐는가.

    그 행의 거래량은 동시호가 전 부분 값이다. 거래량 없이(`with_volume=False`, 예:
    `market_data._bg_refresh_tickers`) 종가만 고쳐 쓰면 COALESCE 가 옛 거래량을 남기고
    updated_at 은 16:00 뒤가 돼 어떤 신선도 검사도 그 행을 다시 잡지 않았다 (2026-11-27 검토 —
    다음 세션 수집까지 신호 스캔의 거래량 비율이 부분 값). 그때는 거래량을 비운다(NULL = 모름,
    §2.3) — `get_volume_stale_tickers` 가 그 날짜를 다시 받게 한다. 거래량을 같이 넘기면 그 값이 든다.
    """
    if not kr_tickers:
        return "FALSE"
    from backend.services.market_calendar import KR_SETTLE_AT
    # 문자열 리터럴로 넣는다 (작은따옴표는 두 번). execute_values 는 SQL 의 %s 하나만 자리로
    # 쓰므로 나머지 % 는 이스케이프한다.
    lit = ",".join("'" + str(t).replace("'", "''") + "'" for t in kr_tickers).replace("%", "%%")
    return (f"(market_prices.ticker = ANY(ARRAY[{lit}]::text[]) AND market_prices.updated_at < "
            f"((market_prices.price_date + TIME '{KR_SETTLE_AT.strftime('%H:%M')}') "
            f"AT TIME ZONE 'Asia/Seoul'))")


# 확정 전 기록 행의 재수집(`get_stale_tickers`) 시도 횟수 — (티커, 세션) → (시도 수, 마지막 시각).
# 다시 받아도 가드가 그 날짜를 받지 못하면(캘린더 구멍·그 세션 Close 가 NaN) updated_at 이
# 그대로라 매 수집·페이지 로드마다 같은 종목을 다시 받았다. 간격을 두 배씩 늘리고
# `_KR_REPAIR_MAX` 번 뒤에는 포기하고 경고를 남긴다. 프로세스 메모리다 — 인스턴스마다 따로
# 세지만 상한은 인스턴스 수 × `_KR_REPAIR_MAX` 로 묶인다.
_KR_REPAIR_MAX = 4
_KR_REPAIR_BACKOFF_SEC = 20 * 60      # 첫 재시도 간격 = 수집 주기. 그 뒤 두 배씩
_kr_repair_tries: dict[tuple, tuple[int, float]] = {}
_kr_repair_lock = threading.Lock()
_repair_clock = time.monotonic


def _kr_repair_due(ticker: str, day) -> bool:
    """확정 전 기록 행을 **지금** 다시 받아야 하는가 — 부르면 시도 한 번으로 센다."""
    key = (str(ticker), day)
    now = _repair_clock()
    with _kr_repair_lock:
        if len(_kr_repair_tries) > 5000:
            _kr_repair_tries.clear()
        n, last = _kr_repair_tries.get(key, (0, 0.0))
        if n >= _KR_REPAIR_MAX:
            return False
        if n and now - last < _KR_REPAIR_BACKOFF_SEC * (2 ** (n - 1)):
            return False
        n += 1
        _kr_repair_tries[key] = (n, now)
    if n >= _KR_REPAIR_MAX:
        logger.warning(
            "한국 %s %s 행이 확정(16:00 KST) 전에 기록된 채 남아 %d번째(마지막)로 다시 받는다 — "
            "이번에도 그대로면 이 프로세스는 더 받지 않는다. 그 날짜가 캘린더에서 빠졌거나 Close 가 "
            "비었을 수 있다 (동시호가 전 값이 남아 있을 수 있음)", ticker, day, n)
    return True


def period_to_days(period: str) -> int:
    return _PERIOD_DAYS.get(period, 800)


def get_price_bounds(tickers: list[str], recent_days: int = 20) -> Optional[dict[str, dict]]:
    """티커별 보관 범위와 최근 종가 — 증분 수집이 '어디서부터 받을지' 정하는 근거.

    {ticker: {"first": date, "last": date, "rows": n, "vol_rows": n, "recent": {date: close}}}.
    rows·vol_rows 는 보관된 전체 행 수와 그중 거래량이 있는 행 수다. DB 에 없는
    티커는 키가 없다. 조회 실패는 None (빈 dict 와 구별한다 — '없음' 이면 전체를
    받고, '모름' 이면 호출자가 판단한다).
    """
    if not is_available() or not tickers:
        return None
    since = date.today() - timedelta(days=recent_days)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT ticker, MIN(price_date), MAX(price_date),
                              COUNT(*), COUNT(volume)
                       FROM market_prices WHERE ticker = ANY(%s) GROUP BY ticker""",
                    (tickers,),
                )
                bounds = cur.fetchall()
                cur.execute(
                    """SELECT ticker, price_date, close_price FROM market_prices
                       WHERE ticker = ANY(%s) AND price_date >= %s""",
                    (tickers, since),
                )
                recent = cur.fetchall()
        out: dict[str, dict] = {t: {"first": f, "last": l, "rows": n, "vol_rows": v, "recent": {}}
                                for t, f, l, n, v in bounds}
        for t, d, c in recent:
            if t in out and c is not None:
                out[t]["recent"][d] = float(c)
        return out
    except Exception as e:
        logger.warning(f"DB get_price_bounds 실패: {e}")
        return None


def purge_old_prices(cutoff: date) -> Optional[int]:
    """cutoff 보다 오래된 market_prices 행을 지운다. 지운 행 수, 실패면 None.

    보관 기간(5년)을 넘긴 일봉은 어디에도 쓰지 않는다 — 화면·계산이 요청하는
    가장 긴 기간이 5년이다. 남겨 두면 표만 커지고 조회가 느려진다.
    """
    if not is_available():
        logger.warning("DB 미연결 — 오래된 일봉 정리를 건너뛴다")
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM market_prices WHERE price_date < %s", (cutoff,))
                n = cur.rowcount
        if n:
            logger.info("market_prices 보관 기간 정리: %s 이전 %d행 삭제", cutoff, n)
        return n
    except Exception as e:
        logger.warning(f"DB purge_old_prices 실패: {e}")
        return None


# ── market_prices (일별 종가) ──────────────────────────────────────────────────

def get_prices_from_db(
    tickers: list[str], period: str = "2y", fill: bool = True
) -> Optional[pd.DataFrame]:
    """DB → DatetimeIndex × ticker DataFrame. 데이터 없으면 None.

    fill=True  (기본) — 곡선·공분산 계산용. 누락 셀을 ffill 한다.
    fill=False        — **일변동률 계산 전용**. 실제 관측치만 남긴 희소 프레임.
                        pivot 인덱스는 요청한 티커들의 거래일 합집합이므로,
                        ffill 하면 24/7 자산 하나가 인덱스를 오늘까지 끌어와
                        미국 주식에 가짜 종가를 만들어낸다 (0% 변동률 버그의 원인).
    """
    if not is_available() or not tickers:
        return None
    days = period_to_days(period)
    since = date.today() - timedelta(days=days + 30)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT ticker, price_date, close_price
                       FROM market_prices
                       WHERE ticker = ANY(%s) AND price_date >= %s
                       ORDER BY price_date ASC""",
                    (tickers, since),
                )
                rows = cur.fetchall()
        if not rows:
            return None
        df = pd.DataFrame(rows, columns=["ticker", "date", "close"])
        df["date"] = pd.to_datetime(df["date"])
        # 중복 (ticker, date) 가 있으면 마지막 값 사용
        df = df.drop_duplicates(subset=["ticker", "date"], keep="last")
        pivot = df.pivot(index="date", columns="ticker", values="close")
        pivot.index.name = None
        pivot.columns.name = None
        # 티커마다 업데이트 주기가 달라 최신 행에 NaN이 생길 수 있음.
        # ffill로 마지막 유효 가격을 이월해 price=0 반환을 방지한다.
        if fill:
            pivot = pivot.ffill()
        return pivot
    except Exception as e:
        logger.warning(f"DB get_prices_from_db 실패: {e}")
        return None


def get_volume_from_db(
    tickers: list[str], period: str = "1y"
) -> Optional[pd.DataFrame]:
    """DB → DatetimeIndex × ticker 거래량 DataFrame. volume 이 있는 행만.

    ffill 하지 않는다 — 거래량은 0/결측의 의미가 달라 이월하면 왜곡된다.
    거래량이 아직 적재되지 않은 티커는 컬럼 자체가 빠진다.
    """
    if not is_available() or not tickers:
        return None
    days = period_to_days(period)
    since = date.today() - timedelta(days=days + 30)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT ticker, price_date, volume
                       FROM market_prices
                       WHERE ticker = ANY(%s) AND price_date >= %s AND volume IS NOT NULL
                       ORDER BY price_date ASC""",
                    (tickers, since),
                )
                rows = cur.fetchall()
        if not rows:
            return None
        df = pd.DataFrame(rows, columns=["ticker", "date", "volume"])
        df["date"] = pd.to_datetime(df["date"])
        df = df.drop_duplicates(subset=["ticker", "date"], keep="last")
        pivot = df.pivot(index="date", columns="ticker", values="volume")
        pivot.index.name = None
        pivot.columns.name = None
        return pivot
    except Exception as e:
        logger.warning(f"DB get_volume_from_db 실패: {e}")
        return None


def save_prices_to_db(df: pd.DataFrame, volume_df: Optional[pd.DataFrame] = None,
                      replace_tickers: Optional[list[str]] = None) -> int:
    """close_df (DatetimeIndex × tickers) → market_prices upsert.

    캘린더 가드: 각 티커가 따르는 증시 캘린더에 대해
      ① 비거래일(주말·공휴일) 행
      ② 아직 종가가 확정되지 않은 당일 행 — 장중 부분 봉
    은 저장하지 않는다. 미국은 NYSE 캘린더와 16:00 ET, 한국은 KRX 캘린더와
    16:00 KST 가 기준이다 (정규장은 15:30 에 닫히지만 야후 일봉은 동시호가 결과가 약
    20분 늦게 들어온다 — `_kr_settled_session`). 이 함수가 market_prices 의 **유일한 SQL 기록 지점**
    이므로, 어떤 호출자가 ffill 된 프레임을 넘기더라도 위조 종가가 영구 저장되지
    않는다.

    한국 종목도 가드해야 한다. .KS/.KQ 는 미국 캘린더를 따르지 않는다는 이유로
    가드를 통째로 건너뛰고 있었는데, 그러면 장중 09:00~15:30 에 수집한 부분 봉이
    그날의 확정 종가로 DB 에 박힌다.
    (암호화폐·환율·선물은 자기 캘린더로 24시간 거래되므로 그대로 저장한다.)

    volume_df 를 함께 주면 같은 (ticker, price_date) 행에 거래량을 붙인다. 종가와
    동일한 캘린더 가드를 통과한 행만 저장된다. 종가만 넘어온 호출은 기존 거래량을
    지우지 않는다 (COALESCE) — 그래서 거래량 없는 경로(_yf_download_batched)가
    같은 행을 덮어써도 손실이 없다.

    replace_tickers 를 주면 그 티커들의 **기존 행을 같은 트랜잭션에서 지운 뒤**
    넣는다. 배당·분할로 수정주가 전체가 바뀌었을 때 쓴다 — upsert 만 하면 새
    응답에 없는 옛 날짜(보관 기간 경계 등)가 옛 기준 가격으로 남아 한 계열 안에
    두 기준이 섞인다. 넣을 행이 하나도 없으면 지우지 않는다.
    """
    if df is None or df.empty:
        return 0
    if not is_available():
        # 조용히 0 을 돌려주면 "수집이 돌았는데 아무것도 안 남는" 상태가 된다
        # (ISSUES C). 호출마다 한 번 남긴다 — 수집 루프가 이걸 수백 번 부르면
        # 수백 줄이 찍히지만, 그게 곧 '한 건도 저장되지 않았다' 는 크기다.
        logger.warning("DB 미연결 — market_prices %d행×%d열 저장 안 됨", len(df), len(df.columns))
        return 0
    try:
        from psycopg2.extras import execute_values
        from backend.services.market_calendar import (
            is_us_trading_day, last_completed_session, uses_us_session_calendar,
            is_kr_trading_day, uses_kr_session_calendar,
        )

        us_cal   = {t: uses_us_session_calendar(str(t)) for t in df.columns}
        kr_cal   = {t: uses_kr_session_calendar(str(t)) for t in df.columns}
        last_ses = last_completed_session()
        # 한국 티커가 없으면 KRX 캘린더를 굳이 받아오지 않는다 (yfinance 호출 1회).
        # 15:30 이 아니라 16:00 — 그 사이의 같은 날 일봉은 동시호가 전 값이다 (_kr_settled_session).
        last_kr  = _kr_settled_session() if any(kr_cal.values()) else None

        def _vol_at(ticker, dt) -> "float | None":
            if volume_df is None or ticker not in volume_df.columns:
                return None
            try:
                v = volume_df.at[dt, ticker]
            except (KeyError, TypeError):
                return None
            if v is None or pd.isna(v):
                return None
            fv = float(v)
            return fv if fv >= 0 else None

        rows = []
        skipped = 0
        for dt, row in df.iterrows():
            d = dt.date() if hasattr(dt, "date") else dt
            day_is_session = is_us_trading_day(d)
            kr_is_session  = is_kr_trading_day(d) if last_kr is not None else False
            for ticker in df.columns:
                val = row.get(ticker)
                if val is None or pd.isna(val):
                    continue
                if us_cal[ticker]:
                    # 비거래일이거나, 아직 종가 미확정인 당일 → 저장 금지
                    if not day_is_session or d > last_ses:
                        skipped += 1
                        continue
                elif kr_cal[ticker]:
                    if not kr_is_session or d > last_kr:
                        skipped += 1
                        continue
                rows.append((str(ticker), d, float(val), _vol_at(ticker, dt)))
        if skipped:
            logger.debug(f"market_prices 캘린더 가드로 {skipped}개 셀 저장 스킵")
        if not rows:
            # 한 행도 안 남았다. 호출자가 이걸 '저장 성공' 과 구별할 수 있어야
            # 한다 — 예전에는 항상 None 을 돌려줘서, 캘린더 가드가 전 행을
            # 거부해도 호출자는 넘긴 열 수를 그대로 성공 개수로 보고했다.
            # 운영자는 HTTP 응답에서 있지 않은 진척을 봤고, 저장 0건이
            # 타임스탬프를 갱신해 '최신' 판정까지 갔다.
            if skipped:
                logger.warning(
                    "market_prices 저장 0건 — %d개 셀이 전부 캘린더 가드에 걸렸다 "
                    "(비거래일이거나 종가 미확정)", skipped)
            return 0
        # 배치 크기 제한 (너무 크면 DB 타임아웃)
        batch = 5000
        with get_conn() as conn:
            with conn.cursor() as cur:
                if replace_tickers:
                    keep = sorted({r[0] for r in rows} & {str(t) for t in replace_tickers})
                    if keep:
                        cur.execute("DELETE FROM market_prices WHERE ticker = ANY(%s)", (keep,))
                kr_names = {str(t) for t, is_kr in kr_cal.items() if is_kr}
                pre_settle = _pre_settle_volume_sql(sorted({r[0] for r in rows} & kr_names))
                for i in range(0, len(rows), batch):
                    execute_values(
                        cur,
                        f"""INSERT INTO market_prices(ticker, price_date, close_price, volume)
                           VALUES %s
                           ON CONFLICT(ticker, price_date) DO UPDATE
                           SET close_price=EXCLUDED.close_price,
                               volume=CASE
                                 WHEN EXCLUDED.volume IS NOT NULL THEN EXCLUDED.volume
                                 WHEN {pre_settle} THEN NULL
                                 ELSE market_prices.volume END,
                               updated_at=NOW()""",
                        rows[i:i + batch],
                    )
        logger.debug(f"market_prices 저장: {len(rows)}행")
        return len(rows)
    except Exception as e:
        logger.warning(f"DB save_prices_to_db 실패: {e}")
        return 0


def get_stale_tickers(tickers: list[str], max_age_hours: int = _STALE_HOURS) -> list[str]:
    """DB 캐시가 없거나 오래된 ticker 목록 반환.

    updated_at(마지막 '기록 시각')만 보면, 새 종가를 하나도 저장하지 못한
    페이지 로드도 신선도를 갱신해버려 오늘 종가가 영원히 DB에 못 들어온다.
    → 실제 보유 데이터의 최신 **날짜**(MAX(price_date))가 기대치에 도달했는지도 함께 본다.
    기대치는 캘린더별로 다르다: 미국 주식은 마지막 확정 거래일, 24시간 자산은 어제.

    한국 종목은 마지막 행이 그 세션의 확정 시각(16:00 KST) **전에** 기록됐으면 stale 이다
    (`_written_before_kr_settle`). 저장 가드가 15:30 이던 때 15:30~16:00 에 들어간 동시호가
    전 종가를 한 번 다시 받아 덮게 한다 — 시각으로만 가를 수 있다 (행에 '어느 값' 인지는 없다).
    """
    if not is_available():
        return list(tickers)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                # 마지막 행의 기록 시각은 (ticker, price_date) 키로 다시 붙인다 — ARRAY_AGG(ORDER BY)
                # 보다 싸다 (dev 1,116종목 실측 0.45s vs 0.8s, 옛 쿼리 0.4s).
                cur.execute(
                    """SELECT g.ticker, g.last_updated, g.last_date,
                              p.updated_at AS last_row_updated
                       FROM (SELECT ticker, MAX(updated_at) AS last_updated,
                                    MAX(price_date)  AS last_date
                             FROM market_prices
                             WHERE ticker = ANY(%s)
                             GROUP BY ticker) g
                       LEFT JOIN market_prices p
                              ON p.ticker = g.ticker AND p.price_date = g.last_date""",
                    (tickers,),
                )
                rows = cur.fetchall()
        if not rows:
            return list(tickers)

        from backend.services.market_calendar import (
            last_completed_session,
            uses_us_session_calendar, uses_kr_session_calendar,
        )
        us_expected = last_completed_session()
        # 한국 종목을 '어제' 기준으로 보면 안 된다. KRX 는 15:30 KST 에 닫히고 16:00 에는
        # 당일 종가가 확정돼 있다. 반대로 연휴 중에는 어제가 거래일이 아니라 영원히 미달로
        # 잡힌다. 15:30 이 아니라 16:00 — 저장 가드와 같은 기준이어야 15:30~16:00 에 '아직 안
        # 들어온 오늘' 을 매번 stale 로 보고 헛 수집하지 않는다 (_kr_settled_session).
        kr_expected = _kr_settled_session() if any(
            uses_kr_session_calendar(str(t)) for t in tickers
        ) else None
        # 24시간 자산은 어제까지 있으면 충분 (오늘 봉은 아직 진행 중)
        other_expected = date.today() - timedelta(days=1)

        now_utc = datetime.now(tz=timezone.utc)
        fresh: set[str] = set()
        for ticker, last_updated, last_date, last_row_updated in rows:
            if last_updated is None:
                continue
            if last_updated.tzinfo is None:
                last_updated = last_updated.replace(tzinfo=timezone.utc)
            age_h = (now_utc - last_updated).total_seconds() / 3600
            if age_h >= max_age_hours:
                continue
            if uses_us_session_calendar(ticker):
                expected = us_expected
            elif kr_expected is not None and uses_kr_session_calendar(ticker):
                expected = kr_expected
                # 확정 전에 저장된 마지막 행 — 동시호가 전 값일 수 있다 → 다시 받는다. 그 세션이
                # 아직 확정 전이면(last_date > expected) 지금 받아도 가드가 거부하니 16:00 뒤로 미룬다.
                if (last_date is not None and last_date <= expected
                        and _written_before_kr_settle(last_date, last_row_updated)
                        and _kr_repair_due(ticker, last_date)):
                    continue
            else:
                expected = other_expected
            if last_date is not None and last_date < expected:
                continue   # 기록 시각은 최신이지만 데이터 날짜가 뒤처짐 → stale
            fresh.add(ticker)
        return [t for t in tickers if t not in fresh]
    except Exception as e:
        logger.warning(f"DB get_stale_tickers 실패, 전체 stale 처리: {e}")
        return list(tickers)


def _expected_sessions(since: date, until: date, calendar: str) -> int:
    """[since, until] 구간의 예상 거래일 수.

    거래일 수는 시장마다 다르다. 같은 220일이라도 미국은 약 150일, 한국은
    약 146일이다 — 설·추석·광복절·개천절 등 한국 공휴일이 더 많다. 그래서
    '150행 이상'처럼 상수로 판정하면 한국 종목은 **영원히 미달**로 남아,
    이미 다 받아 둔 종목을 수집기가 매번 다시 내려받고 신호 스캔은 한 번도
    갱신되지 않는다. 실제 캘린더에서 세어 이 문제를 없앤다.
    """
    from backend.services.market_calendar import is_us_trading_day, is_kr_trading_day

    if calendar == "OTHER":
        return (until - since).days + 1     # 암호화폐·환율은 매일 거래

    check = is_kr_trading_day if calendar == "KR" else is_us_trading_day
    n, d = 0, since
    while d <= until:
        if check(d):
            n += 1
        d += timedelta(days=1)
    return n


def get_volume_stale_tickers(
    tickers: list[str], min_rows: int | None = None, lookback_days: int = 220
) -> list[str]:
    """거래량 이력이 부족한 티커 목록.

    - 최근 lookback_days 안의 non-null volume 행이 기대 거래일의 90% 미만 → stale
    - 최신 volume 날짜가 그 시장의 마지막 확정 세션보다 뒤처짐            → stale
    최초 배포 직후엔 전 종목이 여기 걸려 한 번만 백필된다. 이후엔 종가가 매일
    stale 이라 같은 다운로드에 거래량이 따라오므로 자연히 비게 된다.

    min_rows 를 주면 캘린더 계산 대신 그 값을 쓴다(테스트용). 기본값 None 일
    때는 시장별 거래일 수에서 자동으로 정한다 — 상수를 쓰면 거래일이 적은
    시장이 영구히 stale 로 남는다.
    """
    if not is_available() or not tickers:
        return list(tickers)
    since = date.today() - timedelta(days=lookback_days)
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT ticker,
                              COUNT(volume) AS vcount,
                              MAX(price_date) FILTER (WHERE volume IS NOT NULL) AS last_vol
                       FROM market_prices
                       WHERE ticker = ANY(%s) AND price_date >= %s
                       GROUP BY ticker""",
                    (tickers, since),
                )
                rows = cur.fetchall()
        from backend.services.market_calendar import (
            last_completed_session,
            uses_kr_session_calendar, uses_us_session_calendar,
        )
        have: dict[str, tuple] = {r[0]: (r[1], r[2]) for r in rows}

        def _calendar_of(ticker: str) -> str:
            if uses_us_session_calendar(ticker):
                return "US"
            return "KR" if uses_kr_session_calendar(ticker) else "OTHER"

        today = date.today()
        # 캘린더별 기준값은 티커마다 다시 계산하면 비싸다 (거래일을 하루씩 센다).
        # 이 목록에 실제로 등장하는 캘린더만 한 번씩 구해 재사용한다.
        needed = {_calendar_of(t) for t in tickers}
        floor: dict[str, int] = {
            cal: int(_expected_sessions(since, today, cal) * 0.9) if min_rows is None else min_rows
            for cal in needed
        }
        last_ok: dict[str, date] = {}
        for cal in needed:
            if cal == "US":
                last_ok[cal] = last_completed_session()
            elif cal == "KR":
                last_ok[cal] = _kr_settled_session()   # 16:00 — 저장 가드와 같은 기준
            else:
                last_ok[cal] = today - timedelta(days=1)

        stale: list[str] = []
        for t in tickers:
            rec = have.get(t)
            if rec is None:
                stale.append(t); continue
            cal = _calendar_of(t)
            vcount, last_vol = rec
            if (vcount or 0) < floor[cal] or last_vol is None or last_vol < last_ok[cal]:
                stale.append(t)
        return stale
    except Exception as e:
        logger.warning(f"DB get_volume_stale_tickers 실패, 전체 stale 처리: {e}")
        return list(tickers)


# ── market_snapshot (현재가) ───────────────────────────────────────────────────

def save_snapshot(snapshot: dict[str, dict]):
    """
    { ticker: {price, change_1d, change_1d_pct} } → market_snapshot upsert.
    """
    if not is_available() or not snapshot:
        return
    try:
        from psycopg2.extras import execute_values
        rows = [
            (t, v.get("price"), v.get("change_1d"), v.get("change_1d_pct"))
            for t, v in snapshot.items()
            if v.get("price") is not None
        ]
        if not rows:
            return
        with get_conn() as conn:
            with conn.cursor() as cur:
                execute_values(
                    cur,
                    """INSERT INTO market_snapshot(ticker, price, change_1d, change_1d_pct)
                       VALUES %s
                       ON CONFLICT(ticker) DO UPDATE
                       SET price=EXCLUDED.price,
                           change_1d=EXCLUDED.change_1d,
                           change_1d_pct=EXCLUDED.change_1d_pct,
                           updated_at=NOW()""",
                    rows,
                )
    except Exception as e:
        logger.warning(f"DB save_snapshot 실패: {e}")


def get_snapshot() -> dict[str, dict]:
    """market_snapshot 테이블에서 현재가 전체 조회."""
    if not is_available():
        return {}
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT ticker, price, change_1d, change_1d_pct, updated_at "
                    "FROM market_snapshot"
                )
                rows = cur.fetchall()
        return {
            r[0]: {
                "price":        r[1],
                "change_1d":    r[2],
                "change_1d_pct": r[3],
                "updated_at":   r[4].isoformat() if r[4] else None,
            }
            for r in rows
        }
    except Exception as e:
        logger.warning(f"DB get_snapshot 실패: {e}")
        return {}


def is_snapshot_fresh(max_age_seconds: int = 90) -> bool:
    """스냅샷이 max_age_seconds 이내에 갱신됐는지 확인."""
    if not is_available():
        return False
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT MAX(updated_at) FROM market_snapshot")
                row = cur.fetchone()
        if not row or row[0] is None:
            return False
        last = row[0]
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        return (datetime.now(tz=timezone.utc) - last).total_seconds() < max_age_seconds
    except Exception:
        return False


# ── common_cache (macro, doom_radar, sector 등) ───────────────────────────────

def save_common(cache_type: str, data: Any, ttl_seconds: int = 3600):
    """JSON 직렬화 가능한 공통 데이터를 DB에 저장."""
    if not is_available():
        return
    # 만료는 DB 시계로 — 읽는 쪽(get_common)이 `expires_at > NOW()` 로 비교한다. 인스턴스 시계로
    # 잡으면 둘 사이 어긋남(실측 0.7초)만큼 수명이 늘거나 준다 — 짧은 실패 표식(60초)에서 티가 난다.
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO common_cache(cache_type, data, updated_at, expires_at)
                       VALUES(%s,%s,NOW(),NOW() + make_interval(secs => %s))
                       ON CONFLICT(cache_type) DO UPDATE
                       SET data=EXCLUDED.data,
                           updated_at=NOW(),
                           expires_at=EXCLUDED.expires_at""",
                    (cache_type, json.dumps(data), float(ttl_seconds)),
                )
    except Exception as e:
        logger.warning(f"DB save_common({cache_type}) 실패: {e}")


def _decode_common(val: Any) -> Any:
    # jsonb 디코드는 한 곳이다 (db/jsonb.py — 풀린 값·원문 둘 다, 실패하면 원문 그대로).
    from backend.db.jsonb import decode_jsonb
    return decode_jsonb(val)


def get_common(cache_type: str) -> Optional[Any]:
    """만료되지 않은 공통 캐시 반환. 없거나 만료면 None."""
    if not is_available():
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT data FROM common_cache
                       WHERE cache_type=%s
                         AND (expires_at IS NULL OR expires_at > NOW())""",
                    (cache_type,),
                )
                row = cur.fetchone()
        if row is None or row[0] is None:
            return None
        return _decode_common(row[0])
    except Exception as e:
        logger.warning(f"DB get_common({cache_type}) 실패: {e}")
    return None


def get_common_entries(cache_types: list[str]) -> Optional[dict[str, tuple[Any, Optional[float]]]]:
    """여러 키를 한 번에: {키: (값, 남은 수명 초 | None=무기한)}. 만료·없는 키는 빠진다.

    DB 를 못 읽으면 None — '없음'(빈 dict)과 구별한다. services/shared_cache 가
    메모리 사본의 수명을 DB 의 남은 수명보다 길게 잡지 않으려고 쓴다.
    """
    if not cache_types:
        return {}
    if not is_available():
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT cache_type, data,
                              EXTRACT(EPOCH FROM (expires_at - NOW()))
                       FROM common_cache
                       WHERE cache_type = ANY(%s)
                         AND (expires_at IS NULL OR expires_at > NOW())""",
                    (list(cache_types),),
                )
                rows = cur.fetchall()
        return {r[0]: (_decode_common(r[1]), float(r[2]) if r[2] is not None else None)
                for r in rows if r[1] is not None}
    except Exception as e:
        logger.warning(f"DB get_common_entries({cache_types[:3]}) 실패: {e}")
        return None


def purge_expired_common(prefixes: list[str], grace_hours: float = 24) -> Optional[int]:
    """만료된 지 grace_hours 넘은 common_cache 행 중 이 접두사들만 지운다. 지운 수, 실패면 None.

    services/shared_cache 의 종목별 행(5년 종가·일봉 프레임 수십 KB)은 upsert 라 같은 키는
    덮이지만, 한 번 보고 다시 안 보는 종목의 행은 만료된 채 남는다. 접두사는 호출자가 정한
    목록뿐이다 (shared_cache.SHARED_PREFIXES + OTHER_CACHE_PREFIXES — 넣는 조건은 거기에).
    만료 없는 행(expires_at IS NULL)은 `<` 비교가 거짓이라 지우지 않는다.

    잠금: 지울 행을 키 순서로 잠그고, **남이 쥔 행은 건너뛴다**(SKIP LOCKED) — 같은 키를 지금
    다시 쓰는 요청(묶음 upsert 는 키 순서로 잠근다, 아래 주석)과 교착하거나 그것을 기다리지 않는다.
    건너뛴 행은 다음 정리 때 지운다.
    """
    if not is_available() or not prefixes:
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """WITH t AS (
                           SELECT cache_type FROM common_cache
                            WHERE expires_at < NOW() - make_interval(secs => %s)
                              AND left(cache_type, strpos(cache_type, ':')) = ANY(%s)
                            ORDER BY cache_type
                              FOR UPDATE SKIP LOCKED)
                       DELETE FROM common_cache AS c USING t WHERE c.cache_type = t.cache_type""",
                    (float(grace_hours) * 3600,
                     sorted({p if p.endswith(":") else p + ":" for p in prefixes})),
                )
                return cur.rowcount
    except Exception as e:
        logger.warning(f"DB purge_expired_common 실패: {e}")
        return None


# ── 받는 중 표식 (인스턴스 사이 단일 수집) ─────────────────────────────────────
#
# Cloud Run 인스턴스가 여럿이면 프로세스 안의 락으로는 같은 키를 동시에 받는 것을
# 못 막는다. common_cache 에 'lease:<키>' 행을 **문장 하나로** 잡는다 — 만료된 행만
# 덮어쓰는 조건부 upsert 라 동시에 둘이 와도 한쪽만 RETURNING 을 받는다. 세션·트랜잭션을
# 넘는 상태가 없어서 Neon pooler(PgBouncer 트랜잭션 모드)에서도 그대로 동작한다
# (advisory lock 은 세션 락이면 요청에 안 붙고, xact 락이면 받는 동안 트랜잭션을 쥐고
# 있어야 한다 — 외부 호출 몇 초 동안 커넥션을 붙잡는다).
# 잡은 쪽이 죽어도 ttl 이 지나면 다음 사람이 잡는다.

_LEASE_PREFIX = "lease:"


def try_lease(name: str, ttl_seconds: float, token: str) -> Optional[bool]:
    """True=잡았다 · False=다른 쪽이 쥐고 있다 · None=DB 를 못 써서 모른다."""
    if not is_available():
        return None
    # 만료 시각은 DB 시계로 잡는다 — 인스턴스 시계가 DB 와 1초쯤 어긋나 있어도(실측 0.7초)
    # 비교(expires_at <= NOW())가 같은 시계 위에서 이뤄지게.
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO common_cache(cache_type, data, updated_at, expires_at)
                       VALUES(%s, %s, NOW(), NOW() + make_interval(secs => %s))
                       ON CONFLICT(cache_type) DO UPDATE
                       SET data=EXCLUDED.data, updated_at=NOW(), expires_at=EXCLUDED.expires_at
                       WHERE common_cache.expires_at IS NOT NULL
                         AND common_cache.expires_at <= NOW()
                       RETURNING cache_type""",
                    (_LEASE_PREFIX + name, json.dumps(token), float(ttl_seconds)),
                )
                return cur.fetchone() is not None
    except Exception as e:
        logger.warning(f"DB try_lease({name}) 실패: {e}")
        return None


def release_lease(name: str, token: str) -> None:
    """자기가 잡은 표식만 지운다 (ttl 이 지나 남이 다시 잡은 표식은 건드리지 않는다)."""
    if not is_available():
        return
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM common_cache WHERE cache_type=%s AND data = %s::jsonb",
                    (_LEASE_PREFIX + name, json.dumps(token)),
                )
    except Exception as e:
        logger.warning(f"DB release_lease({name}) 실패 — ttl 이 지나면 풀린다: {e}")


# ── 여러 키를 문장 하나로 (뉴스·실적처럼 종목 수만큼 펼쳐지는 경로) ──────────────────
#
# 키마다 get_conn() 을 따로 열면 펼친 폭(12·8)만큼 커넥션이 동시에 열리고, 풀이 minconn(2)
# 넘게 돌려받은 커넥션은 닫으므로 거의 매번 Neon pooler 에 새 TLS 연결을 맺었다 (실측: 종목
# 20개 뉴스 한 번에 DB 92회·새 연결 65개). 읽기·표식·쓰기·해제를 각각 한 문장으로 묶는다.
#
# **여러 행을 잠그는 문장은 전부 키 순서로 잠근다.** `ON CONFLICT DO UPDATE` 는 충돌한 행을
# (WHERE 가 거짓이어도) 입력 순서대로 잠그고, UPDATE·DELETE 는 스캔 순서대로 잠근다. 키 순서는
# 호출자(보유 종목 순서 = 사용자마다 다르다)가 정하므로, 겹치는 키를 반대 순서로 가진 두 인스턴스가
# 서로를 기다렸다 (실측 2026-11-27: 20키 묶음 두 개를 정·역순으로 동시에 40번 → `deadlock detected`
# 2건, 그 묶음의 값이 통째로 저장되지 않았다). 입력은 파이썬에서 정렬하고 SQL 은 ORDER BY 로 한 번 더
# 못박는다 — unnest 순서를 플래너가 지킨다는 보장에 기대지 않으려고. UPDATE·DELETE 는 ORDER BY 가
# 없으므로 `SELECT … ORDER BY … FOR UPDATE` 로 먼저 잠근다. (db/ai_view_cache.save_ai_views 와 같은 규칙.)

def try_lease_many(names: list[str], ttl_seconds: float, token: str) -> Optional[set[str]]:
    """try_lease 의 여러 키 판. 잡은 키 집합 · None=DB 를 못 써서 모른다."""
    names = sorted(set(names))      # 같은 키가 두 번이면 ON CONFLICT 가 문장째 실패한다 · 잠금 순서
    if not names:
        return set()
    if not is_available():
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO common_cache(cache_type, data, updated_at, expires_at)
                       SELECT k, %s::jsonb, NOW(), NOW() + make_interval(secs => %s)
                       FROM unnest(%s::text[]) AS k
                       ORDER BY k
                       ON CONFLICT(cache_type) DO UPDATE
                       SET data=EXCLUDED.data, updated_at=NOW(), expires_at=EXCLUDED.expires_at
                       WHERE common_cache.expires_at IS NOT NULL
                         AND common_cache.expires_at <= NOW()
                       RETURNING cache_type""",
                    (json.dumps(token), float(ttl_seconds), [_LEASE_PREFIX + n for n in names]),
                )
                return {r[0][len(_LEASE_PREFIX):] for r in cur.fetchall()}
    except Exception as e:
        logger.warning(f"DB try_lease_many({names[:3]}…{len(names)}개) 실패: {e}")
        return None


def renew_leases(pairs: list[tuple[str, str]], ttl_seconds: float) -> Optional[int]:
    """[(키, 토큰)] 중 아직 자기 것인 표식의 만료를 지금+ttl 로 민다 (받는 동안의 심장박동).
    늘린 수, 실패면 None. 남이 다시 잡은 표식(토큰이 다르다)은 건드리지 않는다."""
    pairs = sorted(set(pairs))      # 잠금 순서 (위 주석)
    if not pairs:
        return 0
    if not is_available():
        return None
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """WITH t AS (
                           SELECT c.cache_type
                             FROM common_cache AS c
                             JOIN unnest(%s::text[], %s::text[]) AS v(k, tok)
                               ON c.cache_type = v.k AND c.data = v.tok::jsonb
                            ORDER BY c.cache_type
                              FOR UPDATE OF c)
                       UPDATE common_cache AS c
                       SET expires_at = NOW() + make_interval(secs => %s), updated_at = NOW()
                       FROM t
                       WHERE c.cache_type = t.cache_type""",
                    ([_LEASE_PREFIX + k for k, _ in pairs], [json.dumps(t) for _, t in pairs],
                     float(ttl_seconds)),
                )
                return cur.rowcount
    except Exception as e:
        logger.warning(f"DB renew_leases({len(pairs)}개) 실패 — 받는 동안 표식이 만료될 수 있다: {e}")
        return None


def _delete_leases(cur, names: list[str], token: str) -> None:
    """자기 토큰의 표식만 — 키 순서로 잠근 뒤 지운다 (위 주석)."""
    cur.execute(
        """WITH t AS (
               SELECT cache_type FROM common_cache
                WHERE cache_type = ANY(%s) AND data = %s::jsonb
                ORDER BY cache_type
                  FOR UPDATE)
           DELETE FROM common_cache AS c USING t WHERE c.cache_type = t.cache_type""",
        ([_LEASE_PREFIX + n for n in names], json.dumps(token)),
    )


def release_leases(names: list[str], token: str) -> None:
    """release_lease 의 여러 키 판 (자기 토큰의 표식만)."""
    names = sorted(set(names))
    if not names or not is_available():
        return
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                _delete_leases(cur, names, token)
    except Exception as e:
        logger.warning(f"DB release_leases({len(names)}개) 실패 — ttl 이 지나면 풀린다: {e}")


def _last_rows(rows: list[tuple[str, Any, float]]) -> dict[str, tuple[Any, float]]:
    """같은 키는 마지막 것 (같은 키가 두 번이면 ON CONFLICT 가 문장째 실패한다). 키 순서로."""
    last: dict[str, tuple[Any, float]] = {}
    for key, data, ttl in rows:
        last[key] = (data, ttl)
    return {k: last[k] for k in sorted(last)}


def _upsert_rows(cur, last: dict[str, tuple[Any, float]]) -> None:
    keys = list(last)
    cur.execute(
        """INSERT INTO common_cache(cache_type, data, updated_at, expires_at)
           SELECT v.k, v.d::jsonb, NOW(), NOW() + make_interval(secs => v.t)
           FROM unnest(%s::text[], %s::text[], %s::float8[]) AS v(k, d, t)
           ORDER BY v.k
           ON CONFLICT(cache_type) DO UPDATE
           SET data=EXCLUDED.data,
               updated_at=NOW(),
               expires_at=EXCLUDED.expires_at""",
        (keys, [json.dumps(last[k][0]) for k in keys], [float(last[k][1]) for k in keys]),
    )


def save_common_many(rows: list[tuple[str, Any, float]]) -> bool:
    """save_common 의 여러 키 판: [(키, JSON 값, ttl 초)]. 같은 키는 마지막 것. 썼으면 True."""
    last = _last_rows(rows)
    if not last:
        return True
    if not is_available():
        return False
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                _upsert_rows(cur, last)
        return True
    except Exception as e:
        logger.warning(f"DB save_common_many({list(last)[:3]}…{len(last)}개) 실패: {e}")
        return False


def save_and_release(rows: list[tuple[str, Any, float]], names: list[str], token: str) -> bool:
    """값 쓰기 + 자기 표식 해제를 **한 트랜잭션**(커넥션 한 번)으로. 값을 썼으면 True.

    services/shared_cache 의 묶음이 키 하나를 끝낼 때마다 부른다. 한 트랜잭션이라 기다리는 쪽은
    '표식은 사라졌는데 값은 아직' 인 순간을 보지 않는다 (보면 값이 없는 줄 알고 직접 받는다).
    잠금은 값 행들(키 순서) → 표식 행들(키 순서) 순이다. 표식을 먼저 잠그고 값을 잠그는 문장은
    없다 (try_lease_many 는 표식만, save_common_many 는 값만).
    값 쓰기가 실패하면 표식은 따로 푼다 — 같이 되돌리면 기다리는 쪽이 표식 수명만큼 더 기다린다.
    """
    last = _last_rows(rows)
    names = sorted(set(names))
    if not last and not names:
        return True
    if not is_available():
        return not last
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                if last:
                    _upsert_rows(cur, last)
                if names:
                    _delete_leases(cur, names, token)
        return True
    except Exception as e:
        logger.warning(f"DB save_and_release(값 {list(last)[:3]}…{len(last)}개, 표식 {len(names)}개) "
                       f"실패 — 표식만 따로 푼다: {e}")
        if names:
            release_leases(names, token)
        return False


# ── 스타트업 프리패치 ──────────────────────────────────────────────────────────

def prefetch_tickers(tickers: list[str], period: str = "2y"):
    """
    stale 티커를 yfinance 에서 수집해 DB 저장.
    스타트업 또는 12시간 주기 백그라운드 작업에서 호출.
    """
    import yfinance as yf

    stale = get_stale_tickers(tickers, max_age_hours=_STALE_HOURS)
    if not stale:
        logger.info(f"prefetch: 모든 {len(tickers)}개 티커 신선 — 스킵")
        return

    logger.info(f"prefetch: {len(stale)}/{len(tickers)}개 티커 yfinance 수집 (배치 50)")
    try:
        import logging as _logging
        _yf_log = _logging.getLogger("yfinance")
        _prev_level = _yf_log.level
        _yf_log.setLevel(_logging.CRITICAL)
        try:
            close_df = _yf_download_batched(stale, period=period)
        finally:
            _yf_log.setLevel(_prev_level)

        if close_df.empty:
            logger.warning("prefetch: yfinance 빈 응답")
            return
        # ffill 금지: ALWAYS_FETCH 는 미국 주식 + 암호화폐 + 환율 + 해외 지수를
        # 한 배치로 받으므로 인덱스가 모든 캘린더의 합집합이 된다. 여기서 ffill 하면
        # 미국 주식이 거래하지 않은 날짜에 전일 종가가 복제돼 DB에 영구 저장된다.
        close_df = close_df.dropna(axis=1, how="all")
        if not close_df.empty:
            save_prices_to_db(close_df)
            logger.info(f"prefetch 완료: {close_df.shape[1]}개 티커 저장")
    except Exception as e:
        logger.warning(f"prefetch yfinance 실패: {e}")
