"""
services/opendart.py
────────────────────
금융감독원 전자공시 Open DART API — 한국 종목의 업종(KSIC)·재무·배당의 공식 출처.

네이버 금융의 비공식 JSON(업종·PER/PBR, Referer 위장)을 대신한다 (2026-12-08 운영자 결정).

쓰는 API (전부 `https://opendart.fss.or.kr/api/…`, 인자 `crtfc_key`(40자리) 공통, UTF-8):
  corpCode.xml          고유번호 전체 — ZIP 안의 XML. 원소 corp_code(8) corp_name corp_eng_name
                        stock_code(6, 상장사만) modify_date
                        https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019018
  company.json          기업개황 — corp_code(8). 응답은 **평평한** 객체:
                        status message corp_name stock_name stock_code corp_cls(Y/K/N/E) induty_code …
                        (통합 실측 2026-12-08: 00126380 → status '000', stock_code '005930', induty_code '264')
                        https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019002
  fnlttSinglAcntAll.json 단일회사 전체 재무제표 — corp_code bsns_year reprt_code fs_div(CFS/OFS).
                        list[]: sj_div(BS/IS/CIS/CF/SCE) account_id account_nm thstrm_amount
                        thstrm_add_amount frmtrm_amount frmtrm_q_amount frmtrm_add_amount currency …
                        분·반기 보고서의 (포괄)손익계산서 thstrm_amount 는 [3개월] 금액, *_add_amount 는 누적.
                        https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS003&apiId=2019020
  alotMatter.json       배당에 관한 사항 — corp_code bsns_year reprt_code.
                        list[]: se(구분) stock_knd(주식 종류) thstrm frmtrm lwfr stlm_dt
                        https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS002&apiId=2019005
  reprt_code: 11013 1분기 · 11012 반기 · 11014 3분기 · 11011 사업보고서. bsns_year 는 2015 이후.

status: 000 정상 · 010 미등록 키 · 011 사용 불가 키 · 012 접근 불가 IP · 013 조회된 데이터 없음 ·
        014 파일 없음 · 020 요청 제한 초과(일반적으로 하루 20,000건) · 021 조회 회사 수 초과 ·
        100 필드 부적절 · 101 부적절한 접근 · 800 점검 중 · 900 정의되지 않은 오류 · 901 개인정보 보유기간 만료.
  - 013 은 실패가 아니라 '그 보고서가 없다' 는 관측이다 (`DartNoData`) — 호출자가 다른 보고서로 넘어간다.
  - 020 은 **오늘 남은 요청이 없다**는 뜻이라 다음 자정(KST)까지 이 출처를 닫는다 — 프로세스 메모리와
    공용 캐시(`kr_official:dart_limit:v1:KR`) 둘 다에 적어 다른 인스턴스도 같이 멈춘다.

**키 값은 로그·예외에 남기지 않는다** (`_mask`). 키가 없으면 `DartUnavailable` — 호출자는 '받을 수 없음'
으로 닫는다 (빈 값을 성공으로 내지 않는다, §2.3).
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import threading
import time
import zipfile
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

BASE = "https://opendart.fss.or.kr/api"
KEY_ENV = "DART_API_KEY"
_TIMEOUT = 20
_ZIP_TIMEOUT = 60

REPORT_Q1, REPORT_H1, REPORT_Q3, REPORT_FY = "11013", "11012", "11014", "11011"

LIMIT_KEY = "kr_official:dart_limit:v1:KR"
CORP_CODES_KEY = "kr_official:dart_corp_codes:v1:KR"
CORP_CODES_TTL = 7 * 86400          # 신규 상장이 일주일 안에 들어온다
CORP_CODES_NEG = 30 * 60

_WARN_EVERY = 3600.0
_last_missing_warn = [-1e18]
_warn_lock = threading.Lock()
_limit_until = [0.0]                # epoch 초 — 이 프로세스가 본 '오늘 한도 소진'


class DartError(RuntimeError):
    """DART 호출 실패. `status` 는 DART 상태 코드(있으면). 메시지에 키는 없다."""

    def __init__(self, message: str, *, status: Optional[str] = None):
        super().__init__(message)
        self.status = status


class DartUnavailable(DartError):
    """키가 없거나 오늘 한도(020)를 다 썼다 — 이 출처를 쓰는 기능은 닫힌다."""


class DartNoData(DartError):
    """013 — 그 회사·보고서에 자료가 없다 (실패가 아니라 관측)."""


def api_key() -> str:
    return (os.getenv(KEY_ENV) or "").strip()


def enabled() -> bool:
    return bool(api_key())


def log_status() -> None:
    if enabled():
        logger.info("Open DART 키 있음 — 한국 업종(KSIC)·재무·배당을 전자공시에서 받는다")
    else:
        logger.warning("%s 없음 — 한국 섹터·P/E·PBR·배당(공시)을 받지 못한다 "
                       "(운영이라면 Secret Manager 의 %s 를 확인하라)", KEY_ENV, KEY_ENV)


def _mask(text: object) -> str:
    s = str(text)
    key = api_key()
    if key:
        s = s.replace(key, "***")
    return re.sub(r"(crtfc_key=)[^&\s]+", r"\1***", s)


def _next_kst_midnight_epoch() -> float:
    from backend.services.market_calendar import now_kst
    now = now_kst()
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return nxt.timestamp()


def limited_until() -> float:
    """오늘 한도 소진으로 닫힌 시각(epoch 초, 지났으면 0). 프로세스 메모리 → 공용 캐시."""
    now = time.time()
    if _limit_until[0] > now:
        return _limit_until[0]
    try:
        from backend.db.market_cache import get_common
        v = get_common(LIMIT_KEY)
        until = float(v) if v is not None else 0.0
    except Exception:
        logger.warning("DART 한도 표식을 읽지 못했다 — 이 프로세스의 기억만 쓴다", exc_info=True)
        until = 0.0
    if until > now:
        _limit_until[0] = until
        return until
    return 0.0


def _mark_limited() -> None:
    until = _next_kst_midnight_epoch()
    _limit_until[0] = until
    logger.error("Open DART 일일 요청 한도 초과(020) — %s 까지 DART 조회를 멈춘다",
                 datetime.fromtimestamp(until).isoformat(timespec="minutes"))
    try:
        from backend.db.market_cache import save_common
        save_common(LIMIT_KEY, until, ttl_seconds=max(60, int(until - time.time())))
    except Exception:
        logger.warning("DART 한도 표식을 공용 캐시에 쓰지 못했다 — 다른 인스턴스는 각자 020 을 받는다",
                       exc_info=True)


def _require_key() -> str:
    key = api_key()
    if not key:
        with _warn_lock:
            now = time.monotonic()
            if now - _last_missing_warn[0] >= _WARN_EVERY:
                _last_missing_warn[0] = now
                logger.warning("%s 가 설정돼 있지 않다 — Open DART 조회를 하지 않는다", KEY_ENV)
        raise DartUnavailable(f"{KEY_ENV} 없음")
    if limited_until():
        raise DartUnavailable("Open DART 오늘 요청 한도 소진(020) — 자정 뒤 다시")
    return key


def _http_get(url: str, params: dict, *, timeout: float = _TIMEOUT) -> bytes:
    """한 번 GET (시험이 바꿔 끼운다) → 본문 바이트. 실패는 키를 가린 DartError."""
    import requests
    try:
        r = requests.get(url, params=params, timeout=timeout)
        r.raise_for_status()
    except Exception as e:
        raise DartError(f"Open DART 연결 실패: {type(e).__name__}: {_mask(e)}") from None
    return r.content


def check_status(d: dict, what: str) -> dict:
    """status 를 보고 예외로 바꾼다. 000 이면 그대로 돌려준다."""
    if not isinstance(d, dict):
        raise DartError(f"{what}: 응답이 객체가 아니다 ({type(d).__name__})")
    st = str(d.get("status") or "")
    if st == "000":
        return d
    msg = str(d.get("message") or "")
    if st == "013":
        raise DartNoData(f"{what}: 조회된 데이터 없음", status=st)
    if st == "020":
        _mark_limited()
        raise DartUnavailable(f"{what}: 요청 한도 초과(020)", status=st)
    if st in ("010", "011", "012", "901"):
        logger.error("Open DART 키·접근 오류 (%s %s: %s) — Secret %s 와 허용 IP 를 확인하라",
                     what, st, msg, KEY_ENV)
    raise DartError(f"{what}: status {st or '없음'} ({msg})", status=st or None)


def get_json(endpoint: str, **params) -> dict:
    """`{BASE}/{endpoint}.json` 호출 → status 000 인 응답 사전. 그 밖은 DartError 계열."""
    key = _require_key()
    q = {"crtfc_key": key}
    q.update({k: v for k, v in params.items() if v is not None})
    raw = _http_get(f"{BASE}/{endpoint}.json", q)
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DartError(f"{endpoint}: JSON 이 아닌 응답 ({_mask(raw[:80])!r})") from None
    return check_status(d, endpoint)


# ── 고유번호 (stock_code → corp_code) ─────────────────────────────────────────

def parse_corp_codes(blob: bytes) -> dict[str, str]:
    """corpCode.xml(ZIP) → {6자리 종목코드: 8자리 고유번호}. 상장사(stock_code 있음)만.

    ZIP 이 아니면 DART 가 오류를 JSON/XML 로 준 것이다 — status 를 읽어 예외로."""
    if not blob[:2] == b"PK":
        text = blob[:400].decode("utf-8", "replace")
        m = re.search(r"<status>\s*(\d+)\s*</status>", text) or re.search(r'"status"\s*:\s*"(\d+)"', text)
        msg = re.search(r"<message>\s*([^<]+)</message>", text) or re.search(r'"message"\s*:\s*"([^"]*)"', text)
        check_status({"status": m.group(1) if m else "", "message": msg.group(1) if msg else _mask(text[:80])},
                     "corpCode")
        raise DartError("corpCode: ZIP 이 아닌 응답")         # status 000 인데 ZIP 이 아님
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
        if not names:
            raise DartError("corpCode: ZIP 안에 XML 이 없다")
        root = ET.fromstring(zf.read(names[0]))
    out: dict[str, str] = {}
    for el in root.iter("list"):
        stock = (el.findtext("stock_code") or "").strip()
        corp = (el.findtext("corp_code") or "").strip()
        if len(stock) == 6 and len(corp) == 8:
            # 같은 종목코드가 두 번 나오면(드묾) 최근 변경분이 이긴다.
            out[stock.upper()] = corp
    if not out:
        raise DartError("corpCode: 상장사 행이 하나도 없다 (모양 변경?)")
    return out


def fetch_corp_codes() -> dict[str, str]:
    key = _require_key()
    return parse_corp_codes(_http_get(f"{BASE}/corpCode.xml", {"crtfc_key": key}, timeout=_ZIP_TIMEOUT))


def corp_codes() -> Optional[dict[str, str]]:
    """{종목코드: 고유번호} — 공용 캐시 7일. 못 받으면 None (shared_cache 가 로그를 남긴다)."""
    from backend.services import shared_cache as sc
    val = sc.get_or_fetch(CORP_CODES_KEY, fetch_corp_codes, ttl=CORP_CODES_TTL, neg_ttl=CORP_CODES_NEG,
                          label="Open DART 고유번호")
    return val if isinstance(val, dict) and val else None


def corp_code_for(ticker: str, codes: Optional[dict] = None) -> Optional[str]:
    code = str(ticker or "").upper().strip().split(".")[0]
    codes = corp_codes() if codes is None else codes
    return (codes or {}).get(code)


# ── 개별 API ─────────────────────────────────────────────────────────────────

def company(corp_code: str) -> dict:
    """기업개황 (평평한 사전). 013 이면 DartNoData."""
    return get_json("company", corp_code=corp_code)


def financial_all(corp_code: str, year: int, reprt_code: str, fs_div: str) -> list[dict]:
    d = get_json("fnlttSinglAcntAll", corp_code=corp_code, bsns_year=str(year),
                 reprt_code=reprt_code, fs_div=fs_div)
    rows = d.get("list")
    if not isinstance(rows, list) or not rows:
        raise DartNoData(f"fnlttSinglAcntAll {corp_code} {year} {reprt_code} {fs_div}: list 가 비었다")
    return [r for r in rows if isinstance(r, dict)]


def dividend(corp_code: str, year: int, reprt_code: str = REPORT_FY) -> list[dict]:
    d = get_json("alotMatter", corp_code=corp_code, bsns_year=str(year), reprt_code=reprt_code)
    rows = d.get("list")
    if not isinstance(rows, list) or not rows:
        raise DartNoData(f"alotMatter {corp_code} {year}: list 가 비었다")
    return [r for r in rows if isinstance(r, dict)]


def to_amount(v) -> Optional[float]:
    """'1,234' · '-1,234' · '(1,234)' → float. ''·'-'·None → None (§2.3 — 0 으로 읽지 않는다)."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s or s in ("-", "—"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    try:
        x = float(s)
    except ValueError:
        return None
    return -x if neg else x
