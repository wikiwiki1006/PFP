"""
보유 주식이 없으면 전날 브리핑 시작이 400 이 아니라 200 + is_empty (§2.3,
운영자 결정 2026-11-23). 잡을 만들지 않으므로 모델 호출도 없다.
"""
import pytest

import backend.routers.reports as rep


@pytest.mark.parametrize("holdings", [{}, {"CASH": {"q": 1000.0, "avg": 1.0}}])
def test_no_stocks_is_an_empty_answer_not_an_error(monkeypatch, holdings):
    monkeypatch.setattr(rep, "get_holdings", lambda uid, market="US": holdings)
    started = []
    monkeypatch.setattr(rep, "_job_set", lambda *a, **kw: started.append(a))
    out = rep.daily_brief_start({"uid": "u1"}, market="US")
    assert out["is_empty"] is True and out["job_id"] is None
    assert "보유 종목" in out["detail"]
    assert started == [], "a job was created for a portfolio with nothing to brief"
