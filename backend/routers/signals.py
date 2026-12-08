"""
routers/signals.py
───────────────────
매매 타이밍 신호 API (전수 스캔 / 개별 전략)
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta
from typing import Optional

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query

from backend.routers._errors import hidden_http_error, user_sentence
from backend.services import fmp, price_source

logger = logging.getLogger(__name__)

# trading_signals.detect_regime_er 가 사용자용 문장으로 올리는 ValueError.
_REGIME_USER_REASONS = (re.compile(r"ER 계산에 필요한 데이터 부족"),)

from backend.db.market_cache import get_common, save_common
from backend.services.anon_quota import anon_quote_limit
from backend.services.market_data import (
    get_close_df, _cached, is_known_missing, remember_missing_ticker,
)
from backend.services.markets import market_param
from backend.services.trading_signals import (
    detect_regime_er,
    get_sp500_universe,
    sma_macd_rsi_scan,
    technical_chart_detail,
    pairs_auto_detail,
    pair_sectors,
    pairs_precomputed_key,
    sector_key,
    PAIRS_CACHE_VERSION,
)

router = APIRouter(prefix="/api/signals", tags=["signals"])


# ── 입력 해석 ────────────────────────────────────────────────────────────────
#
# 화면은 입력을 검색으로 풀어 티커를 보낸다 (lib/suggestions resolveTickerInput). 그래도 풀지 못한
# 입력이 그대로 올 수 있다 — 옛 화면, 검색 실패, 사전에 없던 한국 ETF('069500' · 'KODEX 200'). 예전에는
# '069500' 이 "069500 데이터 없음", 'KODEX 200' 이 "…은 현재 선택한 시장의 종목이 아닙니다" 였다
# (QA 2026-11-30) — 있는 종목인데 없다고, 시장이 맞는데 틀렸다고 했다.
#   · 한국 화면의 6자리 코드는 상장목록·ETF 목록으로 .KS/.KQ 를 붙인다 (`korea_universe.lookup`)
#   · 티커 모양이 아닌 입력(공백·한글)은 '찾지 못했다' 고 말한다 — 시장 탓을 하지 않는다
_TICKER_SHAPE = re.compile(r"\^?[A-Z0-9][A-Z0-9.\-=&]*")
# 한국 종목코드 6자리 — 숫자로 시작하고 영문이 섞일 수 있다 (2024년부터 새 코드 `0043B0`).
_KR_CODE = re.compile(r"\d[0-9A-Z]{5}")


def _resolve_typed(ticker: str, market: str) -> str:
    """요청의 티커를 정규화한다. 한국 화면의 6자리 코드는 접미사를 붙인다 (못 찾으면 그대로)."""
    t = (ticker or "").strip().upper()
    if market == "KR" and _KR_CODE.fullmatch(t):
        try:
            from backend.services.korea_universe import lookup
            row = lookup(t)
        except Exception:
            logger.warning("한국 코드 해석 실패 (%s)", t, exc_info=True)
            row = None
        if row and row.get("ticker"):
            return str(row["ticker"]).upper()
    return t


def _not_found(typed: str) -> HTTPException:
    return HTTPException(
        status_code=400,
        detail=f"'{typed}' 종목을 찾지 못했습니다. 종목명이나 코드로 검색해 목록에서 골라 주세요.")


def _require_ticker_shape(raw: str, ticker: str, market: str) -> None:
    """티커로 읽을 수 없는 입력이면 '찾지 못했다' 400. 한국 화면의 풀리지 않은 6자리 코드도 같다."""
    if not _TICKER_SHAPE.fullmatch(ticker):
        raise _not_found((raw or "").strip())
    if market == "KR" and _KR_CODE.fullmatch(ticker):
        raise _not_found(ticker)


# ══════════════════════════════════════════════════════════════════════════════
# 엔드포인트
# ══════════════════════════════════════════════════════════════════════════════


@router.get("/regime")
def market_regime(
    ticker:    Optional[str] = Query(default=None,
                                     description="분석 티커. 생략하면 시장의 대표 지수"),
    years:     int   = Query(default=1, ge=1, le=5, description="표시 기간 (1-5년)"),
    window:    int   = Query(default=20, ge=5, le=120, description="ER 계산 기간(거래일)"),
    threshold: float = Query(default=0.30, ge=0.05, le=0.90, description="추세 판정 임계값"),
    market:    str   = Depends(market_param),
    _quota:    Optional[dict] = Depends(anon_quote_limit),     # 비로그인 IP 한도 (ISSUES D-3)
):
    """효율성 비율(ER) 기반 시장 국면 분류 (상승/횡보/하락).

    카우프만 효율성 비율(ER) = |기간 순변동| / 기간 내 일별 절대변동 합.
    한 방향으로 곧게 가면 1 에 가깝고, 요동치며 제자리면 0 에 가깝다.

        ER < threshold           → 횡보
        ER ≥ threshold, 순변동>0 → 상승
        ER ≥ threshold, 순변동<0 → 하락

    종가만 있으면 되므로 가격 캐시(get_close_df)를 그대로 쓴다 — OHLCV 를 매번
    내려받던 K-Means 방식과 달리 네트워크 호출이 없다. 계산도 결정적이라
    같은 입력이면 항상 같은 결과가 나온다.
    """
    # 티커를 안 주면 그 시장의 대표 지수를 쓴다. 예전에는 기본값이 ^GSPC
    # 하드코딩이라, `?market=KR` 만 준 호출자가 S&P500 국면을 받으면서
    # 시장이 반영됐다고 믿었다 — 무시되는데 무시된다는 신호가 없었다.
    # (화면은 RegimePanel 이 ^KS11 을 명시적으로 넘겨서 영향이 없었다.)
    from backend.services.markets import benchmark_for
    raw = ticker
    ticker = _resolve_typed(ticker or benchmark_for(market), market)
    _require_ticker_shape(raw or ticker, ticker, market)

    from backend.services.market_data import _cache_get, _cache_put, data_freshness
    from backend.services.market_calendar import price_can_move
    # v2 — 응답에 `period_start`·`period_short` 가 붙었다. 24시간 자산은 주말 봉까지 담는다 (fill=False).
    _ck  = f"regime_er:v2:{ticker}_{years}_{window}_{threshold}"
    # 게이트는 티커별이다 (§2.7). 미국 시간외 여부로 가르면 한국 지수가 한국장
    # 중에 1시간짜리 캐시를 받았다.
    _ttl = 300 if price_can_move(ticker) else 3600

    def _stamp(p: dict) -> dict:
        # 기준일(as_of = 종가의 마지막 날)과 뒤처짐(behind)을 응답마다 다시 잰다 — 캐시된
        # 값이라도 '지금' 의 마지막 확정 세션과 비교해야 한다. market_prices 에 막 끝난 세션이
        # 아직 없으면 국면·차트가 조용히 전 세션에서 끝났다 (ISSUES R-5, market_data 주석).
        return {**p, **data_freshness(ticker, p.get("as_of"))}

    _hit = _cache_get(_ck, _ttl)
    if _hit is not None:
        return _stamp(_hit)
    # 방금 '데이터 없음' 이던 티커는 공급원을 다시 부르지 않는다 (D-3). 없는 티커는
    # get_close_df 안에서 DB → 수집 → 폴백 수집으로 공급원을 두 번 부른다.
    if is_known_missing(ticker):
        raise HTTPException(status_code=400, detail=f"{ticker} 데이터 없음")

    # 일봉은 최근 5년만 보관된다 (price_source.RETENTION_YEARS). years=5 는 오류가
    # 아니라 **있는 만큼** 보여 준다: ER 은 앞쪽 `window` 거래일이 워밍업이라 국면
    # 라벨은 '5년 전 + window 거래일' 부터 시작하고, regime_pct 는 그 라벨들로 잰다
    # (window=20 이면 약 4년 11개월, 최대 window=120 이면 약 4년 6개월).
    # 실제 시작일은 chart_data 의 첫 날짜가 말한다.
    # include_market=False — 시장 지수(ALWAYS_FETCH)를 섞으면 프레임 날짜가 미·한
    # 캘린더의 합집합이 되고, 이 종목의 휴장일이 전날 종가로 채워진 '보합일' 로
    # 들어온다 (NVDA 에 미국 휴장일 10일, 삼성전자에 설·추석 등 15일 — ISSUES Q-2).
    # 국면 라벨·regime_pct·ER 이 그 가짜 날을 센다. 이 종목 하나만 받으면 자기
    # 거래일만 남는다.
    #
    # fill=False — 이 종목의 실제 관측치만. 기본값(fill=True)은 주말 행을 지운다: 암호화폐(BTC-USD)는
    # 토·일에도 거래하는데 국면·차트가 금요일에서 끝났고, 24시간 자산이라 '최신' 으로 표시됐다
    # (QA 2026-11-30). 한 종목만 받으므로 ffill 할 빈칸도 없다 — 주식에는 차이가 없다 (주말·휴장일
    # 행은 save_prices_to_db 가 처음부터 저장하지 않는다).
    close_df = get_close_df([ticker], period="5y", ttl=300, include_market=False, fill=False)
    if ticker not in close_df.columns:
        remember_missing_ticker(ticker)
        raise HTTPException(status_code=400, detail=f"{ticker} 데이터 없음")
    price_all = close_df[ticker].dropna()
    # 국면·차트가 쓴 종가의 마지막 날. 빈 시계열이면 None (아래 detect_regime_er 가 400 을 준다).
    data_as_of = price_all.index.max().strftime("%Y-%m-%d") if len(price_all) else None

    try:
        result = detect_regime_er(price_all, window=window, threshold=threshold)
    except ValueError as e:
        # 데이터가 짧다는 사유는 detect_regime_er 가 사용자용 문장으로 올린다
        # ("ER 계산에 필요한 데이터 부족 (N행, 최소 M행)"). 그 밖의 ValueError 는
        # numpy·pandas 의 내부 문구라 로그로만 남긴다.
        reason = user_sentence(e, _REGIME_USER_REASONS)
        if reason is not None:
            raise HTTPException(status_code=400, detail=reason)
        raise hidden_http_error(logger, f"시장 국면 계산 ({ticker}, {market})", e, status_code=500,
                                message="시장 국면을 계산하지 못했습니다. 잠시 후 다시 시도해 주세요.")

    rl = result.get("regime_labels")
    if rl is None or len(rl) == 0:
        return _stamp({"ticker": ticker, "current_regime": "Unknown",
                       "regime_pct": {}, "n_regimes": 3, "chart_data": [],
                       "method": "efficiency_ratio", "current_er": None,
                       "window": window, "threshold": threshold, "as_of": data_as_of,
                       "period_start": None, "period_short": None})

    rl_series    = pd.Series(rl)
    cutoff       = rl_series.index.max() - pd.Timedelta(days=365 * years)
    rl_window    = rl_series[rl_series.index >= cutoff]
    price_window = price_all[price_all.index >= cutoff]

    counts = rl_window.value_counts()
    total  = len(rl_window)
    regime_counts = {
        r: round(counts.get(r, 0) / total * 100, 1) if total > 0 else 0.0
        for r in ["Bull", "Sideways", "Bear"]
    }

    # 날짜마다 `.loc` 로 찾지 않고 사전으로 — 같은 값이다 (종가 인덱스는 날짜당 한 행. 아니면 예전 방식).
    # 5년이면 1,200점에 40ms 가 들었다 (2026-12-04 실측).
    if price_window.index.is_unique:
        _pw = dict(zip(price_window.index, price_window.to_numpy(dtype=float).tolist()))
        chart_data = [
            {"date": date.strftime("%Y-%m-%d"), "price": round(_pw[date], 2), "regime": regime}
            for date, regime in rl_window.items()
            if date in _pw
        ]
    else:
        chart_data = [
            {
                "date":   date.strftime("%Y-%m-%d"),
                "price":  round(float(price_window.loc[date]), 2),
                "regime": regime,
            }
            for date, regime in rl_window.items()
            if date in price_window.index
        ]

    # 실제로 그린 구간의 첫날과, 그 구간이 요청 기간(`years`)보다 짧은가. 화면은 '5년 기간 내 비율'
    # 이라고 적었는데 한국 종목은 DB 에 2년 남짓만 있어 2024-10-08 부터의 비율이었다 (QA 2026-11-30).
    # 앞쪽 `window` 거래일은 ER 워밍업이라 보관 5년을 다 채워도 라벨은 그만큼 늦게 시작한다 — 그 만큼
    # (거래일 → 달력일, 여유 10일)은 '짧다' 로 치지 않는다.
    period_start = chart_data[0]["date"] if chart_data else None
    period_short = None
    if period_start is not None:
        slack = pd.Timedelta(days=int(window * 7 / 5) + 10)
        period_short = bool(pd.Timestamp(period_start) > cutoff + slack)

    _payload = {
        "ticker":         ticker,
        "current_regime": result.get("current_regime", "Unknown"),
        "regime_pct":     regime_counts,
        "n_regimes":      result.get("n_regimes", 3),
        "chart_data":     chart_data,
        "method":         "efficiency_ratio",
        # 판정 근거를 화면에서 확인할 수 있도록 현재 ER 값과 설정을 함께 내려보낸다
        "current_er":     result.get("current_er"),
        "window":         result.get("window", window),
        "threshold":      result.get("threshold", threshold),
        "as_of":          data_as_of,
        "period_start":   period_start,
        "period_short":   period_short,
    }
    # 뒤처진 프레임으로 만든 국면은 짧게만 둔다. get_close_df 는 뒤처진 프레임을 120초만
    # 두는데(그 사이 백그라운드 갱신이 그 세션을 쓴다), 그걸로 만든 이 결과가 장외에는 3600초
    # 살아 — 한국은 18:00 뒤가 장외이고 야후가 막 끝난 세션을 채우는 때(01~03시 KST)다 — DB 에
    # 새 세션이 들어온 뒤에도 국면 패널이 한 시간 동안 전 세션에 머물렀다 (2026-11-25 검토
    # verify:rules-ui:3). 표지(behind)는 정직했지만 '받는 대로 반영' 이 아니었다.
    from backend.services.market_data import _BEHIND_FRAME_MAX_AGE
    _behind = data_freshness(ticker, data_as_of)["behind"] is True
    _cache_put(_ck, _payload, max_age=_BEHIND_FRAME_MAX_AGE if _behind else None)
    return _stamp(_payload)


def _drop_funds(tickers: list[str]) -> list[str]:
    """ETF·ETN·리츠·펀드를 뺀 목록 (순서 유지) — `korea_universe.is_fund` 를 종목마다 부른 것과 같은 결과.

    판정 표(`_fund_lookup` — 캐시 세 칸)를 **한 번만** 읽는다. 종목마다 `is_fund` 를 부르면 그때마다 표를
    읽었고, 칸 하나가 캐시에 없으면(비어 있는 사전은 메모리에 남지 않는다) 매번 DB 를 다녀왔다 — 한국 매매신호
    목록 20종목에 6초 (2026-12-04 로컬 실측). `is_fund` 는 한국 접미사가 아닌 티커에 표를 보지 않으므로,
    한국 종목이 없으면 여기서도 표를 읽지 않는다 (미국 페어가 표를 읽느라 느려지지 않게).
    """
    if not any((t or "").upper().strip().endswith((".KS", ".KQ")) for t in tickers):
        return list(tickers)
    from backend.services.korea_universe import drop_funds
    return drop_funds(list(tickers))


def _universe_for(market: str) -> list[str]:
    """스캔 대상 종목. 미국은 S&P500, 한국은 시총 상위(KOSPI200·KOSDAQ150 대응).

    한국 유니버스는 수집 작업이 미리 만들어 둔 것을 읽기만 한다 — 시총 조회가
    종목당 1초를 넘어 요청 처리 중에 만들면 그대로 타임아웃이다.
    """
    if market == "KR":
        from backend.services.korea_universe import get_scan_universe
        return get_scan_universe()
    return get_sp500_universe()


# 화면에 적는 스캔 대상 이름. **위 `_universe_for` 와 같은 자리에 둔다** — 화면이
# 시장을 보고 따로 이름을 지으면 유니버스를 바꿀 때 문구만 옛 이름으로 남는다
# (실제로 한국 화면이 "S&P500 350개 종목" 이라고 적고 있었다).
_UNIVERSE_LABEL = {"US": "S&P500", "KR": "KOSPI200·KOSDAQ150"}


# 스캔 결과 캐시 키. scheduler._update_signal_scan 과 **같은 키**여야 한다.
# 버전은 저장 내용이 바뀔 때 올린다 — v3 는 `scores`(유니버스 전 종목의 상승·하락 지표
# 점수)를 함께 담는다. v4 (2026-12-08): 목록을 조건 밖 종목으로 채우지 않는다 (완화 사다리의
# 추세·가격 제거 단계 삭제) — v3 캐시에는 채워 넣은 목록이 남아 있다. 키가 같으면 옛 캐시가
# TTL 동안 계속 읽힌다.
def _scan_cache_key(market: str) -> str:
    return f"signal_scan:v4:{market}"


# ── 기준일은 그 종목의 실제 관측치로 ──────────────────────────────────────────
#
# 스캔(`scheduler._update_signal_scan`)과 페어 사전 계산(`scheduler._precompute_pairs`)은 유니버스
# 전체를 한 프레임으로 읽는다. 예전에는 그 프레임을 **ffill** 했다 (`get_prices_from_db(fill=True)`).
# 지금은 둘 다 실제 관측치(`fill=False`)로 계산하지만, 그 전에 저장된 결과(스캔 최대 30시간 · 페어 25시간)와
# 계산 뒤에 DB 가 바뀐 경우(아래) 때문에 여기서 계속 맞춰 본다. 예전 프레임의 마지막 날은
# 유니버스 중 **누구든** 그 날 행이 있는 날이고, 그 날 행이 없는 종목은 전날 종가가 복사돼 들어간다.
# 그 프레임의 마지막 날을 기준일로 쓰면 자기 데이터는 전 세션에서 끝난 종목이 '최신' 표지를 받았다
# (2026-11-25 01:00 KST — SK하이닉스는 11-24 가 있고 삼성전자는 11-23 에서 끝났는데 삼성전자 페어
# 차트가 11-23 종가를 복사한 11-24 점으로 끝나며 "11/24 종가 기준" 회색 표지 · 검토 rules-ui:0,
# regression:1). 그래서 기준일·마지막 점을 **ffill 없는 관측치**(`fill=False`)와 맞춰 본다.
#
# 날짜만 보면 안 된다: 사전 계산 뒤에 그 날 행이 DB 에 들어오면 날짜는 맞는데 값은 복사본이다.
# ffill 한 값은 '그 종목의 마지막 실제 종가' 와 같으므로, 값이 실제 관측치와 맞는 가장 최근 날이
# 그 점수·차트의 진짜 기준일이다.

def _observed_closes(tickers: list[str], period: str = "3mo") -> "pd.DataFrame | None":
    """그 티커들의 **실제 관측치**(ffill 없음 · 시장 지수 섞지 않음). 못 읽으면 None."""
    try:
        df = get_close_df(list(dict.fromkeys(tickers)), period=period, ttl=300,
                          include_market=False, fill=False)
    except Exception:
        logger.warning("관측 종가 조회 실패 (%s) — 기준일을 확인하지 못한다", tickers[:5], exc_info=True)
        return None
    if df is None or df.empty:
        return None
    return df


def _same_close(a, b) -> bool:
    """응답에 실린 값(소수 둘째 자리 반올림)과 실제 종가가 같은 관측인가."""
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    if a != a or b != b:
        return False
    return abs(a - b) <= max(0.006, abs(a) * 1e-6)


def _observed_at(obs: "pd.DataFrame | None", ticker: str, day: str, value) -> "bool | None":
    """그 날 그 값이 그 종목의 실제 관측치인가. 관측치를 못 읽었으면 None (모름)."""
    if obs is None or ticker not in obs.columns:
        return None
    s = obs[ticker].dropna()
    ts = pd.Timestamp(day)
    if ts not in s.index:
        return False
    return _same_close(s.loc[ts], value)


def _pairs_tail_observed(ticker: str, res: dict) -> "bool | None":
    """페어 결과의 차트가 지금 DB 의 실제 관측치와 같은가 — 끝점과 **지난 이력 전체**.

    True = 전부 확인, False = 하나라도 다르다, None = 관측치를 못 읽어 모른다. 1위 페어 차트(`chart`)와
    상위 페어 차트(`charts`)를 모두 본다 — 화면은 다른 페어를 고르면 그 차트의 마지막 날로 기준일을
    적는다 (PairsTradingPanel).

      · 끝점: 두 종목 모두의 실제 관측치인가 (그 날 행이 없거나 값이 다르면 False — ffill 복사본).
      · 이력: 차트의 지난 점(가격 a·b)이 지금 DB 종가와 같은가. 수정주가 교체
        (`save_prices_to_db(replace_tickers=)` — 배당·분할 뒤 5년치를 통째로 바꾼다)는 과거 종가를
        바꾸고 마지막 종가는 그대로다. 끝점만 보면 옛 차트·스프레드·상관이 다음 사전 계산까지 나갔다
        (검토 2026-11-27). 수집기(`scheduler._pairs_cache_current`)는 유니버스 전체의 입력 지문을
        보지만, 요청 경로에서 그 지문을 다시 내려면 후보 수백 종목의 2년치를 읽어야 한다. 여기서는
        **화면에 나가는 것** — 기준 종목과 상위 페어(≤ top_n+1 종목)의 차트 — 만 그 종목들의
        관측치와 맞춘다. 상위 밖 후보의 교체는 순위만 바꿀 수 있고, 그것은 수집기가 다음 주기에 고친다.
        관측치 창(2년) 앞에 있는 점은 비교하지 않는다 — 창의 시작이 하루씩 움직인다.
    """
    charts = dict(res.get("charts") or {})
    best = (res.get("best") or {}).get("ticker")
    if best and res.get("chart") and best not in charts:
        charts[best] = res["chart"]
    charts = {b: pts for b, pts in charts.items() if pts}
    if not charts:
        return None
    obs = _observed_closes([ticker] + list(charts), period="2y")
    if obs is None:
        logger.warning("페어 차트를 실제 관측치와 맞춰 보지 못했다 (%s) — 기준일 '모름'", ticker)
        return None
    # 차트 점의 날짜 문자열 → Timestamp 를 한 번만 푼다 (페어 5개 × 약 500점 × 두 종목, 대부분 같은 날짜).
    parsed: dict = {}
    unknown = False
    for b, pts in charts.items():
        p = pts[-1]
        day = p.get("date")
        for t, v in ((ticker, p.get("a")), (b, p.get("b"))):
            ok = _observed_at(obs, t, day, v)
            if ok is False:
                logger.info("페어 차트 끝 %s 의 %s 값(%s)이 실제 관측치가 아니다 (%s ↔ %s)",
                            day, t, v, ticker, b)
                return False
            if ok is None:
                unknown = True
        for t, field in ((ticker, "a"), (b, "b")):
            moved = _history_moved(obs, t, pts, field, parsed)
            if moved is None:
                unknown = True
            elif moved:
                logger.info("페어 차트 %s ↔ %s 의 %s 지난 가격 %d점이 지금 DB 종가와 다르다 (예: %s) — "
                            "수정주가 교체 뒤의 옛 결과", ticker, b, t, len(moved), moved[0])
                return False
    return None if unknown else True


_PARSE_FAILED = object()


def _history_moved(obs: "pd.DataFrame | None", ticker: str, pts: list, field: str,
                   parsed: "dict | None" = None) -> "list | None":
    """차트 점들의 `field` 값 중 관측 창 안에서 지금 종가와 다른 날들. 관측치가 없으면 None.

    `parsed` — 날짜 문자열 → Timestamp 메모 (한 결과를 맞춰 보며 여러 번 부를 때 나눠 쓴다). 종가는
    점마다 `s.loc` 대신 사전으로 찾는다 — 같은 판정이다 (관측치 인덱스가 날짜당 한 행일 때. 아니면 예전
    방식). 페어 결과 하나를 맞춰 보는 데 계산만 50ms 남짓 들던 부분이다 (2026-12-04 실측).
    """
    if obs is None or ticker not in obs.columns:
        return None
    s = obs[ticker].dropna()
    if s.empty:
        return None
    first, last = s.index.min(), s.index.max()
    memo = parsed if parsed is not None else {}

    def _parse(raw):
        key = raw if isinstance(raw, str) else None
        if key is not None and key in memo:
            return memo[key]
        try:
            ts = pd.Timestamp(raw)
        except (TypeError, ValueError):
            ts = _PARSE_FAILED
        if key is not None:
            memo[key] = ts
        return ts

    by_day = dict(zip(s.index, s.to_numpy().tolist())) if s.index.is_unique else None
    moved = []
    for p in pts:
        ts = _parse(p.get("date"))
        if ts is _PARSE_FAILED:
            continue
        if ts < first or ts > last:
            continue
        if by_day is not None:
            v = by_day.get(ts, _PARSE_FAILED)
            if v is _PARSE_FAILED or not _same_close(v, p.get(field)):
                moved.append(p.get("date"))
        elif ts not in s.index or not _same_close(s.loc[ts], p.get(field)):
            moved.append(p.get("date"))
    return moved


def _scan_score_as_of(sym: str, scan_as_of, price) -> "tuple[str | None, bool]":
    """스캔 점수의 **이 종목** 기준일 — (날짜 | None, 실제 관측치로 확인했는가).

    스캔의 `as_of` 는 유니버스 프레임의 날짜다 (위 주석). 이 종목의 점수 가격이 실제 종가와 맞는
    가장 최근 날(스캔 날짜 이하)이 이 종목의 기준일이다. 어느 날과도 맞지 않으면(그 뒤 수정주가
    교체 등) 기준일을 모른다 → None. 관측치를 못 읽으면 스캔 날짜를 그대로 두고 '확인 못 함'.
    """
    if not scan_as_of or price is None:
        return (str(scan_as_of)[:10] if scan_as_of else None), False
    obs = _observed_closes([sym])
    if obs is None or sym not in obs.columns:
        logger.warning("스캔 점수의 기준일을 확인하지 못했다 (%s, 스캔 %s) — 관측 종가가 없다", sym, scan_as_of)
        return str(scan_as_of)[:10], False
    s = obs[sym].dropna()
    s = s[s.index <= pd.Timestamp(str(scan_as_of)[:10])]
    for ts in reversed(list(s.index[-15:])):
        if _same_close(s.loc[ts], price):
            day = ts.strftime("%Y-%m-%d")
            if day != str(scan_as_of)[:10]:
                logger.info("스캔 점수 %s 는 %s 종가 기준이다 (스캔 프레임 %s — 그 날 행이 없어 ffill)",
                            sym, day, scan_as_of)
            return day, True
    logger.warning("스캔 점수 가격(%s)이 %s 의 최근 실제 종가 어디와도 맞지 않는다 (스캔 %s) — 기준일을 모른다",
                   price, sym, scan_as_of)
    return None, True


def _load_or_compute_scan(market: str) -> dict:
    """스캔 결과(캐시 우선). 캐시 미스면 DB 종가·거래량으로 즉석 계산해 저장한다."""
    cache_key = _scan_cache_key(market)
    cached = get_common(cache_key)
    if cached:
        return cached
    from backend.db.market_cache import get_prices_from_db, get_volume_from_db

    universe = _universe_for(market)
    if not universe:
        # 유니버스가 비어 있는 것과 시세가 아직 없는 것은 원인이 다르다.
        # 뭉뚱그리면 무엇을 기다려야 하는지 알 수 없다.
        raise HTTPException(
            status_code=503,
            detail="종목 목록을 준비하는 중입니다. 잠시 후 다시 시도하세요.",
        )
    # fill=False — 수집기(`scheduler._update_signal_scan`)와 같은 입력. 같은 캐시 키에 쓴다.
    close_df = get_prices_from_db(universe, "1y", fill=False)
    if close_df is None or close_df.empty:
        raise HTTPException(
            status_code=503,
            detail="가격 데이터가 아직 준비되지 않았습니다. 잠시 후 다시 시도하세요.",
        )
    volume_df = get_volume_from_db(universe, "1y")
    valid = [c for c in universe if c in close_df.columns]
    cached = sma_macd_rsi_scan(close_df[valid], volume_df, top_n=10, score_all=True)
    save_common(cache_key, cached, ttl_seconds=21600)
    return cached


@router.get("/signal-scan")
def signal_scan(top_n: int = Query(default=10, ge=1, le=30),
                market: str = Depends(market_param)):
    """
    모멘텀 지표 스캔 (미국 S&P500 · 한국 KOSPI200·KOSDAQ150) — SMA 1차 필터 → 통과 종목만
    MACD/RSI 스코어링 → 상승(long)·하락(short) 쪽 **점수 상위 최대 N개(섹터 무관)**. 조건을
    충족한 종목이 N개보다 적으면 그만큼만, 없으면 빈 목록이다 (채우지 않는다). 응답의
    `universe_label` 이 스캔 대상 이름이다.

    잠시 섹터별 상위 5개로 바꿨다가 되돌렸다(사용자 요청). 섹터 조회 의존도
    함께 없앴다.

    **개인 데이터를 읽지 않는다.** 같은 시장·같은 날이면 누가 부르든 같은 응답이다.

    스케줄러가 일별 가격·거래량 수집 직후 계산해 common_cache 에 저장한다.
    캐시 미스일 때만 DB(market_prices)의 종가·거래량으로 즉석 계산한다 — yfinance 호출 없음.
    """
    cached = _load_or_compute_scan(market)

    long_picks  = (cached.get("long_picks")  or [])[:top_n]
    short_picks = (cached.get("short_picks") or [])[:top_n]

    # 한국 종목은 코드만 보여 주면 무슨 회사인지 알 수 없다. 미국은 티커가
    # 곧 이름 역할을 하지만 '044490.KQ' 는 아무것도 알려 주지 않는다.
    if market == "KR":
        from backend.services.korea_universe import name_map
        names = name_map()
        # ETF·ETN·리츠·인프라펀드는 목록에 올리지 않는다 (ISSUES Q-13 — 매수 목록에 'TIGER
        # CD금리투자KIS(합성)'·'KODEX 머니마켓액티브'(RSI 100)가 떴다). 유니버스가 이미
        # 거르지만, 그 전에 계산해 둔 스캔 캐시가 다음 수집 주기까지 남는다.
        # 판정 표는 한 번만 읽는다 (`_drop_funds`) — 종목마다 `is_fund` 를 부르면 표를 20번 읽었고,
        # 표 한 칸이 캐시에 없으면 그때마다 DB 를 다녀와 한국 목록이 6초 걸렸다 (2026-12-04 로컬 실측).
        keep = set(_drop_funds([p.get("ticker") or "" for p in long_picks + short_picks]))
        long_picks  = [{**p, "name": names.get(p.get("ticker"), "")} for p in long_picks
                       if (p.get("ticker") or "") in keep]
        short_picks = [{**p, "name": names.get(p.get("ticker"), "")} for p in short_picks
                       if (p.get("ticker") or "") in keep]

    # `scores` 는 응답에 싣지 않는다 — 유니버스 전 종목이라 수백 KB 다. 상세 점수는
    # /signal-score 가 종목 하나씩 꺼내 준다.
    body = {k: v for k, v in cached.items() if k != "scores"}
    # 스캔의 기준일이 그 시장의 마지막 확정 세션보다 뒤처졌는가 (ISSUES R-5). 시장의 세션은
    # 그 시장 기준 지수의 캘린더로 잰다 — 유니버스 전 종목이 같은 거래소다.
    from backend.services.market_data import data_freshness
    from backend.services.markets import benchmark_for
    return {**body, "long_picks": long_picks, "short_picks": short_picks,
            "universe_label": _UNIVERSE_LABEL.get(market),
            **data_freshness(benchmark_for(market), cached.get("as_of"))}


@router.get("/signal-score")
def signal_score(ticker: str = Query(..., description="점수를 조회할 티커. 예: AAPL"),
                 market: str = Depends(market_param),
                 _quota: Optional[dict] = Depends(anon_quote_limit)):      # D-3
    """
    단일 종목의 상승·하락 지표 점수. 응답의 `as_of` 가 점수의 기준일, `basis` 가 출처다.

    · basis="scan"      — 스캔 유니버스 종목. 스캔이 **같은 프레임에서** 미리 계산해 둔
                          값을 그대로 돌려준다. 그래서 목록에 오른 종목은 목록 점수와
                          상세 점수가 정확히 같다.
    · basis="on_demand" — 유니버스 밖(검색한 임의 종목). 같은 공식으로 즉석 계산하되,
                          **종가가 확정된 마지막 세션까지만**, 가격·거래량을 **같은
                          마지막 날짜로 맞춰** 쓴다.
    · basis="scan_unavailable" — 스캔을 만들 수 없는 상태(유니버스·시세 준비 중)라
                          즉석 계산했다. 이 종목이 스캔 대상인지 아닌지는 모른다.

    예전에는 모든 종목을 즉석 계산했고, 가격은 `get_close_df`(장중 실시간 봉 포함,
    오늘까지)·거래량은 DB(스캔 기준일까지)였다. 목록과 상세가 다른 날짜의 데이터로
    점수를 냈다 — 실측 HPE 목록 80 / 상세 50, FICO 79 / 39 (sma_macd_rsi_scan docstring).
    """
    from backend.db.market_cache import get_volume_from_db
    from backend.services.market_data import data_freshness
    from backend.services.trading_signals import score_ticker_both_sides

    sym = ticker.upper().strip()
    if not sym:
        raise HTTPException(status_code=400, detail="티커를 입력하세요")

    # ── 1) 스캔 유니버스 종목: 스캔이 계산해 둔 값 ──────────────────────
    try:
        scan = _load_or_compute_scan(market)
    except HTTPException:
        # 스캔을 못 만드는 상황(유니버스·시세 준비 중)이어도 단일 종목 조회는
        # 아래 즉석 계산으로 할 수 있다. 503 을 그대로 올리지 않는다.
        scan = None
    scored = ((scan or {}).get("scores") or {}).get(sym)
    if scored:
        # 기준일과 뒤처짐 (ISSUES R-5) — 그 종목 시장의 마지막 확정 세션과 비교한다. 기준일은
        # 스캔 전체의 날짜가 아니라 **이 종목의 실제 관측치**로 정한다 (`_scan_score_as_of`).
        as_of, verified = _scan_score_as_of(sym, scan.get("as_of"), scored.get("price"))
        st = data_freshness(sym, as_of)
        if not verified and st["behind"] is False:
            st = {**st, "behind": None}      # 확인하지 못한 것을 '최신' 이라고 하지 않는다 (§2.3)
        # `scan_as_of` = 이 점수가 나온 스캔의 날짜 (목록 `/signal-scan` 의 as_of 와 같은 값). 화면은
        # 목록과 상세가 같은 스캔에서 왔는지를 이 값으로 본다 — 종목의 기준일(as_of)은 그 종목의
        # 마지막 관측일이라 스캔 날짜보다 앞설 수 있다 (TradeSignalsPanel `scoreStaleness`).
        return {**scored, **st, "basis": "scan",
                "scan_as_of": str(scan.get("as_of"))[:10] if scan.get("as_of") else None}
    # 스캔이 없어서 즉석 계산하는 것과, 스캔 대상 밖이라 즉석 계산하는 것은 다르다.
    # 앞의 경우를 '스캔 대상 밖' 이라고 말하면 사실이 아니다.
    basis = "on_demand" if scan is not None else "scan_unavailable"
    if is_known_missing(sym):                                 # D-3
        raise HTTPException(status_code=404, detail=f"{sym} 데이터를 찾을 수 없습니다")

    # ── 2) 유니버스 밖: 같은 공식, 같은 날짜의 가격·거래량으로 즉석 계산 ──
    # include_market=False · fill=False — 이 종목이 실제로 거래된 날만 쓴다. 기본값
    # (시장 지수·환율·암호화폐를 같이 받아 ffill)으로 받으면 이 종목이 쉬던 날
    # (다른 시장 개장일·주말 암호화폐 행)에 전날 종가가 복사돼 들어가 SMA·RSI 가
    # 가짜 봉으로 계산된다.
    close_df = get_close_df([sym], period="1y", ttl=300, include_market=False, fill=False)
    if sym not in close_df.columns:
        remember_missing_ticker(sym)
        raise HTTPException(status_code=404, detail=f"{sym} 데이터를 찾을 수 없습니다")

    # 거래량만 뒤처졌으면 지금 받는다. 점수의 기준일은 종가·거래량 중 **이른 날**이다 (아래). 수집기는
    # 유니버스 밖 종목의 거래량을 채우지 않아, 종가는 11-27 인데 거래량이 11-24 에서 멈춘 한국 ETF
    # (069500.KS 등)의 점수가 11-24 '세션 미반영' 에 묶였다 (QA 2026-11-30). 받으면 이 종목의 거래량
    # 사본(아래 15분)과 종가 프레임(갱신이 비웠다)을 다시 읽는다.
    from backend.services.market_data import _cache_forget, refresh_stale_volume
    vol_key = f"signal_score_volume::{sym}"
    if refresh_stale_volume([sym]):
        _cache_forget(vol_key)
        close_df = get_close_df([sym], period="1y", ttl=300, include_market=False, fill=False)
        if sym not in close_df.columns:
            raise HTTPException(status_code=404, detail=f"{sym} 데이터를 찾을 수 없습니다")

    def _volume_series():
        vdf = get_volume_from_db([sym], "1y")
        if vdf is not None and sym in vdf.columns:
            return vdf[sym]
        # S&P500 밖 종목 등 DB에 거래량이 없는 경우 — 이 조회 한정으로만 온디맨드 수집
        # (미국은 price_source → FMP, 한국·FMP 키 없음은 yfinance)
        try:
            if price_source.route(sym)[0] != "yf":
                hist = price_source.ohlcv(sym, date.today() - timedelta(days=366))
            else:
                import yfinance as yf
                from backend.db.market_cache import _yf_sem
                with _yf_sem:
                    hist = yf.Ticker(sym).history(period="1y")
            if hist.empty or "Volume" not in hist.columns:
                return None
            vol = hist["Volume"]
            if getattr(vol.index, "tz", None) is not None:
                vol.index = vol.index.tz_localize(None)
            return vol
        except Exception as e:
            logger.warning(f"[signal-score] {sym} 거래량 온디맨드 조회 실패: {e}")
            return None

    # 확정 전에 받은 거래량(장중·한국 16:00 전 — 동시호가 거래량이 빠진 부분 값)은 확정 시각을
    # 넘겨 쓰지 않는다 (`market_calendar.seconds_until_settle`) — 15분 사본이 16:00 뒤 확정 세션의
    # 거래량으로 읽혔다 (2026-11-30 검토).
    from backend.services.market_calendar import seconds_until_settle
    from backend.services.market_data import _cache_get, _cache_put
    vol_key = f"signal_score_volume::{sym}"
    volume = _cache_get(vol_key, 900)
    if volume is None:
        volume = _volume_series()
        try:
            vol_life = seconds_until_settle(sym)
        except Exception:
            logger.warning("[signal-score] %s 확정 시각 판단 실패 — 거래량 사본은 15분", sym, exc_info=True)
            vol_life = None
        _cache_put(vol_key, volume, max_age=vol_life)
    close = close_df[sym].dropna()
    if getattr(close.index, "tz", None) is not None:
        close.index = close.index.tz_localize(None)

    # 종가가 확정된 마지막 세션까지만 쓴다. 가격 캐시는 장중 실시간 봉을, yfinance
    # 거래량 폴백은 장중 부분 거래량을 오늘 행으로 준다 — 그대로 쓰면 '오늘 종가 기준'
    # 이라고 표시하면서 실제로는 장중 값으로 점수를 낸다. 시장은 요청이 아니라 티커로
    # 정한다 (한국 화면에서 미국 티커를 검색해도 미국 세션 기준이어야 한다).
    # 한국은 15:30 이 아니라 16:00 KST — 그 사이 야후 일봉은 동시호가 전 값이다
    # (`market_calendar.last_settled_kr_session`, `last_session_for` 와 같은 규칙).
    from backend.services.market_calendar import last_completed_session, last_settled_kr_session
    from backend.services.markets import market_of_ticker
    cutoff = pd.Timestamp(last_settled_kr_session() if market_of_ticker(sym) == "KR"
                          else last_completed_session())
    close = close[close.index.normalize() <= cutoff]

    vol = None
    if volume is not None:
        vol = volume.dropna()
        if getattr(vol.index, "tz", None) is not None:
            vol.index = vol.index.tz_localize(None)
        vol = vol[vol.index.normalize() <= cutoff]
        if not len(vol):
            vol = None

    # 가격과 거래량을 **같은 마지막 날짜**로 맞춘다. 한쪽만 늦게 끝나면 MACD·RSI 와
    # 거래량 배율이 서로 다른 날의 값이 된다 — 어느 날의 점수도 아니다. 예전 이 경로가
    # 가격은 오늘(장중), 거래량은 며칠 전이었다.
    if len(close):
        last_day = close.index.max().normalize()
        if vol is not None:
            last_day = min(last_day, vol.index.max().normalize())
            vol = vol[vol.index.normalize() <= last_day]
        close = close[close.index.normalize() <= last_day]
        as_of = last_day.strftime("%Y-%m-%d")
    else:
        as_of = None

    result = score_ticker_both_sides(sym, close, vol)
    if result.get("insufficient_history"):
        raise HTTPException(status_code=400, detail=f"{sym}의 가격 이력이 부족해 점수를 계산할 수 없습니다")
    return {**result, **data_freshness(sym, as_of), "basis": basis}



def _fetch_ohlc(ticker: str) -> "pd.DataFrame | None":
    """차트 캔들용 **미조정** OHLC: 인메모리(1h) → DB common_cache(12h) → 출처(3y) 순으로 조회.

    배당 반영 수정주가가 아니라 실제 체결가다 (ISSUES D-2, 운영자 결정). 이 창은 미국
    종목도 우리 캔들로 그린다(TechLwcChart) — 수정주가로 그리면 과거 봉이 호가 단위가
    아닌 값이 된다 (삼성전자 ₩286,041). 출처는 `market_data.unadjusted_ohlcv` (미국 FMP
    `/full`, 한국 yfinance `auto_adjust=False`). 받는 횟수는 예전과 같다 — 수정주가 대신
    받는다. 캐시 키에 `raw` 를 넣어 예전(수정주가) 캐시를 읽지 않는다.

    DB 캐시가 그 종목 시장의 마지막 확정 세션보다 **뒤처졌으면** 한 번 더 받아 본다 (ISSUES
    R-5). 한국은 마감 뒤 몇 시간 동안 야후 일봉에 그 세션이 없다 — 그 사이 저장된 캐시가
    12시간 남아, 야후가 행을 채운 뒤에도 차트가 반나절 전 세션에서 끝났다 (2026-11-25 01:20
    KST 에 저장된 005930.KS 캐시). 받은 것이 캐시보다 새롭지 않거나 실패하면 캐시를 그대로
    쓴다 — 응답의 `behind` 가 그 사실을 말한다.

    **확정된 세션의 봉만 다룬다** (`market_data.last_session_for` — 한국은 오늘 16:00 KST 뒤에만
    오늘, 미국은 16:00 ET). 야후 일봉은 장중에도 오늘 행을 현재가로 채우고, 한국은 마감 뒤
    20분가량 동시호가 전 값을 준다. 그 행을 12시간 캐시에 넣으면 —
      · 10:00 에 받은 부분 봉이 16:30 부터 '11/25 종가' 로 나갔다 (날짜는 마지막 확정 세션과 같아
        뒤처짐 재수집도 걸리지 않는다)
      · 15:35 의 재수집이 동시호가 전 종가(275,500 — 공식 276,000)를 받아 다음 날 새벽까지 굳혔다
    (2026-11-25 적대적 검토 correctness:0, regression:0, rules-ui:1, §2.3·§2.6). 그래서 받은 것과
    캐시된 것 모두에서 마지막 확정 세션 **뒤의** 행을 뺀 다음에 비교·저장한다. 장중 부분 봉은
    차트에 싣지 않는다 — 이 차트의 표지는 '종가 기준' 이고, 받은 시각의 현재가는 종가가 아니다.

    인메모리 캐시는 1시간이다. 다만 마지막 확정 세션이 빠졌거나, 그 시장의 가격이 지금 움직일 수
    있으면(곧 새 세션이 확정된다 — 한국 16:00) `_OHLC_BEHIND_MEM_AGE` 만 둔다. 15:50 에 넣은
    프레임이 1시간 살면 16:00 에 확정된 세션이 16:50 까지 '미반영' 이었다. 다시 읽는 것은 대개
    DB 캐시라 싸다 — 받는 것은 그 세션이 실제로 빠졌을 때뿐이다 (야후 IP 한도).
    """
    from backend.services.market_calendar import price_can_move
    from backend.services.market_data import _cache_get, _cache_put

    mem_key = f"ohlc:raw::{ticker}"
    hit = _cache_get(mem_key, 3600)
    if hit is not None:
        return hit
    df, behind = _fetch_ohlc_settled(ticker)
    if df is not None:
        try:
            short = behind or price_can_move(ticker)
        except Exception:
            logger.warning("장 시간 판정 실패 (%s) — 캔들 메모리 캐시를 짧게 둔다", ticker, exc_info=True)
            short = True
        _cache_put(mem_key, df, max_age=_OHLC_BEHIND_MEM_AGE if short else None)
    return df


# 마지막 확정 세션이 빠진 캔들 프레임을 메모리에 두는 최대 초 (최신 프레임은 1시간).
_OHLC_BEHIND_MEM_AGE = 600
# 출처에서 다시 받은 캔들을 인스턴스끼리 나누는 시간 (`_fetch_ohlc_settled` 2단계, shared_cache).
# 메모리 캐시와 같게 — 뒤처진 동안 출처는 이 간격으로 한 번만 불린다 (인스턴스 수와 무관).
_OHLC_REFETCH_TTL = 600
# 받지 못했을 때(출처 장애 · 빈 응답) 다시 부르지 않는 시간. 짧게 — 그동안 캐시가 없는 종목은 DB 종가선
# (수정주가)으로 그려진다.
_OHLC_REFETCH_NEG_TTL = 120


def _ohlc_db_key(ticker: str) -> str:
    """캔들 DB 캐시(common_cache, 12시간) 키.

    v2 — 확정된 세션의 봉만 담는다. 예전 키(`ohlc_df:raw:`)의 캐시에는 장중 부분 봉이 그날 날짜로
    들어 있을 수 있다 (10:00 에 저장된 11-25 행). 그 행은 날짜로 가려낼 수 없다 — 16:30 에는
    11-25 가 마지막 확정 세션이라 '그 뒤 행' 이 아니다. 그래서 키를 바꿔 옛 캐시를 읽지 않는다.
    """
    return f"ohlc_df:raw:v2:{ticker}"


def _settled_cutoff(ticker: str) -> "tuple[pd.Timestamp | None, bool]":
    """(마지막 확정 세션, 판정했는가). 확정 세션을 잴 수 없는 티커는 (None, True).

    판정이 **실패**하면 (None, False) — 호출자는 행을 자르지 못하므로 DB 캐시에 넣지 않는다
    (확인하지 못한 장중 봉을 12시간 굳히지 않는다 — 안전장치는 실패 시 닫는다, §2.3).
    """
    from backend.services.market_data import last_session_for
    try:
        d = last_session_for(ticker)
    except Exception:
        logger.warning("마지막 확정 세션 판정 실패 (%s) — 캔들을 DB 캐시에 넣지 않는다", ticker,
                       exc_info=True)
        return None, False
    return (pd.Timestamp(d) if d is not None else None), True


def _fetch_ohlc_settled(ticker: str) -> "tuple[pd.DataFrame | None, bool]":
    """(확정 세션까지의 미조정 OHLC | None, 마지막 확정 세션이 빠졌는가). `_fetch_ohlc` 의 본체."""
    from backend.db.market_cache import get_common, save_common

    cut, cut_ok = _settled_cutoff(ticker)

    def _settled(df: "pd.DataFrame | None") -> "pd.DataFrame | None":
        # 마지막 확정 세션 뒤의 행(장중 부분 봉·동시호가 전 일봉)을 뺀다.
        if df is None or df.empty or cut is None:
            return df
        idx = pd.DatetimeIndex(df.index)
        if idx.tz is not None:
            idx = idx.tz_localize(None)
        keep = idx.normalize() <= cut
        if not keep.all():
            logger.info("OHLC 에서 확정 전 행 %d개를 뺐다 (%s, 마지막 확정 세션 %s, 뺀 날 %s)",
                        int((~keep).sum()), ticker, cut.date(),
                        sorted({d.strftime("%Y-%m-%d") for d in idx[~keep]}))
        out = df[keep]
        return out if not out.empty else None

    def _has_session(df: "pd.DataFrame | None") -> bool:
        # 확정 행만 남겼으므로 '마지막 확정 세션이 프레임에 있다' == '마지막 행이 그 날이다'.
        if cut is None:
            return True
        if df is None or df.empty:
            return False
        last = pd.Timestamp(df.index.max())
        if last.tzinfo is not None:
            last = last.tz_localize(None)
        return last.normalize() >= cut

    # 1. DB 캐시 우선 확인
    db_key = _ohlc_db_key(ticker)
    cached = get_common(db_key)
    cached_df = None
    if cached and isinstance(cached, list) and len(cached) > 0:
        try:
            df = pd.DataFrame(cached)
            df["date"] = pd.to_datetime(df["date"])
            df = df.set_index("date")
            df.index.name = None
            cols = [c for c in ["Open", "High", "Low", "Close"] if c in df.columns]
            if len(cols) == 4:
                # 저장할 때 이미 뺐지만 읽을 때도 뺀다 (방어 — 옛 키의 캐시는 `_ohlc_db_key` 가 읽지 않는다).
                cached_df = _settled(df[cols].apply(pd.to_numeric, errors="coerce").dropna())
        except Exception as e:
            logger.warning(f"OHLC DB 캐시 역직렬화 실패 ({ticker}): {e}")
    if cached_df is not None and not cached_df.empty:
        if _has_session(cached_df):
            return cached_df, False
        logger.info("OHLC 캐시에 마지막 확정 세션(%s)이 없다 (%s, 마지막 %s) — 다시 받아 본다",
                    cut.date() if cut is not None else None, ticker, cached_df.index.max().date())

    # 2. 다운로드 (3y — technical-chart는 최근 3년만 표시). 미조정 — 위 docstring.
    def _download() -> "pd.DataFrame | None":
        from backend.services.market_data import unadjusted_ohlcv
        raw = unadjusted_ohlcv(ticker, date.today() - timedelta(days=3 * 366))
        if raw is None or raw.empty:
            return None
        cols = [c for c in ["Open", "High", "Low", "Close"] if c in raw.columns]
        if len(cols) != 4:
            logger.warning("OHLC 출처 응답에 열이 모자란다 (%s: %s)", ticker, list(raw.columns)[:8])
            return None
        fresh = raw[cols].dropna()
        # 날짜는 tz 없는 자정으로 맞춘다 — 캐시(문자열 날짜에서 읽은 tz 없는 인덱스)와 비교·저장한다.
        # 출처가 tz 붙은 인덱스를 주면 아래 `index.max() <=` 가 TypeError 를 내고, 바깥 except 가
        # 캐시를 돌려줘 새로 받은 세션을 요청마다 버렸다 (2026-11-27 검토 nit).
        fidx = pd.DatetimeIndex(fresh.index)
        if fidx.tz is not None:
            fidx = fidx.tz_localize(None)
        fresh.index = fidx.normalize()
        out = _settled(fresh)
        return out if out is not None and not out.empty else None

    try:
        if cut_ok and cut is not None:
            # 받은 결과를 인스턴스끼리 나눈다 (`shared_cache`, 키 = 티커 · 마지막 확정 세션). 출처에 아직
            # 그 세션이 없으면(한국 마감 뒤 몇 시간) 위 DB 캐시가 계속 '뒤처짐' 이라, 예전에는 인스턴스마다
            # 메모리 캐시(`_OHLC_BEHIND_MEM_AGE`)가 끝날 때마다 출처를 다시 불렀다 (야후 IP 한도 — §3).
            # 이제 `_OHLC_REFETCH_TTL` 동안 어느 인스턴스든 한 번만 받는다. 담기는 것은 `_settled` 를
            # 지난 확정 봉뿐이다 (§2.6 — 장중 부분 봉·동시호가 전 일봉을 넣지 않는다). 확정 세션을
            # 판정하지 못했으면(cut_ok False) 거르지 못한 프레임이라 나누지 않고 이번 응답에만 쓴다.
            # 키 첫 마디는 `ohlc_df` — 만료된 행을 shared_cache 의 정리(OTHER_CACHE_PREFIXES)가 지운다.
            from backend.services import shared_cache
            result = shared_cache.get_or_fetch(
                f"ohlc_df:refetch:v1:{ticker}:{cut.date().isoformat()}", _download,
                ttl=_OHLC_REFETCH_TTL, neg_ttl=_OHLC_REFETCH_NEG_TTL,
                encode=shared_cache.encode_frame, decode=shared_cache.decode_frame,
                label=f"캔들 다시 받기({ticker})")
        else:
            result = _download()
        if result is None or result.empty:
            return cached_df, not _has_session(cached_df)
        if cached_df is not None and not cached_df.empty and result.index.max() <= cached_df.index.max():
            # 새로 받은 것도 그 세션이 없다 — 캐시를 덮지 않는다
            return cached_df, not _has_session(cached_df)

        # 3. DB에 저장 (12h TTL — 서버 재시작해도 재다운로드 불필요). 확정 세션을 판정하지
        #    못했으면 넣지 않는다 (`_settled_cutoff`) — 이번 응답에만 쓴다.
        if cut_ok:
            try:
                rows = [
                    {"date": str(dt.date() if hasattr(dt, "date") else dt),
                     "Open": round(float(r["Open"]), 4), "High": round(float(r["High"]), 4),
                     "Low":  round(float(r["Low"]),  4), "Close": round(float(r["Close"]), 4)}
                    for dt, r in result.iterrows()
                ]
                save_common(db_key, rows, ttl_seconds=43200)
            except Exception as e:
                logger.warning(f"OHLC DB 저장 실패 ({ticker}): {e}")

        return result, not _has_session(result)
    except Exception as e:
        if cached_df is not None:
            logger.warning(f"OHLC 다시 받기 실패 ({ticker}) — 캐시된 캔들로 그린다: {e}")
            return cached_df, not _has_session(cached_df)
        logger.warning(f"OHLC 다운로드 실패 ({ticker}) — 종가 캐시로 그린다: {e}")
        return None, True


@router.get("/technical-chart")
def technical_chart(
    ticker: str   = Query(...,            description="티커. 예: AAPL"),
    period: str   = Query(default="3y",   description="조회 기간"),
    bb_period: int   = Query(default=20,  ge=5,  le=100, description="볼린저밴드 기간"),
    bb_std:    float = Query(default=2.0, ge=0.5, le=5.0, description="볼린저밴드 표준편차 배수"),
    resistance_lookback: int = Query(default=55, ge=10, le=200, description="저항선 롤링 기간"),
    _quota: Optional[dict] = Depends(anon_quote_limit),      # 비로그인 IP 한도 (D-3)
):
    """가격(OHLC) + 볼린저밴드 + 저항선 + 키포인트. 매매신호/평균회귀 패널 공용.

    응답의 `ohlc_adjusted` 가 가격(price·open/high/low)의 성격이다 (D-2):
    False = 실제 체결가(배당 미반영, 분할만 반영) — 밴드·이평선·저항선도 같은 가격으로
    잰다(캔들 위에 겹쳐 그리므로). True = 캔들을 못 받아 DB 의 수정 종가로만 그렸다
    (그때 open/high/low 는 null).
    """
    ticker = ticker.upper()
    cache_key = f"technical_chart:raw::{ticker}::{bb_period}::{bb_std}::{resistance_lookback}"
    if is_known_missing(ticker):                              # D-3
        raise HTTPException(status_code=400, detail=f"{ticker} 데이터 없음")

    def _compute():
        ohlc = _fetch_ohlc(ticker)

        if ohlc is not None and "Close" in ohlc.columns:
            close_raw = ohlc["Close"].dropna()
            if hasattr(close_raw, "squeeze"):
                close_raw = close_raw.squeeze()
            adjusted = False
        else:
            close_df = get_close_df([ticker], period="3y", ttl=300, include_market=False)   # Q-2
            if ticker not in close_df.columns:
                return None
            close_raw = close_df[ticker].dropna()
            adjusted = True       # DB 종가는 배당 반영 수정주가다

        # _fetch_ohlc가 이미 3y 다운로드이므로 별도 트림 불필요하나 안전하게 유지
        cutoff = close_raw.index.max() - pd.Timedelta(days=365 * 3)
        price  = close_raw[close_raw.index >= cutoff]
        if price.empty:
            return None

        ohlc_trimmed = ohlc[ohlc.index >= cutoff] if ohlc is not None else None

        return {**technical_chart_detail(
            price,
            window=bb_period,
            n_std=bb_std,
            resistance_lookback=resistance_lookback,
            ohlc_df=ohlc_trimmed,
        ), "ohlc_adjusted": adjusted}

    result = _cached(cache_key, 600, _compute)
    if result is None:
        remember_missing_ticker(ticker)
        raise HTTPException(status_code=400, detail=f"{ticker} 데이터 없음")

    # 기준일(차트 마지막 날)과 뒤처짐 — 응답마다 '지금' 의 마지막 확정 세션과 비교한다 (R-5).
    from backend.services.market_data import data_freshness
    series = result.get("series") or []
    return {"ticker": ticker, **result,
            **data_freshness(ticker, series[-1]["date"] if series else None)}


# `/pairs-auto` 단건 섹터 캐시(`sector_info::`)에 '모름'(Unknown · ETF) 을 두는 시간.
_UNKNOWN_SECTOR_TTL = 6 * 3600


@router.get("/pairs-auto")
def pairs_auto(
    ticker:        str   = Query(..., description="기준 티커. 예: KO"),
    threshold_pct: float = Query(default=5.0, ge=0.1, le=100.0),
    top_n:         int   = Query(default=5, ge=1, le=20),
    market:        str   = Depends(market_param),
    _quota:        Optional[dict] = Depends(anon_quote_limit),     # 비로그인 IP 한도 (D-3)
):
    """기준 종목과 가장 유사한 페어를 **같은 시장 안에서** 자동 탐색.

    후보를 항상 S&P500 에서 뽑고 있었다. 그래서 삼성바이오로직스의 페어로
    AMAT·CME 같은 미국 종목이 나왔다 — 통화도 거래시간도 다른 종목과의 상관은
    허수이고, 그걸 근거로 스프레드 매매를 하면 그대로 손실이다.

    기본 파라미터(threshold=5%, top_n=5)는 사전 계산 캐시를 우선 반환해 응답이 빠름.
    """
    raw = ticker
    ticker = _resolve_typed(ticker, market)
    # 티커로 읽을 수 없는 입력('KODEX 200' · 풀리지 않은 '069500')은 '찾지 못했다' — 시장 탓이 아니다.
    _require_ticker_shape(raw, ticker, market)

    # 기준 종목이 이 시장 것인지 먼저 본다. 한국 화면에서 AAPL 을 조회하면
    # 후보는 한국 종목이라 의미 없는 결과가 나온다.
    from backend.services.markets import belongs_to
    if not belongs_to(ticker, market):
        # 조사는 받침으로 고른다 (ISSUES Q-12). '는' 을 고정하면 'AAPL 는'·'삼성 는' 이 된다.
        # 라틴 문자로 끝나는 티커는 읽는 법이 하나가 아니라 '은(는)' 으로 쓴다 (korean_text).
        from backend.services.korean_text import josa
        raise HTTPException(
            status_code=400,
            detail=f"{josa(ticker, '은는')} 현재 선택한 시장의 종목이 아닙니다.",
        )

    if is_known_missing(ticker):                              # D-3
        raise HTTPException(status_code=400, detail=f"{ticker} 데이터 없음")

    # 페어 후보에 ETF·ETN·리츠·인프라펀드를 넣지 않는다 (ISSUES Q-13). 삼성전자의 1위
    # 페어가 `RISE 삼성전자SK하이닉스채권혼합50`(0.958), 이어 KODEX 레버리지·KODEX 200
    # 이었다 — 그 종목을 담은 ETF 라 상관이 높은 것은 당연하고 페어 매매의 근거가 안 된다.
    # 유니버스(`get_scan_universe`)가 이미 거르지만, 그 전에 저장된 사전 계산 결과
    # (25시간)가 남아 있을 수 있어 여기서도 본다.
    # 판정 표는 한 번만 읽는다 (`_drop_funds`) — 종목마다 `is_fund` 를 부르면 그때마다 표를 다시 읽었다
    # (후보 유니버스 350종목 × 표 · 위 signal_scan 과 같은 이유).
    def _has_fund(res: dict) -> bool:
        tickers = [m.get("ticker") for m in (res.get("matches") or [])]
        tickers.append((res.get("best") or {}).get("ticker"))
        tickers = [t for t in tickers if t]
        return len(_drop_funds(tickers)) != len(tickers)

    # 기준일(1위 페어 차트의 마지막 날)과 뒤처짐 — 응답마다 다시 잰다 (ISSUES R-5). 사전 계산
    # 결과(25시간)도 그 시각의 market_prices 로 만든 것이라 막 끝난 세션이 빠져 있을 수 있다.
    from backend.services.market_data import data_freshness

    def _stamp(res: dict, verified: bool = True) -> dict:
        chart = res.get("chart") or []
        st = data_freshness(ticker, chart[-1].get("date") if chart else None)
        if not verified and st["behind"] is False:
            # 차트 끝이 실제 관측치인지 확인하지 못했다 — '최신' 이라고 하지 않는다 (§2.3).
            st = {**st, "behind": None}
        return st

    # 섹터 정보: common_cache → 출처(미국 FMP profile · 그 밖 yfinance) 순 조회 (TTL 7일)
    #
    # 화면(PairsTradingPanel)은 **야후 원문 표기**를 받아 표시할 때 두 시장 모두
    # `lib/sectors.toKoSector` 로 한글로 바꾼다. 그래서 여기서는 원문 그대로 준다.
    # 표기는 GICS 로 접지 않는다 — FMP profile 의 섹터는 야후와 같은 표기다 (2026-11-22 실측:
    # AAPL Technology · AMZN Consumer Cyclical · KO Consumer Defensive · LIN Basic Materials ·
    # JNJ Healthcare). '같은 섹터인가' 는 표기가 아니라 `trading_signals.sector_key`(GICS 로 접은 키)
    # 로 판단한다 — 후보 섹터 표(`pair_sectors`)에는 sector_lookup 의 GICS 표기도 섞여 있어서다.
    def _get_sector(t: str) -> str:
        # 섹터는 공개 정보다. 예전엔 'default' 사용자의 보유 종목에서 먼저 찾았는데,
        # 남의 포트폴리오를 읽을 이유가 없고 공용 캐시로 충분하므로 제거했다.
        cached_s = get_common(f"sector_info::{t}")
        if cached_s:
            return str(cached_s)
        r = price_source.route(t)
        try:
            if r[0] == "fmp" and r[2]:
                prof = fmp.profile(r[1]) or {}
                # ETF 에 FMP 는 운용사의 섹터('Financial Services')를 준다. 야후는 ETF 에
                # 섹터를 주지 않아 'Unknown' 이었다 — 같게 둔다.
                fund = prof.get("isEtf") or prof.get("isFund")
                sector = ("" if fund else (prof.get("sector") or "")) or "Unknown"
            else:
                import yfinance as yf
                from backend.db.market_cache import _yf_sem
                with _yf_sem:
                    info = yf.Ticker(t).fast_info
                sector = getattr(info, "sector", None) or ""
                if not sector:
                    with _yf_sem:
                        full_info = yf.Ticker(t).info
                    sector = full_info.get("sector", "Unknown")
            if sector:
                # 'Unknown' 은 짧게 — 7일 두면 출처가 그 사이 섹터를 채워도(신규 상장 · 일시 누락)
                # 일주일 내내 '섹터 미확인' 으로 남고, 그 종목은 같은 섹터 후보가 될 수 없었다.
                save_common(f"sector_info::{t}", sector,
                            ttl_seconds=7 * 86400 if sector_key(sector) else _UNKNOWN_SECTOR_TTL)
            return sector or "Unknown"
        except Exception:
            # 'Unknown' 은 화면이 섹터 배지를 그리지 않는 값이다. 실패를 캐시하지 않고
            # 로그를 남긴다 — 예전에는 아무 흔적 없이 삼켰다 (§2.3).
            logger.warning("섹터 조회 실패 (%s) — 섹터 배지 없이 응답한다", t, exc_info=True)
            return "Unknown"

    def _with_sectors(res: dict) -> dict:
        """응답의 `base_sector` · 매치별 `sector`/`same_sector`.

        같은 섹터 우선으로 고른 결과(`sector_basis` 가 있다)는 **고를 때 쓴 섹터**를 그대로 싣는다 —
        배지와 '다른 섹터' 표시가 같은 값에서 나와야 서로 어긋나지 않는다. 그 전 모양의 결과면
        배지만 예전처럼 조회하고 `same_sector` 는 그 배지로 잰다."""
        basis = res.get("sector_basis")
        if basis is not None:
            return {"base_sector": basis.get("base") or "Unknown",
                    "matches": [dict(m) for m in (res.get("matches") or [])]}
        base = _get_sector(ticker)
        bk = sector_key(base)
        out = []
        for m in res.get("matches") or []:
            sec = m.get("sector") or _get_sector(m["ticker"])
            out.append({**m, "sector": sec, "same_sector": bk is not None and sector_key(sec) == bk})
        return {"base_sector": base, "matches": out}

    # 기본 파라미터이면 사전 계산 캐시 우선 조회 (scheduler._precompute_pairs 가 저장).
    # 키에 결과 판(`PAIRS_CACHE_VERSION`)이 들어간다 — 섹터와 무관하게 고른 옛 결과를 읽지 않는다.
    if threshold_pct == 5.0 and top_n == 5:
        precomputed = get_common(pairs_precomputed_key(ticker, 5.0, 5))
        if precomputed and precomputed.get("best") and not _has_fund(precomputed):
            # 사전 계산은 유니버스 전체를 ffill 한 프레임으로 만든다 — 차트 끝이 다른 종목의 새
            # 날짜에 끌려가 기준 종목(또는 상대 종목)의 전날 종가 복사본일 수 있다 (위
            # '기준일은 그 종목의 실제 관측치로'). 페어마다 차트의 마지막 점이 두 종목 모두의
            # 실제 관측치인지 본다. 아니면 사전 계산을 쓰지 않고 아래에서 관측치로 다시 잰다.
            verdict = _pairs_tail_observed(ticker, precomputed)
            if verdict is not False:
                body = dict(precomputed)
                if precomputed.get("sector_basis") is not None:
                    body.update(_with_sectors(precomputed))
                return {"ticker": ticker, **body,
                        **_stamp(precomputed, verified=verdict is True)}
            logger.info("페어 사전 계산의 차트 끝이 실제 관측치가 아니다 (%s) — 다시 계산한다", ticker)

    def _compute():
        universe   = _universe_for(market)
        pool_all   = [t for t in _drop_funds(universe) if t != ticker]
        # 같은 섹터 우선 (ISSUES Q-13). 섹터는 공용 캐시만 읽는다 — 유니버스를 요청 안에서 조회하면
        # 60초 안에 끝나지 않는다. 기준 종목은 모르면 그 자리에서 조회한다 (7일 캐시).
        sectors = pair_sectors([ticker] + pool_all, market)
        if not sector_key(sectors.get(ticker)):
            s = _get_sector(ticker)
            if sector_key(s):
                sectors[ticker] = s
        # 후보 200개 상한은 **같은 섹터부터** 채운다. 유니버스 순서(미국은 알파벳)로 자르면 같은
        # 섹터 종목이 상한 밖으로 밀린다 (실측: KO 의 PEP·PG 가 200개 안에 없었다).
        bk = sector_key(sectors.get(ticker))
        same_pool = [t for t in pool_all if bk is not None and sector_key(sectors.get(t)) == bk]
        same_set = set(same_pool)
        candidates = (same_pool + [t for t in pool_all if t not in same_set])[:200]
        # 같은 시장 종목끼리만 — 시장 지수를 섞으면 상대 시장 휴장일이 보합일로 낀다 (Q-2).
        # fill=False — 실제 관측치만. 기본값(ffill)으로 받으면 프레임 끝이 후보 200개 중 누구든
        # 새 날짜가 있는 날까지 늘어나고, 그 날 행이 없는 기준 종목은 전날 종가가 복사돼 차트·
        # 스프레드의 마지막 점이 지어낸 값이 된다 (위 '기준일은 그 종목의 실제 관측치로').
        # `pairs_auto_detail` 은 종목마다 dropna 한 뒤 공통 날짜만 쓰므로 두 종목 모두 거래된
        # 날만 남는다.
        close_df   = get_close_df([ticker] + candidates, period="2y", ttl=300, include_market=False,
                                  fill=False)

        # 기준 종목이 유니버스에 없어서 DB에 없는 경우 직접 취득
        # (미국은 price_source → FMP, 한국·FMP 키 없음은 yfinance)
        if ticker not in close_df.columns:
            try:
                if price_source.route(ticker)[0] != "yf":
                    raw = price_source.ohlcv(ticker, date.today() - timedelta(days=2 * 366))
                else:
                    import yfinance as yf
                    from backend.db.market_cache import _yf_sem
                    with _yf_sem:
                        raw = yf.download(ticker, period="2y", progress=False,
                                          auto_adjust=True, threads=False)
                if not raw.empty:
                    col = raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw.get("Close", raw)
                    if isinstance(col, pd.DataFrame):
                        col = col.squeeze()
                    col = col.rename(ticker)
                    close_df = pd.concat([close_df, col], axis=1)
                else:
                    remember_missing_ticker(ticker)         # 공급원이 빈 응답 — 없는 티커 (D-3)
            except Exception as _e:
                logger.warning(f"pairs-auto 기준 종목 시세 직접 취득 실패 ({ticker}): {_e}")

        def _detail():
            return pairs_auto_detail(ticker, close_df, candidates, threshold_pct=threshold_pct,
                                     top_n=top_n, sectors=sectors)

        res = _detail()
        # 고른 종목 중 섹터를 모르는 것('다른 섹터' 쪽에 들어갔다)은 그 자리에서 조회하고(top_n 개
        # 까지, 7일 캐시), 새로 알게 된 것이 있으면 한 번 다시 고른다 — 실은 같은 섹터일 수 있다.
        # 두 번째에 새로 들어온 모르는 종목은 모르는 채로 둔다 (배지와 표시는 같은 표에서 나온다).
        if sector_key(sectors.get(ticker)):
            learned = False
            for m in res.get("matches") or []:
                t = m.get("ticker")
                if t and not sector_key(sectors.get(t)):
                    s = _get_sector(t)
                    if sector_key(s):
                        sectors[t] = s
                        learned = True
            if learned:
                res = _detail()
        return res, [ticker] + candidates

    # 메모리 캐시(10분)는 프로세스마다라 배포로 비워진다. DB 에 남는 사전 계산 결과는 위에서
    # ETF 가 섞였는지 보고 건너뛴다 (Q-13). 키의 판(PAIRS_CACHE_VERSION)은 사전 계산과 같다.
    #
    # 결과는 **그 결과를 만든 종가 프레임**과 같이 산다. 예전에는 10분 고정이라, 뒤처진 프레임
    # (막 끝난 세션이 아직 DB 에 없음)으로 만든 결과가 백그라운드 갱신이 그 세션을 쓴 뒤에도 10분
    # 동안 나갔다 — 같은 종목의 기술 차트는 11-27 인데 페어는 11-26 (QA 2026-11-30). 그래서
    #   · 이 프로세스의 갱신이 그 프레임의 티커를 쓰면 함께 지운다 (`_remember_close_key` — 프레임 캐시와
    #     같은 무효화 `market_data._note_prices_written`)
    #   · 계산하는 사이 갱신이 썼으면 넣지 않는다 (세대 번호)
    #   · 뒤처진 결과는 프레임처럼 짧게만 둔다 (`_BEHIND_FRAME_MAX_AGE` — 다른 기록자가 쓴 경우)
    from backend.services import market_data as _md
    pairs_key = f"pairs_auto::{market}::{PAIRS_CACHE_VERSION}::{ticker}::{threshold_pct}::{top_n}"
    fresh: dict = {}

    def _compute_tracked():
        gen0 = _md._prices_written_gen
        res, frame_tickers = _compute()
        fresh.update(res=res, tickers=frame_tickers, raced=_md._prices_written_gen != gen0)
        return res

    result = _cached(pairs_key, 600, _compute_tracked)
    if fresh and fresh["res"] is result:                     # 이번 요청이 방금 계산해 넣었다
        if fresh["raced"]:
            logger.info("페어 계산 중에 시세가 갱신됐다 — 결과를 캐시하지 않는다 (%s)", ticker)
            _md._cache_forget(pairs_key)
        else:
            if _stamp(result)["behind"] is True:
                _md._cache_put(pairs_key, result, max_age=_md._BEHIND_FRAME_MAX_AGE)
            _md._remember_close_key(pairs_key, fresh["tickers"])
    if not result.get("best"):
        raise HTTPException(status_code=400, detail=f"{ticker}에 대한 유사 종목을 찾을 수 없습니다.")

    return {
        "ticker":       ticker,
        **{k: v for k, v in result.items() if k != "matches"},
        **_with_sectors(result),
        **_stamp(result),
    }
