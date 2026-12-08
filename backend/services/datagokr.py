"""
services/datagokr.py
────────────────────
공공데이터포털(data.go.kr) 금융위원회 오픈API — 한국 상장 종목 목록·시가총액·ETF/ETN 목록의 공식 출처.

네이버 금융의 비공식 JSON(시총 순위·ETF 목록, Referer 위장)을 대신한다 (2026-12-08 운영자 결정 —
네이버 로그인 앱 검수에서 데이터 수집 경로를 물었다).

쓰는 서비스 (전부 `https://apis.data.go.kr/1160100/…`, 활용신청 후 같은 키 하나):
  금융위원회_주식시세정보       GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2
      https://www.data.go.kr/data/15094808/openapi.do
      항목: basDt srtnCd isinCd itmsNm mrktCtg clpr vs fltRt mkp hipr lopr trqu trPrc lstgStCnt mrktTotAmt
  금융위원회_KRX상장종목정보    GetKrxListedInfoService_V2/getItemInfo_V2
      https://www.data.go.kr/data/15094775/openapi.do
      항목: basDt srtnCd isinCd mrktCtg itmsNm crno corpNm
  금융위원회_증권상품시세정보   GetSecuritiesProductInfoService_V2/getETFPriceInfo_V2 · getETNPriceInfo_V2
      https://www.data.go.kr/data/15094806/openapi.do
      항목(ETF): basDt srtnCd isinCd itmsNm clpr … nav mrktTotAmt nPptTotAmt stLstgCnt bssIdxIdxNm …
  (V1 주소 `/1160100/service/GetStockSecuritiesInfoService/getStockPriceInfo` 는 새 키를 30번
   SERVICE_KEY_IS_NOT_REGISTERED_ERROR 로 거부한다고 보고됐다 — V2 만 쓴다.)

요청 공통: serviceKey · numOfRows · pageNo · resultType=json · basDt(YYYYMMDD).
응답(JSON): {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
             "body": {"numOfRows", "pageNo", "totalCount", "items": {"item": [...]}}}}
  - 항목이 하나면 `item` 이 리스트가 아니라 객체로, 없으면 `items` 가 "" 로 올 수 있다 — `_items_of`.
  - 게이트웨이 오류(키 미등록·트래픽 초과·미신청 서비스)는 resultType=json 을 줘도 **XML** 로 온다:
      <OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>
      <returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg>
      <returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>
    22 = LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR(일일 트래픽 초과). 그 밖의 경우 본문이 평문
    ("Unauthorized", "API rate limit exceeded")일 수도 있다 — 어느 모양이든 `DataGoKrError` 로 올린다.

**갱신 시각 (T+1)**: "기준일자로부터 영업일 하루 뒤 오후 1시 이후" (서비스 설명). 금요일 자료는 다음 월요일
13시 이후, 월요일이 휴일이면 그다음 영업일. 그래서 '최신 기준일' 은 계산하지 않고 **묻는다** —
어제(KST)부터 하루씩 거슬러 `basDt=그날, numOfRows=1` 로 totalCount 가 0 보다 큰 첫 날 (`latest_basdt`).
주말은 묻지 않는다. 설·추석 같은 휴장일은 한 번 비어 돌아오고 다음 날로 넘어간다.
→ 이 출처로 만드는 유니버스·이름·시총 순위는 **전 영업일(13시 전이면 전전 영업일) 마감 기준**이다.

**serviceKey 인코딩**: 포털은 키를 두 벌(Encoding = URL 인코딩된 것 `%2B…%3D%3D`, Decoding = 원문
`+…==`) 보여 준다. requests 는 params 를 한 번 인코딩하므로 Encoding 키를 그대로 넣으면 `%252B` 로
두 번 인코딩돼 30번 오류가 난다. 그래서 키에 `%` 가 있으면 먼저 풀어(`unquote`) 원문으로 만든다 —
어느 쪽을 Secret 에 넣어도 같다 (`service_key`).

**키 값은 로그에 남기지 않는다.** requests 의 예외 문장에는 요청 URL(=serviceKey 포함)이 들어가므로,
이 모듈 밖으로 나가는 예외·로그는 `_mask` 를 거친다.

**이용 조건**: 세 데이터셋 모두 공공누리 제4유형(출처표시·상업적 이용금지·변경금지)으로 표시돼 있다.
상업 서비스로 바꿀 때는 KRX 정보데이터시스템 유료 이용을 검토해야 한다 (ISSUES 참고).
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import date, timedelta
from typing import Callable, Optional
from urllib.parse import quote, unquote

logger = logging.getLogger(__name__)

BASE = "https://apis.data.go.kr/1160100"
STOCK_PRICE_URL = f"{BASE}/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2"
LISTED_ITEM_URL = f"{BASE}/GetKrxListedInfoService_V2/getItemInfo_V2"
ETF_PRICE_URL   = f"{BASE}/GetSecuritiesProductInfoService_V2/getETFPriceInfo_V2"
ETN_PRICE_URL   = f"{BASE}/GetSecuritiesProductInfoService_V2/getETNPriceInfo_V2"

KEY_ENV = "DATA_GO_KR_API_KEY"

_TIMEOUT = 20
PAGE_ROWS = 1000          # 한 쪽 행 수. 상한이 문서에 없다 — 보수적으로 1,000 (상장 주식 ≈ 2,800행 = 3쪽)
_MAX_PAGES = 10           # 응답이 이상해도(전체 수가 터무니없이 큼) 이 이상은 돌지 않는다
_MAX_PROBE_DAYS = 10      # 최신 기준일을 찾으며 거슬러 올라가는 평일 수 (설·추석 연휴 + 주말을 넘는다)
_MIN_COVERAGE = 0.9       # 받은 행 / totalCount 가 이보다 작으면 반쪽 목록 — 실패로 본다

# 키가 없다는 경고는 프로세스마다 가끔만 (수집 주기마다 같은 줄을 쌓지 않게).
_WARN_EVERY = 3600.0
_last_missing_warn = [-1e18]
_warn_lock = threading.Lock()


class DataGoKrError(RuntimeError):
    """data.go.kr 호출 실패 (키 없음·인증·트래픽 초과·응답 모양). 메시지에 키는 없다."""

    def __init__(self, message: str, *, code: Optional[str] = None):
        super().__init__(message)
        self.code = code


class DataGoKrUnavailable(DataGoKrError):
    """키가 설정돼 있지 않다 — 이 출처를 쓰는 기능은 '받을 수 없음' 으로 닫힌다."""


def service_key() -> str:
    """환경변수의 키를 **원문(Decoding)** 으로. Encoding 키(`%2B…`)를 넣었어도 풀어서 준다. 없으면 ''."""
    raw = (os.getenv(KEY_ENV) or "").strip()
    if "%" in raw:
        raw = unquote(raw)
    return raw


def enabled() -> bool:
    return bool(service_key())


def log_status() -> None:
    """기동 때 한 번 — 키가 없으면 한국 상장목록·시총 순위·ETF 목록을 못 받는다는 사실을 남긴다."""
    if enabled():
        logger.info("공공데이터포털(금융위원회) 키 있음 — 한국 상장목록·시총·ETF 목록을 받는다")
    else:
        logger.warning("%s 없음 — 한국 상장목록·시총 순위·ETF/ETN 목록을 받지 못한다 "
                       "(운영이라면 Secret Manager 의 %s 를 확인하라)", KEY_ENV, KEY_ENV)


def _require_key() -> str:
    key = service_key()
    if not key:
        with _warn_lock:
            now = time.monotonic()
            if now - _last_missing_warn[0] >= _WARN_EVERY:
                _last_missing_warn[0] = now
                logger.warning("%s 가 설정돼 있지 않다 — 공공데이터포털 조회를 하지 않는다", KEY_ENV)
        raise DataGoKrUnavailable(f"{KEY_ENV} 없음")
    return key


def _mask(text: object) -> str:
    """문장 속의 키(원문·URL 인코딩 두 모양)를 *** 로. 키가 없으면 그대로."""
    s = str(text)
    key = service_key()
    if key:
        for form in {key, quote(key, safe=""), quote(quote(key, safe=""), safe="")}:
            if form:
                s = s.replace(form, "***")
    # 혹시 남은 serviceKey=… 도 가린다 (키 모양을 모르는 경우).
    return re.sub(r"(serviceKey=)[^&\s]+", r"\1***", s)


# ── 응답 해석 ────────────────────────────────────────────────────────────────

_XML_REASON = re.compile(r"<returnReasonCode>\s*([^<\s]+)\s*</returnReasonCode>")
_XML_AUTHMSG = re.compile(r"<returnAuthMsg>\s*([^<]+?)\s*</returnAuthMsg>")
_XML_RESULT_CODE = re.compile(r"<resultCode>\s*([^<\s]+)\s*</resultCode>")
_XML_RESULT_MSG = re.compile(r"<resultMsg>\s*([^<]+?)\s*</resultMsg>")


def parse_payload(text: str) -> dict:
    """응답 본문 → body 사전. 오류(게이트웨이 XML · header.resultCode != '00' · 평문)는 DataGoKrError."""
    s = (text or "").lstrip("﻿").strip()
    if not s:
        raise DataGoKrError("빈 응답")
    if s.startswith("<"):
        code = _XML_REASON.search(s) or _XML_RESULT_CODE.search(s)
        msg = _XML_AUTHMSG.search(s) or _XML_RESULT_MSG.search(s)
        c = code.group(1) if code else None
        raise DataGoKrError(f"공공데이터포털 오류 (코드 {c}: {msg.group(1) if msg else 'XML 응답'})", code=c)
    import json
    try:
        d = json.loads(s)
    except ValueError:
        raise DataGoKrError(f"JSON 이 아닌 응답: {_mask(s[:80])!r}") from None
    resp = d.get("response") if isinstance(d, dict) else None
    if not isinstance(resp, dict):
        raise DataGoKrError(f"response 가 없다 (키 {list(d)[:5] if isinstance(d, dict) else type(d).__name__})")
    header = resp.get("header") or {}
    code = str(header.get("resultCode") or "")
    if code != "00":
        raise DataGoKrError(f"공공데이터포털 오류 (코드 {code or '없음'}: {header.get('resultMsg')})",
                            code=code or None)
    body = resp.get("body")
    if not isinstance(body, dict):
        raise DataGoKrError("body 가 없다")
    return body


def _items_of(body: dict) -> list[dict]:
    """body.items.item → 리스트. 하나면 객체, 없으면 '' 로 오는 모양을 다 받는다."""
    items = body.get("items")
    if not items:
        return []
    if not isinstance(items, dict):
        raise DataGoKrError(f"items 모양이 이상하다 ({type(items).__name__})")
    it = items.get("item")
    if it is None or it == "":
        return []
    if isinstance(it, dict):
        return [it]
    if isinstance(it, list):
        return [x for x in it if isinstance(x, dict)]
    raise DataGoKrError(f"item 모양이 이상하다 ({type(it).__name__})")


def _total_of(body: dict) -> int:
    v = body.get("totalCount")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise DataGoKrError(f"totalCount 가 숫자가 아니다 ({v!r})") from None
    if n < 0:
        raise DataGoKrError(f"totalCount 가 음수다 ({n})")
    return n


def _http_get(url: str, params: dict) -> str:
    """한 번 GET (시험이 바꿔 끼운다). 실패는 키를 가린 DataGoKrError 로."""
    import requests
    try:
        r = requests.get(url, params=params, timeout=_TIMEOUT)
    except Exception as e:
        raise DataGoKrError(f"공공데이터포털 연결 실패: {type(e).__name__}: {_mask(e)}") from None
    if r.status_code >= 400:
        snippet = _mask((r.text or "")[:120])
        code = "429" if r.status_code == 429 else str(r.status_code)
        # 게이트웨이가 4xx 와 함께 XML 오류를 주면 그 코드를 쓴다.
        try:
            parse_payload(r.text)
        except DataGoKrError as e:
            if e.code:
                raise DataGoKrError(f"HTTP {r.status_code} · {e}", code=e.code) from None
        raise DataGoKrError(f"HTTP {r.status_code}: {snippet!r}", code=code)
    r.encoding = r.encoding or "utf-8"
    return r.text


def call(url: str, **params) -> dict:
    """한 쪽 호출 → body. serviceKey·resultType 은 여기서 붙인다."""
    key = _require_key()
    q = {"serviceKey": key, "resultType": "json"}
    q.update({k: v for k, v in params.items() if v is not None})
    return parse_payload(_http_get(url, q))


# ── 기준일 ───────────────────────────────────────────────────────────────────

def _kst_today() -> date:
    from backend.services.market_calendar import now_kst
    return now_kst().date()


def candidate_days(today: date, n: int = _MAX_PROBE_DAYS) -> list[date]:
    """어제부터 거슬러 평일 n 개 (오늘 자료는 빨라도 내일 13시에 나온다)."""
    out: list[date] = []
    d = today - timedelta(days=1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


def latest_basdt(url: str, *, today: Optional[date] = None, **filters) -> Optional[str]:
    """자료가 있는 가장 최근 기준일(YYYYMMDD). 찾지 못하면 None (로그를 남긴다).

    휴장일·아직 안 올라온 날은 totalCount 0 으로 온다 — 다음 날로 넘어간다. 호출 실패는 올린다.
    """
    days = candidate_days(today or _kst_today())
    for d in days:
        b = d.strftime("%Y%m%d")
        body = call(url, basDt=b, numOfRows=1, pageNo=1, **filters)
        if _total_of(body) > 0:
            return b
    logger.warning("공공데이터포털: 최근 평일 %d일(%s~%s)에 자료가 없다 (%s)", len(days),
                   days[-1].isoformat(), days[0].isoformat(), url.rsplit("/", 1)[-1])
    return None


def fetch_all(url: str, basdt: str, **filters) -> list[dict]:
    """그 기준일의 모든 행. 한 쪽이라도 실패하면 예외 — 반쪽 목록을 성공으로 내지 않는다."""
    first = call(url, basDt=basdt, numOfRows=PAGE_ROWS, pageNo=1, **filters)
    total = _total_of(first)
    rows = _items_of(first)
    pages = min(_MAX_PAGES, max(1, -(-total // PAGE_ROWS)))
    for p in range(2, pages + 1):
        rows.extend(_items_of(call(url, basDt=basdt, numOfRows=PAGE_ROWS, pageNo=p, **filters)))
    if total and len(rows) < total * _MIN_COVERAGE:
        raise DataGoKrError(f"{url.rsplit('/', 1)[-1]} {basdt}: {total}행 중 {len(rows)}행만 받았다")
    return rows


def fetch_latest(url: str, *, today: Optional[date] = None, **filters) -> "tuple[str, list[dict]] | None":
    """(기준일, 행들) — 가장 최근 기준일의 전체. 기준일을 못 찾으면 None."""
    b = latest_basdt(url, today=today, **filters)
    if b is None:
        return None
    return b, fetch_all(url, b, **filters)


# ── 행 해석 ──────────────────────────────────────────────────────────────────

_CODE = re.compile(r"^[0-9A-Z]{6}$")
# mrktCtg → 야후 접미사. 코넥스는 유니버스·검색 밖 (korea_universe 와 같은 범위).
_SUFFIX = {"KOSPI": ".KS", "KOSDAQ": ".KQ"}


def short_code(v) -> Optional[str]:
    """srtnCd → 6자리 코드. KRX상장종목정보는 'A005930' 처럼 A 를 붙여 줄 수 있다 — 떼어 낸다."""
    s = str(v or "").strip().upper()
    if len(s) == 7 and s.startswith("A"):
        s = s[1:]
    return s if _CODE.match(s) else None


def suffix_for(mrkt_ctg) -> Optional[str]:
    """'KOSPI' → .KS · 'KOSDAQ'(·'KOSDAQ GLOBAL') → .KQ · 그 밖(KONEX 등) → None."""
    s = str(mrkt_ctg or "").strip().upper()
    if s in _SUFFIX:
        return _SUFFIX[s]
    if s.startswith("KOSDAQ"):
        return ".KQ"
    return None


def to_number(v) -> Optional[float]:
    """'1,234' · '1234' · 1234 → float. ''·'-'·None → None."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ── 공용 캐시로 받는 묶음 (인스턴스가 여럿이어도 한 번) ──────────────────────────
#
# 키에 시장을 넣는다 (§2.1 — 이 출처는 한국뿐이지만 키 모양을 다른 공용 키와 맞춘다).
# 접두사 `kr_official` 은 shared_cache.SHARED_PREFIXES 에 있다.
STOCK_TABLE_KEY = "kr_official:stock_prices:v1:KR"
LISTED_KEY      = "kr_official:listed_items:v1:KR"
STOCK_TABLE_TTL = 3 * 3600      # T+1 자료라 하루 한 번 바뀐다 — 13시 갱신을 몇 시간 안에 따라잡는다
STOCK_TABLE_NEG = 30 * 60       # 실패(키 없음·트래픽 초과)를 기억 — 요청마다 두드리지 않게


def _fetch_stock_table() -> Optional[dict]:
    got = fetch_latest(STOCK_PRICE_URL)
    if got is None:
        return None
    basdt, items = got
    rows: dict[str, dict] = {}
    for it in items:
        code = short_code(it.get("srtnCd"))
        suffix = suffix_for(it.get("mrktCtg"))
        name = str(it.get("itmsNm") or "").strip()
        if not code or not suffix or not name:
            continue
        rows[f"{code}{suffix}"] = {
            "name":   name,
            "mcap":   to_number(it.get("mrktTotAmt")),
            "close":  to_number(it.get("clpr")),
            "shares": to_number(it.get("lstgStCnt")),
        }
    if not rows:
        raise DataGoKrError(f"주식시세 {basdt}: 코스피·코스닥 행이 하나도 없다 (응답 {len(items)}행)")
    return {"basDt": basdt, "rows": rows}


def stock_table(*, fetch: Callable[[], Optional[dict]] = None) -> Optional[dict]:
    """{'basDt': 'YYYYMMDD', 'rows': {티커: {name, mcap, close, shares}}} — 코스피·코스닥 상장 주식 전체
    (보통주·우선주·리츠 등, 기준일 종가 기준). 못 받으면 None (shared_cache 가 로그를 남긴다)."""
    from backend.services import shared_cache as sc
    val = sc.get_or_fetch(STOCK_TABLE_KEY, fetch or _fetch_stock_table, ttl=STOCK_TABLE_TTL,
                          neg_ttl=STOCK_TABLE_NEG, label="한국 주식시세(공공데이터포털)")
    if not isinstance(val, dict) or not isinstance(val.get("rows"), dict):
        return None
    return val


def fetch_listed_items() -> "tuple[str, list[dict]]":
    """KRX상장종목정보 → (기준일, [{ticker, name, board, sector, corp_name}]) — 코스피·코스닥만.
    기준일을 못 찾거나 한 행도 없으면 예외."""
    got = fetch_latest(LISTED_ITEM_URL)
    if got is None:
        raise DataGoKrError("KRX상장종목정보: 최근 기준일에 자료가 없다")
    basdt, items = got
    out: list[dict] = []
    seen: set[str] = set()
    for it in items:
        code = short_code(it.get("srtnCd"))
        suffix = suffix_for(it.get("mrktCtg"))
        name = str(it.get("itmsNm") or "").strip()
        if not code or not suffix or not name:
            continue
        t = f"{code}{suffix}"
        if t in seen:
            continue
        seen.add(t)
        out.append({"ticker": t, "name": name,
                    "board": "유가" if suffix == ".KS" else "코스닥", "sector": "",
                    "corp_name": str(it.get("corpNm") or "").strip()})
    if not out:
        raise DataGoKrError(f"KRX상장종목정보 {basdt}: 코스피·코스닥 행이 하나도 없다 (응답 {len(items)}행)")
    return basdt, out


def fetch_products(url: str, kind: str) -> "tuple[str, list[dict]]":
    """ETF·ETN 시세 → (기준일, [{ticker, name, kind, mcap}]) — 시가총액(없으면 순자산) 내림차순.
    ETF·ETN 은 모두 유가증권시장 상장이라 접미사는 .KS 다."""
    got = fetch_latest(url)
    if got is None:
        raise DataGoKrError(f"{kind.upper()} 시세: 최근 기준일에 자료가 없다")
    basdt, items = got
    out: list[dict] = []
    seen: set[str] = set()
    for it in items:
        code = short_code(it.get("srtnCd"))
        name = str(it.get("itmsNm") or "").strip()
        if not code or not name:
            continue
        t = f"{code}.KS"
        if t in seen:
            continue
        seen.add(t)
        mcap = to_number(it.get("mrktTotAmt"))
        if mcap is None:
            mcap = to_number(it.get("nPptTotAmt"))
        out.append({"ticker": t, "name": name, "kind": kind, "mcap": mcap})
    out.sort(key=lambda r: -(r["mcap"] or 0.0))
    return basdt, out
