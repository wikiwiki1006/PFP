"""
services/shared_cache.py
────────────────────────
**모든 사용자에게 같은 데이터**(종목 재무·최근 일봉·5년 종가·뉴스·실적·거시지표 …)를
외부 API(FMP·yfinance·FRED·ECOS·네이버)에서 키마다 **한 번만** 받아 DB 에 두고,
그 뒤의 요청은 — 어느 사용자든, 어느 Cloud Run 인스턴스든 — DB 를 읽게 한다.

예전에는 이 데이터 대부분이 프로세스 메모리(market_data._cache)에만 있었다.
Cloud Run 은 인스턴스를 늘리므로 인스턴스마다, 재시작마다 같은 것을 다시 받았고,
같은 키를 동시에 여는 요청 N 개가 N 번 받았다 (yfinance 는 IP 단위로 막히고 FMP
Starter 는 키 하나의 분당 한도를 인스턴스가 나눠 쓴다 — CLAUDE.md §3).

조회 순서 (`get_or_fetch`):
  ① 프로세스 메모리 (market_data._cache — 수명은 DB 의 남은 수명을 넘지 않는다)
  ② DB common_cache (값 · 또는 짧게 남긴 실패 표식 '<키>::neg')
  ③ 키 단위 단일 수집 — 같은 프로세스의 동시 요청은 한 스레드만 받고 나머지는 그 결과를
     기다린다. 다른 인스턴스와는 common_cache 의 'lease:<키>' 표식(market_cache.try_lease)
     으로 가른다 — 표식을 못 잡은 쪽은 잠깐 DB 에 값이 생기기를 기다린다.
  ④ 출처 호출 → 성공이면 메모리 + DB 에 ttl 로, **실패면 짧은 neg_ttl 로만** 남긴다.

실패는 값으로 저장하지 않는다 (§2.3). `fetch()` 가 None 을 주거나 예외를 올리면 '실패' 다 —
호출자는 None 을 받고, 같은 키는 neg_ttl(기본 60초) 동안 출처를 다시 부르지 않는다
(레이트리밋에 걸린 출처를 사용자 수만큼 두드리지 않으려고). ttl 동안 박히지 않는다.
일부만 실패한 값(행은 그리되 한 칸이 빈 것)은 호출자가 `ttl_of` 로 짧은 수명을 준다.

DB 를 못 쓰면(로컬·테스트·장애) ①·③(프로세스 안)만으로 동작한다 — 비용 절감 장치라서
'닫히지' 않고 열린다: 막으면 시세 화면 전체가 멈춘다. 그 사실은 market_cache 가 로그로 남긴다.

개인 데이터를 여기 넣지 않는다 (§2.2) — 키는 종목·시장·기간처럼 모두에게 같은 것만.
여기 값은 market_prices 가 아니다 — 장중 부분 봉이 들어 있어도 ttl 뒤에 사라진다 (§2.6 의
'위조 종가 영구 저장' 은 save_prices_to_db 한 곳이 막는다).
"""
from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from datetime import date, datetime
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

NEG_SUFFIX = "::neg"
_MEM_PREFIX = "shared:"

# 다른 인스턴스가 받는 중일 때 기다리는 동안 DB 를 다시 보는 간격.
_POLL_INTERVAL = 0.5


class _Negative:
    """메모리에 넣는 '최근에 실패했다' 표식 (None 은 메모리 캐시에서 '없음' 이라 못 쓴다)."""
    __slots__ = ()


_NEG = _Negative()

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_MAX_LOCKS = 4096

# 시험이 출처 호출 수를 세려고 쓰는 계측 — 운영 동작에는 영향이 없다.
stats = {"fetch": 0, "db_hit": 0, "mem_hit": 0, "neg_hit": 0, "waited": 0}


def ticker_market(ticker: str) -> str:
    """키에 넣을 시장 — 화면 시장이 아니라 **티커**로 정한다 (§2.4 와 같은 원칙)."""
    t = str(ticker).upper()
    return "KR" if t.endswith((".KS", ".KQ")) or t in ("^KS11", "^KQ11", "^KS200") else "US"


def json_safe(obj: Any) -> Any:
    """JSONB 에 넣을 수 있는 모양으로. NaN·inf 는 None (Postgres JSONB 는 NaN 을 거부한다),
    numpy 스칼라는 파이썬 값, 날짜는 ISO 문자열, 튜플은 리스트, dict 키는 문자열."""
    if obj is None or isinstance(obj, (bool, str)):
        return obj
    if isinstance(obj, int):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    item = getattr(obj, "item", None)            # numpy 스칼라
    if callable(item):
        try:
            return json_safe(item())
        except Exception:
            pass
    iso = getattr(obj, "isoformat", None)        # pd.Timestamp
    if callable(iso):
        return iso()
    return str(obj)


def _key_lock(key: str) -> threading.Lock:
    with _locks_guard:
        lk = _locks.get(key)
        if lk is None:
            if len(_locks) >= _MAX_LOCKS:
                for k in [k for k, v in _locks.items() if not v.locked()][: _MAX_LOCKS // 2]:
                    _locks.pop(k, None)
            lk = _locks[key] = threading.Lock()
        return lk


def _mem_get(key: str, mem_ttl: float):
    from backend.services.market_data import _cache_get
    return _cache_get(_MEM_PREFIX + key, int(math.ceil(mem_ttl)))


def _mem_put(key: str, val: Any, max_age: float) -> None:
    from backend.services.market_data import _cache_put
    _cache_put(_MEM_PREFIX + key, val, max_age=max(0.0, max_age))


def forget(key: str) -> None:
    """이 프로세스의 메모리 사본만 지운다 (DB 는 ttl 로 만료된다)."""
    from backend.services.market_data import _cache, _cache_lock
    with _cache_lock:
        _cache.pop(_MEM_PREFIX + key, None)


def peek(key: str, *, mem_ttl: float, decode: Optional[Callable] = None) -> tuple[bool, Any]:
    """출처를 부르지 않고 본다. (찾았나, 값). 최근 실패 표식이면 (True, None)."""
    hit = _mem_get(key, mem_ttl)
    if hit is not None:
        if hit is _NEG:
            stats["neg_hit"] += 1
            return True, None
        stats["mem_hit"] += 1
        return True, hit
    return _from_db(key, mem_ttl=mem_ttl, decode=decode)


def _from_db(key: str, *, mem_ttl: float, decode: Optional[Callable]) -> tuple[bool, Any]:
    from backend.db.market_cache import get_common_entries
    rows = get_common_entries([key, key + NEG_SUFFIX])
    if not rows:
        return False, None
    if key in rows:
        data, left = rows[key]
        try:
            val = decode(data) if decode is not None else data
        except Exception:
            # 모양이 바뀐 옛 값 — 없는 것으로 보고 다시 받는다 (키 버전을 올리는 게 원칙).
            logger.warning("공용 캐시 값을 읽지 못했다 (%s) — 다시 받는다", key, exc_info=True)
            return False, None
        if val is None:
            return False, None
        _mem_put(key, val, mem_ttl if left is None else min(mem_ttl, left))
        stats["db_hit"] += 1
        return True, val
    if key + NEG_SUFFIX in rows:
        _, left = rows[key + NEG_SUFFIX]
        _mem_put(key, _NEG, left if left is not None else 30.0)
        stats["neg_hit"] += 1
        return True, None
    return False, None


def store(key: str, val: Any, *, ttl: float, mem_ttl: Optional[float] = None,
          encode: Optional[Callable] = None) -> None:
    """성공한 값을 메모리 + DB 에 둔다."""
    from backend.db.market_cache import save_common
    mt = ttl if mem_ttl is None else min(mem_ttl, ttl)
    _mem_put(key, val, mt)
    try:
        data = encode(val) if encode is not None else val
    except Exception:
        logger.warning("공용 캐시에 넣을 모양으로 바꾸지 못했다 (%s) — 이 프로세스 메모리에만 둔다",
                       key, exc_info=True)
        return
    save_common(key, json_safe(data), ttl_seconds=max(1, int(ttl)))


def store_failure(key: str, *, neg_ttl: float) -> None:
    """실패를 **짧게만** 기억한다 — 메모리 + DB '<키>::neg'. 값 자리는 건드리지 않는다."""
    from backend.db.market_cache import save_common
    if neg_ttl <= 0:
        return
    _mem_put(key, _NEG, neg_ttl)
    save_common(key + NEG_SUFFIX, True, ttl_seconds=max(1, int(neg_ttl)))


def get_or_fetch(
    key: str,
    fetch: Callable[[], Any],
    *,
    ttl: float,
    neg_ttl: float = 60,
    mem_ttl: Optional[float] = None,
    ttl_of: Optional[Callable[[Any], float]] = None,
    encode: Optional[Callable[[Any], Any]] = None,
    decode: Optional[Callable[[Any], Any]] = None,
    lease_seconds: float = 30,
    wait_seconds: Optional[float] = None,
    label: str = "",
) -> Any:
    """공용 데이터 하나. 값 또는 None(받지 못함 — 이미 로그를 남겼다).

    fetch      출처를 부른다. None 이나 예외 = 실패.
    ttl        성공한 값의 수명(초). ttl_of(값) 를 주면 값마다 정한다 (일부 실패 → 짧게).
    neg_ttl    실패를 기억하는 시간. 이 동안 같은 키는 출처를 부르지 않고 None.
    mem_ttl    메모리 사본의 수명 상한 (기본 ttl — 언제나 DB 의 남은 수명 이하).
    encode/decode  DB(JSON) 모양으로 바꾸기 — DataFrame·Series 처럼 JSON 이 아닌 값.
    ttl <= 0   캐시를 거치지 않고 바로 받는다 (수집기의 강제 갱신).
    """
    if ttl <= 0:
        try:
            return fetch()
        except Exception:
            logger.warning("공용 데이터 조회 실패 (%s)", label or key, exc_info=True)
            return None
    mt = ttl if mem_ttl is None else min(mem_ttl, ttl)
    found, val = peek(key, mem_ttl=mt, decode=decode)
    if found:
        return val

    wait = lease_seconds if wait_seconds is None else wait_seconds
    lk = _key_lock(key)
    if not lk.acquire(timeout=wait):
        # 같은 프로세스의 다른 요청이 wait 초 넘게 받고 있다 — 출처가 심하게 느리다.
        # 여기서 또 부르면 느린 출처에 요청만 쌓인다. 이번 응답은 '받지 못함' 이다.
        found, val = peek(key, mem_ttl=mt, decode=decode)
        if found:
            return val
        logger.warning("공용 데이터를 다른 요청이 %.0f초째 받고 있다 (%s) — 이번 응답은 비워 둔다",
                       wait, label or key)
        return None
    try:
        # 기다리는 동안 앞선 요청이 채웠을 수 있다.
        found, val = peek(key, mem_ttl=mt, decode=decode)
        if found:
            stats["waited"] += 1
            return val

        from backend.db import ambient_connection
        from backend.db.market_cache import release_lease, try_lease
        token = uuid.uuid4().hex
        # 열린 트랜잭션 안이면 표식이 커밋 전까지 남에게 안 보인다 — 잡지 않는다.
        leased = try_lease(key, lease_seconds, token) if ambient_connection() is None else None
        if leased is False:
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                time.sleep(_POLL_INTERVAL)
                found, val = _from_db(key, mem_ttl=mt, decode=decode)
                if found:
                    stats["waited"] += 1
                    return val
            logger.info("다른 인스턴스가 받는 공용 데이터가 %.0f초 안에 안 들어왔다 (%s) — 직접 받는다",
                        wait, label or key)
        try:
            return _fetch_and_store(key, fetch, ttl=ttl, neg_ttl=neg_ttl, mem_ttl=mem_ttl,
                                    ttl_of=ttl_of, encode=encode, label=label)
        finally:
            if leased:
                release_lease(key, token)
    finally:
        lk.release()


def _fetch_and_store(key, fetch, *, ttl, neg_ttl, mem_ttl, ttl_of, encode, label):
    stats["fetch"] += 1
    try:
        val = fetch()
    except Exception:
        logger.warning("공용 데이터 조회 실패 (%s) — %.0f초 동안 다시 부르지 않는다",
                       label or key, neg_ttl, exc_info=True)
        val = None
    else:
        if val is None:
            logger.warning("공용 데이터를 받지 못했다 (%s) — %.0f초 동안 다시 부르지 않는다",
                           label or key, neg_ttl)
    if val is None:
        store_failure(key, neg_ttl=neg_ttl)
        return None
    life = ttl
    if ttl_of is not None:
        try:
            life = float(ttl_of(val))
        except Exception:
            logger.warning("ttl_of 실패 (%s) — 기본 ttl 을 쓴다", label or key, exc_info=True)
    if life <= 0:
        return val                       # 호출자가 '저장하지 말라' 고 했다
    store(key, val, ttl=life, mem_ttl=mem_ttl, encode=encode)
    return val


# ── DataFrame / Series 모양 바꾸기 ────────────────────────────────────────────

def encode_series(s) -> "list | None":
    """날짜 인덱스 Series → [["YYYY-MM-DD", 값], …] (NaN 은 뺀다). None 은 None."""
    if s is None:
        return None
    out = []
    for ix, v in s.items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            out.append([ix.strftime("%Y-%m-%d"), f])
    return out


def decode_series(rows) -> "Any":
    import pandas as pd
    if rows is None:
        return None
    if not rows:
        return pd.Series(dtype=float)
    return pd.Series([float(v) for _, v in rows], index=pd.to_datetime([d for d, _ in rows]),
                     dtype=float)


def encode_frame(df) -> "dict | None":
    """날짜 인덱스 DataFrame → {"index": [...], "columns": [...], "data": [[...]]} (NaN=None)."""
    if df is None:
        return None
    import pandas as pd
    df = df[[c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]]   # 숫자 열만
    return {
        "index": [ix.strftime("%Y-%m-%d") for ix in df.index],
        "columns": [str(c) for c in df.columns],
        "data": [[(float(v) if v is not None and v == v else None) for v in row]
                 for row in df.itertuples(index=False, name=None)],
    }


def decode_frame(d) -> "Any":
    import pandas as pd
    if d is None:
        return None
    df = pd.DataFrame(d.get("data") or [], columns=d.get("columns") or [],
                      index=pd.to_datetime(d.get("index") or []), dtype=float)
    return df
