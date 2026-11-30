"""
API 키가 예외·로그에 새지 않는다 (2026-11-30 검토, 보안).

FMP 키는 요청 URL 의 쿼리(`apikey=`)로 간다. requests 의 연결 예외 문구에는 그 URL 이 통째로
들어 있는데 ("Max retries exceeded with url: /stable/quote?symbol=AAPL&apikey=…"), 예전
`fmp.get` 은 그 문구를 FMPError 에 그대로 넣었고 호출부 십여 곳이 `logger.warning(f"…{e}")` 로
찍었다. ECOS 키는 URL **경로**에 들어가 `korea_macro._ecos_series` 의 경고에 그대로 찍혔다.

가짜 키(TESTKEY123 등)만 쓴다. 네트워크 없이 잰다.
"""
from __future__ import annotations

import logging
import traceback
from unittest import mock

import pytest

from backend.services import fmp

FAKE = "TESTKEY123"


class _ConnErr(Exception):
    """requests.ConnectionError 와 같은 모양의 문구."""


def _boom_session(url_fmt: str):
    def get(url, params=None, timeout=None):
        q = "&".join(f"{k}={v}" for k, v in (params or {}).items())
        raise _ConnErr(url_fmt.format(path=url.replace(fmp.BASE_URL, "/stable/"), q=q))
    return mock.Mock(get=get)


@pytest.fixture
def fake_key(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", FAKE)
    monkeypatch.setattr(fmp._limiter, "acquire", lambda: None)
    return FAKE


def _all_log_text(caplog) -> str:
    parts = []
    for r in caplog.records:
        parts.append(r.getMessage())
        if r.exc_info:
            parts.append("".join(traceback.format_exception(*r.exc_info)))
    return "\n".join(parts)


def test_connection_error_url_with_the_key_is_not_in_fmp_error(fake_key, monkeypatch, caplog):
    monkeypatch.setattr(fmp, "_session", lambda: _boom_session(
        "HTTPSConnectionPool(host='financialmodelingprep.com', port=443): Max retries exceeded "
        "with url: {path}?{q} (Caused by NameResolutionError)"))
    with pytest.raises(fmp.FMPError) as ei:
        fmp.get("quote", symbol="AAPL")
    e = ei.value
    assert FAKE not in str(e) and FAKE not in repr(e)
    assert "apikey" not in str(e)
    assert "quote" in str(e) and "_ConnErr" in str(e)          # 무엇이 실패했는지는 남는다
    # 원래 예외(키가 든 URL)는 사슬에도 없다 — 트레이스백으로도 나가지 않는다
    assert e.__cause__ is None and e.__context__ is None
    tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
    assert FAKE not in tb

    # 호출부가 하는 그대로 찍어도 (경고 · logger.exception) 키가 없다
    log = logging.getLogger("backend.test_key_leak")
    with caplog.at_level(logging.DEBUG):
        try:
            fmp.get("quote", symbol="AAPL")
        except fmp.FMPError as err:
            log.warning(f"[ticker-exists] AAPL FMP 확인 실패: {err}")
            log.exception("FMP 실패")
    text = _all_log_text(caplog)
    assert "FMP 확인 실패" in text
    assert FAKE not in text


@pytest.mark.parametrize("msg", [
    "https://financialmodelingprep.com/stable/quote?symbol=AAPL&apikey={k}",
    "url: /stable/quote?apikey={k}&symbol=AAPL",
    "Invalid API KEY {k}. Please retry",                     # 본문이 키를 되돌려 주는 경우
    "token={k} key={k}",
])
def test_every_fmp_error_message_is_redacted(fake_key, msg):
    e = fmp.FMPError(msg.format(k=FAKE))
    assert FAKE not in str(e)
    assert FAKE not in str(fmp.FMPPlanError(msg.format(k=FAKE)))


def test_http_error_bodies_are_redacted(fake_key, monkeypatch):
    resp = mock.Mock(status_code=500, text=f"error for apikey={FAKE}")
    monkeypatch.setattr(fmp, "_session", lambda: mock.Mock(get=lambda *a, **k: resp))
    with pytest.raises(fmp.FMPError) as ei:
        fmp.get("profile", symbol="AAPL")
    assert FAKE not in str(ei.value) and "HTTP 500" in str(ei.value)


def test_ecos_key_in_the_url_path_is_not_logged(monkeypatch, caplog):
    from backend.services import korea_macro as km
    key = "ECOSFAKEKEY77"
    monkeypatch.setattr(km, "ECOS_KEY", key)

    def boom(url, timeout=None):
        raise _ConnErr(f"Max retries exceeded with url: {url.replace('https://ecos.bok.or.kr', '')}")
    monkeypatch.setattr(km.requests, "get", boom)
    with caplog.at_level(logging.WARNING, logger=km.logger.name):
        assert km._ecos_series("722Y001", "M", "0101000") == []
    text = _all_log_text(caplog)
    assert "ECOS 조회 실패" in text and "_ConnErr" in text
    assert key not in text
