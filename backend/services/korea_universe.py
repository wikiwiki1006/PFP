"""
services/korea_universe.py
──────────────────────────
한국 상장 종목 목록과 신호 스캔용 유니버스(KOSPI 200 · KOSDAQ 150).

**전체 목록**은 KRX KIND 의 상장법인목록에서 받는다 (키 불필요, 2,800여 개).
종목 검색 자동완성이 이걸 쓴다.

**스캔 유니버스**는 시가총액 상위로 뽑는다. KRX 가 지수 구성종목을 여는
엔드포인트는 브라우저 세션을 요구해 서버에서 직접 못 받는다(요청하면 'LOGOUT'
만 돌아온다). 시총 상위는 지수 구성과 완전히 같지는 않지만(지수는 유동비율·
거래대금도 본다) 신호 스캔의 목적 — "볼 만한 대형주를 추린다" — 에는 충분하다.

시총 순위는 네이버 금융 시가총액 페이지에서 받는다. **이미 시총 내림차순으로
정렬돼 있어** 상위 N 개를 가지려면 앞쪽 몇 페이지만 읽으면 된다 — KOSPI 200 +
KOSDAQ 150 이 7 요청, 2초 미만이다. 종목마다 yfinance 로 시총을 물으면 2,700
종목에 한 시간 가까이 걸리는데, 그 경로는 폴백으로만 남겨 뒀다.
"""
from __future__ import annotations

import io
import logging
import re
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

_KIND_URL = (
    "http://kind.krx.co.kr/corpgeneral/corpList.do"
    "?method=download&searchType=13"
)

# common_cache 키
_ALL_KEY   = "kr_listed_all"        # 전체 상장 종목 (검색용)
_SCAN_KEY  = "kr_scan_universe"     # 시총 상위 (신호 스캔용)
_NAME_KEY  = "kr_name_map"          # 티커 → 종목명
_FUND_KEY  = "kr_fund_tickers"      # 네이버가 ETF·ETN 으로 분류한 티커 + 이름으로 가린 리츠·펀드


# ── 프로세스 메모리 캐시 (ISSUES Q-14) ────────────────────────────────────────
#
# 한국 검색 한 번이 common_cache 를 세 번(상장목록 2,600행 · 이름 사전 · 유니버스) DB 에서
# 읽었다 — 개발 DB 실측 0.85–0.94초, 운영에서 3–6초(`삼성` 6.1s). 상단 검색은 250ms
# 디바운스로 타자마다 부른다. 세 값은 하루에 한 번도 잘 안 바뀌므로 프로세스 메모리에
# 10분 둔다 — 검색은 메모리 조회가 된다.
#
# 키에 **읽은 함수**(`market_cache.get_common`)도 넣는다. 테스트가 그 함수를 대역으로
# 바꿔 끼우면 다른 대역이 남긴 값을 주지 않는다 (운영에서는 늘 같은 함수다).
# 빈 값·None 은 기억하지 않는다 — 수집기가 "비었으니 다시 만든다" 를 판단하는 값이다.

_MEM_TTL = 600
# 빈 값은 값으로 기억하지 않지만, 네트워크를 타지 않는 조회(`_fund_lookup` — is_fund)는 **다시 묻는
# 간격**을 둔다 (2026-12-04). 이름 사전이 비어 있으면(개발 DB 처럼 수집기가 꺼진 곳, 운영의 첫 수집 전)
# is_fund 가 불릴 때마다 DB 를 한 번씩 왕복했다. 비었다는 판단은 그대로(None) 돌려주고, 이 프로세스가 같은
# 키를 다시 DB 에 묻는 것만 이 시간 뒤로 미룬다. 값을 쓰면 `_remember` 가 바로 지운다 (같은 프로세스).
# 읽기 실패도 여기서는 '없음' 과 같은 None 이라 같이 미뤄진다 — 공용 캐시의 실패 기억(neg_ttl)과 같은 짧은 창.
# 빈 것을 보고 원천(네이버·KIND)을 부르는 경로(`get_listed_all` · `_top_names`)는 이 간격을 쓰지 않는다 —
# 다른 인스턴스가 방금 채운 값을 놓치고 원천을 또 부르지 않게.
_EMPTY_RETRY_SEC = 60
_mem: "dict[str, tuple[float, object, object]]" = {}
_empty_seen: "dict[str, tuple[float, object, object]]" = {}
_mem_lock = threading.Lock()


def _source():
    from backend.db import market_cache
    return market_cache.get_common


def _common(key: str, remember_empty: bool = False):
    """common_cache 값 — 메모리(10분) → DB. 없으면 None.

    `remember_empty` — 없음도 10분 기억한다 (ETF 집합처럼 "없으면 없는 대로" 인 값.
    유니버스·이름 사전은 아니다: 비었다는 사실이 수집기의 재생성 신호다).
    """
    src = _source()
    now = time.monotonic()
    with _mem_lock:
        hit = _mem.get(key)
        if hit is not None and hit[2] is src and now - hit[0] < _MEM_TTL:
            return hit[1]
    val = src(key)
    if val or remember_empty:
        with _mem_lock:
            _mem[key] = (now, val, src)
    return val


def _common_or_recent_empty(key: str):
    """`_common` 과 같되, 방금(`_EMPTY_RETRY_SEC` 안에) 비어 있던 키는 DB 에 다시 묻지 않고 None."""
    fn, src = _common, _source()
    now = time.monotonic()
    with _mem_lock:
        e = _empty_seen.get(key)
        if e is not None and e[1] is fn and e[2] is src and now - e[0] < _EMPTY_RETRY_SEC:
            return None
    val = fn(key)
    with _mem_lock:
        if val:
            _empty_seen.pop(key, None)
        else:
            _empty_seen[key] = (now, fn, src)
    return val


def _stale(key: str, max_age: float = 3600.0):
    """만료된 메모리 값이라도 (같은 출처, `max_age` 초 이내면). DB·원천이 안 될 때만 쓴다.

    상한을 두는 이유: 상한이 없으면 DB 가 빈 뒤로 이 프로세스는 원천을 다시 부르지 않고
    옛 값을 영원히 준다. 한 시간마다 한 번은 원천으로 간다.
    """
    hit = _mem.get(key)
    if hit is None or hit[2] is not _source() or time.monotonic() - hit[0] >= max_age:
        return None
    return hit[1]


def _remember(key: str, val) -> None:
    """방금 저장한 값을 메모리에도 둔다 — 이 프로세스의 다음 읽기가 DB 를 기다리지 않게."""
    if val:
        with _mem_lock:
            _mem[key] = (time.monotonic(), val, _source())
            _empty_seen.pop(key, None)


def clear_memory_cache() -> None:
    with _mem_lock:
        _mem.clear()
        _empty_seen.clear()


# ── ETF·ETN·리츠·펀드 가리기 (ISSUES Q-13) ─────────────────────────────────────
#
# 스캔·페어 유니버스는 "KOSPI200·KOSDAQ150 종목" 이라고 화면에 적는다. 그런데 네이버
# 시총 순위에는 ETF 가 섞여 있어(KOSPI 상위 100 중 10개가 ETF, 8페이지까지 304개)
# 매수 목록에 'TIGER CD금리투자KIS(합성)'·'KODEX 머니마켓액티브'(RSI 100), 매도에
# 'KODEX 반도체'·'맥쿼리인프라' 가 올랐고, 삼성전자의 1위 페어가 그 종목을 담은 ETF 였다.
#
# 1순위는 **구조 신호**다 — 네이버 응답의 `stockEndType` 이 'stock'/'etf'/'etn' 을
# 가른다 (2026-11-23 실측: KOSPI 8페이지 stock 485 · etf 304 · etn 11, KOSDAQ 전부 stock).
# 리츠·인프라펀드·선박펀드·스팩은 'stock' 으로 온다 — 이것만 **이름**으로 가린다.
# 이름 규칙은 여기 한 곳이다 (test_korea_fund_filter.py 가 실제 이름으로 고정한다).
# 예전에 저장된 유니버스(구조 신호 없이 만든 것)도 이름 규칙으로 걸러진다.

# ETF 운용사 브랜드 — 이름 맨 앞, 뒤에 공백. 'HK이노엔'·'BNK금융지주' 같은 보통주는
# 공백 없이 붙어 있어 걸리지 않는다.
_ETF_BRANDS = (
    "KODEX", "TIGER", "RISE", "KBSTAR", "ACE", "KINDEX", "ARIRANG", "HANARO", "SOL", "PLUS",
    "KOSEF", "KIWOOM", "TIMEFOLIO", "TIME", "WOORI", "WON", "1Q", "BNK", "HK", "UNICORN",
    "VITA", "TRUSTON", "DAISHIN343", "KCGI", "FOCUS", "ITF", "KoAct", "HEROES", "마이티",
    "에셋플러스", "파워", "히어로즈", "마이다스", "흥국",
)
_FUND_NAME = re.compile(
    r"^(?:" + "|".join(re.escape(b) for b in _ETF_BRANDS) + r")\s"   # ETF 브랜드
    r"|ETN"                                    # ETN 은 이름에 'ETN' 이 붙는다
    r"|(?<!메)리츠$|^이리츠"                   # 리츠 ('메리츠금융지주' 는 보통주)
    r"|^(?:맥쿼리인프라|KB발해인프라)$"         # 상장 인프라펀드 ('NICE인프라' 는 보통주)
    r"|\d+호$|스팩"                            # 선박투자회사(…12호)·기업인수목적회사
    r"|채권|머니마켓|CD금리|MMF|KOFR"           # 현금성 상품 (브랜드가 바뀌어도 걸리게)
)                                               # 대소문자 구분 — 'ETN' 이 아무 로마자 이름에나 걸리지 않게

_structural_funds: "set[str]" = set()     # 이 프로세스가 네이버에서 본 etf/etn


def is_fund_name(name: str) -> bool:
    """이름만으로 ETF·ETN·리츠·인프라·선박펀드·스팩·현금성 상품으로 보이는가."""
    return bool(name) and bool(_FUND_NAME.search(name.strip()))


def _fund_lookup():
    """(구조 신호 집합, 이름 사전) — 네트워크를 타지 않는다 (캐시에 있는 것만)."""
    structural = set(_structural_funds)
    structural.update(_common(_FUND_KEY, remember_empty=True) or [])
    structural.update(r["ticker"] for r in etf_listing(fetch=False) if r.get("ticker"))
    names = dict(_common_or_recent_empty(_NAME_KEY) or {})
    return structural, names


def is_fund(ticker: str, _lookup=None) -> bool:
    """한국 티커가 ETF·ETN·리츠·펀드인가. 한국 접미사가 아니면 False (미국 ETF 는 다루지 않는다)."""
    t = (ticker or "").upper().strip()
    if not t.endswith((".KS", ".KQ")):
        return False
    structural, names = _lookup or _fund_lookup()
    return t in structural or is_fund_name(names.get(t, ""))


def drop_funds(tickers: "list[str]") -> "list[str]":
    """유니버스에서 ETF·ETN·리츠·펀드를 뺀다 (순서 유지)."""
    lk = _fund_lookup()
    return [t for t in tickers if not is_fund(t, lk)]

KOSPI_TOP  = 200    # KOSPI 200 에 대응
KOSDAQ_TOP = 150    # KOSDAQ 150 에 대응

# 코넥스는 제외한다. 거래가 매우 얇아 기술적 신호가 의미를 갖기 어렵고,
# 검색에 섞이면 사용자가 원치 않는 종목을 고르게 된다.
_MARKET_SUFFIX = {"유가": ".KS", "코스닥": ".KQ"}


def fetch_listed_from_krx() -> list[dict]:
    """KRX KIND 에서 전체 상장 종목을 받아 [{ticker, name, market, sector}] 로.

    응답은 EUC-KR HTML 표다. 종목코드가 숫자로 파싱되면 앞자리 0 이 날아가므로
    문자열로 읽어 6자리로 채운다 ('005930' → 5930 이 되면 티커가 깨진다).
    """
    import pandas as pd
    import requests

    r = requests.get(_KIND_URL, timeout=30)
    r.raise_for_status()
    df = pd.read_html(io.BytesIO(r.content), encoding="euc-kr")[0]
    df["종목코드"] = df["종목코드"].astype(str).str.zfill(6)

    out: list[dict] = []
    for _, row in df.iterrows():
        suffix = _MARKET_SUFFIX.get(str(row.get("시장구분", "")).strip())
        if not suffix:
            continue                      # 코넥스 등 제외
        code = str(row["종목코드"]).strip()
        out.append({
            "ticker": f"{code}{suffix}",
            "name":   str(row.get("회사명", "")).strip(),
            "board":  str(row.get("시장구분", "")).strip(),
            "sector": str(row.get("업종", "")).strip(),
        })
    return out


# 네이버 시총 순위 **전 페이지** — KIND 가 막힌 곳(운영 Cloud Run 싱가포르, 해외 IP 403)의
# 전체 상장목록. 예전에는 대신할 것이 없어 운영의 상장목록이 **비어 있었다** — 그래서
# `lookup` 이 모든 한국 종목에 None, ticker-exists 는 005930 도 exists:false, 거래 바의
# 현재가 조회는 전부 404 → "삼성전자은(는) 유효하지 않은 종목입니다" 였다 (2026-11-27 운영
# 실측: 검색은 이름 사전으로 삼성전자를 찾는데 ticker-exists 는 false). 코스닥은 시총 상위
# 150 밖이면 이름 사전에도 없어 검색조차 안 됐다.
#
# 페이지당 100행이 상한이다 (pageSize 500 은 JSON 이 아닌 응답 — 2026-11-27 실측).
# KOSPI 2,488 · KOSDAQ 1,800 여 행 (ETF 포함) → 40여 요청을 4개씩 나눠 받는다.
# ETF·ETN 은 뺀다 — KIND 목록(상장법인)과 같은 범위다. **한 페이지라도 실패하면 예외** —
# 반쪽 목록을 30일 저장하면 빠진 종목이 그 기간 내내 '없는 종목' 이 된다.
_NAVER_PAGE = 100
_NAVER_PAGE_MAX = 60        # 응답이 이상해도(전체 수가 터무니없이 큼) 이 이상은 돌지 않는다


def fetch_listed_from_naver() -> list[dict]:
    """네이버 시총 순위 전 페이지 → [{ticker, name, board, sector}] (보통주·우선주·리츠 등, ETF·ETN 제외)."""
    import math
    from concurrent.futures import ThreadPoolExecutor

    import requests

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 Chrome/120",
        "Referer": "https://m.stock.naver.com/",
    }

    def _page(board: str, page: int) -> dict:
        r = requests.get(_NAVER_MV.format(board=board),
                         params={"page": page, "pageSize": _NAVER_PAGE},
                         headers=headers, timeout=20)
        r.raise_for_status()
        return r.json()

    out: list[dict] = []
    seen: set[str] = set()
    for board, suffix, _want in _NAVER_BOARDS:
        first = _page(board, 1)
        total = int(first.get("totalCount") or 0)
        pages = min(_NAVER_PAGE_MAX, max(1, math.ceil(total / _NAVER_PAGE)))
        with ThreadPoolExecutor(max_workers=4) as ex:
            rest = list(ex.map(lambda p: _page(board, p), range(2, pages + 1)))
        rows = [r for payload in [first, *rest] for r in (payload.get("stocks") or [])]
        kept = 0
        for row in rows:
            code = str(row.get("itemCode") or "")
            name = str(row.get("stockName") or "").strip()
            if len(code) != 6 or not name:
                continue
            if str(row.get("stockEndType") or "stock").lower() != "stock":
                continue
            ticker = f"{code}{suffix}"
            if ticker in seen:          # 실시간 정렬이라 페이지 사이에 중복이 생긴다
                continue
            seen.add(ticker)
            out.append({"ticker": ticker, "name": name, "board": board, "sector": ""})
            kept += 1
        if total and len(rows) < total * 0.9:
            # 페이지 사이에 순위가 바뀌면 몇 행은 어긋난다. 그 이상 모자라면 응답이 바뀐 것이다.
            raise RuntimeError(f"네이버 상장목록 {board}: {total}행 중 {len(rows)}행만 받았다")
        if kept == 0:
            raise RuntimeError(f"네이버 상장목록 {board}: 보통주가 한 행도 없다 (응답 형태 변경?)")
    return out


# KRX KIND 가 실패하면(해외 IP 403 — Cloud Run 싱가포르) 이만큼은 다시 부르지 않는다.
# 예전에는 캐시가 빈 동안 **검색 한 번마다** KIND 로 나갔다 (timeout 30초).
_KIND_RETRY_SEC = 30 * 60
_kind_down_until = 0.0
# 목록을 원천에서 받는 일은 한 스레드만 — 캐시가 빈 순간 검색 요청 여럿이 동시에 KIND·네이버로
# 나가지 않게. 기다린 쪽은 받아 둔 값을 읽는다.
_listing_fetch_lock = threading.Lock()


def get_listed_all(refresh: bool = False) -> list[dict]:
    """전체 상장 종목. 메모리(10분) → DB 캐시 → KRX KIND (막히면 네이버 전 페이지) 에서 받아 저장(30일).

    둘 다 실패하면 [] — 호출자는 '목록 없음' 을 '종목 없음' 으로 읽지 않는다 (`listing_available`)."""
    global _kind_down_until

    if not refresh:
        cached = _common(_ALL_KEY)
        if cached:
            return cached
        if time.monotonic() < _kind_down_until:
            return _stale(_ALL_KEY) or []

    # 원천 조회는 한 스레드만. 기다린 쪽은 그사이 저장된 값을 읽는다 (refresh 는 직접 받는다).
    if not _listing_fetch_lock.acquire(timeout=60):
        logger.warning("한국 상장목록: 다른 요청의 수집을 60초 기다렸지만 끝나지 않았다 — 받아 둔 값으로 답한다")
        return _common(_ALL_KEY) or _stale(_ALL_KEY) or []
    try:
        if not refresh:
            cached = _common(_ALL_KEY)
            if cached:
                return cached
            if time.monotonic() < _kind_down_until:
                return _stale(_ALL_KEY) or []
        return _fetch_and_store_listing()
    finally:
        _listing_fetch_lock.release()


def _fetch_and_store_listing() -> list[dict]:
    global _kind_down_until
    from backend.db.market_cache import save_common

    source = "KRX KIND"
    try:
        rows = fetch_listed_from_krx()
    except Exception as e:
        logger.warning(f"KRX 상장목록 수집 실패 — 네이버 시총 전 페이지로 받는다: {e}")
        rows = []
    if not rows:
        source = "네이버"
        try:
            rows = fetch_listed_from_naver()
        except Exception as e:
            _kind_down_until = time.monotonic() + _KIND_RETRY_SEC
            logger.error(f"한국 상장목록을 KIND·네이버 어디서도 받지 못했다 — {_KIND_RETRY_SEC // 60}분 "
                         f"동안 다시 시도하지 않는다. 그동안 한국 종목 확인은 이름 사전(시총 상위)에만 "
                         f"기대고, 사전에도 없으면 '확인 불가'(503)로 답한다: {e}")
            return _common(_ALL_KEY) or _stale(_ALL_KEY) or []

    if rows:
        save_common(_ALL_KEY, rows, ttl_seconds=_LISTING_TTL_SEC)
        _remember(_ALL_KEY, rows)
        logger.info(f"한국 상장목록 {len(rows)}종목 저장 ({source})")
    return rows


def listing_available() -> bool:
    """전체 상장목록을 갖고 있는가 (원천을 부를 수 있다). False 면 '목록에 없다' 는 '없는 종목' 이 아니다."""
    return bool(get_listed_all())


# 상장목록의 DB 수명(30일)과, 수집기가 미리 새로 받는 나이(7일 — 신규 상장이 일주일 안에 들어온다).
_LISTING_TTL_SEC = 86400 * 30
_LISTING_REFRESH_AGE_SEC = 86400 * 7


def warm_listing() -> dict:
    """수집기(`/api/internal/collect-prices` · KR)가 부른다 — 상장목록이 없거나 오래됐으면 받아 둔다.

    목록은 요청이 처음 필요로 할 때 받았다(`get_listed_all`). 운영(Cloud Run 싱가포르)은 KIND 가
    403 이라 네이버 전 페이지로 받는데, 그게 **첫 한국 요청 안에서** 돌아 그 요청이 ~11초를 기다렸다.
    만료(30일) 직후의 첫 요청도 같다. 그래서 바깥(수집기)이 미리 채운다:

      · DB 에 있고 7일보다 젊으면 아무것도 안 한다 (DB 조회 한 번).
      · 없으면 받는다. 있지만 7일이 지났으면 새로 받는다 — 실패해도 옛 목록이 남은 수명 동안 쓰인다.
      · 원천이 둘 다 막혀 쉬는 중(`_kind_down_until`)이면 부르지 않는다 (20분마다 두드리지 않게).

    예외를 올리지 않는다 — 가격 수집을 막으면 안 된다. 결과는 dict 로 돌려주고 실패는 로그로 남긴다.
    """
    from backend.db.market_cache import get_common_entries
    entries = get_common_entries([_ALL_KEY])
    if entries is None:
        logger.warning("한국 상장목록 예열: DB 캐시를 읽지 못해 이번에는 건너뛴다")
        return {"action": "skipped", "reason": "db_unavailable"}
    hit = entries.get(_ALL_KEY)
    rows_now = hit[0] if hit else None
    age = None
    if rows_now:
        remaining = hit[1]
        age = None if remaining is None else max(0.0, _LISTING_TTL_SEC - float(remaining))
        if age is None or age < _LISTING_REFRESH_AGE_SEC:
            return {"action": "fresh", "rows": len(rows_now), "age_sec": age}
    if time.monotonic() < _kind_down_until:
        logger.warning("한국 상장목록 예열: 원천이 막혀 쉬는 중이라 건너뛴다 (목록 %s)",
                       "있음" if rows_now else "없음")
        return {"action": "skipped", "reason": "source_backoff"}
    action = "refreshed" if rows_now else "fetched"
    try:
        rows = get_listed_all(refresh=bool(rows_now))
    except Exception as e:
        logger.warning("한국 상장목록 예열 실패 (%s): %s", action, e, exc_info=True)
        return {"action": "failed", "reason": type(e).__name__}
    if not rows:
        # 원인(KIND·네이버 실패)은 _fetch_and_store_listing 이 이미 남겼다 — 여기서는 결과만.
        logger.warning("한국 상장목록 예열: 목록을 받지 못했다 — 첫 한국 요청이 다시 원천을 기다린다")
        return {"action": "failed", "reason": "empty"}
    logger.info("한국 상장목록 예열 %s — %d종목 (이전 나이 %s초)", action, len(rows),
                "없음" if age is None else int(age))
    return {"action": action, "rows": len(rows)}


# 네이버 시총 순위 — **JSON API 를 쓴다. HTML 을 긁지 않는다.**
#
# 예전에는 `finance.naver.com/sise/sise_market_sum.naver` 를 정규식으로 파싱했다.
# 네이버가 그 주소를 `stock.naver.com` 으로 **302 리다이렉트**하도록 바꿨고,
# 그쪽은 JS 로 그리는 페이지라 정규식이 한 행도 못 잡는다. 결과:
#
#     .KS 목표 200 중 0종목만 수집
#     .KQ 목표 150 중 0종목만 수집
#
# 그래서 한국 신호 스캔 유니버스가 **비어 있었다** — `/timing` 화면의 한국
# 매매 신호에 후보가 하나도 없다. 로그는 남고 있었지만(§1.3 대로) 아무도
# 그 줄을 읽지 않았다. 오늘 네 번째 "외부 계약이 움직였다" 다
# (야후 미확정 종가, dividendYield 단위, pandas Series(None), 그리고 이것).
#
# JSON API 는 마크업 변경에 훨씬 덜 취약하다. 필드가 사라지면 KeyError 로
# 즉시 드러나지, 0행으로 조용히 성공하지 않는다.
_NAVER_MV = "https://m.stock.naver.com/api/stocks/marketValue/{board}"

# 네이버 보드 이름 → 야후 티커 접미사
_NAVER_BOARDS = (("KOSPI", ".KS", KOSPI_TOP), ("KOSDAQ", ".KQ", KOSDAQ_TOP))


def _is_common_stock(code: str) -> bool:
    """보통주만 통과. KRX 종목코드는 보통주가 0 으로 끝난다.

    우선주(삼성전자우 005935)·ETN 은 신호 스캔에서 뺀다. 우선주는 보통주와
    거의 같이 움직여 같은 종목이 두 번 잡히는 데다 거래가 얇아 기술적 신호의
    신뢰도가 떨어진다. KOSPI 200 지수도 대부분의 우선주를 넣지 않는다.
    """
    return code.endswith("0")


def fetch_top_by_marketcap() -> tuple[list[str], dict[str, str]]:
    """네이버 금융에서 시총 상위 종목을 받아 (야후 티커 목록, 티커→종목명).

    종목명을 같이 돌려주는 이유: KRX KIND 상장목록은 해외 IP 에서 403 을 낸다.
    Cloud Run(싱가포르)에서는 그 경로가 통째로 막혀 화면에 종목 코드만 남는다
    ('044490.KQ' 만 보면 무슨 회사인지 알 수 없다). 어차피 시총 페이지에
    이름이 같이 있으므로 여기서 챙겨 두면 별도 조회가 필요 없다.
    """
    import requests

    sess = requests.Session()
    # Referer 가 없으면 API 가 거부한다.
    sess.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 Chrome/120",
        "Referer": "https://m.stock.naver.com/",
    })

    universe: list[str] = []
    names: dict[str, str] = {}
    seen: set[str] = set()
    funds: set[str] = set()
    for board, suffix, want in _NAVER_BOARDS:
        picked: list[str] = []
        page = 1
        # 우선주를 걸러내면 한 페이지에서 100개를 다 못 채우므로 넉넉히 돈다.
        while len(picked) < want and page <= 8:
            try:
                r = sess.get(_NAVER_MV.format(board=board),
                             params={"page": page, "pageSize": 100}, timeout=20)
                r.raise_for_status()
                rows = r.json().get("stocks") or []
            except Exception as e:
                logger.warning("네이버 시총 %s/page%d 실패: %s", board, page, e)
                break
            if not rows:
                break
            for row in rows:
                code = str(row.get("itemCode") or "")
                name = str(row.get("stockName") or "").strip()
                # 코드나 이름이 없으면 응답 형태가 바뀐 것이다. 조용히 넘기면
                # 다시 "0종목만 수집" 으로 돌아가므로 무엇이 비었는지 남긴다.
                if len(code) != 6 or not name:
                    logger.warning("네이버 시총 %s: 예상 밖의 행 %r", board, list(row)[:6])
                    continue
                # ETF·ETN 은 네이버가 `stockEndType` 으로 가른다 (Q-13). 필드가 없으면
                # 주식으로 본다 — 빠졌다고 전부 버리면 유니버스가 0 이 된다. 리츠·
                # 인프라·스팩은 'stock' 으로 오므로 이름 규칙으로 가린다.
                end_type = str(row.get("stockEndType") or "stock").lower()
                if end_type != "stock" or is_fund_name(name):
                    funds.add(f"{code}{suffix}")
                    continue
                if _is_common_stock(code):
                    ticker = f"{code}{suffix}"
                    # 페이지 사이에 중복이 생긴다. 이 API 는 시총 내림차순으로
                    # **실시간 정렬**하므로, page 1 을 받고 page 2 를 받는 사이에
                    # 순위가 바뀐 종목이 양쪽에 들어온다. 운영 캐시가 350종목인데
                    # 고유는 348 이었고, 그 중복이 yfinance 프레임의 **중복 열**이
                    # 되어 매매신호 스캔을 20분마다 죽이고 있었다
                    # (close_df[c] 가 Series 가 아니라 DataFrame 이 된다).
                    if ticker in seen:
                        continue
                    seen.add(ticker)
                    picked.append(ticker)
                    names[ticker] = name
            page += 1
        if len(picked) < want:
            logger.warning("%s 목표 %d 중 %d종목만 수집", suffix, want, len(picked))
        universe += picked[:want]
    if funds:
        _structural_funds.update(funds)
        logger.info("네이버 시총 순위에서 ETF·ETN·리츠·펀드 %d개를 유니버스에서 뺐다", len(funds))
    return universe, {t: n for t, n in names.items() if t in set(universe)}


def rebuild_scan_universe(max_probe: Optional[int] = None) -> dict:
    """시총 상위로 스캔 유니버스를 다시 만든다. **수집 작업에서만 호출한다.**

    종목당 1초가 넘는 조회라 전체를 훑으면 한 시간 가까이 걸린다. 요청 경로에서
    부르면 그대로 타임아웃이 난다.

    max_probe 를 주면 조회 대상을 그만큼으로 제한한다 — 한 번에 다 못 돌 때
    나눠 부르기 위한 것이다.
    """
    import yfinance as yf
    from backend.db.market_cache import get_common, save_common

    # ① 네이버 시총 순위가 있으면 그걸 쓴다 (2초). 아래 yfinance 경로는
    #    네이버가 막히거나 표 구조가 바뀌었을 때만 도는 폴백이다.
    fast, fast_names = fetch_top_by_marketcap()
    if len(fast) >= (KOSPI_TOP + KOSDAQ_TOP) * 0.8:
        save_common(_SCAN_KEY, fast, ttl_seconds=86400 * 7)
        _remember(_SCAN_KEY, fast)
        if _structural_funds:
            # 다른 인스턴스·예전 캐시(구조 신호 없이 만든 유니버스)도 같은 판정을 쓰게 남긴다.
            funds = sorted(set(_common(_FUND_KEY) or []) | _structural_funds)
            save_common(_FUND_KEY, funds, ttl_seconds=86400 * 30)
            _remember(_FUND_KEY, funds)
        if fast_names:
            # **덮어쓰지 않고 합친다.** 시총 상위 350종의 이름으로 통째로
            # 갈아치우면 그 밖의 종목은 화면에 코드만 남는다 (상장 전체는
            # 2,600종이 넘는다). 이 자리가 예전에는 안 도는 경로였는데
            # (네이버가 302 로 바뀌어 fast 가 항상 비었다) 그걸 고치자
            # 이름 사전이 2,651 → 350 으로 줄어드는 것으로 드러났다.
            #
            # 새로 받은 이름이 이기게 둔다 — 상장목록 캐시는 30일이고
            # 시총 페이지는 방금 받은 것이라 개명·재상장이 반영돼 있다.
            merged = dict(get_common(_NAME_KEY) or {})
            merged.update(fast_names)
            save_common(_NAME_KEY, merged, ttl_seconds=86400 * 7)
            _remember(_NAME_KEY, merged)
        logger.info(f"한국 스캔 유니버스 {len(fast)}종목 (네이버 시총순)")
        return {"ok": True, "universe": len(fast), "source": "naver", "remaining": 0}
    logger.warning(f"네이버 시총 수집 부족({len(fast)}종목) — yfinance 폴백")

    listed = get_listed_all()
    if not listed:
        return {"ok": False, "reason": "상장목록 없음"}

    # 이미 조회해 둔 시총이 있으면 재사용한다 (중간에 끊겨도 진척이 남는다).
    caps: dict[str, float] = dict(get_common("kr_market_caps") or {})

    todo = [r["ticker"] for r in listed if r["ticker"] not in caps]
    if max_probe:
        todo = todo[:max_probe]

    for t in todo:
        try:
            cap = (yf.Ticker(t).info or {}).get("marketCap")
            if cap:
                caps[t] = float(cap)
        except Exception:
            continue

    save_common("kr_market_caps", caps, ttl_seconds=86400 * 7)

    by_board: dict[str, list[str]] = {".KS": [], ".KQ": []}
    for r in listed:
        t = r["ticker"]
        if t in caps:
            by_board[".KS" if t.endswith(".KS") else ".KQ"].append(t)
    for suffix in by_board:
        by_board[suffix].sort(key=lambda t: caps.get(t, 0), reverse=True)

    universe = by_board[".KS"][:KOSPI_TOP] + by_board[".KQ"][:KOSDAQ_TOP]
    remaining = sum(1 for r in listed if r["ticker"] not in caps)

    # 목표에 못 미치면 **짧은 TTL** 로 저장한다.
    #
    # 네이버 경로는 `>= 목표의 80%` 일 때만 저장하는데(반쪽 유니버스가 7일
    # 굳으면 그동안 코스닥 신호가 통째로 없고 그게 "후보 없음" 으로 보인다),
    # 이 폴백 경로에는 그 가드가 없어 몇 종목만 훑고 끝난 결과도 7일짜리로
    # 저장했다. max_probe 를 주면 그게 정상 경로가 되므로 더 위험하다.
    #
    # 지금 있는 것은 쓰되(빈 것보다 낫다) 다음 주기가 이어받도록 짧게 둔다.
    enough = len(universe) >= (KOSPI_TOP + KOSDAQ_TOP) * 0.8
    ttl = 86400 * 7 if enough else 1800
    save_common(_SCAN_KEY, universe, ttl_seconds=ttl)
    _remember(_SCAN_KEY, universe)

    logger.info("한국 스캔 유니버스 %d종목 (시총 조회 완료 %d, 남음 %d, TTL %ds)",
                len(universe), len(caps), remaining, ttl)
    if not enough:
        logger.warning(
            "한국 스캔 유니버스가 목표(%d)에 못 미친다 — %d종목만 저장했고 %d종목이 "
            "남았다. 다음 주기가 이어받는다.",
            KOSPI_TOP + KOSDAQ_TOP, len(universe), remaining)
    return {
        "ok": enough, "universe": len(universe),
        "probed": len(caps), "remaining": remaining,
    }


def get_scan_universe() -> list[str]:
    """신호 스캔 대상 (KOSPI 상위 200 + KOSDAQ 상위 150).

    캐시가 비어 있으면 빈 리스트를 돌려준다 — 여기서 만들지 않는다.
    요청 처리 중에 한 시간짜리 작업을 시작하면 안 된다.

    ETF·ETN·리츠·펀드는 뺀다 (ISSUES Q-13, `drop_funds`). 새로 만드는 유니버스는 이미
    구조 신호로 걸러져 있고, 그 전에 저장된 목록(7일)은 여기서 이름 규칙으로 걸러진다.
    수집기·스캔·페어가 전부 이 함수를 지나므로 한 자리에서 거른다.
    """
    u = _common(_SCAN_KEY) or []
    return drop_funds(list(u)) if u else []


# ── ETF·ETN 목록 (검색·이름·종목 확인용) ──────────────────────────────────────
#
# 상장목록(KRX KIND · 네이버 시총 전 페이지)은 **상장법인**만 담는다 — ETF·ETN 이 없다. 그래서
# 'KODEX 200' · '069500' 이 검색에도 종목 확인(ticker-exists)에도 없었다: 페어는 "KODEX 200 은(는) 현재
# 선택한 시장의 종목이 아닙니다", 국면은 "069500 데이터 없음" (QA 2026-11-30). 시세는 멀쩡히 있는데.
#
# **스캔·페어 유니버스에는 넣지 않는다** (Q-13 — `get_scan_universe` 가 거른다). 여기 목록은 검색·이름·
# 종목 확인에만 쓰고, 거꾸로 `is_fund` 의 구조 신호로도 쓴다 (유니버스에서 빼는 근거가 하나 더).
#
# 출처는 네이버 금융 ETF·ETN 목록 JSON (한 요청씩, 키 불필요 — 2026-11-30 실측 ETF 1,191 · 응답은
# text/plain EUC-KR 이지만 JSON 이다). ETF·ETN 은 모두 유가증권시장 상장이라 야후 접미사는 .KS 다.
# 인스턴스·요청이 여럿이어도 shared_cache 로 하루 한 번만 받는다. ETF 목록이 비면 실패다 (빈 목록을
# 저장하지 않는다 — §2.3). ETN 은 곁들이는 것이라 실패해도 ETF 만으로 저장하되 짧게 둔다.
_ETF_KEY = "kr_etf_listing:v1"
_ETF_TTL = 86400
_ETF_PARTIAL_TTL = 3600
_ETF_NEG_TTL = 1800
_NAVER_ETF_URL = "https://finance.naver.com/api/sise/etfItemList.nhn"
_NAVER_ETN_URL = "https://finance.naver.com/api/sise/etnItemList.nhn"


def fetch_etf_etn_from_naver() -> dict:
    """네이버 ETF·ETN 목록 → {"rows": [{ticker, name, kind}], "etn_ok": bool}. ETF 가 없으면 예외.

    ETF 는 순자산(시총) 내림차순 — 검색이 그 순서로 큰 것부터 보여 준다."""
    import requests

    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                             "AppleWebKit/537.36 Chrome/120",
               "Referer": "https://finance.naver.com/"}

    def _items(url: str, params: dict, field: str) -> list:
        r = requests.get(url, params=params, headers=headers, timeout=20)
        r.raise_for_status()
        return ((r.json() or {}).get("result") or {}).get(field) or []

    rows: list[dict] = []
    seen: set[str] = set()

    def _add(items: list, kind: str) -> int:
        n = 0
        for it in items:
            code = str(it.get("itemcode") or "").strip().upper()
            name = str(it.get("itemname") or "").strip()
            if not re.fullmatch(r"[0-9A-Z]{6}", code) or not name:
                continue
            t = f"{code}.KS"
            if t in seen:
                continue
            seen.add(t)
            rows.append({"ticker": t, "name": name, "kind": kind})
            n += 1
        return n

    n_etf = _add(_items(_NAVER_ETF_URL, {"etfType": 0, "targetColumn": "market_sum",
                                         "sortOrder": "desc"}, "etfItemList"), "etf")
    if n_etf == 0:
        raise RuntimeError("네이버 ETF 목록이 비었다 (응답 형태 변경?)")
    etn_ok = True
    try:
        _add(_items(_NAVER_ETN_URL, {}, "etnItemList"), "etn")
    except Exception as e:
        etn_ok = False
        logger.warning("네이버 ETN 목록 실패 — ETF 만으로 둔다 (1시간 뒤 다시): %s", e)
    return {"rows": rows, "etn_ok": etn_ok}


def etf_listing(fetch: bool = True) -> "list[dict]":
    """한국 ETF·ETN [{ticker, name, kind}]. `fetch=False` 면 받아 둔 것만 (네트워크 없음). 못 받으면 []."""
    from backend.services import shared_cache as sc
    if not fetch:
        # 받아 둔 것만 — 이 모듈의 메모리(10분, 없음도 기억) → DB. `is_fund` 가 종목마다 부른다.
        try:
            val = _common(_ETF_KEY, remember_empty=True)
        except Exception:
            logger.warning("한국 ETF 목록 캐시 조회 실패", exc_info=True)
            return []
        return list(val.get("rows") or []) if isinstance(val, dict) else []
    val = sc.get_or_fetch(
        _ETF_KEY, fetch_etf_etn_from_naver, ttl=_ETF_TTL, neg_ttl=_ETF_NEG_TTL,
        ttl_of=lambda v: _ETF_TTL if (v or {}).get("etn_ok") else _ETF_PARTIAL_TTL,
        label="한국 ETF·ETN 목록")
    if not isinstance(val, dict):
        return []
    _remember(_ETF_KEY, val)          # fetch=False 쪽 메모리도 같은 값을 보게
    return list(val.get("rows") or [])


_etf_index_memo: "tuple[int, int, dict] | None" = None


def _etf_code_index(rows: "list[dict]") -> "dict[str, dict]":
    """6자리 코드 → ETF·ETN 행. 같은 목록이면 다시 만들지 않는다."""
    global _etf_index_memo
    memo = _etf_index_memo
    key = (len(rows), rows[0].get("ticker") if rows else None, rows[-1].get("ticker") if rows else None)
    if memo is not None and memo[0] == hash(key):
        return memo[2]
    idx = {str(r.get("ticker") or "").upper().split(".")[0]: r for r in rows if r.get("ticker")}
    _etf_index_memo = (hash(key), len(rows), idx)
    return idx


# 지수 — 검색어 '코스피' 로 ^KS11 을 찾는다 (QA 2026-11-30: 국면 입력칸에 '코스피' 를 치면 결과가 없었다).
# 보이는 이름은 화면의 지수 이름(frontend lib/indexNames.ts)과 같다. 포트폴리오에 담으려 하면 거래 검증이
# "지수는 보유 종목으로 등록할 수 없습니다" 로 막는다 (routers/portfolio).
_INDEX_ENTRIES = (
    ("^KS11",  "코스피",    ("코스피", "KOSPI", "코스피지수", "KOSPI지수")),
    ("^KQ11",  "코스닥",    ("코스닥", "KOSDAQ", "코스닥지수", "KOSDAQ지수")),
    ("^KS200", "코스피200", ("코스피200", "KOSPI200", "코스피 200", "KOSPI 200")),
)


# 검색 별칭 — **사람이 치는 말 → 목록에 적힌 표기** (ISSUES Q-14). 한 곳에 둔다.
# 앞부분 치환이다: '엘지전자' → 'LG전자', '에스케이하이닉스' → 'SK하이닉스'. 긴 것부터 본다
# ('케이티앤지' 가 '케이티' 보다 먼저). 작게 유지한다 — 목록에 실제로 있는 표기로만 바꾼다.
_NAME_ALIASES = {
    # 로마자 회사명의 한글 읽기
    "네이버": "NAVER", "엘지": "LG", "에스케이": "SK", "케이티앤지": "KT&G", "케이티": "KT",
    "포스코": "POSCO", "씨제이": "CJ", "케이비": "KB", "에이치디": "HD", "지에스": "GS",
    "엘에스": "LS", "디비": "DB", "에쓰오일": "S-OIL", "에스오일": "S-OIL", "비엔케이": "BNK",
    "에이치엠엠": "HMM", "케이씨씨": "KCC",
    # 한글 회사명의 로마자 표기
    "samsung": "삼성", "hyundai": "현대", "kakao": "카카오", "kia": "기아",
    "celltrion": "셀트리온", "hanwha": "한화", "lotte": "롯데", "hynix": "하이닉스",
    "naver": "NAVER", "doosan": "두산", "posco": "POSCO",
}
_ALIAS_KEYS = sorted(_NAME_ALIASES, key=len, reverse=True)

# 뉴스 검색어 — 화면 이름이 로마자인데 한국 기사는 한글로 쓰는 종목 (naver_news).
_NEWS_QUERY_NAME = {"NAVER": "네이버"}


def _query_variants(q: str) -> "list[str]":
    """검색어 → 대조할 표기들 (대문자). 원래 검색어가 첫째다."""
    base = q.strip()
    out: list[str] = []

    def _add(s: str) -> None:
        s = s.strip().upper()
        if s and s not in out:
            out.append(s)

    _add(base)
    _add(base.replace(" ", ""))
    low = base.replace(" ", "").lower()
    for k in _ALIAS_KEYS:
        if low.startswith(k):
            _add(_NAME_ALIASES[k] + base.replace(" ", "")[len(k):])
            break
    return out


def news_query_name(ticker: str) -> str:
    """뉴스를 찾을 한국어 종목명. 모르면 '' — 코드로 찾지 않는다 (코드가 든 아무 기사나 나온다)."""
    t = (ticker or "").upper().strip()
    name = name_map().get(t) or ((lookup(t) or {}).get("name") or "")
    return _NEWS_QUERY_NAME.get(name, name)


# 검색 정렬용 시총 순위 — 스캔 유니버스가 비었을 때만 쓰는 예비 (`search_rank`).
_CAP_RANK_KEY = "kr_cap_rank:v1"
_CAP_RANK_TTL = 86400
_CAP_RANK_PARTIAL_TTL = 1800
_CAP_RANK_NEG_TTL = 1800


def _fetch_cap_rank() -> "list[str] | None":
    """네이버 시총 순위(KOSPI 상위 → KOSDAQ 상위, 보통주). 한 행도 없으면 None — 실패로 기억된다."""
    universe, _names = fetch_top_by_marketcap()
    return list(universe) or None


def search_rank() -> "dict[str, int]":
    """티커 → 시총 순위 (작을수록 크다). 검색 결과의 같은 묶음 안 정렬에 쓴다.

    스캔 유니버스(수집기가 네이버 시총순으로 7일마다 채운다)가 있으면 그것. **비어 있으면** — 수집기를
    끈 로컬·개발 DB, 운영의 유니버스 캐시가 비었거나 만료된 사이 — 같은 네이버 시총 순위를 공용 캐시로
    한 번 받아 쓴다 (`kr_cap_rank:v1`, 하루). 예전에는 빈 유니버스면 순위가 통째로 없어 이름 길이 →
    코드 순이 됐다: '삼성' 이 삼성화재·삼성제약·삼성전자 순이라 Enter 가 삼성화재를 골랐고, 'SK'
    상위 5개에 SK하이닉스가 없었다 (점검 2026-12-04).

    예비 순위도 못 받으면 {} — 그때만 이름 길이 순으로 떨어지고, 실패는 shared_cache 가 로그로 남긴다
    (30분 동안 다시 묻지 않는다 — 검색은 타자마다 오므로 실패가 네이버를 두드리지 않게).
    """
    universe = get_scan_universe()
    if not universe:
        from backend.services import shared_cache as sc
        want = KOSPI_TOP + KOSDAQ_TOP
        got = sc.get_or_fetch(
            _CAP_RANK_KEY, _fetch_cap_rank, ttl=_CAP_RANK_TTL, neg_ttl=_CAP_RANK_NEG_TTL,
            # 한쪽 보드만 받았으면(페이지 실패) 짧게 — 다음에 다시 채운다.
            ttl_of=lambda v: _CAP_RANK_TTL if len(v or []) >= want * 0.8 else _CAP_RANK_PARTIAL_TTL,
            label="한국 시총 순위 (검색 정렬 예비)")
        universe = [t for t in (got or []) if isinstance(t, str)]
    return {t: i for i, t in enumerate(universe)}


def search_listed(query: str, limit: int = 5, include_index: bool = False) -> list[dict]:
    """한국 상장 종목 검색. 종목명과 종목코드 둘 다로 찾는다.

    사용자는 '삼성전자'로도 '005930'으로도 찾는다. 정렬은 사람이 기대하는
    순서 — 코드·이름 완전일치 → 이름이 검색어로 시작 → 이름에 포함 — 로 둔다.
    '삼성'을 쳤을 때 '삼성전자'보다 '에스원(구 삼성...)'이 위에 오면 안 된다.

    **이름이 두 벌이다.** KRX 상장목록은 정식명('케이티'·'현대자동차'·
    '한국전력공사'), 화면이 쓰는 이름 사전(name_map)은 통칭('KT'·'현대차'·
    '한국전력')이다. 예전에는 상장목록만 검색해서, 화면에 'KT' 로 보이는
    종목을 'KT' 로 치면 상위 5개에 KT 가 없었고(KTcs·KTis…), 'KT&G'·
    'KODEX 200' 은 결과가 아예 없었다. 한국 화면이 종목을 이름으로만 보여
    주게 되면서 — 코드를 안 보여 주니 사람은 **보이는 이름**을 친다 — 이
    어긋남이 곧바로 "못 찾음" 이 됐다. 그리고 목록 첫 줄이 Enter 의 답이라
    순서가 틀리면 엉뚱한 종목이 골라진다.

    그래서 두 이름 모두로 찾고, 돌려주는 이름은 **화면과 같은 이름**(사전 우선)
    이다. 사전에만 있는 종목(ETF 등)도 찾는다. 상장목록에 같은 종목이 두 번
    있는 경우가 있어 티커로 접는다.

    **사람이 치는 말과 목록의 표기가 다를 때**는 별칭(`_NAME_ALIASES`)으로 검색어를
    하나 더 만든다 — '네이버' → 'NAVER', '엘지전자' → 'LG전자', 'samsung' → '삼성'
    (ISSUES Q-14: '네이버' 가 결과 없음이었다). 띄어쓰기도 무시한다 ('SK 하이닉스').
    세 목록은 메모리 캐시라(`_common`) 검색 한 번은 DB 를 기다리지 않는다.
    """
    q = (query or "").strip()
    if not q:
        return []
    variants = _query_variants(q)

    display = name_map()
    candidates: dict[str, set[str]] = {}
    for row in get_listed_all():
        t = row.get("ticker")
        if t:
            candidates.setdefault(t, set()).add(row.get("name", "") or "")
    for t, n in display.items():
        candidates.setdefault(t, set()).add(n or "")
    # ETF·ETN (상장목록에 없다 — 위 `etf_listing`). 순자산 순위는 같은 묶음 안의 정렬에 쓴다.
    etf_rank: dict[str, int] = {}
    for i, row in enumerate(etf_listing()):
        t = row.get("ticker")
        if t:
            candidates.setdefault(t, set()).add(row.get("name", "") or "")
            etf_rank.setdefault(t, i)
    # 지수 — 이름이 여럿이고 보이는 이름은 하나 (`_INDEX_ENTRIES`).
    shown_name: dict[str, str] = {}
    # 지수는 **요청한 자리만** (`include_index` — 국면·종목 상세 검색). 포트폴리오·최적화 칸은 지수를 담을 수
    # 없다 — 거기서 '코스피' 가 ^KS11 로 풀려 최적화에 들어갔다 (2026-11-30 검증).
    for t, shown, aliases in (_INDEX_ENTRIES if include_index else ()):
        candidates.setdefault(t, set()).update(aliases)
        shown_name[t] = shown

    exact, starts, contains = [], [], []
    for t, names in candidates.items():
        code = t.split(".")[0]
        ups = {n.upper() for n in names if n}
        ups |= {n.replace(" ", "") for n in ups}
        shown = shown_name.get(t) or display.get(t) or next((n for n in sorted(names) if n), "")
        row = {"ticker": t, "name": shown}
        group = None
        for v in variants:
            if code == v or v in ups:
                group = 0
                break
            if code.startswith(v) or any(n.startswith(v) for n in ups):
                group = 1 if group is None else min(group, 1)
            elif group is None and any(v in n for n in ups):
                group = 2
        if group is not None:
            (exact, starts, contains)[group].append(row)

    # 같은 묶음 안에서는 큰 회사를 먼저 보여준다. 이름 길이로만 정렬하면
    # '삼성'을 쳤을 때 삼성제약이 삼성전자보다 앞에 온다(둘 다 네 글자라
    # 종목코드 순으로 밀린다) — 사용자가 찾던 것은 거의 항상 큰 쪽이다.
    # 유니버스 밖에서는 상장법인이 ETF·ETN 보다 앞이고, ETF·ETN 끼리는 순자산이 큰 것부터다
    # ('KODEX' → KODEX 200 이 첫 줄).
    ranks = search_rank()
    big = len(ranks) + 1
    for group in (exact, starts, contains):
        group.sort(key=lambda r: (ranks.get(r["ticker"], big), r["ticker"] in etf_rank,
                                  etf_rank.get(r["ticker"], 0), len(r["name"]), r["ticker"]))

    return (exact + starts + contains)[:limit]


def lookup(ticker: str) -> Optional[dict]:
    """한국 상장 목록에서 티커를 찾는다. 없으면 None.

    ticker_universe.lookup() 의 한국판이다. 그쪽은 미국 상장 목록만 담고 있어
    '005930.KS' 를 찾지 못하고, 시세 조회 전 존재 확인에서 걸러버린다 —
    실제로 그래서 한국 종목 현재가가 전부 404 였다.
    """
    sym = (ticker or "").upper().strip()
    if not sym:
        return None
    # 접미사는 무시하고 6자리 코드로 맞춘다.
    #
    # 사용자가 '.KS' 를 알 이유가 없고(005930 만 쳐도 찾아야 한다), 같은 종목이
    # 자료에 따라 .KS/.KQ 로 다르게 적히기도 한다. 정확히 일치를 요구하면
    # ticker-exists 는 찾는데 ticker-price 는 404 를 내는 어긋남이 생긴다 —
    # 실제로 삼성전자가 그렇게 조회되지 않았다.
    code = sym.split(".")[0]
    try:
        row = _code_index(get_listed_all()).get(code)
        if row is not None:
            return {"ticker": row["ticker"], "name": row.get("name") or "", "is_etf": False}
    except Exception as e:
        logger.warning(f"korea_universe 조회 실패 ({sym}): {e}")
    # 상장목록에 없으면 이름 사전(네이버 시총 상위)에서. 상장목록이 비어 있는 동안(KIND·네이버
    # 전 페이지 둘 다 실패) 사전에 있는 종목까지 '없는 종목' 이 되지 않게 — 검색은 사전으로
    # 찾아 주는데 현재가·매수 확인은 404 였다 (2026-11-27 운영). **받아 둔 사전만** 본다 —
    # 없는 코드 하나 확인하려고 네이버로 나가지 않는다 (사전은 검색·이름 표시가 채운다).
    # ETF·ETN — 상장목록(상장법인)에 없다 (`etf_listing`).
    try:
        row = _etf_code_index(etf_listing()).get(code)
        if row is not None:
            return {"ticker": row["ticker"], "name": row.get("name") or "", "is_etf": True}
    except Exception as e:
        logger.warning(f"korea_universe ETF 조회 실패 ({sym}): {e}")
    if re.fullmatch(r"\d{6}", code):
        try:
            names = _common(_NAME_KEY) or _stale(_NAME_KEY) or {}
            for t in (f"{code}.KS", f"{code}.KQ"):
                if names.get(t):
                    return {"ticker": t, "name": names[t], "is_etf": False}
        except Exception as e:
            logger.warning(f"korea_universe 이름 사전 조회 실패 ({sym}): {e}")
    return None


_index_memo: "tuple[int, int, dict] | None" = None


def _code_index(rows: "list[dict]") -> "dict[str, dict]":
    """6자리 코드 → 상장목록 행 (첫 행). 같은 목록 객체면 다시 만들지 않는다.

    `get_listed_all()` 은 메모리 캐시라 같은 객체를 돌려준다 — 2,600행을 매 조회마다
    훑던 것(ticker-exists 한 번에 0.5초대)이 사전 조회가 된다.
    """
    global _index_memo
    memo = _index_memo
    if memo is not None and memo[0] == id(rows) and memo[1] == len(rows):
        return memo[2]
    idx: dict[str, dict] = {}
    for row in rows:
        t = (row.get("ticker") or "").upper()
        if t:
            idx.setdefault(t.split(".")[0], row)
    _index_memo = (id(rows), len(rows), idx)
    return idx


def cached_name_dict() -> "dict[str, str]":
    """시총 상위 티커 → 종목명 사전 — **받아 둔 캐시만** (메모리 → DB, 네트워크 없음). 없으면 빈 사전.

    직접 시나리오 글의 사후 점검(`ai_analysis.check_direct_scope`)이 종목명 언급을 찾는 데 쓴다.
    예외는 올린다 — 호출자가 경고를 남기고 건너뛴다.
    """
    return dict(_common(_NAME_KEY) or _stale(_NAME_KEY) or {})


def cached_name(ticker: str) -> str:
    """한국 종목명 — **받아 둔 캐시만** 본다 (메모리 → DB `common_cache`, 네트워크 없음). 모르면 ''.

    `name_map` 과 같은 겹을 같은 순서(위가 이긴다)로 본다: 시총 상위 이름(`_NAME_KEY`) → 상장
    전체(`_ALL_KEY`) → ETF·ETN(`etf_listing(fetch=False)`). 사용자 문장(원장 검증 400 등)이 쓰기 락
    안에서 부른다 — 원천 조회(네이버 2초)를 락 안에서 하지 않게 캐시만 본다 (§2.2).

    예전 호출자(`routers/portfolio._ticker_label`)는 시총 상위 사전만 봤다. 그 사전은 수집기의
    유니버스 재생성이 7일 TTL 로 다시 쓰는 값이라, 수집이 멈춘 동안(로컬·개발 DB — 실측 2026-12-04
    키 없음) 상장목록(2,772종)이 캐시에 있어도 "2026-12-03 시점 005930.KS 보유 수량(20주)보다…",
    "이 거래를 지우면 035720.KS 매도 1건의…" 로 코드가 나갔다.
    """
    t = str(ticker or "").upper().strip()
    if not t:
        return ""
    try:
        names = _common(_NAME_KEY) or _stale(_NAME_KEY) or {}
        name = str(names.get(t) or "").strip()
        if name:
            return name
        code = t.split(".")[0]
        listed = _common(_ALL_KEY) or _stale(_ALL_KEY) or []
        # 6자리 코드는 코스피·코스닥을 통틀어 하나다 — 접미사(.KS/.KQ)가 어긋나도 같은 회사다.
        row = _code_index(listed).get(code) if listed else None
        name = str((row or {}).get("name") or "").strip()
        if name:
            return name
        row = _etf_code_index(etf_listing(fetch=False)).get(code)
        return str((row or {}).get("name") or "").strip()
    except Exception:
        logger.warning("한국 종목명 캐시 조회 실패 (%s) — 문장에 종목 코드를 쓴다", t, exc_info=True)
    return ""


# 이름 사전이 비었을 때 시총 페이지를 다시 부르지 않는 시간 (실패가 요청마다 네이버를 두드리지 않게).
_TOP_NAMES_RETRY_SEC = 30 * 60
_top_names_retry_after = 0.0


def name_map() -> dict[str, str]:
    """티커 → 종목명 — **한국 종목 이름의 단일 출처.** 화면·리포트에 코드 대신 이름을 보일 때 쓴다.

    세 겹을 아래에서 위로 쌓는다 (위가 이긴다):
      ① ETF·ETN — 네이버 ETF 목록 (`etf_listing`, shared_cache 하루 한 번)
      ② 상장 전체 — KIND / 네이버 전 페이지 (`get_listed_all`, DB 30일 · 수집기가 7일마다 예열)
      ③ 시총 상위 — 네이버 시총 페이지 (`_NAME_KEY`, 수집기의 유니버스 재생성이 갱신 — 개명이 빨리 든다)

    예전에는 ③ 이 있으면 ③ + ① 만 돌려줬다. ③ 은 유니버스 재생성이 시총 상위 350종으로 다시
    쓰는 값이라(만료된 사전 위에 합치면 350종만 남는다 — 개발 DB 실측 354종 vs 상장목록 2,662종)
    휴니드테크놀러지스·기가레인 같은 중소형주는 이름 사전에 없었다. 보유 표는 종목별
    조회(`markets.name_map_for` → 상장목록)로 이름을 찾아 이름이 보였지만, 이 사전을 그대로 내려받는
    화면(`/api/market/ticker-names` — 거래 내역·실적표·차트 툴팁·종목 상세)은 코드를 그렸다
    (운영 신고 2026-11-30). 그래서 ② 를 언제나 바닥에 깐다.

    요청마다 원천으로 나가지 않는다 — ①·② 는 받아 둔 캐시이고(없을 때만 각자의 단일 수집),
    ③ 은 ①·② 가 모두 비었을 때만 직접 받는다(실패하면 30분 쉰다). 못 찾은 종목은 사전에 없고,
    부르는 쪽이 코드로 떨어진다 (빈 이름을 넣지 않는다).
    """
    names: dict[str, str] = {}
    try:
        names.update({r["ticker"]: r["name"] for r in etf_listing()
                      if r.get("ticker") and (r.get("name") or "").strip()})
    except Exception as e:
        logger.warning("한국 ETF·ETN 이름 조회 실패 — ETF 는 코드로 보일 수 있다: %s", e)
    try:
        names.update({r["ticker"]: r["name"] for r in get_listed_all()
                      if r.get("ticker") and (r.get("name") or "").strip()})
    except Exception as e:
        logger.warning("상장목록에서 종목명 조회 실패 — 시총 상위 밖 종목은 코드로 보일 수 있다: %s", e)
    top = _top_names(listing_known=bool(names))
    names.update({t: n for t, n in (top or {}).items() if t and (n or "").strip()})
    if not names:
        logger.warning("한국 종목명을 한 곳에서도 받지 못했습니다 — 화면에 코드만 나옵니다")
    return names


def _top_names(listing_known: bool) -> "dict[str, str]":
    """시총 상위 이름 (③). 캐시(메모리 10분 → DB) 에 없고 다른 겹도 비었을 때만 네이버에서 받는다."""
    global _top_names_retry_after
    from backend.db.market_cache import save_common

    # 메모리(10분) → DB (Q-14: 첫 로드 10초). 목록이 이미 있으면 비었어도 원천을 부르지 않으므로
    # 빈 결과를 다시 묻는 간격을 둔다 (`_EMPTY_RETRY_SEC`) — 없으면 원천 판단 전에 DB 를 새로 읽는다.
    cached = ((_common_or_recent_empty(_NAME_KEY) if listing_known else _common(_NAME_KEY))
              or _stale(_NAME_KEY))
    if cached:
        return cached
    # 상장목록·ETF 로 이미 이름이 있으면 시총 페이지를 기다리지 않는다 — 수집기가 채운다.
    if listing_known or time.monotonic() < _top_names_retry_after:
        return {}
    try:
        _, top = fetch_top_by_marketcap()
    except Exception as e:
        logger.warning("네이버 종목명 수집 실패 — %d분 동안 다시 부르지 않는다: %s",
                       _TOP_NAMES_RETRY_SEC // 60, e)
        top = {}
    if top:
        save_common(_NAME_KEY, top, ttl_seconds=86400 * 7)
        _remember(_NAME_KEY, top)
    else:
        # 빈 사전을 캐시에 넣으면 그 상태가 7일 굳는다 — 저장하지 않고 잠시 쉰다.
        _top_names_retry_after = time.monotonic() + _TOP_NAMES_RETRY_SEC
    return top
