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


def _request_one(p: _Provider, query: str, display: int) -> list:
    """한 출처에 한 번. 실패는 그 출처의 실패 창을 열고 NaverNewsUnavailable."""
    import requests

    cred = credentials(p)
    if cred is None:
        # 키가 없는 것은 장애가 아니라 설정이다 — 창을 열되 경고는 창마다 한 번.
        _mark_down(p.name, "키 없음 (" + " 또는 ".join("/".join(e) for e in p.env_pairs) + ")")
        raise NaverNewsUnavailable(f"{p.name}: 키 없음")
    try:
        r = requests.get(p.url, params={"query": query, "display": display, "start": 1, "sort": "date"},
                         headers={p.id_header: cred[0], p.secret_header: cred[1]},
                         timeout=_TIMEOUT)
    except Exception as e:      # requests 의 모든 전송 오류
        _mark_down(p.name, f"요청 실패: {type(e).__name__}: {e}")
        raise NaverNewsUnavailable(f"{p.name}: 요청 실패") from e
    status = getattr(r, "status_code", None)
    if status != 200:
        _mark_down(p.name, f"HTTP {status} {_error_summary(r)}")
        raise NaverNewsUnavailable(f"{p.name}: HTTP {status}")
    try:
        js = _json_body(r)
    except Exception as e:
        _mark_down(p.name, "본문이 JSON 이 아니다")
        raise NaverNewsUnavailable(f"{p.name}: JSON 아님") from e
    items = _items_of(js)
    if items is None:
        keys = list(js)[:8] if isinstance(js, dict) else type(js).__name__
        _mark_down(p.name, f"응답에 items 가 없다 — 응답 형태가 바뀌었다 ({keys})")
        raise NaverNewsUnavailable(f"{p.name}: items 없음")
    return items


def _request(query: str, display: int) -> list:
    """출처를 순서대로 — 처음 성공한 곳의 기사 목록. 전부 안 되면 NaverNewsUnavailable."""
    reasons = []
    for p in PROVIDERS:
        if _is_down(p.name):
            reasons.append(f"{p.name}: 실패 창 ({_down_reason.get(p.name, '')})")
            continue
        try:
            return _request_one(p, query, display)
        except NaverNewsUnavailable as e:
            reasons.append(str(e))
    raise NaverNewsUnavailable("; ".join(reasons) or "출처 없음")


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


def search_news(query: str, *, display: int = 20, market: str = "KR",
                must_contain: Optional[str] = None) -> list[dict]:
    """네이버 뉴스 검색 결과 [{title, url, datetime, description}] (최신순).

    `must_contain` 이 있으면 **제목에** 그 말이 든 기사만 남긴다 (대소문자 무시).
    검색어가 본문 어딘가에 지나가듯 나온 기사를 거른다 — 'NAVER' 처럼 흔한 이름은
    그렇지 않으면 무관한 기사가 대부분이다.

    결과는 검색어별로 15분 캐시한다 (키에 시장이 들어 있다 — CLAUDE.md §2.1).
    실패는 `NaverNewsUnavailable`.
    """
    from backend.services.market_data import _cache_get, _cache_put

    q = (query or "").strip()
    if not q:
        return []
    display = max(1, min(int(display), _MAX_DISPLAY))
    key = f"naver_news:{market}:{q}:{display}"
    hit = _cache_get(key, _CACHE_TTL)
    if hit is None:
        hit = _normalize(_request(q, display))
        _cache_put(key, hit)
    if must_contain:
        needle = must_contain.lower()
        return [n for n in hit if needle in n["title"].lower()]
    return list(hit)
