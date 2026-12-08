"""
한국 공식 출처 (2026-12-08) — 공공데이터포털 금융위원회 API (`services/datagokr`) · 금감원 Open DART
(`services/opendart`) · KSIC → GICS 섹터 표 (`services/ksic_sector`).

네이버 로그인 앱 검수가 '네이버 업종 데이터를 어떻게 받는가' 를 물었고, 실제로는 네이버 금융의 비공식
JSON 을 Referer 를 꾸며 부르고 있었다. 운영자 결정으로 전부 공식 출처로 바꿨다. 이 파일이 고정하는 것:
  · 응답 해석 — JSON 정상 · 항목 하나(객체) · 항목 없음("") · resultType=json 인데 XML 로 오는 게이트웨이 오류 ·
    header.resultCode != '00' · 평문 오류. DART status 013(없음)·020(한도)·010(키).
  · T+1 기준일 — 어제부터 평일만 거슬러 묻는다. 휴장일(추석 연휴)은 비어 돌아오고 다음 날로.
  · 쪽 넘김 — totalCount 까지, 반쪽이면 실패.
  · 키 — 없으면 출처를 부르지 않고 닫힌다. 인코딩된 키(%2B…)는 풀어서 쓴다. 키는 예외·로그에 나오지 않는다.
  · KSIC 표 — 가장 긴 접두사, 모르는 코드는 None, 값은 앱의 GICS 11개 섹터뿐.
  · 캐시 키에 시장(KR), 공용 접두사 등록.
  · backend/services 에 네이버 금융 비공식 주소·Referer 위장이 남아 있지 않다.

네트워크는 부르지 않는다 — `_http_get` 을 대역으로 바꾼다.
"""
from __future__ import annotations

import io
import json
import logging
import re
import zipfile
from datetime import date
from pathlib import Path

import pytest

from backend.services import datagokr, opendart, ksic_sector
from backend.services import shared_cache as sc

KEY = "0123456789abcdef" * 4          # 64자리 16진수 — 지금 포털이 주는 키 모양


def _body(items, total=None, code="00"):
    return json.dumps({"response": {
        "header": {"resultCode": code, "resultMsg": "NORMAL SERVICE." if code == "00" else "ERROR"},
        "body": {"numOfRows": 1000, "pageNo": 1, "totalCount": len(items) if total is None else total,
                 "items": ({"item": items} if items else "")}}})


_GATEWAY_XML = ("<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
                "<returnAuthMsg>{msg}</returnAuthMsg><returnReasonCode>{code}</returnReasonCode>"
                "</cmmMsgHeader></OpenAPI_ServiceResponse>")


@pytest.fixture
def portal(monkeypatch):
    monkeypatch.setenv("DATA_GO_KR_API_KEY", KEY)
    calls: list = []
    state = {"by_day": {}, "calls": calls, "raw": None}

    def get(url, params):
        calls.append((url.rsplit("/", 1)[-1], dict(params)))
        assert params["serviceKey"] == datagokr.service_key()
        assert params["resultType"] == "json"
        if state["raw"] is not None:
            r = state["raw"]
            if isinstance(r, Exception):
                raise r
            return r
        items = state["by_day"].get(params.get("basDt"), [])
        n, p = int(params["numOfRows"]), int(params["pageNo"])
        return _body(items[(p - 1) * n: p * n], total=len(items))
    monkeypatch.setattr(datagokr, "_http_get", get)
    return state


# ══════════════════════════════════════════════════════════════════════════════
# 공공데이터포털 — 응답 해석
# ══════════════════════════════════════════════════════════════════════════════

def test_json_body_with_a_list_one_object_or_nothing():
    body = datagokr.parse_payload(_body([{"srtnCd": "005930"}, {"srtnCd": "000660"}]))
    assert len(datagokr._items_of(body)) == 2 and datagokr._total_of(body) == 2
    one = json.loads(_body([]))
    one["response"]["body"]["items"] = {"item": {"srtnCd": "005930"}}       # 항목 하나 = 객체
    assert datagokr._items_of(datagokr.parse_payload(json.dumps(one))) == [{"srtnCd": "005930"}]
    assert datagokr._items_of(datagokr.parse_payload(_body([]))) == []      # 없음 = ""


@pytest.mark.parametrize("code, msg", [("30", "SERVICE_KEY_IS_NOT_REGISTERED_ERROR"),
                                       ("22", "LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR"),
                                       ("12", "NO_OPENAPI_SERVICE_ERROR")])
def test_gateway_errors_come_as_xml_even_when_json_was_asked(code, msg):
    with pytest.raises(datagokr.DataGoKrError) as e:
        datagokr.parse_payload(_GATEWAY_XML.format(code=code, msg=msg))
    assert e.value.code == code and msg in str(e.value)


def test_result_code_other_than_00_is_an_error():
    with pytest.raises(datagokr.DataGoKrError) as e:
        datagokr.parse_payload(_body([], code="03"))
    assert e.value.code == "03"


@pytest.mark.parametrize("text", ["Unauthorized", "API rate limit exceeded", "", "{}", '{"response": 1}'])
def test_plain_text_or_odd_json_is_an_error_not_an_empty_list(text):
    with pytest.raises(datagokr.DataGoKrError):
        datagokr.parse_payload(text)


def test_short_codes_and_market_suffixes():
    assert datagokr.short_code("A005930") == "005930"      # KRX상장종목정보는 A 를 붙인다
    assert datagokr.short_code("005930") == "005930"
    assert datagokr.short_code("0099Z0") == "0099Z0"        # 영숫자 코드 (2024~ 신규 상장)
    assert datagokr.short_code("5930") is None
    assert datagokr.suffix_for("KOSPI") == ".KS" and datagokr.suffix_for("KOSDAQ") == ".KQ"
    assert datagokr.suffix_for("KOSDAQ GLOBAL") == ".KQ"
    assert datagokr.suffix_for("KONEX") is None


# ══════════════════════════════════════════════════════════════════════════════
# 공공데이터포털 — 키
# ══════════════════════════════════════════════════════════════════════════════

def test_encoded_key_is_decoded_once_and_hex_key_is_left_alone(monkeypatch):
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "ab%2Bcd%2Fef%3D%3D")
    assert datagokr.service_key() == "ab+cd/ef=="           # requests 가 한 번만 인코딩하게
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "ab+cd/ef==")
    assert datagokr.service_key() == "ab+cd/ef=="
    monkeypatch.setenv("DATA_GO_KR_API_KEY", f"  {KEY}\n")
    assert datagokr.service_key() == KEY


def test_missing_key_never_calls_the_portal(monkeypatch, caplog):
    monkeypatch.delenv("DATA_GO_KR_API_KEY", raising=False)
    monkeypatch.setattr(datagokr, "_http_get", lambda *a: (_ for _ in ()).throw(AssertionError("불렀다")))
    monkeypatch.setattr(datagokr, "_last_missing_warn", [-1e18])
    with caplog.at_level(logging.WARNING), pytest.raises(datagokr.DataGoKrUnavailable):
        datagokr.call(datagokr.STOCK_PRICE_URL, basDt="20261207")
    assert "DATA_GO_KR_API_KEY" in caplog.text


def test_the_key_never_appears_in_errors(monkeypatch):
    monkeypatch.setenv("DATA_GO_KR_API_KEY", KEY)
    import requests

    def boom(url, params=None, timeout=None):
        raise requests.ConnectionError(f"Max retries exceeded with url: {url}?serviceKey={params['serviceKey']}")
    monkeypatch.setattr(requests, "get", boom)
    with pytest.raises(datagokr.DataGoKrError) as e:
        datagokr.call(datagokr.STOCK_PRICE_URL, basDt="20261207")
    assert KEY not in str(e.value) and "***" in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__, "원래 예외(키 포함)를 매달지 않는다"


# ══════════════════════════════════════════════════════════════════════════════
# 공공데이터포털 — T+1 기준일 · 쪽 넘김
# ══════════════════════════════════════════════════════════════════════════════

def test_latest_basdt_is_yesterday_when_published(portal):
    # 2026-12-08 (화) — 통합이 라이브로 확인한 최신 basDt 는 20261207 (월)
    portal["by_day"] = {"20261207": [{"srtnCd": "005930"}]}
    assert datagokr.latest_basdt(datagokr.STOCK_PRICE_URL, today=date(2026, 12, 8)) == "20261207"
    assert [c[1]["numOfRows"] for c in portal["calls"]] == [1], "기준일을 찾는 데 한 행만 묻는다"


def test_monday_morning_reaches_back_to_friday_without_asking_the_weekend(portal):
    portal["by_day"] = {"20261204": [{"srtnCd": "005930"}]}
    assert datagokr.latest_basdt(datagokr.STOCK_PRICE_URL, today=date(2026, 12, 7)) == "20261204"
    assert [c[1]["basDt"] for c in portal["calls"]] == ["20261204"], "토·일을 물었다"


def test_holidays_come_back_empty_and_are_skipped(portal):
    """2026 추석 연휴(9/24~9/26 목·금·토, 대체휴일 없음 가정) — 휴장일은 totalCount 0 으로 온다."""
    portal["by_day"] = {"20260923": [{"srtnCd": "005930"}]}
    assert datagokr.latest_basdt(datagokr.STOCK_PRICE_URL, today=date(2026, 9, 29)) == "20260923"
    assert [c[1]["basDt"] for c in portal["calls"]] == ["20260928", "20260925", "20260924", "20260923"]


def test_no_data_for_ten_weekdays_is_none_and_logged(portal, caplog):
    with caplog.at_level(logging.WARNING):
        assert datagokr.latest_basdt(datagokr.STOCK_PRICE_URL, today=date(2026, 12, 8)) is None
    assert len(portal["calls"]) == 10 and "자료가 없다" in caplog.text


def test_paging_reads_until_total_count(portal, monkeypatch):
    monkeypatch.setattr(datagokr, "PAGE_ROWS", 2)
    portal["by_day"] = {"20261207": [{"srtnCd": f"{i:05d}0"} for i in range(5)]}
    rows = datagokr.fetch_all(datagokr.STOCK_PRICE_URL, "20261207")
    assert len(rows) == 5 and [c[1]["pageNo"] for c in portal["calls"]] == [1, 2, 3]


def test_a_short_read_is_a_failure_not_a_half_list(portal, monkeypatch):
    monkeypatch.setattr(datagokr, "PAGE_ROWS", 2)
    monkeypatch.setattr(datagokr, "_MAX_PAGES", 2)          # 터무니없는 totalCount — 쪽 상한에 걸린다
    portal["by_day"] = {"20261207": [{"srtnCd": f"{i:05d}0"} for i in range(9)]}
    with pytest.raises(datagokr.DataGoKrError, match="9행 중 4행"):
        datagokr.fetch_all(datagokr.STOCK_PRICE_URL, "20261207")


def test_stock_table_keeps_kospi_kosdaq_and_reads_numbers(portal, monkeypatch):
    from datetime import datetime

    from backend.services import market_calendar as mcal
    monkeypatch.setattr(mcal, "now_kst", lambda: datetime(2026, 12, 8, 10, 0, tzinfo=mcal.KST))
    portal["by_day"] = {"20261207": [
        {"basDt": "20261207", "srtnCd": "005930", "itmsNm": "삼성전자", "mrktCtg": "KOSPI",
         "clpr": "55000", "lstgStCnt": "5919637922", "mrktTotAmt": "325580085710000"},
        {"basDt": "20261207", "srtnCd": "247540", "itmsNm": "에코프로비엠", "mrktCtg": "KOSDAQ",
         "clpr": "100,000", "lstgStCnt": "97801344", "mrktTotAmt": "9780134400000"},
        {"basDt": "20261207", "srtnCd": "278990", "itmsNm": "코넥스", "mrktCtg": "KONEX",
         "clpr": "1", "lstgStCnt": "1", "mrktTotAmt": "1"},
    ]}
    got = datagokr._fetch_stock_table()
    assert got["basDt"] == "20261207"
    assert set(got["rows"]) == {"005930.KS", "247540.KQ"}
    assert got["rows"]["247540.KQ"] == {"name": "에코프로비엠", "mcap": 9780134400000.0, "close": 100000.0,
                                        "shares": 97801344.0}


def test_gateway_limit_error_surfaces_from_a_fetch(portal):
    portal["raw"] = _GATEWAY_XML.format(code="22", msg="LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR")
    with pytest.raises(datagokr.DataGoKrError) as e:
        datagokr.fetch_latest(datagokr.STOCK_PRICE_URL, today=date(2026, 12, 8))
    assert e.value.code == "22"


def test_stock_table_failure_is_none_and_remembered(monkeypatch):
    """실패는 값으로 저장하지 않는다 — None 과 짧은 실패 표식 (shared_cache)."""
    n = {"calls": 0}

    def fail():
        n["calls"] += 1
        raise datagokr.DataGoKrError("down")
    sc.forget(datagokr.STOCK_TABLE_KEY)
    assert datagokr.stock_table(fetch=fail) is None
    assert datagokr.stock_table(fetch=fail) is None
    assert n["calls"] == 1
    sc.forget(datagokr.STOCK_TABLE_KEY)


# ══════════════════════════════════════════════════════════════════════════════
# Open DART
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture
def dart_key(monkeypatch):
    monkeypatch.setenv("DART_API_KEY", "f" * 40)
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: None)
    monkeypatch.setattr("backend.db.market_cache.save_common", lambda *a, **k: None)
    opendart._limit_until[0] = 0.0
    yield
    opendart._limit_until[0] = 0.0


def test_company_overview_is_flat(dart_key, monkeypatch):
    # 통합 라이브 확인(2026-12-08): 00126380 → status 000, stock_code 005930, induty_code 264
    payload = {"status": "000", "message": "정상", "corp_name": "삼성전자(주)", "stock_code": "005930",
               "corp_cls": "Y", "induty_code": "264", "acc_mt": "12"}
    monkeypatch.setattr(opendart, "_http_get", lambda url, params, timeout=None: json.dumps(payload).encode())
    d = opendart.company("00126380")
    assert d["induty_code"] == "264" and ksic_sector.sector_for(d["induty_code"]) == "Technology"


def test_no_data_is_an_observation_not_a_failure(dart_key, monkeypatch):
    monkeypatch.setattr(opendart, "_http_get",
                        lambda url, params, timeout=None: b'{"status":"013","message":"no data"}')
    with pytest.raises(opendart.DartNoData):
        opendart.company("00000000")


def test_daily_limit_closes_the_source_until_midnight(dart_key, monkeypatch, caplog):
    calls = []

    def get(url, params, timeout=None):
        calls.append(url)
        return b'{"status":"020","message":"limit"}'
    monkeypatch.setattr(opendart, "_http_get", get)
    with caplog.at_level(logging.ERROR), pytest.raises(opendart.DartUnavailable):
        opendart.company("00126380")
    assert "한도" in caplog.text and opendart.limited_until() > 0
    with pytest.raises(opendart.DartUnavailable):
        opendart.company("00164779")
    assert len(calls) == 1, "한도를 넘긴 뒤에도 DART 를 다시 두드렸다"


def test_key_errors_are_logged_loudly(dart_key, monkeypatch, caplog):
    monkeypatch.setattr(opendart, "_http_get",
                        lambda url, params, timeout=None: b'{"status":"010","message":"unregistered key"}')
    with caplog.at_level(logging.ERROR), pytest.raises(opendart.DartError) as e:
        opendart.company("00126380")
    assert e.value.status == "010" and "DART_API_KEY" in caplog.text


def test_missing_dart_key_never_calls(monkeypatch):
    monkeypatch.delenv("DART_API_KEY", raising=False)
    monkeypatch.setattr(opendart, "_http_get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("불렀다")))
    with pytest.raises(opendart.DartUnavailable):
        opendart.company("00126380")


def test_dart_key_never_appears_in_errors(dart_key, monkeypatch):
    import requests

    def boom(url, params=None, timeout=None):
        raise requests.HTTPError(f"500 Server Error for url: {url}?crtfc_key={params['crtfc_key']}")
    monkeypatch.setattr(requests, "get", boom)
    with pytest.raises(opendart.DartError) as e:
        opendart.company("00126380")
    assert "f" * 40 not in str(e.value) and e.value.__suppress_context__


def _corp_zip(rows):
    xml = "<result>" + "".join(
        f"<list><corp_code>{c}</corp_code><corp_name>{n}</corp_name><corp_eng_name>x</corp_eng_name>"
        f"<stock_code>{s}</stock_code><modify_date>20261201</modify_date></list>" for c, n, s in rows) + "</result>"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", xml.encode("utf-8"))
    return buf.getvalue()


def test_corp_code_zip_keeps_listed_companies_only():
    blob = _corp_zip([("00126380", "삼성전자", "005930"), ("00164779", "SK하이닉스", "000660"),
                      ("00434003", "비상장", " ")])
    assert opendart.parse_corp_codes(blob) == {"005930": "00126380", "000660": "00164779"}


def test_corp_code_error_body_is_an_error_not_an_empty_map(dart_key):
    with pytest.raises(opendart.DartError) as e:
        opendart.parse_corp_codes(b'{"status":"010","message":"unregistered key"}')
    assert e.value.status == "010"
    with pytest.raises(opendart.DartError):
        opendart.parse_corp_codes(_corp_zip([("00434003", "비상장", "")]))


# ══════════════════════════════════════════════════════════════════════════════
# KSIC → GICS
# ══════════════════════════════════════════════════════════════════════════════

def test_ksic_table_is_explicit_and_uses_only_app_sectors():
    from backend.services.sector_lookup import normalize_sector
    for k, v in ksic_sector.KSIC_SECTOR.items():
        assert k.isdigit() and 2 <= len(k) <= 5, k
        assert v is None or (v in ksic_sector.SECTORS and normalize_sector(v) == v), (k, v)
    assert len(ksic_sector.SECTORS) == 11


@pytest.mark.parametrize("code, want", [
    ("264", "Technology"),               # 삼성전자 (통합 라이브 확인) — 통신·방송장비
    ("261", "Technology"),               # 반도체
    ("26", "Technology"),                # 중분류만 와도
    ("265", "Consumer Discretionary"),   # 영상·음향기기 (TV)
    ("28202", "Industrials"),            # 축전지 (2차전지 셀)
    ("2927", "Technology"),              # 반도체 제조용 기계
    ("29271", "Technology"),
    ("20423", "Consumer Staples"),       # 화장품
    ("2042", "Materials"),               # 세제·화장품 세분류 없이 오면 화학
    ("21", "Healthcare"),
    ("63120", "Communication Services"), # 포털 (NAVER·카카오)
    ("6311", "Technology"),              # 호스팅·자료처리
    ("58211", "Communication Services"), # 게임
    ("58221", "Technology"),             # 시스템 소프트웨어
    ("582", None),                       # 3자리만 — 게임인지 시스템인지 모른다
    ("292", None),                       # 3자리만 — 반도체 장비(2927)가 섞인다
    ("29241", "Industrials"),            # 건설·광업용 기계
    ("221", None), ("22110", "Consumer Discretionary"), ("22191", "Materials"),
    ("649", None), ("6499", None), ("64999", "Financials"), ("64911", "Financials"),
    ("64110", "Financials"),             # 은행
    ("64992", None),                     # 지주회사 — 금융지주·사업지주가 섞인다
    ("70113", "Healthcare"),             # 의학·약학 연구개발
    ("70111", None),                     # 자연과학 연구개발 — 섞인다
    # 라이브 2026-12-09: 한 분류에 GICS 섹터가 섞이는 코드 → 야후 단건 조회로 (None)
    ("29229", None),                     # 기타 특수목적용 기계 (주성엔지니어링 = 반도체 장비)
    ("29221", "Industrials"),            # 같은 2922 의 다른 세세분류는 그대로
    ("465", None), ("46591", None),      # 기계장비 도매 (ISC·에스에이엠티 = 반도체 검사·부품)
    ("46410", "Industrials"),            # 다른 도매는 그대로
    ("739", None), ("73902", None),      # 기타 전문·과학·기술 서비스 (두산테스나 = 반도체 테스트)
    ("72129", None),                     # 기타 엔지니어링 서비스 (포스코DX = IT 서비스)
    ("72121", "Industrials"),            # 다른 엔지니어링은 그대로
    ("58222", None),                     # 응용 소프트웨어 (루닛 = 헬스케어)
    ("68112", "Real Estate"),
    ("35110", "Utilities"),
    ("99999", None), ("", None), (None, None), ("ab", None),
])
def test_longest_prefix_wins(code, want):
    assert ksic_sector.sector_for(code) == want


def test_is_known_separates_deliberate_none_from_unknown():
    assert ksic_sector.is_known("64992") and ksic_sector.sector_for("64992") is None
    assert not ksic_sector.is_known("99999")


# ══════════════════════════════════════════════════════════════════════════════
# 캐시 키 · 정리 접두사
# ══════════════════════════════════════════════════════════════════════════════

def test_cache_keys_carry_the_market_and_a_registered_prefix():
    from backend.services import kr_valuation, sector_lookup
    keys = [datagokr.STOCK_TABLE_KEY, datagokr.LISTED_KEY, opendart.CORP_CODES_KEY, opendart.LIMIT_KEY,
            sector_lookup._DART_TABLE_KEY, kr_valuation._cache_key("005930")]
    for k in keys:
        assert ":KR" in k, f"캐시 키에 시장이 없다 (§2.1): {k}"
        assert k.split(":", 1)[0] in sc.SHARED_PREFIXES, f"정리 접두사에 없다: {k}"
    from backend.services import korea_universe as ku
    assert ku._ETF_KEY == "kr_etf_listing:v2", "출처를 바꿨으니 옛 네이버 ETF 목록을 읽지 않는다"


# ══════════════════════════════════════════════════════════════════════════════
# 네이버 비공식 경로가 남아 있지 않다
# ══════════════════════════════════════════════════════════════════════════════

_FORBIDDEN = re.compile(r"m\.stock\.naver\.com|finance\.naver\.com|(?<![\w.])stock\.naver\.com|[\"']Referer[\"']")


def test_no_naver_finance_endpoints_or_referer_spoofing_in_services():
    root = Path(__file__).resolve().parents[1]
    hits = []
    for sub in ("services", "routers", "db"):
        for p in (root / sub).rglob("*.py"):
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if _FORBIDDEN.search(line):
                    hits.append(f"{p.relative_to(root)}:{i}: {line.strip()[:100]}")
    assert not hits, "네이버 금융 비공식 주소나 Referer 위장이 남아 있다:\n" + "\n".join(hits)


@pytest.mark.parametrize("code, ko, en, want", [
    ("64992", "하나금융지주", "Hana Financial Group", "Financials"),
    ("64992", "신한지주", "SHINHAN FINANCIAL GROUP CO., LTD.", "Financials"),   # 영문명으로
    ("649", "메리츠금융지주", "", "Financials"),
    ("7151", "BNK금융지주", "", "Financials"),
    ("64992", "LG", "LG Corp.", None),                                          # 사업지주
    ("64992", "SK", "SK Inc.", None),
    ("26110", "가나금융", "", None),                                             # 지주회사 코드가 아니면 이름을 보지 않는다
])
def test_financial_holding_company_rule(code, ko, en, want):
    assert ksic_sector.holding_company_sector(code, ko, en) == want
