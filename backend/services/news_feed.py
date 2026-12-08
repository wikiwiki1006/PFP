"""
services/news_feed.py
─────────────────────
포트폴리오(/terminal) 뉴스 탭의 두 갈래 — **시장·매크로** 와 **종목** (운영자 요청 2026-12-04).

예전 탭(`market_data.get_portfolio_news`)은 보유 종목 기사(종목당 2건)와 시장 기사(4건씩)를 한 목록에
섞어 18건으로 잘랐다. 종목이 많으면 종목마다 한두 건만 남았고, 시장 기사와 종목 기사를 가려 볼 수
없었다. 여기서는 둘을 따로 준다.

## 시장·매크로 (`get_market_news`)
  · 미국: FMP 일반 뉴스(`news/general-latest`) 한 번. 키가 없으면 야후 검색(^GSPC·^IXIC·^TNX).
  · 한국: 네이버 뉴스 검색 — 코스피·코스닥·환율·기준금리·한은. 검색어마다 '제목에 이 말이 있어야
    한다' 는 거름말로 본문에 지나가듯 나온 기사를 거른다. 네이버를 못 쓰면 지수·환율 자리는 야후
    (^KS11·^KQ11·USDKRW=X)로 내려가고, 야후 짝이 없는 자리(금리·한은)는 **실패로 센다**.

## 종목 (`get_stock_news`)
  · 미국(FMP 경로): FMP 종목 뉴스 — 종목으로 태깅돼 와서 다른 회사 기사가 섞이지 않는다.
  · 한국: 네이버 뉴스 검색을 **한국어 종목명**으로 (코드로 찾으면 숫자가 든 아무 기사나 나온다).
    이름을 모르면 야후 검색(`daily_report._fetch_yf_news` 의 거름 그대로). 네이버가 닫혔으면 야후로
    내려가되, 야후도 비면 그 종목은 **실패**다 (야후 한국 검색은 평소에도 거의 비어 있다).
  · 그 밖(FMP 키 없음·해외 접미사): 야후 검색.
  · 종목당 최대 `STOCK_PER_TICKER_MAX` 건, 최근 `STOCK_WINDOW_DAYS` 일. 한 요청에 종목
    `STOCK_MAX_TICKERS` 개까지 — 넘는 종목은 `omitted` 로 알린다.
  · 종목 목록은 라우터가 **토큰 uid 의 보유**에서 읽어 넘긴다 (routers/market.py, §2.2).

## 캐시 · 호출 수
자리(시장 기사 출처 하나 · 종목 하나) 단위의 **공용 캐시**(`shared_cache.get_or_fetch_many`)다.
키는 `news:v2:{시장}:macro:{출처}:{건수}` · `news:v2:{시장}:stock:{티커}:{건수}` — 사용자와 무관한
데이터라 사용자마다 조합만 다르다. 개인 데이터(누가 무엇을 보유했는지)는 키에 들어가지 않는다.
네이버는 `naver_news.search_news` 가 검색어별로 15분 더 기억한다(같은 검색어·건수면 예전 탭·브리프와 공유).

## 실패는 신호를 남긴다 (CLAUDE.md §2.3)
출처 호출이 실패한 자리는 None — 공용 캐시가 값으로 남기지 않고 `_NEG_TTL` 만 기억한다. 응답에는
종목별 `status`('ok' | 'empty' | 'failed')와 `failed` 목록, 시장 기사는 `failed_sources` 가 실린다.
빈 목록('그 종목 기사가 정말 없다')은 실패가 아니다.

기사 본문은 저장하지 않는다 — 제목·링크·출처(매체)·시각만 (저작권).

## 미국 제목 번역 (2026-12-09)
미국 응답의 영문 제목은 `services/headline_ko` 가 한국어로 옮긴다 — 항목의 `headline` 이 번역,
`title_original` 이 원문(못 옮겼으면 None). 위 공용 캐시 값(원문)은 고치지 않고 응답 사본에만 입힌다.
번역은 제목마다 공용 캐시(30일)이고, 없는 제목은 배경에서 옮기며 응답은 최대 1.5초만 기다린다.
한국 응답은 손대지 않는다 (`title_original` 필드도 없다).
"""
from __future__ import annotations

import logging
import re
import time
from typing import Callable, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# ── 정책 값 ─────────────────────────────────────────────────────────────────────
MARKET_NEWS_MAX = 30            # 시장·매크로 탭의 최대 건수
MARKET_WINDOW_DAYS = 7          # 시장 기사는 최근 7일만
STOCK_PER_TICKER_DEFAULT = 8    # 종목당 기본 건수
STOCK_PER_TICKER_MAX = 10       # 종목당 상한 (쿼리 per= 상한)
STOCK_WINDOW_DAYS = 7           # 종목 기사는 최근 7일만
STOCK_MAX_TICKERS = 30          # 한 요청에 받는 종목 상한 — 넘으면 omitted

_TTL = 600                      # 공용 캐시 10분 (예전 탭과 같다)
_NEG_TTL = 120                  # 실패는 2분만 기억 — 그 뒤 다시 받아 본다
# 출처 동시 호출 폭. 네이버는 429 하나로 출처를 10분 닫는다(naver_news._DOWN_SECONDS) — 한국 종목이
# 많은 포트폴리오가 한꺼번에 두드리지 않게 좁게 둔다. FMP 는 fmp.py 가 초당 5회로 조절한다.
_WORKERS_KR = 3
_WORKERS_US = 6
# 한국 종목의 첫 쪽에서 제목 일치가 모자랄 때 이어 받을 쪽 수 (쪽당 100건, naver_news._MAX_PAGES 이하)
_NAVER_MORE_PAGES = 3

MACRO_TAG = "MACRO"             # 시장 기사의 분류 키 (프론트 lib/newsLabel.ts 와 같다)

# FMP 일반 뉴스에 섞여 오는 개별 회사 실적 발표 녹취록 — 시장 기사가 아니다 (2026-12-04 실측
# 'The Cooper Companies, Inc. (COO) Q4 2026 Earnings Call Transcript').
_NOT_MACRO_TITLE = re.compile(r"\bcall\s+transcript\b", re.I)

# 미국: FMP 키가 있으면 일반 뉴스 한 번. 없으면 야후 검색어 셋.
_FMP_GENERAL = "fmp_general"
_US_YAHOO_MACRO = ["^GSPC", "^IXIC", "^TNX"]

# 한국: (출처 id, 네이버 검색어, 제목 거름말, 화면 주제, 네이버를 못 쓸 때 야후 검색어 | None)
_KR_MACRO = [
    ("kospi",  "코스피",      "코스피", "코스피", "^KS11"),
    ("kosdaq", "코스닥",      "코스닥", "코스닥", "^KQ11"),
    ("fx",     "원달러 환율", "환율",   "환율",   "USDKRW=X"),
    ("rate",   "기준금리",    "금리",   "금리",   None),
    ("bok",    "한은",        "한은",   "한국은행", None),
]

# 네이버 기사 주소의 매체 이름. 모르는 주소는 도메인(www. 뺀)을 그대로 적는다.
_KR_PUBLISHERS = {
    "yna.co.kr": "연합뉴스", "yonhapnewstv.co.kr": "연합뉴스TV", "einfomax.co.kr": "연합인포맥스",
    "hankyung.com": "한국경제", "wowtv.co.kr": "한국경제TV", "mk.co.kr": "매일경제",
    "edaily.co.kr": "이데일리", "mt.co.kr": "머니투데이", "mtn.co.kr": "머니투데이방송",
    "news.mtn.co.kr": "머니투데이방송", "sedaily.com": "서울경제", "sentv.co.kr": "서울경제TV",
    "biz.chosun.com": "조선비즈", "chosun.com": "조선일보", "joongang.co.kr": "중앙일보",
    "donga.com": "동아일보", "hani.co.kr": "한겨레", "khan.co.kr": "경향신문",
    "fnnews.com": "파이낸셜뉴스", "asiae.co.kr": "아시아경제", "heraldcorp.com": "헤럴드경제",
    "etnews.com": "전자신문", "zdnet.co.kr": "지디넷코리아", "inews24.com": "아이뉴스24",
    "newspim.com": "뉴스핌", "news1.kr": "뉴스1", "newsis.com": "뉴시스", "ytn.co.kr": "YTN",
    "sbs.co.kr": "SBS", "kbs.co.kr": "KBS", "imbc.com": "MBC", "nocutnews.co.kr": "노컷뉴스",
    "ajunews.com": "아주경제", "dt.co.kr": "디지털타임스", "thebell.co.kr": "더벨",
    "bizwatch.co.kr": "비즈워치", "ebn.co.kr": "EBN", "newsway.co.kr": "뉴스웨이",
    "dailian.co.kr": "데일리안", "segye.com": "세계일보", "kmib.co.kr": "국민일보",
    "munhwa.com": "문화일보", "seoul.co.kr": "서울신문", "hankookilbo.com": "한국일보",
    "ddaily.co.kr": "디지털데일리", "bloter.net": "블로터", "thelec.kr": "디일렉",
    "businesspost.co.kr": "비즈니스포스트", "g-enews.com": "글로벌이코노믹",
    "econovill.com": "이코노믹리뷰", "ekn.kr": "에너지경제", "investchosun.com": "인베스트조선",
    "nate.com": "네이트", "naver.com": "네이버",
}


def _is_kr(ticker: str) -> bool:
    return str(ticker).upper().endswith((".KS", ".KQ"))


def publisher_of(url: str) -> str:
    """기사 주소 → 매체 이름. 아는 도메인(뒤에서 맞춤)이면 한국어 이름, 아니면 도메인."""
    try:
        host = urlparse(str(url or "")).netloc.lower().split(":")[0]
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    parts = host.split(".")
    for i in range(len(parts) - 1):
        name = _KR_PUBLISHERS.get(".".join(parts[i:]))
        if name:
            return name
    return host


def _url_key(url: str) -> str:
    return (url or "").split("?")[0].split("#")[0].rstrip("/").lower()


def _title_key(title: str) -> str:
    return re.sub(r"\W+", "", title or "").lower()


def dedupe(items: list[dict]) -> list[dict]:
    """같은 기사는 한 번만 — 주소(쿼리 뺀) **또는** 제목(기호·공백 무시)이 같으면 같은 기사.

    입력 순서를 지킨다(먼저 온 것이 남는다). 호출자가 최신순으로 넘기면 가장 최신 것이 남는다.
    """
    seen: set = set()
    out = []
    for it in items:
        keys = {k for k in (_url_key(it.get("url") or ""), _title_key(it.get("headline") or "")) if k}
        if not keys or keys & seen:
            continue
        seen |= keys
        out.append(it)
    return out


def _item(headline, url, source, ts, **extra) -> Optional[dict]:
    """기사 한 건 — 제목·링크·매체·시각만. 시각을 모르면 버린다 ('지금' 으로 채우면 옛 기사가 맨 위로 온다)."""
    title = re.sub(r"\s+", " ", str(headline or "")).strip()
    if not title or ts is None:
        return None
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return None
    return {"headline": title, "url": str(url or ""), "source": str(source or ""), "datetime": ts, **extra}


def _fmp_ts(s) -> Optional[int]:
    from backend.services.market_data import _fmp_published_unix
    return _fmp_published_unix(s)


# ── 출처별 받기 — 실패는 None, 기사 없음은 [] ───────────────────────────────────

def _yahoo_search(symbol: str, n: int) -> Optional[list[dict]]:
    """야후 검색의 뉴스 칸 (시장 기사 대체 경로). 실패는 None."""
    try:
        import yfinance as yf
        news = yf.Search(symbol, news_count=max(n * 2, 10), max_results=0).news or []
    except Exception:
        logger.warning("야후 시장 뉴스 검색 실패 (%s)", symbol, exc_info=True)
        return None
    from backend.services.daily_report import _news_epoch
    out = []
    for raw in news:
        content = raw.get("content") or {}
        ts = _news_epoch(raw.get("providerPublishTime")) or _news_epoch(content.get("pubDate"))
        url = (raw.get("link") or (content.get("canonicalUrl") or {}).get("url") or "")
        pub = raw.get("publisher") or (content.get("provider") or {}).get("displayName") or ""
        it = _item(raw.get("title") or content.get("title"), url, pub, ts)
        if it:
            out.append(it)
    return out[:n]


def _fetch_macro_source(market: str, source: str, n: int) -> Optional[list[dict]]:
    """시장 기사 출처 하나. 결과의 각 기사에 `ticker`=MACRO 와 `topic`(한국 주제 · 없으면 None)."""
    if market == "KR":
        spec = next((s for s in _KR_MACRO if s[0] == source), None)
        if spec is None:
            return None
        _, query, needle, topic, yahoo = spec
        from backend.services import naver_news
        try:
            hits = naver_news.search_news(query, display=100, market="KR", must_contain=needle)
        except naver_news.NaverNewsUnavailable:
            # 경고는 naver_news 가 실패 창마다 한 번 남겼다. 야후 짝이 없으면 실패로 센다.
            got = _yahoo_search(yahoo, n) if yahoo else None
            return None if got is None else [{**g, "ticker": MACRO_TAG, "topic": topic} for g in got]
        out = []
        for h in hits:
            it = _item(h.get("title"), h.get("url"), publisher_of(h.get("url")), h.get("datetime"),
                       ticker=MACRO_TAG, topic=topic)
            if it:
                out.append(it)
            if len(out) >= n:
                break
        return out
    if source == _FMP_GENERAL:
        from backend.services import fmp
        try:
            rows = fmp.general_news(limit=n)
        except Exception:
            logger.warning("FMP 일반 뉴스 조회 실패", exc_info=True)
            return None
        out = []
        for r in rows:
            if _NOT_MACRO_TITLE.search(str(r.get("title") or "")):
                continue
            it = _item(r.get("title"), r.get("url"), r.get("publisher") or r.get("site"),
                       _fmp_ts(r.get("publishedDate")), ticker=MACRO_TAG, topic=None)
            if it:
                out.append(it)
        return out
    got = _yahoo_search(source, n)
    return None if got is None else [{**g, "ticker": MACRO_TAG, "topic": None} for g in got]


def _macro_sources(market: str) -> list[tuple[str, int]]:
    """(출처 id, 받을 건수). 미국 FMP 는 한 번에 넉넉히, 그 밖은 출처마다 나눠."""
    if market == "KR":
        return [(s[0], 12) for s in _KR_MACRO]
    from backend.services import fmp
    if fmp.enabled():
        return [(_FMP_GENERAL, 40)]
    return [(s, 12) for s in _US_YAHOO_MACRO]


def _fetch_stock(ticker: str, n: int, since: int) -> Optional[list[dict]]:
    """종목 하나의 기사 (최신순, n건 이하, since 이후). 실패는 None."""
    t = ticker.upper()
    if _is_kr(t):
        from backend.services import naver_news
        try:
            got = _naver_stock(t, n, since)
        except naver_news.NaverNewsUnavailable:
            # 네이버가 닫혔으면 야후로. 야후도 비었으면 '기사 없음' 이 아니라 실패다 — 야후 한국 검색은
            # 평소에도 거의 비어 있고 실패를 빈 목록으로 주므로(_yahoo_stock), 빈 목록을 믿으면 네이버
            # 장애가 전 종목 '뉴스 없음' 으로 보인다 (§2.3).
            fb = _yahoo_stock(t, n, since)
            return fb or None
        if got is not None:
            return got
        return _yahoo_stock(t, n, since)        # 이름을 모른다 — 야후 검색 (빈 목록은 '기사 없음')
    from backend.services.price_source import route
    r = route(t)
    if r[0] == "fmp":
        return _fmp_stock(t, r[1], n, since)
    return _yahoo_stock(t, n, since)


def _naver_stock(ticker: str, n: int, since: int) -> Optional[list[dict]]:
    """한국 종목 — 네이버를 한국어 이름으로. None 은 이름을 몰라 네이버로 찾을 수 없다는 뜻,
    네이버 첫 쪽이 실패하면 `NaverNewsUnavailable` 을 그대로 올린다 (호출자가 야후로 내려간다)."""
    from backend.services import naver_news
    try:
        from backend.services.korea_universe import news_query_name
        name = news_query_name(ticker)
    except Exception:
        logger.warning("한국 종목명 조회 실패 (%s) — 뉴스는 야후 경로로", ticker, exc_info=True)
        return None
    if not name:
        return None
    def pick(hits) -> list[dict]:
        out = []
        for h in hits:
            it = _item(h.get("title"), h.get("url"), publisher_of(h.get("url")), h.get("datetime"))
            if it and it["datetime"] >= since:
                out.append(it)
        return dedupe(out)

    # 최신순 100건에서 **제목에** 이름이 든 기사만 (본문에 지나가듯 나온 기사가 대부분이다).
    # 검색어·건수가 예전 탭(market_data._naver_news_items)과 같아 네이버 15분 캐시를 공유한다.
    out = pick(naver_news.search_news(name, display=100, market="KR", must_contain=name))
    if len(out) < n:
        # 첫 쪽(최신 100건)이 몇 시간 치뿐인 종목이 있다 — 에코프로비엠은 100건이 18시간 치였고 제목 일치가
        # 0건이라 '뉴스 없음' 으로 보였다(2026-12-04 실측, 대부분 '에코프로' 기사). 모자랄 때만 창 시작까지
        # 몇 쪽 더 받는다. 창 시작은 시 단위로 내려 검색 캐시 키가 매초 바뀌지 않게 한다.
        try:
            more = pick(naver_news.search_news(name, display=100, market="KR", must_contain=name,
                                               pages=_NAVER_MORE_PAGES, stop_before=since - since % 3600))
            if len(more) > len(out):
                out = more
        except naver_news.NaverNewsUnavailable:
            logger.warning("네이버 뉴스 다음 쪽 조회 실패 (%s) — 첫 쪽 %d건만 쓴다", ticker, len(out))
    return out[:n]


def _fmp_stock(ticker: str, sym: str, n: int, since: int) -> Optional[list[dict]]:
    from backend.services import fmp
    from backend.services.daily_report import _HOLDINGS_FILING_TITLE
    try:
        # 기관 보유 공시 기사('$AAPL Shares Sold by …')를 거르고 나면 줄어드므로 넉넉히 받는다.
        rows = fmp.stock_news([sym], limit=max(20, n * 3))
    except Exception:
        logger.warning("FMP 종목 뉴스 조회 실패 (%s)", ticker, exc_info=True)
        return None
    if not isinstance(rows, list):
        logger.warning("FMP 종목 뉴스 응답이 목록이 아니다 (%s: %s)", ticker, type(rows).__name__)
        return None
    out = []
    for r in rows:
        title = str(r.get("title") or "")
        if _HOLDINGS_FILING_TITLE.search(title):
            continue
        it = _item(title, r.get("url"), r.get("publisher") or r.get("site"), _fmp_ts(r.get("publishedDate")))
        if it and it["datetime"] >= since:
            out.append(it)
    out.sort(key=lambda x: x["datetime"], reverse=True)
    return dedupe(out)[:n]


def _yahoo_stock(ticker: str, n: int, since: int) -> Optional[list[dict]]:
    """야후 검색 — 브리프와 같은 거름(관련 종목 + 제목에 회사 이름). 그쪽은 실패를 빈 목록 + 경고로
    준다 — 여기서는 구별할 수 없어 빈 목록을 '기사 없음' 으로 둔다 (경고는 그쪽 로그에 남는다)."""
    from backend.services.daily_report import _fetch_yf_news
    try:
        rows = _fetch_yf_news(ticker, max_items=n)
    except Exception:
        logger.warning("야후 종목 뉴스 조회 실패 (%s)", ticker, exc_info=True)
        return None
    out = []
    for r in rows:
        it = _item(r.get("title"), r.get("link"), r.get("publisher"), r.get("_ts"))
        if it and it["datetime"] >= since:
            out.append(it)
    out.sort(key=lambda x: x["datetime"], reverse=True)
    return dedupe(out)[:n]


# ── 공개 함수 ──────────────────────────────────────────────────────────────────

def macro_key(market: str, source: str, n: int) -> str:
    return f"news:v2:{market}:macro:{source}:{n}"


def stock_key(market: str, ticker: str, n: int) -> str:
    return f"news:v2:{market}:stock:{ticker}:{n}"


def _many(fetches: "dict[str, Callable[[], Optional[list]]]", labels: dict, workers: int) -> dict:
    from backend.services import shared_cache
    return shared_cache.get_or_fetch_many(fetches, ttl=_TTL, neg_ttl=_NEG_TTL, label=labels.get,
                                          max_workers=workers)


def _translate_titles(items: list[dict], market: str) -> tuple[int, int]:
    """미국 기사 제목을 한국어로 (`headline_ko`, 운영자 요청 2026-12-09). 한국은 손대지 않는다.

    옮긴 항목은 `headline` 이 한국어, `title_original` 이 원문이다 — 못 옮긴 항목은 `title_original: None`.
    번역은 캐시에 있는 것만 바로 쓰고 없는 것은 배경에서 옮긴다 (응답은 최대 1.5초만 기다린다).
    번역이 실패해도 목록은 원문으로 나간다 — 뉴스 탭을 번역 때문에 비우지 않는다."""
    if market != "US":
        return 0, 0
    try:
        from backend.services import headline_ko
        n = headline_ko.apply_to_items(items, market)
        left = [str(it.get("headline") or "") for it in items if not it.get("title_original")]
        return n, headline_ko.pending(left, market)
    except Exception:
        logger.warning("뉴스 제목 번역을 붙이지 못했다 — 원문으로 보낸다", exc_info=True)
        for it in items:
            it.setdefault("title_original", None)
        return 0, 0


def get_market_news(market: str = "US", *, now: Optional[float] = None) -> dict:
    """시장·매크로 기사.

    {market, items:[{ticker:'MACRO', topic, headline, url, source, datetime, title_original?}],
     failed_sources:[id], sources:int, translated:int, translation_pending:int}.
    최신순·중복 제거·최근 `MARKET_WINDOW_DAYS` 일·`MARKET_NEWS_MAX` 건.
    미국은 제목이 한국어 번역일 수 있다 (`_translate_titles`).
    출처가 **전부** 실패했는지는 호출자(라우터)가 `failed_sources` 로 판단한다.
    """
    market = "KR" if market == "KR" else "US"
    since = int((now if now is not None else time.time()) - MARKET_WINDOW_DAYS * 86400)
    srcs = _macro_sources(market)
    fetches = {macro_key(market, s, n): (lambda s=s, n=n: _fetch_macro_source(market, s, n)) for s, n in srcs}
    labels = {macro_key(market, s, n): f"시장 뉴스 {market} {s}" for s, n in srcs}
    got = _many(fetches, labels, _WORKERS_KR if market == "KR" else _WORKERS_US)
    items, failed = [], []
    for (s, n) in srcs:
        v = got.get(macro_key(market, s, n))
        if v is None:
            failed.append(s)
            continue
        items.extend(i for i in v if i["datetime"] >= since)
    items.sort(key=lambda x: x["datetime"], reverse=True)
    out = [dict(i) for i in dedupe(items)[:MARKET_NEWS_MAX]]   # 캐시 값을 고치지 않게 사본
    translated, pending = _translate_titles(out, market)
    return {"market": market, "items": out,
            "failed_sources": failed, "sources": len(srcs), "translated": translated,
            "translation_pending": pending}


def normalize_tickers(raw: list[str]) -> list[str]:
    """대문자·공백 제거·중복 제거 (순서 유지). 'CASH' 같은 비종목 표식은 뺀다."""
    out: list[str] = []
    for t in raw:
        u = str(t or "").strip().upper()
        if not u or u in ("CASH", "$CASH", "KRW", "USD") or u in out:
            continue
        out.append(u)
    return out


def get_stock_news(tickers: list[str], market: str = "US", per_ticker: int = STOCK_PER_TICKER_DEFAULT,
                   *, now: Optional[float] = None) -> dict:
    """보유 종목별 기사.

    {market, per_ticker, window_days,
     items:[{ticker, tickers:[...], headline, url, source, datetime}],   # 최신순, 종목 사이 중복은 한 건
     tickers:[{ticker, status:'ok'|'empty'|'failed', count}],             # 요청 순서
     failed:[ticker], omitted:[ticker], translated:int, translation_pending:int}
    미국은 항목마다 `title_original`(번역했으면 원문, 아니면 None)이 붙는다 (`_translate_titles`).

    같은 기사가 두 종목에 걸리면(삼성전자·SK하이닉스 함께 다룬 기사) 한 건으로 합치고 `tickers` 에
    둘 다 적는다 — '전체' 에서는 한 번, 종목별로 보면 양쪽에 나온다. `count` 는 그 종목에 걸린 건수다.
    """
    market = "KR" if market == "KR" else "US"
    n = max(1, min(int(per_ticker), STOCK_PER_TICKER_MAX))
    norm = normalize_tickers(tickers)
    use, omitted = norm[:STOCK_MAX_TICKERS], norm[STOCK_MAX_TICKERS:]
    since = int((now if now is not None else time.time()) - STOCK_WINDOW_DAYS * 86400)
    # 캐시 값은 창을 모른다(창은 읽을 때 다시 자른다) — 10분 수명이라 7일 창 경계가 그만큼 늦을 뿐이다.
    fetches = {stock_key(market, t, n): (lambda t=t: _fetch_stock(t, n, since)) for t in use}
    labels = {stock_key(market, t, n): f"종목 뉴스 {t}" for t in use}
    any_kr = any(_is_kr(t) for t in use)
    got = _many(fetches, labels, _WORKERS_KR if any_kr else _WORKERS_US) if use else {}

    merged: list[dict] = []
    by_key: dict = {}
    failed: list[str] = []
    for t in use:
        v = got.get(stock_key(market, t, n))
        if v is None:
            failed.append(t)
            continue
        for it in v:
            if it["datetime"] < since:
                continue
            keys = [k for k in (_url_key(it.get("url") or ""), _title_key(it["headline"])) if k]
            hit = next((by_key[k] for k in keys if k in by_key), None)
            if hit is not None:
                if t not in hit["tickers"]:
                    hit["tickers"].append(t)
                continue
            row = {"ticker": t, "tickers": [t], "headline": it["headline"], "url": it.get("url") or "",
                   "source": it.get("source") or "", "datetime": it["datetime"]}
            merged.append(row)
            for k in keys:
                by_key[k] = row
    merged.sort(key=lambda x: x["datetime"], reverse=True)
    counts = {t: 0 for t in use}
    for row in merged:
        for t in row["tickers"]:
            counts[t] = counts.get(t, 0) + 1
    status = [{"ticker": t, "status": "failed" if t in failed else ("ok" if counts[t] else "empty"),
               "count": counts[t]} for t in use]
    if failed:
        logger.warning("종목 뉴스: %d/%d 종목을 받지 못했다 (%s)", len(failed), len(use), ",".join(failed[:8]))
    translated, pending = _translate_titles(merged, market)
    return {"market": market, "per_ticker": n, "window_days": STOCK_WINDOW_DAYS,
            "items": merged, "tickers": status, "failed": failed, "omitted": omitted,
            "translated": translated, "translation_pending": pending}
