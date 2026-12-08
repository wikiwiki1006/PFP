"""
routers/ticker.py
──────────────────
종목 상세 분석 API (차트 데이터, 펀더멘털, 성과, 리스크, 기술적 지표)
"""
from __future__ import annotations

import contextvars
import logging
import math
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import date, datetime, timedelta
from typing import Callable, Optional

import numpy as np
import pandas as pd
import yfinance as yf
from fastapi import Depends, APIRouter, HTTPException, Query

from backend.routers._errors import hidden_http_error
from backend.services import fmp, price_source
from backend.services.anon_quota import anon_quote_limit
from backend.services.auth import optional_user
from backend.services.markets import market_param

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ticker", tags=["ticker"])

# ── 동시 조회 ─────────────────────────────────────────────────────────────────
#
# 종목 상세 하나에 서로 기다릴 필요가 없는 조회가 여럿이다 — 차트 일봉을 받은 뒤의 재무·
# 장기 종가·미조정 1년치, 사용자 보유 맥락. 각각 공용 캐시(DB 왕복 여럿)나 출처를 거쳐
# 1~2초씩 걸리는데 예전에는 한 줄로 차례차례 불러 처음 여는 종목이 7~9초였다 (2026-12-04 실측).
# 같은 호출을 같은 수만큼 하되 동시에 보낸다 — 출처별 속도 조절(fmp 리미터·yfinance 세마포어)은
# 호출 안쪽에 그대로 있다.
#
# 규칙: 이 풀의 작업은 **이 풀의 다른 작업을 기다리지 않는다.** 기다리는 쪽은 언제나 요청
# 스레드다 — 풀이 꽉 찬 채로 서로 기다려 멈추는 일이 없게.
_DETAIL_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="ticker-detail")
# `_DETAIL_POOL` 작업 안에서 한 번 더 나눠 보내는 조회용 (한국 재무의 네이버 밸류에이션). 이 풀의
# 작업은 아무것도 기다리지 않는다 — 그래서 `_DETAIL_POOL` 작업이 이것을 기다려도 서로 막히지 않는다.
_LEAF_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ticker-detail-leaf")


def _submit(fn: Callable, *args, **kwargs) -> Future:
    """`fn(*args, **kwargs)` 를 상세 조회 풀에 올린다 (호출한 쪽의 contextvars 를 그대로 넘긴다)."""
    ctx = contextvars.copy_context()
    return _DETAIL_POOL.submit(ctx.run, fn, *args, **kwargs)


def _submit_leaf(fn: Callable, *args) -> Future:
    ctx = contextvars.copy_context()
    return _LEAF_POOL.submit(ctx.run, fn, *args)


def _drain(*futures: "Future | None") -> None:
    """띄운 조회가 끝날 때까지 기다린다 — 요청이 (일찍 돌아가는 경로에서도) 일을 남기고 떠나지 않게.

    값과 예외는 여기서 읽지 않는다. 쓰는 쪽은 `.result()` 로 이미 읽었고(예외는 거기서 올라갔다),
    쓰지 않고 돌아가는 경로(404·실패 응답)에서는 그 결과가 응답에 들어가지 않는다 — 각 조회 함수가
    자기 실패를 로그로 남긴다.
    """
    pending = [f for f in futures if f is not None]
    if pending:
        wait(pending)


# ── 헬퍼 ─────────────────────────────────────────────────────────────────────

def _safe(v, default=None):
    if v is None:
        return default
    try:
        f = float(v)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return default


def _calc_rsi(closes: pd.Series, period: int = 14) -> Optional[float]:
    """RSI(14) — `trading_signals.latest_wilder_rsi` 그대로 (ISSUES Q-11).

    예전에는 여기만 단순 이동평균 RSI 를 따로 계산했고, 같은 창의 공포 패널은 또
    다른 식이었다. 공포 패널의 RSI 점수(`quant.panic_raw.rsi14`)와 같은 함수·같은
    종가를 쓰므로 두 숫자는 언제나 같다.
    """
    from backend.services.trading_signals import latest_wilder_rsi
    return latest_wilder_rsi(closes, period)


def _calc_bb(closes: pd.Series, period: int = 20, n_std: float = 2.0) -> pd.DataFrame:
    mid = closes.rolling(period).mean()
    std = closes.rolling(period).std()
    return pd.DataFrame({"bb_upper": mid + n_std * std, "bb_mid": mid, "bb_lower": mid - n_std * std})


def _calc_stoch(hist: pd.DataFrame, k_period: int = 14, smooth_k: int = 3, smooth_d: int = 3) -> pd.DataFrame:
    low_min  = hist["Low"].rolling(k_period).min()
    high_max = hist["High"].rolling(k_period).max()
    raw_k = 100 * (hist["Close"] - low_min) / (high_max - low_min + 1e-9)
    k = raw_k.rolling(smooth_k).mean()
    d = k.rolling(smooth_d).mean()
    return pd.DataFrame({"stoch_k": k, "stoch_d": d})


_PERIOD_MAP = {
    "1m": "1mo", "3m": "3mo", "6m": "6mo",
    "1y": "1y", "2y": "2y", "5y": "5y",
}

# price_source(FMP) 경로의 차트 시작일. yfinance 의 period 문자열과 같은 뜻이다
# ("1y" = 오늘로부터 1년 전 그날부터).
_PERIOD_OFFSET = {
    "1m": pd.DateOffset(months=1), "3m": pd.DateOffset(months=3), "6m": pd.DateOffset(months=6),
    "1y": pd.DateOffset(years=1), "2y": pd.DateOffset(years=2), "5y": pd.DateOffset(years=5),
}


# ── 출처 ──────────────────────────────────────────────────────────────────────
#
# 일봉의 출처는 `price_source.route()` 하나가 정한다. 미국 주식·ETF·Starter 가
# 허용하는 지수는 FMP, 한국 종목·FMP 키가 없을 때(테스트·키 없는 로컬)는
# yfinance 다. 이 파일은 그 판정을 다시 구현하지 않는다.

def _via_price_source(sym: str) -> bool:
    """일봉을 price_source(FMP·국채 금리)로 받는가. False 면 yfinance 그대로."""
    return price_source.route(sym)[0] != "yf"


def _fmp_equity_symbol(sym: str) -> Optional[str]:
    """FMP 로 재무(profile·ratios)를 받을 종목이면 FMP 심볼, 아니면 None.

    배당 반영 수정주가로 받는 경로(`adjusted=True`) = 미국 주식·ETF 다. 지수·
    암호화폐·환율·원자재는 FMP 에 회사 프로필이 없으므로 yfinance info 를 쓴다
    (이름 정도만 나오는 자리라 예전과 같게 둔다).
    """
    r = price_source.route(sym)
    return r[1] if r[0] == "fmp" and r[2] else None


def _split_adjusted(raw: "pd.DataFrame | None") -> "tuple[pd.DataFrame, pd.DataFrame, bool]":
    """yfinance `auto_adjust=False` 프레임 → (계산용 수정주가, 차트 캔들용 미조정, False).

    계산용은 yfinance `auto_adjust=True` 와 같은 식이다: OHLC × (Adj Close / Close),
    Close = Adj Close, 거래량은 그대로. `Adj Close` 가 없으면(지수 등 — 조정할 배당이
    없다) 두 프레임이 같다.
    """
    if raw is None or raw.empty:
        return raw, raw, False
    cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in raw.columns]
    candles = raw[cols]
    if "Adj Close" not in raw.columns:
        return candles, candles, False
    ratio = raw["Adj Close"] / raw["Close"]
    adj = candles.copy()
    for c in ("Open", "High", "Low"):
        if c in adj.columns:
            adj[c] = raw[c] * ratio
    adj["Close"] = raw["Adj Close"]
    return adj, candles, False


def _until_settle(sym: str, ttl: float) -> float:
    """캐시 수명을 **오늘 세션이 확정되는 순간**까지로 자른다 (한국 16:00 KST, 미국 마감).

    확정 전에 받은 일봉의 마지막 봉은 부분 봉(한국 15:30~16:00 은 동시호가 전 값)이다. 그 사본이
    5분 더 살면 16:00 직후 다시 만드는 상세 본문이 그 봉을 확정 봉으로 읽고 `provisional_day`
    없이 24시간 저장됐다 (2026-11-30 검토). 판단을 못 하면 자르지 않는다 — 본문 쪽 표지가 남는다.
    """
    try:
        from backend.services.market_calendar import seconds_until_settle
        left = seconds_until_settle(sym)
    except Exception:
        logger.warning("일봉 캐시 수명 판단 실패 (%s) — 자르지 않는다", sym, exc_info=True)
        return ttl
    return max(1.0, min(float(ttl), left)) if left else ttl


def _chart_history(sym: str, period: str,
                   refresh: bool = False) -> "tuple[pd.DataFrame, pd.DataFrame, bool]":
    """차트 기간의 일봉 — (계산용, 차트 캔들용, 캔들이 배당 반영 수정주가인가). 실패는 예외.

    **계산과 캔들의 가격이 다르다** (ISSUES D-2, 운영자 결정 '차트 OHLC 미조정').
    수익률·변동성·VaR·RSI·퀀트·국면·성과는 배당 반영 수정주가로 잰다 — 배당락일의
    하락을 손실로 세지 않으려면 그래야 한다. 차트 캔들은 실제 체결가다 — 수정주가로
    그리면 과거 봉이 호가 단위가 아닌, 체결된 적 없는 값이 된다 (삼성전자 ₩286,041).

      yfinance 경로(한국 등)  `auto_adjust=False` 한 번으로 둘 다 얻는다 (`_split_adjusted`).
      FMP 지수·환율·암호화폐  원래 미조정이다 (조정할 배당이 없다) — 같은 프레임, False.
      FMP 미국 주식·ETF       둘 다 수정주가다 — True. 종목 상세는 미국 보통주를 우리
                             캔들이 아니라 TradingView 위젯으로 그린다(chartProvider.ts).
                             미조정본을 받으려고 FMP 를 한 번 더 부르면 그 호출은 어느
                             화면도 그리지 않는다 (D-3: 키 하나의 분당 한도를 나눠 쓴다).
                             응답의 `ohlc_adjusted` 가 그 사실을 말한다.
    """
    from backend.services import shared_cache
    from backend.services.market_calendar import price_can_move

    def _fetch():
        if not _via_price_source(sym):
            from backend.db.market_cache import _yf_sem
            with _yf_sem:
                raw = yf.Ticker(sym).history(period=_PERIOD_MAP.get(period, "1y"), auto_adjust=False)
            h, c, adj = _split_adjusted(raw)
        else:
            start = (pd.Timestamp(date.today()) - _PERIOD_OFFSET.get(period, pd.DateOffset(years=1))).date()
            h = price_source.ohlcv(sym, start)
            c, adj = h, _fmp_equity_symbol(sym) is not None
        if h is None or h.empty:
            return {"empty": True}       # 없는 종목 — 호출자가 404 와 '없는 티커 기억' 을 한다
        return {"hist": h, "candles": c, "adjusted": bool(adj)}

    def _encode(v):
        if v.get("empty"):
            return v
        return {"hist": shared_cache.encode_frame(v["hist"]),
                "candles": None if v["candles"] is v["hist"] else shared_cache.encode_frame(v["candles"]),
                "adjusted": v["adjusted"]}

    def _decode(d):
        if d.get("empty"):
            return d
        h = shared_cache.decode_frame(d["hist"])
        c = shared_cache.decode_frame(d["candles"]) if d.get("candles") is not None else h
        return {"hist": h, "candles": c, "adjusted": bool(d.get("adjusted"))}

    # 본문이 비었을 때(첫 조회·본문 만료)만 온다. 같은 종목을 처음 여는 사람이 동시에 여럿이면
    # 예전에는 그 수만큼 일봉을 받았다 — 키 단위 단일 수집 + DB 공유로 한 번만 받는다.
    # 오늘 부분 봉이 섞일 수 있어 장중엔 5분, 장외엔 30분만 둔다 (본문은 ticker_analytics 24h).
    key = f"chart_hist:v1:{shared_cache.ticker_market(sym)}:{sym}:{period}"
    got = shared_cache.get_or_fetch(
        # refresh — 확정 뒤 본문을 다시 만들 때. 확정 전에 받은 사본을 읽지 않고 출처로 간다.
        key, _fetch, ttl=0 if refresh else _until_settle(sym, 300 if price_can_move(sym) else 1800),
        neg_ttl=60,
        ttl_of=lambda v: 120 if v.get("empty") else _until_settle(
            sym, 300 if price_can_move(sym) else 1800),
        encode=_encode, decode=_decode, label=f"종목 상세 일봉 {sym} {period}")
    if got is None:
        raise RuntimeError(f"종목 상세 일봉을 받지 못했다 ({sym}, {period})")
    if got.get("empty"):
        empty = pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        return empty, empty, False
    return got["hist"], got["candles"], got["adjusted"]


def _risk_stats(closes: pd.Series, hist: "pd.DataFrame | None") -> dict:
    """수정 종가(배당 반영)로 잰 위험 지표 — 변동성(연율 %)·RSI(14)·VaR 95%·수익률 분포·평균 거래량.

    새로 계산한 본문과 최근 봉 덧씌우기(`_overlay_recent_bars`)가 **같은 함수**를 쓴다.
    덧씌우기가 현재가·등락만 바꾸고 이 값들은 캐시 그대로 두어서, 마지막 봉은 11-24 인데
    RSI·변동성·VaR 는 11-23 기준인 응답이 나갔다.
    """
    returns = closes.pct_change().dropna()
    vol_ann = round(float(returns.std() * math.sqrt(252) * 100), 1) if len(returns) >= 10 else None
    # VaR (Historical Simulation, 95%)
    ret_1y = returns.tail(252)
    var95: Optional[float] = None
    return_dist: list[dict] = []
    if len(ret_1y) >= 30:
        var95 = round(float(np.percentile(ret_1y.values, 5) * 100), 2)
        counts, bins = np.histogram(ret_1y.values * 100, bins=40)
        return_dist = [
            {"x": round(float(b), 3), "count": int(c)}
            for b, c in zip(bins[:-1], counts)
        ]
    return {"volatility": vol_ann, "rsi14": _calc_rsi(closes),
            "avg_volume": _avg_volume(hist) if hist is not None else None,
            "var95": var95, "return_dist": return_dist}


# 퀀트 스코어가 info 에서 읽는 키 (`quant_metrics.compute_quant_score`). 본문에 함께 둬서
# 덧씌우기가 펀더멘털을 다시 받지 않고 같은 점수를 최근 봉으로 다시 잰다.
_QUANT_INFO_KEYS = ("returnOnEquity", "profitMargins", "pegRatio", "forwardPE")


def _avg_volume(hist: pd.DataFrame) -> Optional[int]:
    """최근 20일 평균 거래량. 거래량 열이 없거나 전부 비었으면 None (0 으로 위장하지 않는다)."""
    if "Volume" not in hist.columns:
        return None
    v = hist["Volume"].tail(20).mean()
    return int(v) if pd.notna(v) else None


# ── 엔드포인트 ────────────────────────────────────────────────────────────────


def _opt_ctx_key(sym: str, uid: str, market: str) -> str:
    # 키에 시장을 넣는다 (§2.1) — 아래 _build_optimizer_block 주석.
    return f"opt_ctx_{sym}_{uid}_{market}"


def _optimizer_holdings(uid: str, market: str) -> dict:
    """포트폴리오 맥락에 쓸 보유 (지금 단위). 예외는 그대로 올린다 — 호출자가 '계산 실패' 로 적는다."""
    from backend.db.portfolio_repo import get_holdings, get_trade_log
    from backend.services import splits as _splits
    # 마지막 쓰기 뒤에 분할이 났으면 holdings 캐시가 예전 단위다 — 비중이 틀린다 (`splits.view`).
    return _splits.view(get_holdings(uid, market=market), market,
                        load_trade_log=lambda: get_trade_log(uid, market=market)).holdings


def _start_optimizer_holdings(sym: str, uid: "str | None", market: str) -> "Future | None":
    """보유 조회를 미리 띄운다 (DB 만 — 출처 호출 없음). 맥락을 계산하지 않을 경로면 None.

    비로그인 · 300초 안에 계산해 둔 맥락이 있으면 띄우지 않는다 (`_build_optimizer_block` 과 같은 판정).
    """
    if not uid:
        return None
    from backend.services.market_data import _cache_get as _cg
    if _cg(_opt_ctx_key(sym, uid, market), 300) is not None:
        return None
    return _submit(_optimizer_holdings, uid, market)


def _build_optimizer_block(sym: str, uid: "str | None", closes=None, market: str = "US",
                           holdings: "Future | None" = None) -> dict:
    """포트폴리오 맥락 — 사용자 보유 종목에 의존하므로 공용 캐시에 넣지 않는다.

    네트워크 호출은 get_close_df(대부분 캐시 적중) 뿐이라 매 요청 계산해도 가볍다.
    closes=None 이면(공용 본문이 캐시 적중한 경로) 가격 캐시에서 종가를 얻는다.
    holdings = 미리 띄운 보유 조회(`_start_optimizer_holdings`). 없으면 여기서 읽는다.
    """
    # note_level 은 화면이 note 의 색을 고르는 근거다 — "info" 는 안내(비로그인·
    # 보유 없음), "error" 는 실패. 문구에 '실패' 가 들었는지로 가르면 문구를
    # 다듬는 순간 색이 바뀐다. 값이 없으면(quant_metrics 가 적은 note) 화면은
    # 종전대로 그린다.
    optimizer = {"current_weight": None, "risk_contribution": None,
                 "correlation": None, "correlation_label": None, "beta_exposure": None,
                 "in_portfolio": False, "note": None, "note_level": None}

    # 비로그인은 **실패가 아니라 계산 대상이 아님**이다. 예전에는 uid=None 을
    # 그대로 get_holdings 에 넘겨 require_uid 가 던진 예외를 아래 except 가 받아
    # "포트폴리오 맥락 계산 실패" 로 적었다 — 삼성전자 상세를 비로그인으로 열면
    # 빨간 실패 문구가 떴다. 멀쩡한 동작을 장애로 보고한 것이라 §1.3 의 반대
    # 방향 위장이다. 보유 조회를 시도하지 않고 안내만 적는다.
    if not uid:
        optimizer["note"] = "로그인하면 보유 종목과의 상관·비중을 보여 줍니다"
        optimizer["note_level"] = "info"
        return optimizer

    # 보유 종목이 바뀌지 않는 한 결과가 같으므로 짧게 캐싱한다.
    # (공용 본문이 DB 캐시에 적중해도 여기서 매번 공분산을 다시 계산하면
    #  응답이 수 초대로 남는다 — 실측 2.8s → 0.3s)
    # 키에 시장을 넣는다 (§1.1). 이 블록의 결과는 get_holdings(uid, market=market)
    # 에 의존하는데 키에는 market 이 없었다 — 먼저 조회한 시장의 답이 300초 동안
    # 다른 시장에 그대로 나갔다. 실측으로 000660.KS 가 `?market=US` 에서
    # in_portfolio=True · weight=48.79 를 받았다(미국에 없는 종목이다).
    #
    # MarketSwitch 의 전체 새로고침으로도 안 막힌다. 서버 메모리 캐시라
    # 브라우저를 새로 고쳐도 남는다.
    from backend.services.market_data import _cache_get as _cg, _cache_put as _cp
    _ok = _opt_ctx_key(sym, uid, market)
    _hit = _cg(_ok, 300)
    if _hit is not None:
        return _hit

    try:
        from backend.services.quant_metrics import compute_optimizer_context
        from backend.services.market_data import get_close_df
        holdings = holdings.result() if holdings is not None else _optimizer_holdings(uid, market)
        stock = [t for t in holdings if t != "CASH"]
        if not stock:
            optimizer["note"] = "보유 종목이 없어 포트폴리오 맥락을 계산할 수 없습니다"
            optimizer["note_level"] = "info"
            _cp(_ok, optimizer)
            return optimizer
        # 베타의 비교 지수는 그 시장의 기준 지수다 (§2.1). `^GSPC` 하드코딩이라
        # 한국 종목의 베타가 S&P500 대비로 나갔다 — compute_optimizer_context 는
        # market 을 받아 benchmark_for 로 고르는데 여기서 그 지수를 안 넣었다.
        from backend.services.markets import benchmark_for
        bench = benchmark_for(market)
        close_df = get_close_df(sorted(set(stock) | {sym}) + [bench],
                                period="1y", ttl=1800, include_market=False)
        if closes is None:
            if sym not in close_df.columns:
                optimizer["note"] = "가격 이력이 없어 포트폴리오 맥락을 계산할 수 없습니다"
                optimizer["note_level"] = "info"
                _cp(_ok, optimizer)
                return optimizer
            closes = close_df[sym].dropna()
        res = compute_optimizer_context(sym, holdings, close_df, closes, market=market)
        _cp(_ok, res)
        return res
    except Exception as e:
        # 여기는 진짜 예외만 온다 (비로그인은 위에서 돌아갔다). 실패를 캐시하지
        # 않는다 — 다음 요청이 다시 시도한다.
        logger.warning("포트폴리오 맥락 계산 실패 (ticker=%s, uid=%s, market=%s): %s",
                       sym, uid, market, e, exc_info=True)
        optimizer["note"] = "포트폴리오 맥락을 계산하지 못했습니다 — 잠시 후 다시 열어 주세요"
        optimizer["note_level"] = "error"
        return optimizer


def _build_quant_block(sym: str, uid: str, closes, hist, info: dict) -> dict:
    """퀀트 스코어 · 시장국면 · 패닉 점수 · 포트폴리오 최적화 맥락.

    예전에는 전부 하드코딩된 자리표시자였다. 실제 계산으로 대체하되,
    일부가 실패해도 나머지는 표시되도록 각 블록을 독립적으로 방어한다.
    """
    from backend.services.quant_metrics import compute_quant_score, compute_panic_score
    from backend.services.trading_signals import detect_regime_er

    # ── 시장 국면 (ER, 소급 보정 적용) ────────────────────────────────
    # 실패를 REGIME_SIDEWAYS 로 떨어뜨리지 않는다. '횡보'는 실제 시장 판단이라,
    # 계산이 안 된 것을 그렇게 표시하면 사용자는 근거 있는 결론으로 읽는다.
    # 바로 아래 quant·panic 은 '계산 불가'를 명시하는데 여기만 값을 지어내고
    # 있었다 — 같은 응답 안에서 한쪽은 모른다고 하고 한쪽은 단정한 셈이다.
    regime, regime_er = None, None
    try:
        r = detect_regime_er(closes)
        regime, regime_er = r["current_regime"], r["current_er"]
    except Exception as e:
        logger.warning(f"시장 국면 계산 실패 (ticker={sym}): {e}")

    _KO = {"Bull": "상승 추세", "Bear": "하락 추세", "Sideways": "횡보"}

    quant = {"score": None, "label": "계산 불가", "factors": {},
             "weights_used": {}, "momentum_windows": []}
    try:
        quant = compute_quant_score(closes, info or {}, er=regime_er)
    except Exception as e:
        logger.warning(f"퀀트 스코어 계산 실패 (ticker={sym}): {e}")

    from backend.services.quant_metrics import PANIC_COMPONENT_LABELS, PANIC_COMPONENT_SCALE
    panic = {"score": None, "status": "계산 불가", "components": {}}
    try:
        vol = hist["Volume"] if "Volume" in getattr(hist, "columns", []) else None
        panic = compute_panic_score(closes, vol)
    except Exception as e:
        logger.warning(f"패닉 점수 계산 실패 (ticker={sym}): {e}")

    return {
        "score":        quant.get("score"),
        "score_label":  quant.get("label"),
        "factors":      quant.get("factors", {}),
        # 점수를 **실제로** 만든 가중치와 모멘텀 창. compute_quant_score 가
        # 돌려주고 있었는데 여기서 버리고 있었다.
        #
        # 이게 없으면 화면이 2팩터 점수와 4팩터 점수를 구별할 수 없다. ETF 는
        # 펀더멘털이 없어 quality·value 가 통째로 빠지는데(실측: SPY·JEPQ 가
        # 2/4), 라벨 뒷부분은 '전 팩터 열위'·'다중 팩터 우위' 처럼 **팩터
        # 집합에 대한 주장**이다. 재지 않은 것을 잰 것처럼 말하게 된다.
        "weights_used":     quant.get("weights_used", {}),
        "momentum_windows": quant.get("momentum_windows", []),
        "regime":       _KO.get(regime, regime) if regime else "계산 불가",
        "regime_code":  regime,
        "regime_er":    regime_er,
        "panic_score":  panic.get("score"),
        "panic_status": panic.get("status"),
        # 하위 항목은 **0–100 점수, 높을수록 덜 공포**다 — 원 지표가 아니다 (ISSUES Q-11).
        # 키는 그대로 두고(화면·캐시 호환) 뜻과 이름표·원 지표를 옆에 싣는다.
        #   panic_component_scale  {"min":0,"max":100,"higher_means":"less_fear"}
        #   panic_component_labels {"rsi":"RSI(14) 점수", "drawdown":"낙폭 점수", …}
        #   panic_raw              {"rsi14": 53.4 (= risk.rsi14), "drawdown_pct": -12.3,
        #                           "vs_52w_high_pct": -49.0, "volume_ratio": 1.2 | None,
        #                           "volatility_ratio": 1.05}
        "panic_components": panic.get("components", {}),
        "panic_component_scale":  PANIC_COMPONENT_SCALE,
        "panic_component_labels": PANIC_COMPONENT_LABELS,
        "panic_raw": panic.get("raw") or {},
    }



# ── 성과표 (긴 기간) ──────────────────────────────────────────────────────────
#
# 성과(1W~5Y·YTD·52주 고저)는 **차트 기간과 따로** 약 5년치 종가로 계산한다.
# 예전에는 차트 기간(기본 1y = 약 250행)의 종가로 계산해서 1Y(252거래일 전)·
# 5Y(1260거래일 전)가 언제나 N/A 였고, 1M 기간을 고르면 YTD·52주 저가가 1개월치로
# 계산됐다. 기간 버튼은 차트를 바꾸는 것이지 '1년 수익률' 의 뜻을 바꾸면 안 된다.

_PERF_SPAN_DAYS = 5 * 366 + 20     # 5년 + 여유 (5년 전 그날이 휴장일이어도 직전 거래일이 들어오게)
_PERF_TTL = 6 * 3600               # 과거 종가는 거의 안 바뀐다. 최근 봉은 아래서 덮어쓴다.
_EDGE_SLACK_DAYS = 7               # 5년 창 가장자리 허용폭 (_performance._perf 주석)


def _long_history(sym: str) -> "dict | None":
    """약 5년치 {"closes": 수정 종가 Series, "dividends": 배당 Series | None}. 실패하면 None.

    FMP 경로는 price_source.ohlcv (배당 반영 수정주가 — yfinance auto_adjust 와 같은 뜻).
    yfinance 경로는 같은 응답의 `Dividends` 열(배당락일의 주당 배당, 그 밖의 날 0)을
    함께 둔다 — 한국 배당수익률(최근 12개월 실지급, ISSUES D-1)을 요청 하나 더 없이 낸다.
    FMP 경로는 배당 열이 없다(None) — 미국 배당수익률은 FMP 재무가 따로 준다.
    """
    from backend.services import shared_cache
    from backend.db.market_cache import _yf_sem

    def _fetch():
        start = date.today() - timedelta(days=_PERF_SPAN_DAYS)
        try:
            if _via_price_source(sym):
                h = price_source.ohlcv(sym, start)
            else:
                with _yf_sem:
                    h = yf.Ticker(sym).history(start=start, auto_adjust=True)
            c = h["Close"].dropna() if h is not None and not h.empty else None
        except Exception:
            logger.warning("성과표용 장기 종가 조회 실패 (%s) — 차트 기간 종가로 계산한다", sym, exc_info=True)
            return None
        if c is None or c.empty:
            logger.warning("성과표용 장기 종가가 비어 있다 (%s) — 차트 기간 종가로 계산한다", sym)
            return None
        divs = h["Dividends"] if "Dividends" in h.columns else None
        c.index = pd.to_datetime(c.index.strftime("%Y-%m-%d"))
        return {"closes": c, "dividends": divs}

    def _encode(v):
        divs = v.get("dividends")
        # 배당은 0 이 아닌 날만 남긴다 — ttm_dividend_yield 가 0 인 날을 어차피 버린다.
        # 열이 없었던 것(None = 모름)과 이력에 배당이 없었던 것([])은 구별해 둔다.
        return {"closes": shared_cache.encode_series(v["closes"]),
                "dividends": None if divs is None
                else shared_cache.encode_series(divs[pd.to_numeric(divs, errors="coerce") > 0])}

    def _decode(d):
        closes = shared_cache.decode_series(d.get("closes"))
        if closes is None or closes.empty:
            return None
        return {"closes": closes, "dividends": shared_cache.decode_series(d.get("dividends"))}

    # 5년치 종가는 하루에 한 번 바뀐다 — 사용자·인스턴스를 넘어 DB 로 나눠 쓴다 (6시간).
    # 최근 봉은 _overlay_recent_bars 가 따로 덮는다.
    key = f"ticker_long_hist:v3:{shared_cache.ticker_market(sym)}:{sym}"
    return shared_cache.get_or_fetch(key, _fetch, ttl=_PERF_TTL, neg_ttl=120,
                                     encode=_encode, decode=_decode,
                                     label=f"장기 종가 {sym}")


def _long_closes(sym: str) -> "pd.Series | None":
    """약 5년치 종가 (날짜 인덱스, tz 없음). 실패하면 None — 화면은 N/A 로 남는다."""
    lh = _long_history(sym)
    return lh["closes"] if lh is not None else None


def _kr_dividend_yield(sym: str, price: float) -> Optional[float]:
    """한국 종목 배당수익률(%) — 최근 12개월 실지급 ÷ 현재가 (ISSUES D-1).

    야후 `dividendYield` 를 쓰지 않는다: 마지막 배당을 연 횟수만큼 곱해 연환산하므로
    일회성 특별배당이 마지막이면 그것이 ×4 가 된다 (삼성전자 10.05%, 실제 약 3.2%).
    배당 이력을 못 받으면 None — 야후 값으로 메우지 않는다. 실적/배당 탭
    (`market_data.get_earnings_dividends`)과 같은 함수다.
    """
    from backend.services.market_calendar import now_kst
    from backend.services.market_data import ttm_dividend_yield
    lh = _long_history(sym)
    if lh is None or lh.get("dividends") is None:
        logger.warning("한국 배당수익률 계산 불가 (%s) — 배당 이력을 받지 못했다. N/A 로 나간다", sym)
        return None
    return ttm_dividend_yield(lh["dividends"], price, today=now_kst().date())


def _performance(period_closes: "pd.Series", long: "pd.Series | None") -> dict:
    """성과표. 장기 종가(`_long_closes`)에 차트 기간 종가(최근 봉 포함)를 덮어 계산한다.

    장기 종가가 없으면(None) 차트 기간 종가만으로 계산한다 — 그 기간이 덮지 못하는
    항목은 **전부** None(화면 N/A)이다. YTD·52주도 같다: 1개월치로 낸 'YTD' 와
    '52주 저가' 는 그럴듯한 오답이다 (§1.3b).
    """
    pc = period_closes.astype(float).copy()
    pc.index = pd.to_datetime(pd.Index(pc.index).strftime("%Y-%m-%d"))
    if long is not None:
        # 장기 종가는 6시간 메모다. 차트 마지막 날보다 뒤의 행은 그 시점의 장중가일 수
        # 있으므로 섞지 않는다 — 섞으면 낡은 장중가가 '현재가' 가 되어 같은 응답의
        # risk.current_price 와 어긋난다.
        long = long[long.index <= pc.index[-1]]
    closes = pc.combine_first(long) if long is not None else pc
    closes = closes[~closes.index.duplicated(keep="last")].sort_index().dropna()

    current = float(closes.iloc[-1])
    last = closes.index[-1]

    # **달력 기준**으로 잰다 — N거래일 전이 아니라 'N개월 전 그날(없으면 직전 거래일)'.
    # 거래일로 세면 시장마다 뜻이 달라진다: 한국은 연 거래일이 약 245일이라 252거래일
    # 전이 1년보다 길고, 5년치(1260거래일)를 채우지 못해 5Y 가 비었다.
    #
    # 창의 가장자리: DB 와 FMP 는 최근 5년만 준다 (price_source.RETENTION_YEARS).
    # 5년 전 그날이 휴장일이면 '직전 거래일' 은 창 밖이라, 엄격하게 재면 5Y 가
    # 데이터가 있는데도 None 이 된다. 첫 시세가 목표일 뒤 `_EDGE_SLACK_DAYS` 안에
    # 있으면 그 첫 시세(목표일 **직후** 거래일)를 기준으로 쓴다 — 기간이 최대 며칠
    # 짧아질 뿐 수익률의 뜻은 같다. 그보다 멀면(상장한 지 5년이 안 된 종목 등)
    # 여전히 None 이다. 0 으로 채우지 않는다.
    def _perf(offset: "pd.DateOffset") -> Optional[float]:
        target = last - offset
        first_day = closes.index[0]
        if first_day > target:
            if first_day - target > pd.Timedelta(days=_EDGE_SLACK_DAYS):
                return None      # 그만큼 오래된 시세가 없다 — 지어내지 않는다
            base = float(closes.iloc[0])
        else:
            base = float(closes[closes.index <= target].iloc[-1])
        return round((current / base - 1) * 100, 2)

    # YTD: 올해 첫 거래일 대비 (예전 정의 그대로). 데이터가 연초를 덮지 못하면 None —
    # 첫 거래일이 1월 첫 주 안에 있어야 한다 (신년 연휴를 넘는 여유 7일).
    first = closes.index[0]
    covers_year_start = first < pd.Timestamp(year=last.year, month=1, day=8)
    ytd_c = closes[closes.index.year == last.year]
    ytd = (round((current / float(ytd_c.iloc[0]) - 1) * 100, 2)
           if covers_year_start and len(ytd_c) > 1 else None)
    # 52주 고저도 1년을 덮을 때만 (여유 7일)
    covers_52w = first <= last - pd.DateOffset(years=1) + pd.Timedelta(days=7)
    s52 = closes[closes.index > last - pd.DateOffset(years=1)]
    return {
        "1w": _perf(pd.DateOffset(weeks=1)), "1m": _perf(pd.DateOffset(months=1)),
        "6m": _perf(pd.DateOffset(months=6)),
        "ytd": ytd,
        "1y": _perf(pd.DateOffset(years=1)), "5y": _perf(pd.DateOffset(years=5)),
        "s52w_high": round(float(s52.max()), 2) if covers_52w else None,
        "s52w_low": round(float(s52.min()), 2) if covers_52w else None,
    }


# ── 체결가 기준: 52주 고저 · 하루 등락 ────────────────────────────────────────
#
# 52주 고저와 헤더의 하루 등락은 **거래소에 실제로 찍힌 가격**(배당 미반영, 분할만 반영)이다 —
# 거래소·금융 사이트가 적는 값이고 같은 창의 캔들과 같은 값이다. 수익률·변동성·VaR 는 여전히
# 수정 종가다 (D-2). 예전에는 둘 다 수정 종가로 재서
#   · 52주 고가가 캔들 최고가와 달랐다 — 삼성전자 355,930(수정 종가 최고) vs 캔들 고가 362,500
#   · 배당락일 하루 등락이 배당만큼 더 올랐다 — SK하이닉스 11-27 헤더 +7.45% · 범례 +5.41%
#
# 캔들이 이미 체결가이고 1년을 덮으면(한국·지수 등의 1y 이상) 그 봉을 그대로 쓴다 — 요청 없음.
# 그 밖(1m~6m 기간, 미국 주식·ETF 의 수정주가 캔들)은 지난 1년의 미조정 일봉을 한 번 받아
# (`market_data.unadjusted_ohlcv` — 기술 차트 캔들과 같은 출처) 거래소 날짜 단위로 공용 캐시에
# 둔다. 5년이 아니라 1년이다 — 52주만 잰다.

_RAW_YEAR_TTL = 6 * 3600
_S52W_BASIS_TRADED = "traded_high_low"     # 체결가 일봉의 고가·저가
_S52W_BASIS_CLOSE = "adjusted_close"       # 체결가 봉을 못 받아 수정 종가로 잰 값 (화면이 밝힌다)


def _raw_year_bars(sym: str) -> "pd.DataFrame | None":
    """지난 약 1년의 미조정 일봉 (High·Low·Close, tz 없는 날짜, **오늘 행 제외**). 실패하면 None.

    오늘 행은 장중 부분 봉일 수 있어 6시간 캐시에 넣지 않는다 — 오늘 봉은 호출자의 최근 봉이 붙인다.
    키에 거래소 날짜를 넣어 하루가 바뀌면 다시 받는다 (어제 봉이 확정돼 들어오게).
    """
    from backend.services import shared_cache
    from backend.services.market_data import unadjusted_ohlcv

    today = _exchange_today(sym)

    def _fetch():
        start = date.fromisoformat(today) - timedelta(days=366 + 2 * _EDGE_SLACK_DAYS)
        try:
            df = unadjusted_ohlcv(sym, start)
        except Exception:
            logger.warning("52주 고저용 미조정 일봉 조회 실패 (%s) — 수정 종가로 잰다", sym, exc_info=True)
            return None
        if df is None or df.empty or not {"High", "Low", "Close"} <= set(df.columns):
            logger.warning("52주 고저용 미조정 일봉이 비었거나 고가·저가가 없다 (%s) — 수정 종가로 잰다", sym)
            return None
        df = df[["High", "Low", "Close"]].apply(pd.to_numeric, errors="coerce").dropna()
        idx = pd.DatetimeIndex(df.index)
        if idx.tz is not None:
            idx = idx.tz_localize(None)
        df.index = idx.normalize()
        df = df[(df.index < pd.Timestamp(today)) & (df[["High", "Low", "Close"]] > 0).all(axis=1)]
        df = df[~df.index.duplicated(keep="last")].sort_index()
        return df if not df.empty else None

    key = f"ticker_raw_year:v1:{shared_cache.ticker_market(sym)}:{sym}:{today}"
    return shared_cache.get_or_fetch(key, _fetch, ttl=_RAW_YEAR_TTL, neg_ttl=120,
                                     encode=shared_cache.encode_frame,
                                     decode=shared_cache.decode_frame,
                                     label=f"52주 미조정 일봉 {sym}")


# 분할 반영 어긋남 판정 (`_split_mismatch`). 수정주가 ÷ 미조정 종가는 배당만 담는다 — 1 이하이고,
# 배당락일에 그 배당률만큼만 한 번에 바뀐다. 분할(가장 작은 흔한 비율 5:4 = 1.25)은 그보다 크게 뛴다.
_SPLIT_JUMP = 1.2          # 이웃한 두 날의 비율이 이보다 크게 갈리면 분할이 한쪽에만 반영됐다
_SPLIT_LEVEL_TOL = 0.01    # 수정주가가 미조정보다 이만큼 넘게 높으면 (역분할이 한쪽에만)
_RAW_MATCH_TOL = 0.02      # 체결가 캔들과 미조정 1년치는 같은 날 같은 값이어야 한다

_warn_last: dict[str, tuple[float, int]] = {}   # key → (마지막으로 남긴 시각, 그 뒤 덮은 수)
_WARN_EVERY_SEC = 3600


def _warn_throttled(key: str, msg: str, *args) -> None:
    """같은 key 의 경고는 `_WARN_EVERY_SEC` 에 한 번만 — 요청마다 같은 줄이 쌓이지 않게.

    덮어 둔 동안 몇 번 더 났는지는 다음 경고에 붙인다 (§2.3 — 세지 않고 버리지 않는다).
    """
    import time as _t
    now = _t.time()
    last = _warn_last.get(key)
    if last is not None and now - last[0] < _WARN_EVERY_SEC:
        _warn_last[key] = (last[0], last[1] + 1)
        return
    skipped = last[1] if last is not None else 0
    if len(_warn_last) > 2000:
        _warn_last.clear()
    _warn_last[key] = (now, 0)
    if skipped:
        logger.warning(msg + " (지난 %d초 동안 %d번 더)", *args, _WARN_EVERY_SEC, skipped)
    else:
        logger.warning(msg, *args)


def _split_mismatch(frame: "pd.DataFrame", rows: list, ohlc_adjusted: bool) -> bool:
    """미조정 1년치(frame)와 캔들(rows)이 겹치는 날에 **분할 반영이 다른가**.

    1년치는 6시간 공용 캐시이고 캔들은 따로 받는다. 분할 당일 출처가 과거 봉에 분할을 늦게 반영하면
    한쪽만 분할 전 값이다 — 섞으면 하루 등락이 −90%, 52주 고저가 두 기준(1010/100)으로 나간다
    (10:1 분할 재현, 2026-11 검토). 겹치는 날이 없으면 판정할 수 없어 False.
      · 수정주가 캔들: 비율(수정 ÷ 미조정)이 1 을 넘거나, 이웃한 날 사이에서 `_SPLIT_JUMP` 배 넘게 갈리면.
      · 체결가 캔들: 같은 날 값이 `_RAW_MATCH_TOL` 넘게 다르면.
    """
    by_day = {}
    for r in rows:
        c = _safe(r.get("close"))
        if c is not None and c > 0:
            by_day[r["date"]] = c
    ratios = []
    for ix, raw in frame["Close"].items():
        d = ix.strftime("%Y-%m-%d")
        if d in by_day and raw == raw and raw > 0:
            ratios.append(by_day[d] / float(raw))
    if not ratios:
        return False
    if not ohlc_adjusted:
        return any(abs(r - 1.0) > _RAW_MATCH_TOL for r in ratios)
    if any(r > 1.0 + _SPLIT_LEVEL_TOL for r in ratios):
        return True
    # 맨 끝에 1 을 붙인다 — 캔들의 마지막 봉(오늘·최근)은 수정 비율이 1 이고 잇기는 그 봉을 이어 붙인다.
    # 겹치는 날 전부가 분할 전 값이면(비율이 고르게 0.1) 이웃끼리는 안 뛰지만 그 이음매에서 뛴다.
    seq = ratios + [1.0]
    return any(max(a / b, b / a) > _SPLIT_JUMP for a, b in zip(seq, seq[1:]))


def _covers_year(rows: list) -> bool:
    """rows(오름차순 봉)가 마지막 봉부터 1년을 덮는가 (여유 7일 — `_performance` 와 같은 기준)."""
    if not rows:
        return False
    last = pd.Timestamp(rows[-1]["date"])
    return pd.Timestamp(rows[0]["date"]) <= last - pd.DateOffset(years=1) + pd.Timedelta(days=_EDGE_SLACK_DAYS)


def _needs_year_bars(rows: list, ohlc_adjusted: bool, *, need_year: bool = True) -> bool:
    """`_traded_bars(rows, …)` 가 미조정 1년치(`_raw_year_bars`)를 받는가 — 미리 띄울지 정할 때 쓴다."""
    return bool(rows) and not (not ohlc_adjusted and (not need_year or _covers_year(rows)))


def _traded_bars(sym: str, rows: list, ohlc_adjusted: bool, *, need_year: bool = True,
                 year_bars: "Callable[[], pd.DataFrame | None] | None" = None) -> "list[dict] | None":
    """체결가 봉 [{date, high, low, close}] (오름차순, 마지막은 rows 의 마지막 봉). 못 구하면 None.

    rows = 응답의 ohlcv (캔들). 캔들이 체결가(`ohlc_adjusted` False)이고 1년을 덮으면 rows 그대로.
    아니면 `_raw_year_bars` 로 잇는다 —
      · 캔들이 체결가: 그 1년치는 **캔들 첫 봉 앞**만 쓴다. 화면에 그린 봉이 언제나 이긴다 — 하루
        등락은 캔들 그대로라 범례와 같고, 공용 캐시의 1년치가 어긋나도 등락이 흔들리지 않는다.
      · 캔들이 수정주가(미국 주식·ETF): 그 1년치(체결가)가 겹치는 날을 덮고, 그 뒤의 rows(오늘·최근
        봉)를 붙인다. 최근 봉은 수정 비율이 1 이다 — 그 뒤로 배당락이 없다.
    받지 못하면 수정주가 캔들은 None (호출자가 수정 종가로 재고 그 사실을 적는다), 체결가 캔들은
    rows 그대로 (1년을 못 덮어 52주는 못 재도 하루 등락은 잰다).
    need_year=False 면(52주 고저를 다시 재지 않는다 — 하루 등락만) 체결가 캔들은 받지 않고 그대로다.

    두 출처의 분할 반영이 어긋나면(`_split_mismatch`) 잇지 않는다 — 받지 못한 것과 같게 다룬다.
    year_bars = 미리 띄운 `_raw_year_bars(sym)` 의 결과를 주는 함수 (없으면 여기서 부른다).
    """
    if not rows:
        return None
    if not _needs_year_bars(rows, ohlc_adjusted, need_year=need_year):
        return rows
    frame = year_bars() if year_bars is not None else _raw_year_bars(sym)
    if frame is None or frame.empty:
        return None if ohlc_adjusted else rows
    if _split_mismatch(frame, rows, ohlc_adjusted):
        _warn_throttled(f"split:{sym}", "52주·하루 등락용 미조정 일봉이 캔들과 분할 반영이 어긋난다 (%s) — "
                        "잇지 않고 %s", sym, "수정 종가로 잰다" if ohlc_adjusted else "캔들만 쓴다")
        return None if ohlc_adjusted else rows
    base = [{"date": ix.strftime("%Y-%m-%d"), "high": float(r["High"]), "low": float(r["Low"]),
             "close": float(r["Close"])} for ix, r in frame.iterrows()]
    if not ohlc_adjusted:
        return [b for b in base if b["date"] < rows[0]["date"]] + list(rows)
    base = [b for b in base if b["date"] <= rows[-1]["date"]]
    tail_from = base[-1]["date"] if base else ""
    return base + [r for r in rows if r["date"] > tail_from]


def _s52w_traded(bars: "list | None") -> "dict | None":
    """체결가 봉의 52주 최고 고가·최저 저가 {s52w_high, s52w_low}. 1년을 못 덮거나 값이 없으면 None."""
    if not bars or not _covers_year(bars):
        return None
    start = pd.Timestamp(bars[-1]["date"]) - pd.DateOffset(years=1)
    win = [b for b in bars if pd.Timestamp(b["date"]) > start]
    highs = [h for h in (_safe(b.get("high")) for b in win) if h is not None and h > 0]
    lows = [lo for lo in (_safe(b.get("low")) for b in win) if lo is not None and lo > 0]
    if not highs or not lows:
        return None
    return {"s52w_high": round(max(highs), 2), "s52w_low": round(min(lows), 2)}


def _with_traded_s52w(perf: dict, bars: "list | None", sym: str = "") -> dict:
    """성과표의 52주 고저를 체결가 고가·저가로 바꾼 **새** dict. 못 재면 수정 종가 값을 두고 밝힌다.

    `s52w_basis`: 'traded_high_low' | 'adjusted_close'(체결가 봉을 못 받았다 — 화면이 '종가 기준' 이라
    적는다) | None(값이 없다).
    """
    hl = _s52w_traded(bars)
    if hl is not None:
        return {**perf, **hl, "s52w_basis": _S52W_BASIS_TRADED}
    has = perf.get("s52w_high") is not None or perf.get("s52w_low") is not None
    if has:
        # 덧씌우기 경로는 요청마다 여기 온다 — 미조정 봉이 없는 동안 같은 줄이 요청 수만큼 쌓였다.
        # 받기 실패 자체는 `_raw_year_bars` 가 남긴다. 여기서는 종목마다 한 시간에 한 번.
        _warn_throttled(f"s52w:{sym}", "52주 고저를 체결가 봉으로 재지 못했다 (%s) — 수정 종가 값으로 "
                        "나간다 (basis=%s)", sym or "?", _S52W_BASIS_CLOSE)
    return {**perf, "s52w_basis": _S52W_BASIS_CLOSE if has else None}


def _traded_tail(bars: "list | None", fallback: "list[tuple[str, float]]") -> "list[tuple[str, float]]":
    """하루 등락용 마지막 두 체결 종가 [(날짜, 종가)]. 체결가 봉이 없으면 fallback (수정 종가)."""
    if not bars:
        return fallback
    return [(b["date"], float(b["close"])) for b in bars[-2:] if _safe(b.get("close")) is not None]


# ── 최근 일봉 덧씌우기 ────────────────────────────────────────────────────────
#
# 상세 본문은 ticker_analytics 에 24시간 캐시되고 장중에 다시 계산하는 경로가
# 없다. 그래서 차트의 마지막 봉이 '처음 계산한 시점' 에 하루 동안 멈춰 있었다
# — 오늘 봉은 물론, 계산 시점에 아직 없던 어제 봉까지 빠졌다 (2026-10-02
# 00:26 KST 에 계산된 005930.KS 가 09-30 에서 끝났고 market_prices 에는 10-01
# 종가가 있었다).
#
# 본문 전체를 다시 계산하지 않고 **최근 5일 일봉만** 따로 받아 덮어쓴다.
# 야후 일봉은 장중에도 오늘 행의 Close 를 현재가로 채워 준다 (CLAUDE.md §1.5)
# — 분봉 없이 '오늘 봉' 하나를 얻는 가장 싼 방법이다.
# FMP 경로(미국)는 일봉 + quote 다 — quote 가 당일 시가·고저·현재가를 함께 준다.
#
# 이 값은 응답에만 싣고 캐시·market_prices 에는 쓰지 않는다. 장중 부분 봉을
# 저장하면 위조 종가가 남는다 (§1.6 — 저장 가드는 save_prices_to_db 에 있다).

_RECENT_TTL_OPEN   = 60       # 가격이 움직일 수 있는 시간대
_RECENT_TTL_CLOSED = 1800     # 장외 — 어제 봉이 늦게 확정되는 경우만 잡으면 된다


def _session_open_now(sym: str) -> bool:
    """정규장이 지금 열려 있는가 — 마지막 봉이 '장중 부분 봉' 인지 가르는 기준.

    price_can_move 가 아니다. 그건 시간외(한국 18:00 까지)를 포함해 '재조회할
    가치가 있는가' 를 묻는다. 15:30~16:00 의 한국 봉은 장중은 아니지만 아직 확정도
    아니다 — 마지막 봉의 '장중' 표지는 `_bar_is_provisional` 이 정한다.
    """
    from backend.services.market_calendar import (
        uses_kr_session_calendar, uses_us_session_calendar,
        is_kr_market_open, is_us_market_open,
    )
    if uses_kr_session_calendar(sym):
        return is_kr_market_open()
    if uses_us_session_calendar(sym):
        return is_us_market_open()
    return False


def _exchange_today(sym: str) -> str:
    from backend.services.market_calendar import uses_kr_session_calendar, now_kst, now_et
    return (now_kst() if uses_kr_session_calendar(sym) else now_et()).strftime("%Y-%m-%d")


def _bar_is_provisional(sym: str, day: "str | None") -> bool:
    """그 날짜의 봉이 아직 확정되지 않은 부분 봉인가 (`bars_refresh.live`).

    정규장 중이면 그렇다. 한국은 정규장이 15:30 에 닫혀도 16:00 KST(`live_quotes._kr_day_is_settled`)
    까지는 야후 일봉이 동시호가 전 값이다 — 그 사이 같은 날 봉을 확정 봉처럼(표지 없이) 내보내면
    15:45 의 동시호가 전 값이 그날 종가로 읽혔다 (2026-11-27 시세 검토 #3).
    """
    if day is None or day != _exchange_today(sym):
        return False
    if _session_open_now(sym):
        return True
    from backend.services.market_calendar import uses_kr_session_calendar
    if uses_kr_session_calendar(sym):
        from backend.services.live_quotes import _kr_day_is_settled
        return not _kr_day_is_settled(date.fromisoformat(day))
    return False


def _body_settled_since(body: dict, sym: str) -> bool:
    """캐시된 상세 본문이 확정 전 봉으로 만들어졌고 그 날이 **이제는** 확정됐는가.

    본문은 24시간(DB)·15분(메모리) 산다. 장중이나 한국 15:30~16:00 에 만든 본문의 마지막 봉은
    부분 봉(동시호가 전 값)이라, 확정 뒤에도 그대로 쓰면 덧씌우기가 장기 종가를 못 받는 순간
    성과표가 확정 전 종가로 잰 값으로 남는다 (2026-11-27 검토). 장중에는 그대로 쓴다 — 덧씌우기가
    최근 봉을 다시 받는다. 판단을 못 하면 다시 만든다 (옛 값을 확정값처럼 내보내지 않는다).
    """
    day = body.get("provisional_day")
    if not day:
        return False
    try:
        return not _bar_is_provisional(sym, str(day))
    except Exception:
        logger.warning("상세 본문의 확정 여부 판단 실패 (%s, %s) — 다시 만든다", sym, day, exc_info=True)
        return True


def _bar_from_meta(sym: str, t: "yf.Ticker", meta: dict,
                   partial: "dict | None" = None) -> "dict | None":
    """야후 시세 메타데이터로 마지막 세션의 일봉을 만든다. 못 만들면 None.

    한국 종목은 일봉의 마지막 날이 비어 있다 — 2026-10-02 01:12 KST 에
    005930.KS 의 10-01 행이 Open/High/Low/Close 전부 NaN 이고 Volume 만 있었다
    (장 마감 9시간 뒤). 2026-11-25 01:47 KST 에는 11-24 행의 Close 만 NaN 이었다.
    5분봉에는 그날이 있지만 14:55 에서 끝나 종가 단일가(15:20~15:30)가 빠진다 —
    마지막 5분봉 275,500 vs 확정 종가 276,000. 메타데이터(regularMarket*)는 같은 시각에
    확정 종가·고저·거래량·체결시각(15:30:02)을 정확히 줬다.

    **메타 해석은 `live_quotes.session_close_from_meta` 하나다** — 시세 정산(상단 띠·
    현재가·보유 평가)이 같은 규칙으로 같은 종가를 읽는다. 한국 확정 세션이면 읽은
    종가를 시세 정산과 나눠 쓴다 (`remember_official_close` — 요청을 다시 보내지 않게).

    값마다 출처를 차례로 본다 (먼저 찾은 값을 쓴다):
      시가    같은 날 일봉 행(`partial` — Close 만 빈 행) → 5분봉 첫 봉
      고저    같은 날 일봉 행 → 메타 → 시세 정산이 이 프로세스에 들고 있는 그 세션의 공식
              기록(`live_quotes.kr_session_record` — 일봉 행·메타에서 받은 값) → 5분봉 고저
      거래량  같은 날 일봉 행 → 메타 → 공식 기록 → **모름(None)**
    (일봉 거래량이 하루 전체다 — 11-24 삼성전자 일봉 18,443,412 · 메타 17,079,045.)

    2026-11-25 02:30 KST 부터 야후는 11-24 행을 일봉에서 **통째로 뺐고** 메타의 고저·거래량을
    0 으로 줬다. 그때 이 함수가 고저가 없다며 봉을 포기했고, 상세는 11-23 종가를 현재가로,
    11-23 기준 RSI·변동성을 성공(ok:true)처럼 내보냈다 (ISSUES R-1). 같은 시각 5분봉에는
    11-24 가 09:00~14:55 로 있었다 — 시가는 이미 거기서 읽고 있었다.

    5분봉 고저는 **근사**다: 14:55 봉에서 끝나 15:00 이후 체결과 종가 단일가가 빠진다. 공식
    종가로 범위를 넓혀 종가 단일가는 덮지만, 마지막 30분의 신고가·신저가는 놓칠 수 있다.
    더 나은 출처가 없을 때만 쓴다. 위험 지표(RSI·변동성·VaR)는 종가만 쓰므로 영향이 없다.

    시가를 못 구하면 봉을 만들지 않는다. 전일 종가나 현재가로 채우면 그럴듯한 가짜 캔들이
    그려진다 (CLAUDE.md §2.3). 거래량을 모르면 0 이 아니라 None 이다 — 0 은 '거래 없음' 으로
    읽히고 평균 거래량·패닉 점수의 거래량 배율을 끌어내린다 (둘 다 NaN 은 건너뛴다).
    """
    from backend.services.live_quotes import (
        kr_session_record, remember_official_close, session_close_from_meta,
    )

    rec = session_close_from_meta(meta)
    if rec is None:
        logger.warning("시세 메타데이터에 당일 값이 없다 (%s) — 오늘 봉을 붙이지 않는다", sym)
        return None
    remember_official_close(sym, rec)
    day = rec["day"].strftime("%Y-%m-%d")
    price = rec["close"]
    p = partial or {}
    # 시세 정산이 이미 받은 그 세션의 공식 기록 (한국 확정 세션만, 네트워크 없음).
    known = kr_session_record(sym, rec["day"]) or {}

    def _pos(v) -> "float | None":
        f = _safe(v)
        return f if f is not None and f > 0 else None

    def _first(*vs) -> "float | None":
        return next((v for v in (_pos(x) for x in vs) if v is not None), None)

    hi = _first(p.get("high"), rec["high"], known.get("high"))
    lo = _first(p.get("low"), rec["low"], known.get("low"))
    open_ = _pos(p.get("open"))

    if open_ is None or hi is None or lo is None:
        intra = _intraday_range(sym, t, day)
        if intra is not None:
            if open_ is None:
                open_ = intra["open"]
            if hi is None or lo is None:
                logger.info("당일 고저를 5분봉으로 잰다 (%s, %s) — 일봉·메타·공식 기록에 없다", sym, day)
                hi = hi if hi is not None else intra["high"]
                lo = lo if lo is not None else intra["low"]
    if hi is None or lo is None:
        logger.warning("당일 고저를 구하지 못했다 (%s, %s) — 그 세션 봉을 붙이지 않는다", sym, day)
        return None
    if open_ is None:
        logger.warning("당일 시가를 구하지 못했다 (%s, %s) — 그 세션 봉을 붙이지 않는다", sym, day)
        return None

    vol = _first(p.get("volume"), rec["volume"], known.get("volume"))
    return {
        "date": day, "open": round(open_, 4),
        # 시가·종가가 고저 밖에 있으면 고저를 넓힌다 (출처가 여럿이라 어긋날 수 있다).
        "high": round(max(hi, open_, price), 4), "low": round(min(lo, open_, price), 4),
        "close": round(price, 4), "volume": int(vol) if vol is not None else None,
    }


def _intraday_range(sym: str, t: "yf.Ticker", day: str) -> "dict | None":
    """그 날 5분봉의 {open: 첫 봉 시가, high: 최고가, low: 최저가}. 없거나 실패하면 None."""
    try:
        from backend.db.market_cache import _yf_sem
        with _yf_sem:
            intra = t.history(period="1d", interval="5m", auto_adjust=True)
    except Exception:
        logger.warning("당일 5분봉 조회 실패 (%s, %s)", sym, day, exc_info=True)
        return None
    if intra is None or intra.empty:
        return None
    intra = intra[[ix.strftime("%Y-%m-%d") == day for ix in intra.index]]
    opens = intra["Open"].dropna() if "Open" in intra.columns else pd.Series(dtype=float)
    highs = intra["High"].dropna() if "High" in intra.columns else pd.Series(dtype=float)
    lows = intra["Low"].dropna() if "Low" in intra.columns else pd.Series(dtype=float)
    if opens.empty or highs.empty or lows.empty:
        return None
    o, h, lo = float(opens.iloc[0]), float(highs.max()), float(lows.min())
    if min(o, h, lo) <= 0:
        return None
    return {"open": o, "high": h, "low": lo}


def _bars_from_frame(df: "pd.DataFrame | None") -> dict[str, dict]:
    """일봉 프레임 → {날짜: 봉}. OHLC 가 빈 행은 건너뛴다 (한국의 마지막 날 — 메타로 채운다)."""
    bars: dict[str, dict] = {}
    for dt, r in (df.iterrows() if df is not None else []):
        if any(pd.isna(r[c]) for c in ("Open", "High", "Low", "Close")):
            continue
        d = dt.strftime("%Y-%m-%d")
        vol = r["Volume"] if "Volume" in r.index else None
        bars[d] = {"date": d,
                   "open": round(float(r["Open"]), 4), "high": round(float(r["High"]), 4),
                   "low": round(float(r["Low"]), 4), "close": round(float(r["Close"]), 4),
                   "volume": int(vol) if vol is not None and pd.notna(vol) else 0}
    return bars


def _partial_rows(df: "pd.DataFrame | None") -> dict[str, dict]:
    """Close 만 빈 일봉 행 → {날짜: {open, high, low, volume}} (값이 하나라도 있을 때)."""
    out: dict[str, dict] = {}
    for dt, r in (df.iterrows() if df is not None else []):
        if "Close" not in r.index or pd.notna(r["Close"]):
            continue
        row = {k.lower(): (float(r[k]) if k in r.index and pd.notna(r[k]) else None)
               for k in ("Open", "High", "Low", "Volume")}
        if any(v is not None for v in row.values()):
            out[dt.strftime("%Y-%m-%d")] = row
    return out


def _recent_bars_yf(sym: str) -> "dict[str, dict] | None":
    """yfinance 경로 (한국 종목 등). 실패하면 None.

    미조정(`auto_adjust=False`)으로 받는다 — 덮어쓸 본문의 캔들이 실제 체결가다 (D-2).
    """
    from backend.db.market_cache import _yf_sem
    try:
        t = yf.Ticker(sym)
        with _yf_sem:
            df = t.history(period="5d", interval="1d", auto_adjust=False)
        meta = dict(t.history_metadata or {})
    except Exception:
        logger.warning("최근 일봉 조회 실패 (%s) — 캐시된 차트를 그대로 준다", sym, exc_info=True)
        return None

    bars = _bars_from_frame(df)

    # 일봉에 마지막 세션이 없을 때만 메타로 만든다. 날짜 판정도 같은 해석(live_quotes)을 쓴다.
    from backend.services.live_quotes import session_close_from_meta
    rec = session_close_from_meta(meta)
    if rec is None:
        if meta.get("regularMarketTime"):
            logger.warning("시세 메타데이터에 당일 값이 없다 (%s) — 마지막 세션 봉을 붙이지 않는다", sym)
    elif rec["day"].strftime("%Y-%m-%d") not in bars:
        day = rec["day"].strftime("%Y-%m-%d")
        b = _bar_from_meta(sym, t, meta, partial=_partial_rows(df).get(day))
        if b is not None:
            bars[b["date"]] = b
    return bars


# 최근 일봉을 받을 달력 일수. yfinance period="5d"(5거래일) 자리라 주말·연휴를 넘게 잡는다.
_RECENT_SPAN_DAYS = 10
_US_REGULAR_OPEN = (9, 30)


def _bar_from_quote(sym: str, fsym: str) -> "dict | None":
    """FMP quote 로 마지막 정규장 세션의 일봉을 만든다. 못 만들면 None.

    quote 가 open·dayHigh·dayLow·price·volume·timestamp(초) 를 한 번에 준다 —
    yfinance 경로처럼 시가를 찾으려고 5분봉을 따로 받을 필요가 없다.
    시가·고저 중 하나라도 없으면(또는 0 이면) 봉을 만들지 않는다. 전일 종가나
    현재가로 채우면 그럴듯한 가짜 캔들이 그려진다 (§2.3).
    """
    from zoneinfo import ZoneInfo
    from backend.services.market_calendar import now_et
    try:
        q = fmp.quote(fsym)
    except fmp.FMPError as e:
        logger.warning("FMP 시세 조회 실패 (%s) — 오늘 봉을 붙이지 않는다: %s", sym, e)
        return None
    if not q:
        logger.warning("FMP 시세가 비어 있다 (%s) — 오늘 봉을 붙이지 않는다", sym)
        return None
    price, open_, hi, lo = (_safe(q.get(k)) for k in ("price", "open", "dayHigh", "dayLow"))
    ts = q.get("timestamp")
    if None in (price, open_, hi, lo) or not ts or min(price, open_, hi, lo) <= 0:
        logger.warning("FMP 시세에 당일 시가·고저가 없다 (%s) — 오늘 봉을 붙이지 않는다", sym)
        return None
    now = now_et()
    day = datetime.fromtimestamp(int(ts), ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    if day == now.strftime("%Y-%m-%d") and (now.hour, now.minute) < _US_REGULAR_OPEN:
        # 프리마켓 체결 시각이 찍힌 quote 다. 정규장 봉(시가·고저)은 아직 없다.
        return None
    vol = _safe(q.get("volume"))
    return {
        "date": day, "open": round(open_, 4),
        "high": round(max(hi, open_, price), 4), "low": round(min(lo, open_, price), 4),
        "close": round(price, 4), "volume": int(vol) if vol is not None else 0,
    }


def _recent_bars_price_source(sym: str) -> "dict[str, dict] | None":
    """FMP(price_source) 경로. 일봉 + quote 로 만든 마지막 세션 봉. 일봉이 실패하면 None."""
    from backend.services.market_calendar import uses_us_session_calendar
    try:
        df = price_source.ohlcv(sym, date.today() - timedelta(days=_RECENT_SPAN_DAYS))
    except Exception:
        logger.warning("최근 일봉 조회 실패 (%s) — 캐시된 차트를 그대로 준다", sym, exc_info=True)
        return None
    bars = _bars_from_frame(df)

    r = price_source.route(sym)
    # quote 봉은 미국 정규장 세션을 따르는 종목만 (주식·ETF·미국 지수). 암호화폐·
    # 환율의 quote 'open' 은 정규장 시가가 아니라 일봉 날짜 칸과 뜻이 다르다.
    if r[0] == "fmp" and uses_us_session_calendar(sym):
        b = _bar_from_quote(sym, r[1])
        # 일봉에 그날이 없거나(장중·마감 직후 아직 일봉 미반영), 오늘 봉이면 quote 가
        # 더 새 값이다. 지난 날짜의 확정 일봉은 quote 로 덮지 않는다.
        if b is not None and (b["date"] not in bars or b["date"] == _exchange_today(sym)):
            bars[b["date"]] = b
    return bars


def _recent_bars(sym: str) -> "list[dict] | None":
    """최근 며칠의 일봉 [{date, open, high, low, close, volume}]. 실패하면 None.

    빈 목록과 실패를 구별한다 (§1.3) — 실패하면 화면이 '최신 시세를 받지 못함' 을 적는다.
    """
    from backend.services import shared_cache
    from backend.services.market_calendar import price_can_move

    # 모든 사용자에게 같은 값이다 — 인스턴스·사용자를 넘어 공용 캐시(DB)로 나눠 쓴다
    # (services/shared_cache). 예전에는 프로세스 메모리에만 있어 종목 상세를 여는 사람이
    # 늘면 인스턴스마다 60초에 FMP 두 번(일봉+quote)·야후 한두 번을 다시 불렀다.
    # 장중 부분 봉이 들어 있지만 ttl(60초) 뒤에 사라지는 사본이다 — market_prices·상세
    # 본문(24h)에는 여전히 쓰지 않는다 (위 주석).
    ttl = _RECENT_TTL_OPEN if price_can_move(sym) else _RECENT_TTL_CLOSED
    key = f"ticker_recent_bars:v1:{shared_cache.ticker_market(sym)}:{sym}"

    def _fetch():
        bars = _recent_bars_price_source(sym) if _via_price_source(sym) else _recent_bars_yf(sym)
        if bars is None:
            return None
        if not bars:
            # yfinance 는 실패해도 예외 대신 빈 프레임을 주는 일이 잦다. 값으로 남기지 않는다.
            logger.warning("최근 일봉이 비어 있다 (%s) — 캐시된 차트를 그대로 준다", sym)
            return None
        return [bars[d] for d in sorted(bars)]

    # 실패는 30초만 기억한다 — 장중 60초 주기보다 짧게, 그래도 같은 순간의 요청 폭주는 막게.
    return shared_cache.get_or_fetch(key, _fetch, ttl=ttl, neg_ttl=30,
                                     label=f"최근 일봉 {sym}")


def _overlay_recent_bars(body: dict, sym: str) -> dict:
    """캐시된 상세 본문에 최근 일봉을 덮어쓴 **새** dict 를 돌려준다.

    받은 dict 는 메모리 캐시가 들고 있는 객체라 고치면 안 된다 — 다음 요청이
    덧씌운 값을 원본으로 읽는다. 바꾸는 부분(ohlcv·performance·risk)만 새로 만든다.

    덧씌운 뒤 지표(이평선·BB·스토캐스틱)와 수익률을 **같은 공식으로 다시
    계산한다.** 봉만 바꾸면 오늘 봉 위에 어제 기준 이평선이 그려진다.

    응답의 `bars_refresh` 가 결과를 말한다 (`_with_freshness`):
      ok=False     → 최근 일봉을 받지 못했거나, 받았어도 마지막 확정 세션의 봉이 없다
      behind=True  → 확정 세션의 봉이 빠졌다 — 마지막 봉(last_date)이 그 시장의 마지막 확정
                     세션(expected_date)보다 앞서거나, 그 뒤 봉은 있는데 그 세션(또는 마지막 봉
                     바로 앞 세션)만 비었다 (missing_date)
      missing_date → 빠진 확정 세션 (없으면 None)
      live=True    → 마지막 봉이 정규장 진행 중인 부분 봉이다
      stats_as_of  → 위험 지표(RSI·변동성·VaR)를 며칠 종가까지로 쟀는가
      quant_as_of  → 퀀트·국면·패닉 점수가 며칠 종가 기준인가
      perf_as_of   → 성과표(1W~5Y·52주 고저)가 며칠 종가 기준인가
      price_as_of  → 헤더 현재가·등락률이 며칠 종가인가 (뒤처졌어도 공식 종가를 알면 그날)
    """
    rows = list(body.get("ohlcv") or [])
    adjusted = bool(body.get("ohlc_adjusted"))
    # 장기 종가와 미조정 1년치는 최근 봉과 무관하게 정해진다 — 최근 봉을 받는 동안 같이 받는다
    # (`_DETAIL_POOL`). 1년치는 아래 `_traded_bars` 가 받을 경우만: 수정주가 캔들이거나 본문이 1년을
    # 못 덮을 때. 최근 봉을 못 받아 일찍 돌아가면 두 값은 공용 캐시에만 남는다.
    f_long = _submit(_long_closes, sym) if rows else None
    f_year = (_submit(_raw_year_bars, sym)
              if rows and (adjusted or not _covers_year(rows)) else None)
    try:
        return _overlay_apply(body, sym, rows, adjusted, f_long, f_year)
    finally:
        _drain(f_long, f_year)


def _overlay_apply(body: dict, sym: str, rows: list, adjusted: bool,
                   f_long: "Future | None", f_year: "Future | None") -> dict:
    """`_overlay_recent_bars` 의 본체 — 미리 띄운 장기 종가(f_long)·미조정 1년치(f_year)를 쓴다."""
    recent = _recent_bars(sym)
    last = rows[-1]["date"] if rows else None
    if recent is None or not rows:
        return _with_freshness(body, sym, {
            "ok": False, "last_date": last, "live": False,
            "stats_as_of": last, "quant_as_of": last, "perf_as_of": last})

    by_date = {r["date"]: dict(r) for r in rows}
    for b in recent:
        # 캐시 범위보다 앞선 날은 붙이지 않는다 — 기간(1m/3m…)의 앞쪽을 늘리지 않는다.
        if b["date"] < rows[0]["date"]:
            continue
        old = by_date.get(b["date"], {})
        # 캔들(close)은 실제 체결가, 계산은 수정 종가(adj_close)다 (D-2). 최근 봉에는
        # 본문의 그날 조정 비율을 그대로 쓰고, 본문에 없던 날은 1 이다 — 그 뒤로 배당락이
        # 아직 없으니 수정 종가와 체결가가 같다.
        f = _adj_factor(old)
        by_date[b["date"]] = {**old, **b, "adj_close": round(b["close"] * f, 4)}
    merged = [by_date[d] for d in sorted(by_date)]

    hist = pd.DataFrame(merged).set_index(pd.to_datetime([m["date"] for m in merged]))
    hist = hist.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close"})
    closes = hist["Close"].astype(float)          # 캔들 — 이평선·BB·스토캐스틱
    adj = pd.Series([m.get("adj_close") if m.get("adj_close") is not None else m["close"]
                     for m in merged], index=hist.index, dtype=float)   # 수익률·성과
    ind = pd.DataFrame({
        "ma20": closes.rolling(20).mean(), "ma50": closes.rolling(50).mean(),
        "ma200": closes.rolling(200).mean(),
    })
    ind = ind.join(_calc_bb(closes)).join(_calc_stoch(hist))

    def _fv(v) -> Optional[float]:
        return None if (pd.isna(v) or math.isinf(float(v))) else round(float(v), 4)

    out_rows = []
    for i, m in enumerate(merged):
        row = ind.iloc[i]
        out_rows.append({**m, **{k: _fv(row[k]) for k in (
            "ma20", "ma50", "ma200", "bb_upper", "bb_mid", "bb_lower", "stoch_k", "stoch_d")}})

    current = float(closes.iloc[-1])                  # 현재가는 체결가

    body_last = rows[-1]["date"]
    long = f_long.result()
    # 체결가 봉 — 하루 등락·52주 고저 (위 '체결가 기준' 절). 52주 고저는 성과표와 함께만 다시
    # 잰다 (장기 종가가 없으면 아래에서 표를 그대로 둔다) — 그때는 1년치를 받지 않는다.
    traded = _traded_bars(sym, merged, adjusted, need_year=long is not None,
                          year_bars=f_year.result if f_year is not None else None)
    if long is not None:
        perf = _with_traded_s52w({**(body.get("performance") or {}), **_performance(adj, long)}, traded, sym)
        perf_as_of = merged[-1]["date"]
    else:
        # 장기 종가를 못 받았으면 캐시된 성과표를 그대로 둔다. 짧은 기간으로 다시 계산해
        # 덮으면 한 번의 조회 실패가 멀쩡한 1Y·5Y 를 N/A 로, YTD 를 오답으로 바꾼다.
        # 그 표는 본문의 마지막 봉 기준이다 — 화면이 그 날짜를 적는다 (`perf_as_of`).
        perf = body.get("performance") or {}
        perf_as_of = body_last

    # 위험 지표·VaR 도 덧씌운 종가로 다시 잰다 — 새로 계산한 본문과 같은 함수 (_risk_stats).
    vol_frame = pd.DataFrame({"Volume": pd.Series(
        [m.get("volume") for m in merged], index=hist.index, dtype=float)})
    stats = _risk_stats(adj, vol_frame)
    risk = {**(body.get("risk") or {}),
            "volatility": stats["volatility"], "rsi14": stats["rsi14"],
            "avg_volume": stats["avg_volume"],
            "current_price": round(current, 2),
            # 바로 앞 **세션** 대비 (`_day_change`) — 바로 앞 행 대비가 아니다. 야후 일봉에 11-24
            # 가 빠지고 오늘 장중 행만 있으면 바로 앞 행은 11-23 이라, 두 세션 변동(+1.97%)이
            # 하루 등락(공식 11-24 종가 대비 −4.4%)으로 나갔다 (2026-11-25 검토 correctness:1).
            # 체결 종가로 잰다 — 수정 종가는 배당락일에 배당만큼 더 오른 것으로 나간다 (`_day_change`).
            "change_pct": _day_change(
                sym, _traded_tail(traded, [(m["date"], float(v)) for m, v in zip(merged[-2:], adj.iloc[-2:])]),
                raw_last=current)}
    var = {**(body.get("var") or {}), "var95": stats["var95"], "return_dist": stats["return_dist"]}

    last = out_rows[-1]["date"]
    # 퀀트·패닉·국면 — 본문에 퀀트 입력(펀더멘털 네 값)이 있으면 같은 함수로 다시 잰다.
    # 옛 본문(입력이 없음)은 캐시 값을 두고, 그 값이 며칠 기준인지 `quant_as_of` 로 적는다.
    quant = body.get("quant") or {}
    quant_as_of = body_last
    if isinstance(body.get("quant_inputs"), dict):
        quant = {**quant, **_build_quant_block(sym, None, adj, vol_frame, body["quant_inputs"])}
        quant_as_of = last
    info = body.get("info") or {}
    if sym.endswith((".KS", ".KQ")) and last != body_last:
        # 한국 배당수익률 = 최근 12개월 실지급 ÷ 현재가(체결가) — 현재가가 바뀌었다 (D-1).
        info = {**info, "div_yield": _kr_dividend_yield(sym, current)}

    live = _bar_is_provisional(sym, last)
    out = {**body, "ohlcv": out_rows, "performance": perf, "risk": risk, "var": var,
           "quant": quant, "info": info}
    return _with_freshness(out, sym, {
        "ok": True, "last_date": last, "live": live,
        # 위험 지표(RSI·변동성·VaR)·퀀트·패닉·성과표가 며칠 종가까지로 잰 값인가
        "stats_as_of": last, "quant_as_of": quant_as_of, "perf_as_of": perf_as_of})


def _with_freshness(out: dict, sym: str, refresh: dict) -> dict:
    """`bars_refresh` 에 기준일과 뒤처짐을 싣는다. 뒤처졌으면 ok=False, 헤더는 공식 종가로.

    2026-11-25 02:50 KST: 야후 일봉에 11-24 행이 없어 덧씌우기가 그 세션 봉을 못 만들었는데
    `ok:true, last_date:'2026-11-23'` 로 나갔다. 화면은 ok===false 일 때만 '최신 아님' 을
    적으므로, 11-23 종가 ₩177,500 −3.06% 와 11-23 기준 RSI 가 현재 값처럼 보였다 — 같은
    화면의 보유 행·상단 띠는 11-24 공식 종가 ₩189,400 +6.70% 였다 (ISSUES R-1, §2.3).
    '봉을 받았다' 가 아니라 '마지막 확정 세션까지 왔다' 를 성공으로 친다.

    뒤처졌어도 그 세션의 공식 종가를 이 프로세스가 알면(`live_quotes` — 메타·일봉) 헤더
    현재가·등락률은 그 값이다 — 상단 띠·보유 행과 같은 숫자. 등락률은 본문의 마지막 봉이
    바로 앞 세션일 때만 잰다 (그 사이 세션이 더 비면 전일 종가를 모른다 → None). 위험 지표는
    봉이 있는 날까지로 잰 그대로이고 `stats_as_of` 가 그 날을 말한다.

    '마지막 봉의 날짜가 그 세션 이상' 만으로는 모자란다 — 그 세션이 **봉 안에 실제로 있어야**
    한다. 야후 5일 일봉이 11-24 를 빼고 오늘(11-25) 장중 행만 주면 마지막 봉은 11-25 라 날짜
    비교는 통과하는데, 11-24 세션은 없다. 그때 ok:true 로 나가 RSI·변동성·VaR 가 한 세션을
    건너뛴 채 최신처럼 보였다 (2026-11-25 검토 correctness:1). 그래서 마지막 확정 세션과 마지막
    봉 바로 앞 세션이 봉에 있는지 본다. 빠졌으면 behind=true·ok=false·missing_date — 봉을 지어내지
    않는다 (시가를 모른다). 등락률은 `_day_change` 가 이미 바로 앞 세션 기준으로 쟀다.
    """
    from backend.services.market_data import data_freshness
    last = refresh.get("last_date")
    fr = data_freshness(sym, last)
    expected, behind = fr["expected_as_of"], fr["behind"]
    # 캘린더가 막 끝난 세션을 놓쳐도(그 세션 Close 가 NaN 인 동안 다시 만들어지면 빠진다 —
    # `_behind_price_cutoff` 주석) 이 프로세스가 그 세션의 공식 종가를 알면 그날까지 와야 한다.
    official_day = _kr_latest_official_day(sym)
    if official_day is not None and (expected is None or official_day > expected):
        expected = official_day
    missing = None
    if expected is not None and last is not None:
        behind = last < expected
        if behind:
            missing = expected
        else:
            dates = {r.get("date") for r in (out.get("ohlcv") or [])}
            want = {expected}
            prev = _prev_session(sym, last)
            if prev is not None and prev <= expected:
                want.add(prev)
            gone = sorted(d for d in want if d not in dates)
            if gone:
                missing, behind = gone[-1], True
                logger.warning("종목 상세의 봉에 확정 세션 %s 가 없다 (%s: 마지막 봉 %s) — ok=false",
                               gone, sym, last)
    refresh = {**refresh, "behind": behind, "expected_date": expected, "price_as_of": last,
               "missing_date": missing}
    if behind:
        refresh["ok"] = False
    if behind and last is not None and expected is not None and last < expected:
        hdr = _official_header(sym, expected, out.get("ohlcv") or [])
        if hdr is not None:
            out = {**out, "risk": {**(out.get("risk") or {}),
                                   "current_price": hdr["price"], "change_pct": hdr["change_pct"]}}
            refresh["price_as_of"] = expected
        logger.warning("종목 상세가 마지막 확정 세션보다 뒤처졌다 (%s: 마지막 봉 %s, 세션 %s, 헤더 %s)",
                       sym, last, expected, "공식 종가" if hdr is not None else "마지막 봉")
    return {**out, "bars_refresh": refresh}


def _prev_session(sym: str, day: str) -> "str | None":
    """그 날 **바로 앞의 개장일** (YYYY-MM-DD). 확정 세션을 잴 수 없는 티커면 None.

    판정 대상인지는 `market_data.last_session_for` 가 정한다 (확정 세션 판정의 단일 지점) —
    None 이면 캘린더를 묻지 않는다. 그날 09:00 에 물으면 '직전에 끝난 세션' 이다.
    """
    from datetime import time as _time
    from backend.services import market_data as md
    from backend.services.market_calendar import (
        ET, KST, last_completed_kr_session, last_completed_session,
    )
    try:
        if md.last_session_for(sym) is None:
            return None
        d = date.fromisoformat(day)
        cal = md.session_calendar_of(sym)
        if cal == "KR":
            return last_completed_kr_session(datetime.combine(d, _time(9, 0), KST)).isoformat()
        if cal == "US":
            return last_completed_session(datetime.combine(d, _time(9, 0), ET)).isoformat()
    except Exception:
        logger.warning("직전 세션 판정 실패 (%s, %s) — 바로 앞 봉으로 잰다", sym, day, exc_info=True)
    return None


def _official_close(sym: str, day: str) -> Optional[float]:
    """그 세션의 공식 종가를 이 프로세스가 알면 (한국 — `live_quotes.kr_session_record`). 모르면 None."""
    from backend.services.market_calendar import uses_kr_session_calendar
    if not uses_kr_session_calendar(sym):
        return None
    from backend.services.live_quotes import kr_session_record
    try:
        rec = kr_session_record(sym, date.fromisoformat(day))
    except Exception:
        logger.warning("공식 종가 기록 조회 실패 (%s, %s)", sym, day, exc_info=True)
        return None
    return rec["close"] if rec else None


def _day_change(sym: str, tail: "list[tuple[str, float]]", raw_last: "float | None" = None) -> Optional[float]:
    """마지막 값의 등락률(%) — **바로 앞 세션**의 종가 대비. 모르면 None.

    tail = 마지막 두 행 [(날짜, **체결 종가**)] (오름차순) — 거래소·금융 사이트가 적는 등락이고
    차트 범례(LightweightDailyChart)와 같은 값이다. 수정 종가를 넘기면 배당락일에 배당만큼 더 오른
    것으로 나간다 (2026-11-27 SK하이닉스 배당락: 헤더 +7.45% · 범례 +5.41%). 공식 종가 대체 경로도
    체결가÷체결가라 두 경로의 뜻이 같다 (`_traded_bars`). 바로 앞 행이 바로 앞 세션이면(또는
    캘린더가 없는 티커면) 그 행 대비다. 그 세션 봉이 빠졌으면 그 세션의 공식 종가(아는 경우,
    체결가 `raw_last` 대비), 그것도 모르면 None — 두 세션 변동을 하루 등락으로 내보내지 않는다
    (§2.3, `_official_header` 와 같은 규칙). 행이 하나뿐이면 None (0% 가 아니다 — 0 은 보합이다).
    """
    if not tail:
        return None
    last_day, last_v = tail[-1]
    last_v = _safe(last_v)
    if last_v is None:
        return None              # NaN 종가 — NaN 을 응답에 싣지 않는다 (JSON 에 NaN 이 없다)
    prev = _prev_session(sym, last_day)
    if len(tail) >= 2 and (prev is None or tail[-2][0] >= prev):
        p = _safe(tail[-2][1])
        return round((last_v / p - 1) * 100, 2) if p and p > 0 else None
    if prev is None:
        return None
    official = _official_close(sym, prev)
    if official is not None and raw_last:
        return round((raw_last / official - 1) * 100, 2)
    logger.warning("등락률을 잴 수 없다 (%s: 마지막 봉 %s, 바로 앞 세션 %s 의 봉·공식 종가가 없다) — None",
                   sym, last_day, prev)
    return None


def _kr_latest_official_day(sym: str) -> "str | None":
    """한국 종목이면 이 프로세스가 아는 가장 최근 확정 세션(공식 종가가 있는 날). 없으면 None."""
    from backend.services.market_calendar import uses_kr_session_calendar
    if not uses_kr_session_calendar(sym):
        return None
    from backend.services.live_quotes import kr_latest_official_close
    try:
        rec = kr_latest_official_close(sym)
    except Exception:
        logger.warning("한국 공식 종가 기록 조회 실패 (%s)", sym, exc_info=True)
        return None
    return rec[0].isoformat() if rec else None


def _official_header(sym: str, day: str, rows: list) -> "dict | None":
    """그 세션의 공식 종가로 만든 헤더 {price, change_pct}. 공식 종가를 모르면 None."""
    from backend.services.market_calendar import (
        KST, last_completed_kr_session, uses_kr_session_calendar,
    )
    if not uses_kr_session_calendar(sym):
        return None
    from datetime import time as _time
    from backend.services.live_quotes import kr_session_record
    try:
        d = date.fromisoformat(day)
        rec = kr_session_record(sym, d)
        if rec is None:
            return None
        # 그 세션 바로 앞의 개장일 — 그날 09:00 에 물으면 '직전에 끝난 세션' 이다.
        prev_day = last_completed_kr_session(datetime.combine(d, _time(9, 0), KST)).isoformat()
    except Exception:
        logger.warning("공식 종가 헤더 계산 실패 (%s, %s) — 마지막 봉으로 둔다", sym, day, exc_info=True)
        return None
    change = None
    last = rows[-1] if rows else None
    if last is not None and last.get("date") == prev_day and (last.get("close") or 0) > 0:
        change = round((rec["close"] / float(last["close"]) - 1) * 100, 2)
    return {"price": round(rec["close"], 2), "change_pct": change}


def _behind_price_cutoff(sym: str, last_date: str) -> bool:
    """본문의 마지막 봉이 '값이 있을 수 있는 가장 늦은 날' 보다 앞서는가.

    `last_completed_kr_session` 이 아니라 `kr_price_cutoff` 를 쓴다 — KRX 캘린더는 Close 로
    개장일을 세서, 막 끝난 세션의 Close 가 NaN 인 동안 다시 만들어지면 그날이 빠진다
    (2026-11-25 01:47 실측). 그때도 이 판정은 그날을 기다린다. 휴장일 평일이면 한 번
    더 받을 뿐이다 (최근 봉은 30분 캐시). 캘린더가 없는 종목은 덧씌우지 않는다.
    """
    from backend.services.market_calendar import (
        kr_price_cutoff, us_price_cutoff, uses_kr_session_calendar, uses_us_session_calendar,
    )
    try:
        if uses_kr_session_calendar(sym):
            return last_date < kr_price_cutoff().isoformat()
        if uses_us_session_calendar(sym):
            return last_date < us_price_cutoff().isoformat()
    except Exception:
        logger.warning("마지막 봉 뒤처짐 판정 실패 (%s) — 덧씌우지 않는다", sym, exc_info=True)
    return False


def _adj_factor(row: dict) -> float:
    """본문 한 행의 수정 종가 / 체결 종가. 모르면 1."""
    a, c = row.get("adj_close"), row.get("close")
    try:
        a, c = float(a), float(c)
    except (TypeError, ValueError):
        return 1.0
    return a / c if c > 0 and a > 0 and a == a and c == c else 1.0

# ── 펀더멘털 ──────────────────────────────────────────────────────────────────
#
# 응답·퀀트 스코어는 **yfinance `info` 의 키와 단위**를 계약으로 쓴다
# (longName·sector·industry·marketCap·currency·trailingPE·dividendYield(퍼센트)·
# beta·returnOnEquity·profitMargins(분수)·pegRatio·forwardPE). FMP 경로는 경계인
# `_fmp_info()` 에서 그 모양·단위로 바꾼다 — 아래쪽 코드와 화면은 출처를 모른다.
#
# 단위 대조 (2026-11-22 실측, 같은 날 같은 종목을 두 출처에 물었다):
#                       FMP                                  yfinance info
#   배당수익률  AAPL    ratios.dividendYieldTTM 0.00312      dividendYield 0.32  → FMP 는 분수, x100
#               TSM     0.0120                               1.18
#   ROE         AAPL    key-metrics.returnOnEquityTTM 1.276  returnOnEquity 1.42 → 둘 다 분수
#   순이익률    AAPL    ratios.netProfitMarginTTM 0.27604    profitMargins 0.27604 → 둘 다 분수
#   P/E         AAPL    ratios.priceToEarningsRatioTTM 38.02 trailingPE 38.15
#   베타        AAPL    profile.beta 1.089                   beta 1.089
#   시가총액    TSM     profile.marketCap 1.653e12 (USD)     marketCap 1.653e12 (currency USD)
#                       key-metrics.marketCap 5.19e13 ← TWD 다. 쓰지 않는다.
#   ETF(SPY)            ratios·key-metrics 가 빈 응답,       sector None · beta None
#                       profile.sector 'Financial Services' (운용사의 섹터)

_FUND_TTL = 12 * 3600


def _fmp_forward_pe(fsym: str, prof: dict) -> "tuple[Optional[float], bool]":
    """(Forward P/E, 성공 여부). yfinance 와 같은 정의: 현재가 / **다음** 회계연도 EPS 추정.

    실측 AAPL(2026-11-22): 추정치 날짜가 회계연도 말(…-09-26)이고, 미래 첫 항목은
    진행 중인 FY2027, 둘째가 FY2028(10.513). 342.56 / 10.513 = 32.58 ↔ yfinance 32.40.

    미국 본사 보통주만 낸다. ADR·외국 회사는 추정 EPS 가 재무 통화(TSM 은 TWD,
    보통주 기준)라 달러 주가로 나누면 단위가 섞인다.
    """
    if (prof.get("isAdr") or prof.get("isEtf") or prof.get("isFund")
            or (prof.get("country") or "").upper() != "US"):
        return None, True
    px = _safe(prof.get("price"))
    if px is None or px <= 0:
        return None, True
    try:
        rows = fmp.analyst_estimates(fsym, period="annual", limit=10)
    except fmp.FMPError as e:
        logger.warning("FMP 추정치 조회 실패 (%s) — Forward P/E 를 비운다: %s", fsym, e)
        return None, False
    today = date.today().isoformat()
    future = sorted((r for r in rows if str(r.get("date") or "") > today),
                    key=lambda r: str(r.get("date")))
    if len(future) < 2:
        return None, True
    eps = _safe(future[1].get("epsAvg"))
    if eps is None or eps <= 0:
        return None, True
    return round(px / eps, 4), True


def _fmp_info(prof: dict, ratios: dict, km: dict) -> dict:
    """FMP profile·ratios-ttm·key-metrics-ttm → yfinance info 모양 (위 표의 단위)."""
    fund = bool(prof.get("isEtf") or prof.get("isFund"))

    # 배당수익률: 분수 → 퍼센트. ETF 는 ratios 가 비어 있어 profile 의 연간 배당
    # (lastDividend — AAPL 1.07 = ratios.dividendPerShareTTM 1.07, 즉 TTM 합계)을
    # 가격으로 나눈다. FMP 가 0 을 주면 무배당이다(관측값) — 필드가 없을 때만 None.
    dy = _safe(ratios.get("dividendYieldTTM"))
    if dy is not None:
        dy = round(dy * 100, 4)
    else:
        last_div, px = _safe(prof.get("lastDividend")), _safe(prof.get("price"))
        dy = round(last_div / px * 100, 4) if last_div is not None and px and px > 0 else None

    # P/E: yfinance 는 이익이 음수면 trailingPE 를 주지 않는다(화면 N/A). FMP 는 음수
    # P/E 를 그대로 준다 — 같은 뜻이 되도록 0 이하는 None.
    pe = _safe(ratios.get("priceToEarningsRatioTTM"))

    return {
        "longName":       prof.get("companyName") or None,
        # ETF 에 FMP 는 운용사의 섹터('Financial Services' / 'Asset Management')를 준다.
        # 펀드 자신의 섹터가 아니다 — yfinance 처럼 비운다.
        "sector":         None if fund else (prof.get("sector") or None),
        "industry":       None if fund else (prof.get("industry") or None),
        # 시가총액은 profile 값(거래 통화). key-metrics 의 marketCap 은 재무 통화다.
        "marketCap":      _safe(prof.get("marketCap")),
        "currency":       prof.get("currency") or None,
        "trailingPE":     pe if pe is not None and pe > 0 else None,
        "dividendYield":  dy,
        "beta":           _safe(prof.get("beta")),
        "returnOnEquity": _safe(km.get("returnOnEquityTTM")),
        "profitMargins":  _safe(ratios.get("netProfitMarginTTM")),
        # yfinance 의 pegRatio(애널리스트 성장 추정 기준, AAPL 2.82)와 정의가 다르다 —
        # FMP 는 과거 EPS 성장 기준(AAPL 1.86). 같은 숫자를 내는 필드가 없어 단위(배수)가
        # 같은 trailing PEG 를 쓴다. 밸류 팩터 점수가 예전과 달라질 수 있다.
        # 이익이 음수면(P/E 없음) PEG 는 뜻이 없다 — 실측 INTC 0.0041 (음수 P/E ÷ 음수
        # 성장). 그대로 두면 적자 기업이 밸류 만점을 받는다. yfinance 도 이때 비운다.
        "pegRatio":       _safe(ratios.get("priceToEarningsGrowthRatioTTM")) if pe is not None and pe > 0 else None,
        "forwardPE":      None,
    }


def _fmp_fundamentals(sym: str, fsym: str) -> "tuple[dict, bool]":
    """(info, 성공 여부). 메모리 → common_cache(12h) → FMP. 실패한 결과는 캐시하지 않는다.

    키는 FMP 심볼이다 — 미국 종목 심볼이라 시장이 심볼에 들어 있다 (§2.1).
    """
    from backend.db.market_cache import get_common, save_common
    from backend.services.market_data import _cache_get, _cache_put

    key = f"fmp_fundamentals:v1:{fsym}"
    hit = _cache_get(key, _FUND_TTL)
    if hit is None:
        hit = get_common(key)
        if isinstance(hit, dict):
            _cache_put(key, hit)
    if isinstance(hit, dict):
        return hit, True

    try:
        prof = fmp.profile(fsym)
    except fmp.FMPError as e:
        logger.warning("FMP 프로필 조회 실패 (%s) — 섹터·시총·P/E·배당이 N/A 로 나간다: %s", sym, e)
        return {}, False
    if not prof:
        logger.warning("FMP 프로필이 비어 있다 (%s) — 섹터·시총·P/E·배당이 N/A 로 나간다", sym)
        return {}, False

    ok = True
    parts: dict = {}
    for name, fn in (("ratios-ttm", fmp.ratios_ttm), ("key-metrics-ttm", fmp.key_metrics_ttm)):
        try:
            parts[name] = fn(fsym) or {}       # ETF 는 빈 응답 — 실패가 아니다
        except fmp.FMPError as e:
            ok = False
            parts[name] = {}
            logger.warning("FMP %s 조회 실패 (%s) — 해당 항목이 N/A 로 나간다: %s", name, sym, e)

    info = _fmp_info(prof, parts["ratios-ttm"], parts["key-metrics-ttm"])
    # 밸류 팩터는 PEG 를 먼저 쓰고, 없을 때만 Forward P/E 를 본다 (quant_metrics).
    # 추정치는 그때만 받는다 — 종목당 호출 하나를 아낀다.
    peg = info.get("pegRatio")
    if peg is None or peg <= 0:
        info["forwardPE"], fpe_ok = _fmp_forward_pe(fsym, prof)
        ok = ok and fpe_ok

    if ok:
        _cache_put(key, info)
        save_common(key, info, ttl_seconds=_FUND_TTL)
    return info, ok


_YF_INFO_TTL = 12 * 3600


def _yf_info(sym: str) -> dict:
    """yfinance `Ticker.info` — 공용 캐시(DB, 12시간)를 거친다. 실패는 예외로 올린다.

    모든 사용자에게 같은 값이라 인스턴스·사용자를 넘어 나눠 쓴다 (services/shared_cache).
    예전에는 캐시가 없어 상세 본문(ticker_analytics)이 빠질 때마다 — 한국 종목은 네이버
    PER 이 실패하면 본문이 DB 에 안 남으므로 매번 — 야후를 불렀다. 실패·빈 응답은 값으로
    남기지 않고 2분만 기억한다 (그동안은 예외 — 호출자가 N/A 로 그리고 로그를 남긴다).
    """
    from backend.services import shared_cache

    def _fetch():
        info = yf.Ticker(sym).info or {}
        # 야후는 없는 종목·레이트리밋에 {} 나 {'trailingPegRatio': None} 같은 껍데기를 준다 —
        # 값이 하나도 없으면 '받지 못함' 이다 (12시간 동안 빈 재무로 박히지 않게).
        if not any(v is not None for v in info.values()):
            return None
        return shared_cache.json_safe(info)

    key = f"yf_info:v1:{shared_cache.ticker_market(sym)}:{sym}"
    info = shared_cache.get_or_fetch(key, _fetch, ttl=_YF_INFO_TTL, neg_ttl=120,
                                     label=f"yfinance info {sym}")
    if info is None:
        raise RuntimeError(f"yfinance info 를 받지 못했다 ({sym})")
    return dict(info)


def _fundamentals(sym: str) -> "tuple[dict, bool]":
    """(yfinance info 모양의 dict, 성공 여부). 실패해도 예외를 올리지 않는다 — 로그를 남긴다."""
    fsym = _fmp_equity_symbol(sym)
    if fsym is not None:
        return _fmp_fundamentals(sym, fsym)
    from backend.services.kr_valuation import apply_kr_valuation, fetch_kr_valuation, is_kr
    # 한국 종목은 아래 apply_kr_valuation 이 공시(Open DART) 밸류에이션을 받는다. 야후 info 와 서로 무관해
    # 같이 받아 둔다 — 결과(실패 포함)는 fetch_kr_valuation 이 공용 캐시에 두므로 아래 호출은 그것을 읽는다.
    # 이 함수는 `_DETAIL_POOL` 안에서도 돈다 — 기다리는 상대는 그 풀이 아니라 `_LEAF_POOL` 이다.
    nav_f = _submit_leaf(fetch_kr_valuation, sym) if is_kr(sym) else None
    try:
        info, ok = _yf_info(sym), True
    except Exception as e:
        logger.warning("펀더멘털(info) 조회 실패 (%s) — 섹터·시총·P/E·배당이 N/A 로 나간다: %s",
                       sym, e, exc_info=True)
        info, ok = {}, False
    finally:
        _drain(nav_f)
    if not is_kr(sym):
        return info, ok
    # 한국 종목: 야후는 trailingPE 를 주지 않고 forwardPE·pegRatio 는 엉터리다 —
    # 재무(ROE·마진·성장 — 퀀트 퀄리티 입력)·시가총액·PER·PBR 을 공시(Open DART 재무 + 공공데이터포털
    # 시가총액)로 만든다 (services/kr_valuation 머리말). 베타·회사 정보는 야후 그대로.
    # 공시가 실패해 대체 값(시총 ÷ TTM 순이익)으로 나간 본문은 DB 캐시(24h)에 넣지 않는다.
    info = apply_kr_valuation(sym, info)
    return info, ok and info.get("valuationSource") == "dart"


def _optimizer_for(sym: str, uid: "str | None", closes, market: str,
                   holdings: "Future | None" = None) -> dict:
    # 미리 띄운 보유 조회가 있을 때만 넘긴다 (테스트가 바꿔 끼우는 함수의 모양을 그대로 둔다).
    if holdings is not None:
        return _build_optimizer_block(sym, uid, closes, market, holdings=holdings)
    return _build_optimizer_block(sym, uid, closes, market)


def _overlay_with_optimizer(body: dict, sym: str, uid: "str | None", market: str,
                            holdings: "Future | None" = None) -> dict:
    """캐시된 본문에 최근 봉을 덧씌우고 사용자별 포트폴리오 맥락을 붙인다.

    둘은 서로의 결과를 쓰지 않는다 — 로그인 사용자면 맥락을 풀에서 같이 계산한다. 이미 띄운
    보유 조회(`holdings`)가 있으면 풀 작업이 그것을 기다리지 않게(`_DETAIL_POOL` 규칙) 요청
    스레드에서 덧씌우기 뒤에 계산한다.
    """
    f_opt = _submit(_build_optimizer_block, sym, uid, None, market) if uid and holdings is None else None
    try:
        out = _overlay_recent_bars(body, sym)
        opt = f_opt.result() if f_opt is not None else _optimizer_for(sym, uid, None, market, holdings)
    finally:
        _drain(f_opt)
    out["quant"] = {**out.get("quant", {}), "optimizer": opt}
    return out


# 공용 본문의 모양 버전. 본문은 ticker_analytics(DB)에 24시간 남는다 — 모양이 바뀌면
# 올려서 옛 본문을 읽지 않게 한다. v2: 캔들 미조정 + adj_close · ohlc_adjusted (D-2),
# 한국 배당수익률 12개월 실지급 (D-1), Wilder RSI·공포 패널 원값 (Q-11).
# v3: 한국 P/E·Forward P/E 네이버, 야후 pegRatio 버림 (services/kr_valuation).
# v4: 하루 등락은 체결 종가, 52주 고저는 체결가 고가·저가 + s52w_basis (`_traded_bars`).
# v5: 퀀트·공포 라벨을 구간 이름으로 (매매 판단 문구 삭제, 운영자 결정 2026-12-08 —
#     quant_metrics.quant_label·panic_status). 옛 본문의 라벨이 24시간 남지 않게 올린다.
# v6: 한국 재무(ROE·순이익률 → 퀀트 퀄리티)·시가총액·P/E 를 공시(Open DART)·공공데이터포털로 (kr_valuation).
_BODY_VERSION = 6


@router.get("/{ticker}/detail")
def get_ticker_detail(
    ticker: str,
    period: str = Query("1y", pattern="^(1m|3m|6m|1y|2y|5y)$"),
    _auth: Optional[dict] = Depends(optional_user),
    market: str = Depends(market_param),
    _quota: Optional[dict] = Depends(anon_quote_limit),      # 비로그인 IP 한도 (D-3)
):
    """종목 상세: OHLCV + 이평선/BB/스토케스틱 + 펀더멘털 + 성과 + 리스크 + VaR

    일봉(FMP 또는 yfinance) + 펀더멘털을 매 요청마다 받으면 1초 가까이 걸린다.
    같은 종목·기간 요청은 대부분 반복 조회(모달 재오픈·탭 전환)이므로
    결과 전체를 메모리 캐시에 올린다. 장중에는 짧게, 장외에는 길게 유지한다.

    서로 무관한 조회는 동시에 보낸다 (`_DETAIL_POOL`). 띄운 조회는 응답 전에 전부 끝난다 —
    404·503 처럼 일찍 돌아가는 경로에서도 (`_drain`).
    """
    # 비로그인도 차트·지표는 볼 수 있다. optimizer 만 로그인 시 계산된다.
    uid = _auth["uid"] if _auth else None
    started: list[Future] = []
    try:
        return _ticker_detail(ticker.upper(), period, uid, market, started)
    finally:
        _drain(*started)


def _ticker_detail(sym: str, period: str, uid: "str | None", market: str, started: list) -> dict:
    """`get_ticker_detail` 의 본체. 풀에 띄운 조회는 `started` 에 넣는다 (호출자가 끝을 기다린다)."""
    from backend.services.market_data import _cache_get, _cache_put

    def submit(fn, *a):
        f = _submit(fn, *a)
        started.append(f)
        return f

    # ── 캐시 2단 구조 ────────────────────────────────────────────────────
    # 공용 본문(차트·지표·퀀트·패닉·VaR)은 일봉 기반이라 하루 1회만 계산하면 된다.
    #   1) 프로세스 메모리 — 같은 인스턴스 내 반복 조회
    #   2) DB(ticker_analytics) — 인스턴스·사용자를 넘어 24시간 공유
    # optimizer 는 사용자 보유 종목에 의존하므로 캐시하지 않고 매번 계산한다.
    from backend.db import ticker_analytics_repo as ta_repo

    mem_key = f"ticker_detail:v{_BODY_VERSION}:{sym}_{period}"
    shared = _cache_get(mem_key, 900)
    from_db = False
    if shared is None:
        shared = ta_repo.get_cached(sym, period)
        if shared is not None and shared.get("body_version") != _BODY_VERSION:
            shared = None          # 옛 모양의 본문 — 다시 계산한다 (위 _BODY_VERSION)
        from_db = shared is not None
    # 확정 전(장중·한국 15:30~16:00)에 만든 본문은 그 날이 확정되면 낡는다 — 한 번 다시 만든다.
    # 다시 만들지 못하면(시세 실패) 그 본문을 덧씌우기로 낸다 (`_body_settled_since`).
    stale_body = None
    if shared is not None and _body_settled_since(shared, sym):
        stale_body, shared = shared, None
    elif from_db:
        _cache_put(mem_key, shared)

    if shared is not None:
        return _overlay_with_optimizer(shared, sym, uid, market)

    # 방금 '데이터 없음' 을 받은 티커는 공급원을 다시 부르지 않는다 (D-3 — 상장 목록에
    # 있는 종목은 기억하지 않는다: market_data.remember_missing_ticker).
    from backend.services.market_data import is_known_missing, remember_missing_ticker
    if is_known_missing(sym):
        raise HTTPException(status_code=404, detail=f"{sym} 데이터 없음")

    # 보유 조회(DB 만)는 차트 일봉을 받는 동안 같이 한다 (`_DETAIL_POOL`).
    holdings_f = _start_optimizer_holdings(sym, uid, market)
    if holdings_f is not None:
        started.append(holdings_f)

    try:
        # 확정 뒤 재계산이면 공용 일봉 사본(확정 전에 받았을 수 있다)을 건너뛴다 (`_until_settle`)
        hist, candles, ohlc_adjusted = (_chart_history(sym, period, refresh=True)
                                        if stale_body is not None else _chart_history(sym, period))
    except Exception as e:
        if stale_body is not None:
            # 확정 전에 만든 본문이라도 덧씌우기가 최근 봉·지표를 다시 잰다 — 503 보다 낫다.
            # 덧씌우기도 실패하면 bars_refresh 가 뒤처짐(ok=false)을 말한다.
            logger.warning("종목 상세 본문 재계산 실패 (%s, %s) — 확정 전(%s)에 만든 본문을 덧씌워 낸다: %s",
                           sym, period, stale_body.get("provisional_day"), e)
            return _overlay_with_optimizer(stale_body, sym, uid, market, holdings=holdings_f)
        # 종목 상세 모달이 detail 을 그대로 보여 준다. 라이브러리 예외 문구(접속
        # 주소·HTTP 오류 원문)는 로그로만 남긴다.
        raise hidden_http_error(logger, f"종목 상세 시세 조회 ({sym}, {period})", e, status_code=503,
                                message="시세를 받아오지 못했습니다. 잠시 후 다시 시도해 주세요.")

    # 장중 부분 데이터(오늘 행) NaN Close 제거 — yfinance는 장중에 Close=NaN 행을 반환할 수 있음
    hist = hist[hist["Close"].notna()] if hist is not None else pd.DataFrame()
    candles = candles[candles["Close"].notna()] if candles is not None and not candles.empty else hist

    if hist.empty or len(hist) < 5:
        remember_missing_ticker(sym)
        raise HTTPException(status_code=404, detail=f"{sym} 데이터 없음")

    # 종목이 있다는 것을 안 뒤에 띄운다 — 없는 티커에 재무·장기 종가를 묻지 않게(예전과 같은 호출 수).
    # 재무와 장기 종가는 차트 일봉과 무관하다. 미조정 1년치는 아래에서 캔들을 본 뒤 정한다.
    fund_f = submit(_fundamentals, sym)
    long_f = submit(_long_closes, sym)

    # ── 종가 Series ──────────────────────────────────────────────────────────
    # closes = 배당 반영 수정 종가 → 수익률·변동성·VaR·RSI·퀀트·국면·성과.
    # c_close = 캔들(체결가) → 이평선·BB·스토캐스틱 (차트 위에 겹쳐 그리므로 캔들과 같은 가격).
    closes = hist["Close"]
    current = float(closes.iloc[-1])
    c_close = candles["Close"].astype(float)
    # ── 이평선 ──────────────────────────────────────────────────────────────
    ma20  = c_close.rolling(20).mean()
    ma50  = c_close.rolling(50).mean()
    ma200 = c_close.rolling(200).mean()

    # ── BB ──────────────────────────────────────────────────────────────────
    bb = _calc_bb(c_close)

    # ── 스토케스틱 ──────────────────────────────────────────────────────────
    stoch = _calc_stoch(candles)

    # ── OHLCV + 지표 합산 ───────────────────────────────────────────────────
    def _fv(s: pd.Series, i: int) -> Optional[float]:
        v = s.iloc[i]
        return None if (pd.isna(v) or math.isinf(float(v))) else round(float(v), 4)

    adj_by_date = {dt.strftime("%Y-%m-%d"): float(v) for dt, v in closes.items() if pd.notna(v)}
    ohlcv = []
    for i, (dt, row) in enumerate(candles.iterrows()):
        d = dt.strftime("%Y-%m-%d")
        adj_close = adj_by_date.get(d)
        ohlcv.append({
            "date":     d,
            "open":     round(float(row["Open"]),   4),
            "high":     round(float(row["High"]),   4),
            "low":      round(float(row["Low"]),    4),
            "close":    round(float(row["Close"]),  4),
            # 그날의 배당 반영 수정 종가 — 덧씌우기(_overlay_recent_bars)가 성과를 다시 잴 때 쓴다.
            "adj_close": round(adj_close, 4) if adj_close is not None else None,
            # 거래량이 없는 계열(국채 금리)은 0 — yfinance 도 금리 지수에 0 을 줬다.
            "volume":   int(row["Volume"]) if "Volume" in row.index and pd.notna(row["Volume"]) else 0,
            "ma20":     _fv(ma20,  i),
            "ma50":     _fv(ma50,  i),
            "ma200":    _fv(ma200, i),
            "bb_upper": _fv(bb["bb_upper"], i),
            "bb_mid":   _fv(bb["bb_mid"],   i),
            "bb_lower": _fv(bb["bb_lower"], i),
            "stoch_k":  _fv(stoch["stoch_k"], i),
            "stoch_d":  _fv(stoch["stoch_d"], i),
        })

    # ── 하루 등락 · 52주 고저 — 체결가 (위 '체결가 기준' 절) ──────────────────
    # 등락률은 바로 앞 **세션** 대비 (`_day_change`) — 바로 앞 행이 아니다. 그 세션이 빠진
    # 이력이면(야후 구멍) 두 세션 변동이 하루 등락으로 나갔다 (2026-11-25 검토 correctness:1).
    # 값은 체결 종가다 — 수정 종가는 배당락일에 배당만큼 더 오른 것으로 나간다 (`_day_change`).
    year_f = (submit(_raw_year_bars, sym)
              if _needs_year_bars(ohlcv, bool(ohlc_adjusted)) else None)
    # 사용자별 포트폴리오 맥락 — 위 조회들이 도는 동안 요청 스레드에서 계산한다 (캐시에는 넣지 않고
    # 응답에만 덧붙인다, 아래). 공용 본문과 서로의 값을 쓰지 않는다.
    optimizer = _optimizer_for(sym, uid, closes, market, holdings_f)
    traded = _traded_bars(sym, ohlcv, bool(ohlc_adjusted),
                          year_bars=year_f.result if year_f is not None else None)
    day_change = _day_change(
        sym, _traded_tail(traded, [(dt.strftime("%Y-%m-%d"), float(v)) for dt, v in closes.iloc[-2:].items()]),
        raw_last=float(c_close.iloc[-1]) if len(c_close) else None)

    # ── 펀더멘털 ────────────────────────────────────────────────────────────
    # 조회가 실패하면 섹터·시총·P/E·배당이 전부 N/A 로 나간다. 화면은 None 을
    # 이미 N/A 로 그리므로 응답 모양은 그대로 두되, 실패를 삼키지 않는다 —
    # 예전에는 `except: pass` 라 "데이터 없음" 과 "조회 실패" 가 구별되지 않았고
    # (ISSUES C), 그 빈 본문이 ticker_analytics 에 24시간 박혔다. 실패한 본문은
    # DB 캐시에 넣지 않는다 (아래 `info_ok`) — 메모리 캐시(15분)만 타고 곧 다시 받는다.
    info, info_ok = fund_f.result()

    def _fmt_cap(v) -> str:
        """시가총액. 통화는 **응답에서** 읽는다 (§1.4).

        'USD' 가 하드코딩돼 있었다. 삼성전자 시가총액 1,709조원이
        `1705.7T USD` 로 표시됐다 — 1,709조 달러다. info 안에 이미
        currency='KRW' 가 있는데 보지 않았다.

        시장이 아니라 응답에서 읽는 이유는 해외 상장·ADR 때문이다. 시장이
        KR 이어도 통화가 USD 인 종목이 있다.

        **거래 통화(currency)가 먼저다.** marketCap 은 주가 x 주식 수라 거래
        통화로 나온다. financialCurrency(재무제표 통화)를 먼저 봤더니 TSM(ADR)
        시가총액 1.65조 달러가 TWD 로 표시됐다 (yfinance 도 FMP profile 도
        marketCap 은 USD 이고 financialCurrency 만 TWD 다).

        구간·자릿수를 여기서 다시 구현하지 않는다. report_writer._fmt_amount
        가 단일 출처이고, 원화를 조·억으로 끊는 규칙도 거기 있다 — 'B'(십억)
        는 원화에 쓰지 않는 단위라 숫자가 맞아도 달러로 오해된다.
        """
        if not v:
            return "N/A"
        from backend.services.report_writer import _fmt_amount
        currency = (info.get("currency")
                    or info.get("financialCurrency")
                    or "USD")
        return _fmt_amount(v, currency)

    # ── 수익률 — 차트 기간과 따로 장기 종가로 (_performance 주석) ─────────────
    performance = _with_traded_s52w(_performance(closes, long_f.result()), traded, sym)

    # ── 리스크 지표 · VaR — 덧씌우기와 같은 함수 (_risk_stats) ─────────────────
    stats = _risk_stats(closes, hist)
    # 베타가 없으면 None(화면 N/A)이다. 1.0 은 '시장과 똑같이 움직인다' 는 측정값이라
    # 모르는 것을 그렇게 채우면 근거 있는 결론으로 읽힌다 (§2.3). ETF·신규 상장이 해당.
    beta    = _safe(info.get("beta"))
    # 퀀트 스코어 입력 — NaN·문자는 '모름'(None) 으로 (DB 의 JSON 에 NaN 을 넣을 수 없다).
    quant_inputs = {k: _safe(info.get(k)) for k in _QUANT_INFO_KEYS}

    # 배당수익률이 없는 것과 0% 인 것은 다르다. yfinance 가 필드를 안 주면
    # '무배당' 이 아니라 '모름' 이다 — 0.0 으로 채우면 배당주를 무배당으로
    # 오해하고 후보에서 빼게 된다. 바로 옆 pe 는 이미 None 을 쓴다.
    # yfinance 의 dividendYield 는 **이미 퍼센트**다. 실측:
    #   AAPL      0.34  (실제 약 0.4%)
    #   005930.KS 0.56  (실제 약 1.5%)
    # 여기서 *100 을 하면 애플이 배당수익률 34% 로 화면에 뜬다. 예전
    # yfinance 는 분수를 줬고 그때는 *100 이 맞았다 — 라이브러리 계약이
    # 바뀌었는데 코드가 안 따라갔다.
    #
    # 주의: 같은 info dict 안에서도 필드마다 단위가 다르다. payoutRatio
    # (0.1204 = 12%)·profitMargins(0.276 = 27.6%)·returnOnEquity 는 여전히
    # 분수다. "yfinance 비율은 전부 퍼센트" 로 일반화하면 안 된다.
    #
    # 한국 종목은 야후 값을 쓰지 않는다 — 최근 12개월 실지급 ÷ 현재가(체결가) (D-1).
    if sym.endswith((".KS", ".KQ")):
        div_yield = _kr_dividend_yield(sym, float(c_close.iloc[-1]))
        if div_yield is None:
            # 배당 이력을 못 받았을 때만 공시 배당수익률(퍼센트, 직전 사업보고서 주당 배당금 기준)로 채운다.
            div_yield = _safe(info.get("krDividendYield"), None)
    else:
        div_yield = _safe(info.get("dividendYield"), None)

    result = {
        "ticker":  sym,
        "period":  period,
        "body_version": _BODY_VERSION,
        "ohlcv":   ohlcv,
        # 캔들(ohlcv 의 open/high/low/close)이 배당 반영 수정주가인가 (D-2).
        # False = 실제 체결가(분할만 반영). True = 수정주가 — 미국 주식·ETF (화면은 이 종목을
        # TradingView 위젯으로 그린다). 계산(성과·리스크·VaR·퀀트)은 언제나 수정주가다.
        "ohlc_adjusted": bool(ohlc_adjusted),
        "info": {
            "name":       info.get("longName") or sym,
            "sector":     info.get("sector")   or "N/A",
            "industry":   info.get("industry") or "N/A",
            "market_cap": _fmt_cap(info.get("marketCap")),
            "pe":         _safe(info.get("trailingPE"),   None),
            "div_yield":  div_yield,
            # 한국 종목의 시가총액·P/E 출처 (화면이 출처 줄을 고른다 — 공공누리 4유형 출처 표시).
            # 'datagokr' = 금융위원회(공공데이터포털) 전 영업일 시가총액, 'DART' = 재무(P/E 분모)가 공시.
            # 공시·공공데이터를 못 받아 야후 값으로 나간 경우는 'yfinance' 라 그 줄을 붙이지 않는다.
            "market_cap_source": info.get("marketCapSource") if sym.endswith((".KS", ".KQ")) else None,
            "financials_source": info.get("financialsSource") if sym.endswith((".KS", ".KQ")) else None,
        },
        "performance": performance,
        "risk": {
            "beta":         beta,
            "volatility":   stats["volatility"],
            "avg_volume":   stats["avg_volume"],
            "rsi14":        stats["rsi14"],
            "current_price": round(current, 2),
            "change_pct":   day_change,
        },
        "var": {
            "var95":       stats["var95"],
            "return_dist": stats["return_dist"],
        },
        "quant": _build_quant_block(sym, uid, closes, hist, {**info, **quant_inputs}),
        # 덧씌우기가 퀀트 점수를 최근 봉으로 다시 잴 때 쓰는 펀더멘털 네 값.
        "quant_inputs": quant_inputs,
        # 마지막 봉이 아직 확정 전(장중·한국 16:00 KST 전)이면 그 날짜. 그 날이 확정된 뒤에
        # 읽히면 본문을 다시 만든다 (`_body_settled_since`) — 24시간 그대로 두면 덧씌우기가 장기
        # 종가를 못 받을 때 성과표가 확정 전 종가로 잰 값인데 perf_as_of 는 같은 날짜라 표시가 없었다.
        "provisional_day": (ohlcv[-1]["date"]
                            if ohlcv and _bar_is_provisional(sym, ohlcv[-1]["date"]) else None),
    }

    # 공용 본문을 메모리 + DB 양쪽에 저장 (다음 호출자는 즉시 사용)
    # DB 저장은 아래 덧씌우기·기준일 판정과 같이 한다 (result 는 이 뒤로 고치지 않는다 — 덧씌우기·
    # _with_freshness 는 새 dict 를 만든다). 응답 전에 끝나기를 기다린다.
    _cache_put(mem_key, result)
    save_f = None
    if info_ok:
        save_f = submit(ta_repo.save, sym, period, result)
    else:
        logger.warning("펀더멘털이 빠진 본문이라 DB 캐시(24h)에 넣지 않는다 (%s, %s)", sym, period)

    # 사용자별 optimizer 는 캐시에 넣지 않고 응답에만 덧붙인다.
    # 방금 받은 시세라도 마지막 세션이 빠졌을 수 있다 — 위에서 Close 가 NaN 인 행을
    # 지웠다 (한국은 마감 뒤 몇 시간 동안 그날 Close 가 NaN 이다). 그러면 덧씌우기로
    # 그 봉을 붙이고 지표를 다시 잰다 (`_behind_price_cutoff`).
    last_date = ohlcv[-1]["date"]
    if _behind_price_cutoff(sym, last_date):
        out = _overlay_recent_bars(result, sym)
    else:
        # 마지막 봉이 '값이 있을 수 있는 가장 늦은 날' 까지 왔다. 그래도 덧씌우기와 같은 판정을
        # 거친다 — 예전에는 여기서 behind:false 를 박아 넣어, 마지막 봉은 오늘인데 그 앞 확정
        # 세션이 빠진 이력(야후 구멍)이 ok:true 로 나갔다 (2026-11-25 검토 correctness:1).
        out = _with_freshness(result, sym, {
            "ok": True, "last_date": last_date,
            "live": _bar_is_provisional(sym, last_date),
            "stats_as_of": last_date, "quant_as_of": last_date, "perf_as_of": last_date})
    if save_f is not None:
        save_f.result()
    out["quant"] = {**out.get("quant", {}), "optimizer": optimizer}
    return out
