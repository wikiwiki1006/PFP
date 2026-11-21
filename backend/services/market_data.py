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
_cache: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
_cache_lock = threading.Lock()

# 백그라운드 stale 갱신 중복 방지
_bg_in_progress: set[str] = set()
_bg_lock = threading.Lock()
# 티커별 마지막 시도 시각 — 데이터 공급자에 아직 없는 날짜(예: 당일 종가 미도착) 때문에
# 영구 stale 로 남는 티커가 캐시 미스마다 재수집을 트리거하는 것을 막는다.
_bg_last_attempt: dict[str, float] = {}
_BG_COOLDOWN = 900   # 15분


def _cache_get(key: str, ttl: int):
    """TTL 내면 값 반환하고 최근 사용으로 승격. 없거나 만료면 None."""
    with _cache_lock:
        hit = _cache.get(key)
        if hit is None:
            return None
        ts, val = hit
        if time.time() - ts >= ttl:
            _cache.pop(key, None)
            return None
        _cache.move_to_end(key)
        return val


def _cache_put(key: str, val) -> None:
    with _cache_lock:
        _cache[key] = (time.time(), val)
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_MAX_ENTRIES:
            _cache.popitem(last=False)   # 가장 오래 안 쓴 항목 제거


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
            res = refresh_prices(new_stale, period=period, with_volume=False,
                                 inter_batch_sleep=1.0)
            _logger.debug(f"백그라운드 갱신 완료: {len(new_stale)}개 티커 · {res['written']}셀")
        except Exception as e:
            _logger.warning(f"백그라운드 갱신 실패: {e}")
        finally:
            with _bg_lock:
                _bg_in_progress.difference_update(new_stale)

    threading.Thread(target=_worker, daemon=True).start()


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
        db_df = get_prices_from_db(all_tickers, period, fill=fill)
        if db_df is not None and not db_df.empty:
            # DB에 전혀 없는 신규 티커(예: 방금 매수한 종목)는 즉시 동기 수집
            missing = [t for t in all_tickers if t not in db_df.columns]
            if missing:
                try:
                    from backend.services.price_source import refresh_prices
                    # 호출자가 짧은 기간을 요청했더라도 DB 에는 깊게 적재한다
                    # (FMP 경로는 보관 기간 5년 전체, yfinance 경로는 최소 2년).
                    refresh_prices(missing, period=canonical_period(period),
                                   with_volume=False, inter_batch_sleep=0.5)
                    fresh = get_prices_from_db(missing, period, fill=fill)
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
            _cache_put(mem_key, db_df)
            # stale 티커를 백그라운드에서 비동기 갱신 (max_age 22h: daily 업데이트 주기 기준)
            stale = get_stale_tickers(all_tickers, max_age_hours=22)
            if stale:
                _bg_refresh_tickers(stale, period)
            return db_df

        # DB에 데이터 없음 → 최초 수집 (blocking, 이후엔 DB에서 서빙)
        all_stale = get_stale_tickers(all_tickers, max_age_hours=22)
        if all_stale:
            try:
                from backend.services.price_source import refresh_prices
                refresh_prices(all_stale, period=canonical_period(period),
                               with_volume=False, inter_batch_sleep=0.5)
            except Exception as e:
                _logger.warning(f"최초 시세 수집 실패: {e}")
        db_df = get_prices_from_db(all_tickers, period, fill=fill)
        if db_df is not None and not db_df.empty:
            if fill:
                db_df = db_df[db_df.index.dayofweek < 5]
            _cache_put(mem_key, db_df)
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
    return result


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

    def _fetch():
        return _sector_etf_df_from_db(tickers, ttl) if via_db else _fetch_yf()

    # 캐시 키에 시장을 넣지 않으면 미국 섹터 값이 한국 화면에 그대로 나온다.
    return _cached(f"sector_etf_1mo:{market}", ttl, _fetch)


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

def get_fred_macro(ttl: int = 3600) -> dict:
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
            return out
        except Exception as e:
            # 예전에는 여기서 하드코딩 상수를 돌려줬다. `source: "fallback"` 으로
            # 표시는 했지만 그 표시를 보는 소비자는 프롬프트 쪽 하나뿐이고,
            # 화면은 그 숫자를 그대로 그렸다 — 조회가 실패한 날에도 "기준금리
            # 5.33%" 가 정상처럼 떴다. 그럴듯한 가짜 숫자가 빈칸보다 나쁘다.
            _logger.warning(f"FRED 거시지표 조회 실패 — 값 없이 반환: {e}")
            keys = ["fed_rate", "unemployment", "cpi", "gdp",
                    "y10", "y2", "t10y2y", "bamlh0a0hym2"]
            return {**{k: None for k in keys}, "source": "fallback", "missing": keys}

    return _cached("fred_macro", ttl, _fetch)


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
    """
    key = f"news_{market}_{','.join(sorted(tickers))}"

    def _fetch():
        from concurrent.futures import ThreadPoolExecutor, as_completed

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
                _logger.warning("뉴스 조회 실패 (%s)", symbol, exc_info=True)
                return []

        # 종목 뉴스 + 매크로 뉴스를 한 번에 병렬 조회
        from backend.services import fmp as _fmp
        if market == "US" and _fmp.enabled():
            # 야후 검색어 셋이 각각 max_macro 건을 주던 것과 같은 양을 한 번에 받는다.
            macro_sources = [(_FMP_GENERAL_NEWS, "MACRO",
                              max_macro * len(_MACRO_NEWS_QUERIES["US"]))]
        else:
            macro_sources = [(q, "MACRO", max_macro) for q in _MACRO_NEWS_QUERIES.get(market, _MACRO_NEWS_QUERIES["US"])]
        tasks = [(t, t, max_per) for t in tickers] + macro_sources

        items = []
        with ThreadPoolExecutor(max_workers=min(len(tasks), 12)) as pool:
            futures = {pool.submit(_fetch_one, sym, tag, mx): (sym, tag) for sym, tag, mx in tasks}
            for fut in as_completed(futures):
                items.extend(fut.result())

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

    return _cached(key, ttl, _fetch)


# ── 실적/배당 ────────────────────────────────────────────────────────────────────

def get_earnings_dividends(tickers: list[str], ttl: int = 3600) -> list[dict]:
    key = f"earn_div_{','.join(sorted(tickers))}"

    def _fetch_one(t: str) -> dict:
        from backend.services.price_source import fmp_symbol
        sym = fmp_symbol(t)
        if sym is not None:
            return _earnings_dividends_fmp(t, sym)
        earn_date = "N/A"
        div_date  = "-"
        div_yield = None
        try:
            tk = yf.Ticker(t)
            try:
                cal = tk.calendar
                if isinstance(cal, dict) and "Earnings Date" in cal:
                    ed = cal["Earnings Date"]
                    if isinstance(ed, list) and ed:
                        earn_date = ed[0].strftime("%b %d")
            except Exception as e:
                # 실패하면 "N/A" 가 나가는데 그건 "실적 일정 없음" 과 같은 모양이다
                # (ISSUES C). 값은 그대로 두되 종목별로 남긴다 — debug 는 운영에서
                # 안 보인다.
                _logger.warning("실적 일정 조회 실패 (%s) — N/A 로 나간다: %s", t, e)
            try:
                divs = tk.dividends
                if len(divs) > 0:
                    div_date = divs.index[-1].strftime("%b %d")
                # yfinance 의 dividendYield 는 **이미 퍼센트**다 (AAPL 0.34 = 0.34%).
                # 예전에는 `dy * 100 if dy < 0.10 else dy` 로 추측했는데, 그건
                # 지금 우연히 맞을 뿐이다 — 실제로 0.05% 를 주는 종목이 오면
                # 5% 로 부풀린다. 값의 크기로 단위를 추측하지 않는다.
                #
                # 주의: 같은 info dict 안에서도 필드마다 단위가 다르다.
                # payoutRatio·profitMargins·returnOnEquity 는 여전히 분수다.
                # 이 수정을 그쪽에 일괄 적용하면 100 분의 1이 된다.
                dy = (tk.info or {}).get("dividendYield")
                if dy is None:
                    # '무배당' 과 '모름' 은 다르다. 0% 로 적으면 배당주를
                    # 무배당으로 오해해 후보에서 빼게 된다.
                    div_yield = None
                else:
                    div_yield = f"{float(dy):.2f}%"
            except Exception as e:
                _logger.warning("배당 조회 실패 (%s) — 배당일·배당수익률이 비어 나간다: %s", t, e)
        except Exception as e:
            # yf.Ticker(t) 자체가 터진 경우 (레이트리밋이면 이쪽). 행은 유지한다.
            _logger.warning("종목 객체 생성 실패 (%s) — 실적·배당이 전부 비어 나간다: %s", t, e)
        return {"ticker": t, "earn_date": earn_date, "div_date": div_date, "div_yield": div_yield}

    def _fetch():
        from concurrent.futures import ThreadPoolExecutor, as_completed
        results: dict[str, dict] = {}
        with ThreadPoolExecutor(max_workers=min(len(tickers), 8)) as pool:
            futures = {pool.submit(_fetch_one, t): t for t in tickers}
            for fut in as_completed(futures):
                row = fut.result()
                results[row["ticker"]] = row
        # 원래 순서 유지
        return [results[t] for t in tickers if t in results]

    return _cached(key, ttl, _fetch)


# 마지막 배당락이 이보다 오래됐으면 '지금의 배당수익률' 을 만들지 않는다 —
# 배당을 끊은 종목에 몇 년 전 배당이 붙는다.
_DIV_YIELD_MAX_AGE_DAYS = 400
_DIV_PER_YEAR = {"monthly": 12, "quarterly": 4, "semi-annual": 2, "semiannual": 2,
                 "annual": 1, "annually": 1}


def _fmp_dividend_yield(t: str, rows: list[tuple], today) -> "str | None":
    """연간 배당 / 현재가 × 100 → "x.xx%". 못 구하면 None.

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
        return None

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
        return None

    try:
        from backend.services.live_quotes import get_quotes
        px = (get_quotes([t], backfill=False).get(t) or {}).get("price")
        px = float(px) if px is not None else None
    except Exception as e:
        _logger.warning("배당수익률용 현재가 조회 실패 (%s): %s", t, e)
        px = None
    if px is None or not (px > 0):
        _logger.warning("배당수익률 계산 불가 (%s) — 현재가 없음", t)
        return None
    return f"{annual / px * 100:.2f}%"


def _earnings_dividends_fmp(t: str, sym: str) -> dict:
    """get_earnings_dividends 의 FMP 경로. 출력 모양은 yfinance 경로와 같다.

    earn_date  `earnings` 중 아직 실적이 안 나온(epsActual 이 null) 오늘 이후 첫 날짜
    div_date   `dividends` 중 오늘 이전(포함) 마지막 배당락일 — 선언만 된 미래
               배당락은 제외 (yfinance `dividends` 도 지난 것만 줬다)
    div_yield  현재가 기준 연간 배당수익률, "0.30%" = 0.30% (_fmp_dividend_yield).
               배당 이력이 없거나 마지막 배당이 400일보다 오래됐거나 계산할 수
               없으면 None — 0% 로 적지 않는다 ('무배당' 과 '모름' 은 다르다).
    실패는 종목별로 로그를 남기고 그 칸만 비운다 (행은 유지).
    """
    from datetime import date as _date
    from backend.services import fmp
    from backend.services.market_calendar import now_et
    today = now_et().date()
    earn_date, div_date, div_yield = "N/A", "-", None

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
    except fmp.FMPError as e:
        _logger.warning("실적 일정 조회 실패 (%s, FMP) — N/A 로 나간다: %s", t, e)

    try:
        rows = []
        for r in fmp.dividends(sym, limit=12):
            try:
                rows.append((_date.fromisoformat(str(r.get("date", ""))[:10]), r))
            except ValueError:
                continue
        past = [d for d, _ in rows if d <= today]
        if past:
            div_date = max(past).strftime("%b %d")
        if rows:
            div_yield = _fmp_dividend_yield(t, rows, today)
    except fmp.FMPError as e:
        _logger.warning("배당 조회 실패 (%s, FMP) — 배당일·배당수익률이 비어 나간다: %s", t, e)

    return {"ticker": t, "earn_date": earn_date, "div_date": div_date, "div_yield": div_yield}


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


def _investing_daily(instrument_id: str, days: int = 14) -> list[dict]:
    """인베스팅 일별 시세 (최신이 먼저). 실패하면 예외를 그대로 올린다."""
    import requests
    from datetime import date, timedelta
    end = date.today() + timedelta(days=1)
    start = end - timedelta(days=days)
    r = requests.get(
        f"https://api.investing.com/api/financialdata/historical/{instrument_id}",
        params={"start-date": start.isoformat(), "end-date": end.isoformat(),
                "time-frame": "Daily", "add-missing-rows": "false"},
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 Chrome/120 Safari/537.36",
            "domain-id": "kr", "Accept": "application/json",
            "Referer": "https://kr.investing.com/",
        },
        # (연결, 읽기). 15초였을 때 인베스팅이 멈추면 한국 /metrics 요청마다
        # 그만큼 기다렸다 — 이 값은 지표 한 칸이라 기다릴 가치가 없다.
        timeout=(3, 5),
    )
    r.raise_for_status()
    rows = (r.json() or {}).get("data") or []
    return sorted(rows, key=lambda x: x.get("rowDateRaw") or 0, reverse=True)


def volatility_index(market: str) -> dict:
    """그 시장의 변동성 지수 최신값.

    반환: {"value", "prev_close", "change_pct", "as_of", "label", "source"}.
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
        return _volatility_index_fetch(spec.code, key, source, symbol, empty)
    finally:
        lock.release()


def _fmp_symbol_of(symbol: str):
    from backend.services.price_source import fmp_symbol
    return fmp_symbol(symbol)


def _volatility_index_fetch(code: str, key: str, source: str, symbol: str, empty: dict) -> dict:
    """volatility_index 의 실제 조회. `_vol_lock(key)` 를 쥔 채로만 부른다."""
    from backend.db.market_cache import save_common
    now = time.time()
    out = dict(empty)
    try:
        if source == "investing":
            rows = _investing_daily(symbol)
            closes = [(float(str(x["last_close"]).replace(",", "")), x.get("rowDateTimestamp"))
                      for x in rows if x.get("last_close") not in (None, "")]
            if closes:
                out["value"], out["as_of"] = closes[0][0], closes[0][1]
                if len(closes) > 1:
                    out["prev_close"] = closes[1][0]
        elif source == "yahoo" and _fmp_symbol_of(symbol):
            # 미국 VIX — FMP quote (Starter 에서 ^VIX 허용, 실측). 정규장 기준 값이고
            # previousClose 가 전일 종가다.
            from backend.services import fmp
            q = fmp.quote(_fmp_symbol_of(symbol)) or {}
            px, prev = q.get("price"), q.get("previousClose")
            if px is not None and float(px) > 0:
                out["value"] = float(px)
                ts = q.get("timestamp")
                if ts:
                    from backend.services.market_calendar import ET
                    out["as_of"] = datetime.fromtimestamp(int(ts), tz=ET or timezone.utc).isoformat()
                if prev is not None and float(prev) > 0:
                    out["prev_close"] = float(prev)
        elif source == "yahoo":
            import yfinance as yf
            h = yf.Ticker(symbol).history(period="5d")["Close"].dropna()
            if len(h):
                out["value"], out["as_of"] = float(h.iloc[-1]), h.index[-1].isoformat()
                if len(h) > 1:
                    out["prev_close"] = float(h.iloc[-2])
        else:
            raise ValueError(f"알 수 없는 변동성 지수 출처: {source!r}")
    except Exception as e:
        _logger.warning("변동성 지수 조회 실패 (%s %s:%s) — 값 없이 둔다: %s",
                       code, source, symbol, e)

    if out["value"] is not None and out["prev_close"]:
        out["change_pct"] = round((out["value"] / out["prev_close"] - 1) * 100, 2)

    if out["value"] is None:
        # 1시간 이내의 마지막 성공값이 있으면 그걸 준다. 안 그러면 같은 순간에
        # 잠금을 못 얻은 요청은 그 값을, 가져오던 요청과 이후 1분은 '—' 를 받아
        # 화면이 요청마다 번갈아 바뀐다. 오래된 값을 쓴다는 사실은 남긴다.
        last = _vol_last_good.get(key)
        if last and now - last[0] <= _VOL_STALE_OK:
            _logger.warning("변동성 지수 %s 조회 실패 — %d초 전 마지막 성공값을 쓴다 (%s:%s)",
                            code, int(now - last[0]), source, symbol)
            _vol_memo[key] = (now + _VOL_TTL_FAIL, last[1])
            return last[1]
        _logger.warning("변동성 지수 %s 값 없음 (%s:%s)", code, source, symbol)
        _vol_memo[key] = (now + _VOL_TTL_FAIL, out)
        return out
    save_common(key, out, ttl_seconds=_VOL_TTL_OK)
    _vol_memo[key] = (now + _VOL_TTL_OK, out)
    _vol_last_good[key] = (now, out)
    return out
