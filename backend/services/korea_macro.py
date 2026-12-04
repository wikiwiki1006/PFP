"""
services/korea_macro.py
───────────────────────
한국 거시지표 수집.

미국은 FRED 하나로 끝나지만 한국은 출처를 섞어야 한다.

  · 기준금리·소비자물가·국고채·실업률 → 한국은행 ECOS (최신치가 당월/전일까지 온다)
  · 실업률 대체                → FRED (ECOS 가 실패했을 때만. OECD 경유라 두 달 늦다 —
                                2026-12-04 운영자 결정으로 ECOS 를 먼저 쓴다)
  · 환율                      → yfinance USDKRW=X (실시간에 가깝다)

한 지표가 실패해도 나머지는 살린다. 거시지표는 리포트의 배경 설명이라,
일부가 비었다고 리포트 생성을 막을 이유가 없다. 대신 **빈 값을 지어내지는
않는다** — None 으로 두고 화면·프롬프트에서 생략한다.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta
from typing import Any, Optional

import requests
from dotenv import load_dotenv
from pathlib import Path

logger = logging.getLogger(__name__)

# 다른 서비스 모듈과 같은 방식으로 .env 를 직접 읽는다. 웹 서버가 아닌 경로
# (스크립트·스케줄러)에서 임포트될 때도 키가 필요하기 때문이다.
load_dotenv(Path(__file__).parent.parent / ".env")

ECOS_KEY = os.getenv("KOREA_BANK_API_KEY", "").strip()
_ECOS = "https://ecos.bok.or.kr/api/StatisticSearch"

# ECOS 통계표·항목 코드. 실제 응답을 확인해 고정한 값이다.
_BASE_RATE = ("722Y001", "M", "0101000")   # 한국은행 기준금리
_CPI       = ("901Y009", "M", "0")         # 소비자물가지수 총지수
_Y3        = ("817Y002", "D", "010200000") # 국고채 3년
_Y10       = ("817Y002", "D", "010210000") # 국고채 10년
# 경제활동인구(901Y027) · 실업률(I61BC) · 계절조정(I28B). 통계청 발표 다음 날쯤 ECOS 에 들어온다.
# 계절조정 계열을 쓰는 이유: 옛 출처 FRED LRHUTTTTKRM156S 와 같은 계열이라 값이 이어진다
# (실측 2026-12-04: 2026-09 둘 다 2.6). 원계열은 달마다 계절 요인으로 출렁여 지표 카드에 맞지 않는다.
_UNEMP     = ("901Y027", "M", "I61BC/I28B")


def _redact_ecos(text) -> str:
    """로그에 실어도 되는 문구 — ECOS 키(URL 경로에 든다)를 지운다."""
    s = str(text)
    return s.replace(ECOS_KEY, "***") if ECOS_KEY else s


def _ecos_series(stat: str, cycle: str, item: str, months_back: int = 26) -> list[tuple[str, float]]:
    """ECOS 시계열 조회 → [(시점, 값)] 오름차순. 실패하면 빈 리스트."""
    if not ECOS_KEY:
        return []
    now = datetime.now()
    if cycle == "D":
        start = (now - timedelta(days=90)).strftime("%Y%m%d")
        end   = now.strftime("%Y%m%d")
    else:
        start = (now - timedelta(days=31 * months_back)).strftime("%Y%m")
        end   = now.strftime("%Y%m")

    url = f"{_ECOS}/{ECOS_KEY}/json/kr/1/200/{stat}/{cycle}/{start}/{end}/{item}"
    try:
        data = requests.get(url, timeout=15).json()
    except Exception as e:
        # 키가 URL **경로**에 있다 — 연결 예외 문구에 URL 이 통째로 들어 있어 그대로 찍으면 키가
        # 로그에 남는다 (2026-11-30 검토). 키 문자열을 지우고 예외 종류만 붙인다.
        logger.warning("ECOS 조회 실패 %s/%s: %s: %s", stat, item, type(e).__name__,
                       _redact_ecos(e))
        return []

    rows = (data.get("StatisticSearch") or {}).get("row") or []
    out: list[tuple[str, float]] = []
    for r in rows:
        try:
            out.append((r["TIME"], float(r["DATA_VALUE"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _last(series: list[tuple[str, float]]) -> Optional[float]:
    return series[-1][1] if series else None


def _ecos_as_of(series: list[tuple[str, float]]) -> Optional[str]:
    """ECOS 시점 문자열 → 화면용 기준 시점. 월간 '202610' → '2026-10', 일간
    '20261127' → '2026-11-27'. 모르는 모양은 None (지어내지 않는다)."""
    if not series:
        return None
    t = str(series[-1][0]).strip()
    if len(t) == 6 and t.isdigit():
        return f"{t[:4]}-{t[4:]}"
    if len(t) == 8 and t.isdigit():
        return f"{t[:4]}-{t[4:6]}-{t[6:]}"
    logger.warning("ECOS 시점 형식을 모른다: %r — 기준일 없이 나간다", t)
    return None


def _yoy_percent(series: list[tuple[str, float]]) -> Optional[float]:
    """지수 시계열의 전년 동월 대비 상승률(%). 13개월치가 있어야 계산된다."""
    if len(series) < 13:
        return None
    now, year_ago = series[-1][1], series[-13][1]
    if year_ago <= 0:
        return None
    return round((now / year_ago - 1) * 100, 2)


def _fred_unemployment() -> tuple[Optional[float], Optional[str]]:
    """한국 실업률 대체 출처 (값, 기준 월 'YYYY-MM'). ECOS 실업률을 못 받았을 때만 쓴다 —
    OECD 경유라 ECOS 보다 두 달쯤 늦지만, 기준 월이 같이 나가므로 늦은 값임이 화면에 드러난다."""
    try:
        import pandas_datareader.data as web
        df = web.DataReader("LRHUTTTTKRM156S", "fred",
                            datetime.now() - timedelta(days=400)).dropna()
        if not len(df):
            return None, None
        return round(float(df.iloc[-1, 0]), 2), df.index[-1].strftime("%Y-%m")
    except Exception as e:
        logger.warning(f"FRED 한국 실업률 조회 실패: {e}")
        return None, None


def _usdkrw() -> tuple[Optional[float], Optional[str]]:
    """원/달러 환율 (값, 기준일 'YYYY-MM-DD'). 월평균이 아니라 최근 종가라 리포트에 쓰기 적합하다."""
    try:
        import yfinance as yf
        h = yf.Ticker("USDKRW=X").history(period="5d")
        if not len(h):
            return None, None
        return round(float(h["Close"].iloc[-1]), 2), h.index[-1].strftime("%Y-%m-%d")
    except Exception as e:
        logger.warning(f"USDKRW 조회 실패: {e}")
        return None, None


def get_korea_macro(ttl: int = 3600) -> dict[str, Any]:
    """한국 거시지표 묶음. 공용 캐시(DB)를 거친다 (services/shared_cache) — 예전에는
    프로세스 메모리에만 있어 인스턴스마다 한 시간에 ECOS 4번·FRED·야후를 따로 불렀고,
    전부 실패한 묶음(source='unavailable')도 한 시간 동안 박혔다."""
    from backend.services import shared_cache

    def _fetch() -> dict[str, Any]:
        cpi_series = _ecos_series(*_CPI)
        base_series = _ecos_series(*_BASE_RATE)
        y3_series, y10_series = _ecos_series(*_Y3), _ecos_series(*_Y10)
        y3, y10 = _last(y3_series), _last(y10_series)
        unemp_series = _ecos_series(*_UNEMP, months_back=6)
        unemployment, unemployment_as_of = _last(unemp_series), _ecos_as_of(unemp_series)
        unemp_source = "ECOS"
        if unemployment is None:
            logger.warning("ECOS 한국 실업률 없음 — FRED(두 달 늦음)로 대체한다")
            unemployment, unemployment_as_of = _fred_unemployment()
            unemp_source = "FRED"
        usdkrw, usdkrw_as_of = _usdkrw()

        out: dict[str, Any] = {
            "base_rate":    _last(base_series),
            "cpi_yoy":      _yoy_percent(cpi_series),
            "cpi_index":    _last(cpi_series),
            "y3":           y3,
            "y10":          y10,
            # 장단기 금리차 — 경기 판단에 자주 쓰이므로 미리 계산해 둔다.
            "spread_10y3y": round(y10 - y3, 3) if (y10 is not None and y3 is not None) else None,
            "unemployment": unemployment,
            "usdkrw":       usdkrw,
        }
        got = sum(1 for v in out.values() if v is not None)
        if not got:
            return None           # 전부 실패 — 값으로 남기지 않는다 (2분만 기억)
        # 지표마다 언제 값인지 (QA 2026-11-30 — 화면에 기준일이 없었다). 값이 없으면 None.
        y3_at, y10_at = _ecos_as_of(y3_series), _ecos_as_of(y10_series)
        as_of = {
            "base_rate":    _ecos_as_of(base_series),
            "cpi_yoy":      _ecos_as_of(cpi_series),
            "cpi_index":    _ecos_as_of(cpi_series),
            "y3":           y3_at,
            "y10":          y10_at,
            # 두 금리 중 이른 날 — 스프레드는 둘이 다 있는 날까지만 말할 수 있다.
            "spread_10y3y": min(filter(None, [y3_at, y10_at]), default=None),
            "unemployment": unemployment_as_of,
            "usdkrw":       usdkrw_as_of,
        }
        out["as_of"] = {k: (v if out.get(k) is not None else None) for k, v in as_of.items()}
        # 실업률까지 ECOS 면 'ECOS', FRED 대체를 썼으면 'ECOS+FRED' (화면 출처 표기가 이걸 읽는다).
        out["source"] = "ECOS" if unemp_source == "ECOS" else "ECOS+FRED"
        return out

    # v2: 응답에 `as_of`(지표별 기준 시점)가 붙었다 — v1 행에는 없다.
    # v3: 실업률 출처 FRED → ECOS (2026-12-04) — v2 행에는 두 달 늦은 FRED 값이 있다.
    out = shared_cache.get_or_fetch(
        "korea_macro:v3:KR", _fetch, ttl=ttl, neg_ttl=120,
        # 일부 지표가 비었으면 10분만 둔다 — 빈칸이 한 시간 동안 박히지 않게.
        ttl_of=lambda v: ttl if all(v.get(k) is not None for k in _FIELDS) else min(ttl, 600),
        label="한국 거시지표")
    if out is None:
        return {**{k: None for k in _FIELDS}, "source": "unavailable",
                "as_of": {k: None for k in _FIELDS}}
    return dict(out)


_FIELDS = ("base_rate", "cpi_yoy", "cpi_index", "y3", "y10", "spread_10y3y",
           "unemployment", "usdkrw")


def format_for_prompt(macro: dict[str, Any]) -> str:
    """LLM 프롬프트에 넣을 문자열. 값이 없는 항목은 아예 넣지 않는다 —
    'N/A' 를 넣으면 모델이 그걸 수치처럼 인용하는 경우가 있다."""
    rows = [
        ("한국은행 기준금리", macro.get("base_rate"),    "%"),
        ("소비자물가 상승률(전년비)", macro.get("cpi_yoy"), "%"),
        ("실업률",           macro.get("unemployment"), "%"),
        ("국고채 3년",       macro.get("y3"),           "%"),
        ("국고채 10년",      macro.get("y10"),          "%"),
        ("장단기 금리차(10y-3y)", macro.get("spread_10y3y"), "%p"),
        ("원/달러 환율",     macro.get("usdkrw"),       "원"),
    ]
    lines = [f"  {label}: {value}{unit}" for label, value, unit in rows if value is not None]
    return "[한국 거시지표]\n" + "\n".join(lines) if lines else ""
