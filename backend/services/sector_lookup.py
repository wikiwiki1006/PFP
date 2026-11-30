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
  `ticker_sectors_seed:{market}`   일괄 출처(한국 = 네이버 업종)의 결과 — shared_cache (7일 · 실패 1시간)
  `ticker_sectors_miss:{market}`   단건 조회로 못 찾은 티커 → 다시 시도할 시각 (6시간)
  `ticker_sector:{TICKER}`         단건 조회 `_fetch_one()` (7일) — 보유 등록·매수 때마다
                                   부르는 `routers/portfolio._fetch_sector` 가 이 경로다.

출처: 미국 종목(`price_source.route` 가 'fmp')은 FMP profile, 그 밖(한국·FMP 키
없음)은 yfinance `info`. FMP 의 섹터 이름은 야후와 같은 체계다 (2026-11-22 실측:
KO "Consumer Defensive", AAPL·TSM "Technology") — 아래 GICS 접기를 그대로 지난다.
일괄 표는 미국 = S&P500 구성표(위키피디아), 한국 = 네이버 금융 업종(`_seed_kr_from_naver`,
유니버스 시총 순위와 같은 m.stock.naver.com JSON API · 업종 79개 ≈ 90~150요청, 2~5초).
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

# 일괄 출처(한국 = 네이버 업종)의 결과. `shared_cache` 로 받는다 — 인스턴스가 여럿이어도 한 번만 받고,
# 성공 7일(새로 들어온 종목·업종 변경을 일주일에 한 번 반영), 일부만 받았으면 1시간, 실패도 1시간
# (출처가 막혀 있는 동안 수집 주기마다 ~90요청을 다시 보내지 않는다).
# v2 (2026-11-30): 에너지장비 → 산업재 · 개별 종목 보정(_NAVER_TICKER_OVERRIDE). 판을 올려야 배포 직후
# 옛 접기(7일)가 아니라 새 접기가 쓰인다.
_SEED_KEY = "ticker_sectors_seed:v2:{market}"
_SEED_TTL = 7 * 86400
_SEED_RETRY_TTL = 3600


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


# ── 한국: 네이버 금융 업종 → GICS 섹터 ─────────────────────────────────────────
#
# 한국 종목은 일괄 출처가 없어 종목마다 yfinance `.info`(0.5~1초)를 20개씩 불렀고, 350종목이
# 차는 데 몇 시간이 걸렸다 — 그동안 페어 후보 대부분이 '섹터 미확인' 이었다 (검토 2026-11-27).
# 네이버 업종(79개, 업종 이름은 WICS/GICS 의 산업 단위)은 업종마다 소속 종목을 100개씩 준다 —
# 업종 목록 1 + 업종별 1~2쪽(기타 제외, 장중엔 다시 훑기 — `_naver_industry_codes`) ≈ 90~150요청, 실측 2~5초.
# 업종 이름을 GICS 11개 섹터로 접는다. **표에 없는 업종 이름은 섹터를 정하지 않고 경고한다** —
# 네이버가 업종을 새로 만들면 그 종목들은 단건 조회로 넘어가고, 로그가 표를 늘리라고 말한다.
_NAVER_INDUSTRY_API = "https://m.stock.naver.com/api/stocks/industry"
_NAVER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120",
    "Referer": "https://m.stock.naver.com/",           # 없으면 API 가 거부한다 (korea_universe)
}
_NAVER_PAGE = 100
# '기타'(no=25, 1,500여 종목 — 스팩·ETF·분류 전 종목)는 섹터가 아니다. 받지도 않는다.
_NAVER_NO_SECTOR = {"기타"}
_NAVER_INDUSTRY_SECTOR = {
    # 정보기술
    "반도체와반도체장비": "Technology", "디스플레이장비및부품": "Technology", "디스플레이패널": "Technology",
    "전자장비와기기": "Technology", "소프트웨어": "Technology", "IT서비스": "Technology",
    "핸드셋": "Technology", "컴퓨터와주변기기": "Technology", "통신장비": "Technology",
    "사무용전자제품": "Technology",
    # 헬스케어
    "제약": "Healthcare", "생물공학": "Healthcare", "생명과학도구및서비스": "Healthcare",
    "건강관리장비와용품": "Healthcare", "건강관리기술": "Healthcare", "건강관리업체및서비스": "Healthcare",
    # 금융
    "은행": "Financials", "증권": "Financials", "손해보험": "Financials", "생명보험": "Financials",
    "카드": "Financials", "기타금융": "Financials", "창업투자": "Financials",
    # 경기소비재
    "자동차": "Consumer Discretionary", "자동차부품": "Consumer Discretionary",
    "섬유,의류,신발,호화품": "Consumer Discretionary", "레저용장비와제품": "Consumer Discretionary",
    "가정용기기와용품": "Consumer Discretionary", "가구": "Consumer Discretionary",
    "전자제품": "Consumer Discretionary", "호텔,레스토랑,레저": "Consumer Discretionary",
    "백화점과일반상점": "Consumer Discretionary", "판매업체": "Consumer Discretionary",
    "인터넷과카탈로그소매": "Consumer Discretionary", "전문소매": "Consumer Discretionary",
    "교육서비스": "Consumer Discretionary", "다각화된소비자서비스": "Consumer Discretionary",
    # 필수소비재
    "식품": "Consumer Staples", "음료": "Consumer Staples", "담배": "Consumer Staples",
    "화장품": "Consumer Staples", "가정용품": "Consumer Staples", "식품과기본식료품소매": "Consumer Staples",
    # 커뮤니케이션
    "게임엔터테인먼트": "Communication Services", "방송과엔터테인먼트": "Communication Services",
    "양방향미디어와서비스": "Communication Services", "광고": "Communication Services",
    "출판": "Communication Services", "무선통신서비스": "Communication Services",
    "다각화된통신서비스": "Communication Services",
    # 산업재
    "기계": "Industrials", "조선": "Industrials", "건설": "Industrials", "건축제품": "Industrials",
    "전기제품": "Industrials", "전기장비": "Industrials", "우주항공과국방": "Industrials",
    "복합기업": "Industrials", "운송인프라": "Industrials", "항공사": "Industrials",
    "해운사": "Industrials", "항공화물운송과물류": "Industrials", "도로와철도운송": "Industrials",
    "상업서비스와공급품": "Industrials", "무역회사와판매업체": "Industrials", "문구류": "Industrials",
    # 소재
    "화학": "Materials", "철강": "Materials", "비철금속": "Materials", "건축자재": "Materials",
    "포장재": "Materials", "종이와목재": "Materials",
    # 에너지 · 유틸리티 · 부동산. '에너지장비및서비스' 는 한국에서 풍력·태양광·연료전지 설비
    # (한화솔루션·씨에스윈드·두산퓨얼셀·비에이치아이·SK오션플랜트 …)라 GICS 로는 산업재(전기장비·기계)다 —
    # 석유 시추 서비스가 아니다 (검토 2026-11-30).
    "석유와가스": "Energy", "에너지장비및서비스": "Industrials",
    "전기유틸리티": "Utilities", "가스유틸리티": "Utilities", "복합유틸리티": "Utilities",
    "부동산": "Real Estate",
}
# 업종 분류가 GICS 와 어긋나는 개별 종목 — 업종 접기 **뒤에** 덮는다. 최소한으로, 이유를 한 줄씩.
# (검토 2026-11-30 의 상위 종목 대조. 그대로 둔 경계 사례는 그 검토 보고의 '남은 것' 에 있다.)
_NAVER_TICKER_OVERRIDE = {
    "140410": "Healthcare",   # 메지온 — 희귀질환 신약 개발사 (네이버 업종이 헬스케어 밖)
    "048410": "Healthcare",   # 현대바이오 — 항바이러스 신약 개발사
    "034730": "Industrials",  # SK㈜ — 지주회사 (GICS 복합기업)
    "006120": "Industrials",  # SK디스커버리 — 지주회사 (GICS 복합기업)
    "052690": "Industrials",  # 한전기술 — 발전소 설계·엔지니어링 (GICS 건설·엔지니어링)
    "051600": "Industrials",  # 한전KPS — 발전설비 정비 (GICS 상업 서비스)
    "298020": "Materials",    # 효성티앤씨 — 스판덱스·나일론 원사 (GICS 화학)
}
# 네이버 거래소 코드 → 야후 접미사. 코넥스 등 그 밖은 유니버스 밖이라 넣지 않는다.
_NAVER_EXCHANGE_SUFFIX = {"KS": ".KS", "KQ": ".KQ"}
_NAVER_SOSOK_SUFFIX = {"0": ".KS", "1": ".KQ"}


def _naver_json(sess, url: str, params: dict) -> dict:
    """네이버 JSON 한 번 (시험이 바꿔 끼운다). 실패는 예외로 올린다."""
    r = sess.get(url, params=params, timeout=15)
    r.raise_for_status()
    return r.json()


# 업종 안 종목 목록은 **등락률 순**이고 정렬 인자를 받지 않는다 (sortType 등 6가지 2026-11-30 실측 —
# 전부 무시). 장중에는 쪽을 넘기는 사이 순위가 움직여, 한 종목이 1·2쪽에 다 나오거나 어느 쪽에도
# 안 나온다 (실측: 반도체 175종목을 두 쪽으로 받았더니 삼성전자가 빠졌다). 그래서 모은 종목 수가
# 그 업종의 totalCount 에 닿을 때까지 처음부터 다시 훑는다 — 몇 번이면 다 모인다.
_NAVER_PASSES = 4
_NAVER_PAGE_MAX = 30


def _naver_total(d: dict) -> "int | None":
    """응답의 totalCount. 없거나 숫자가 아니거나 음수면 None (= 전체 수를 모른다)."""
    v = d.get("totalCount")
    if isinstance(v, bool):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _naver_industry_codes(sess, no, name: str) -> "tuple[set[str], bool]":
    """업종 하나의 상장 보통주 티커(접미사 붙인 것)와 '전부 모았나'.

    totalCount 가 없거나 이상하면 전체 수를 **모른다** — 0 으로 읽으면 첫 쪽(100개)만 받고 '빠짐없이'
    라고 해 반도체(175)·제약(174)의 절반이 7일 동안 빠졌다 (검토 2026-11-30, §2.3). 그때는 짧은 쪽이
    올 때까지 넘기되 '빠짐없이' 라고 하지 않는다 (호출자가 1시간만 둔다).
    """
    codes: set[str] = set()
    seen_items: set[str] = set()     # 보통주가 아닌 행까지 센다 — totalCount 와 견준다
    total: "int | None" = None
    total_ok = True                  # 모든 쪽이 같은 totalCount 를 줬나
    for _pass in range(_NAVER_PASSES):
        for page in range(1, _NAVER_PAGE_MAX + 1):
            try:
                d = _naver_json(sess, f"{_NAVER_INDUSTRY_API}/{no}",
                                {"page": page, "pageSize": _NAVER_PAGE})
            except Exception:
                logger.warning("네이버 업종 %s(%s) %d쪽을 받지 못했다", name, no, page, exc_info=True)
                return codes, False
            rows = d.get("stocks") or []
            t = _naver_total(d)
            if t is None or (total is not None and t != total):
                total_ok = False
            if t is not None:
                total = t
            for row in rows:
                code = str(row.get("itemCode") or "")
                if not code:
                    continue
                seen_items.add(code)
                if len(code) != 6 or str(row.get("stockEndType") or "stock").lower() != "stock":
                    continue
                ex = (row.get("stockExchangeType") or {}).get("code")
                suffix = _NAVER_EXCHANGE_SUFFIX.get(ex) or _NAVER_SOSOK_SUFFIX.get(str(row.get("sosok")))
                if suffix:
                    codes.add(f"{code}{suffix}")
            if not rows or len(rows) < _NAVER_PAGE:
                break                                   # 짧은 쪽 = 마지막 쪽
            if total_ok and total is not None and page * _NAVER_PAGE >= total:
                break
        if not total_ok or total is None:
            logger.warning("네이버 업종 %s(%s) 응답에 전체 수(totalCount)가 없거나 쪽마다 다르다 — "
                           "%d종목을 받았지만 빠짐없는지 모른다", name, no, len(seen_items))
            return codes, False
        if len(seen_items) >= total:
            return codes, True
    logger.warning("네이버 업종 %s(%s) 종목을 다 모으지 못했다 (%d/%s, %d번 훑음) — 빠진 종목은 단건 조회로",
                   name, no, len(seen_items), total, _NAVER_PASSES)
    return codes, False


def _seed_kr_from_naver() -> tuple[dict[str, str], bool]:
    """네이버 업종으로 한국 상장 종목의 GICS 섹터를 한 번에. (티커 → 섹터, 빠짐없이 받았나).

    업종 하나가 실패해도 나머지는 쓴다 — 대신 '빠짐없이' 가 False 라 호출자가 짧게만 표식한다.
    업종 목록 자체를 못 받으면 ({}, False).
    """
    import requests

    sess = requests.Session()
    sess.headers.update(_NAVER_HEADERS)
    try:
        listing = _naver_json(sess, _NAVER_INDUSTRY_API, {"page": 1, "pageSize": _NAVER_PAGE})
        groups = listing.get("groups") or []
    except Exception:
        logger.warning("네이버 업종 목록을 받지 못했다 — 한국 섹터는 종목별 조회로 채운다", exc_info=True)
        return {}, False
    if not groups:
        logger.warning("네이버 업종 목록이 비었다 (키 %s) — 응답 모양이 바뀌었을 수 있다", list(listing)[:6])
        return {}, False

    out: dict[str, str] = {}
    complete = True
    # 업종 목록도 한 번(100개)에 받는다 — 자기 전체 수와 맞춰 본다 (업종이 100개를 넘거나 모양이 바뀌면).
    n_groups = _naver_total(listing)
    if n_groups is None or len(groups) < n_groups:
        logger.warning("네이버 업종 목록이 전체 수와 맞지 않는다 (받은 %d, 전체 %s) — 빠진 업종은 단건 조회로",
                       len(groups), n_groups)
        complete = False
    unmapped: list[str] = []
    for g in groups:
        name = str(g.get("name") or "").strip()
        no = g.get("no")
        if name in _NAVER_NO_SECTOR:
            continue
        sector = _NAVER_INDUSTRY_SECTOR.get(name)
        if sector is None or no is None:
            unmapped.append(f"{name}({no})")
            continue
        codes, ok = _naver_industry_codes(sess, no, name)
        if not ok:
            complete = False
        for code in codes:
            out[code] = sector
    for code, sector in _NAVER_TICKER_OVERRIDE.items():
        for suffix in (".KS", ".KQ"):
            if f"{code}{suffix}" in out:
                out[f"{code}{suffix}"] = sector
    if unmapped:
        # 섹터를 정하지 않은 업종 — 그 종목들은 단건 조회로 넘어간다. 표(_NAVER_INDUSTRY_SECTOR)를 늘린다.
        logger.warning("네이버 업종 중 GICS 섹터 표에 없는 것: %s", ", ".join(unmapped[:20]))
    logger.info("네이버 업종으로 한국 섹터 %d종목을 채웠다 (업종 %d개, 빠짐없이=%s)",
                len(out), len(groups), complete)
    return out, complete


def _seed_bulk(market: str) -> "tuple[dict[str, str], bool] | None":
    """시장별 일괄 출처. 없는 시장은 None. 미국은 아래 sector_map 이 따로 다룬다(옛 동작 유지)."""
    if market == "KR":
        return _seed_kr_from_naver()
    return None


def _bulk_sectors(market: str, *, may_fetch: bool) -> dict[str, str]:
    """일괄 출처의 {티커: 섹터} (공용 캐시). 일괄 출처가 없는 시장·못 받았으면 빈 사전.

    `may_fetch=False`(요청 경로)면 받아 둔 것만 본다 — 출처 호출(~90요청, 수 초)은 수집기 몫이다.
    """
    if market != "KR":
        return {}
    from backend.services import shared_cache

    key = _SEED_KEY.format(market=market)

    def _fetch():
        got = _seed_bulk(market)
        if not got or not got[0]:
            return None                      # 실패 — 1시간 동안 다시 부르지 않는다 (neg_ttl)
        return {"sectors": got[0], "complete": bool(got[1])}

    if may_fetch:
        val = shared_cache.get_or_fetch(
            key, _fetch, ttl=_SEED_TTL, neg_ttl=_SEED_RETRY_TTL,
            ttl_of=lambda v: _SEED_TTL if v.get("complete") else _SEED_RETRY_TTL,
            label=f"섹터 일괄({market})")
    else:
        _found, val = shared_cache.peek(key, mem_ttl=_SEED_RETRY_TTL)
    if not isinstance(val, dict) or not isinstance(val.get("sectors"), dict):
        return {}
    out = {}
    for t, s in val["sectors"].items():
        ns = normalize_sector(s if isinstance(s, str) else None)
        if ns:
            out[str(t)] = ns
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

    순서: 시장별 표(30일) → 일괄 출처(미국 S&P500 구성표 · 한국 네이버 업종) → 남은 것만 단건 조회
    (한 번에 `max_fetch` 개까지). `max_fetch=0` 이면 받아 둔 것만 돌려준다 (한국 일괄 출처도 부르지 않는다).

    단건 조회로 못 찾은 티커는 `_MISS_TTL` 동안 건너뛴다 — 예전에는 못 찾은 것을 기억하지 않아
    유니버스 앞쪽의 못 찾는 종목들이 매번 `max_fetch` 를 다 쓰고 표가 자라지 않았다.
    """
    import time

    from backend.db.market_cache import get_common_entries, save_common

    key    = _CACHE_KEY.format(market=market)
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
    # 일괄 출처가 있는 시장(한국)은 그 값이 우선이다 — 한 체계(네이버 업종 → GICS)로 맞춘다.
    known.update(_bulk_sectors(market, may_fetch=max_fetch > 0))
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
