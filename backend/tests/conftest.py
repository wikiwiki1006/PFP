"""
backend/tests/conftest.py
─────────────────────────
실DB 에 붙는 테스트의 공용 배관.

이 리포의 테스트는 거의 전부 모킹이다. 그래도 실DB 가 필요한 것이 있다 —
`user_write_lock` 은 PostgreSQL advisory lock 이라 모킹하면 검증이 성립하지
않는다 (가짜 락은 언제나 성공하므로 락이 아예 없어도 통과한다). 창마다 전용
DB 를 둔 것이 그걸 가능하게 하려는 것이다.

실DB 테스트에는 매번 같은 세 가지가 필요한데, 셋 다 빼먹으면 조용히 틀린다.
그래서 파일마다 다시 쓰지 않고 여기 모아 둔다.

  1. 풀 생명주기 — 열고, **끝나면 반드시 원상복구**
  2. 붙은 DB 가드 — 로컬인지, 그리고 남의 DB 가 아닌지
  3. 사용자 행 준비·정리 — holdings·trade_log 가 users(id) 를 FK 로 문다

**autouse 로 만들지 않는다.** 필요한 테스트만 `live_db` / `db_uid` 를 인자로
받아 간다. 전역으로 켜면 나머지 모킹 테스트가 전부 실DB 를 물게 된다.
"""
from __future__ import annotations

import asyncio.proactor_events
import os
import socket
import uuid
from urllib.parse import urlsplit

import pytest

import backend.db as db

# ── 바깥 네트워크를 막는다 ─────────────────────────────────────────────────────
#
# 테스트가 조용히 인터넷을 타면 두 가지가 동시에 나빠진다.
#
# **결과가 비결정적이 된다.** 받아 온 값이 프롬프트나 단언에 섞이면, 같은
# 코드가 날마다 다른 것을 검사한다.
#
# **그리고 다섯 창이 같이 죽는다.** yfinance 는 IP 단위로 레이트리밋을 걸고
# (§7.7), 게이트를 돌릴 때마다 다섯 창이 같이 나가면 한 창이 걸릴 때 전부
# 걸린다.
#
# 이걸 넣게 된 계기가 정확히 그 형태였다. `get_sector_changes` 가 빈 결과를
# 주는지 재는 테스트에서 `get_close_df` 만 막았는데, 그 함수는 그걸 쓰지 않고
# `_get_sector_etf_df_1mo` 를 쓴다. 그래서 **진짜 섹터 등락률을 받아 왔다.**
# 단언이 `== {}` 라 실패로 드러났지, 조금만 느슨했으면 매 실행마다 조용히
# 나가면서 통과했을 것이다.
#
# 막고 재봤더니 전체 스위트가 **바깥으로 18번** 나가고 있었고 그래도 전부
# 통과했다 — 실패가 전부 폴백에 흡수돼서 아무도 몰랐다. 그래서 이 가드는
# 지금 아무 테스트도 깨뜨리지 않으면서 그 부류를 통째로 막는다.
#
# localhost 는 연다. 실DB 테스트가 로컬 도커 postgres 를 쓴다.
#
# ## 파이썬 소켓만 막으면 C 로 나가는 길이 샌다
#
# `socket.socket.connect` 는 파이썬이 여는 연결만 본다. 두 길이 그걸 지나지
# 않는다 — 둘 다 이 가드를 건 채로 실제로 나가는 것을 재현했다:
#
#   curl_cffi   yfinance 1.4 가 쓰는 HTTP 클라이언트. libcurl 이 C 에서 소켓을
#               연다. `yf.Ticker("^VIX").history("5d")` 가 5행을 받아 왔고
#               같은 프로세스의 `requests` 는 막혔다.
#   asyncio     윈도우 기본 루프(Proactor)는 `ConnectEx` 로 연결한다.
#               `asyncio.open_connection` 이 OutboundBlocked 대신 타임아웃이
#               됐다. (리눅스 셀렉터 루프는 `sock.connect` 를 불러 원래 막힌다.)
#
# 그래서 셋을 건다. curl 은 요청 URL 을 넣는 `Curl.setopt(CurlOpt.URL)` —
# 동기·비동기·웹소켓이 전부 이 한 곳을 지난다. asyncio 는 `sock_connect`.
#
# **이 가드가 안 덮는 것**: 다른 C 확장이 여는 연결(grpc 코어 등 — 지금
# 백엔드는 쓰지 않는다), 그리고 curl 에서 URL 은 로컬인데 프록시 옵션으로
# 바깥에 붙는 경우.
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}


def _configured_db_host(environ) -> str:
    """설정된 DB 호스트 — `backend.db._dsn()` 과 같은 우선순위.
    DATABASE_URL 이 있으면 그 URL 의 호스트, 없으면 DB_HOST. 둘 다 없으면 ""."""
    url = (environ.get("DATABASE_URL") or "").strip()
    if url:
        try:
            return (urlsplit(url).hostname or "").lower()
        except ValueError:
            return ""
    return (environ.get("DB_HOST") or "").strip().lower()


# 실DB 가 원격(Neon 개발 브랜치)일 수 있게 됐다. 설정된 DB 호스트는 **파이썬
# 소켓 가드에서만** 연다 — curl·asyncio 로 DB 에 붙을 일은 없다.
#
# 다만 이 허용이 psycopg2 를 통과시키는 것은 아니다. 실측했다: libpq 는 C 에서
# 자기 소켓을 열어 `socket.socket.connect` 를 아예 지나지 않는다 (가드를 건
# 채로 192.0.2.1 에 psycopg2.connect 를 걸면 거부가 아니라 타임아웃이 난다).
# 즉 이 가드는 DB 연결을 막은 적이 없고, 막을 수도 없다. 그래서 **DB 쪽
# 안전장치는 이 가드가 아니라 아래 `decide_db_target` 이다** — 원격이면 개발
# 표식이 있을 때만 진행한다. 여기서 호스트를 여는 것은 파이썬 소켓으로 그
# 호스트를 찌르는 경로(포트 확인 등)까지 같은 규칙을 따르게 하려는 것이다.
# `backend.db` 를 위에서 import 했으므로 backend/.env 는 이미 환경에 올라와 있다.
_DB_HOST = _configured_db_host(os.environ)
_SOCKET_ALLOWED = _LOCAL_HOSTS | ({_DB_HOST} if _DB_HOST else set())


class OutboundBlocked(RuntimeError):
    """테스트가 바깥으로 연결을 시도했다."""


# 막은 시도를 **어느 테스트가** 했는지 남기고, 그 테스트를 실패시킨다.
#
# 막기만 하면 부족하다. 호출한 코드가 예외를 폴백으로 삼키면 테스트는 초록이고
# "나가려 했다" 는 사실은 어디에도 안 남는다 — 위의 18번이 그렇게 숨어 있었다.
# curl 가드를 걸고 재 보니 게이트마다 야후로 3번 나가고 있었다 (KRX 관측
# 캘린더). 기대고 있던 테스트는 둘이다: 하나는 `in (True, False)` 라는 늘 참인
# 단언이라 통과했고, 다른 하나는 **앞 테스트가 받아 온 캘린더를 프로세스 메모로
# 물려받아** 통과했다 — 혼자 돌리면 그 자신이 나갔고, 오프라인이면 실패했다.
# 결과가 네트워크 상태와 실행 순서에 달려 있었다.
#
# 그래서 테스트 안에서 막힌 시도는 그 테스트의 **teardown 오류**가 된다.
# 가드를 일부러 건드리는 검사는 `refused_outbound` 로 시도를 받아 간다.
# 어느 테스트의 검사 구간에도 들지 않은 시도(수집 중·테스트 사이·모듈 범위
# 픽스처 준비)는 세션을 실패로 만든다.
#
# 한계: 테스트가 끝난 뒤에도 도는 백그라운드 스레드의 시도는 그다음 테스트에
# 붙는다. 그런 오류가 나면 앞 테스트가 띄운 스레드부터 본다. 그리고 프로세스
# 메모가 있는 경로는 **처음 부른 테스트만** 나간다 — 오류는 그 테스트에 뜬다.
_ATTEMPTS: list[tuple[str, str, str]] = []          # (테스트, 경로, 호스트)
_CLAIMED: set[int] = set()                           # 일부러 낸 시도
_OWNED: set[int] = set()                             # 어느 테스트의 검사 구간에 든 시도
_OUTSIDE_TESTS = ("(수집 중)", "(테스트 사이)")
_RUNNING = [_OUTSIDE_TESTS[0]]


def _refuse(via: str, host: str) -> OutboundBlocked:
    _ATTEMPTS.append((_RUNNING[0], via, host))
    return OutboundBlocked(
        f"a test tried to reach {host} via {via}. Tests must not use the network: "
        "the result stops being deterministic, and five windows running "
        "the gate together will trip the same rate limit. Mock the entry "
        "point this code path actually uses -- note that two functions "
        "with similar names often do not share one. "
        "(테스트가 바깥으로 나갔다.)"
    )


def _host_of(address) -> str:
    if isinstance(address, tuple) and address:
        return str(address[0])
    return str(address)


_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex
_real_proactor_sock_connect = asyncio.proactor_events.BaseProactorEventLoop.sock_connect


def _guard(self, address, *args, **kwargs):
    host = _host_of(address)
    if host.lower() not in _SOCKET_ALLOWED:
        raise _refuse("socket", host)
    return _real_connect(self, address, *args, **kwargs)


def _guard_ex(self, address, *args, **kwargs):
    host = _host_of(address)
    if host.lower() not in _SOCKET_ALLOWED:
        raise _refuse("socket", host)
    return _real_connect_ex(self, address, *args, **kwargs)


async def _guard_proactor(self, sock, address):
    host = _host_of(address)
    if host not in _LOCAL_HOSTS:
        raise _refuse("asyncio", host)
    return await _real_proactor_sock_connect(self, sock, address)


def _curl_url_host(value) -> str:
    raw = value.decode("utf-8", "replace") if isinstance(value, (bytes, bytearray)) else str(value)
    try:
        return (urlsplit(raw).hostname or "").lower()
    except ValueError:
        return ""


_curl_restore = None


def _install_curl_guard() -> None:
    """curl_cffi 가 없으면 걸 곳도 새는 길도 없다."""
    global _curl_restore
    try:
        from curl_cffi.curl import Curl, CurlOpt
    except ImportError:
        return
    real_setopt = Curl.setopt

    def guarded_setopt(self, option, value):
        if option == CurlOpt.URL:
            host = _curl_url_host(value)
            # URL 에서 호스트를 못 읽으면 로컬로 치지 않는다 — 소켓 쪽의 "" 는
            # '모든 인터페이스' 지만 URL 에서는 '모름' 이다.
            if not host or host not in _LOCAL_HOSTS:
                raise _refuse("curl_cffi", host or repr(value)[:80])
        return real_setopt(self, option, value)

    Curl.setopt = guarded_setopt

    def restore():
        Curl.setopt = real_setopt

    _curl_restore = restore


def pytest_configure(config):
    """**수집 전에** 건다.

    autouse 픽스처로 하면 수집이 끝난 뒤에야 걸린다. 그런데 모듈 수준에서
    무언가를 만드는 테스트 파일이 있으면(이 리포의 프롬프트 코퍼스가 그렇다)
    그 호출은 import 시점, 즉 **픽스처보다 먼저** 일어난다. 실제로 그 코퍼스가
    수집할 때마다 네이버에 붙고 있었고, 픽스처 방식으로는 그게 안 잡혔다.
    """
    socket.socket.connect = _guard
    socket.socket.connect_ex = _guard_ex
    asyncio.proactor_events.BaseProactorEventLoop.sock_connect = _guard_proactor
    _install_curl_guard()


def pytest_unconfigure(config):
    socket.socket.connect = _real_connect
    socket.socket.connect_ex = _real_connect_ex
    asyncio.proactor_events.BaseProactorEventLoop.sock_connect = _real_proactor_sock_connect
    if _curl_restore is not None:
        _curl_restore()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    _RUNNING[0] = item.nodeid
    yield
    _RUNNING[0] = _OUTSIDE_TESTS[1]


@pytest.fixture
def refused_outbound():
    """가드를 **일부러** 건드리는 검사용. 부르면 이 테스트에서 막힌 시도를
    `[(경로, 호스트)]` 로 돌려주고, 그것들을 의도한 것으로 표시한다.

    부르지 않으면 그 시도는 아래 자동 검사에 걸린다 — 가드 검사도 자기가 무엇을
    막았는지 확인하게 하려는 것이다.
    """
    start = len(_ATTEMPTS)

    def seen() -> list[tuple[str, str]]:
        end = len(_ATTEMPTS)
        _CLAIMED.update(range(start, end))
        return [(via, host) for _, via, host in _ATTEMPTS[start:end]]

    return seen


@pytest.fixture(autouse=True)
def _no_fmp_key_by_default(monkeypatch):
    """FMP 키를 지운 채로 테스트한다 — 미국 시세 경로가 yfinance 로 돈다.

    backend/.env 에 실제 FMP_API_KEY 가 있으면 `backend.db` import 가 그것을
    환경에 올린다. 그대로 두면 미국 티커를 쓰는 기존 테스트가 전부 FMP 로 나가려
    한다 (위 네트워크 가드에 막힌다). FMP 경로를 재는 테스트는 직접
    `monkeypatch.setenv("FMP_API_KEY", ...)` 하고 `fmp.get` 을 대역으로 바꾼다.
    """
    monkeypatch.delenv("FMP_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _no_title_translation_by_default(monkeypatch):
    """미국 기사 제목 번역(`services/headline_ko`)을 끈 채로 테스트한다.

    뉴스 탭·브리핑의 미국 경로는 제목을 Anthropic 으로 옮기려 한다. backend/.env 에 실제
    ANTHROPIC_API_KEY 가 있으면 배경 스레드가 모델을 부르려다 네트워크 가드에 막히고, 응답은
    그 일을 최대 1.5초 기다린다. 번역 경로를 재는 테스트(test_headline_ko.py)는 `_ai_on` 과
    `_call_model` 을 직접 바꾼다."""
    from backend.services import headline_ko
    monkeypatch.setattr(headline_ko, "_ai_on", lambda: False)
    headline_ko.reset_state()
    yield
    headline_ko.reset_state()


@pytest.fixture(autouse=True)
def _no_naver_search_key_by_default(monkeypatch):
    """네이버 뉴스 검색 키를 지운 채로 테스트한다 — 한국 뉴스가 야후 경로로 돈다.

    `services/naver_news.py` 는 NAVER API HUB 키, 없으면 개발자센터 검색 키, 그것도
    없으면 로그인 앱 키(NAVER_CLIENT_ID/SECRET)를 쓴다. backend/.env 에 로그인 앱 키가
    있어서 그대로 두면 한국 뉴스를 지나는 테스트가 openapi.naver.com 으로 나가려 한다
    (위 네트워크 가드에 막힌다). 로그인 라우터(routers/auth.py)는 import 할 때 상수로
    읽어 두므로 여기서 지워도 영향이 없다. 네이버 경로를 재는 테스트는 직접
    `monkeypatch.setenv(...)` 하고 `requests.get` 을 대역으로 바꾼다.

    실패 창(10분)도 테스트마다 닫는다 — 앞 테스트의 실패가 뒤 테스트로 새지 않게.
    """
    for name in ("NAVER_API_HUB_CLIENT_ID", "NAVER_API_HUB_CLIENT_SECRET",
                 "NAVER_SEARCH_CLIENT_ID", "NAVER_SEARCH_CLIENT_SECRET",
                 "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    from backend.services import naver_news
    naver_news.reset_state()
    yield
    naver_news.reset_state()


@pytest.fixture(autouse=True)
def _no_split_history_fetch_by_default(monkeypatch):
    """분할 이력(`services/splits.histories` — FMP·yfinance)을 받지 않는다. 기본은 '분할 없음(확인함)'.

    장부의 모든 읽기·쓰기가 분할 이력을 묻는다 (2026-12-04 — 분할 전 거래 자동 환산). 그대로 두면
    포트폴리오를 지나는 기존 테스트가 전부 바깥으로 나가려 하고(위 네트워크 가드), 공용 캐시
    (`common_cache`, 실DB 테스트면 개발 DB)에 시험 값이 남아 개발 서버의 분할 계산을 흐린다 — 그래서
    출처(`_fetch`)가 아니라 `histories` 를 통째로 바꾼다. 분할을 재는 테스트는 `histories` 를 자기 대역으로
    바꾸고, 원래 함수를 재는 테스트는 import 시점에 잡아 둔다 (test_splits.py)."""
    from backend.services import splits

    def _none(tickers):
        return {str(t).upper().strip(): ([], splits.STATUS_OK)
                for t in dict.fromkeys(tickers or []) if str(t).strip()}
    monkeypatch.setattr(splits, "histories", _none)


@pytest.fixture(autouse=True)
def _no_kr_official_keys_by_default(monkeypatch):
    """한국 공식 출처 키(Open DART · 공공데이터포털)를 지운 채로 테스트한다 — 두 출처는 '키 없음' 으로 닫힌다.

    backend/.env 에 실제 키가 들어가면 그대로 두는 한 한국 종목을 지나는 테스트가 opendart.fss.or.kr ·
    apis.data.go.kr 로 나가려 한다 (위 네트워크 가드에 막힌다). 출처를 재는 테스트는 직접 키를 넣고
    `opendart._http_get` · `datagokr._http_get` 을 대역으로 바꾼다. DART 한도 표식(프로세스 메모리)과
    두 출처의 공용 캐시 메모리 사본도 테스트마다 비운다."""
    for name in ("DART_API_KEY", "DATA_GO_KR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    from backend.services import datagokr, opendart
    from backend.services import shared_cache as sc
    opendart._limit_until[0] = 0.0
    for k in (datagokr.STOCK_TABLE_KEY, datagokr.LISTED_KEY, opendart.CORP_CODES_KEY):
        sc.forget(k)
    yield
    opendart._limit_until[0] = 0.0


@pytest.fixture(autouse=True)
def _no_kr_etf_listing_fetch_by_default(monkeypatch):
    """한국 ETF·ETN 목록(`korea_universe.fetch_etf_etn_listing`, 공공데이터포털)을 받지 않는다.

    한국 검색·종목 확인(`search_listed` · `lookup`)이 상장목록에 없는 코드를 만나면 ETF 목록을 받으러
    간다 (2026-11-30 — 상장목록에는 ETF 가 없다). 상장목록·이름 사전만 대역으로 바꾼 기존 테스트가
    그 길로 apis.data.go.kr 에 나가려 한다 (위 네트워크 가드에 막힌다). 기본은 '받지 못함' 이고,
    ETF 경로를 재는 테스트는 `korea_universe.etf_listing` 을 대역으로 바꾸거나 원래 함수를 import 시점에
    잡아 둔다 (test_timing_qa_followups.py).

    korea_universe 의 프로세스 메모리(10분 · `_stale` 은 1시간)도 테스트마다 비운다. 앞 테스트가 진짜
    `get_common` 을 출처로 남긴 이름 사전이 뒤 테스트의 '사전이 비었다' 를 덮었다 (전체 실행에서만
    test_sell_name_dictionary_empty 가 503 대신 이름을 풀었다 — 2026-11-30)."""
    from backend.services import korea_universe as ku

    def _offline():
        raise RuntimeError("tests: 한국 ETF 목록은 받지 않는다 (conftest)")
    monkeypatch.setattr(ku, "fetch_etf_etn_listing", _offline)
    # 검색 정렬의 시총 순위 예비(`search_rank` — 스캔 유니버스가 비면 공공데이터포털 시총 순위, 2026-12-04)도
    # 같다. 유니버스를 빈 대역으로 둔 검색 테스트가 그 길로 출처에 나가려 한다. 그 경로를
    # 재는 테스트(test_korea_search_rank_fallback.py)는 원래 함수를 import 시점에 잡아 둔다.
    def _offline_rank():
        raise RuntimeError("tests: 한국 시총 순위는 받지 않는다 (conftest)")
    monkeypatch.setattr(ku, "_fetch_cap_rank", _offline_rank)
    from backend.services import shared_cache as sc
    sc.forget(ku._ETF_KEY)
    sc.forget(ku._CAP_RANK_KEY)
    ku.clear_memory_cache()


@pytest.fixture(autouse=True)
def _fresh_shared_book():
    """포트폴리오 장부 공유 캐시(`routers/portfolio._shared_book`, 프로세스 메모리)를 테스트마다 비운다 —
    (사용자, 시장) 마다 원장 지문 + 가격 지문이 같으면 다시 쓰므로(최대 10분), 같은 대역 원장·가격에 다른
    대역(분할 이력·체결가 등 지문 밖 입력)을 쓰는 뒤 테스트가 앞 테스트의 장부를 받는다. 라우터를 import 하지
    않은 테스트는 건드리지 않는다."""
    import sys
    prt = sys.modules.get("backend.routers.portfolio")
    if prt is not None:
        prt._book_clear()
    yield
    prt = sys.modules.get("backend.routers.portfolio")
    if prt is not None:
        prt._book_clear()


@pytest.fixture(autouse=True)
def _no_db_auto_reconnect(monkeypatch):
    """DB 자동 재연결은 앱 기동(`main.on_startup`)이 켠다. 기동 경로를 직접
    부르는 테스트가 있어서, 그대로 두면 이후 테스트의 `is_available()` 이
    실DB 에 몰래 붙으려 한다 (소켓 가드는 libpq 를 못 막는다). 매 테스트를
    꺼진 상태로 시작한다."""
    from backend import db as _db
    monkeypatch.setattr(_db, "_auto_reconnect", False)
    monkeypatch.setattr(_db, "_on_reconnect", None)


@pytest.fixture(autouse=True)
def _outbound_attempt_fails_the_test():
    start = len(_ATTEMPTS)
    yield
    end = len(_ATTEMPTS)
    _OWNED.update(range(start, end))
    stray = [(via, host) for i, (_, via, host) in enumerate(_ATTEMPTS[start:end], start)
             if i not in _CLAIMED]
    if stray:
        pytest.fail(
            f"this test tried to reach the network and was refused: {sorted(set(stray))}. "
            "The code under test may have swallowed the refusal, in which case the test "
            "passed while measuring its offline fallback -- and outside the guard its "
            "result depended on the network. Mock the entry point the code actually uses. "
            "(테스트가 바깥으로 나가려 했다 — 막혔지만 삼켜졌을 수 있다)",
            pytrace=False,
        )


def _unowned() -> list[int]:
    return [i for i in range(len(_ATTEMPTS)) if i not in _CLAIMED and i not in _OWNED]


def pytest_sessionfinish(session, exitstatus):
    if _unowned() and session.exitstatus == 0:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """의도하지 않은 시도만 적는다. 가드 검사가 일부러 낸 시도까지 매번 찍으면
    게이트 출력에 늘 뜨는 줄이 되고, 늘 뜨는 줄은 곧 아무도 안 읽는다."""
    unowned = set(_unowned())
    by_test: dict[str, list[str]] = {}
    for i, (test, via, host) in enumerate(_ATTEMPTS):
        if i not in _CLAIMED:
            mark = " (no test owns this)" if i in unowned else ""
            by_test.setdefault(test, []).append(f"{via}:{host}{mark}")
    if not by_test:
        return
    terminalreporter.section("outbound attempts refused by the network guard")
    for test, hits in by_test.items():
        terminalreporter.line(f"{test}  x{len(hits)}  {sorted(set(hits))}")
    if unowned:
        terminalreporter.line(
            "attempts marked 'no test owns this' happened at import/collection, in a "
            "module- or session-scoped fixture, or in a leftover thread -- the session is "
            "marked failed because no single test reported them.", red=True)

# ── 붙은 DB 가 테스트해도 되는 곳인가 ─────────────────────────────────────────
#
# 두 종류의 DB 가 허용된다.
#
#   로컬 도커 postgres   호스트가 근거다. 이 머신 안이라 운영 데이터가 없다.
#                        이름만 본다 — `postgres` 는 모든 창이 복제해 온 원본
#                        템플릿이라 거절, `pfp_*` 가 아니면 이 프로젝트 DB 가
#                        아니라 거절.
#   Neon 개발 브랜치     표식이 근거다. 브랜치는 운영과 호스트 모양(ep-….neon.tech)도
#                        DB 이름도 같아 연결 정보로는 구별이 안 된다. 그래서
#                        브랜치에만 site_settings 에 `db_role = "dev"` 를 써 두고
#                        (backend/scripts/mark_dev_db.py — 운영 호스트면 거부한다)
#                        그 행이 있을 때만 진행한다. 운영에는 그 행이 없다.
#
# 운영(Neon 본 브랜치)에는 실사용자 데이터가 있다 (users 12 · holdings 30 ·
# reports 46). 거기에 테스트 행을 쓰는 것이 이 가드가 막는 사고다. 표식이
# 없으면 '모름' 이고, 모름은 거절이다 — 실패하면 닫는다 (§1.3(c)).
_LOCAL_DB_HOSTS = {"localhost", "127.0.0.1", "::1", "", None}
DEV_MARKER = "dev"


def decide_db_target(host, dbname, marker) -> tuple[bool, str]:
    """붙은 DB 에 테스트 행을 써도 되는가. 순수 함수 — 연결 없이 판단한다.

    host    우리가 다이얼한 클라이언트 쪽 호스트 (`conn.info.host`). None/"" 은
            유닉스 소켓, 즉 로컬.
    dbname  `current_database()`.
    marker  `site_settings.db_role` 의 값. 행이 없으면 None.

    (ok, reason) 을 돌려준다. reason 은 거절일 때 그대로 실패 메시지가 되고,
    허용일 때는 어디에 붙었는지 한 줄 설명이다. 결정을 한 곳에 모아 둔 이유는
    가짜 입력으로 다섯 경우를 전부 재볼 수 있게 하려는 것이다
    (test_db_target_guard.py) — 실제로 붙어야만 검사되는 가드는 운영에 붙는
    바로 그 순간에만 검사된다.
    """
    h = (host or "").strip().lower()
    name = dbname or ""

    if h in _LOCAL_DB_HOSTS:
        if name == "postgres":
            return False, (
                "connected to 'postgres', the template every window was cloned from -- "
                "test rows here are inherited by every window created later. "
                "Point backend/.env DB_NAME at this worktree's own database. "
                "(원본 템플릿이다. 여기에 쓰면 격리가 무의미해진다.)"
            )
        if not name.startswith("pfp_"):
            return False, (
                f"connected to '{name}', which is not one of this project's "
                "per-window databases (pfp_*). Check backend/.env DB_NAME. "
                "(이 프로젝트의 창 전용 DB 가 아니다.)"
            )
        return True, f"local database '{name}' on {h or 'unix socket'} (로컬 창 전용 DB)"

    if marker == DEV_MARKER:
        return True, f"remote database '{name}' on {h} marked db_role=dev (개발 브랜치 표식 확인)"
    if marker is None:
        return False, (
            f"connected to a remote database (host={h}, db={name}) that carries no "
            "db_role marker -- this is what production looks like, so refusing. "
            "Tests run against a remote database only when its site_settings has "
            "db_role = \"dev\"; mark a Neon dev branch with "
            "`python -m backend.scripts.mark_dev_db` (it refuses the production host), "
            "and check that DATABASE_URL in backend/.env points at that branch. "
            "(원격 DB 에 개발 표식이 없다 — 운영일 수 있으므로 거절한다. "
            "backend/.env 의 DATABASE_URL 이 Neon 개발 브랜치인지 확인하고 "
            "mark_dev_db 로 표식을 쓰라.)"
        )
    return False, (
        f"connected to a remote database (host={h}, db={name}) marked "
        f"db_role={marker!r}, not \"dev\" -- refusing. "
        "(원격 DB 의 표식이 'dev' 가 아니다.)"
    )


@pytest.fixture(scope="module")
def live_db():
    """실제 연결 풀. 붙지 못하면 fail 이고, 끝나면 풀을 원래 상태로 되돌린다.

    **skip 이 아니라 fail 인 이유**: `user_write_lock` 은
    `if not is_available(): yield; return` 이라 DB 가 없으면 락 없이 그냥
    통과한다. 그 상태의 초록불은 "락이 동작한다" 가 아니라 "락을 재보지도
    못했다" 는 뜻인데, skip 은 CI 에서 조용히 사라져 그 구분이 안 남는다.

    **모듈 스코프이고 반드시 되돌리는 이유**: 나머지 테스트는 전부 모킹이고
    그중 일부는 `is_available()` 이 False 인 것에 기대어 동작한다. 풀을 열어둔
    채 나가면 뒤따르는 파일이 통째로 깨진다 (실제로 그랬다 — test_job_cancel
    2건). 세션 스코프로 올리면 세션 끝까지 열려 있어 같은 사고가 난다.
    """
    previous = db._pool
    if previous is None and not db.init_pool(minconn=2, maxconn=10):
        pytest.fail(
            "cannot reach the database -- this test needs a real PostgreSQL and has "
            f"no mocked equivalent (configured target: {db._dsn_label()}). "
            "Either point backend/.env DATABASE_URL at the Neon dev branch "
            "(./setup.sh writes it from the DATABASE_URL_DEV secret; the branch "
            "must be marked with `python -m backend.scripts.mark_dev_db`), or "
            "run the local docker postgres and set DB_NAME to this worktree's own "
            "pfp_* database. "
            "(DB 에 붙지 못했다 — backend/.env 의 DATABASE_URL 을 Neon 개발 "
            "브랜치로 두거나, 로컬 도커 postgres(5433)를 띄우고 DB_NAME 을 이 "
            "워크트리 전용 DB 로 맞춰라.)"
        )
    try:
        target, is_local = _assert_safe_target()
        _ensure_schema(target)
        if is_local:
            _mark_local_as_dev(target)
        yield target
    finally:
        if previous is None:
            db.close_pool()          # 우리가 연 것만 닫는다
        db._pool = previous


_schema_applied: set[str] = set()


def _ensure_schema(dbname: str) -> None:
    """이 창 DB 에 앱 스키마를 맞춘다 — **가드를 통과한 뒤에만.**

    테스트는 이미 앱 스키마를 전제하고 있다. `save_report` 를 부르는 검사는
    그 인덱스가 있다고 가정한다. 여기서 맞추는 것은 새 권한을 주는 게 아니라
    **이미 하고 있던 가정을 명시**하는 것이다. `init_schema()` 는 앱이 기동할
    때마다 스스로 돌리는 바로 그 DDL 이고 멱등이다.

    이게 없을 때 무슨 일이 나는지는 실측했다: 창 DB 가 옛 스키마면
    `save_report` 가 **전부** 실패하고(`no unique or exclusion constraint
    matching the ON CONFLICT specification`), 증상은 "내 테스트가 이상하게
    깨진다" 로 나온다. 같은 데 세 창이 걸렸고 수동 절차는 세 번 다 실패했다.

    **진짜 위험은 "테스트가 DDL 을 돈다" 가 아니라 "그 DDL 이 엉뚱한 DB 에
    간다" 이다.** `postgres` 템플릿에 걸면 이후 만들어지는 모든 창이
    물려받고, Neon 본 브랜치는 실데이터다. 그래서 `_assert_safe_target()` 를
    통과한 뒤에만 부른다 — 로컬이면 이름이 `pfp_*` 이며 `postgres` 가 아닐
    때, 원격이면 `db_role = "dev"` 표식이 있을 때만 (`decide_db_target`).

    실패하면 **조용히 건너뛰지 않는다.** 건너뛰면 "스키마가 안 맞는데
    테스트는 돈다" 가 되어 이 함수가 없던 상태로 되돌아간다.
    """
    if dbname in _schema_applied:
        return
    from backend.db import schema

    # `init_schema()` 를 부르지 않고 같은 DDL 을 직접 돌린다. 그 함수는 자기
    # 실패를 삼키고(`except ... logger.error`) 아무것도 돌려주지 않아서,
    # 불러 봐야 **적용됐는지 알 수 없다.** 여기서 조용히 넘어가면 이 함수가
    # 없던 상태와 같아진다 — 그게 막으려는 것이다.
    try:
        with db.get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(schema._DDL)
    except Exception as e:
        pytest.fail(
            f"could not apply the app schema to '{dbname}': {e} -- tests assume "
            "the same DDL the app runs at startup, and running them against an "
            "older schema fails in ways that look like broken tests "
            "(e.g. 'no unique or exclusion constraint matching the ON CONFLICT "
            "specification'). (창 DB 에 스키마를 못 맞췄다.)"
        )
    _schema_applied.add(dbname)


def _assert_safe_target() -> tuple[str, bool]:
    """붙은 DB 가 테스트해도 되는 곳인지 확인한다. 아니면 즉시 멈춘다.
    (dbname, 로컬 여부) 를 돌려준다. 판단 자체는 `decide_db_target` 에 있다.

    `postgres` 거부가 특히 중요하다. 그건 다섯 창이 복제해 온 **원본 템플릿**이라
    테스트 행이 섞이면 이후 만들어지는 모든 창이 그걸 물려받는다. 실제로 한 번
    걸렸다 — 병합 후 메인에서 게이트를 돌렸더니 `backend/.env` 가 아직
    `DB_NAME=postgres` 였고, 이 가드가 없었으면 조용히 오염됐을 것이다.

    원격이면 표식을 읽는다. 표식 조회가 **실패**하면(권한·네트워크) 그것도
    거절이다 — '없음' 과 '못 읽음' 을 같은 None 으로 만들지 않는다.
    """
    try:
        with db.get_conn() as conn:
            # 서버가 스스로 말하는 주소(inet_server_addr)를 보면 안 된다 — 도커 포트
            # 매핑을 거치면 컨테이너 내부 IP(172.17.x.x)가 나와서 로컬인데도 원격으로
            # 읽힌다. 우리가 실제로 다이얼한 클라이언트 쪽 호스트를 본다.
            host = (conn.info.host or "").lower()
            with conn.cursor() as cur:
                cur.execute("SELECT current_database()")
                dbname = cur.fetchone()[0]
            marker = None if host in _LOCAL_DB_HOSTS else db.db_role(conn)
    except Exception as e:
        pytest.fail(
            f"could not identify the connected database ({db._dsn_label()}): {e} -- "
            "refusing to run live-database tests against a target that cannot be "
            "verified. (붙은 DB 가 어디인지 확인하지 못했다 — 모르면 거절한다.)"
        )

    ok, reason = decide_db_target(host, dbname, marker)
    if not ok:
        pytest.fail(reason)
    return dbname, host in _LOCAL_DB_HOSTS


_marked_local: set[str] = set()


def _mark_local_as_dev(dbname: str) -> None:
    """로컬 창 DB 에 `db_role = "dev"` 표식을 써 둔다 — **스키마를 맞춘 뒤에만**
    (site_settings 가 그 DDL 에 있다).

    로컬은 호스트로 이미 안전이 확인된 곳이라 표식은 판단 근거가 아니다. 그래도
    써 두는 이유는 표식을 보는 다른 도구(시드 스크립트 등)가 로컬과 Neon 브랜치를
    같은 규칙으로 다루게 하려는 것이다. 멱등이고, 실패하면 숨기지 않는다.
    """
    if dbname in _marked_local:
        return
    try:
        with db.get_conn() as conn:
            db.set_db_role(conn, DEV_MARKER, updated_by="pytest conftest")
    except Exception as e:
        pytest.fail(
            f"could not write the db_role marker to local database '{dbname}': {e} "
            "(로컬 창 DB 에 개발 표식을 쓰지 못했다.)"
        )
    _marked_local.add(dbname)


@pytest.fixture
def db_uid(live_db):
    """테스트마다 새 사용자. 남의 행을 건드리지 않고, 끝나면 자기 행만 지운다.

    holdings·trade_log·reports 가 users(id) 를 FK 로 물고 있어 사용자 행이 먼저
    있어야 한다. 지울 때는 ON DELETE CASCADE 가 딸린 행까지 걷어가므로 사용자
    한 줄만 지우면 된다.
    """
    uid = f"pytest-{uuid.uuid4().hex[:12]}"
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users(id, name, email) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",
                (uid, "pytest", f"{uid}@example.invalid"),
            )
    yield uid
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE id=%s", (uid,))


@pytest.fixture
def ai_view_tag(live_db):
    """AI 뷰 공용 캐시(`common_cache` 의 `ai_view::` 행)를 쓰는 테스트의 티커 접두사.

    끝나면 **이 접두사의 행만** 지운다 — 시장·기간과 무관하게. 같은 창 DB 에 앱이
    쓴 뷰나 다른 테스트의 행은 건드리지 않는다. 캐시 자체를 재는 검사와 그 캐시를
    쓰는 최적화 흐름 검사가 같이 쓴다.
    """
    prefix = "ZZT" + uuid.uuid4().hex[:8].upper()
    yield prefix
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM common_cache WHERE left(cache_type, 9) = 'ai_view::' "
                "AND split_part(cache_type, '::', 5) LIKE %s", (prefix + "%",))
