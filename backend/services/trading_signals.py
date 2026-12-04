"""
backend/services/trading_signals.py
────────────────────────────────────
pfp/trading_signals.py의 계산 로직을 백엔드 서비스로 직접 이식.
plot_* 함수는 Streamlit용이므로 pfp/에 유지하고 여기선 제외.
sys.path 조작 없이 독립 실행 가능.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# ── S&P500 + 나스닥 전수 스캔 유니버스 ──────────────────────────────────────────
SP500_NASDAQ_UNIVERSE = [
    "AAPL","MSFT","NVDA","AMZN","META","GOOGL","GOOG","TSLA","AVGO","COST",
    "NFLX","AMD","ADBE","QCOM","INTC","TXN","MU","AMAT","LRCX","KLAC",
    "SNPS","CDNS","MRVL","ORCL","CRM","PANW","CRWD","FTNT","DDOG","ZS",
    "TEAM","WDAY","SNOW","MDB","NET","OKTA","HUBS","VEEV","IDXX",
    "ISRG","REGN","VRTX","BIIB","GILD","AMGN","ILMN","MRNA","DXCM","EW",
    "JPM","BAC","WFC","GS","MS","BLK","SPGI","MCO","ICE","CME",
    "BRK-B","V","MA","AXP","PYPL","XYZ","COF","AIG","MET",
    "UNH","CVS","HUM","CI","ELV","MCK","CAH","DHR","TMO",
    "ABT","MDT","SYK","BSX","BDX","ZBH","BAX","HCA","IQV","A",
    "XOM","CVX","COP","EOG","SLB","PSX","MPC","VLO","HAL","OXY",
    "LLY","PFE","MRK","BMY","JNJ","ABBV","ZTS","ALNY","INCY","JAZZ",
    "HD","LOW","TGT","WMT","EBAY","ETSY","CHWY",
    "BA","LMT","RTX","NOC","GD","TDG","HEI","KTOS",
    "GM","F","RIVN","ON","TE","APH","GLW","MPWR",
    "ANET","CSCO","NTAP","NTNX","HPE","DELL","WDC","STX",
]


# ══════════════════════════════════════════════════════════════════════════════
# 1. 평균 회귀 (볼린저 밴드)
# ══════════════════════════════════════════════════════════════════════════════

def mean_reversion_signal(
    price: pd.Series,
    window: int = 20,
    n_std: float = 2.0,
) -> dict:
    mid    = price.rolling(window).mean()
    std    = price.rolling(window).std()
    upper  = mid + n_std * std
    lower  = mid - n_std * std
    zscore = (price - mid) / std

    signals = pd.Series(None, index=price.index, dtype=object)
    signals[price <= lower] = "BUY"
    signals[price >= upper] = "SELL"

    current_z      = float(zscore.iloc[-1]) if not pd.isna(zscore.iloc[-1]) else 0.0
    current_signal = _signal_at(signals)

    return {
        "mid_band": mid, "upper_band": upper, "lower_band": lower,
        "zscore": zscore, "signals": signals,
        "current_z": current_z, "current_signal": current_signal,
        "current_price": float(price.iloc[-1]),
        "pct_b": float((price.iloc[-1] - lower.iloc[-1]) / (upper.iloc[-1] - lower.iloc[-1]))
                 if (upper.iloc[-1] - lower.iloc[-1]) > 0 else 0.5,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 3. 모멘텀 돌파
# ══════════════════════════════════════════════════════════════════════════════

def _signal_at(series: pd.Series, i: int = -1):
    """신호 시계열의 한 시점 값. **신호 없음은 None 이다.**

    `pd.Series(None, index=..., dtype=object)` 는 pandas 3.x 에서 None 이 아니라
    `float('nan')` 으로 채워진다. NaN 은 truthy 라서 `str(x) if x else None`
    같은 가드를 그대로 통과하고, 화면에는 신호 이름 자리에 **문자열 "nan"**
    이 나갔다 (`/api/signals/momentum`, `/api/signals/mean-reversion` 에서 실측).

    외부 계약이 바뀐 것을 코드가 못 따라간 형태다 — 야후가 미확정 종가를
    NaN 대신 실시간 값으로 주기 시작한 것, dividendYield 의 단위가 바뀐 것과
    같은 계열이고, 여기서는 pandas 쪽이었다. 판정을 한 곳으로 모은다.
    """
    if len(series) == 0:
        return None
    v = series.iloc[i]
    return None if pd.isna(v) else v


# ══════════════════════════════════════════════════════════════════════════════
# 8. S&P500 전체 유니버스 (Timing Engine)
# ══════════════════════════════════════════════════════════════════════════════

def get_sp500_universe() -> list[str]:
    """
    S&P500 구성종목 전체 티커. common_cache(30일 TTL) 우선 조회 →
    없으면 위키피디아에서 1회 수집해 저장. 실패 시 SP500_NASDAQ_UNIVERSE로 폴백.
    """
    from backend.db.market_cache import get_common, save_common

    cached = get_common("sp500_constituents")
    if cached:
        return cached

    try:
        import requests
        from io import StringIO

        resp = requests.get(
            "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        resp.raise_for_status()
        tables = pd.read_html(StringIO(resp.text))
        symbols = tables[0]["Symbol"].astype(str).str.strip().str.replace(".", "-", regex=False).tolist()
        symbols = sorted(set(s for s in symbols if s))
        if len(symbols) >= 400:
            save_common("sp500_constituents", symbols, ttl_seconds=30 * 86400)
            return symbols
    except Exception:
        pass

    return list(SP500_NASDAQ_UNIVERSE)


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _macd_hist(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.Series:
    """MACD 히스토그램 = (EMA12 - EMA26) - EMA9(그 차이)."""
    macd = _ema(close, fast) - _ema(close, slow)
    return macd - _ema(macd, signal)


def wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI(14) 시계열. avg_loss=0(전부 상승) 구간은 RSI 100 으로 둔다.

    **RSI 는 이 함수 하나다** (ISSUES Q-11). 종목 상세의 `risk.rsi14`, 공포 패널의
    RSI 점수, 신호 스캔이 전부 여기를 부른다. 예전에는 세 벌이었다 — 상세는 단순
    이동평균(Cutler) RSI, 공포 패널은 상승일끼리·하락일끼리만 평균한 값(일수
    비중을 무시해 RSI 가 아니다)이라, 같은 창에 AAPL `RSI 68` 과 `RSI(14) 53.4`
    가 나란히 떴다.
    """
    delta = close.diff()
    gain  = delta.clip(lower=0.0)
    loss  = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs  = avg_gain / avg_loss
    rsi = 100.0 - 100.0 / (1.0 + rs)
    # 워밍업(min_periods 미달) 구간은 NaN 으로 남긴다. avg_loss 가 NaN 이면 `!= 0`
    # 이 참이라 아래 where 가 NaN 을 그대로 둔다.
    return rsi.where(avg_loss != 0.0, 100.0)


def latest_wilder_rsi(close: pd.Series, period: int = 14) -> "float | None":
    """마지막 시점의 Wilder RSI (소수 1자리). 이력이 짧거나 값이 없으면 None — 50 으로 채우지 않는다."""
    c = close.dropna().astype(float)
    if len(c) < period + 1:
        return None
    v = wilder_rsi(c, period).iloc[-1]
    return None if pd.isna(v) else round(float(v), 1)


_rsi = wilder_rsi      # 옛 이름 — 스캔 코드와 테스트가 쓴다


def _score_ticker_side(
    ticker: str,
    close: pd.Series,
    volume: "pd.Series | None",
    side: str,
    min_history: int = 210,
) -> "dict | None":
    """단일 종목 · 단일 방향(매수/매도) 스코어(0~100). Step 2 스코어링 공식 본체.

    `sma_macd_rsi_scan` 의 후보 리스트 스코어링과 `score_ticker_both_sides`(검색된
    임의 종목 참고 점수) 가 이 함수 하나를 공유한다 — 두 경로의 점수 공식이
    어긋나지 않게 하기 위해서다. 1차 필터 통과 여부와 무관하게 호출 가능하다.
    """
    c = close.dropna()
    if len(c) < min_history or volume is None:
        return None
    vt = volume.dropna()
    if len(vt) < 20:
        return None
    avg20 = float(vt.iloc[-20:].mean())
    if avg20 <= 0:
        return None
    vratio = float(vt.iloc[-1] / avg20)

    hist    = _macd_hist(c)
    h_today = float(hist.iloc[-1])
    h_prev  = float(hist.iloc[-2])
    rsi_val = float(_rsi(c).iloc[-1])
    price   = float(c.iloc[-1])

    # 수급 폭발 (0~40, 캡)
    s_vol = min(40.0, vratio * 15.0)

    # MACD 가속도 (0~30): 히스토그램 확장 + 영선 돌파
    if side == "long":
        s_mom = 15.0 if (h_today - h_prev) > 0 else 0.0
        if h_prev < 0 <= h_today:
            s_mom += 15.0
    else:
        s_mom = 15.0 if (h_today - h_prev) < 0 else 0.0
        if h_prev > 0 >= h_today:
            s_mom += 15.0

    # RSI 골디락스 존 (-10~30)
    if side == "long":
        if   50 <= rsi_val <= 65: s_rsi = 30.0
        elif 40 <= rsi_val < 50:  s_rsi = 20.0
        elif rsi_val >= 70:       s_rsi = -10.0
        else:                     s_rsi = 0.0
    else:
        if   35 <= rsi_val <= 50: s_rsi = 30.0
        elif 50 < rsi_val <= 60:  s_rsi = 20.0
        elif rsi_val <= 30:       s_rsi = -10.0
        else:                     s_rsi = 0.0

    score = max(0.0, min(100.0, s_vol + s_mom + s_rsi))
    arrow = "▲" if h_today >= h_prev else "▼"

    # 이동평균 상태는 **잰다.** 예전에는 side 로 고른 리터럴이었다:
    #     trend  = "정배열 (20>50일선)" if side == "long" else "역배열 (20<50일선)"
    #     anchor = "100일선 위"        if side == "long" else "200일선 아래"
    #
    # 이 함수는 docstring 대로 "1차 필터 통과 여부와 무관하게 호출 가능" 하다.
    # 그래서 필터가 그 조건을 보장해 주지 않는데도 단정했다. 실측 (005930.KS,
    # long_filter_pass=false · short_filter_pass=false 인데 양쪽 다 나감):
    #     long  "100일선 위 · 정배열 (20>50일선) · …"
    #     short "200일선 아래 · 역배열 (20<50일선) · …"
    # 같은 종목 같은 시각에 20일선이 50일선 위이면서 아래일 수는 없다.
    # anchor 가 어느 이동평균을 보는지는 side 마다 다른 게 맞다(롱은 100일선,
    # 숏은 200일선을 기준으로 본다). 틀렸던 것은 **방향을 안 재고 단정한 것**이다.
    ma20  = float(c.iloc[-20:].mean())
    ma50  = float(c.iloc[-50:].mean())
    ma_anchor = float(c.iloc[-100:].mean()) if side == "long" else float(c.iloc[-200:].mean())
    trend = ("정배열 (20>50일선)" if ma20 > ma50 else
             "역배열 (20<50일선)" if ma20 < ma50 else "20일선 = 50일선")
    anchor = f"{'100일선' if side == 'long' else '200일선'} {'위' if price > ma_anchor else '아래'}"
    return {
        "ticker":         ticker,
        "price":          round(price, 2),
        "score":          round(score),
        "volume_ratio":   round(vratio, 2),
        "rsi":            round(rsi_val, 1),
        "macd_hist":      round(h_today, 4),
        "macd_hist_prev": round(h_prev, 4),
        "components": {
            "volume":   round(s_vol, 1),
            "momentum": round(s_mom, 1),
            # 이 항목은 RSI 점수다. 점수 공식에 추세 항목은 없다 —
            # s_vol · s_mom · s_rsi 셋뿐인데 마지막이 'trend' 로 나가고 있었고,
            # TradeSignalsPanel.tsx 가 그것을 "추세" 막대로 그렸다. RSI 53.8 →
            # s_rsi 30.0 이 화면에 "추세 30/30" 으로 표시됐다.
            "rsi":      round(s_rsi, 1),
        },
        "reason": f"{anchor} · {trend} · 거래량 {vratio:.1f}배 · RSI {rsi_val:.0f} · MACD {arrow}",
    }


# 1차 필터 완화 단계. 통과 종목이 top_n 에 못 미치면 순서대로 한 단계씩 완화해
# 재시도한다 — 실무에서 이 상황의 가장 흔한 원인은 종목 자체가 아니라 '당일
# 거래량이 아직 다 반영되지 않아 20일 평균보다 낮게 잡히는' 데이터 타이밍이라
# (장 마감 1시간 뒤 수집이면 뒤늦게 들어오는 체결분이 못 잡힌다), 거래량 조건부터
# 누그러뜨린다. 그래도 부족하면 추세·가격 조건까지 순서대로 제거해 최후에는
# 유효 종목 전체를 스코어링해서라도 top_n 을 채운다.
_RELAX_LEVELS: list[dict] = [
    {"label": "기준 그대로",                "vol_ratio_min": 1.0, "require_trend": True,  "require_price": True},
    {"label": "거래량 조건 완화(평균 80%)",  "vol_ratio_min": 0.8, "require_trend": True,  "require_price": True},
    {"label": "거래량 조건 완화(평균 50%)",  "vol_ratio_min": 0.5, "require_trend": True,  "require_price": True},
    {"label": "거래량 조건 제외",            "vol_ratio_min": 0.0, "require_trend": True,  "require_price": True},
    {"label": "추세(20/50일선) 조건도 제외", "vol_ratio_min": 0.0, "require_trend": False, "require_price": True},
    {"label": "전 종목 스코어링(최후 수단)", "vol_ratio_min": 0.0, "require_trend": False, "require_price": False},
]


def _step1_candidates(
    side: str, level: dict, valid: list[str],
    last: pd.Series, sma20: pd.Series, sma50: pd.Series, sma100: pd.Series, sma200: pd.Series,
    vol_today: pd.Series, vsma20: pd.Series,
) -> list[str]:
    if not level["require_price"]:
        price_ok = pd.Series(True, index=valid)
    elif side == "long":
        price_ok = (last > sma100).reindex(valid).fillna(False)
    else:
        price_ok = (last < sma200).reindex(valid).fillna(False)

    if not level["require_trend"]:
        trend_ok = pd.Series(True, index=valid)
    elif side == "long":
        trend_ok = (sma20 > sma50).reindex(valid).fillna(False)
    else:
        trend_ok = (sma20 < sma50).reindex(valid).fillna(False)

    if level["vol_ratio_min"] <= 0:
        vol_ok = pd.Series(True, index=valid)
    else:
        vol_ok = (vol_today > vsma20 * level["vol_ratio_min"]).reindex(valid).fillna(False)

    mask = price_ok & trend_ok & vol_ok
    return [t for t in valid if bool(mask.get(t, False))]


# 조기 폐장일(미국 반일장 — 추수감사절 다음 날 등)의 거래량은 하루치가 아니다. 그날 거래량을 20일
# 평균(전일장)과 비교하면 거의 모든 종목이 '평균 미달' 이라 1차 필터가 거래량 조건 완화로 떨어졌다
# (QA 2026-11-30 — 11-27 반일장 스캔이 '거래량 조건 완화'). 반일장의 거래량을 얼마로 늘려야 하루치와
# 같은지는 종목마다 달라 비율을 지어내지 않는다 — 그날은 거래량 조건을 보지 않고, 그렇다고 밝힌다.
_EARLY_CLOSE_NOTE = "조기 폐장일(반일장) — 거래량 조건 제외"


def _step1_with_relaxation(
    side: str, valid: list[str], top_n: int,
    last: pd.Series, sma20: pd.Series, sma50: pd.Series, sma100: pd.Series, sma200: pd.Series,
    vol_today: pd.Series, vsma20: pd.Series, skip_volume: bool = False,
) -> tuple[list[str], int, str]:
    """후보가 top_n 이상 모일 때까지, 또는 마지막 단계에 이를 때까지 완화 단계를 순서대로 시도.

    `skip_volume` — 거래량을 하루치로 비교할 수 없는 날(조기 폐장일). 거래량 조건이 있는 단계를
    건너뛰고, 단계 이름에 그 이유를 적는다 (단계 번호는 `_RELAX_LEVELS` 의 번호 그대로)."""
    levels = list(enumerate(_RELAX_LEVELS))
    if skip_volume:
        levels = [(i, lv) for i, lv in levels if lv["vol_ratio_min"] <= 0]
    for k, (i, level) in enumerate(levels):
        cands = _step1_candidates(side, level, valid, last, sma20, sma50, sma100, sma200, vol_today, vsma20)
        if len(cands) >= top_n or k == len(levels) - 1:
            label = level["label"]
            if skip_volume:
                label = _EARLY_CLOSE_NOTE if level["vol_ratio_min"] <= 0 and i == levels[0][0]                     else f"{_EARLY_CLOSE_NOTE} · {label}"
            return cands, i, label
    return [], 0, _RELAX_LEVELS[0]["label"]  # 이론상 도달하지 않음(안전망)


def _is_us_early_close_scan(day, tickers: list[str]) -> bool:
    """스캔 날짜가 미국 조기 폐장일이고 종목 대부분이 미국 세션을 따르는가. 판정 실패는 False (예전 동작)."""
    if day is None or not tickers:
        return False
    try:
        from backend.services.market_calendar import is_us_early_close, uses_us_session_calendar
        d = day.date() if hasattr(day, "date") else day
        if not is_us_early_close(d):
            return False
        us = sum(1 for t in tickers if uses_us_session_calendar(str(t)))
        return us * 2 > len(tickers)
    except Exception:
        logger.warning("조기 폐장일 판정 실패 (%s) — 거래량 조건을 그대로 둔다", day, exc_info=True)
        return False


def sma_macd_rsi_scan(
    close_df: pd.DataFrame,
    volume_df: "pd.DataFrame | None",
    top_n: int = 10,
    min_history: int = 210,
    score_all: bool = False,
) -> dict:
    """2단계 매매신호 스캔 (S&P500).

    Step 1 — 벡터 SMA 필터로 유니버스 축소 (for 문 없이 마지막 행만 비교):
      · 매수 통과: 현재가 > SMA100  AND  SMA20 > SMA50  AND  당일거래량 > 20일평균거래량
      · 매도 통과: 현재가 < SMA200  AND  SMA20 < SMA50  AND  당일거래량 > 20일평균거래량
      통과 종목이 top_n 에 못 미치면 `_RELAX_LEVELS` 순서대로 조건을 완화해 재시도한다
      (long/short 독립적으로). 응답의 `*_filter_level`/`*_filter_note` 로 실제 적용된
      단계를 알 수 있다 — 0 이면 원래 기준 그대로 통과한 것이고, 그보다 크면 완화가
      적용된 것이니 화면에서 그 사실을 사용자에게 알려줘야 한다.
    Step 2 — 후보만 MACD 히스토그램 / RSI(14) 로 통합점수(0~100) 산출 후 상위 top_n.

    거래량 데이터가 아예 없는 티커는 완화 최종 단계 전까지는 후보에서 빠진다.

    `score_all` — True 면 응답에 `scores` 를 더한다: 유니버스 **전 종목**의 매수·매도
    점수(`score_ticker_both_sides` 형태)를 이 스캔과 **같은 프레임**에서 계산한 것.

    왜 필요한가. 종목 상세 화면(`/api/signals/signal-score`)은 예전에 점수를 따로
    계산했다 — 가격은 `get_close_df`(장중 실시간 봉 포함, 오늘까지), 거래량은 DB
    (스캔 기준일까지). 그래서 목록의 점수와 상세의 점수가 **다른 날짜의 데이터**로
    나왔다. 실측(2026-10-01, 스캔 기준일 09-09): HPE 목록 80 / 상세 50, FICO 79 / 39,
    BG 67 / 37. 거래량 배율은 양쪽이 같았고(같은 DB) 가격만 달랐다(FICO 983 vs 592).
    상세는 오늘 가격에 3주 전 거래량을 섞은, 어느 날의 점수도 아닌 값이었다.
    공식은 이미 하나(`_score_ticker_side`)였다 — 갈린 것은 입력이다. 그래서 입력을
    하나로 만든다: 상세는 여기서 계산한 값을 꺼내 쓴다.
    """
    empty = {
        "long_picks": [], "short_picks": [], "scanned": 0, "as_of": None,
        "long_filter_level": 0, "long_filter_note": _RELAX_LEVELS[0]["label"],
        "short_filter_level": 0, "short_filter_note": _RELAX_LEVELS[0]["label"],
    }
    if close_df is None or close_df.empty:
        return empty

    close_df = close_df.sort_index()
    # 중복 열을 먼저 접는다. 유니버스에 같은 티커가 두 번 들어오면 yfinance
    # 프레임의 열 이름이 중복되고, 그러면 close_df[c] 가 Series 가 아니라
    # DataFrame 이라 아래 int(...) 가 TypeError 로 터진다 — 스캔 전체가 죽는다.
    # 실제로 한국 유니버스가 그 상태였고 20분마다 실패하고 있었다.
    #
    # 만드는 쪽(korea_universe)도 고쳤지만 여기서도 접는다. 이 함수는 유니버스
    # 말고도 여러 곳에서 프레임을 받고, 운영 캐시에 이미 들어간 중복은 캐시가
    # 만료될 때까지 계속 들어온다.
    if close_df.columns.has_duplicates:
        dups = close_df.columns[close_df.columns.duplicated()].unique().tolist()
        logger.warning("스캔 입력에 중복 열 %d개 — 첫 열만 쓴다: %s", len(dups), dups[:10])
        close_df = close_df.loc[:, ~close_df.columns.duplicated()]
    valid = [c for c in close_df.columns if int(close_df[c].notna().sum()) >= min_history]
    if not valid:
        return empty
    # ffill 하지 않는다 — 지표(SMA·MACD·RSI)는 **그 종목이 실제로 거래된 날**로만 잰다.
    # 유니버스 프레임의 날짜는 종목들 날짜의 합집합이라, ffill 하면 그 날 행이 없는 종목에
    # 전날 종가가 복사된 '보합일' 이 끼어 RSI·MACD 가 하루 더 진행되고, 점수 가격은 전 세션
    # 값인데 스캔 날짜로 표시됐다 (ISSUES '수집기가 페어·신호 사전계산에 ffill 프레임을 쓴다').
    # 수집기는 이제 `fill=False` 로 읽는다. ffill 된 프레임을 넘기는 호출자는 그 복사본까지
    # 관측치로 읽힌다 — 되돌릴 수 없으므로 넘기지 않는다.
    close = close_df[valid]

    if volume_df is not None and not volume_df.empty:
        vcols = [c for c in valid if c in volume_df.columns]
        vol   = volume_df.sort_index().reindex(close.index)[vcols]
    else:
        vol = pd.DataFrame(index=close.index)

    # '당일' = 거래량이 폭넓게 존재하는 마지막 날짜 (거래량이 없으면 종가가 폭넓게 있는 날).
    # close 는 일부 티커의 장중·부분 봉 때문에 뒤쪽이 들쭉날쭉할 수 있고,
    # 그 마지막 행을 '오늘'로 잡으면 거래량이 아직 없어 1차 필터가 전부 탈락한다.
    cover_src = vol if vol.shape[1] else close
    coverage = cover_src.notna().sum(axis=1)
    good = coverage[coverage >= max(1, int(cover_src.shape[1] * 0.5))]
    if len(good):
        asof = good.index[-1]
        close = close.loc[:asof]
        vol   = vol.loc[:asof]

    # 종목마다 자기 관측치 — 지표·거래량 모두 이 날짜들 위에서 잰다.
    own_close = {t: close[t].dropna() for t in valid}
    own_vol = {t: (vol[t].reindex(own_close[t].index) if t in vol.columns else None) for t in valid}
    scan_day = close.index[-1] if len(close.index) else None

    # ── Step 1: 1차 필터 (완화 단계 포함) — 종목마다 자기 관측치의 마지막 값 ────────
    def _tail_mean(s: pd.Series, n: int) -> float:
        # rolling(n).mean().iloc[-1] 과 같다 — 마지막 n 개가 전부 있어야 값이 있다.
        tail = s.iloc[-n:]
        return float(tail.mean()) if len(tail) == n and bool(tail.notna().all()) else float("nan")

    def _stat(fn) -> pd.Series:
        return pd.Series({t: fn(t) for t in valid}, index=valid, dtype=float)

    last   = _stat(lambda t: float(own_close[t].iloc[-1]) if len(own_close[t]) else float("nan"))
    sma20  = _stat(lambda t: _tail_mean(own_close[t], 20))
    sma50  = _stat(lambda t: _tail_mean(own_close[t], 50))
    sma100 = _stat(lambda t: _tail_mean(own_close[t], 100))
    sma200 = _stat(lambda t: _tail_mean(own_close[t], 200))

    if vol.shape[1]:
        vol_today = _stat(lambda t: float(own_vol[t].iloc[-1])
                          if own_vol[t] is not None and len(own_vol[t]) else float("nan"))
        vsma20    = _stat(lambda t: _tail_mean(own_vol[t], 20) if own_vol[t] is not None else float("nan"))
    else:
        vol_today = pd.Series(index=valid, dtype=float)
        vsma20    = pd.Series(index=valid, dtype=float)

    # 목록(매수·매도 후보)에는 스캔 날짜에 실제로 거래된 종목만 올린다. 자기 데이터가 그 전에
    # 끝난 종목(거래정지·수집 구멍)의 점수는 전 세션 값이라, 목록의 '스캔 날짜 종가 기준'
    # 표지와 맞지 않는다. 그 종목의 점수는 `scores` 에 남고 상세(`/signal-score`)가 그 종목의
    # 실제 기준일을 적는다 (routers/signals._scan_score_as_of).
    current = [t for t in valid if len(own_close[t]) and own_close[t].index[-1] == scan_day]
    if len(current) < len(valid):
        logger.info("스캔 날짜(%s)에 관측치가 없는 종목 %d개는 후보 목록에서 뺀다: %s",
                    scan_day, len(valid) - len(current),
                    [t for t in valid if t not in set(current)][:10])

    early = _is_us_early_close_scan(scan_day, current)
    if early:
        logger.info("스캔 날짜 %s 는 미국 조기 폐장일 — 1차 필터의 거래량 조건을 보지 않는다", scan_day)
    long_cands, long_level, long_note = _step1_with_relaxation(
        "long", current, top_n, last, sma20, sma50, sma100, sma200, vol_today, vsma20, skip_volume=early)
    short_cands, short_level, short_note = _step1_with_relaxation(
        "short", current, top_n, last, sma20, sma50, sma100, sma200, vol_today, vsma20, skip_volume=early)

    # ── Step 2: 스코어링 ────────────────────────────────────────────────────
    def _score(ticker: str, side: str) -> "dict | None":
        return _score_ticker_side(ticker, own_close[ticker], own_vol[ticker], side, min_history)

    longs  = [r for r in (_score(t, "long")  for t in long_cands)  if r]
    shorts = [r for r in (_score(t, "short") for t in short_cands) if r]
    longs.sort(key=lambda r: r["score"], reverse=True)
    shorts.sort(key=lambda r: r["score"], reverse=True)

    as_of = close.index[-1]
    out = {
        "long_picks":  longs[:top_n],
        "short_picks": shorts[:top_n],
        "scanned":     len(valid),
        "as_of":       as_of.strftime("%Y-%m-%d") if hasattr(as_of, "strftime") else str(as_of),
        "long_filter_level":  long_level,
        "long_filter_note":   long_note,
        "short_filter_level": short_level,
        "short_filter_note":  short_note,
        "early_close_session": early,
    }
    if score_all:
        # 위 picks 와 **같은 `close` · `vol`** 을 넘긴다 — 그래서 목록에 오른 종목은
        # 상세 점수가 목록 점수와 정확히 같다. 다른 프레임을 다시 읽어 계산하면
        # 그 순간 두 숫자가 또 갈린다.
        scores: dict = {}
        for t in valid:
            r = score_ticker_both_sides(t, own_close[t], own_vol[t], min_history=min_history)
            if not r.get("insufficient_history"):
                scores[t] = r
        out["scores"] = scores
    return out


def score_ticker_both_sides(
    ticker: str,
    close: pd.Series,
    volume: "pd.Series | None",
    min_history: int = 210,
) -> dict:
    """검색된 임의의 단일 종목의 매수/매도 참고 점수.

    Signal Scan 상위 top_n 리스트에 없는 종목(비 S&P500 포함)도 검색하면 볼 수 있게
    한다. 1차 필터(추세·가격) 통과 여부와 무관하게 점수를 계산해 반환하고,
    `*_filter_pass` 로 오늘 실제로 1차 필터를 통과했을지도 함께 알려준다.
    """
    c = close.dropna()
    if len(c) < min_history:
        return {
            "ticker": ticker, "price": None, "insufficient_history": True,
            "long": None, "long_filter_pass": False,
            "short": None, "short_filter_pass": False,
        }

    price  = float(c.iloc[-1])
    sma20  = float(c.rolling(20).mean().iloc[-1])
    sma50  = float(c.rolling(50).mean().iloc[-1])
    sma100 = float(c.rolling(100).mean().iloc[-1])
    sma200 = float(c.rolling(200).mean().iloc[-1])

    return {
        "ticker": ticker,
        "price": round(price, 2),
        "insufficient_history": False,
        "long":              _score_ticker_side(ticker, close, volume, "long", min_history),
        "long_filter_pass":  price > sma100 and sma20 > sma50,
        "short":             _score_ticker_side(ticker, close, volume, "short", min_history),
        "short_filter_pass": price < sma200 and sma20 < sma50,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 10. 기술적 차트 상세 (볼린저 밴드 + 저항선 + 키포인트)
# ══════════════════════════════════════════════════════════════════════════════

def technical_chart_detail(
    price: pd.Series,
    window: int = 20,
    n_std: float = 2.0,
    resistance_lookback: int = 55,
    ohlc_df: "pd.DataFrame | None" = None,
) -> dict:
    """
    가격(Close) + OHLC + 볼린저밴드 + 이동평균(5/30/60/120) + z-score 시계열 + 키포인트 반환.
    ohlc_df: Open/High/Low/Close 컬럼 포함 DataFrame (있을 때만 캔들용 open/high/low 반환)
    """
    price = price.dropna()

    # ohlc_df 인덱스 timezone 정규화
    if ohlc_df is not None:
        ohlc_df = ohlc_df.copy()
        if hasattr(ohlc_df.index, "tz") and ohlc_df.index.tz is not None:
            ohlc_df.index = ohlc_df.index.tz_localize(None)
        if hasattr(price.index, "tz") and price.index.tz is not None:
            price.index = price.index.tz_localize(None)

    mr = mean_reversion_signal(price, window=window, n_std=n_std)
    resistance = price.rolling(resistance_lookback).max().shift(1)

    mid, upper, lower, zscore = mr["mid_band"], mr["upper_band"], mr["lower_band"], mr["zscore"]

    ma5   = price.rolling(5).mean()
    ma30  = price.rolling(30).mean()
    ma60  = price.rolling(60).mean()
    ma120 = price.rolling(120).mean()

    # 행마다 `.iloc`·`.loc` 로 꺼내면 3년치(약 750행 × 열 13개)에 0.2초가 들었다 (2026-12-04 실측 —
    # 기술 차트 요청의 계산 시간 대부분). 열을 한 번에 파이썬 float 목록으로 꺼낸 뒤 같은 규칙을 적용한다 —
    # 값·반올림·None 판정은 그대로다 (float(np.float64) 는 같은 값이고, `v != v` 는 pd.isna 와 같은 NaN 판정).
    n = len(price)
    dates = [d.strftime("%Y-%m-%d") for d in price.index]

    def _vals(s: pd.Series) -> list:
        return s.to_numpy(dtype=float).tolist()

    p_vals = _vals(price)
    u_vals, l_vals, r_vals = _vals(upper), _vals(lower), _vals(resistance)

    # 키포인트: 밴드 이탈 전환 순간 + 저항선 돌파 순간
    points: list[dict] = []
    prev_state = None
    for i in range(n):
        p = p_vals[i]
        u, l = u_vals[i], l_vals[i]
        if u != u or l != l:
            continue
        state = "above" if p > u else "below" if p < l else "inside"
        if prev_state is not None and state != prev_state:
            if state == "above":
                points.append({"date": dates[i], "price": round(p, 2), "type": "BAND_BREAK_UP"})
            elif state == "below":
                points.append({"date": dates[i], "price": round(p, 2), "type": "BAND_BREAK_DOWN"})
        r = r_vals[i]
        if r == r and p > r and i > 0 and p_vals[i - 1] <= r:
            points.append({"date": dates[i], "price": round(p, 2), "type": "RESISTANCE_BREAK"})
        prev_state = state

    def _rcol(s: pd.Series, nd: int = 2) -> list:
        return [None if v != v else round(v, nd) for v in _vals(s)]

    # 캔들 값 — 그 날짜의 행 값 (없는 날·NaN 은 None — 예전 `ohlc_df.loc[date, col]` 의 KeyError·isna 판정과 같다).
    def _ohlc_col(col: str) -> list:
        if ohlc_df is None:
            return [None] * n
        return _rcol(ohlc_df[col].reindex(price.index))

    o_col, h_col, lo_col = _ohlc_col("Open"), _ohlc_col("High"), _ohlc_col("Low")
    mid_c, up_c, low_c, z_c = _rcol(mid), _rcol(upper), _rcol(lower), _rcol(zscore, 3)
    ma5_c, ma30_c, ma60_c, ma120_c = _rcol(ma5), _rcol(ma30), _rcol(ma60), _rcol(ma120)
    res_c = _rcol(resistance)

    series = []
    for i in range(n):
        series.append({
            "date":       dates[i],
            # OHLC 가 없으면 **없다고 내보낸다.** 예전에는 `or close` 로 종가를
            # 채워서, 시가·고가·저가를 모르는 날이 **도지 캔들**(범위 0)로
            # 그려졌다 — "그날 하루 종일 한 가격이었다" 는 관측처럼 보인다.
            #
            # `ohlc_df` 가 None 이 되는 경로가 실제로 있다: 라우터가
            # `_fetch_ohlc` 실패 시 DB 종가로만 진행한다(`signals.py:649-659`).
            # 그러면 **전 구간이 도지**가 된다.
            #
            # 프론트는 이미 null 을 정직하게 다룬다 — `BollingerChart` 가
            # `p.open ?? p.price` 로 선을 그리고, 툴팁은 `p.open != null &&` 로
            # O/H/L 줄을 아예 빼고, y축 범위 계산도 null 을 건너뛴다. `or close`
            # 가 그 정직함을 무력화하고 있었다.
            #
            # `or` 가 아니라 None 검사를 쓴다 — `0.0` 도 falsy 라 같이 삼켜진다.
            "open":       o_col[i],
            "high":       h_col[i],
            "low":        lo_col[i],
            "price":      round(p_vals[i], 2),
            "mid":        mid_c[i],
            "upper":      up_c[i],
            "lower":      low_c[i],
            "zscore":     z_c[i],
            "ma5":        ma5_c[i],
            "ma30":       ma30_c[i],
            "ma60":       ma60_c[i],
            "ma120":      ma120_c[i],
            "resistance": res_c[i],
        })

    current_z = mr["current_z"]
    bias = "LONG" if current_z <= -1.0 else "SHORT" if current_z >= 1.0 else "NEUTRAL"

    return {
        "series":         series,
        "key_points":     points,
        "current_z":      round(float(current_z), 3),
        "current_signal": mr["current_signal"],   # _signal_at 이 이미 None 으로 정규화한다
        "bias":           bias,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 11. 페어 트레이딩 자동 탐색 상세 (비교차트 + 스프레드)
# ══════════════════════════════════════════════════════════════════════════════

# 페어 결과의 모양이 바뀌면 올린다 — 사전 계산(25시간)·라우터 메모리 캐시(10분)의 옛 결과를
# 읽지 않게. v2 (2026-11-27, ISSUES Q-13 운영자 결정): 같은 섹터 우선 · 다른 섹터 표시.
# 그 전 결과는 섹터와 무관하게 상관 순이라 삼성전자의 1위가 다른 업종일 수 있었다.
# v3 (2026-11-30): `sector_basis` 에 섹터를 **모르는** 후보 수(unknown_available · unknown_filled).
# v2 결과는 모르는 것과 다른 것을 한 칸에 셌다 — 화면이 '같은 섹터 종목이 없다' 고 단정했다.
PAIRS_CACHE_VERSION = "v3"


def pairs_precomputed_key(ticker: str, threshold_pct: float = 5.0, top_n: int = 5) -> str:
    """수집기(`scheduler._precompute_pairs`)가 쓰고 라우터(`/pairs-auto`)가 읽는 키 — 한 곳에서 만든다.
    시장은 티커가 담는다 (005930.KS · AAPL)."""
    return f"pairs_precomputed::{PAIRS_CACHE_VERSION}::{ticker}::{float(threshold_pct)}::{int(top_n)}"


# 섹터를 모른다는 표기들. 'Unknown' 은 라우터가 섹터 배지를 그리지 않는 값이고 'Other' 는
# sector_lookup 의 옛 채움값이다 — 둘 다 '같은 섹터' 의 근거가 될 수 없다.
_NO_SECTOR = {"unknown", "other", "n/a", "none", "null", "기타", "미분류"}


def sector_key(label) -> "str | None":
    """섹터 비교용 키 (GICS 로 접는다 — 야후 'Consumer Cyclical' = GICS 'Consumer Discretionary').
    모르면 None. 표시 문구는 원문을 그대로 쓰고, **같은 섹터인가** 만 이 키로 판단한다."""
    from backend.services.sector_lookup import normalize_sector
    s = normalize_sector(label if isinstance(label, str) else None)
    if s is None or s.strip().lower() in _NO_SECTOR:
        return None
    return s


def pair_sectors(tickers: list[str], market: str, *, max_fetch: int = 0) -> dict[str, str]:
    """페어 후보들의 섹터 {티커: 표기}. 모르는 티커는 키가 없다.

    출처는 두 공용 캐시의 합이다 (사용자 데이터 아님 — sector_lookup 의 주석):
      · `sector_lookup.sector_map` 의 시장별 일괄 표 (GICS 표기). 미국은 S&P500 구성표 한 번으로
        채워지고, 한국은 네이버 업종으로 한 번에 채운다(수집기가 부를 때 — `max_fetch` > 0). 둘 다에 없는 종목은 단건 조회를 `max_fetch` 개씩.
      · `/pairs-auto` 의 단건 캐시 `sector_info::{티커}` (야후·FMP 원문 표기). 미국은 화면의 배지와 같은
        값이라 겹치면 이쪽을 쓴다 (야후·FMP·위키피디아 GICS 는 `sector_key` 로 같은 체계로 접힌다).
        **한국은 일괄 표(네이버 업종)가 이긴다** — 단건(야후) 값은 표에 없는 종목만 채운다. 두 체계를 섞으면
        같은 업종이 다른 섹터가 됐다 (검토 2026-11-30: 네이버로는 SK하이닉스·SK스퀘어 모두 Technology 인데
        7일 남은 야후 'Financial Services' 가 SK스퀘어를 덮었다). 배포 전에 쌓인 야후 값도 이 규칙으로 못 이긴다.
    요청 경로는 `max_fetch=0`(캐시만) — 후보 200개를 그 자리에서 조회하면 60초 안에 끝나지 않는다.
    """
    tickers = list(dict.fromkeys(t for t in tickers if t))
    out: dict[str, str] = {}
    if not tickers:
        return out
    try:
        from backend.services.sector_lookup import sector_map
        out.update({t: s for t, s in sector_map(tickers, market, max_fetch=max_fetch).items()
                    if sector_key(s)})
    except Exception:
        logger.warning("페어 후보 섹터 표를 읽지 못했다 (%s) — 모르는 섹터는 '다른 섹터' 로 둔다",
                       market, exc_info=True)
    try:
        from backend.db.market_cache import get_common_entries
        entries = get_common_entries([f"sector_info::{t}" for t in tickers])
        if entries is None:
            logger.warning("페어 후보 섹터 단건 캐시를 읽지 못했다 (%s)", market)
        else:
            table_wins = market == "KR"
            for k, (v, _ttl) in entries.items():
                t = k.split("::", 1)[1]
                if not sector_key(v):
                    continue
                if table_wins and t in out:
                    continue
                out[t] = str(v)
    except Exception:
        logger.warning("페어 후보 섹터 단건 캐시 조회 실패 (%s)", market, exc_info=True)
    return out


def pairs_input_fingerprint(
    ticker_a: str,
    close_df: pd.DataFrame,
    candidates: list[str],
    sectors: "dict[str, str] | None" = None,
    threshold_pct: float = 5.0,
    top_n: int = 5,
) -> "str | None":
    """`pairs_auto_detail` 의 입력 지문 — **창 전체**의 가격 · 후보 · 섹터 · 파라미터.

    수집기는 지문이 같으면 다시 계산하지 않는다. 차트의 마지막 점만 보면 수정주가 교체
    (`save_prices_to_db(replace_tickers=)` — 배당·분할 뒤 5년치를 통째로 바꾼다)를 놓친다: 과거
    종가가 바뀌어도 마지막 종가는 그대로라 옛 차트·스프레드·상관이 25시간 나갔다 (검토 2026-11-27,
    재현: 30일 전까지 ×0.9 → 차트 211점이 다시 계산한 값과 달랐는데 '최신' 판정).
    후보 순서는 결과에 영향이 없으므로 정렬해 넣는다 (한국 유니버스는 시총 순이라 날마다 바뀐다).
    """
    import hashlib
    import json

    if ticker_a not in close_df.columns:
        return None
    pool = sorted({t for t in candidates if t in close_df.columns and t != ticker_a})
    frame = close_df[[ticker_a] + pool]
    meta = [PAIRS_CACHE_VERSION, ticker_a, pool, float(threshold_pct), int(top_n),
            None if sectors is None else {t: sectors.get(t) for t in [ticker_a] + pool}]
    h = hashlib.sha1(json.dumps(meta, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"))
    h.update(pd.util.hash_pandas_object(frame, index=True).to_numpy().tobytes())
    return h.hexdigest()


def pairs_auto_detail(
    ticker_a: str,
    close_df: pd.DataFrame,
    candidates: list[str],
    threshold_pct: float = 5.0,
    top_n: int = 5,
    sectors: "dict[str, str] | None" = None,
) -> dict:
    """
    ticker_a와 가장 유사한 종목을 close_df(이미 캐시된 가격) 내에서 탐색하고,
    두 종목의 실제 가격 비교 + 스프레드(%) + 임계치 초과 구간을 반환.

    스프레드는 표시 구간 첫날에 고정 인덱싱하지 않고, 가격비(A/B)의 60일 롤링
    평균 대비 괴리율로 계산한다. 첫날 기준으로 고정하면 아주 예전(예: 2년 전)의
    일회성 괴리가 그 날짜 이후 모든 스프레드 값에 영구히 더해져, 실제로는 두
    종목이 다시 같은 방향으로 움직이고 있어도 격차가 좁혀지지 않고 계속 벌어지는
    것처럼 보인다. 롤링 평균은 시간이 지나며 같이 움직이므로 오래된 괴리는
    자연히 창 밖으로 밀려나 스프레드가 0 근방에서 다시 진동할 수 있다.

    `correlation` 은 **수익률(일간 변화율) 상관**이다. 여기서 고른 페어는 곧바로
    `pairs_trading_signal` 로 들어가고 그 게이트가 보는 값이 정확히 이것이므로
    (`min_correlation=0.70`), 탐색도 같은 값으로 정렬해야 한다. 다른 값으로
    고르면 시스템이 자기가 고른 1위 페어에 자기가 `낮은 상관계수 경고` 를 띄운다.
    부호를 그대로 쓴다 — `abs()` 로 정렬하면 강한 역상관(예: -0.40)이 1위가 되고,
    게이트는 `-0.40 >= 0.70` 이 거짓이라 그 페어를 반드시 거부한다.

    남은 불일치: 이 함수는 `/pairs/auto` 의 2년 프레임에서 상관을 재고, 게이트는
    `/pairs` 의 기본 1년 프레임에서 다시 잰다. 창이 달라 값도 조금 다르다
    (실측: 같은 60종목 풀에서 1위가 바뀌는 종목 5/29). 창을 맞추는 것은
    라우터의 `period` 기본값 문제라 여기서 건드리지 않는다.

    `sectors`({티커: 섹터 표기}, `pair_sectors`)를 주면 **같은 섹터를 먼저** 고른다 (ISSUES Q-13,
    운영자 결정 2026-11-27). 기준 종목과 같은 섹터의 후보(위 조건 — 공통 60일 · 상관 계산 가능 — 을
    통과한 것)를 상관 순으로 top_n 까지 채우고, 모자라면 다른 섹터 후보로 채운다. 섹터를 모르는
    후보는 '같다' 고 할 근거가 없어 다른 섹터 쪽이다. 기준 종목의 섹터를 모르면 전부 다른 섹터 쪽 —
    `sector_basis.base` 가 None 이라 화면이 '섹터 미확인' 이라고 말한다. 매치마다 `sector`(표기,
    모르면 'Unknown')와 `same_sector` 를 싣는다. `sectors` 가 None 이면 예전처럼 상관 순만.
    """
    SPREAD_WINDOW = 60  # 페어 트레이딩 기본 lookback(pairs_trading_signal)과 동일한 관례

    pool = [t for t in candidates if t in close_df.columns and t != ticker_a]
    if ticker_a not in close_df.columns or not pool:
        return {"matches": [], "best": None}

    price_a = close_df[ticker_a].dropna()
    ret_a = price_a.pct_change()

    scored = []
    for t in pool:
        price_b = close_df[t].dropna()
        common = price_a.index.intersection(price_b.index)
        if len(common) < 60:
            continue
        # 게이트(`pairs_trading_signal`)와 같은 계산: 각 종목의 결측을 뺀 뒤
        # 일간 변화율을 내고, pandas 가 공통 날짜로 정렬해 상관을 낸다.
        sim = float(ret_a.corr(price_b.pct_change()))
        if sim != sim:
            continue
        scored.append((t, sim, common))

    if not scored:
        return {"matches": [], "best": None}

    scored.sort(key=lambda x: x[1], reverse=True)
    sector_basis = None
    if sectors is not None:
        base_key = sector_key(sectors.get(ticker_a))
        same_flag = {s[0]: base_key is not None and sector_key(sectors.get(s[0])) == base_key
                     for s in scored}
        same = [s for s in scored if same_flag[s[0]]]
        other = [s for s in scored if not same_flag[s[0]]]
        chosen = same[:top_n] + other[:max(0, top_n - len(same))]
        same_set = {s[0] for s in same}
        matches = [{"ticker": t, "correlation": round(c, 4),
                    "sector": sectors.get(t) if sector_key(sectors.get(t)) else "Unknown",
                    "same_sector": t in same_set}
                   for t, c, _ in chosen]
        # 섹터를 **모르는** 후보는 '다른 섹터' 와 다른 사실이다 — 실은 같은 섹터일 수 있다. 따로 센다.
        # 화면은 이 수가 있으면 '같은 섹터 종목이 없다' 고 단정하지 않는다 (pairsSector.ts).
        unknown = {s[0] for s in scored if sector_key(sectors.get(s[0])) is None}
        sector_basis = {
            "base":              sectors.get(ticker_a) if base_key else None,
            "same_available":    len(same),       # 조건을 통과한 같은 섹터 후보 수
            "other_filled":      sum(1 for m in matches if not m["same_sector"]),
            "unknown_available": len(unknown),    # 조건을 통과했는데 섹터를 모르는 후보 수
            "unknown_filled":    sum(1 for m in matches if m["ticker"] in unknown),
        }
        if base_key is None:
            logger.info("페어 기준 종목 %s 의 섹터를 모른다 — 섹터 구분 없이 상관 순", ticker_a)
    else:
        chosen = scored[:top_n]
        matches = [{"ticker": t, "correlation": round(c, 4)} for t, c, _ in chosen]

    best_ticker = chosen[0][0]

    # 상위 top_n 페어 각각의 차트 데이터 계산 (실제 주가 + 롤링 기준 스프레드)
    all_charts: dict = {}
    all_breaches: dict = {}

    for pair_ticker, _, pair_common in chosen:
        pa = price_a.loc[pair_common]
        pb = close_df[pair_ticker].loc[pair_common]
        # 이력이 짧은 페어(최소 60일 보장선 근처)도 워밍업 구간에 전체를 다 뺏기지
        # 않도록, 표시 구간 길이에 맞춰 window 를 줄인다. 통상(2년치, ~500행)엔 60 그대로.
        window    = max(10, min(SPREAD_WINDOW, len(pair_common) // 3))
        ratio     = pa / pb
        ratio_ref = ratio.rolling(window).mean()   # '최근 정상 상태' — 시간에 따라 같이 이동
        spread_pct = (ratio / ratio_ref - 1.0) * 100

        # 롤링 평균이 아직 다 차지 않은 워밍업 구간(첫 window-1일)은 NaN —
        # 그 구간은 표시하지 않는다 (그래프에 무의미한 값이나 null 을 보내지 않는다).
        valid = spread_pct.notna().to_numpy()
        valid_dates = spread_pct.index[valid]

        # 날짜마다 `.loc` 로 꺼내지 않고 열을 한 번에 꺼낸다 — 같은 값이다 (pa·pb·spread_pct 는 같은
        # 날짜 인덱스 `pair_common`). 페어 5개 × 약 500일의 `.loc` 가 이 함수 계산 시간의 대부분이었다
        # (2026-12-04 실측).
        a_vals = pa.to_numpy(dtype=float)[valid].tolist()           # 실제 주가
        b_vals = pb.to_numpy(dtype=float)[valid].tolist()           # 실제 주가
        s_vals = spread_pct.to_numpy(dtype=float)[valid].tolist()   # 가격비의 60일 롤링평균 대비 괴리율(%)

        pair_chart: list[dict] = []
        pair_breaches: list[dict] = []
        prev_outside = False
        for date, a_v, b_v, s_v in zip(valid_dates, a_vals, b_vals, s_vals):
            d_str = date.strftime("%Y-%m-%d")
            pair_chart.append({"date": d_str, "a": round(a_v, 2), "b": round(b_v, 2), "spread": round(s_v, 2)})
            curr_outside = abs(s_v) > threshold_pct
            if curr_outside and not prev_outside:
                pair_breaches.append({"date": d_str, "spread": round(s_v, 2)})
            prev_outside = curr_outside

        all_charts[pair_ticker] = pair_chart
        all_breaches[pair_ticker] = pair_breaches

    out = {
        "matches":       matches,
        "best":          {"ticker": best_ticker, "correlation": round(chosen[0][1], 4)},
        "charts":        all_charts,
        "all_breaches":  all_breaches,
        # backward-compat: best 페어 데이터를 최상위에도 노출
        "chart":         all_charts.get(best_ticker, []),
        "breaches":      all_breaches.get(best_ticker, []),
        "threshold_pct": threshold_pct,
        # 입력 지문 — 수집기가 '그대로인가' 를 창 전체로 판단한다 (pairs_input_fingerprint)
        "input_fp":      pairs_input_fingerprint(ticker_a, close_df, candidates, sectors,
                                                 threshold_pct, top_n),
    }
    if sector_basis is not None:
        out["sector_basis"] = sector_basis
    return out


# ══════════════════════════════════════════════════════════════════════════════
# 5-b. K-Means 기반 시장 국면 분류 (상승 / 횡보 / 하락 / 과열)
# ══════════════════════════════════════════════════════════════════════════════

# 국면 라벨 — 프론트엔드와 공유하는 고정 문자열
REGIME_UPTREND    = "Uptrend"
REGIME_SIDEWAYS   = "Sideways"
REGIME_DOWNTREND  = "Downtrend"
REGIME_OVERHEATED = "Overheated"

_KMEANS_FEATURES = [
    "disparity20",   # 종가 / MA20        — 추세 대비 위치
    "slope_ma5",     # MA5 5일 변화율      — 단기 추세 방향
    "vol_ratio",     # 거래량 / 20일 평균  — 참여 강도
    "atr_ratio",     # ATR14 / 종가        — 변동성 수준
]
# 시점 간 순서를 반영하기 위한 지연 피처 (5일 평균) — K-Means 는 순서를 모르므로
# 직전 구간의 상태를 함께 넣어 하루짜리 노이즈로 국면이 튀는 것을 막는다.
_LAG_FEATURES = [f"{c}_lag5" for c in _KMEANS_FEATURES]


# ══════════════════════════════════════════════════════════════════════════════
# 5-c. 카우프만 효율성 비율(ER) 기반 국면 판단
# ══════════════════════════════════════════════════════════════════════════════

REGIME_BULL     = "Bull"
REGIME_BEAR     = "Bear"
# 횡보는 위(REGIME_SIDEWAYS)와 동일한 문자열을 재사용한다.

ER_DEFAULT_WINDOW    = 20     # 약 1개월 거래일 — 국면 판단에 적당한 평활 수준
ER_DEFAULT_THRESHOLD = 0.30   # 사용자 지정 기본 임계값


def efficiency_ratio(price: pd.Series, window: int = ER_DEFAULT_WINDOW) -> pd.Series:
    """카우프만 효율성 비율.

        ER = |기간 내 순변동| / 기간 내 일별 절대변동의 합

    분자는 시작점→끝점의 직선 거리, 분모는 실제로 이동한 총 경로다.
    한 방향으로 곧게 가면 두 값이 같아져 ER→1, 위아래로 요동치며 제자리면 ER→0.
    즉 '추세의 강도'가 아니라 **'움직임의 방향성(효율)'**을 재는 지표다.

    분모가 0인 구간(가격이 전혀 안 움직인 날들)은 방향성을 정의할 수 없으므로 0 으로 둔다.
    """
    p = price.astype(float)
    net   = (p - p.shift(window)).abs()               # 순변동 (직선 거리)
    path  = p.diff().abs().rolling(window).sum()      # 총 경로 (실제 이동거리)
    er = net / path.replace(0.0, np.nan)
    return er.fillna(0.0).clip(0.0, 1.0)



def _backdate_trend_starts(
    price: pd.Series, labels: pd.Series, window: int,
) -> pd.Series:
    """감지된 추세 구간을 실제 시작점(직전 저점/고점)까지 소급한다.

    ER 은 후행 지표라 추세가 확인되는 시점이 실제 시작보다 늦다.
    Bull 이 처음 확인된 날에서 최대 window 만큼 거슬러 올라가 **최저가 지점**을
    찾고, 그 사이 '횡보'로 찍혀 있던 날들을 Bull 로 다시 칠한다.
    (Bear 는 최고가 지점 기준.)

    미래 데이터를 쓰지 않는다 — 이미 지나간 구간을 되돌아보며 라벨을 고칠 뿐이라
    과거 시점의 판단을 앞당겨 왜곡하는 look-ahead 가 아니다.
    다만 **오늘 라벨은 여전히 후행**이다(소급할 미래가 없으므로). 이는 어떤
    추세 지표에서도 피할 수 없는 한계다.
    """
    out = labels.copy()
    vals = price.values
    arr  = labels.values
    n = len(arr)

    i = 0
    while i < n:
        lab = arr[i]
        if lab == REGIME_SIDEWAYS:
            i += 1
            continue
        # 추세 구간의 끝 찾기
        j = i
        while j + 1 < n and arr[j + 1] == lab:
            j += 1

        # 소급 가능한 범위: 직전 횡보 구간 안, 최대 window 봉
        lo = max(0, i - window)
        k = i - 1
        while k >= lo and arr[k] == REGIME_SIDEWAYS:
            k -= 1
        seg_start = k + 1
        if seg_start >= i:
            i = j + 1
            continue

        # 전역 극점까지 무작정 거슬러 가면 횡보 구간 전체가 추세로 칠해진다.
        # 추세가 실제로 '시작된' 지점 = 확인 시점(i)에서 뒤로 걸으며 가격이
        # 단조롭게 낮아지는(Bull) / 높아지는(Bear) 동안만 인정한다.
        # 되돌림이 나오면 거기서 멈춘다 — 그 지점이 직전 스윙 저점/고점이다.
        pivot = i
        for m in range(i - 1, seg_start - 1, -1):
            better = vals[m] < vals[pivot] if lab == REGIME_BULL else vals[m] > vals[pivot]
            if better:
                pivot = m
            else:
                break
        if pivot < i:
            out.iloc[pivot:i] = lab
        i = j + 1

    return out

def detect_regime_er(
    price: pd.Series,
    window: int = ER_DEFAULT_WINDOW,
    threshold: float = ER_DEFAULT_THRESHOLD,
    backdate: bool = True,
) -> dict:
    """ER 기반 일자별 국면 분류 (상승 / 횡보 / 하락).

    판정
      ① ER < threshold                → 횡보 (방향성 없이 요동)
      ② ER ≥ threshold, 순변동 > 0    → 상승
      ③ ER ≥ threshold, 순변동 < 0    → 하락

    K-Means 방식 대비 장점: 학습·군집이 없어 결정적이고(같은 입력=같은 결과)
    종목·기간에 무관하게 임계값의 의미가 동일하다. 계산도 훨씬 가볍다.

    backdate=True (기본) — 감지된 추세를 **실제 시작점까지 소급**한다.
    ER 은 후행 창(t-window ~ t)을 쓰므로, 상승이 시작돼도 창의 대부분이 아직
    직전 횡보 구간이라 임계값을 넘기까지 수 거래일이 걸린다(실측 6거래일).
    그대로 두면 그래프에서 국면 색이 실제 전환점보다 오른쪽으로 밀려 보인다.
    """
    p = price.dropna().astype(float)
    if len(p) < window + 2:
        raise ValueError(f"ER 계산에 필요한 데이터 부족 ({len(p)}행, 최소 {window + 2}행)")

    er        = efficiency_ratio(p, window)
    net_delta = p - p.shift(window)          # 부호 있는 순변동 → 방향 결정

    labels = pd.Series(REGIME_SIDEWAYS, index=p.index, dtype=object)
    trending = er >= threshold
    labels[trending & (net_delta > 0)] = REGIME_BULL
    labels[trending & (net_delta < 0)] = REGIME_BEAR
    # 워밍업 구간(rolling 미충족)은 판단 불가 → 횡보로 두되 통계에서 빠지도록 잘라낸다
    valid = er.notna() & net_delta.notna()
    labels = labels[valid]
    er_valid = er[valid]

    if backdate and len(labels):
        labels = _backdate_trend_starts(p.loc[labels.index], labels, window)

    return {
        "regime_labels":  labels,
        "current_regime": str(labels.iloc[-1]) if len(labels) else "Unknown",
        "current_er":     round(float(er_valid.iloc[-1]), 4) if len(er_valid) else None,
        "er_series":      er_valid,
        "window":         window,
        "threshold":      threshold,
        "n_regimes":      3,
    }
