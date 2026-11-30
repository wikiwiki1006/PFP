"""
services/naver_news.py
──────────────────────
한국 종목·시장 뉴스 — 네이버 뉴스 검색 (ISSUES Q-3, 운영자 결정 2026-11-23).

예전 한국 뉴스 탭은 야후 검색(^KS11·^KQ11·USDKRW=X, 종목 코드)을 썼다. 삼성전자·
SK하이닉스·NAVER 보유 계정에 영문 일반 시장 기사 4건이 떴고, 그중 2건은 미국 회사
(Lumentum, Tower Semiconductor)의 6일 전 기사였다. 야후는 한국 종목 기사를 거의 갖고
있지 않다. 여기서는 **한국어 종목명**으로 네이버 뉴스를 찾는다 (코드로 찾으면 '005930'
이 든 아무 기사나 나온다).

## 출처 두 곳 — 순서대로 시도한다

1. **NAVER API HUB** (NAVER Cloud). developers.naver.com 의 검색 API 신규 등록이
   2026-07-31 에 닫혀 여기로 옮겨 갔다. 운영자가 신청 중.
     GET https://naverapihub.apigw.ntruss.com/search/v1/news  (query·display·start·sort)
     헤더 X-NCP-APIGW-API-KEY-ID / X-NCP-APIGW-API-KEY
     키   NAVER_API_HUB_CLIENT_ID / NAVER_API_HUB_CLIENT_SECRET
   본문은 items[title, originallink, link, description, pubDate] 로 같다고 하지만 공식
   안내는 API Gateway 를 지나 본문·헤더·오류 형식이 다를 수 있다고 한다 — 방어적으로
   읽는다 (`_items_of`, `_error_summary`).
2. **개발자센터** (예전 경로).
     GET https://openapi.naver.com/v1/search/news.json
     헤더 X-Naver-Client-Id / X-Naver-Client-Secret
     키   NAVER_SEARCH_CLIENT_ID/SECRET, 없으면 로그인 앱의 NAVER_CLIENT_ID/SECRET.
   로그인 앱에는 '검색' 권한이 없어 지금은 401 `errorCode 024 "Scopes are Empty"` 다
   (2026-11-23 실측).

## 실패는 예외다 — 빈 목록이 아니다

두 곳 모두 못 쓰면(키 없음·401/403/429·네트워크·응답 형태 변화) `NaverNewsUnavailable`
을 올린다. 호출자(`market_data.get_portfolio_news`)가 예전 경로(야후)로 내려간다. 빈
목록은 "그 검색어의 기사가 정말 없다" 일 때만이다. 기사를 지어내지 않는다.

출처마다 실패하면 `_DOWN_SECONDS` 동안 다시 부르지 않고(요청마다 401 을 받으러 가지
않는다), 그 창이 열릴 때 **한 번만** 경고를 남긴다. 한쪽이 죽어도 다른 쪽은 계속 쓴다.
"""
from __future__ import annotations

import html
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Optional

logger = logging.getLogger(__name__)

_TIMEOUT = 6
_CACHE_TTL = 15 * 60          # 검색어별 결과 15분
_DOWN_SECONDS = 10 * 60       # 실패 후 그 출처를 이만큼은 부르지 않는다
_MAX_DISPLAY = 100            # API 상한
_MAX_START = 1000             # API 의 start 상한
_MAX_PAGES = 5                # search_news(pages=) 상한 — 한 검색에 최대 5번 요청
_PAGE_GAP_S = 0.2             # 쪽 사이 간격 — 연달아 두드려 429 를 부르지 않게
_PARTIAL_TTL = 60             # 다음 쪽이 실패해 덜 받은 결과는 이만큼만 캐시한다

_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class _Provider:
    name: str
    url: str
    env_pairs: tuple            # ((id_env, secret_env), ...) — 앞의 것이 먼저
    id_header: str
    secret_header: str


PROVIDERS = (
    _Provider("api_hub", "https://naverapihub.apigw.ntruss.com/search/v1/news",
              (("NAVER_API_HUB_CLIENT_ID", "NAVER_API_HUB_CLIENT_SECRET"),),
              "X-NCP-APIGW-API-KEY-ID", "X-NCP-APIGW-API-KEY"),
    _Provider("developers", "https://openapi.naver.com/v1/search/news.json",
              (("NAVER_SEARCH_CLIENT_ID", "NAVER_SEARCH_CLIENT_SECRET"),
               ("NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET")),
              "X-Naver-Client-Id", "X-Naver-Client-Secret"),
)

_state_lock = threading.Lock()
_down_until: "dict[str, float]" = {}
_down_reason: "dict[str, str]" = {}


class NaverNewsUnavailable(Exception):
    """네이버 뉴스 검색을 지금 쓸 수 없다 (키·권한·네트워크·응답 형태). 호출자가 폴백한다."""


def credentials(provider: "_Provider | None" = None) -> Optional[tuple[str, str]]:
    """(id, secret). provider 를 안 주면 개발자센터 키 (예전 호출과 같다). 없으면 None."""
    p = provider or PROVIDERS[1]
    for id_env, secret_env in p.env_pairs:
        cid, sec = (os.getenv(id_env) or "").strip(), (os.getenv(secret_env) or "").strip()
        if cid and sec:
            return cid, sec
    return None


def clean_text(s: Optional[str]) -> str:
    """`<b>삼성전자</b>` 강조 태그와 HTML 엔티티(`&quot;` `&amp;`)를 걷어 낸다."""
    if not s:
        return ""
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub("", str(s)))).strip()


def parse_pubdate(s: Optional[str]) -> Optional[int]:
    """RFC 822 (`Mon, 23 Nov 2026 10:20:00 +0900`) → 유닉스 초. 못 읽으면 None."""
    if not s:
        return None
    try:
        return int(parsedate_to_datetime(str(s)).timestamp())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def _mark_down(provider: str, reason: str) -> None:
    """그 출처의 실패 창을 연다. 창이 새로 열릴 때만 경고 한 줄."""
    now = time.monotonic()
    with _state_lock:
        fresh = now >= _down_until.get(provider, 0.0)
        _down_until[provider] = now + _DOWN_SECONDS
        _down_reason[provider] = reason
    if fresh:
        logger.warning("네이버 뉴스 검색(%s)을 쓸 수 없다 — %d분 동안 부르지 않는다: %s",
                       provider, _DOWN_SECONDS // 60, reason)


def _is_down(provider: str) -> bool:
    with _state_lock:
        return time.monotonic() < _down_until.get(provider, 0.0)


def reset_state() -> None:
    """실패 창을 닫는다 (테스트·운영자 확인용)."""
    with _state_lock:
        _down_until.clear()
        _down_reason.clear()


def _json_body(resp):
    """본문을 JSON 으로 — **Content-Type 을 믿지 않는다.**

    API HUB 는 JSON 본문을 `text/plain;charset=UTF-8` 로 준다 (2026-11-23 실측).
    requests 는 text/* 에 charset 이 빠지면 ISO-8859-1 로 읽어 한글이 깨지므로, 바이트를
    UTF-8 로 직접 푼다. 그게 안 되면 requests 의 판단(`resp.json()`)으로 한 번 더 본다.
    못 읽으면 ValueError.
    """
    import json
    raw = getattr(resp, "content", None)
    if isinstance(raw, (bytes, bytearray)) and raw:
        try:
            return json.loads(bytes(raw).decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            pass
    return resp.json()


def _error_summary(resp) -> str:
    """오류 응답 한 줄 — 형식을 가정하지 않는다 (개발자센터·API Gateway 모양이 다르다).

    개발자센터 `{"errorMessage": "...", "errorCode": "024"}`, NCP API Gateway
    `{"error": {"errorCode": "200", "message": "...", "details": "..."}}` 등. 키·비밀값은
    응답에 없다 — 요청 헤더를 남기지 않는다.
    """
    try:
        js = _json_body(resp)
    except Exception:
        return re.sub(r"\s+", " ", str(getattr(resp, "text", "") or "")[:160]).strip()
    parts: list[str] = []

    def _pick(d) -> None:
        if not isinstance(d, dict):
            return
        for k in ("errorCode", "code", "errorMessage", "message", "details"):
            v = d.get(k)
            if v not in (None, "") and not isinstance(v, (dict, list)):
                parts.append(str(v))

    if isinstance(js, dict):
        _pick(js)
        _pick(js.get("error"))
    return " ".join(parts)[:200] or str(js)[:160]


def _items_of(js) -> "list | None":
    """응답 본문에서 기사 목록. 못 찾으면 None (= 응답 형태가 바뀌었다)."""
    if not isinstance(js, dict):
        return None
    for holder in (js, js.get("result"), js.get("data")):
        if isinstance(holder, dict) and isinstance(holder.get("items"), list):
            return holder["items"]
    return None


def _request_one(p: _Provider, query: str, display: int, start: int = 1,
                 mark_down: bool = True) -> list:
    """한 출처에 한 번. 실패는 그 출처의 실패 창을 열고 NaverNewsUnavailable.

    `mark_down=False` 면 실패해도 창을 열지 않는다 — 다음 쪽(start>1) 조회용. 다음 쪽의 429 하나로
    출처를 10분 닫으면 뉴스 탭과 모든 종목의 첫 쪽까지 야후로 내려갔다.
    """
    import requests

    def _down(reason: str) -> None:
        if mark_down:
            _mark_down(p.name, reason)

    cred = credentials(p)
    if cred is None:
        # 키가 없는 것은 장애가 아니라 설정이다 — 창을 열되 경고는 창마다 한 번.
        _down("키 없음 (" + " 또는 ".join("/".join(e) for e in p.env_pairs) + ")")
        raise NaverNewsUnavailable(f"{p.name}: 키 없음")
    try:
        r = requests.get(p.url, params={"query": query, "display": display, "start": start, "sort": "date"},
                         headers={p.id_header: cred[0], p.secret_header: cred[1]},
                         timeout=_TIMEOUT)
    except Exception as e:      # requests 의 모든 전송 오류
        _down(f"요청 실패: {type(e).__name__}: {e}")
        raise NaverNewsUnavailable(f"{p.name}: 요청 실패") from e
    status = getattr(r, "status_code", None)
    if status != 200:
        _down(f"HTTP {status} {_error_summary(r)}")
        raise NaverNewsUnavailable(f"{p.name}: HTTP {status}")
    try:
        js = _json_body(r)
    except Exception as e:
        _down("본문이 JSON 이 아니다")
        raise NaverNewsUnavailable(f"{p.name}: JSON 아님") from e
    items = _items_of(js)
    if items is None:
        keys = list(js)[:8] if isinstance(js, dict) else type(js).__name__
        _down(f"응답에 items 가 없다 — 응답 형태가 바뀌었다 ({keys})")
        raise NaverNewsUnavailable(f"{p.name}: items 없음")
    return items


def _request_from(query: str, display: int) -> "tuple[list, _Provider]":
    """출처를 순서대로 — (처음 성공한 곳의 첫 쪽 기사 목록, 그 출처). 전부 안 되면 NaverNewsUnavailable."""
    reasons = []
    for p in PROVIDERS:
        if _is_down(p.name):
            reasons.append(f"{p.name}: 실패 창 ({_down_reason.get(p.name, '')})")
            continue
        try:
            return _request_one(p, query, display), p
        except NaverNewsUnavailable as e:
            reasons.append(str(e))
    raise NaverNewsUnavailable("; ".join(reasons) or "출처 없음")


def _request(query: str, display: int) -> list:
    """출처를 순서대로 — 처음 성공한 곳의 기사 목록. 전부 안 되면 NaverNewsUnavailable."""
    return _request_from(query, display)[0]


def _normalize(items: list) -> list[dict]:
    """[{title, url, datetime, description}] — 태그 제거 · 날짜 파싱 · 중복 제거 · 최신순.

    날짜를 못 읽은 기사는 버린다. '지금' 으로 채우면 오래된 기사가 최신으로 올라온다.
    """
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        title = clean_text(it.get("title"))
        url = str(it.get("originallink") or it.get("link") or "").strip()
        ts = parse_pubdate(it.get("pubDate"))
        if not title or not url or ts is None:
            continue
        key_url = url.split("?")[0].rstrip("/")
        key_title = re.sub(r"\W+", "", title).lower()
        if key_url in seen or key_title in seen:
            continue
        seen.update((key_url, key_title))
        out.append({"title": title, "url": url, "datetime": ts,
                    "description": clean_text(it.get("description"))})
    out.sort(key=lambda x: x["datetime"], reverse=True)
    return out


def _first_page_key(q: str, display: int, market: str) -> str:
    return f"naver_news:{market}:{q}:{display}"          # 키에 시장 — CLAUDE.md §2.1


def _fetch_pages(q: str, display: int, pages: int,
                 stop_before: Optional[int]) -> "tuple[list[dict], bool]":
    """여러 쪽을 **한 번에, 같은 출처에서** 받는다 → (합친 기사 최신순, 끝까지 받았는가).

    쪽별로 따로 캐시하면 쪽마다 만료가 어긋나 — 첫 쪽(뉴스 탭과 공유)만 새로 받고 둘째 쪽은 옛것이면
    그 사이 새로 들어온 기사 수만큼 쪽 경계의 기사가 조용히 빠졌다. 그래서 캐시는 호출자
    (`search_news`)가 결과 통째로 한다. 첫 쪽은 출처를 갈아타며(`_request_from`), 다음 쪽은 그
    출처에만 `mark_down=False` 로 묻는다 — 다음 쪽 실패는 출처를 닫지 않고 거기서 멈춘다(경고).
    첫 쪽 실패는 예외 그대로. 쪽 사이에는 `_PAGE_GAP_S` 만큼 쉰다.
    멈추는 때: 쪽이 덜 찼다(결과 끝) · 그 쪽의 가장 오래된 기사가 `stop_before` 보다 오래됐다 ·
    쪽 상한(`pages`, API 의 start 상한 `_MAX_START`).
    """
    import time as _time

    raw, provider = _request_from(q, display)
    out: list[dict] = []
    seen: set = set()
    complete = True
    i = 0
    while True:
        items = _normalize(raw)
        for n in items:
            # `_normalize` 와 같은 중복 기준(주소·제목). 쪽 사이에 새 기사가 들어오면 앞 쪽 끝이 다시 온다.
            ks = (str(n.get("url") or "").split("?")[0].rstrip("/"),
                  re.sub(r"\W+", "", str(n.get("title") or "")).lower())
            if any(k in seen for k in ks):
                continue
            seen.update(ks)
            out.append(n)
        if len(raw) < display:
            break                              # 결과 끝
        if stop_before is not None and items and items[-1]["datetime"] < stop_before:
            break                              # 창보다 오래된 데까지 왔다
        i += 1
        start = 1 + i * display
        if i >= pages or start > _MAX_START:
            break
        if _PAGE_GAP_S:
            _time.sleep(_PAGE_GAP_S)
        try:
            raw = _request_one(provider, q, display, start, mark_down=False)
        except NaverNewsUnavailable as e:
            logger.warning("네이버 뉴스 검색(%s): %d쪽(start=%d) 조회 실패 (%s) — 앞 %d쪽까지만 쓴다 "
                           "(출처는 닫지 않는다)", q, i + 1, start, e, i)
            complete = False
            break
    out.sort(key=lambda x: x["datetime"], reverse=True)
    return out, complete


def search_news(query: str, *, display: int = 20, market: str = "KR",
                must_contain: Optional[str] = None, pages: int = 1,
                stop_before: Optional[int] = None) -> list[dict]:
    """네이버 뉴스 검색 결과 [{title, url, datetime, description}] (최신순).

    `must_contain` 이 있으면 **제목에** 그 말이 든 기사만 남긴다 (대소문자 무시).
    검색어가 본문 어딘가에 지나가듯 나온 기사를 거른다 — 'NAVER' 처럼 흔한 이름은
    그렇지 않으면 무관한 기사가 대부분이다.

    `pages` > 1 이면 `start=` 로 다음 쪽(display 건씩)을 이어 받는다 (최대 `_MAX_PAGES` 쪽,
    API 의 start 상한 `_MAX_START`). 한 쪽은 최신 100건이 상한이라 기사가 많은 종목
    (삼성전자: 2026-11-27 22:08 KST 최신 100건이 17:56 뒤)은 첫 쪽만으로 그날 장중에 닿지 않았다.
    멈추는 때: 쪽이 덜 찼다(결과 끝) · 그 쪽의 가장 오래된 기사가 `stop_before`(유닉스 초)보다
    오래됐다(창을 지났다) · 쪽 상한 (`_fetch_pages`). 다음 쪽 조회가 실패하면 받은 데까지 돌려주고
    경고를 남기며 출처를 닫지 않는다 (첫 쪽 실패는 예외 그대로).

    캐시 15분 (키에 시장이 들어 있다 — CLAUDE.md §2.1). 한 쪽 검색은 검색어별, 여러 쪽 검색은
    **결과 통째로** 한 키·한 수명이다 (쪽마다 만료가 어긋나면 경계 기사가 빠진다). 다음 쪽이
    실패해 덜 받은 결과는 `_PARTIAL_TTL` 만 둔다.
    실패는 `NaverNewsUnavailable`.
    """
    from backend.services.market_data import _cache_get, _cache_put

    q = (query or "").strip()
    if not q:
        return []
    display = max(1, min(int(display), _MAX_DISPLAY))
    pages = max(1, min(int(pages), _MAX_PAGES))
    if pages == 1:
        key = _first_page_key(q, display, market)
        hit = _cache_get(key, _CACHE_TTL)
        if not isinstance(hit, list):
            hit = _normalize(_request(q, display))
            _cache_put(key, hit)
    else:
        key = _first_page_key(q, display, market) + f":p{pages}:b{stop_before}"
        hit = _cache_get(key, _CACHE_TTL)
        if not isinstance(hit, list):
            hit, complete = _fetch_pages(q, display, pages, stop_before)
            _cache_put(key, hit, max_age=None if complete else _PARTIAL_TTL)
    if must_contain:
        needle = must_contain.lower()
        return [n for n in hit if needle in n["title"].lower()]
    return list(hit)
