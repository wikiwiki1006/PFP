"""
services/shared_cache.py
────────────────────────
**모든 사용자에게 같은 데이터**(종목 재무·최근 일봉·5년 종가·뉴스·실적·거시지표 …)를
외부 API(FMP·yfinance·FRED·ECOS·Open DART·공공데이터포털·네이버 뉴스)에서 키마다 **한 번만** 받아 DB 에 두고,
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
     으로 가른다 — 표식을 못 잡은 쪽은 잠깐 DB 에 값이 생기기를 기다린다. 표식은 짧고
     (LEASE_SECONDS) 받는 동안 심장박동이 민다 — 죽은 쪽의 표식은 금방 풀리고, 표식이
     값 없이 사라지면 기다리던 쪽이 바로 잡는다.
  종목 수만큼 펼쳐지는 경로(뉴스·실적)는 `get_or_fetch_many` — 읽기·표식·기다림은 키마다가
  아니라 묶음마다 한 문장씩, 쓰기·해제는 키가 끝나는 대로(끝난 키끼리 묶어서) 한다.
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


def _mem_lookup(key: str, mem_ttl: float) -> tuple[bool, Any]:
    """메모리만 본다. (찾았나, 값). 최근 실패 표식이면 (True, None)."""
    hit = _mem_get(key, mem_ttl)
    if hit is None:
        return False, None
    if hit is _NEG:
        stats["neg_hit"] += 1
        return True, None
    stats["mem_hit"] += 1
    return True, hit


def peek(key: str, *, mem_ttl: float, decode: Optional[Callable] = None) -> tuple[bool, Any]:
    """출처를 부르지 않고 본다. (찾았나, 값). 최근 실패 표식이면 (True, None)."""
    found, val = _mem_lookup(key, mem_ttl)
    if found:
        return True, val
    return _from_db(key, mem_ttl=mem_ttl, decode=decode)


def peek_many(keys: list[str], *, mem_ttl: float,
              decode: Optional[Callable] = None) -> dict[str, tuple[bool, Any]]:
    """peek 의 여러 키 판 — 메모리에 없는 키만 DB 한 문장으로. {키: (찾았나, 값)}.

    키마다 작은 값(번역 제목처럼)이 많을 때 쓴다. DB 를 못 읽으면 메모리에 없는 키는 (False, None)
    — '없음' 으로 보고 호출자가 출처로 간다."""
    out: dict[str, tuple[bool, Any]] = {}
    misses: list[str] = []
    for k in dict.fromkeys(keys):
        found, val = _mem_lookup(k, mem_ttl)
        if found:
            out[k] = (True, val)
        else:
            misses.append(k)
    if misses:
        from backend.db.market_cache import get_common_entries
        rows = get_common_entries(misses + [k + NEG_SUFFIX for k in misses])
        for k in misses:
            out[k] = _resolve(k, rows, mem_ttl=mem_ttl, decode=decode) if rows else (False, None)
    return out


def store_many(vals: dict[str, Any], *, ttl: float, mem_ttl: Optional[float] = None) -> bool:
    """store 의 여러 키 판 — 메모리 + DB 한 문장. 값은 JSON 그대로 쓸 수 있는 것만. DB 에 썼으면 True.

    DB 쓰기가 실패해도 메모리 사본은 남는다 (그 프로세스에서는 다시 받지 않는다) — 경고만 남긴다."""
    from backend.db.market_cache import save_common_many
    if not vals:
        return True
    mt = ttl if mem_ttl is None else min(mem_ttl, ttl)
    rows = []
    for k, v in vals.items():
        _mem_put(k, v, mt)
        rows.append((k, json_safe(v), max(1, int(ttl))))
    ok = save_common_many(rows)
    if not ok:
        logger.warning("공용 캐시 %d키를 DB 에 쓰지 못했다 — 이 프로세스 메모리에만 둔다 (%s …)",
                       len(rows), rows[0][0])
    _maybe_purge()
    return ok


def store_failure_many(keys: list[str], *, neg_ttl: float) -> None:
    """store_failure 의 여러 키 판 — 실패 표식 '<키>::neg' 를 한 문장으로 (짧게만)."""
    from backend.db.market_cache import save_common_many
    if neg_ttl <= 0 or not keys:
        return
    for k in keys:
        _mem_put(k, _NEG, neg_ttl)
    if not save_common_many([(k + NEG_SUFFIX, True, max(1, int(neg_ttl))) for k in keys]):
        logger.warning("공용 캐시 실패 표식 %d개를 DB 에 쓰지 못했다 (%s …)", len(keys), keys[0])


def _from_db(key: str, *, mem_ttl: float, decode: Optional[Callable]) -> tuple[bool, Any]:
    from backend.db.market_cache import get_common_entries
    rows = get_common_entries([key, key + NEG_SUFFIX])
    if not rows:
        return False, None
    return _resolve(key, rows, mem_ttl=mem_ttl, decode=decode)


def _resolve(key: str, rows: dict, *, mem_ttl: float, decode: Optional[Callable]) -> tuple[bool, Any]:
    """get_common_entries 의 결과에서 한 키를 읽어 메모리에 둔다. (찾았나, 값)."""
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
          encode: Optional[Callable] = None, _batch: "Optional[_Batch]" = None) -> None:
    """성공한 값을 메모리 + DB 에 둔다 (_batch 면 DB 쓰기는 그 키가 끝날 때 _Batch.finish 가)."""
    from backend.db.market_cache import save_common
    mt = ttl if mem_ttl is None else min(mem_ttl, ttl)
    _mem_put(key, val, mt)
    try:
        data = json_safe(encode(val) if encode is not None else val)
    except Exception:
        logger.warning("공용 캐시에 넣을 모양으로 바꾸지 못했다 (%s) — 이 프로세스 메모리에만 둔다",
                       key, exc_info=True)
        return
    if _batch is not None:
        _batch.defer(key, key, data, ttl)
        return
    save_common(key, data, ttl_seconds=max(1, int(ttl)))
    _maybe_purge()


# 만료된 행 정리 — 프로세스마다 6시간에 한 번, 쓰는 김에 (문장 하나). 접두사는 이 모듈을 쓰는
# 키의 첫 마디들이다 — 새 호출부를 만들면 여기 더한다 (빠뜨려도 틀리지는 않고 행이 남을 뿐이다).
SHARED_PREFIXES = ["ticker_recent_bars", "ticker_long_hist", "ticker_raw_year", "chart_hist", "yf_info", "earn_div",
                   "news", "fred_macro", "korea_macro", "sector_etf_1mo", "thin_prev_close",
                   "close_refresh_empty", "lease",
                   # market_data.refresh_stale_volume (티커·세션마다 한 행) · korea_universe.etf_listing
                   "volume_refresh", "kr_etf_listing",
                   # korea_universe.search_rank (스캔 유니버스가 비었을 때 검색 정렬용 시총 순위 — 한 행)
                   "kr_cap_rank",
                   # 한국 공식 출처 (2026-12-08): services/datagokr 주식시세·상장목록 · services/opendart 고유번호·
                   # 한도 표식 · sector_lookup 의 Open DART 섹터 표 · kr_valuation 의 공시 재무 (종목마다 한 행)
                   "kr_official",
                   # services/portfolio_optimizer._us_treasury_3y (최적화 무위험이자율)
                   "us_treasury",
                   # services/close_on (거래 입력의 그날 종가 — 티커·날짜마다 한 행)
                   "close_on",
                   # market_data.unadjusted_closes (보유 종목 장부의 체결가 종가 — 티커·확정 세션마다 한 행)
                   "raw_close",
                   # services/splits (분할 이력 — 티커마다 한 행, 출처가 막힐 때 쓸 예비 사본 한 행)
                   "splits", "splits_last",
                   # services/ex_dividend (보유 행 '배당락' 표시 — 티커마다 한 행). 빠져 있어 만료 행이
                   # 그대로 남았다 (개발 DB 2026-12-04: 43행 중 15행이 만료 24시간 넘음)
                   "ex_div",
                   # routers/auth._firebase_signin_config (켜진 로그인 수단 — 한 행)
                   "auth_providers",
                   # services/daily_report 전날 브리핑 섹션 2 의 공용 종목 블록 (종목 시장·세션·티커마다 한 행, 4일)
                   "brief_why",
                   # services/brief_digest 브리핑 시장 공용 섹션 — 빅 이벤트(시장·세션) · 장중 화제(시장·60분 구간)
                   # · services/intraday_report 장중 종목 뉴스 요약(종목·30분 구간) (2026-12-08)
                   "brief_events", "brief_hot", "brief_intra_news",
                   # services/headline_ko 미국 기사 제목의 한국어 번역 (제목마다 한 행, 30일 — 2026-12-09)
                   "news_title_ko",
                   # services/live_quotes 한국 실시간가 단일 수집의 실패 표식 'live_quote:KR:<티커>::neg'
                   # (get_common_entries 로만 읽어 만료를 지킨다 — 표식 자체는 'lease:' 로 위에서 정리)
                   "live_quote"]
# 이 모듈을 거치지 않는 종목·조합별 캐시 — 키 수가 종목 수만큼 늘고, 한 번 보고 다시 안 보는 종목의
# 행은 만료된 채 남는다 (개발 DB 실측 2026-11-27: 두 달 전 만료된 pairs_precomputed 47행, ohlc_df 99행,
# sector_info 62행). 넣는 조건: **그 키의 모든 읽기가 만료를 지킨다** — market_cache.get_common /
# get_common_entries(`expires_at > NOW()`) 또는 ai_view_cache.get_ai_views. 그러면 만료된 행은 이미
# 아무에게도 안 보이고, 지워도 바뀌는 것은 표 크기뿐이다. 개인 데이터는 common_cache 에 없다 (§2.2 —
# 키는 종목·시장·기간뿐) 그리고 site_settings 는 다른 테이블이다. 정리는 첫 마디(첫 ':' 앞)가
# 정확히 같은 행만 지운다 — 한 행짜리 키(macro_data·kr_listed_all …)는 ':' 이 없어 대상이 아니다.
OTHER_CACHE_PREFIXES = [
    "pairs_precomputed",   # trading_signals.pairs_precomputed_key — scheduler·routers/signals 가 get_common
    "ohlc_df",             # routers/signals 캔들 캐시 — get_common
    "sector_info",         # routers/signals 섹터 — get_common
    "ticker_sector",       # services/sector_lookup — get_common
    "fmp_fundamentals",    # routers/ticker 재무 — get_common
    "opt_fundamentals",    # services/portfolio_optimizer — get_common
    "opt_market_cap",      # services/portfolio_optimizer — get_common
    "naver_valuation",     # 옛 services/kr_valuation (네이버, 2026-12-08 까지) — 남은 행을 치운다
    "ai_view",             # db/ai_view_cache — `expires_at > NOW()` 로만 읽는다
    "scenario_presets",    # services/scenario_presets — get_common_entries (주간 프리셋, 70일)
    "scenario_pick_report",  # services/scenario_picks — get_common · `expires_at > NOW()` (AI PICK 리포트, 21일)
]
_PURGE_EVERY = 6 * 3600
# -inf: 첫 쓰기에서 바로 한 번 돈다. 0.0 이면 monotonic 이 6시간을 넘을 때까지 안 돈다 —
# monotonic 은 부팅(마이크로 VM 은 인스턴스 기동) 기준이라 새 Cloud Run 인스턴스는 6시간을
# 살아야 첫 정리를 했고, 0 까지 줄었다 다시 뜨면 영영 안 했다.
_last_purge = [-math.inf]
_purge_lock = threading.Lock()


def _maybe_purge() -> None:
    now = time.monotonic()
    if now - _last_purge[0] < _PURGE_EVERY or not _purge_lock.acquire(blocking=False):
        return
    try:
        if now - _last_purge[0] < _PURGE_EVERY:
            return
        _last_purge[0] = now
        from backend.db.market_cache import purge_expired_common
        n = purge_expired_common(SHARED_PREFIXES + OTHER_CACHE_PREFIXES)
        if n:
            logger.info("공용 캐시의 오래 만료된 행 %d개를 지웠다", n)
    finally:
        _purge_lock.release()


def store_failure(key: str, *, neg_ttl: float, _batch: "Optional[_Batch]" = None) -> None:
    """실패를 **짧게만** 기억한다 — 메모리 + DB '<키>::neg'. 값 자리는 건드리지 않는다."""
    from backend.db.market_cache import save_common
    if neg_ttl <= 0:
        return
    _mem_put(key, _NEG, neg_ttl)
    if _batch is not None:
        _batch.defer(key, key + NEG_SUFFIX, True, neg_ttl)
        return
    save_common(key + NEG_SUFFIX, True, ttl_seconds=max(1, int(neg_ttl)))


# ── 받는 중 표식의 수명 ──────────────────────────────────────────────────────────
#
# 표식은 짧게(LEASE_SECONDS) 잡고, 받는 동안은 이 프로세스의 심장박동 스레드가 1/3 마다
# 민다. 예전에는 표식 하나가 30초였다 — 잡은 인스턴스가 죽으면(OOM·축소) 다음 사람이 그 키에서
# 30초를 기다렸다. 이제 죽은 쪽의 표식은 LEASE_SECONDS 안에 풀리고, 살아서 느리게 받는 쪽은
# 계속 밀어서 남이 중복으로 받지 않는다. 기다리는 상한은 _WAIT_SECONDS 다.
LEASE_SECONDS = 10.0
_WAIT_SECONDS = 30.0
_HEARTBEAT_TICK = 0.5

_held: dict[str, list] = {}          # 키 → [토큰, 수명, 마지막으로 민 monotonic]
_held_lock = threading.Lock()
_hb_wake = threading.Event()
_hb_started = [False]


def _hold(keys: list[str], token: str, ttl: float) -> None:
    if not keys:
        return
    now = time.monotonic()
    with _held_lock:
        for k in keys:
            _held[k] = [token, float(ttl), now]
        if not _hb_started[0]:
            _hb_started[0] = True
            threading.Thread(target=_heartbeat_loop, name="shared-cache-lease", daemon=True).start()
    _hb_wake.set()


def _unhold(keys: list[str], token: str) -> None:
    with _held_lock:
        for k in keys:
            ent = _held.get(k)
            if ent is not None and ent[0] == token:
                del _held[k]


def _held_here(key: str) -> bool:
    with _held_lock:
        return key in _held


def _heartbeat_loop() -> None:
    from backend.db import market_cache      # 함수는 부를 때 찾는다 (스레드는 프로세스 수명만큼 산다)
    while True:
        try:
            with _held_lock:
                if not _held:
                    _hb_wake.clear()
                idle = not _held
            if idle:
                _hb_wake.wait()
                continue
            time.sleep(_HEARTBEAT_TICK)
            now = time.monotonic()
            due: dict[float, list[tuple[str, str]]] = {}
            with _held_lock:
                for k, ent in _held.items():
                    if now - ent[2] >= ent[1] / 3:
                        due.setdefault(ent[1], []).append((k, ent[0]))
                        ent[2] = now
            for ttl, pairs in due.items():
                market_cache.renew_leases(pairs, ttl)     # 실패는 market_cache 가 로그로 남긴다
        except Exception:
            logger.warning("공용 캐시 표식 심장박동 실패 — 표식이 만료되면 남이 중복으로 받을 수 있다",
                           exc_info=True)
            time.sleep(1.0)


class _Batch:
    """get_or_fetch_many 한 번의 상태.

    읽기·표식은 묶음 전체를 한 문장씩 한다. 쓰기·해제는 **키가 끝나는 대로** 한다 — 예전에는
    묶음의 가장 느린 키가 끝날 때까지 모든 키의 값과 표식을 쥐고 있어서, 다른 인스턴스는 이미
    받은 키도 못 보고 기다렸고(묶음이 _WAIT_SECONDS 를 넘으면 다시 받았고), 도중에 죽으면 받은
    값이 전부 사라졌다 (리뷰 2026-11-27 실측: 빠른 키가 0.56초에 받혔는데 DB 에는 7.01초에 보였다).
    끝난 키는 큐에 넣고, 지금 쓰는 일꾼이 없으면 그 일꾼이 큐를 비울 때까지 쓴다 — 쓰는 동안 끝난
    키들은 다음 한 문장에 같이 실린다 (그룹 커밋). 그래서 빠른 키들은 한두 문장으로 묶이고 느린
    키는 제 시각에 따로 나간다.
    """

    _FLUSH_WAIT = 30.0

    def __init__(self) -> None:
        self.token = uuid.uuid4().hex
        self.checked: set[str] = set()       # DB 를 방금 읽었고 없던 키 (다시 읽지 않는다)
        # 키 → True=묶음이 쥔 표식 · None=표식 없이 직접 받는다 · False=남이 쥐었다(묶음 대기 중)
        self.leases: dict[str, Optional[bool]] = {}
        self._rows: dict[str, list[tuple[str, Any, int]]] = {}    # 키 → 그 키가 쓸 행 (값·실패 표식)
        self._finished: set[str] = set()
        self._queue_rows: list[tuple[str, Any, int]] = []
        self._queue_keys: list[str] = []
        self._writing = False
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)

    def owns(self, key: str) -> bool:
        return self.leases.get(key) is True

    def owned(self) -> list[str]:
        return [k for k, v in self.leases.items() if v is True]

    def defer(self, owner: str, row_key: str, data: Any, ttl: float) -> None:
        with self._lock:
            self._rows.setdefault(owner, []).append((row_key, data, max(1, int(ttl))))

    def finish(self, key: str) -> None:
        """묶음이 쥔 키 하나가 끝났다 — 그 키의 값(또는 실패 표식)을 쓰고 표식을 푼다."""
        with self._lock:
            if key in self._finished or not self.owns(key):
                return
            self._finished.add(key)
            self._queue_rows.extend(self._rows.pop(key, []))
            self._queue_keys.append(key)
            if self._writing:
                return                       # 지금 쓰는 일꾼이 다음 문장에 싣는다
            self._writing = True
        self._drain()

    def _drain(self) -> None:
        from backend.db.market_cache import save_and_release
        wrote = False
        while True:
            with self._lock:
                rows, keys = self._queue_rows, self._queue_keys
                self._queue_rows, self._queue_keys = [], []
                if not rows and not keys:
                    self._writing = False
                    self._idle.notify_all()
                    break
            _unhold(keys, self.token)
            try:
                # 값 쓰기 + 표식 해제가 한 트랜잭션 — 기다리는 쪽이 '표식은 없는데 값도 없다' 를
                # 보고 중복으로 받지 않는다. 실패는 market_cache 가 로그로 남기고 표식만 따로 푼다.
                save_and_release(rows, keys, self.token)
                wrote = wrote or bool(rows)
            except Exception:
                logger.warning("공용 캐시 묶음 쓰기 실패 (%d키) — 표식은 수명이 지나면 풀린다",
                               len(keys), exc_info=True)
        if wrote:
            _maybe_purge()

    def flush(self) -> None:
        """묶음이 끝났다 — 아직 안 끝낸 키의 표식을 풀고, 쓰는 중인 문장이 끝나기를 기다린다."""
        for k in self.owned():
            self.finish(k)
        deadline = time.monotonic() + self._FLUSH_WAIT
        with self._lock:
            while self._writing:
                left = deadline - time.monotonic()
                if left <= 0:
                    logger.warning("공용 캐시 묶음 쓰기가 %.0f초 넘게 끝나지 않는다 — 기다리지 않고 돌아간다",
                                   self._FLUSH_WAIT)
                    break
                self._idle.wait(left)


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
    lease_seconds: float = LEASE_SECONDS,
    wait_seconds: Optional[float] = None,
    label: str = "",
    _batch: Optional[_Batch] = None,
) -> Any:
    """공용 데이터 하나. 값 또는 None(받지 못함 — 이미 로그를 남겼다).

    fetch      출처를 부른다. None 이나 예외 = 실패.
    ttl        성공한 값의 수명(초). ttl_of(값) 를 주면 값마다 정한다 (일부 실패 → 짧게).
    neg_ttl    실패를 기억하는 시간. 이 동안 같은 키는 출처를 부르지 않고 None.
    mem_ttl    메모리 사본의 수명 상한 (기본 ttl — 언제나 DB 의 남은 수명 이하).
    encode/decode  DB(JSON) 모양으로 바꾸기 — DataFrame·Series 처럼 JSON 이 아닌 값.
    lease_seconds  인스턴스 사이 '받는 중' 표식의 수명 (받는 동안은 심장박동이 민다).
    wait_seconds   남이 받는 것을 기다리는 상한 (기본 _WAIT_SECONDS).
    ttl <= 0   캐시를 거치지 않고 바로 받는다 (수집기의 강제 갱신).
    """
    if ttl <= 0:
        try:
            return fetch()
        except Exception:
            logger.warning("공용 데이터 조회 실패 (%s)", label or key, exc_info=True)
            return None
    if _batch is not None and _batch.owns(key):
        # 묶음이 쥔 표식 — 어느 길로 나가든 이 키가 끝나는 즉시 값을 쓰고 표식을 푼다
        # (묶음의 다른 키를 기다리지 않는다).
        try:
            return _get_or_fetch(key, fetch, ttl=ttl, neg_ttl=neg_ttl, mem_ttl=mem_ttl, ttl_of=ttl_of,
                                 encode=encode, decode=decode, lease_seconds=lease_seconds,
                                 wait_seconds=wait_seconds, label=label, _batch=_batch)
        finally:
            _batch.finish(key)
    return _get_or_fetch(key, fetch, ttl=ttl, neg_ttl=neg_ttl, mem_ttl=mem_ttl, ttl_of=ttl_of,
                         encode=encode, decode=decode, lease_seconds=lease_seconds,
                         wait_seconds=wait_seconds, label=label, _batch=_batch)


def _get_or_fetch(key, fetch, *, ttl, neg_ttl, mem_ttl, ttl_of, encode, decode, lease_seconds,
                  wait_seconds, label, _batch):
    mt = ttl if mem_ttl is None else min(mem_ttl, ttl)
    if _batch is not None and key in _batch.checked:
        found, val = _mem_lookup(key, mt)          # DB 는 묶음이 방금 읽었다
    else:
        found, val = peek(key, mem_ttl=mt, decode=decode)
    if found:
        return val

    wait = _WAIT_SECONDS if wait_seconds is None else wait_seconds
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
        # 기다리는 동안 앞선 요청이 채웠을 수 있다. 같은 프로세스의 앞선 요청은 결과(실패 표식
        # 포함)를 메모리에 먼저 넣으므로 메모리만 보면 된다 — DB 를 한 번 더 읽지 않는다.
        hit = _mem_get(key, mt)
        if hit is not None:
            stats["waited"] += 1
            return None if hit is _NEG else hit

        from backend.db import ambient_connection
        from backend.db.market_cache import try_lease
        batch_owned = False
        if _batch is not None and key in _batch.leases and _batch.leases[key] is not False:
            leased = _batch.leases[key]              # 묶음이 이미 잡았다(True) · 표식 없이 받으라 했다(None)
            batch_owned = leased is True
            token = _batch.token
        else:
            token = uuid.uuid4().hex
            # 열린 트랜잭션 안이면 표식이 커밋 전까지 남에게 안 보인다 — 잡지 않는다.
            leased = try_lease(key, lease_seconds, token) if ambient_connection() is None else None
        if leased is False and _held_here(key):
            # 표식은 이 프로세스의 다른 묶음 것이고, 그 묶음의 일꾼은 지금 우리가 쥔 키 락을
            # 기다린다 — DB 에 값이 생기기를 기다리면 서로 기다린다. 직접 받는다.
            leased = None
        elif leased is False:
            token = uuid.uuid4().hex
            found, val, leased = _wait_for_holder(key, wait=wait, lease_seconds=lease_seconds,
                                                  token=token, mem_ttl=mt, decode=decode,
                                                  label=label)
            if found:
                return val
        own = bool(leased) and not batch_owned
        if own:
            # 값 쓰기 + 표식 해제를 한 트랜잭션으로 (2026-12-04) — 키 하나짜리 묶음의 쓰기 경로
            # (`_Batch.finish` → `save_and_release`)를 그대로 쓴다. 예전에는 쓰기·해제가 따로 나가
            # 캐시 없음 경로가 DB 왕복 넷(읽기·표식·쓰기·해제)이었다 — 이제 셋. 기다리는 쪽이
            # '표식은 풀렸는데 값은 아직' 인 순간을 보지 않는 것도 묶음과 같다. 쓰기가 실패하면
            # 표식은 따로 푼다 (save_and_release). 실패 표식(::neg)도 같은 문장에 실린다.
            single = _Batch()
            single.token = token
            single.leases = {key: True}
            _hold([key], token, lease_seconds)
            try:
                return _fetch_and_store(key, fetch, ttl=ttl, neg_ttl=neg_ttl, mem_ttl=mem_ttl,
                                        ttl_of=ttl_of, encode=encode, label=label, _batch=single)
            finally:
                single.finish(key)           # 쓰기 + 해제 (+ _unhold)
        return _fetch_and_store(key, fetch, ttl=ttl, neg_ttl=neg_ttl, mem_ttl=mem_ttl,
                                ttl_of=ttl_of, encode=encode, label=label,
                                _batch=_batch if batch_owned else None)
    finally:
        lk.release()


def _wait_for_holder(key: str, *, wait: float, lease_seconds: float, token: str, mem_ttl: float,
                     decode: Optional[Callable], label: str) -> tuple[bool, Any, Optional[bool]]:
    """다른 인스턴스가 이 키를 받는 중이다. (찾았나, 값, 표식을 잡았나 — None=못 잡고 직접 받는다).

    값만 기다리지 않고 표식도 본다. 표식이 사라졌는데 값이 없으면 — 받던 쪽이 저장 없이
    끝났거나(쓰기 실패·저장하지 말라는 ttl_of) 죽어서 표식이 만료됐다 — 남은 시간을 기다리지
    않고 다시 잡는다. 예전에는 값만 보다가 표식 수명(30초)을 다 채우고서야 직접 받았다."""
    from backend.db.market_cache import _LEASE_PREFIX, get_common_entries, try_lease
    lease_key = _LEASE_PREFIX + key
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(_POLL_INTERVAL)
        if _held_here(key):
            # 기다리는 사이 남의 표식이 풀리고 **이 프로세스의 묶음**이 다시 잡았다. 그 묶음의 일꾼은
            # 우리가 쥔 키 락을 기다리므로, 값이 DB 에 생기기를 기다리면 서로 wait 초를 채운다
            # (리뷰 2026-11-27 실측 A 6.3초·C 5.3초, wait=5). 들어올 때 한 번만 보던 검사를 매번 한다.
            return False, None, None
        rows = get_common_entries([key, key + NEG_SUFFIX, lease_key])
        if rows is None:
            logger.info("받는 중 표식을 기다리다 DB 를 못 읽었다 (%s) — 직접 받는다", label or key)
            return False, None, None
        found, val = _resolve(key, rows, mem_ttl=mem_ttl, decode=decode)
        if found:
            stats["waited"] += 1
            return True, val, None
        if lease_key not in rows:
            leased = try_lease(key, lease_seconds, token)
            if leased is not False:
                return False, None, leased
    logger.info("다른 인스턴스가 받는 공용 데이터가 %.0f초 안에 안 들어왔다 (%s) — 직접 받는다",
                wait, label or key)
    return False, None, None


def get_or_fetch_many(
    fetches: "dict[str, Callable[[], Any]]",
    *,
    ttl: float,
    neg_ttl: float = 60,
    mem_ttl: Optional[float] = None,
    ttl_of: Optional[Callable[[Any], float]] = None,
    encode: Optional[Callable[[Any], Any]] = None,
    decode: Optional[Callable[[Any], Any]] = None,
    lease_seconds: float = LEASE_SECONDS,
    wait_seconds: Optional[float] = None,
    label: "Callable[[str], str] | str | None" = None,
    max_workers: int = 8,
) -> dict[str, Any]:
    """키 여러 개를 한 번에 (뉴스·실적처럼 종목 수만큼 펼쳐지는 경로). {키: 값 | None}.

    키마다 get_or_fetch 를 따로 부르면 키당 DB 왕복이 넷(읽기·표식·쓰기·해제)이고 그것이
    max_workers 폭으로 동시에 열려 커넥션 풀을 흔든다 (실측 종목 20개 뉴스 한 번에 새 TLS 연결
    65개). 여기서는:
      · 읽기 한 문장 → (메모리·DB 에 없는 키만) 표식 한 문장
      · 출처 호출(병렬) — 키가 끝나는 대로 그 키의 쓰기+해제 (끝난 키끼리는 한 문장에 묶인다,
        _Batch 참고). 느린 키 하나가 빠른 키들의 공개를 붙잡지 않는다.
      · 남이 쥔 키는 **묶음이 한꺼번에** 기다린다 — 틱마다 그 키들 전부를 한 문장으로 본다
        (_await_holders). 일꾼마다 따로 보던 때는 12키에 12폭으로 0.5초마다 읽었다.
    뜻은 키마다 get_or_fetch 를 부른 것과 같다.
    """
    keys = list(dict.fromkeys(fetches))
    if not keys:
        return {}
    batch = _Batch()
    mt = ttl if mem_ttl is None else min(mem_ttl, ttl)
    if ttl > 0:
        misses = [k for k in keys if _mem_get(k, mt) is None]
        if misses:
            from backend.db import ambient_connection
            from backend.db.market_cache import get_common_entries, try_lease_many
            rows = get_common_entries(misses + [k + NEG_SUFFIX for k in misses])
            if rows is not None:
                cold = [k for k in misses if not _resolve(k, rows, mem_ttl=mt, decode=decode)[0]]
                batch.checked.update(cold)
                if cold and ambient_connection() is None:
                    got = try_lease_many(cold, lease_seconds, batch.token)
                    if got is not None:
                        batch.leases = {k: k in got for k in cold}
                        _hold(batch.owned(), batch.token, lease_seconds)

    def lab(k: str) -> str:
        return label(k) if callable(label) else (label or "")

    def one(k: str) -> Any:
        return get_or_fetch(k, fetches[k], ttl=ttl, neg_ttl=neg_ttl, mem_ttl=mem_ttl, ttl_of=ttl_of,
                            encode=encode, decode=decode, lease_seconds=lease_seconds,
                            wait_seconds=wait_seconds, label=lab(k), _batch=batch)

    contended = [k for k in keys if batch.leases.get(k) is False]
    workers = max(1, min(len(keys), int(max_workers)))
    out: dict[str, Any] = {}
    if workers == 1 and not contended:
        try:
            for k in keys:
                out[k] = one(k)
        finally:
            batch.flush()
        return out

    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=workers)
    futures: dict[str, Any] = {}
    try:
        busy = set(contended)
        for k in keys:
            if k not in busy:
                futures[k] = pool.submit(one, k)
        if contended:
            wait = _WAIT_SECONDS if wait_seconds is None else wait_seconds
            _await_holders(batch, contended, out, lambda k: futures.__setitem__(k, pool.submit(one, k)),
                           wait=wait, lease_seconds=lease_seconds, mem_ttl=mt, decode=decode, label=lab)
        for k, f in futures.items():
            out[k] = f.result()
    finally:
        pool.shutdown(wait=True)
        batch.flush()
    return {k: out.get(k) for k in keys}


def _await_holders(batch: _Batch, keys: list[str], out: dict, submit: Callable[[str], None], *,
                   wait: float, lease_seconds: float, mem_ttl: float, decode: Optional[Callable],
                   label: Callable[[str], str]) -> None:
    """남(다른 인스턴스·이 프로세스의 다른 묶음)이 받는 키들을 **한꺼번에** 기다린다.

    틱마다 메모리를 먼저 보고(이 프로세스의 다른 요청이 채운 것), 남은 키 전부의 값·실패 표식·
    받는 중 표식을 한 문장으로 읽는다. 값이 오면 out 에 넣고, 표식이 값 없이 사라졌으면 그 키들을
    한 문장으로 잡아 일꾼에게 넘기고(submit), 기다림이 끝나거나 DB 를 못 읽으면 표식 없이 직접
    받게 넘긴다 — 단건 _wait_for_holder 와 같은 규칙을 키 묶음에 적용한 것이다.
    이 스레드는 키 락을 쥐지 않으므로 이 프로세스의 다른 묶음이 쥔 키는 그 묶음이 채울 때까지
    (메모리로) 기다린다.
    """
    from backend.db.market_cache import _LEASE_PREFIX, get_common_entries, try_lease_many

    def direct(ks: list[str]) -> None:
        for k in ks:
            batch.leases[k] = None
            submit(k)

    pending = list(keys)
    deadline = time.monotonic() + wait
    while pending:
        if time.monotonic() >= deadline:
            logger.info("다른 인스턴스가 받는 공용 데이터 %d개가 %.0f초 안에 안 들어왔다 (%s…) — 직접 받는다",
                        len(pending), wait, label(pending[0]) or pending[0])
            direct(pending)
            return
        time.sleep(_POLL_INTERVAL)
        still = []
        for k in pending:
            found, val = _mem_lookup(k, mem_ttl)
            if found:
                stats["waited"] += 1
                out[k] = val
            else:
                still.append(k)
        pending = still
        if not pending:
            return
        rows = get_common_entries(pending + [k + NEG_SUFFIX for k in pending]
                                  + [_LEASE_PREFIX + k for k in pending])
        if rows is None:
            logger.info("받는 중 표식을 기다리다 DB 를 못 읽었다 (%d키) — 직접 받는다", len(pending))
            direct(pending)
            return
        still, free = [], []
        for k in pending:
            found, val = _resolve(k, rows, mem_ttl=mem_ttl, decode=decode)
            if found:
                stats["waited"] += 1
                out[k] = val
            elif _LEASE_PREFIX + k not in rows and not _held_here(k):
                free.append(k)
            else:
                still.append(k)
        if free:
            got = try_lease_many(free, lease_seconds, batch.token)
            if got is None:
                direct(free)
            else:
                owned = [k for k in free if k in got]
                for k in owned:
                    batch.leases[k] = True
                _hold(owned, batch.token, lease_seconds)
                for k in owned:
                    submit(k)
                still += [k for k in free if k not in got]     # 그 사이 또 남이 잡았다
        pending = still


def _fetch_and_store(key, fetch, *, ttl, neg_ttl, mem_ttl, ttl_of, encode, label, _batch=None):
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
        store_failure(key, neg_ttl=neg_ttl, _batch=_batch)
        return None
    life = ttl
    if ttl_of is not None:
        try:
            life = float(ttl_of(val))
        except Exception:
            logger.warning("ttl_of 실패 (%s) — 기본 ttl 을 쓴다", label or key, exc_info=True)
    if life <= 0:
        return val                       # 호출자가 '저장하지 말라' 고 했다
    store(key, val, ttl=life, mem_ttl=mem_ttl, encode=encode, _batch=_batch)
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
