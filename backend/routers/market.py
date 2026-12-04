"""
routers/market.py
──────────────────
시장 데이터 API (시세, 섹터, FRED 거시경제, 뉴스)
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Query

from backend.services.auth import current_user
from backend.services.markets import market_param
from backend.services.market_data import (
    get_close_df,
    get_sector_table,
    get_fred_macro,
    get_portfolio_news,
    get_earnings_dividends,
    get_market_snapshot,
    )

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/market", tags=["market"])


# 스냅샷을 '지금 값'으로 인정하는 한계. 지수는 장중 계속 움직이므로 짧게 잡는다.
_SNAPSHOT_MAX_AGE_SEC = 15 * 60


def _fresh(updated_at: "str | None") -> bool:
    """스냅샷 한 건이 아직 쓸 만한지."""
    if not updated_at:
        return False
    from datetime import datetime, timezone
    try:
        ts = datetime.fromisoformat(str(updated_at))
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    age = (datetime.now(tz=timezone.utc) - ts).total_seconds()
    return age <= _SNAPSHOT_MAX_AGE_SEC


@router.get("/snapshot")
def market_snapshot():
    """S&P500, NASDAQ, KOSPI, VIX, BTC, Gold 등 주요 지수 현재가 + 등락률."""
    from datetime import datetime
    from backend.db.market_cache import get_snapshot as _db_snap
    from backend.services.market_data import SNAPSHOT_TICKERS

    # ① 실시간 시세를 먼저 본다.
    #
    # 예전에는 market_snapshot 테이블을 그냥 반환했다. 그 테이블은 프로세스 내
    # 스케줄러가 60초마다 채우는데 서버리스에서는 그게 꺼져 있어(인스턴스가 0 으로
    # 내려가 돌지 못한다) 며칠 묵은 값이 상단에 계속 떠 있었다 — 한국장이 열려
    # 있는데 KOSPI 가 5일 전 수치였다.
    #
    # 폴백이던 일봉 계산도 답이 아니다. 전일 종가라 장중에는 틀리고 등락률이
    # 0% 로 나와 '보합'처럼 보인다. live_quotes 는 종목 상세가 이미 쓰는 경로로,
    # 지수도 웹소켓/폴링으로 받아 온다.
    try:
        from backend.services.live_quotes import get_quotes
        live = get_quotes(list(SNAPSHOT_TICKERS), max_age=60,
                          backfill=False, interval="5m")
        prices = {t: v for t, v in (live or {}).items()
                  if isinstance(v, dict) and v.get("price") is not None}
        if prices:
            return {"prices": prices, "timestamp": datetime.now().isoformat()}
    except Exception as e:
        logger.warning(f"실시간 스냅샷 실패, DB 로 폴백: {e}")

    # ② 실시간을 못 받으면 DB 스냅샷 — 단, 신선한 것만.
    snap = _db_snap()
    if snap:
        stale_ok = {t: v for t, v in snap.items()
                    if t in SNAPSHOT_TICKERS and _fresh(v.get("updated_at"))}
        if stale_ok:
            return {"prices": stale_ok, "timestamp": datetime.now().isoformat()}

    # ③ 마지막 수단: 일봉 기반 계산 (장중이면 전일 종가)
    close_df = get_close_df([], period="5d", ttl=60)
    return get_market_snapshot(close_df)


@router.get("/prices")
def get_prices(
    tickers: str = Query(..., description="콤마 구분 티커 목록. 예: NVDA,AAPL,MSFT"),
    period: str = Query(default="1y", description="기간. 예: 5d, 1mo, 1y, 5y (일봉 DB 는 최근 5년만 둔다)"),
):
    """
    지정 티커들의 종가 시계열 반환.
    최근 종가 + 전일 대비 등락률도 함께 포함.
    """
    ticker_list = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    if not ticker_list:
        return []

    close_df = get_close_df(ticker_list, period=period, ttl=60)
    if close_df.empty or len(close_df) < 2:
        return []

    result = []
    for ticker in ticker_list:
        if ticker not in close_df.columns:
            continue
        series = close_df[ticker].dropna()
        if len(series) < 2:
            continue
        cur  = float(series.iloc[-1])
        prev = float(series.iloc[-2])
        chg  = (cur / prev - 1) * 100 if prev else 0.0
        result.append({
            "ticker":   ticker,
            "current":  round(cur, 2),
            "prev":     round(prev, 2),
            "chg_pct":  round(chg, 4),
            "series": [
                {"date": d.strftime("%Y-%m-%d"), "close": round(float(v), 2)}
                for d, v in series.items()
            ],
        })
    return result


@router.get("/sectors")
def get_sectors(market: str = Depends(market_param)):
    """섹터 ETF 등락률 테이블. 미국은 SPDR 11 섹터, 한국은 KODEX 업종."""
    return get_sector_table(market)


@router.get("/macro")
def macro_data(market: str = Depends(market_param)):
    """거시경제 지표. 미국은 FRED, 한국은 한국은행 ECOS + FRED 조합."""
    # 응답에 시장을 싣는다 — 시장마다 키가 달라서, 화면이 다른 시장의 응답을 제 시장의
    # 라벨로 그리면 미국 10년물이 '국고채 10Y' 가 된다 (검증 2026-11-30). 화면은 이 값이
    # 지금 시장과 다르면 그리지 않는다 (frontend lib/macroRows.ts `macroMatchesMarket`).
    if market == "KR":
        from backend.services.korea_macro import get_korea_macro
        return {**get_korea_macro(), "market": "KR"}
    return {**get_fred_macro(), "market": "US"}



@router.get("/news")
def portfolio_news(
    tickers: str = Query(..., description="콤마 구분 티커. 예: NVDA,AAPL"),
    max_per: int = Query(default=2, ge=1, le=5),
    market: str = Depends(market_param),
):
    """보유 종목 + MACRO 뉴스 최신순 정렬. 시장 뉴스는 시장별 (§1.1)."""
    ticker_list = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    return get_portfolio_news(ticker_list, max_per=max_per, market=market)


# ── 뉴스 탭 두 갈래 (운영자 요청 2026-12-04) — services/news_feed ────────────────
# 위의 /news(섞인 목록)는 배포 직후 옛 화면이 부를 수 있어 남겨 둔다.

# 화면은 제목('뉴스를 불러오지 못했어요') 아래에 이 문장을 붙인다 — 제목을 되풀이하지 않는다.
_NEWS_FAILED = "뉴스 출처에 지금 닿지 않아요. 잠시 뒤 다시 시도해 주세요."
_NEWS_HOLDINGS_FAILED = "보유 종목을 지금 읽지 못했어요. 잠시 뒤 다시 시도해 주세요."


@router.get("/news/macro")
def market_news(market: str = Depends(market_param)):
    """시장·매크로 기사 (금리·환율·지수·경제지표·정책). 시장별 출처 (§2.1).

    출처가 **전부** 실패하면 503 — 빈 목록을 '기사 없음' 처럼 주지 않는다 (§2.3).
    일부만 실패하면 200 + `failed_sources`.
    """
    from fastapi import HTTPException
    from backend.services.news_feed import get_market_news
    out = get_market_news(market)
    if out["sources"] and len(out["failed_sources"]) == out["sources"]:
        logger.warning("시장 뉴스 출처 전부 실패 (%s: %s)", market, ",".join(out["failed_sources"]))
        raise HTTPException(status_code=503, detail=_NEWS_FAILED)
    return out


def _held_tickers_for_news(uid: str, market: str) -> list[str]:
    """이 사용자·시장의 보유 종목 — 매입 원가가 큰 순 (종목 상한을 넘으면 작은 보유부터 빠진다).

    보유는 **토큰의 uid 로만** 읽는다 (§2.2) — 화면이 보낸 티커 목록을 믿으면 아무 종목이나 30개씩
    외부 뉴스 호출을 펼칠 수 있다. 원가가 같으면 티커 순 (응답 순서가 요청마다 흔들리지 않게)."""
    from backend.db.portfolio_repo import get_holdings
    held = get_holdings(uid, market=market)

    def cost(v: dict) -> float:
        try:
            return float(v.get("q") or 0) * float(v.get("avg") or 0)
        except (TypeError, ValueError):
            return 0.0
    return [t for t, _ in sorted(held.items(), key=lambda kv: (-cost(kv[1]), kv[0]))]


@router.get("/news/stocks")
def stock_news(
    per: int = Query(default=8, ge=1, le=10, description="종목당 최대 건수"),
    market: str = Depends(market_param),
    user: dict = Depends(current_user),
):
    """보유 종목별 기사. 종목마다 공용 캐시(사용자 무관) — 사용자는 조합만 다르다.

    로그인 필수이고 종목은 **서버가 토큰의 uid 로 읽은 보유**다 (§2.2 — 쿼리로 티커를 받지 않는다).
    보유가 없으면 200 + 빈 목록. 종목이 **전부** 실패하면 503, 일부만이면 200 + `failed` · 종목별 `status`.
    """
    from fastapi import HTTPException
    from backend.routers._errors import hidden_http_error
    from backend.services.news_feed import get_stock_news
    try:
        tickers = _held_tickers_for_news(user["uid"], market)
    except Exception as e:
        raise hidden_http_error(logger, "뉴스용 보유 종목 조회", e, status_code=503, message=_NEWS_HOLDINGS_FAILED)
    out = get_stock_news(tickers, market=market, per_ticker=per)
    if out["tickers"] and len(out["failed"]) == len(out["tickers"]):
        raise HTTPException(status_code=503, detail=_NEWS_FAILED)
    return out


@router.get("/earnings")
def earnings_dividends(
    tickers: str = Query(..., description="콤마 구분 티커"),
):
    """종목별 다음 실적일 + 최근 배당일 + 배당수익률."""
    ticker_list = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    return get_earnings_dividends(ticker_list)


@router.get("/ticker-names")
def ticker_names(tickers: str = "", market: str = Depends(market_param)):
    """티커 → 표시용 이름 사전.

    한국 종목은 코드(005930.KS)만으로 어느 회사인지 알 수 없어 화면 곳곳에서
    이름이 필요하다. 화면마다 종목 수만큼 왕복하면 목록이 느려지므로 한 번에
    받아 프론트에서 캐시한다.

    tickers 를 주면 그것만(`markets.name_map_for` — 사전에 없으면 상장목록에서 코드로 찾는다),
    비우면 그 시장의 전체 사전(`korea_universe.name_map` — 상장 전체 + ETF·ETN + 시총 상위)을
    돌려준다. 예전 전체 사전은 시총 상위 350종 + ETF 뿐이라 중소형주가 화면에 코드로 보였다.
    """
    if market != "KR":
        # 미국은 티커가 곧 이름 역할을 해서 이 사전이 필요 없다.
        return {}
    wanted = [t.strip().upper() for t in tickers.split(",") if t.strip()]
    try:
        if wanted:
            from backend.services.markets import name_map_for
            found = name_map_for(wanted, "KR")
            # 못 찾은 종목은 넣지 않는다 — 화면이 코드로 떨어진다 (이름 칸에 코드를 넣지 않는다).
            return {t: n for t, n in found.items() if n and n != t}
        from backend.services.korea_universe import name_map
        return name_map()
    except Exception as e:
        logger.warning(f"종목명 사전 조회 실패: {e}")
        return {}
