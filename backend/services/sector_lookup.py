"""
services/sector_lookup.py
─────────────────────────
티커 → GICS 섹터. 단건 조회와 **공개 출처 기반 일괄 조회**를 함께 제공한다.

여기서 중요한 것은 이 조회가 **공개 정보만 쓴다**는 점이다. 예전에는 섹터가
필요한 자리에서 `holdings`(사용자 보유)의 `sector` 컬럼을 읽어 썼는데, 그러면
같은 티커 목록을 넣어도 **사용자마다 다른 결과**가 나온다. 그것이 자본시장법이
말하는 '개별성' 이고, 개별성이 붙는 순간 그 기능은 유사투자자문이 아니라
투자자문이 된다. 섹터는 종목의 공개 속성이므로 개인 데이터에서 읽을 이유가
없다 — 이 모듈이 그 자리를 대신한다.

캐시는 `common_cache` 에 있다 (전부 사용자별이 아니다):
  `ticker_sectors:{market}`        `sector_map()` 의 일괄 표 (30일)
  `ticker_sectors:v3:KR`           한국은 판을 올렸다 — 옛 표에 네이버 업종으로 접은 값이 30일 남아 있었다
  `kr_official:dart_sectors:v1:KR` 한국 일괄 출처(Open DART 기업개황 업종)의 표 — 회사마다 30일
  `ticker_sectors_miss:{market}`   단건 조회로 못 찾은 티커 → 다시 시도할 시각 (6시간)
  `ticker_sector:{TICKER}`         단건 조회 `_fetch_one()` (7일) — 보유 등록·매수 때마다
                                   부르는 `routers/portfolio._fetch_sector` 가 이 경로다.

출처: 미국 종목(`price_source.route` 가 'fmp')은 FMP profile, 그 밖(한국·FMP 키
없음)은 yfinance `info`. FMP 의 섹터 이름은 야후와 같은 체계다 (2026-11-22 실측:
KO "Consumer Defensive", AAPL·TSM "Technology") — 아래 GICS 접기를 그대로 지난다.
일괄 표는 미국 = S&P500 구성표(위키피디아), 한국 = 금융감독원 전자공시 Open DART 기업개황의
업종 코드(KSIC) → `services/ksic_sector` 로 GICS 섹터 (`_bulk_sectors`, 수집기 경로에서 회사마다 한 번).
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# GICS 표준 명칭으로 접는다. yfinance 는 같은 섹터를 여러 이름으로 준다
# ("Financial Services" / "Financials"), 그대로 두면 섹터별 묶음이 갈라진다.
_GICS = {
    "Technology":                "Technology",
    "Information Technology":    "Technology",
    "Healthcare":                "Healthcare",
    "Health Care":               "Healthcare",
    "Financials":                "Financials",
    "Financial Services":        "Financials",
    "Financial":                 "Financials",
    "Consumer Cyclical":         "Consumer Discretionary",
    "Consumer Discretionary":    "Consumer Discretionary",
    "Consumer Defensive":        "Consumer Staples",
    "Consumer Staples":          "Consumer Staples",
    "Energy":                    "Energy",
    "Industrials":               "Industrials",
    "Basic Materials":           "Materials",
    "Materials":                 "Materials",
    "Real Estate":               "Real Estate",
    "Utilities":                 "Utilities",
    "Communication Services":    "Communication Services",
    "Telecommunication Services": "Communication Services",
}

_CACHE_KEY = "ticker_sectors:{market}"
# 한국 표는 판을 올렸다 (2026-12-08, 네이버 업종 → Open DART). 옛 표의 네이버 접기 값이 30일 동안
# 섞이지 않게 — 미국 표는 그대로 둔다 (위키피디아 구성표로 채운 것을 버릴 이유가 없다).
_CACHE_KEY_BY_MARKET = {"KR": "ticker_sectors:v3:KR"}


def _cache_key(market: str) -> str:
    return _CACHE_KEY_BY_MARKET.get(market) or _CACHE_KEY.format(market=market)
_CACHE_TTL = 30 * 86400        # 섹터는 거의 바뀌지 않는다

# 단건 조회 캐시. 찾은 섹터만 둔다 — 못 찾은 것(None)을 넣으면 일시 장애가
# 7일 동안 '미분류' 로 굳는다.
_ONE_CACHE_KEY = "ticker_sector:{ticker}"
_ONE_CACHE_TTL = 7 * 86400

# 한 요청에서 새로 조회할 티커 수 상한. yfinance `.info` 는 종목당 0.5~1초라
# (FMP profile 은 그보다 빠르지만 분당 한도를 다른 경로와 나눠 쓴다)
# 500종목을 한 번에 채우면 그대로 타임아웃이다. 조금씩 채우고, 아직 모르는
# 것은 **모른다고** 돌려준다 (0 이나 'Other' 로 위장하지 않는다 — §1.3).
_MAX_FETCH_PER_CALL = 40

# 단건 조회로 섹터를 못 찾은 티커는 이 시간 동안 다시 조회하지 않는다 (sector_map 의 음성 캐시).
# 예전에는 못 찾은 것을 기억하지 않아, 유니버스 앞쪽의 못 찾는 20종목이 수집 주기마다 같은
# 20번의 `.info` 를 쓰고 표가 영영 자라지 않았다 (검토 2026-11-27 재현: 5회 연속 같은 20종목).
# 짧게 두는 것은 일시 장애(레이트리밋)도 같은 None 이라서다 — 몇 시간 뒤엔 다시 본다.
_MISS_KEY = "ticker_sectors_miss:{market}"
_MISS_TTL = 6 * 3600

def normalize_sector(raw: str | None) -> str | None:
    """yfinance/위키 표기를 GICS 표준 명칭으로. 비었으면 None(=모름)."""
    s = (raw or "").strip()
    if not s:
        return None
    return _GICS.get(s, s)


def _fetch_sector(ticker: str) -> str:
    """yfinance로 종목 섹터 조회. 실패 시 'Other' 반환.

    옛 호출부를 위해 남겨 둔 형태다. 새 코드는 `sector_map()` 을 쓴다 —
    'Other' 는 '모름' 과 '기타 섹터' 를 같은 값으로 만든다.
    """
    return _fetch_one(ticker) or "Other"


def _fetch_one(ticker: str) -> str | None:
    """단건 조회 (캐시 7일 → 미국 FMP profile / 그 밖 yfinance). 못 구하면 None.

    실패를 삼키되 **로그는 남긴다.** 예전에는 `except Exception: return "Other"`
    라 레이트리밋에 걸려 전 종목이 'Other' 가 되어도 화면에는 '기타 섹터'
    라는 정상값으로 보였다 (§1.3(b)).
    """
    from backend.db.market_cache import get_common, save_common

    key = _ONE_CACHE_KEY.format(ticker=str(ticker).strip().upper())
    hit = get_common(key)
    if isinstance(hit, str) and hit:
        return hit

    sector = _fetch_one_uncached(ticker)
    if sector:
        save_common(key, sector, ttl_seconds=_ONE_CACHE_TTL)
    return sector


def _fetch_one_uncached(ticker: str) -> str | None:
    from backend.services.price_source import route
    if route(ticker)[0] == "fmp":
        try:
            from backend.services import fmp
            sym = route(ticker)[1]
            prof = fmp.profile(sym) or {}
            if prof.get("isEtf") or prof.get("isFund"):
                # FMP 는 ETF 에도 섹터를 붙인다 — SPY 가 "Financial Services" 다
                # (2026-11-22 실측). 운용사의 업종이지 담긴 종목의 섹터가 아니다.
                # yfinance 는 ETF 에 섹터를 주지 않았고(→ 미분류), 그 동작을 지킨다.
                logger.info("ETF·펀드는 섹터로 분류하지 않는다 (%s)", ticker)
                return None
            sector = normalize_sector(prof.get("sector"))
            if sector is None:
                logger.info("FMP profile 에 섹터가 없다 (%s)", ticker)
            return sector
        except Exception:
            logger.warning("섹터 조회 실패 (FMP, %s) — 미분류로 남긴다", ticker, exc_info=True)
            return None
    try:
        import yfinance as yf
        info = yf.Ticker(ticker).info or {}
        return normalize_sector(info.get("sector") or info.get("sectorDisp"))
    except Exception:
        logger.warning("섹터 조회 실패 (%s) — 미분류로 남긴다", ticker, exc_info=True)
        return None


def _seed_us_from_wikipedia() -> dict[str, str]:
    """S&P500 구성표의 GICS Sector 열을 통째로 읽는다. 실패하면 빈 사전.

    `trading_signals.get_sp500_universe()` 가 읽는 것과 **같은 표**다. 거기서는
    Symbol 열만 쓰는데 섹터가 같은 표에 이미 들어 있어, 종목당 yfinance 를
    부르는 대신 한 번에 500종목을 채울 수 있다.
    """
    try:
        import pandas as pd
        import requests
        from io import StringIO

        resp = requests.get(
            "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=10,
        )
        resp.raise_for_status()
        table = pd.read_html(StringIO(resp.text))[0]
        if "Symbol" not in table.columns or "GICS Sector" not in table.columns:
            logger.warning("S&P500 표에 Symbol/GICS Sector 열이 없다 — 열: %s",
                           list(table.columns)[:8])
            return {}
        out: dict[str, str] = {}
        for sym, sec in zip(table["Symbol"], table["GICS Sector"]):
            t = str(sym).strip().replace(".", "-")
            s = normalize_sector(str(sec))
            if t and s:
                out[t] = s
        logger.info("S&P500 섹터 %d종목을 위키피디아에서 채웠다", len(out))
        return out
    except Exception:
        logger.warning("S&P500 섹터 일괄 조회 실패 — 종목별 조회로 넘어간다", exc_info=True)
        return {}


# ── 한국: Open DART 기업개황 업종(KSIC) → GICS 섹터 ─────────────────────────────
#
# 예전에는 네이버 금융 업종(비공식 JSON, Referer 위장)으로 상장 전체를 한 번에 접었다. 2026-12-08 에
# 공식 출처로 바꿨다 — 금융감독원 전자공시 Open DART 의 기업개황(`company.json`) `induty_code`(KSIC)를
# `services/ksic_sector` 의 표로 GICS 11개 섹터에 접는다.
#
# 회사마다 한 번 묻는 API 라(일괄 목록이 없다) 상장 전체가 아니라 **부른 티커만**(수집기 경로 — 스캔
# 유니버스 350과 페어 후보) 채운다. 수집 호출마다 `_DART_FILL_PER_RUN` 개까지, 회사마다 30일 기억한다
# (업종은 거의 안 바뀐다). Open DART 는 하루 약 20,000건이 한도다 — 유니버스를 처음 채우는 데 350건,
# 그 뒤로는 하루 평균 십여 건이다. 020(한도 초과)을 받으면 opendart 가 자정(KST)까지 닫는다.
#
# 표(`_DART_TABLE_KEY`)는 {티커: {"induty": KSIC 코드|None, "sector": 섹터|None, "at": epoch, "why": 사유}}.
# sector 가 None 인 행도 남긴다 — KSIC 표가 일부러 정하지 않은 코드(지주회사 등)·고유번호 없음·기업개황
# 없음(013)은 '알아봤는데 모른다' 이고, 매번 다시 물으면 한도만 쓴다. 그 종목은 단건 조회(야후)가 채운다.
_DART_TABLE_KEY = "kr_official:dart_sectors:v1:KR"
_DART_TABLE_TTL = 60 * 86400        # 행마다 30일 뒤 다시 묻는다 — 표 자체는 그보다 길게 둔다
_DART_REFRESH_SEC = 30 * 86400
_DART_MISS_REFRESH_SEC = 7 * 86400  # 고유번호·기업개황이 없던 종목은 일주일 뒤 (신규 상장 직후일 수 있다)
_DART_FILL_PER_RUN = 60             # 수집 호출 한 번에 새로 묻는 회사 수 (기업개황 1건 ≈ 0.1~0.3초)
_DART_MAX_ERRORS = 5                # 연속 실패가 이만큼이면 이번 호출은 그만 묻는다

# KSIC 로는 GICS 와 어긋나는 개별 종목 — KSIC 접기 **뒤에** 덮는다. 최소한으로, 이유를 한 줄씩.
# (2026-11-30 상위 종목 대조에서 온 회사 사실이다 — 출처가 바뀌어도 회사의 업이 그대로라 유지한다.)
_KR_TICKER_OVERRIDE = {
    "140410": "Healthcare",   # 메지온 — 희귀질환 신약 개발사
    "048410": "Healthcare",   # 현대바이오 — 항바이러스 신약 개발사
    "034730": "Industrials",  # SK㈜ — 지주회사 (GICS 복합기업)
    "006120": "Industrials",  # SK디스커버리 — 지주회사 (GICS 복합기업)
    "052690": "Industrials",  # 한전기술 — 발전소 설계·엔지니어링 (GICS 건설·엔지니어링)
    "051600": "Industrials",  # 한전KPS — 발전설비 정비 (GICS 상업 서비스)
    "298020": "Materials",    # 효성티앤씨 — 스판덱스·나일론 원사 (GICS 화학)
    # 2026-12-08 라이브 대조(DART 업종 vs 네이버, GICS 기준으로 판단):
    "066570": "Consumer Discretionary",  # LG전자 — DART 264(통신장비)지만 매출 본체가 가전 (GICS 가정용 내구재)
    "377300": "Financials",   # 카카오페이 — DART 631(포털·정보매개)지만 결제 (GICS 2023: 결제 처리 → Financials)
    "055550": "Financials",   # 신한지주 — 신한은행 지주. 상호에 '금융' 이 없어 이름 규칙 밖일 수 있다
    "105560": "Financials",   # KB금융 — 국민은행 지주 (이름 규칙과 같은 결론, 영문명이 비어도 잃지 않게)
    "272210": "Industrials",  # 한화시스템 — 방산 전자·레이더 (GICS 항공우주·방위, 2026-12-09)
}


def _load_dart_table() -> "dict[str, dict] | None":
    """DART 섹터 표. 비었으면 {}, DB 를 못 읽으면 None."""
    from backend.db.market_cache import get_common_entries
    entries = get_common_entries([_DART_TABLE_KEY])
    if entries is None:
        return None
    val = (entries.get(_DART_TABLE_KEY) or ({}, None))[0]
    return dict(val) if isinstance(val, dict) else {}


def _dart_due(row, now: float) -> bool:
    if not isinstance(row, dict):
        return True
    try:
        at = float(row.get("at") or 0)
    except (TypeError, ValueError):
        return True
    span = _DART_REFRESH_SEC if row.get("induty") else _DART_MISS_REFRESH_SEC
    return now - at >= span


def _row_sector(row: dict) -> "tuple[str | None, str | None]":
    """DART 표 한 행 → (섹터, 정하지 못한 사유). 읽을 때마다 지금의 KSIC 표로 다시 접는다 — 표를 고치면
    30일 재조회를 기다리지 않고 바로 반영된다. 지주회사 코드는 금융지주 이름 규칙(`holding_company_sector`)."""
    from backend.services.ksic_sector import holding_company_sector, is_known, sector_for
    induty = row.get("induty")
    if not induty:
        return None, row.get("why") or "no_induty"
    s = sector_for(induty)
    if s:
        return s, None
    s = holding_company_sector(induty, row.get("name") or "", row.get("name_eng") or "")
    if s:
        return s, None
    return None, ("deliberate_none" if is_known(induty) else "unmapped_ksic")


def _fill_from_dart(table: dict, tickers: list[str], limit: int) -> "tuple[int, list[str]]":
    """모르는(또는 30일 지난) 티커를 Open DART 기업개황으로 채운다 → (물은 수, KSIC 표에 없는 코드들).

    키가 없거나 오늘 한도를 다 썼으면 아무것도 묻지 않고 경고만 남긴다 (opendart 가 닫는다)."""
    import time

    from backend.services import opendart
    from backend.services.ksic_sector import is_known

    now = time.time()
    todo = [t for t in dict.fromkeys(tickers)
            if str(t).upper().endswith((".KS", ".KQ")) and _dart_due(table.get(t), now)]
    if not todo:
        return 0, []
    try:
        codes = opendart.corp_codes()
    except opendart.DartError as e:          # corp_codes 는 실패를 None 으로 주지만, 키 없음은 여기로
        logger.warning("한국 섹터: Open DART 고유번호를 받지 못했다 — 이번에는 채우지 않는다: %s", e)
        return 0, []
    if not codes:
        logger.warning("한국 섹터: Open DART 고유번호 목록이 없다 (키 없음·한도·장애) — %d종목이 섹터 미확인으로 남는다",
                       len(todo))
        return 0, []

    asked, errors = 0, 0
    unmapped: list[str] = []
    for t in todo:
        if asked >= limit:
            break
        corp = opendart.corp_code_for(t, codes)
        if corp is None:
            table[t] = {"induty": None, "sector": None, "at": now, "why": "no_corp_code"}
            continue
        asked += 1
        try:
            d = opendart.company(corp)
        except opendart.DartNoData:
            table[t] = {"induty": None, "sector": None, "at": now, "why": "no_company"}
            continue
        except opendart.DartUnavailable as e:
            logger.warning("한국 섹터: Open DART 를 지금 쓸 수 없다 — 남은 %d종목은 다음에: %s",
                           len(todo) - asked, e)
            break
        except opendart.DartError as e:
            errors += 1
            logger.warning("한국 섹터: 기업개황 실패 (%s, %s): %s", t, corp, e)
            if errors >= _DART_MAX_ERRORS:
                logger.warning("한국 섹터: 기업개황이 %d번 연속 실패 — 이번 호출은 그만 묻는다", errors)
                break
            continue
        errors = 0
        induty = str(d.get("induty_code") or "").strip() or None
        row = {"induty": induty, "name": str(d.get("corp_name") or "").strip() or None,
               "name_eng": str(d.get("corp_name_eng") or "").strip() or None, "at": now}
        sector, why = _row_sector(row)
        if induty and not is_known(induty):
            unmapped.append(f"{t}={induty}")
        table[t] = {**row, "sector": sector, "why": why}
    if unmapped:
        # 섹터를 정하지 않은 KSIC 코드 — 그 종목은 단건 조회로 간다. 표(ksic_sector.KSIC_SECTOR)를 늘린다.
        logger.warning("한국 섹터: KSIC 표에 없는 업종 코드 %d개 — %s", len(unmapped), ", ".join(unmapped[:20]))
    return asked, unmapped


def _bulk_sectors(market: str, *, may_fetch: bool, tickers: "list[str] | None" = None) -> dict[str, str]:
    """일괄 출처의 {티커: 섹터}. 한국 = Open DART 기업개황 업종(KSIC → GICS). 그 밖의 시장은 빈 사전.

    `may_fetch=False`(요청 경로)면 받아 둔 표만 본다 — 출처 호출은 수집기 몫이다.
    `may_fetch=True` 면 `tickers` 중 모르는 것을 `_DART_FILL_PER_RUN` 개까지 묻고 표를 저장한다."""
    if market != "KR":
        return {}
    from backend.db.market_cache import save_common

    table = _load_dart_table()
    if table is None:
        logger.warning("한국 섹터 표(Open DART)를 읽지 못했다 — 이번에는 표 없이 답한다")
        table = {}
    if may_fetch and tickers:
        before = {k: dict(v) if isinstance(v, dict) else v for k, v in table.items()}
        asked, _unmapped = _fill_from_dart(table, list(tickers), _DART_FILL_PER_RUN)
        if table != before:
            save_common(_DART_TABLE_KEY, table, ttl_seconds=_DART_TABLE_TTL)
        if asked:
            logger.info("한국 섹터: Open DART 기업개황 %d건을 물었다 (표 %d종목)", asked, len(table))
    out: dict[str, str] = {}
    for t, row in table.items():
        if not isinstance(row, dict):
            continue
        code = str(t).upper().split(".")[0]
        s = _KR_TICKER_OVERRIDE.get(code) or normalize_sector(_row_sector(row)[0])
        if s:
            out[str(t)] = s
    return out

def _load_misses(market: str) -> dict[str, float]:
    """단건 조회로 못 찾은 티커 → 다시 시도해도 되는 시각(epoch 초). 못 읽으면 빈 사전."""
    from backend.db.market_cache import get_common
    raw = get_common(_MISS_KEY.format(market=market))
    if not isinstance(raw, dict):
        return {}
    out = {}
    for t, v in raw.items():
        try:
            out[str(t)] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def sector_map(
    tickers: list[str],
    market: str = "US",
    max_fetch: int = _MAX_FETCH_PER_CALL,
) -> dict[str, str]:
    """티커 → GICS 섹터. **모르는 티커는 키 자체가 없다.**

    'Other' 같은 채움값을 쓰지 않는 이유는 §1.3(a) 다 — '기타 섹터로 분류된
    종목' 과 '아직 조회하지 못한 종목' 은 다른 사실이고, 화면이 그 둘을 구별해
    말할 수 있어야 한다. 호출부는 키가 없는 티커를 '미분류' 로 묶는다.

    순서: 시장별 표(30일) → 일괄 출처(미국 S&P500 구성표 · 한국 Open DART 업종) → 남은 것만 단건 조회
    (한 번에 `max_fetch` 개까지). `max_fetch=0` 이면 받아 둔 것만 돌려준다 (한국 일괄 출처도 부르지 않는다).
    한국 일괄 출처는 회사마다 묻는 API 라 `tickers` 중 모르는 것만 묻는다 (`_bulk_sectors`).

    단건 조회로 못 찾은 티커는 `_MISS_TTL` 동안 건너뛴다 — 예전에는 못 찾은 것을 기억하지 않아
    유니버스 앞쪽의 못 찾는 종목들이 매번 `max_fetch` 를 다 쓰고 표가 자라지 않았다.
    """
    import time

    from backend.db.market_cache import get_common_entries, save_common

    key    = _cache_key(market)
    # 남은 수명도 읽는다 — 아래에서 수명을 다시 민다.
    entries = get_common_entries([key])
    if entries is None:
        logger.warning("섹터 표를 읽지 못했다 (%s) — 이번에는 받아 둔 표 없이 답한다", key)
        entries = {}
    cached, remaining = entries.get(key, ({}, None))
    cached = cached or {}
    if not isinstance(cached, dict):
        logger.warning("섹터 캐시가 사전이 아니다 (%s: %s) — 새로 만든다", key, type(cached).__name__)
        cached = {}

    known = dict(cached)
    # 일괄 출처가 있는 시장(한국)은 그 값이 우선이다 — 한 체계(KSIC → GICS)로 맞춘다.
    known.update(_bulk_sectors(market, may_fetch=max_fetch > 0, tickers=list(tickers)))
    missing = [t for t in tickers if t not in known]

    # 미국은 공개 구성표 한 번으로 대부분이 채워진다. 캐시가 비어 있을 때만, **수집기 경로에서만**
    # (`max_fetch > 0`). 요청 경로(max_fetch=0)에서 부르면 위키피디아가 느리거나 막혔을 때 요청마다
    # 최대 10초를 기다렸다 — 음성 캐시도 없어서 (검토 2026-11-30).
    if missing and market == "US" and not known and max_fetch > 0:
        seeded = _seed_us_from_wikipedia()
        if seeded:
            known.update(seeded)
            missing = [t for t in tickers if t not in known]

    now = time.time()
    misses = _load_misses(market) if missing and max_fetch > 0 else {}
    misses_before = dict(misses)
    todo = [t for t in missing if misses.get(t, 0.0) <= now]
    fetched = 0
    for t in todo:
        if fetched >= max_fetch:
            break
        s = _fetch_one(t)
        fetched += 1
        if s:
            known[t] = s
            misses.pop(t, None)
        else:
            misses[t] = now + _MISS_TTL

    # 바뀌었거나, (수집기 경로에서) 수명이 절반 넘게 지났으면 다시 쓴다. 바뀔 때만 쓰면 다 찬 표
    # (미국 S&P500)는 30일 뒤 조용히 사라지고 단건으로 채운 것까지 같이 잃었다.
    stale = (max_fetch > 0 and remaining is not None and remaining < _CACHE_TTL / 2)
    if known and (known != cached or stale):
        save_common(key, known, ttl_seconds=_CACHE_TTL)
    misses = {t: v for t, v in misses.items() if v > now}
    if misses != misses_before:
        save_common(_MISS_KEY.format(market=market), misses, ttl_seconds=_MISS_TTL)

    if missing and fetched < len(missing):
        logger.info("섹터 미해결 %d종목 (이번에 %d개 조회 · 최근 실패로 건너뜀 %d, market=%s) — 다음 호출에서 채운다",
                    len(missing) - fetched, fetched, len(missing) - len(todo), market)

    return {t: known[t] for t in tickers if t in known}
