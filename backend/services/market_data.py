"""
services/market_data.py
────────────────────────
시세·섹터·뉴스·실적/배당·변동성 지수 + FRED. Streamlit 의존 없음.
캐시는 TTL 방식으로 처리.

출처는 티커마다 price_source.route() 가 고른다 — 미국(주식·ETF·허용 지수)은
FMP, 한국과 Starter 가 막은 심볼은 yfinance, FMP 키가 없으면(테스트) 전부
yfinance 다. 일봉은 DB(market_prices) 를 거치고 장중 값은 live_quotes 의
공용 스냅샷(market_snapshot)을 거친다.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd
import yfinance as yf

_logger = logging.getLogger(__name__)


# ── TTL 캐시 ──────────────────────────────────────────────────────────────────

# LRU + TTL 캐시.
# 키가 '정렬된 티커 집합 + 기간' 이라 사용자 포트폴리오 조합·extra_tickers(거래마다 변함)·
# news_*/earnings_* 마다 새 엔트리가 생긴다. 값은 수 MB짜리 DataFrame 이므로
# 상한이 없으면 프로세스 메모리가 무한정 증가한다.
_CACHE_MAX_ENTRIES = 256
_cache: "OrderedDict[str, tuple[float, Any, float | None]]" = OrderedDict()   # (넣은 시각, 값, 수명 상한)
_cache_lock = threading.Lock()

# 백그라운드 stale 갱신 중복 방지
_bg_in_progress: set[str] = set()
_bg_lock = threading.Lock()
# 티커별 마지막 시도 시각 — 데이터 공급자에 아직 없는 날짜(예: 당일 종가 미도착) 때문에
# 영구 stale 로 남는 티커가 캐시 미스마다 재수집을 트리거하는 것을 막는다.
_bg_last_attempt: dict[str, float] = {}
_BG_COOLDOWN = 900   # 15분


def _cache_get(key: str, ttl: int):
    """TTL 내면 값 반환하고 최근 사용으로 승격. 없거나 만료면 None.

    넣을 때 수명 상한(`_cache_put(max_age=)`)을 줬으면 읽는 쪽 ttl 과 그 상한 중 짧은 쪽이다.
    """
    with _cache_lock:
        hit = _cache.get(key)
        if hit is None:
            return None
        ts, val, max_age = hit
        life = ttl if max_age is None else min(ttl, max_age)
        if time.time() - ts >= life:
            _cache.pop(key, None)
            return None
        _cache.move_to_end(key)
        return val


def _cache_put(key: str, val, max_age: "float | None" = None) -> None:
    """max_age — 읽는 쪽 ttl 과 무관하게 이 값이 살 수 있는 최대 초 (None 이면 읽는 쪽 ttl 만)."""
    with _cache_lock:
        _cache[key] = (time.time(), val, max_age)
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_MAX_ENTRIES:
            _cache.popitem(last=False)   # 가장 오래 안 쓴 항목 제거


def _cache_forget(key: str) -> None:
    """그 키의 메모리 사본을 지운다 (없으면 아무것도 안 한다)."""
    with _cache_lock:
        _cache.pop(key, None)


# ── 종가 프레임 캐시의 무효화 ─────────────────────────────────────────────────
#
# get_close_df 는 DB 프레임을 호출자의 ttl(보유 상세·지표는 1800초) 동안 메모리에 둔다.
# 그런데 그 프레임이 마지막 확정 세션보다 뒤처져 있으면 같은 호출이 백그라운드 갱신을
# 시작하고, 갱신은 몇 초 뒤 그 세션을 DB 에 쓴다. 캐시는 그 사실을 몰라서 30분 동안 옛
# 프레임이 나갔다 — 2026-11-25 KRX 장중, 보유 행 삼성전자의 일변동률이 11-24(189,400)가
# 아니라 11-23 종가 대비 −3.32% 로 나갔다 (스냅샷은 −9.40%). 11-24 행은 첫 요청 중
# 03:33:15 UTC 에 이미 기록됐다. 미국에서도 같은 꼴(META 가 11-20 대비 +6.22%, 실제 −0.32%)
# 이 9분 동안 보였다 (2026-11-25 3차 재검증 confirm:us-portfolio:2 의 'NEW medium').
#
# 그래서 ① 백그라운드 갱신이 행을 쓰면 그 티커가 든 종가 프레임 캐시를 지운다
# ② 뒤처진 채로 넣는 프레임은 수명을 짧게(`_BEHIND_FRAME_MAX_AGE`) 둔다 — 갱신이 아무것도
# 못 쓰거나 다른 기록자(수집기·확정 종가 백필)가 쓴 경우에도 오래 남지 않게
# ③ DB 를 읽는 동안 다른 갱신이 썼으면(세대 번호가 바뀌었으면) 그 프레임은 캐시하지 않는다.
_BEHIND_FRAME_MAX_AGE = 120
_close_keys: dict[str, frozenset] = {}     # 종가 프레임 캐시 키 → 그 프레임의 티커들
_prices_written_gen = 0                     # 이 프로세스의 갱신이 market_prices 에 쓸 때마다 +1


def _remember_close_key(key: str, tickers) -> None:
    with _cache_lock:
        _close_keys[key] = frozenset(tickers)
        if len(_close_keys) > 4 * _CACHE_MAX_ENTRIES:       # LRU 로 빠진 키 정리
            for k in [k for k in _close_keys if k not in _cache]:
                _close_keys.pop(k, None)


def _note_prices_written(tickers) -> int:
    """이 프로세스가 market_prices 에 새 행을 썼다 — 그 티커가 든 종가 프레임 캐시를 지운다.

    돌려주는 값은 지운 캐시 항목 수.
    """
    global _prices_written_gen
    written = {str(t) for t in tickers}
    with _cache_lock:
        _prices_written_gen += 1
        keys = [k for k, ts in _close_keys.items() if ts & written]
        for k in keys:
            _cache.pop(k, None)
            _close_keys.pop(k, None)
    return len(keys)


def _cached(key: str, ttl: int, fn):
    val = _cache_get(key, ttl)
    if val is not None:
        return val
    val = fn()
    _cache_put(key, val)
    return val


# ── 시세 ────────────────────────────────────────────────────────────────────────

# Bloomberg 마퀴 표시 티커 (순서 = 표시 순서)
SNAPSHOT_TICKERS = [
    "^GSPC",    # S&P 500
    "^IXIC",    # Nasdaq
    "^KS11",    # KOSPI
    "^KQ11",    # KOSDAQ
    "^N225",    # Nikkei 225
    "BTC-USD",  # Bitcoin
    "USDKRW=X", # USD/KRW
    "JPYKRW=X", # YEN/KRW
    "CL=F",     # WTI Crude Oil
]

from backend.services.markets import MARKETS

ALWAYS_FETCH = [
    "^GSPC", "^IXIC", "^KS11", "^KQ11", "^N225",
    "XLK", "XLF", "XLE", "XLY", "XLV", "XLI", "XLB",
    "BTC-USD", "GC=F", "^VIX", "^TNX", "^IRX", "CL=F",
    "USDKRW=X", "JPYKRW=X", "SPY", "QQQ", "NVDA", "AAPL", "MSFT",
]

# GICS_SECTOR_ETFS 는 없앴다. 미국 섹터 표가 여기와 markets.py 두 곳에
# 있었고 티커는 같은데 **키 형식이 달랐다** — 여기는 "TECHNOLOGY",
# markets.py 는 "Technology". 화면(/api/market/sectors)은 이쪽을 읽고
# 리포트 프롬프트(ai_analysis)는 저쪽을 읽어서, 한 시장의 섹터 이름이
# 두 표면에서 다르게 나갔다. 아래 sector_etfs_for 의 docstring 이
# "두 곳으로 갈라지면 한쪽만 고치는 실수가 난다" 고 적어 놓고 바로 그
# 상태였다. 이제 markets.py 하나만 본다.

# 예약 수집 대상은 **모든 시장**의 섹터 ETF 다.
#
# 예전에는 GICS_SECTOR_ETFS(미국) 만 담았다. 그래서 스케줄러·기동 프리패치·
# repair 스크립트 중 어느 것도 한국 섹터 ETF 를 수집하지 않았고, 한국
# 매크로 시나리오는 섹터 데이터를 **한 번도 받은 적이 없다.** 실측:
#
#     pfp_main           KR 섹터 ETF 9/9종   ← 오늘 온디맨드로 들어온 것
#     pfp_reportmanage   0/9종
#     postgres(템플릿)    0/9종
#
# `pfp_main` 에만 있는 이유는 온디맨드 조회(get_close_df → save_prices_to_db)
# 가 넣었기 때문이지 예약 수집이 넣은 것이 아니다. 그래서 그 창에서는
# 정상으로 보이고 다른 창에서는 비어 있었다 — 창별 DB 가 증상을 갈랐다.
#
# MARKETS 에서 파생시키면 시장을 추가할 때 여기를 고칠 필요가 없다.
# 배치에 시장이 섞이는 것은 문제없다 — save_prices_to_db 가 티커별로
# 캘린더 가드를 건다 (§1.6).
SECTOR_ETF_TICKERS = sorted({
    etf for spec in MARKETS.values() for _, etf in spec.sector_etfs
})


def sector_etfs_for(market: str = "US") -> list[tuple[str, str]]:
    """해당 시장의 섹터 대표 ETF 목록.

    미국은 SPDR 11 섹터, 한국은 KODEX 업종 ETF 를 쓴다. 목록 자체는
    services/markets.py 가 갖고 있고 여기서는 꺼내 쓰기만 한다 — 시장 정의가
    두 곳으로 갈라지면 한쪽만 고치는 실수가 난다.
    """
    from backend.services.markets import get_market
    return get_market(market).sector_etfs


# DB에 적재할 최소 이력 깊이. 어떤 엔드포인트가 촉발했든 이 깊이로 수집한다.
_CANONICAL_PERIOD = "2y"


def canonical_period(period: str) -> str:
    """수집 깊이 결정 — 호출자의 period 와 _CANONICAL_PERIOD 중 더 긴 쪽.

    /holdings-detail 이 period="1mo" 로 먼저 도착하면 그 티커는 1개월치만 저장되고
    updated_at 이 NOW() 로 찍힌다. 이후 /metrics 가 period="2y" 를 요청해도 그 티커는
    이미 '컬럼 존재 + 신선' 으로 판정돼 깊은 백필이 영원히 일어나지 않는다.
    저장 깊이를 호출자의 요청 기간과 분리해 이 굶주림을 없앤다.
    """
    from backend.db.market_cache import period_to_days
    try:
        return period if period_to_days(period) >= period_to_days(_CANONICAL_PERIOD) else _CANONICAL_PERIOD
    except Exception:
        return _CANONICAL_PERIOD


def _bg_refresh_tickers(stale: list[str], period: str) -> None:
    """stale 티커를 백그라운드 스레드에서 수집 → DB 저장. 중복 실행 방지.

    출처는 티커마다 price_source 가 고른다 (미국은 FMP 증분, 나머지는 yfinance).
    """
    from backend.services.price_source import refresh_prices

    period = canonical_period(period)
    now = time.time()

    with _bg_lock:
        new_stale = [
            t for t in stale
            if t not in _bg_in_progress
            and now - _bg_last_attempt.get(t, 0.0) >= _BG_COOLDOWN
        ]
        if not new_stale:
            return
        _bg_in_progress.update(new_stale)
        for t in new_stale:
            _bg_last_attempt[t] = now

    def _worker():
        try:
            # 거래량도 같이 받는다 — yfinance 는 같은 응답(한 번의 download)에 종가와 거래량이
            # 들어 있고, FMP 경로는 with_volume 과 무관하게 둘 다 쓴다. 예전에는 종가만 받아,
            # 수집기 유니버스 밖 종목(한국 ETF 069500.KS 등)은 종가는 11-27 인데 거래량은 11-24
            # 에서 멈췄고 신호 점수의 기준일(= 종가·거래량 중 이른 날)이 거기 묶였다 (QA 2026-11-30).
            res = refresh_prices(new_stale, period=period, with_volume=True,
                                 inter_batch_sleep=1.0)
            written = (res or {}).get("written") or 0
            _logger.debug(f"백그라운드 갱신 완료: {len(new_stale)}개 티커 · {written}셀")
            if written > 0:
                # 이 갱신을 부른 요청이 방금 캐시한 (뒤처진) 프레임을 지운다 — 다음 요청이
                # 새 세션을 읽는다 (위 '종가 프레임 캐시의 무효화').
                n = _note_prices_written(new_stale)
                _logger.info("백그라운드 갱신이 %d개 티커에 %d셀을 썼다 — 종가 프레임 캐시 %d개를 비웠다",
                             len(new_stale), written, n)
        except Exception as e:
            _logger.warning(f"백그라운드 갱신 실패: {e}")
        finally:
            with _bg_lock:
                _bg_in_progress.difference_update(new_stale)

    threading.Thread(target=_worker, daemon=True).start()


# ── DB 에 없는 티커의 즉시 수집 — 중복·반복 막기 ──────────────────────────────────
#
# get_close_df 는 DB 에 행이 전혀 없는 티커를 **요청 안에서** 받는다 (방금 산 종목).
# 예전에는 그 경로에 중복 방지가 없어서 ① 같은 새 종목을 동시에 연 요청 N 개가 N 번 받았고
# ② 출처가 빈 응답을 주는 티커(상장폐지·오타·야후 구멍)는 메모리 캐시가 빌 때마다,
# 인스턴스마다, 티커 조합마다 다시 받았다 (페어 탐색은 후보 200개가 한 번에 이 경로를 탄다).
#   ① 같은 프로세스에서 받는 중인 티커는 다시 받지 않고 끝나기를 기다린다.
#   ② 받았는데도 DB 에 안 들어온 티커는 5분 동안(메모리 + DB 표식 — 인스턴스 공유)
#      다시 받지 않는다. 그동안 그 열은 프레임에서 빠진다 — 받아도 없던 것과 같은 결과다.
_MISSING_SYNC_COOLDOWN = 300
_sync_inflight: dict = {}
_sync_lock = threading.Lock()
# 모듈 import 때 묶는다 — 시험이 md.threading 을 가짜(Thread 만 동기)로 바꾼다.
_Event = threading.Event


def _miss_key(t: str) -> str:
    return f"close_refresh_empty:v1:{t}"


def _recently_unfetchable(tickers: list[str]) -> set[str]:
    from backend.services import shared_cache as sc
    out: set[str] = set()
    ask: list[str] = []
    for t in tickers:
        hit = sc._mem_get(_miss_key(t), _MISSING_SYNC_COOLDOWN)
        if hit is sc._NEG:
            out.add(t)
        elif hit is None:
            ask.append(t)
    if ask:
        from backend.db.market_cache import get_common_entries
        rows = get_common_entries([_miss_key(t) + sc.NEG_SUFFIX for t in ask]) or {}
        for t in ask:
            e = rows.get(_miss_key(t) + sc.NEG_SUFFIX)
            if e is not None:
                out.add(t)
                sc._mem_put(_miss_key(t), sc._NEG, e[1] if e[1] is not None else 60.0)
    return out


def _mark_unfetchable(fetched: list[str], present) -> None:
    """방금 받았는데도 DB 프레임에 열이 없는 티커 — 5분 동안 다시 받지 않는다."""
    from backend.services import shared_cache as sc
    empty = [t for t in fetched if t not in set(present)]
    for t in empty:
        sc.store_failure(_miss_key(t), neg_ttl=_MISSING_SYNC_COOLDOWN)
    if empty:
        _logger.warning("즉시 수집했는데도 시세가 없는 티커 %d개 — %d초 동안 다시 받지 않는다: %s",
                        len(empty), _MISSING_SYNC_COOLDOWN, empty[:10])


def _sync_refresh(tickers: list[str], period: str) -> list[str]:
    """DB 에 없는 티커를 지금 받아 DB 에 넣는다 (price_source.refresh_prices). 실패는 예외.

    돌려주는 값은 **이 호출이 직접 받은** 티커 — 호출자가 DB 를 다시 읽은 뒤 그래도 없는 것을
    `_mark_unfetchable` 로 표시한다.
    """
    from backend.services import shared_cache as sc
    from backend.services.price_source import refresh_prices

    skip = _recently_unfetchable(tickers)
    if skip:
        _logger.info("방금 받아도 시세가 없던 티커 %d개는 %d초 동안 다시 받지 않는다: %s",
                     len(skip), _MISSING_SYNC_COOLDOWN, sorted(skip)[:10])
    want = [t for t in tickers if t not in skip]
    ev = _Event()
    with _sync_lock:
        mine = [t for t in want if t not in _sync_inflight]
        theirs = {_sync_inflight[t] for t in want if t in _sync_inflight}
        for t in mine:
            _sync_inflight[t] = ev
    try:
        if mine:
            try:
                # 거래량도 같은 응답에서 같이 쓴다 (`_bg_refresh_tickers` 주석).
                refresh_prices(mine, period=canonical_period(period),
                               with_volume=True, inter_batch_sleep=0.5)
            except Exception:
                for t in mine:          # 출처 장애 — 1분만 기억한다 (5분은 '없는 티커' 용)
                    sc.store_failure(_miss_key(t), neg_ttl=60)
                raise
    finally:
        with _sync_lock:
            for t in mine:
                if _sync_inflight.get(t) is ev:
                    _sync_inflight.pop(t, None)
        ev.set()
    for other in theirs:
        if not other.wait(timeout=30):
            _logger.warning("다른 요청의 신규 티커 수집이 30초 안에 안 끝났다 — 있는 데이터로 응답한다")
    return mine


# ── 거래량만 뒤처진 티커 — 요청 경로의 재수집 ──────────────────────────────────────
#
# 수집기는 유니버스 + 보유 종목의 거래량만 채운다. 그 밖의 종목(한국 ETF 069500.KS · 229200.KS ·
# 검색한 임의 종목)은 요청 경로가 종가를 채우는데, 그 경로가 종가만 받던 동안 **종가는 최신 · 거래량은
# 며칠 전** 이 됐다. 종가가 신선하면 `get_stale_tickers` 가 그 종목을 다시 부르지 않으므로 거래량은
# 영영 그 자리에 머물렀다 — 신호 점수의 기준일(종가·거래량 중 이른 날)이 11-24 에 묶이고 '세션 미반영'
# 이 떴다 (QA 2026-11-30, 같은 종목의 기술 차트·페어는 11-27). 거래량을 쓰는 화면이 이 함수를 부른다.
#
# 신선도는 '거래량이 있는 마지막 날 < 그 티커의 마지막 확정 세션' 이다 (`last_session_for` — 저장 가드와 같은
# 규칙: 한국 16:00 KST · 미국 16:00 ET). 행 수 기준(`get_volume_stale_tickers` 의 220일 90%)은 쓰지 않는다 —
# 상장 220일이 안 된 종목은 영원히 '부족' 이라 요청마다 다시 받았다. 받는 것은 `price_source.refresh_prices`
# → `save_prices_to_db` (§2.6 유일한 기록 지점 — 확정 전 행은 거기서 걸러진다).
#
# **원래 거래량이 없는 계열은 대상이 아니다** — 지수(^KS11 · ^TNX …)·국채 금리·환율·선물·캘린더가 없는
# 거래소. 받아도 거래량이 생기지 않아 매번 '뒤처짐' 이었고, 예전 판정은 그때마다 '갱신했다' 고 보고해
# 종가 프레임 캐시를 비웠다 (2026-11-30 검증: ^TNX 10요청 → 10번 비움). 대상은 KRX·NYSE 캘린더의 종목·ETF 다.
#
# '갱신했다' 는 **이 호출이 직접 받았고, 기대 세션의 거래량이 실제로 들어왔을 때만** 이다. `save_prices_to_db`
# 의 반환은 upsert 한 모든 행 수라 겹쳐 받은 지난 행만으로도 0 보다 크다 — 그걸로 판정하면 기대 세션이
# 아직 없어도 '들어왔다' 가 됐다. 그래서 받은 뒤 DB 의 마지막 거래량 날짜를 다시 읽는다.
# 키는 '티커 + 기대 세션' 이고 shared_cache 를 지난다 — 같은 세션은 인스턴스·요청 수와 무관하게 한 번,
# 받았는데도 그 세션이 없으면(출처에 아직 없음) `_VOLUME_REFRESH_EMPTY_TTL` 뒤에 한 번 더 받는다.
# 캐시 히트(남이 받았거나 방금 받았다)는 '갱신' 이 아니다 — 이 프로세스의 캐시를 비우지 않는다.
_VOLUME_REFRESH_TTL = 6 * 3600
_VOLUME_REFRESH_EMPTY_TTL = 1800
_VOLUME_REFRESH_NEG_TTL = 120


def _has_volume_series(ticker: str) -> bool:
    """그 티커의 일봉에 거래량이 있는가 — KRX·NYSE 캘린더의 종목·ETF 만 (지수·금리·환율·선물은 없다)."""
    t = str(ticker).upper().strip()
    if t.startswith("^"):
        return False
    if session_calendar_of(t) not in ("KR", "US"):
        return False
    try:
        from backend.services.price_source import route
        return route(t)[0] != "treasury"
    except Exception:
        _logger.warning("시세 출처 판정 실패 (%s) — 거래량 재수집 대상에서 뺀다", t, exc_info=True)
        return False


def _last_volume_days(tickers: list[str]) -> "dict | None":
    """티커 → 거래량이 있는 마지막 날 (최근 두 달 안에 없으면 None). DB 를 못 읽으면 None (모름)."""
    from backend.db import is_available
    from backend.db.market_cache import get_volume_from_db
    if not is_available():
        return None
    vdf = get_volume_from_db(list(tickers), "1mo")
    out: dict = {t: None for t in tickers}
    if vdf is not None:
        for t in tickers:
            if t in vdf.columns:
                s = vdf[t].dropna()
                if len(s):
                    out[t] = pd.Timestamp(s.index.max()).date()
    return out


def refresh_stale_volume(tickers: list[str]) -> list[str]:
    """거래량이 마지막 확정 세션까지 오지 않은 티커를 지금 받는다. **이 호출이 받아 기대 세션의 거래량이
    들어온** 티커를 돌려준다 (호출자는 그 티커의 캐시를 비운다).

    DB 에 행이 하나도 없는 티커는 받지 않는다 — 그건 `get_close_df` 의 신규 티커 경로(`_sync_refresh`)
    몫이다 (없는 티커를 두 경로가 따로 두드리지 않게). 실패는 로그만 남기고 빈 목록 — 호출자는 있는
    거래량으로 계산하고, 그 기준일을 응답의 `behind` 가 말한다 (§2.3).
    """
    from backend.db.market_cache import get_price_bounds
    from backend.services import shared_cache as sc
    from backend.services.price_source import refresh_prices

    cands = [str(t) for t in dict.fromkeys(tickers) if t and _has_volume_series(str(t))]
    if not cands:
        return []
    expected: dict = {}
    for t in cands:
        try:
            exp = last_session_for(t)
        except Exception:
            _logger.warning("마지막 확정 세션 판정 실패 (%s) — 거래량을 다시 받지 않는다", t, exc_info=True)
            exp = None
        if exp is not None:
            expected[t] = exp
    if not expected:
        return []
    try:
        last = _last_volume_days(list(expected))
    except Exception:
        _logger.warning("거래량 신선도 판정 실패 (%s) — 재수집하지 않는다", list(expected)[:5], exc_info=True)
        return []
    if last is None:
        return []
    stale = [t for t, exp in expected.items() if last.get(t) is None or last[t] < exp]
    if not stale:
        return []
    bounds = get_price_bounds(stale, recent_days=1)
    if bounds is None:
        _logger.warning("거래량 재수집: 보관 범위를 읽지 못했다 (%s) — 이번에는 받지 않는다", stale[:5])
        return []
    stale = [t for t in stale if t in bounds]

    refreshed: list[str] = []
    for t in stale:
        exp = expected[t]
        key = f"volume_refresh:v2:{t}:{exp.isoformat()}"
        fetched_here: dict = {}

        def _fetch(t=t, exp=exp):
            res = refresh_prices([t], period=_CANONICAL_PERIOD, with_volume=True) or {}
            if res.get("failed") and not res.get("written"):
                _logger.warning("거래량 재수집 실패 (%s): %s", t, res.get("failed"))
                return None
            after = (_last_volume_days([t]) or {}).get(t)
            arrived = after is not None and after >= exp
            fetched_here["arrived"] = arrived
            return {"arrived": arrived, "last": after.isoformat() if after else None}

        got = sc.get_or_fetch(
            key, _fetch, ttl=_VOLUME_REFRESH_TTL, neg_ttl=_VOLUME_REFRESH_NEG_TTL,
            ttl_of=lambda v: _VOLUME_REFRESH_TTL if (v or {}).get("arrived") else _VOLUME_REFRESH_EMPTY_TTL,
            label=f"거래량 재수집 {t}")
        if fetched_here.get("arrived"):
            refreshed.append(t)
        elif fetched_here:
            _logger.info("거래량 재수집: %s 는 받았지만 기대 세션 %s 의 거래량이 없다 (출처에 아직 없음 — "
                         "%d초 뒤 다시)", t, exp, _VOLUME_REFRESH_EMPTY_TTL)
        elif got is None:
            pass                        # 최근 실패 — shared_cache 가 이미 남겼다
    if refreshed:
        n = _note_prices_written(refreshed)
        _logger.info("거래량이 뒤처진 %d개 티커를 다시 받았다 (%s) — 종가 프레임 캐시 %d개를 비웠다",
                     len(refreshed), refreshed[:5], n)
    return refreshed


def get_close_df(
    tickers: list[str],
    period: str = "2y",
    ttl: int = 300,
    include_market: bool = True,
    fill: bool = True,
) -> pd.DataFrame:
    """
    1) 메모리 캐시 (TTL 5분) 히트 → 즉시 반환
    2) DB 데이터 즉시 반환 + stale 티커는 백그라운드에서 비동기 갱신
       (사용자 요청이 yfinance를 기다리지 않음)
    3) DB에 데이터 없음 → yfinance 최초 수집 (blocking, 최초 1회만)
    4) DB 미연결 → yfinance 직접 수집

    include_market=True  → ALWAYS_FETCH(시장 지수) 를 tickers에 자동 추가
    include_market=False → 전달된 tickers만 사용

    fill=True  (기본) — ffill + 주말 행 제거. 곡선·공분산 등 기존 소비자 전용.
    fill=False        — 실제 관측치만 남긴 희소 프레임. 일변동률 계산 전용이며
                        주말 행도 보존한다 (암호화폐·환율의 실제 주말 거래).
                        두 뷰는 메모리 캐시 키가 분리돼 서로를 오염시키지 않는다.
    """
    from backend.db.market_cache import get_prices_from_db, save_prices_to_db, get_stale_tickers
    from backend.db import is_available

    all_tickers = list(set(tickers + ALWAYS_FETCH)) if include_market else list(set(tickers))
    if not all_tickers:
        return pd.DataFrame()
    mem_key = f"close_{','.join(sorted(all_tickers))}_{period}{'' if fill else '_raw'}"

    # ① 메모리 캐시 확인 (LRU + TTL)
    now = time.time()
    _hit = _cache_get(mem_key, ttl)
    if _hit is not None:
        return _hit

    # ② DB 우선 경로 — 데이터 있으면 즉시 반환, stale은 백그라운드 갱신
    if is_available():
        gen0 = _prices_written_gen          # DB 를 읽는 동안 다른 갱신이 썼는지 본다 (③)
        # stale = 마지막 확정 세션까지 오지 않은(또는 오래된) 티커 — get_stale_tickers 는
        # 기록 시각뿐 아니라 데이터 날짜를 본다. (max_age 22h: daily 업데이트 주기 기준)
        #
        # 프레임을 **읽기 전에** 잰다. 예전에는 읽은 뒤에 쟀다 — 그 사이 수집기(Cloud Scheduler·
        # 다른 인스턴스의 갱신·확정 종가 백필)가 새 세션을 커밋하면, 그 세션이 없는 프레임이
        # '신선' 판정을 받아 호출자의 ttl(보유 상세 1800초) 동안 캐시됐다 (2026-11-25 적대적 검토
        # verify:rules-ui:4 · regression:2 — 세대 번호 ③은 이 프로세스의 백그라운드 갱신만 잡는다).
        # 먼저 재면 사이에 끼어든 기록은 프레임을 '실제보다 낡게' 보이게 할 뿐이다 — 짧게
        # 캐시되고(②) 곧 다시 읽는다. 반대 방향(뒤처진 프레임을 오래 캐시)은 생기지 않는다.
        stale = get_stale_tickers(all_tickers, max_age_hours=22)
        db_df = get_prices_from_db(all_tickers, period, fill=fill)
        if db_df is not None and not db_df.empty:
            # DB에 전혀 없는 신규 티커(예: 방금 매수한 종목)는 즉시 동기 수집
            missing = [t for t in all_tickers if t not in db_df.columns]
            if missing:
                try:
                    # 호출자가 짧은 기간을 요청했더라도 DB 에는 깊게 적재한다
                    # (FMP 경로는 보관 기간 5년 전체, yfinance 경로는 최소 2년).
                    # 중복·반복 수집 방지는 _sync_refresh (위).
                    fetched = _sync_refresh(missing, period)
                    # 방금 받은 티커의 신선도는 받은 **뒤에**, 그 행을 읽기 **전에** 다시 잰다 —
                    # 읽기 전에 잰 위의 stale 은 그 티커를 '행 없음' 으로 들고 있다. 그대로 두면
                    # 방금 받은 티커를 백그라운드에서 한 번 더 받는다. 받았어도 마지막 세션이
                    # 없으면(야후에 아직 없음) 여기서 다시 stale 로 남는다.
                    still = set(get_stale_tickers(missing, max_age_hours=22))
                    stale = [t for t in stale if t not in missing or t in still]
                    fresh = get_prices_from_db(missing, period, fill=fill)
                    _mark_unfetchable(fetched, fresh.columns if fresh is not None else [])
                    if fresh is not None and not fresh.empty:
                        db_df = pd.concat([db_df, fresh], axis=1)
                        db_df = db_df.loc[:, ~db_df.columns.duplicated()]
                        if fill:
                            db_df = db_df.ffill()
                except Exception as e:
                    _logger.warning(f"신규 티커 즉시 수집 실패: {e}")
            # 주말(토·일) 행 제거 — 장외 데이터가 ffill로 전일과 동일해져 0% 변동률 오류 방지.
            # fill=False 뷰는 실제 관측치만 담고 있으므로 주말 행(암호화폐·환율의 진짜 거래)을 보존한다.
            if fill:
                db_df = db_df[db_df.index.dayofweek < 5]
            if _prices_written_gen != gen0:
                # 읽는 사이 갱신이 새 행을 썼다 — 이 프레임은 이미 낡았을 수 있다. 캐시하지
                # 않고 이번 응답에만 쓴다 (다음 요청이 새 행을 읽는다).
                _logger.info("종가 프레임을 읽는 동안 시세가 갱신됐다 — 캐시하지 않는다 (%d티커)",
                             len(all_tickers))
            else:
                # 뒤처진 프레임은 짧게만 둔다 — 백그라운드 갱신이 곧 그 세션을 쓴다 (위 주석).
                _cache_put(mem_key, db_df, max_age=_BEHIND_FRAME_MAX_AGE if stale else None)
                _remember_close_key(mem_key, all_tickers)
            # 캐시에 넣은 **뒤에** 갱신을 시작한다 — 갱신이 쓰면 방금 넣은 항목을 지울 수 있게.
            if stale:
                _bg_refresh_tickers(stale, period)
            return db_df

        # DB에 데이터 없음 → 최초 수집 (blocking, 이후엔 DB에서 서빙)
        all_stale = stale
        fetched: list[str] = []
        if all_stale:
            try:
                fetched = _sync_refresh(all_stale, period)
            except Exception as e:
                _logger.warning(f"최초 시세 수집 실패: {e}")
            # 받은 뒤·읽기 전에 다시 잰다 (위와 같은 순서) — 받았어도 마지막 세션이 없으면
            # 뒤처진 프레임이다. 예전에는 이 경로가 무조건 호출자의 ttl 로 캐시했다.
            all_stale = get_stale_tickers(all_tickers, max_age_hours=22)
        gen0 = _prices_written_gen
        db_df = get_prices_from_db(all_tickers, period, fill=fill)
        if fetched:
            _mark_unfetchable(fetched, db_df.columns if db_df is not None else [])
        if db_df is not None and not db_df.empty:
            if fill:
                db_df = db_df[db_df.index.dayofweek < 5]
            if _prices_written_gen == gen0:
                _cache_put(mem_key, db_df, max_age=_BEHIND_FRAME_MAX_AGE if all_stale else None)
                _remember_close_key(mem_key, all_tickers)
            return db_df

    # ③ DB 없음 → 출처에서 직접 수집 (폴백 — 미국은 FMP, 나머지는 yfinance)
    try:
        from backend.services.price_source import download_close
        result = download_close(all_tickers, period)
    except Exception as e:
        _logger.warning(f"시세 폴백 수집 실패: {e}")
        return pd.DataFrame()
    if result is None or result.empty:
        # 빈 프레임은 RangeIndex 라 .dayofweek 접근 시 AttributeError → 500 이 된다
        return pd.DataFrame()
    if is_available():
        save_prices_to_db(result)
    if fill and isinstance(result.index, pd.DatetimeIndex):
        result = result[result.index.dayofweek < 5]
    _cache_put(mem_key, result)
    _remember_close_key(mem_key, all_tickers)
    return result


# ── 데이터 기준일 ─────────────────────────────────────────────────────────────
#
# 일봉으로 그리는 화면(시장 국면·기술 차트·페어·신호 점수·종목 상세)은 **마지막 행이
# 며칠인지**를 응답에 싣는다. 한국은 장 마감 뒤 몇 시간 동안 야후 일봉에 막 끝난 세션이
# 없어 market_prices 에도 그날 행이 없다 (2026-11-25 02:40 KST: 11-24 행은 KODEX ETF 9종뿐,
# 삼성전자·코스피는 11-23 에서 끝) — 그동안 이 화면들이 +6.32% 세션을 빼고 조용히 11-23
# 에서 끝났고, 같은 앱의 상단 띠는 11-24 공식 종가를 보였다 (ISSUES R-5).
# 행을 지어내지 않는다 (market_prices 기록은 save_prices_to_db 한 곳 — §2.6). 기준일과
# '마지막 확정 세션보다 뒤처졌는가' 를 함께 실어 화면이 "11/23 종가 기준" 이라고 밝힌다.

# 미국 세션을 따르는 지수 — 이름으로 안다. '^' 지수는 이름에 거래소가 드러나지 않아,
# `uses_us_session_calendar` 의 '모르면 미국' 폴백이 대만(^TWII)·인도(^BSESN) 지수까지 NYSE
# 세션으로 쟀다 (그 나라 휴장일에 '세션 미반영' 경고가 떴다 — 2026-11-25 적대적 검토 correctness:2).
_US_SESSION_INDEXES = frozenset({
    "^GSPC", "^SPX", "^IXIC", "^NDX", "^DJI", "^DJT", "^DJU", "^RUT", "^NYA", "^XAX", "^OEX",
    "^MID", "^SP400", "^SP600", "^W5000", "^SOX", "^VIX", "^VXN",
    "^TNX", "^IRX", "^FVX", "^TYX",
})
# 미국 클래스 주식의 점 표기 (BRK.B · BF.B · HEI.A). 그 밖의 점 접미사는 해외 거래소다
# (.TW · .NS · .SI · .BO …) — 야후·FMP 의 미국 클래스 주식은 보통 하이픈(BRK-B)이다.
_US_CLASS_DOT = (".A", ".B", ".C")


def session_calendar_of(ticker: str) -> "str | None":
    """확정 세션을 무엇으로 재는가 — 'KR' · 'US' · '24H' · None.

      'KR'   KRX (.KS · .KQ · ^KS11 · ^KQ11 · ^KS200)
      'US'   NYSE — **미국 모양으로 알아본 것만** (점 없는 티커·하이픈 클래스 주식·점 클래스 주식,
             위 미국 지수). '모르면 미국' 으로 넘기지 않는다.
      '24H'  암호화폐(-USD)·환율(=X)·선물(=F) — 확정 종가라는 개념이 없다
      None   세션은 있는데 이 리포에 그 캘린더가 없다 (도쿄·홍콩·유럽·대만·인도 …) — 잴 수 없다

    순서는 `market_calendar.price_can_move` 와 같다 — 구체적으로 알아보는 것부터 묻고, 폴백을 쓰지 않는다.
    """
    from backend.services.market_calendar import (
        uses_jp_session_calendar, uses_kr_session_calendar, uses_us_session_calendar,
    )
    t = str(ticker).upper().strip()
    if uses_kr_session_calendar(t):
        return "KR"
    if uses_jp_session_calendar(t):
        return None                  # 도쿄 — 휴장일 캘린더가 이 리포에 없다 (jp_market_status 주석)
    if t.endswith(("-USD", "=X", "=F")):
        return "24H"
    if not uses_us_session_calendar(t):
        return None                  # 등록된 해외 접미사·지수 (.HK · .L · ^HSI · ^FTSE …)
    if t.startswith("^"):
        return "US" if t in _US_SESSION_INDEXES else None
    if "." in t:
        return "US" if t.count(".") == 1 and t.endswith(_US_CLASS_DOT) else None
    return "US"


def _kr_last_settled_session():
    """옛 이름 — `market_calendar.last_settled_kr_session` 을 부른다 (16:00 KST 확정 규칙).

    15:30~16:00 의 일봉을 '확정' 으로 읽으면 기술 차트가 동시호가 전 종가를 12시간 캐시에
    넣고 '11/25 종가 기준' 이라고 적었다 (2026-11-25 검토). 규칙은 캘린더 모듈 한 곳에 있다.
    """
    from backend.services.market_calendar import last_settled_kr_session
    return last_settled_kr_session()


def last_session_for(ticker: str):
    """티커가 속한 거래소의 마지막 **확정** 세션 날짜. 판정할 수 없으면 None.

    시장은 화면이 아니라 티커로 정한다 (한국 화면에서 미국 종목을 열어도 미국 세션).
      한국  오늘은 16:00 KST 뒤에만 (`market_calendar.last_settled_kr_session`) — 그 전에는 직전 KRX 세션
      미국  `market_calendar.last_completed_session` (16:00 ET)
      그 밖 None — 24시간 자산(확정 종가 없음)과 캘린더가 없는 거래소. 둘의 차이는
            `session_calendar_of` 가 말한다 (`data_freshness` 가 False / None 으로 가른다).

    **확정 세션 판정은 이 함수 하나를 거친다** — 기준일 표지(`data_freshness`), 기술 차트 캔들
    캐시의 확정 행 자르기(`routers/signals._fetch_ohlc`), 종목 상세의 세션 확인(`routers/ticker`).
    """
    cal = session_calendar_of(ticker)
    if cal == "KR":
        from backend.services.market_calendar import last_settled_kr_session
        return last_settled_kr_session()
    if cal == "US":
        from backend.services.market_calendar import last_completed_session
        return last_completed_session()
    return None


def _last_24h_day(ticker: str):
    """24시간 자산의 '다 끝난 마지막 일봉' 날짜 (UTC 날짜 기준). 정할 수 없으면 None.

      암호화폐(-USD)  어제 (UTC) — 주말·휴일도 거래한다. 오늘 봉은 아직 진행 중이다.
      환율(=X)        어제 이전의 마지막 평일 (UTC) — 주말에는 시장이 닫힌다 (금 17:00 → 일 17:00 ET).
      선물(=F)        None — 거래소 휴장일 캘린더가 이 리포에 없다.

    일봉의 날짜는 출처(FMP·야후)가 UTC 날짜로 준다. 시계는 market_calendar 를 지난다 (시험이 고정한다).
    """
    from backend.services.market_calendar import now_et
    t = str(ticker).upper().strip()
    today = now_et().astimezone(timezone.utc).date()
    if t.endswith("-USD"):
        return today - timedelta(days=1)
    if t.endswith("=X"):
        d = today - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d
    return None


def _as_of_day(as_of) -> "str | None":
    """기준일 → 'YYYY-MM-DD'. 날짜로 읽을 수 없으면(None·NaT·NaN·빈 문자열·'nan') None.

    예전에는 `str(as_of)[:10]` 이라 빈 Series 의 `index.max()`(NaT)가 'NaT', NaN 이 'nan' 이 됐고,
    둘 다 문자열 비교로 '2026-…' 보다 커서 behind=False 로 나갔다 — 모르는 것을 '최신' 이라고
    말했다 (§2.3).
    """
    if as_of is None:
        return None
    try:
        if pd.isna(as_of):
            return None
    except (TypeError, ValueError):
        pass                      # 목록 같은 값 — 아래에서 날짜 모양인지 본다
    s = str(as_of)[:10]
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return None
    return s


def data_freshness(ticker: str, as_of) -> dict:
    """응답에 싣는 기준일 표지 — {"as_of", "expected_as_of", "behind"}.

      as_of           데이터의 마지막 날짜 (YYYY-MM-DD). 데이터가 없으면 None.
      expected_as_of  그 티커 시장의 마지막 확정 세션. 판정 대상이 아니거나 모르면 None.
      behind          as_of 가 expected_as_of 보다 앞서면 True. **모르면 None** —
                      캘린더 판정이 실패한 것을 '최신' (False) 으로 말하지 않는다 (§2.3).
                      False 는 '확인했다(또는 확정 세션이 없는 24시간 자산이다)' 는 뜻이다.
    """
    as_of_s = _as_of_day(as_of)
    try:
        exp = last_session_for(ticker)
    except Exception:
        _logger.warning("마지막 확정 세션 판정 실패 (%s) — 뒤처짐을 모른다고 적는다", ticker,
                        exc_info=True)
        return {"as_of": as_of_s, "expected_as_of": None, "behind": None}
    if exp is None:
        # 24시간 자산(암호화폐·환율·선물)은 '확정 세션' 이 없다. 그래도 일봉은 날마다 생긴다 —
        # 암호화폐는 주말에도, 환율은 평일마다. 그 마지막 날(`_last_24h_day`)까지 와야 최신이다.
        # 예전에는 24시간 자산이면 무조건 False 라, 주말 봉이 빠진 BTC-USD 국면이 금요일에서 끝나고도
        # '최신' 이었다 (QA 2026-11-30). 그 날을 정하지 못하는 것(선물 — 거래소 휴장일이 이 리포에
        # 없다)만 예전처럼 False 다.
        # 캘린더가 없는 거래소(.T · .HK · ^N225 · .TW …)는 세션이 있는데 잴 수 없다 — 모름(None).
        # 예전에는 둘 다 False 라, 며칠 묵은 7203.T 국면에 화면이 '마지막으로 끝난 세션' 이라고
        # 적었다 (2026-11-25 적대적 검토 correctness:2, §2.3).
        if session_calendar_of(ticker) != "24H":
            return {"as_of": as_of_s, "expected_as_of": None, "behind": None}
        try:
            day = _last_24h_day(ticker)
        except Exception:
            _logger.warning("24시간 자산의 마지막 일봉 날짜 판정 실패 (%s) — 뒤처짐을 모른다고 적는다",
                            ticker, exc_info=True)
            return {"as_of": as_of_s, "expected_as_of": None, "behind": None}
        if day is None:
            return {"as_of": as_of_s, "expected_as_of": None, "behind": False}
        exp_s = day.isoformat()
        if as_of_s is None:
            return {"as_of": None, "expected_as_of": exp_s, "behind": None}
        return {"as_of": as_of_s, "expected_as_of": exp_s, "behind": as_of_s < exp_s}
    exp_s = exp.isoformat()
    if as_of_s is None:
        return {"as_of": None, "expected_as_of": exp_s, "behind": None}
    return {"as_of": as_of_s, "expected_as_of": exp_s, "behind": as_of_s < exp_s}


def _get_sector_etf_df_1mo(ttl: int = 300, market: str = "US") -> pd.DataFrame:
    """섹터 ETF 의 최근 1개월 일봉 종가 (장중이면 마지막 행이 오늘의 현재가).

    미국(FMP 경로): DB 일봉(get_close_df) + 오늘 칸에 live_quotes 의 현재가.
      예전에는 프로세스마다 5분에 한 번 11종목을 yfinance 로 통째로 받았다.
      지금은 일봉은 DB 에서 읽고, 오늘 값만 공용 스냅샷(60초)에서 얹는다.
    한국·FMP 키 없음: 예전 그대로 yfinance 1mo.
    """
    tickers = [etf for _, etf in sector_etfs_for(market)]
    from backend.services.price_source import route
    via_db = market == "US" and bool(tickers) and all(route(t)[0] == "fmp" for t in tickers)

    def _fetch_yf():
        from backend.db.market_cache import _yf_sem
        with _yf_sem:
            data = yf.download(
                tickers, period="1mo", progress=False,
                auto_adjust=True, threads=False
            )
        df = data["Close"].ffill() if isinstance(data.columns, pd.MultiIndex) else data.ffill()
        # 주말(토·일) 행 제거 — ffill로 채워진 주말 행이 0% 변동률을 만드는 버그 방지
        return df[df.index.dayofweek < 5]

    if via_db:
        # 캐시 키에 시장을 넣지 않으면 미국 섹터 값이 한국 화면에 그대로 나온다.
        return _cached(f"sector_etf_1mo:{market}", ttl,
                       lambda: _sector_etf_df_from_db(tickers, ttl))

    # yfinance 경로(한국): 모든 사용자에게 같은 9종목 1개월 — 공용 캐시(DB)로 인스턴스를
    # 넘어 나눠 쓰고, 동시에 열린 요청은 한 번만 받는다 (services/shared_cache). 예전에는
    # 인스턴스마다 5분에 한 번, 만료 순간엔 요청 수만큼 yf.download 를 불렀다.
    # 빈 응답(레이트리밋)은 값으로 남기지 않는다 — 1분만 기억하고 빈 프레임을 준다.
    from backend.services import shared_cache

    def _fetch_ok():
        df = _fetch_yf()
        return df if df is not None and not df.empty else None

    got = shared_cache.get_or_fetch(
        f"sector_etf_1mo:v1:{market}", _fetch_ok, ttl=ttl, neg_ttl=60,
        encode=shared_cache.encode_frame, decode=shared_cache.decode_frame,
        label=f"섹터 ETF 1개월 ({market})")
    return got if got is not None else pd.DataFrame()


def _sector_etf_df_from_db(tickers: list[str], ttl: int = 300) -> pd.DataFrame:
    """미국 섹터 ETF: DB 일봉 + (정규장이 열린 뒤) 오늘 칸에 현재가.

    오늘 칸을 언제 채우나 — us_market_status():
      open   정규장 중. DB 에는 오늘 행이 없다(save_prices_to_db 가 미확정 당일을
             거른다) → 현재가를 오늘 칸에 넣는다.
      post   마감 후. 수집기가 오늘 종가를 이미 넣었으면 DB 값을 그대로 둔다.
             아직이면 현재가(= FMP quote 의 정규장 종가)를 넣는다. get_quotes 의
             확정 종가 백필이 그 종가를 DB·스냅샷에 채워 두므로 묵은 장중 스냅샷이
             종가 자리에 들어가지 않는다.
      pre · closed  넣지 않는다. 프리마켓의 quote 가격은 전일 종가라, 넣으면
             1D 가 0% 로 '보합' 처럼 보인다 (예전 yfinance 일봉도 이 시간에는 오늘
             행이 없었다).
    현재가를 못 받은 종목은 오늘 칸이 비고 ffill 로 전일 종가가 들어간다 — 그
    사실은 live_quotes 가 로그로 남긴다.
    """
    df = get_close_df(tickers, period="1mo", ttl=ttl, include_market=False)
    if df is None or df.empty:
        _logger.warning("미국 섹터 ETF 일봉이 DB 에 없다 (%d종목)", len(tickers))
        return pd.DataFrame()
    df = df[[t for t in tickers if t in df.columns]].copy()

    from backend.services.market_calendar import now_et, us_market_status
    status = us_market_status()
    if status not in ("open", "post"):
        return df
    today = pd.Timestamp(now_et().date())
    if status == "post" and today in df.index:
        return df
    try:
        from backend.services.live_quotes import get_quotes
        quotes = get_quotes(tickers, max_age=60) or {}
    except Exception:
        _logger.warning("섹터 ETF 현재가 조회 실패 — 1D 는 전일 종가 기준으로 나간다",
                        exc_info=True)
        return df
    injected = 0
    for t in tickers:
        px = (quotes.get(t) or {}).get("price")
        try:
            px = float(px)
        except (TypeError, ValueError):
            continue
        if px > 0 and t in df.columns:
            df.loc[today, t] = px
            injected += 1
    if injected:
        df = df.sort_index().ffill()
        df = df[df.index.dayofweek < 5]
    if injected < len(df.columns):
        _logger.warning("섹터 ETF 현재가 %d/%d종목 — 나머지는 오늘 칸이 전일 종가다",
                        injected, len(df.columns))
    return df


def get_sector_changes(market: str = "US") -> dict[str, float]:
    """{ 'XLK': 1.23, 'XLF': -0.45, ... } 형태로 섹터 ETF 1일 등락률 반환.

    빈 dict 는 **"등락을 구할 수 없었다"** 이지 "모든 섹터가 보합" 이 아니다.
    예전에는 세 갈래(데이터 없음 · 관측 부족 · 예외)가 전부 로그 없이 `{}` 로
    합쳐져, 호출자도 운영자도 무엇이 일어났는지 알 수 없었다 (§1.3).
    지금은 어느 쪽인지 로그에 남는다. 반환값은 그대로 `{}` 다 — 호출자
    계약을 바꾸지 않는다.
    """
    try:
        df = _get_sector_etf_df_1mo(market=market)
        if df.empty or len(df) < 2:
            _logger.warning("[%s] 섹터 등락: 가격 프레임이 %s — 등락을 구할 수 없다",
                            market, "비어 있다" if df.empty else f"{len(df)}행뿐이다")
            return {}
        df = df[df.index.dayofweek < 5]  # 주말 행 제거
        if df.empty or len(df) < 2:
            _logger.warning("[%s] 섹터 등락: 주말 제거 후 %d행 — 등락을 구할 수 없다",
                            market, len(df))
            return {}
        cur, prev = df.iloc[-1], df.iloc[-2]
        result = {}
        for _, etf in sector_etfs_for(market):
            if etf in df.columns:
                c, p = cur.get(etf), prev.get(etf)
                if pd.notna(c) and pd.notna(p) and p:
                    result[etf] = (float(c) / float(p) - 1) * 100
        want = len(sector_etfs_for(market))
        if len(result) < want:
            # 일부만 구해진 것도 신호다. 짧아진 목록은 "그 섹터가 없다" 로
            # 읽히지 "값을 못 구했다" 로 읽히지 않는다.
            missing = [e for _, e in sector_etfs_for(market) if e not in result]
            _logger.warning("[%s] 섹터 등락 %d/%d — 빠짐: %s",
                            market, len(result), want, ", ".join(missing[:6]))
        return result
    except Exception:
        _logger.warning("[%s] 섹터 등락 계산 실패 — 빈 dict 를 돌려준다", market, exc_info=True)
        return {}


def get_sector_table(market: str = "US") -> list[dict]:
    """섹터 ETF 상세 테이블: 1D/1W/1M/3M/6M 변동률 포함.

    1D/1W: _get_sector_etf_df_1mo() (미국: DB 일봉 + 오늘 현재가 · 한국: yfinance — 장 중 실시간 반영)
    1M/3M/6M: get_close_df(6mo) (DB 일봉 — 긴 기간 정확도 우선)
    """
    try:
        df_1mo = _get_sector_etf_df_1mo(market=market)
        if df_1mo.empty or len(df_1mo) < 2:
            return []

        # 주말 행 제거 후, 장 마감 후 ffill 아티팩트(마지막 두 행 동일) 제거
        df_1mo = df_1mo[df_1mo.index.dayofweek < 5]
        if len(df_1mo) >= 2 and (df_1mo.iloc[-1] == df_1mo.iloc[-2]).all():
            df_1mo = df_1mo.iloc[:-1]
        if len(df_1mo) < 2:
            return []

        cur     = df_1mo.iloc[-1]
        prev_1d = df_1mo.iloc[-2]
        prev_1w = df_1mo.iloc[-6] if len(df_1mo) >= 6 else df_1mo.iloc[0]

        # 중장기 기간은 DB 6개월 일봉 사용.
        # 이 시장의 ETF 로 받아야 한다. 미국 상수를 그대로 쓰면 한국 ETF 가
        # 프레임에 없어 아래 조회가 전부 빗나가고, 1M/3M/6M 이 통째로 0.0 이 된다.
        etf_tickers = [etf for _, etf in sector_etfs_for(market)]
        df_6mo  = get_close_df(etf_tickers, period="6mo", ttl=300, include_market=False)
        prev_1m = df_6mo.iloc[-22]  if len(df_6mo) >= 22  else df_6mo.iloc[0] if not df_6mo.empty else prev_1d
        prev_3m = df_6mo.iloc[-66]  if len(df_6mo) >= 66  else df_6mo.iloc[0] if not df_6mo.empty else prev_1d
        prev_6m = df_6mo.iloc[-132] if len(df_6mo) >= 132 else df_6mo.iloc[0] if not df_6mo.empty else prev_1d

        def _chg(c, p):
            """계산 불가는 None. 0.0 으로 돌려주면 '보합'과 구분되지 않는다."""
            if p is None or pd.isna(c) or pd.isna(p) or float(p) == 0:
                return None
            return round((float(c) / float(p) - 1) * 100, 2)

        rows = []
        for label, etf in sector_etfs_for(market):
            if etf not in df_1mo.columns:
                continue
            c = cur.get(etf)
            if pd.isna(c):
                continue
            rows.append({
                "sector":        label,
                "etf":           etf,
                "price":         round(float(c), 2),
                "change_1d_pct": _chg(c, prev_1d.get(etf)),
                "change_1w_pct": _chg(c, prev_1w.get(etf)),
                # 기본값을 현재가(c)로 두면 변동률이 0% 로 조작된다 → None 으로 둔다.
                "change_1m_pct": _chg(c, prev_1m.get(etf)),
                "change_3m_pct": _chg(c, prev_3m.get(etf)),
                "change_6m_pct": _chg(c, prev_6m.get(etf)),
            })
        return rows
    except Exception:
        _logger.warning("[%s] 섹터 테이블 계산 실패 — 빈 목록을 돌려준다", market, exc_info=True)
        return []


# ── FRED 거시경제 ────────────────────────────────────────────────────────────────

_FRED_FAIL_TTL = 120     # 실패는 2분만 기억한다 — 예전에는 실패 dict 가 1시간 메모리에 박혔다


def get_fred_macro(ttl: int = 3600) -> dict:
    """미국 거시지표 (FRED). 공용 캐시(DB) 를 거친다 — 인스턴스마다 한 시간에 한 번씩
    따로 받지 않는다 (services/shared_cache). 실패하면 값 없는 dict(source='fallback')."""
    def _fetch():
        try:
            import pandas_datareader.data as web
            start = datetime.now() - timedelta(days=500)
            series = ["FEDFUNDS", "UNRATE", "DGS10", "DGS2", "CPIAUCSL", "A191RL1Q225SBEA", "BAMLH0A0HYM2"]
            df = web.DataReader(series, "fred", start)

            def _last(col):
                s = df[col].dropna() if col in df else pd.Series(dtype=float)
                return float(s.iloc[-1]) if len(s) else None

            # `or` 를 쓰면 안 된다. `_last` 는 값이 없을 때만 None 을 주는데
            # `or` 는 실측 0.0 도 거짓으로 보고 폴백으로 갈아치운다. 제로금리
            # (2008-2015, 2020-2022)에 FEDFUNDS 는 실제로 0 에 가까웠다 —
            # 그 시기를 조회하면 "기준금리 5.33%" 가 실측값인 척 나갔다.
            #
            # 그리고 읽지 못한 값은 하드코딩 상수로 메우지 않는다. 아래
            # `source` 가 "FRED" 인지만 보고 실측으로 취급하는 소비자가 있는데
            # (ai_analysis.build_macro_block), 성공 경로에서 상수를 섞으면
            # 그 판단이 조용히 무너진다. 없으면 None 이고, 무엇이 없었는지
            # `missing` 에 적는다.
            fed_rate     = _last("FEDFUNDS")
            unemployment = _last("UNRATE")
            y10          = _last("DGS10")
            y2           = _last("DGS2")
            t10y2y       = round(y10 - y2, 3) if (y10 is not None and y2 is not None) else None

            # CPI 는 전년동월비라 13개월이 필요하다. 모자라면 계산 불가지
            # 3.4% 가 아니다 — 예전에는 그 상수를 넣어 실측값처럼 내보냈다.
            cpi = None
            if "CPIAUCSL" in df:
                cpi_s = df["CPIAUCSL"].dropna()
                if len(cpi_s) >= 13:
                    cpi = round((float(cpi_s.iloc[-1]) / float(cpi_s.iloc[-13]) - 1) * 100, 2)

            gdp = None
            if "A191RL1Q225SBEA" in df:
                gdp_s = df["A191RL1Q225SBEA"].dropna()
                if len(gdp_s) > 0:
                    gdp = round(float(gdp_s.iloc[-1]), 2)

            hy_raw = _last("BAMLH0A0HYM2")
            bamlh0a0hym2 = round(hy_raw * 100, 1) if hy_raw is not None else None

            out = {
                "fed_rate":      round(fed_rate, 2) if fed_rate is not None else None,
                "unemployment":  round(unemployment, 2) if unemployment is not None else None,
                "cpi":           cpi,
                "gdp":           gdp,
                "y10":           round(y10, 3) if y10 is not None else None,
                "y2":            round(y2, 3) if y2 is not None else None,
                "t10y2y":        t10y2y,
                "bamlh0a0hym2":  bamlh0a0hym2,
                "source":        "FRED",
            }
            missing = [k for k, v in out.items() if k != "source" and v is None]
            if missing:
                _logger.warning(f"FRED 거시지표 일부 없음: {', '.join(missing)}")
            out["missing"] = missing
            # 지표마다 **언제 값인지** (QA 2026-11-30 — 화면에 기준일이 없어 한 달 묵은 CPI 와
            # 어제 금리가 같은 시점처럼 보였다). 값이 없는 지표는 기준일도 없다.
            # `missing` 계산 뒤에 붙인다 — 위 목록은 값 필드만 본다.
            def day(col):
                return _fred_as_of(df, col, "D")
            as_of = {
                "fed_rate":     _fred_as_of(df, "FEDFUNDS", "M"),
                "unemployment": _fred_as_of(df, "UNRATE", "M"),
                "cpi":          _fred_as_of(df, "CPIAUCSL", "M"),
                "gdp":          _fred_as_of(df, "A191RL1Q225SBEA", "Q"),
                "y10":          day("DGS10"),
                "y2":           day("DGS2"),
                # 두 금리 중 **이른** 날 — 스프레드는 둘이 다 있는 날까지만 말할 수 있다.
                "t10y2y":       min(filter(None, [day("DGS10"), day("DGS2")]), default=None),
                "bamlh0a0hym2": day("BAMLH0A0HYM2"),
            }
            out["as_of"] = {k: (v if out.get(k) is not None else None) for k, v in as_of.items()}
            return out
        except Exception as e:
            # 예전에는 여기서 하드코딩 상수를 돌려줬다. `source: "fallback"` 으로
            # 표시는 했지만 그 표시를 보는 소비자는 프롬프트 쪽 하나뿐이고,
            # 화면은 그 숫자를 그대로 그렸다 — 조회가 실패한 날에도 "기준금리
            # 5.33%" 가 정상처럼 떴다. 그럴듯한 가짜 숫자가 빈칸보다 나쁘다.
            _logger.warning(f"FRED 거시지표 조회 실패 — 값 없이 반환: {e}")
            return None

    from backend.services import shared_cache
    # v2: 응답에 `as_of`(지표별 기준 시점)가 붙었다 — v1 행에는 없다.
    out = shared_cache.get_or_fetch(
        "fred_macro:v2:US", _fetch, ttl=ttl, neg_ttl=_FRED_FAIL_TTL,
        # 일부만 받았으면(시리즈 하나가 비었다) 10분만 둔다 — 한 시간 동안 빈칸으로 박히지 않게.
        ttl_of=lambda v: min(ttl, 600) if v.get("missing") else ttl,
        label="FRED 거시지표")
    if out is None:
        keys = ["fed_rate", "unemployment", "cpi", "gdp",
                "y10", "y2", "t10y2y", "bamlh0a0hym2"]
        return {**{k: None for k in keys}, "source": "fallback", "missing": keys,
                "as_of": {k: None for k in keys}}
    return dict(out)


def _fred_as_of(df, col: str, freq: str) -> "str | None":
    """FRED 열의 마지막 관측 시점 — 주기에 맞는 모양으로.

    'D' → '2026-11-27' · 'M' → '2026-10' (월간 시리즈의 인덱스는 그 달 1일이라 날짜로
    쓰면 '10월 1일 값' 으로 읽힌다) · 'Q' → '2026-Q3'. 열이 없거나 비면 None.
    """
    try:
        s = df[col].dropna() if col in df else None
        if s is None or not len(s):
            return None
        ts = pd.Timestamp(s.index[-1])
    except Exception:
        _logger.warning("FRED 기준일 읽기 실패 (%s)", col, exc_info=True)
        return None
    if freq == "M":
        return ts.strftime("%Y-%m")
    if freq == "Q":
        return f"{ts.year}-Q{(ts.month - 1) // 3 + 1}"
    return ts.strftime("%Y-%m-%d")


# ── 뉴스 ────────────────────────────────────────────────────────────────────────

# 시장 뉴스(MACRO) 검색어 — 시장별. 예전에는 시장과 무관하게 ^GSPC·^IXIC·^TNX 로
# 고정이라 한국 화면에 미국 지수 뉴스만 나갔다 (§1.1).
_MACRO_NEWS_QUERIES = {
    "US": ["^GSPC", "^IXIC", "^TNX"],
    "KR": ["^KS11", "^KQ11", "USDKRW=X"],
}
# 미국 시장 뉴스는 FMP 키가 있으면 FMP 일반 뉴스(news/general-latest) 한 번으로
# 받는다 — 야후 검색 세 번 대신. 키가 없으면 위의 야후 검색어를 쓴다.
_FMP_GENERAL_NEWS = "__fmp_general_news__"

# 한국 뉴스는 네이버 뉴스 검색이 먼저다 (ISSUES Q-3). 야후 검색어(위 KR 목록) 자리에
# 쓸 네이버 검색어와 "제목에 이 말이 있어야 한다" 는 거름말. 네이버를 못 쓰면
# (키·권한·네트워크) 그 자리는 위의 야후 검색어로 내려간다 — 예전 동작 그대로.
_NAVER_MACRO_QUERY = {
    "^KS11":    ("코스피", "코스피"),
    "^KQ11":    ("코스닥", "코스닥"),
    "USDKRW=X": ("원달러 환율", "환율"),
}


def _naver_news_items(symbol: str, tag: str, max_n: int) -> "list[dict] | None":
    """한국 뉴스 한 자리를 네이버에서. **None 이면 야후로 내려가라는 뜻**이다.

    빈 목록은 "네이버는 됐는데 그 종목 기사가 없다" 다 — 폴백하지 않는다.
    종목은 **한국어 이름**으로 찾는다 (코드 '005930' 으로 찾으면 숫자가 든 아무 기사나
    나온다). 이름을 모르면 None — 코드로 찾지 않는다.
    """
    from backend.services import naver_news
    if tag == "MACRO":
        spec = _NAVER_MACRO_QUERY.get(symbol)
        if spec is None:
            return None
        query, needle = spec
    else:
        if not str(symbol).upper().endswith((".KS", ".KQ")):
            return None
        try:
            from backend.services.korea_universe import news_query_name
            query = news_query_name(symbol)
        except Exception:
            _logger.warning("한국 종목명 조회 실패 (%s) — 뉴스는 야후 경로로", symbol, exc_info=True)
            return None
        if not query:
            return None
        needle = query
    try:
        # 최신순 100건을 받아 **제목에** 이름이 든 기사만 남긴다. 최신순 상위는 본문에
        # 이름이 지나가듯 나온 기사가 대부분이라 20건이면 제목 일치가 0–1건이었다
        # (2026-11-23 실측: 100건 중 삼성전자 6 · SK하이닉스 9 · 코스피 13). 호출은 한 번이다.
        hits = naver_news.search_news(query, display=100, market="KR", must_contain=needle)
    except naver_news.NaverNewsUnavailable:
        return None          # 경고는 naver_news 가 실패 창마다 한 번 남겼다
    return [{"ticker": tag, "headline": n["title"], "url": n["url"], "datetime": n["datetime"]}
            for n in hits[:max_n]]


def _fmp_published_unix(s) -> "int | None":
    """FMP 뉴스의 publishedDate("2026-11-21 09:49:34") → 유닉스 초.

    시간대 표기가 없다. 미 동부 시각으로 읽는다 — 토요일 16:07 UTC 에 받은
    최신 기사가 "09:49:34" 였다(동부로 읽으면 1시간 18분 전, UTC 로 읽으면
    6시간 전). 못 읽으면 None.
    """
    if not s:
        return None
    try:
        ts = pd.Timestamp(str(s))
        if ts.tzinfo is None:
            ts = ts.tz_localize("America/New_York", ambiguous="NaT", nonexistent="shift_forward")
        if pd.isna(ts):
            return None
        return int(ts.timestamp())
    except Exception:
        return None


def get_portfolio_news(tickers: list[str], max_per: int = 2, max_macro: int = 4, ttl: int = 600,
                       market: str = "US") -> list[dict]:
    """보유 종목 뉴스 + 시장 뉴스.

    `yf.Ticker(t).news` 를 쓰지 않는다 — 그 엔드포인트가 404 를 `[]` 로 돌려줘서
    (2026-10) 이 탭이 늘 비어 있었다. 종목 뉴스는 데일리 브리프와 같은
    `daily_report._fetch_yf_news`(야후 검색 + 이 종목 기사만 거르기)를 쓴다.

    캐시는 **자리(종목·시장 뉴스 검색어) 단위**의 공용 캐시(DB)다 (services/shared_cache).
    예전에는 키가 '이 사용자의 보유 종목 조합' 이라 같은 AAPL 뉴스를 포트폴리오 조합마다,
    인스턴스마다 다시 받았고, 한 종목이 실패하면 그 빈칸이 묶음째 10분 박혔다.
    """
    from backend.services import shared_cache

    def _fetch():
        def _extract(news_list, tag, max_n):
            out = []
            for n in news_list[:max_n]:
                content = n.get("content", n)
                headline = content.get("title") or n.get("title") or n.get("headline")
                url = (
                    (content.get("canonicalUrl") or {}).get("url")
                    or content.get("url")
                    or n.get("link")
                    or n.get("url")
                    or ""
                )
                ts = content.get("pubDate") or n.get("providerPublishTime")
                if not headline:
                    continue
                if isinstance(ts, str):
                    try:
                        pub_unix = int(pd.to_datetime(ts).timestamp())
                    except Exception:
                        pub_unix = int(datetime.now().timestamp())
                elif isinstance(ts, (int, float)):
                    pub_unix = int(ts)
                else:
                    pub_unix = int(datetime.now().timestamp())
                out.append({"ticker": tag, "headline": headline.strip(), "url": url, "datetime": pub_unix})
            return out

        def _fetch_one(symbol, tag, max_n):
            if market == "KR":
                naver = _naver_news_items(symbol, tag, max_n)
                if naver is not None:
                    return naver
            try:
                if symbol == _FMP_GENERAL_NEWS:
                    from backend.services import fmp
                    out = []
                    for n in fmp.general_news(limit=max_n):
                        title = (n.get("title") or "").strip()
                        if not title:
                            continue
                        ts = _fmp_published_unix(n.get("publishedDate"))
                        out.append({"ticker": tag, "headline": title, "url": n.get("url") or "",
                                    "datetime": ts if ts is not None else int(datetime.now().timestamp())})
                    return out
                if tag == "MACRO":
                    news = yf.Search(symbol, news_count=max_n * 2, max_results=0).news or []
                    return _extract(news, tag, max_n)
                from backend.services.daily_report import _fetch_yf_news
                return [{"ticker": tag, "headline": n["title"].strip(), "url": n.get("link") or "",
                         "datetime": int(n["_ts"]) if n.get("_ts") else int(datetime.now().timestamp())}
                        for n in _fetch_yf_news(symbol, max_items=max_n)]
            except Exception:
                # 빈 목록은 '뉴스 없음' 과 같아 보인다 — 실패는 로그로 남긴다 (§1.3).
                # None 은 '받지 못함' — 공용 캐시가 값으로 남기지 않고 2분만 기억한다.
                _logger.warning("뉴스 조회 실패 (%s)", symbol, exc_info=True)
                return None

        def _key(symbol, tag, max_n):
            # 키: 화면 시장(한국 화면은 네이버가 먼저라 결과가 다르다) + 자리 + 건수.
            return f"news:v1:{market}:{tag}:{symbol}:{max_n}"

        # 종목 뉴스 + 매크로 뉴스를 한 번에 병렬 조회
        from backend.services import fmp as _fmp
        if market == "US" and _fmp.enabled():
            # 야후 검색어 셋이 각각 max_macro 건을 주던 것과 같은 양을 한 번에 받는다.
            macro_sources = [(_FMP_GENERAL_NEWS, "MACRO",
                              max_macro * len(_MACRO_NEWS_QUERIES["US"]))]
        else:
            macro_sources = [(q, "MACRO", max_macro) for q in _MACRO_NEWS_QUERIES.get(market, _MACRO_NEWS_QUERIES["US"])]
        tasks = [(t, t, max_per) for t in tickers] + macro_sources

        # 자리마다 get_or_fetch 를 따로 부르면 자리당 DB 왕복 넷이 12폭으로 열린다 — 묶음으로
        # (DB 는 묶음당 읽기·표식·쓰기·해제 한 문장씩, 출처 호출만 12폭 병렬).
        fetches = {_key(s, t, m): (lambda s=s, t=t, m=m: _fetch_one(s, t, m)) for s, t, m in tasks}
        labels = {_key(s, t, m): f"뉴스 {s}" for s, t, m in tasks}
        got = shared_cache.get_or_fetch_many(fetches, ttl=ttl, neg_ttl=120, label=labels.get,
                                             max_workers=12)
        items = []
        for k in fetches:
            items.extend(got.get(k) or [])

        items.sort(key=lambda x: x["datetime"], reverse=True)
        # 시장 뉴스 검색어(지수 셋)는 같은 기사를 겹쳐 돌려준다 — 같은 기사가 세 번 나왔다.
        # 링크(없으면 제목)로 한 번만 남긴다. 최신순 정렬 뒤라 남는 것은 가장 앞의 것이다.
        seen, uniq = set(), []
        for it in items:
            k = (it.get("url") or "").split("?")[0] or it["headline"].lower()
            if k in seen:
                continue
            seen.add(k); uniq.append(it)
        return uniq[:18]

    return _fetch()


# ── 실적/배당 ────────────────────────────────────────────────────────────────────

_EARN_FAIL_TTL = 120     # 한 칸이라도 조회가 실패한 행은 2분만 둔다 ('N/A' 가 한 시간 박히지 않게)


def get_earnings_dividends(tickers: list[str], ttl: int = 3600) -> list[dict]:
    """종목별 다음 실적일·배당락일·배당수익률.

    `earn_date`·`div_date` 는 옛 모양("Jan 27" — 연도 없음, 영어 월)을 그대로 둔다(다른
    호출부 호환). 날짜를 **아는 행에만** `earn_date_iso`·`div_date_iso`("2027-01-27")가
    붙는다 — 화면은 이것을 시장 표기로 바꿔 그린다 (QA 2026-11-30: 한국 화면에 'Jan 27').
    모르는 날짜에 키를 만들지 않는 것은 실패 행의 모양을 예전과 같게 두려는 것이다.

    배당락일은 선언된 다음 배당락일(오늘 뒤 `_DIV_UPCOMING_MAX_DAYS` 안) → 최근 배당락일
    (`_DIV_DATE_MAX_AGE_DAYS` 안) 순이다 (`_pick_div_date`). 그보다 오래된 배당락일은 싣지
    않는다 — 2008년 뒤로 배당이 없는 대한전선이 '배당락일 2008.12.29 · 0.00%' 로 나갔다
    (운영 실측 2026-12-02, 야후 `dividends` 의 마지막 행이 그대로 실렸다).

    배당을 주지 않는 것이 확인된 종목은 `no_dividend: True` 가 붙고 `div_yield` 는 None 이다 —
    화면은 '배당 없음' 으로 적는다. 0.00% 로 적지 않는다 ('모름' 과 화면에서 구별되지 않던
    0.00% 를 운영자가 위장으로 봤다). 키는 확인된 행에만 붙는다.

    캐시는 **종목 단위**의 공용 캐시(DB)다 (services/shared_cache). 예전 키는 '이 사용자의
    보유 종목 조합' 이라 같은 종목을 조합마다·인스턴스마다 FMP 두 번(실적·배당)씩 다시 받았다.
    """
    from backend.services import shared_cache

    def _fetch_one(t: str) -> dict:
        from backend.services.price_source import fmp_symbol
        sym = fmp_symbol(t)
        if sym is not None:
            return _earnings_dividends_fmp(t, sym)
        earn_date = "N/A"
        div_date  = "-"
        div_yield = None
        no_dividend = False
        iso: dict = {}           # earn_date_iso / div_date_iso — 아는 것만 (_with_iso)
        failed = False
        cal_ex = None            # 야후 calendar 의 'Ex-Dividend Date' (선언된 다음 배당락일일 수 있다)
        try:
            tk = yf.Ticker(t)
            try:
                cal = tk.calendar
                if isinstance(cal, dict) and "Earnings Date" in cal:
                    ed = cal["Earnings Date"]
                    if isinstance(ed, list) and ed:
                        earn_date = ed[0].strftime("%b %d")
                        iso["earn_date_iso"] = ed[0].strftime("%Y-%m-%d")
                if isinstance(cal, dict):
                    cal_ex = _as_date(cal.get("Ex-Dividend Date"))
            except Exception as e:
                # 실패하면 "N/A" 가 나가는데 그건 "실적 일정 없음" 과 같은 모양이다
                # (ISSUES C). 값은 그대로 두되 종목별로 남긴다 — debug 는 운영에서
                # 안 보인다.
                _logger.warning("실적 일정 조회 실패 (%s) — N/A 로 나간다: %s", t, e)
                failed = True
            try:
                divs = tk.dividends
                kr = _is_kr_listed(t)
                today = _kr_today() if kr else _us_today()
                paid = _div_dates(divs)
                picked = _pick_div_date([d for d in paid if d <= today],
                                        [d for d in (*paid, cal_ex) if d is not None and d > today],
                                        today)
                if kr:
                    # 한국 종목은 야후 dividendYield 를 쓰지 않는다 (ISSUES D-1). 야후가
                    # 일회성 특별배당을 분기 배당처럼 ×4 로 연환산한다 — 삼성전자 10.05%
                    # (dividendRate 18,404 = 특별배당 4,601 × 4). 최근 12개월 실지급 합을
                    # 현재가로 나눈다 (약 5,913 / 183,100 ≈ 3.2%). 종목 상세와 같은 함수다.
                    # 이력이 비면 현재가를 물으러 가지 않는다 — 어차피 '모름' 이다.
                    has_divs = bool(paid)
                    y = None
                    if has_divs:
                        px = _live_price(t)
                        if px is None:
                            # 배당 이력은 있는데 현재가를 못 받았다 (레이트리밋 등 일시적) —
                            # '모름' 을 공용 캐시에 한 시간 남기지 않게 실패한 행으로 표시한다.
                            failed = True
                        y = ttm_dividend_yield(divs, px, today=today)
                    if (has_divs and y == 0) or (not has_divs and divs is not None):
                        # 12개월 실지급 0 이거나 이력이 비었다 — 배당을 멈췄거나 원래 안 주는 종목,
                        # 또는 야후가 이력을 빠뜨렸거나 배당락일이 밀린 것이다. 네이버(직전 결산
                        # 배당수익률)와 맞춰 본다 — 종목 상세·리포트와 같은 규칙.
                        y = _kr_reconcile_zero(t, y, no_payment_history=not has_divs)
                    if y == 0:
                        no_dividend = True
                    elif y is not None:
                        div_yield = f"{y:.2f}%"
                else:
                    # yfinance 의 dividendYield 는 **이미 퍼센트**다 (AAPL 0.34 = 0.34%).
                    # 예전에는 `dy * 100 if dy < 0.10 else dy` 로 추측했는데, 그건
                    # 지금 우연히 맞을 뿐이다 — 실제로 0.05% 를 주는 종목이 오면
                    # 5% 로 부풀린다. 값의 크기로 단위를 추측하지 않는다.
                    #
                    # 주의: 같은 info dict 안에서도 필드마다 단위가 다르다.
                    # payoutRatio·profitMargins·returnOnEquity 는 여전히 분수다.
                    # 이 수정을 그쪽에 일괄 적용하면 100 분의 1이 된다.
                    dy = (tk.info or {}).get("dividendYield")
                    stopped = bool(paid) and picked is None and \
                        (today - paid[-1]).days > _DIV_DATE_MAX_AGE_DAYS
                    if stopped and (dy is None or _is_zero_num(dy)):
                        # 이력은 있는데 마지막 배당락이 1년 넘게 전이고 야후도 수익률을 주지 않는다.
                        no_dividend = True
                    elif dy is not None:
                        div_yield = f"{float(dy):.2f}%"
                    # dy 가 None 이면 '모름' 이다. '무배당' 과 '모름' 은 다르다 — 0% 로 적으면
                    # 배당주를 무배당으로 오해해 후보에서 빼게 된다.
                if picked is not None and not no_dividend:
                    div_date = picked.strftime("%b %d")
                    iso["div_date_iso"] = picked.isoformat()
            except Exception as e:
                _logger.warning("배당 조회 실패 (%s) — 배당일·배당수익률이 비어 나간다: %s", t, e)
                failed = True
        except Exception as e:
            # yf.Ticker(t) 자체가 터진 경우 (레이트리밋이면 이쪽). 행은 유지한다.
            _logger.warning("종목 객체 생성 실패 (%s) — 실적·배당이 전부 비어 나간다: %s", t, e)
            failed = True
        row = {"ticker": t, "earn_date": earn_date, "div_date": div_date, "div_yield": div_yield,
               **iso, "_failed": failed}
        if no_dividend:
            row["no_dividend"] = True
        return row

    def _key(t: str) -> str:
        # v2 (2026-12-02): 오래된 배당락일·0.00% 를 싣던 v1 행이 남지 않게 올렸다 (`no_dividend`).
        # 키에 시장이 들어간다 (§2.1).
        return f"earn_div:v2:{shared_cache.ticker_market(t)}:{t}"

    if not tickers:
        return []
    # 종목마다 get_or_fetch 를 따로 부르면 종목당 DB 왕복 넷이 8폭으로 열린다 — 묶음으로.
    fetches = {_key(t): (lambda t=t: _fetch_one(t)) for t in tickers}
    got = shared_cache.get_or_fetch_many(
        fetches, ttl=ttl, neg_ttl=_EARN_FAIL_TTL,
        ttl_of=lambda r: _EARN_FAIL_TTL if r.get("_failed") else ttl,
        label=lambda k: f"실적·배당 {k.split(':', 3)[-1]}", max_workers=8)
    out = []
    for t in tickers:                       # 원래 순서 유지
        row = got.get(_key(t))
        if row is None:          # _fetch_one 자체가 터졌다 (로그는 shared_cache 가 남겼다)
            row = {"ticker": t, "earn_date": "N/A", "div_date": "-", "div_yield": None}
        out.append({k: v for k, v in row.items() if k != "_failed"})
    return out


# 배당락일 표시 범위 (`_pick_div_date`).
#   최근: 오늘부터 1년 + 120일 안의 지난 배당락일만 싣는다. 연 1회 배당은 기준일이 해마다 같지
#         않다 — 배당기준일 제도 개편(2023~)으로 12월 말에서 2~3월로 옮긴 회사가 많아 간격이
#         1년을 넘는다 (LG화학 457일). 유예는 ttm_dividend_yield 의 연 1회 유예와 같다.
#   예정: 선언된 다음 배당락일은 오늘 뒤 45일 안만. 배당 선언은 보통 배당락 1~4주 전이라
#         더 먼 날짜는 선언이 아니라 출처의 추정일 수 있다.
_DIV_DATE_MAX_AGE_DAYS = 365 + 120
_DIV_UPCOMING_MAX_DAYS = 45


def _as_date(v):
    """date·datetime·Timestamp·'YYYY-MM-DD' → date. 모르면 None."""
    from datetime import date as _date
    if v is None:
        return None
    try:
        if isinstance(v, datetime):
            return v.date()
        if isinstance(v, _date):
            return v
        ts = pd.Timestamp(v)
        return None if pd.isna(ts) else ts.date()
    except (TypeError, ValueError):
        return None


def _div_dates(divs) -> list:
    """배당 이력(배당락일 → 주당 배당)에서 실제 지급(> 0)이 있었던 날짜(거래소 현지 날짜) 오름차순."""
    if divs is None:
        return []
    d = pd.Series(divs).dropna()
    d = d[pd.to_numeric(d, errors="coerce") > 0]
    if d.empty:
        return []
    idx = pd.DatetimeIndex(pd.to_datetime(d.index))
    if idx.tz is not None:
        idx = idx.tz_localize(None)          # 거래소 현지 날짜 그대로
    return sorted({ts.date() for ts in idx})


def _pick_div_date(past: list, upcoming: list, today):
    """표에 실을 배당락일 — 선언된 다음 배당락일 → 최근 배당락일 → None(화면 '—').

    `_DIV_DATE_MAX_AGE_DAYS` 보다 오래된 배당락일은 '배당락일' 이 아니라 옛 기록이다.
    """
    nxt = [d for d in upcoming if d is not None and today < d <= today + timedelta(days=_DIV_UPCOMING_MAX_DAYS)]
    if nxt:
        return min(nxt)
    last = [d for d in past if d is not None and d <= today]
    if last and (today - max(last)).days <= _DIV_DATE_MAX_AGE_DAYS:
        return max(last)
    return None


def _is_zero_num(x) -> bool:
    try:
        return float(x) == 0.0
    except (TypeError, ValueError):
        return False


def _us_today():
    from backend.services.market_calendar import now_et
    return now_et().date()


def _kr_reconcile_zero(t: str, ttm_pct, *, no_payment_history: bool):
    """한국 종목의 12개월 실지급이 0 이거나 이력이 비었을 때 네이버와 맞춰 본다.

      0.0   배당 없음이 확인됐다 (실지급 0 이고 네이버도 양수가 아님 / 이력이 비었고 네이버가
            주식으로 응답했는데 배당수익률이 없다)
      양수  네이버 배당수익률 — 배당락일이 밀렸거나 야후가 이력을 빠뜨렸다
      None  확인할 수 없다 (네이버 실패·ETF 등) — 화면 '—'
    """
    from backend.services.kr_valuation import fetch_naver_valuation, reconcile_kr_dividend_yield
    try:
        nav = fetch_naver_valuation(t)
    except Exception as e:       # fetch_naver_valuation 은 실패를 None 으로 준다 — 그 밖의 사고만
        _logger.warning("네이버 배당수익률 확인 실패 (%s): %s", t, e)
        nav = None
    # ETF 는 네이버가 PER·EPS·BPS 를 주지 않는다 — '배당 없음' 확인에 쓰지 않는다
    # (kr_valuation.apply_kr_valuation 과 같은 판정).
    is_stock = nav is not None and any(nav.get(f) is not None
                                       for f in ("trailingEps", "bookValue", "trailingPE"))
    return reconcile_kr_dividend_yield(
        t, ttm_pct, nav.get("dividendYieldPct") if nav is not None else None,
        no_payment_history=no_payment_history, naver_ok=is_stock)


# 마지막 배당락이 이보다 오래됐으면 '지금의 배당수익률' 을 만들지 않는다 —
# 배당을 끊은 종목에 몇 년 전 배당이 붙는다.
_DIV_YIELD_MAX_AGE_DAYS = 400
_DIV_PER_YEAR = {"monthly": 12, "quarterly": 4, "semi-annual": 2, "semiannual": 2,
                 "annual": 1, "annually": 1}


def _fmp_dividend_yield(t: str, rows: list[tuple], today) -> "tuple[str | None, bool]":
    """연간 배당 / 현재가 × 100 → ("x.xx%", False). 못 구하면 (None, 일시적 실패였나).

    두 번째 값은 **현재가 조회 실패**(레이트리밋 등)일 때만 True — 호출자가 그 행을 짧게만
    캐시하게 (공용 캐시에 '배당수익률 모름' 이 한 시간 박히지 않게, §2.3). 오래된 배당·연간
    배당을 못 정함은 데이터 자체의 사정이라 False 다.

    FMP 배당 행의 `yield` 는 **그 배당락일 주가 기준**의 연율 퍼센트다 (실측
    2026-11-22: AAPL 분기 0.27 · yield 0.3015 ≈ 0.27×4/당시 주가). 주가가 크게
    움직인 종목은 지금 값과 크게 다르다 — NVDA 9/10 행 yield 0.24% 대 지금 주가
    기준 0.80%. yfinance `dividendYield`(현재가 기준, 이미 퍼센트)와 뜻을 맞추려고
    현재가로 다시 잰다:

      연간 배당  가장 최근 행(선언된 다음 배당 포함)의 adjDividend × 연 횟수
                 (frequency). 횟수를 모르면 지난 365일 배당 합.
      현재가     live_quotes 공용 스냅샷 (60초 캐시 — 대개 추가 호출이 없다)
    """
    latest_d, latest = max(rows, key=lambda x: x[0])
    if (today - min(latest_d, today)).days > _DIV_YIELD_MAX_AGE_DAYS:
        return None, False

    def _amt(r):
        v = r.get("adjDividend", r.get("dividend"))
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if v == v and v >= 0 else None

    per_year = _DIV_PER_YEAR.get(str(latest.get("frequency") or "").strip().lower())
    annual = None
    if per_year and _amt(latest) is not None:
        annual = _amt(latest) * per_year
    else:
        ttm = [_amt(r) for d, r in rows if today - timedelta(days=365) < d <= today]
        if ttm and all(v is not None for v in ttm):
            annual = sum(ttm)
    if annual is None:
        _logger.warning("배당수익률 계산 불가 (%s) — 연간 배당을 정하지 못했다", t)
        return None, False

    try:
        from backend.services.live_quotes import get_quotes
        px = (get_quotes([t], backfill=False).get(t) or {}).get("price")
        px = float(px) if px is not None else None
    except Exception as e:
        _logger.warning("배당수익률용 현재가 조회 실패 (%s): %s", t, e)
        px = None
    if px is None or not (px > 0):
        _logger.warning("배당수익률 계산 불가 (%s) — 현재가 없음", t)
        return None, True
    return f"{annual / px * 100:.2f}%", False


def _earnings_dividends_fmp(t: str, sym: str) -> dict:
    """get_earnings_dividends 의 FMP 경로. 출력 모양은 yfinance 경로와 같다.

    earn_date  `earnings` 중 아직 실적이 안 나온(epsActual 이 null) 오늘 이후 첫 날짜
    div_date   선언된 다음 배당락일(45일 안) → 오늘 이전(포함) 마지막 배당락일(1년+120일 안)
               (`_pick_div_date`). 그보다 오래된 배당락일은 싣지 않는다.
    div_yield  현재가 기준 연간 배당수익률, "0.30%" = 0.30% (_fmp_dividend_yield).
               계산할 수 없으면 None — 0% 로 적지 않는다 ('무배당' 과 '모름' 은 다르다).
    no_dividend  조회는 성공했는데 배당 이력이 없거나 마지막 배당이 400일보다 오래됐다 —
               True 일 때만 키가 붙는다 (화면 '배당 없음'). div_yield·div_date 는 비운다.
    실패는 종목별로 로그를 남기고 그 칸만 비운다 (행은 유지).
    """
    from datetime import date as _date
    from backend.services import fmp
    from backend.services.market_calendar import now_et
    today = now_et().date()
    earn_date, div_date, div_yield = "N/A", "-", None
    no_dividend = False
    iso: dict = {}
    failed = False

    try:
        upcoming = []
        for r in fmp.earnings(sym, limit=8):
            if r.get("epsActual") is not None:
                continue
            try:
                d = _date.fromisoformat(str(r.get("date", ""))[:10])
            except ValueError:
                continue
            if d >= today:
                upcoming.append(d)
        if upcoming:
            earn_date = min(upcoming).strftime("%b %d")
            iso["earn_date_iso"] = min(upcoming).isoformat()
    except fmp.FMPError as e:
        _logger.warning("실적 일정 조회 실패 (%s, FMP) — N/A 로 나간다: %s", t, e)
        failed = True

    try:
        rows = []
        for r in fmp.dividends(sym, limit=12):
            try:
                rows.append((_date.fromisoformat(str(r.get("date", ""))[:10]), r))
            except ValueError:
                continue
        if not rows or (today - max(d for d, _ in rows)).days > _DIV_YIELD_MAX_AGE_DAYS:
            # 조회는 성공했다 — 배당 기록이 없거나 마지막 배당이 400일보다 오래됐다.
            no_dividend = True
        else:
            picked = _pick_div_date([d for d, _ in rows if d <= today],
                                    [d for d, _ in rows if d > today], today)
            if picked is not None:
                div_date = picked.strftime("%b %d")
                iso["div_date_iso"] = picked.isoformat()
            div_yield, price_missing = _fmp_dividend_yield(t, rows, today)
            if price_missing:
                failed = True       # 현재가만 일시적으로 못 받았다 — 짧게만 캐시한다
    except fmp.FMPError as e:
        _logger.warning("배당 조회 실패 (%s, FMP) — 배당일·배당수익률이 비어 나간다: %s", t, e)
        failed = True

    row = {"ticker": t, "earn_date": earn_date, "div_date": div_date, "div_yield": div_yield,
           **iso, "_failed": failed}
    if no_dividend:
        row["no_dividend"] = True
    return row


# ── 한국 배당수익률: 최근 12개월 실지급 ÷ 현재가 (ISSUES D-1) ──────────────────────

def _is_kr_listed(t: str) -> bool:
    return str(t).upper().endswith((".KS", ".KQ"))


def _kr_today():
    from backend.services.market_calendar import now_kst
    return now_kst().date()


def _live_price(t: str) -> "float | None":
    """배당수익률 분모용 현재가 — live_quotes 공용 스냅샷 (60초 캐시). 없으면 None."""
    try:
        from backend.services.live_quotes import get_quotes
        px = (get_quotes([t], backfill=False).get(t) or {}).get("price")
        px = float(px) if px is not None else None
    except Exception as e:
        _logger.warning("배당수익률용 현재가 조회 실패 (%s): %s", t, e)
        return None
    return px if px is not None and px > 0 else None


def ttm_dividend_yield(dividends: "pd.Series | None", price, *, today) -> "float | None":
    """최근 12개월(배당락일 기준, `today` 포함 365일) 실지급 배당 합 ÷ 현재가 × 100.

    `dividends` 는 배당락일 → 주당 배당 (yfinance `Ticker.dividends` 또는 history 의
    `Dividends` 열 — 0 인 날은 배당이 없는 날이다).

      None         배당 이력을 못 받았거나(None) 이력에 배당이 한 번도 없다 — '모름'.
                   0% 로 적지 않는다 (§2.3: 무배당과 모름은 다르다. 야후가 한국 종목의
                   배당 이력을 비워 주는 일이 있다).
      0.0          이력에 배당은 있는데 최근 12개월에는 없다 — 측정된 0 이다.
      그 밖        퍼센트 (3.23 = 3.23%).

    야후 `dividendYield`·`dividendRate` 를 쓰지 않는 이유: 마지막 배당을 연 횟수만큼
    곱해 연환산한다. 일회성 특별배당이 마지막이면 그것이 ×4 가 된다 (삼성전자 10.05%).

    **배당락일이 해마다 같은 날이 아니다.** 연 1회 배당인데 올해 배당락일이 작년보다 늦으면
    그 사이 며칠~몇 달은 365일 창에 배당이 하나도 없어 0% 가 됐다 (QA 2026-11-30 실측:
    LG화학 94일 · NAVER 63일 · 카카오 10일 · 기아 6일 · 셀트리온 3일 — 배당 기준일을 12월에서
    2~3월로 옮긴 회사가 많다). 분기 배당도 같은 이유로 며칠씩 25% 덜 셌다. 그래서 이력에서
    지급 주기(연·반기·분기·월)를 읽고, 창 안의 지급이 주기보다 적은데 마지막 지급이 아직
    '주기 + 유예' 안이면 **최근 N회(N = 연 지급 횟수)** 를 합한다. 유예까지 넘겼으면
    배당을 멈춘 것이다 — 측정된 0 이다.
    """
    import math
    import numpy as np
    if dividends is None:
        return None
    try:
        px = float(price) if price is not None else None
    except (TypeError, ValueError):
        px = None
    if px is None or not (px > 0) or not math.isfinite(px):
        return None
    d = pd.Series(dividends).dropna()
    if d.empty:
        return None
    idx = pd.DatetimeIndex(pd.to_datetime(d.index))
    if idx.tz is not None:
        idx = idx.tz_localize(None)          # 거래소 현지 날짜 그대로
    d = pd.Series(pd.to_numeric(d.values, errors="coerce"), index=idx.normalize()).dropna()
    d = d[(d > 0) & np.isfinite(d)].sort_index()
    if d.empty:
        return None
    end = pd.Timestamp(today)
    past = d[d.index <= end]
    ttm = past[past.index > end - pd.Timedelta(days=365)]
    total = float(ttm.sum())
    per_year = _dividend_frequency(past)
    if len(ttm) < per_year and not past.empty:
        period = 365 / per_year
        grace = _DIV_GRACE_DAYS[per_year]
        if (end - past.index[-1]).days <= period + grace:
            last_n = past.iloc[-per_year:]
            if len(last_n) == per_year and (end - last_n.index[0]).days <= 365 + grace:
                total = float(last_n.sum())
    return round(total / px * 100, 4)


# 연 지급 횟수 → 다음 배당락일이 늦어져도 '아직 지급 주기 안' 으로 보는 유예(일).
# 한국 결산배당은 기준일을 12월 말에서 2~3월로 옮기는 회사가 많아 연 1회는 넉넉히 둔다
# (LG화학 2023-12-27 → 2025-03-28, 457일 간격).
_DIV_GRACE_DAYS = {1: 120, 2: 75, 4: 45, 12: 20}


def _dividend_frequency(past: "pd.Series") -> int:
    """배당 이력(날짜 오름차순, 양수만)의 연 지급 횟수 — 1·2·4·12.

    최근 지급 간격(최대 8개)의 중앙값으로 정한다. 같은 분기에 붙은 특별배당(20일 미만 간격)은
    간격에서 뺀다. 지급이 한 번뿐이면 연 1회로 본다.
    """
    import numpy as np
    dates = past.index[-9:]
    gaps = [g for g in (pd.Series(dates).diff().dt.days.dropna().tolist()) if g >= 20]
    if not gaps:
        return 1
    g = float(np.median(gaps))
    if g <= 45:
        return 12
    if g <= 135:
        return 4
    if g <= 270:
        return 2
    return 1


# ── 없는 티커 기억 (ISSUES D-3) ──────────────────────────────────────────────────
#
# 비로그인 시세 경로는 임의 티커를 받는다. 없는 티커는 공급원이 빈 응답을 주는데,
# 그걸 기억하지 않으면 같은 오타를 다시 칠 때마다(화면의 4xx 재시도 포함) FMP·야후를
# 또 부른다. 프로세스 안에 10분 기억한다.
#
# **상장 목록에 있는 티커는 기억하지 않는다.** 빈 응답이 일시 장애일 수 있는데, 진짜
# 종목을 10분 동안 '없음' 으로 굳히면 그게 더 나쁘다. 지수·환율·암호화폐·선물(^ = -USD)
# 도 목록이 없어서 판정할 수 없으므로 기억하지 않는다 — 레이트 리밋만 건다.

_MISSING_TTL = 600
_MISSING_MAX = 5000
_missing: "OrderedDict[str, float]" = OrderedDict()
_missing_lock = threading.Lock()


def _missing_cacheable(sym: str) -> bool:
    s = (sym or "").upper().strip()
    if not s or s.startswith("^") or "=" in s or s.endswith("-USD"):
        return False
    try:
        from backend.services.markets import universe_lookup
        return universe_lookup(s) is None
    except Exception as e:
        _logger.warning("없는 티커 판정용 상장 목록 조회 실패 (%s) — 기억하지 않는다: %s", s, e)
        return False


def remember_missing_ticker(sym: str) -> bool:
    """공급원이 '데이터 없음' 을 준 티커를 기억한다. 기억했으면 True."""
    s = (sym or "").upper().strip()
    if not _missing_cacheable(s):
        return False
    with _missing_lock:
        _missing[s] = time.monotonic()
        _missing.move_to_end(s)
        while len(_missing) > _MISSING_MAX:
            _missing.popitem(last=False)
    _logger.info("없는 티커로 기억한다 (%s, %d분) — 그동안 공급원을 다시 부르지 않는다",
                 s, _MISSING_TTL // 60)
    return True


def is_known_missing(sym: str) -> bool:
    s = (sym or "").upper().strip()
    with _missing_lock:
        ts = _missing.get(s)
        if ts is None:
            return False
        if time.monotonic() - ts >= _MISSING_TTL:
            _missing.pop(s, None)
            return False
        return True


def forget_missing_tickers() -> None:
    with _missing_lock:
        _missing.clear()


# ── 차트 캔들: 미조정 일봉 (ISSUES D-2, 운영자 결정 2026-11-23) ───────────────────

def unadjusted_ohlcv(ticker: str, start, end=None) -> pd.DataFrame:
    """차트 캔들용 **배당 미반영** 일봉 — 실제로 체결된 가격 (분할만 반영된 값).

    columns = Open, High, Low, Close, Volume · index = 날짜(tz 없음). 실패는 예외로 올린다.

    DB(`market_prices`)와 `price_source.ohlcv` 는 배당 반영 수정주가다 — 수익률·변동성·
    VaR 는 그걸로 계산해야 맞다. 그런데 차트 캔들을 그걸로 그리면 과거 봉이 호가 단위가
    아닌, 체결된 적 없는 값이 된다 (삼성전자 ₩286,041). 캔들만 여기서 따로 받는다.

      미국 주식·ETF  FMP `historical-price-eod/full` (`fmp.eod(adjusted=False)`)
      지수·환율 등   FMP 경로는 원래 미조정이다 (배당이 없다) — 같은 호출
      국채 금리      price_source 그대로 (배당 개념이 없다)
      한국·그 밖     yfinance `auto_adjust=False` 의 Open/High/Low/Close
    """
    from datetime import timedelta as _td
    from backend.services import fmp, price_source

    r = price_source.route(ticker)
    if r[0] == "fmp":
        df = fmp.eod(r[1], start, end, adjusted=False)
        return df.rename(columns={"open": "Open", "high": "High", "low": "Low",
                                  "close": "Close", "volume": "Volume"})
    if r[0] == "treasury":
        return price_source.ohlcv(ticker, start, end)
    from backend.db.market_cache import _yf_sem
    with _yf_sem:
        h = yf.Ticker(ticker).history(start=start, end=(end + _td(days=1)) if end else None,
                                      auto_adjust=False)
    if h is None or h.empty:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
    if getattr(h.index, "tz", None) is not None:
        h.index = h.index.tz_localize(None)
    h.index = h.index.normalize()
    return h[[c for c in ("Open", "High", "Low", "Close", "Volume") if c in h.columns]]


# ── 체결가 종가 이력 (보유 종목 장부용, 2026-12-04) ──────────────────────────────
#
# 보유 종목 수익(곡선·r_t·기간 막대·1W/1M·베타·변동성)은 **체결가 단위**로 잰다 (`holdings_returns`
# docstring). market_prices 는 배당 반영 수정 종가 저장소이고 유일한 기록 지점이 따로 있다(§2.6 —
# 미조정 값을 거기 넣지 않는다). 장부는 이 이력으로 종목 열을 바꿔 쓴다. 출처는 캔들·그날 종가
# 입력과 같은 `unadjusted_ohlcv` (미국 FMP `historical-price-eod/full` · 한국 yfinance auto_adjust=False).
#
# 비용: 종목마다 **확정 세션이 바뀔 때 한 번** (미국 FMP 1요청 · 한국 yfinance 1요청, 보관 범위 5년치)
# — 공용 캐시(`raw_close:v1:{시장}:{티커}:{확정 세션}`, §3)라 사용자·인스턴스가 나눠 쓴다. 출처가 그
# 세션 봉을 아직 안 줬으면(마감 직후 지연 · 야후의 NaN 종가) 30분 뒤 다시 받는다. 실패는 5분만 기억한다.

_RAW_CLOSE_TTL = 26 * 3600         # 키에 확정 세션이 들어 있다 — 다음 세션이 확정되면 새 키다
_RAW_CLOSE_LAG_TTL = 30 * 60       # 확정 세션 봉이 아직 없다 (출처 지연) — 곧 다시 받는다
_RAW_CLOSE_NEG_TTL = 300
_RAW_CLOSE_SLACK_DAYS = 10         # 보관 범위 첫날보다 조금 앞부터 (첫 행의 전 세션까지)


def traded_close_eligible(ticker: str) -> bool:
    """체결가 이력으로 바꿀 종목인가 — 배당이 있을 수 있는 주식·ETF (미국·한국 캘린더).
    지수·환율·암호화폐·선물은 수정 개념이 없고(프레임 값이 이미 체결가), 캘린더가 없는 해외 상장은
    확정 세션을 잴 수 없다."""
    t = str(ticker).upper().strip()
    return bool(t) and t != "CASH" and not t.startswith("^") and session_calendar_of(t) in ("US", "KR")


def _fetch_raw_closes(ticker: str, settled) -> "pd.Series | None":
    """체결가 종가 (배당 미반영 · 분할 반영), 보관 범위 5년. 확정 세션(`settled`)보다 늦은 봉은 뺀다 —
    장중 부분 봉을 공용 캐시에 두지 않는다 (§2.6). 출처 실패는 None — 공용 캐시가 짧게 기억한다.
    `attrs["lag"]` 는 마지막 확정 세션 봉이 빠졌다는 표시다 (캐시 수명을 짧게)."""
    from datetime import timedelta as _td
    from backend.services.price_source import retention_cutoff
    start = retention_cutoff() - _td(days=_RAW_CLOSE_SLACK_DAYS)
    try:
        df = unadjusted_ohlcv(ticker, start)
    except Exception:
        _logger.warning("체결가 종가 이력 조회 실패 (%s) — 장부가 이 종목을 수정 종가로 잰다", ticker,
                        exc_info=True)
        return None
    if df is None or "Close" not in getattr(df, "columns", []):
        _logger.warning("체결가 종가 이력에 Close 열이 없다 (%s) — 장부가 이 종목을 수정 종가로 잰다", ticker)
        return None
    s = pd.to_numeric(df["Close"], errors="coerce")
    idx = pd.DatetimeIndex(s.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    s.index = idx.normalize()
    s = s[(s > 0) & s.notna()]
    s = s[~s.index.duplicated(keep="last")].sort_index().astype(float)
    if settled is not None:
        s = s[s.index <= pd.Timestamp(settled)]
    if s.empty:
        # 보유 종목인데 5년치가 하나도 없다 — yfinance 는 막히거나 실패해도 빈 표('possibly delisted')를
        # 준다. 값으로 오래 두지 않고 실패로 짧게 기억한다 (§3).
        _logger.warning("체결가 종가 이력이 비었다 (%s) — 장부가 이 종목을 수정 종가로 잰다", ticker)
        return None
    s.attrs["lag"] = bool(settled is not None and s.index[-1] < pd.Timestamp(settled))
    return s


def unadjusted_closes(tickers: list[str]) -> "dict[str, pd.Series | None]":
    """{티커: 체결가 종가 Series (index 자정 날짜, 오름차순) | None(받지 못함 — 출처 실패·빈 이력)} —
    대상 종목만 (`traded_close_eligible`). 블로킹 I/O — `def` 경로에서만 (§2.8)."""
    from backend.services import shared_cache
    want = [t for t in dict.fromkeys(str(x).upper().strip() for x in tickers) if traded_close_eligible(t)]
    if not want:
        return {}
    keys: dict[str, str] = {}
    fetches: dict = {}
    for t in want:
        settled = last_session_for(t)
        k = f"raw_close:v1:{shared_cache.ticker_market(t)}:{t}:{settled.isoformat() if settled else 'na'}"
        keys[t] = k
        fetches[k] = (lambda t=t, settled=settled: _fetch_raw_closes(t, settled))

    def _ttl_of(s) -> float:
        return _RAW_CLOSE_LAG_TTL if getattr(s, "attrs", {}).get("lag") else _RAW_CLOSE_TTL

    got = shared_cache.get_or_fetch_many(
        fetches, ttl=_RAW_CLOSE_TTL, neg_ttl=_RAW_CLOSE_NEG_TTL, ttl_of=_ttl_of,
        encode=shared_cache.encode_series, decode=shared_cache.decode_series,
        label=lambda k: f"체결가 종가 이력 {k.split(':', 3)[-1]}", max_workers=8)
    return {t: got.get(keys[t]) for t in want}


# ── 시장 스냅샷 ─────────────────────────────────────────────────────────────────

def get_market_snapshot(close_df: pd.DataFrame) -> dict:
    """WATCH_TICKERS 현재가/전일대비를 {prices: {ticker: {...}}, timestamp} 형태로 반환.
    장중: 마지막 행이 오늘 intraday면 현재가 사용. 장외: 전날 종가 기준.
    """
    if close_df.empty or len(close_df) < 2:
        return {"prices": {}, "timestamp": datetime.now().isoformat()}
    # 주말 행 제거: 장이 열리지 않는 날은 ffill 값이 이전 행과 동일해 0% 변동률 오류 발생
    close_df = close_df[close_df.index.dayofweek < 5]
    if close_df.empty or len(close_df) < 2:
        return {"prices": {}, "timestamp": datetime.now().isoformat()}

    # 마지막 행(장중이면 현재가, 아니면 최근 종가) vs 그 직전 행.
    # 예전에는 장중/마감 후/오늘 행 없음 세 갈래로 나눴는데 세 갈래가 전부
    # 같은 두 행을 골랐다 — 분기는 주말만 보는 자체 개장 판정을 쓰고 있었고
    # 결과에 아무 영향이 없어서 지웠다.
    cur  = close_df.iloc[-1]
    prev = close_df.iloc[-2]

    prices = {}

    for ticker in SNAPSHOT_TICKERS:
        if ticker not in close_df.columns:
            continue
        c = cur.get(ticker)
        p = prev.get(ticker)
        # 현재가 NaN이면 유효한 최근 행으로 fallback
        if c is None or pd.isna(c):
            col = close_df[ticker].dropna()
            if col.empty:
                continue
            c = col.iloc[-1]
            p = col.iloc[-2] if len(col) >= 2 else c
        c_f = float(c)
        p_f = float(p) if p is not None and not pd.isna(p) else c_f
        change_1d = round(c_f - p_f, 2)
        change_1d_pct = round((c_f / p_f - 1) * 100, 4) if p_f != 0 else 0.0
        prices[ticker] = {
            "price":        round(c_f, 2),
            "change_1d":    change_1d,
            "change_1d_pct": change_1d_pct,
        }

    return {
        "prices":    prices,
        "timestamp": datetime.now().isoformat(),
    }


# ─────────────────────────────────────────────────────────────────────────────
# 변동성 지수 (시장별) — 미국 VIX · 한국 VKOSPI
# ─────────────────────────────────────────────────────────────────────────────

_VOL_TTL_OK   = 600      # 성공값 10분 (DB 공용 캐시 · 인스턴스 사이 공유)
_VOL_TTL_FAIL = 60       # 실패는 1분만 기억 — 출처가 죽은 동안 요청마다 두드리지 않게
_VOL_STALE_OK = 3600     # 다른 요청이 가져오는 중일 때만 1시간 이내 마지막 성공값을 준다
_vol_memo: dict[str, tuple[float, dict]] = {}
_vol_last_good: dict[str, tuple[float, dict]] = {}
_vol_locks: dict[str, "threading.Lock"] = {}
_vol_locks_guard = threading.Lock()


def _vol_lock(key: str) -> "threading.Lock":
    with _vol_locks_guard:
        return _vol_locks.setdefault(key, threading.Lock())


_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
# (연결, 읽기). 15초였을 때 출처가 멈추면 한국 /metrics 요청마다 그만큼 기다렸다 —
# 이 값은 지표 한 칸이라 기다릴 가치가 없다. 읽기 상한은 바이트 사이 간격이라
# 840KB 짜리 인베스팅 페이지도 이 값으로 받힌다.
_VOL_HTTP_TIMEOUT = (3, 5)
_CNBC_QUOTE_URL = "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
_INVESTING_PAGE_URL = "https://kr.investing.com/indices/{slug}-historical-data"
_NEXT_DATA_RE = None   # 첫 사용 때 컴파일


def _positive_float(raw) -> float | None:
    """'48.71' · '1,234.5' · 48.71 → float. 빈 값·0·음수·숫자 아님 → None."""
    if raw is None:
        return None
    try:
        v = float(str(raw).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    if v != v or v <= 0 or v == float("inf"):
        return None
    return v


def _cnbc_quote(symbol: str) -> dict:
    """CNBC 시세 JSON 한 종목 → {"value", "prev_close", "as_of"}. 값이 없으면 예외.

    `FormattedQuoteResult.FormattedQuote[0]` 의 필드는 전부 문자열이다:
    last "48.71" · previous_day_closing "47.03" · last_time "2026-12-04T15:51:10.000+0900".
    `last_timedate` 는 "JST" 라고 적지만 오프셋은 +09:00 이라 last_time 을 기준 시각으로 쓴다.
    모르는 심볼은 `code: 1` 만 온다 — 값 없음이다(예외).
    """
    import requests
    r = requests.get(
        _CNBC_QUOTE_URL,
        params={"symbols": symbol, "requestMethod": "itv", "noform": "1", "partnerId": "2",
                "fund": "1", "exthrs": "1", "output": "json", "events": "1"},
        headers={"User-Agent": _BROWSER_UA, "Accept": "application/json"},
        timeout=_VOL_HTTP_TIMEOUT,
    )
    r.raise_for_status()
    quotes = (((r.json() or {}).get("FormattedQuoteResult") or {}).get("FormattedQuote")) or []
    q = quotes[0] if quotes and isinstance(quotes[0], dict) else {}
    if str(q.get("code")) != "0":
        raise ValueError(f"CNBC 시세 없음 (symbol={symbol}, code={q.get('code')!r})")
    value = _positive_float(q.get("last"))
    if value is None:
        raise ValueError(f"CNBC 시세의 last 가 숫자가 아니다 ({q.get('last')!r})")
    return {"value": value, "prev_close": _positive_float(q.get("previous_day_closing")),
            "as_of": q.get("last_time") or None}


def _investing_page_daily(slug: str) -> dict:
    """인베스팅 '과거 데이터' 페이지 → {"value", "prev_close", "as_of"}. 값이 없으면 예외.

    페이지 HTML 의 `<script id="__NEXT_DATA__">` JSON 에서
    `props.pageProps.state.historicalDataStore.historicalData.data[]` (약 한 달, 최신이 먼저)를
    읽는다. 최신 행이 값, 그 앞 거래일 행이 전일 종가다. 페이지가 840KB 쯤이라 성공값은
    `volatility_index` 의 캐시(프로세스 10분 · DB 10분)로만 다시 쓰고 요청마다 받지 않는다.
    """
    import json
    import re
    import requests
    global _NEXT_DATA_RE
    if _NEXT_DATA_RE is None:
        _NEXT_DATA_RE = re.compile(
            r'<script[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
    r = requests.get(
        _INVESTING_PAGE_URL.format(slug=slug),
        headers={"User-Agent": _BROWSER_UA, "Accept": "text/html",
                 "Accept-Language": "ko-KR,ko;q=0.9"},
        timeout=_VOL_HTTP_TIMEOUT,
    )
    r.raise_for_status()
    m = _NEXT_DATA_RE.search(r.text or "")
    if not m:
        raise ValueError("인베스팅 페이지에 __NEXT_DATA__ 가 없다 (확인 화면이거나 구조가 바뀌었다)")
    data = json.loads(m.group(1))
    try:
        rows = data["props"]["pageProps"]["state"]["historicalDataStore"]["historicalData"]["data"]
    except (KeyError, TypeError) as e:
        raise ValueError(f"인베스팅 페이지 JSON 구조가 바뀌었다 (없는 키 {e})") from None
    parsed = []
    for x in rows or []:
        if not isinstance(x, dict):
            continue
        close = _positive_float(x.get("last_close"))
        if close is None:
            raw = _positive_float(x.get("last_closeRaw"))
            close = round(raw, 2) if raw is not None else None
        if close is None:
            continue
        parsed.append((x.get("rowDateRaw") or 0, close, x.get("rowDateTimestamp")))
    if not parsed:
        raise ValueError("인베스팅 페이지에 종가 행이 없다")
    parsed.sort(key=lambda t: t[0], reverse=True)
    return {"value": parsed[0][1],
            "prev_close": parsed[1][1] if len(parsed) > 1 else None,
            "as_of": parsed[0][2]}


def volatility_index(market: str) -> dict:
    """그 시장의 변동성 지수 최신값.

    반환: {"value", "prev_close", "change_pct", "as_of", "label", "source"}.
    출처는 시장 정의의 `source` 를 먼저, 값이 없으면 `fallbacks` 를 차례로 묻는다
    (한국: CNBC → 인베스팅 페이지). `source` 에는 **실제로 값을 준 출처**를 적는다.
    값을 못 읽으면 value 가 None 이다 — **다른 시장의 지수로 메우지 않는다.**
    한국에 미국 VIX 를 채우면 '변동성 15' 라는 틀린 측정이 화면에 나간다(§1.3).
    """
    from backend.services.markets import get_market
    spec = get_market(market)
    vi = spec.volatility_index or {}
    label, source, symbol = vi.get("label"), vi.get("source"), vi.get("symbol")
    empty = {"value": None, "prev_close": None, "change_pct": None, "as_of": None,
             "label": label, "source": source}
    if not source:
        return empty

    key = f"volatility_index:{spec.code}"
    now = time.time()
    hit = _vol_memo.get(key)
    if hit and hit[0] > now:
        return hit[1]

    from backend.db.market_cache import get_common, save_common
    cached = get_common(key)
    if isinstance(cached, dict) and cached.get("value") is not None:
        _vol_memo[key] = (now + _VOL_TTL_OK, cached)
        _vol_last_good[key] = (now, cached)
        return cached

    # 한 번에 하나만 가져온다. 잠금이 없을 때 출처가 느려지면 동시에 들어온
    # 요청이 **각자** 출처를 두드리고 각자 기다렸다 (실측: 동시 10요청 → 호출
    # 10회, 전부 대기). 이미 누가 가져오는 중이면 기다리지 않고, 1시간 이내의
    # 마지막 성공값이 있으면 그걸, 없으면 빈 값을 준다 — 이 칸 하나 때문에
    # 포트폴리오 지표 전체가 늦어지면 안 된다.
    lock = _vol_lock(key)
    if not lock.acquire(blocking=False):
        last = _vol_last_good.get(key)
        if last and now - last[0] <= _VOL_STALE_OK:
            return last[1]
        return empty
    try:
        hit = _vol_memo.get(key)                 # 기다리는 사이 다른 요청이 채웠을 수 있다
        if hit and hit[0] > time.time():
            return hit[1]
        chain = [(source, symbol)] + [tuple(f) for f in (vi.get("fallbacks") or ())]
        return _volatility_index_fetch(spec.code, key, chain, empty)
    finally:
        lock.release()


def _fmp_symbol_of(symbol: str):
    from backend.services.price_source import fmp_symbol
    return fmp_symbol(symbol)


def _vol_from_source(source: str, symbol: str) -> dict | None:
    """출처 하나에서 {"value", "prev_close", "as_of"}. 값이 없으면 None, 실패는 예외."""
    if source == "cnbc":
        return _cnbc_quote(symbol)
    if source == "investing_page":
        return _investing_page_daily(symbol)
    if source == "yahoo" and _fmp_symbol_of(symbol):
        # 미국 VIX — FMP quote (Starter 에서 ^VIX 허용, 실측). 정규장 기준 값이고
        # previousClose 가 전일 종가다.
        from backend.services import fmp
        q = fmp.quote(_fmp_symbol_of(symbol)) or {}
        px, prev = q.get("price"), q.get("previousClose")
        if px is None or float(px) <= 0:
            return None
        got = {"value": float(px), "prev_close": None, "as_of": None}
        ts = q.get("timestamp")
        if ts:
            from backend.services.market_calendar import ET
            got["as_of"] = datetime.fromtimestamp(int(ts), tz=ET or timezone.utc).isoformat()
        if prev is not None and float(prev) > 0:
            got["prev_close"] = float(prev)
        return got
    if source == "yahoo":
        import yfinance as yf
        h = yf.Ticker(symbol).history(period="5d")["Close"].dropna()
        if not len(h):
            return None
        return {"value": float(h.iloc[-1]), "as_of": h.index[-1].isoformat(),
                "prev_close": float(h.iloc[-2]) if len(h) > 1 else None}
    raise ValueError(f"알 수 없는 변동성 지수 출처: {source!r}")


def _volatility_index_fetch(code: str, key: str, chain: list[tuple[str, str]], empty: dict) -> dict:
    """volatility_index 의 실제 조회. `_vol_lock(key)` 를 쥔 채로만 부른다.

    `chain` 의 출처를 차례로 묻고 처음 값을 준 것을 쓴다. 앞 출처의 실패는 뒤 출처가
    메워도 경고로 남긴다 — 주 출처가 조용히 죽은 채 예비로만 돌면 알 길이 없다(§2.3).
    """
    from backend.db.market_cache import save_common
    now = time.time()
    out = dict(empty)
    for source, symbol in chain:
        try:
            got = _vol_from_source(source, symbol)
        except Exception as e:
            _logger.warning("변동성 지수 조회 실패 (%s %s:%s) — 다음 출처로: %s",
                            code, source, symbol, e)
            continue
        if not got or got.get("value") is None:
            _logger.warning("변동성 지수 출처가 값을 주지 않았다 (%s %s:%s)", code, source, symbol)
            continue
        out.update(value=got["value"], prev_close=got.get("prev_close"),
                   as_of=got.get("as_of"), source=source)
        break
    tried = " → ".join(f"{s}:{sym}" for s, sym in chain)

    if out["value"] is not None and out["prev_close"]:
        out["change_pct"] = round((out["value"] / out["prev_close"] - 1) * 100, 2)

    if out["value"] is None:
        # 1시간 이내의 마지막 성공값이 있으면 그걸 준다. 안 그러면 같은 순간에
        # 잠금을 못 얻은 요청은 그 값을, 가져오던 요청과 이후 1분은 '—' 를 받아
        # 화면이 요청마다 번갈아 바뀐다. 오래된 값을 쓴다는 사실은 남긴다.
        last = _vol_last_good.get(key)
        if last and now - last[0] <= _VOL_STALE_OK:
            _logger.warning("변동성 지수 %s 조회 실패 — %d초 전 마지막 성공값을 쓴다 (%s)",
                            code, int(now - last[0]), tried)
            _vol_memo[key] = (now + _VOL_TTL_FAIL, last[1])
            return last[1]
        _logger.warning("변동성 지수 %s 값 없음 — 모든 출처 실패 (%s)", code, tried)
        _vol_memo[key] = (now + _VOL_TTL_FAIL, out)
        return out
    save_common(key, out, ttl_seconds=_VOL_TTL_OK)
    _vol_memo[key] = (now + _VOL_TTL_OK, out)
    _vol_last_good[key] = (now, out)
    return out
