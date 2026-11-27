"""
services/kr_valuation.py
────────────────────────
한국 종목(.KS/.KQ) 밸류에이션 — PER·추정PER·PBR·EPS·BPS 는 **네이버 금융**에서 받는다.

왜 야후가 아닌가 (2026-11-27 실측, yfinance 1.4.1 `Ticker.info`):
  - 한국 종목에는 `trailingPE`·`trailingEps`·`priceToBook`·`bookValue` 키가 **아예 없다**
    (흑자 대형주도 같다 — 005930·000660·035420·373220·247540·066970 전부). 그래서 종목
    상세의 P/E 가 한국 종목 전부 N/A 였다. 대조군 AAPL 은 trailingPE 39.6 을 준다.
  - 대신 주는 `forwardPE`·`pegRatio` 는 그럴듯하지 않다 — 삼성전자 forwardPE 2.32 ·
    pegRatio 0.14, SK하이닉스 2.07 · 0.05. 퀀트 밸류 점수가 이 값으로 거의 만점이
    됐다 (report_writer 의 Q-23 도 같은 값을 걸러 내고 있었다). 한국 종목에서는 둘 다
    버리고, Forward P/E 는 네이버 추정PER(컨센서스)로 바꾼다.

네이버 `m.stock.naver.com/api/stock/{code}/integration` 의 `totalInfos` 는 화면용 문자열이다:
    {"code": "per", "key": "PER", "value": "5.64배", "valueDesc": "2026.09."}
    {"code": "eps", "value": "31,809원"} · {"code": "per", "value": "N/A"}  ← 적자
    {"code": "cnsPer", "value": "-66.99배"} · {"code": "dividendYieldRatio", "value": "3.45%"}
"N/A" 는 **모름/적자**이지 0 이 아니다 (§2.3) — None 으로 읽는다.

네이버가 실패하면 야후 info 안의 값으로 Trailing P/E 를 대신 잰다:
    시가총액 ÷ netIncomeToCommon(TTM)   — 순이익 > 0 이고 거래 통화 = 재무 통화일 때만.
야후 시가총액은 우선주를 보통주 가격으로 센다(삼성 1,166조 vs 네이버 보통주 1,049조)
라 네이버 PER 과 조금 다르다 (5.48 vs 5.64). 대체 경로라는 사실은 경고 로그로 남는다.

캐시: 프로세스 메모리 → common_cache(DB) 12시간. 실패는 값으로 캐시하지 않는다 —
프로세스 메모리에 실패 표식만 5분 두어 같은 종목을 연달아 두드리지 않게 한다.
"""
from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

_INTEGRATION_URL = "https://m.stock.naver.com/api/stock/{code}/integration"
# korea_universe 의 시총 API 와 같은 머리글 — Referer 가 없으면 네이버가 거부한다.
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 Chrome/120",
    "Referer": "https://m.stock.naver.com/",
}
_TIMEOUT = 10

_CACHE_VERSION = "v1"
_TTL = 12 * 3600
_NEG_TTL = 5 * 60
_FAILED = {"_failed": True}       # 프로세스 메모리 전용 실패 표식 — DB 에는 넣지 않는다

# 네이버 totalInfos code → (yfinance info 키, 양수만 배수로 인정하는가)
#   P/E·P/B 는 0 이하면 배수로 읽을 수 없다(적자·자본잠식) — yfinance 도 그때 키를 비운다.
#   EPS·BPS 는 음수도 측정값이다.
_FIELDS: dict[str, tuple[str, bool]] = {
    "per":    ("trailingPE", True),
    "cnsPer": ("forwardPE", True),
    "pbr":    ("priceToBook", True),
    "eps":    ("trailingEps", False),
    "bps":    ("bookValue", False),
    "cnsEps": ("forwardEps", False),
}
_DIVIDEND_CODE = "dividendYieldRatio"     # 퍼센트 문자열 "3.45%" → 3.45 (퍼센트 그대로)

_NUM = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def is_kr(sym: str) -> bool:
    return str(sym or "").upper().strip().endswith((".KS", ".KQ"))


def parse_number(text) -> Optional[float]:
    """'5.64배' · '31,809원' · '-66.99배' · '3.45%' → float. 'N/A'·'-'·'' → None.

    단위 접미사(배·원·%)와 천 단위 쉼표만 떼어 낸다. '1,049조 4,070억' 처럼 한글 자릿수가
    섞인 값은 숫자로 읽지 않는다(None) — 여기서 쓰는 항목에는 나오지 않는다.
    """
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip().replace(",", "")
    for suffix in ("배", "원", "%"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
            break
    if not _NUM.match(s):
        return None
    return float(s)


def parse_integration(payload: dict, code: str) -> dict:
    """integration 응답 → {trailingPE, forwardPE, priceToBook, trailingEps, bookValue,
    forwardEps, dividendYieldPct, asOf}. 모양이 예상과 다르면 ValueError (조용히 빈 값을
    성공으로 내지 않는다 — korea_universe 의 '0종목 수집' 사고)."""
    if not isinstance(payload, dict):
        raise ValueError(f"응답이 객체가 아니다: {type(payload).__name__}")
    got_code = str(payload.get("itemCode") or "")
    if got_code and got_code != code:
        raise ValueError(f"다른 종목의 응답이다 (요청 {code}, 응답 {got_code})")
    infos = payload.get("totalInfos")
    if not isinstance(infos, list):
        raise ValueError("totalInfos 가 없다")
    by_code = {str(it.get("code")): it for it in infos if isinstance(it, dict)}
    end_type = str(payload.get("stockEndType") or "stock").lower()
    if end_type != "stock":
        # ETF·ETN 은 PER/EPS 가 원래 없다 (실측 069500 KODEX 200: nav·fundPay 만). 응답이
        # 바뀐 게 아니라 '해당 없음' 이라는 관측이다 — 전부 None 으로 성공 처리한다.
        out = {field: None for field, _ in _FIELDS.values()}
        out.update({"dividendYieldPct": None, "asOf": None})
        return out
    if "per" not in by_code and "eps" not in by_code:
        raise ValueError(f"totalInfos 에 per/eps 가 없다 (codes={sorted(by_code)[:12]})")

    out: dict = {}
    for ncode, (field, positive_only) in _FIELDS.items():
        v = parse_number((by_code.get(ncode) or {}).get("value"))
        if v is not None and positive_only and v <= 0:
            v = None
        out[field] = v
    dy = parse_number((by_code.get(_DIVIDEND_CODE) or {}).get("value"))
    out["dividendYieldPct"] = dy if dy is not None and dy >= 0 else None
    out["asOf"] = (by_code.get("per") or {}).get("valueDesc") or None
    return out


def _cache_key(code: str) -> str:
    # 시장을 키에 넣는다 (§2.1) — 종목코드 6자리는 시장을 말해 주지 않는다.
    return f"naver_valuation:{_CACHE_VERSION}:KR:{code}"


def _http_get_json(url: str) -> dict:
    import requests
    r = requests.get(url, headers=_HEADERS, timeout=_TIMEOUT)
    r.raise_for_status()
    return r.json()


def fetch_naver_valuation(sym: str) -> Optional[dict]:
    """한국 종목 밸류에이션 (위 parse_integration 의 모양). 실패하면 None + 경고 로그."""
    from backend.db.market_cache import get_common, save_common
    from backend.services.market_data import _cache_get, _cache_put

    code = str(sym).upper().strip().split(".")[0]
    if not (len(code) == 6 and code.isalnum()):
        logger.warning("네이버 밸류에이션: 한국 종목코드가 아니다 (%s)", sym)
        return None
    key = _cache_key(code)

    hit = _cache_get(key, _TTL)
    if isinstance(hit, dict) and hit.get("_failed"):
        return None
    if isinstance(hit, dict):
        return hit
    hit = get_common(key)
    if isinstance(hit, dict) and not hit.get("_failed"):
        _cache_put(key, hit)
        return hit

    try:
        data = parse_integration(_http_get_json(_INTEGRATION_URL.format(code=code)), code)
    except Exception as e:
        logger.warning("네이버 밸류에이션 조회 실패 (%s) — %d분 동안 다시 묻지 않고 "
                       "야후 값으로 대신한다: %s", sym, _NEG_TTL // 60, e)
        _cache_put(key, _FAILED, max_age=_NEG_TTL)
        return None
    _cache_put(key, data)
    save_common(key, data, ttl_seconds=_TTL)
    return data


def _derived_trailing_pe(info: dict) -> Optional[float]:
    """야후 info 안의 값으로 Trailing P/E = 시가총액 ÷ 최근 4분기 순이익.

    netIncomeToCommon 은 TTM 이다 (삼성전자 212.87조 = 최근 네 분기 순이익의 합, 실측).
    """
    def _f(x):
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        return v if v == v else None

    mcap, ni = _f(info.get("marketCap")), _f(info.get("netIncomeToCommon"))
    cur, fin = info.get("currency"), info.get("financialCurrency")
    if mcap is None or mcap <= 0 or ni is None or ni <= 0:
        return None
    if not cur or cur != fin:
        return None
    return round(mcap / ni, 4)


def apply_kr_valuation(sym: str, info: Optional[dict]) -> dict:
    """한국 종목이면 info 의 밸류에이션 키를 네이버 값으로 바꾼 **새** 사전을 돌려준다.

    - 야후 `pegRatio`·`trailingPegRatio`·`forwardPE`·`forwardEps` 는 언제나 버린다 (위 머리말).
    - 네이버 성공: trailingPE·forwardPE·priceToBook·trailingEps·bookValue·forwardEps 를 덮는다.
      배당수익률은 info 에 없을 때만 네이버 값(퍼센트)으로 채우고, 원값은
      `naverDividendYield` 에도 싣는다 (종목 상세는 D-1 실지급 계산이 우선이다).
    - 네이버 실패: 야후가 준 trailingPE 가 있으면 두고, 없으면 시총 ÷ TTM 순이익.
    미국·그 밖 종목은 그대로 돌려준다.
    """
    info = dict(info or {})
    if not is_kr(sym):
        return info
    for k in ("pegRatio", "trailingPegRatio", "forwardPE", "forwardEps"):
        info[k] = None

    nav = fetch_naver_valuation(sym)
    if nav is not None:
        for field, _positive_only in _FIELDS.values():
            info[field] = nav.get(field)
        info["naverDividendYield"] = nav.get("dividendYieldPct")
        if info.get("dividendYield") is None and nav.get("dividendYieldPct") is not None:
            info["dividendYield"] = nav["dividendYieldPct"]
        info["valuationSource"] = "naver"
        info["valuationAsOf"] = nav.get("asOf")
        return info

    if info.get("trailingPE") is None:
        info["trailingPE"] = _derived_trailing_pe(info)
    info["valuationSource"] = "yahoo_derived" if info.get("trailingPE") is not None else None
    if info["valuationSource"] is None:
        logger.warning("한국 종목 P/E 를 구하지 못했다 (%s) — 네이버 실패 · 야후 순이익 없음/적자. "
                       "N/A 로 나간다", sym)
    return info
