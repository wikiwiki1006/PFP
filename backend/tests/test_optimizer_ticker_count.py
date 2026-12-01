"""
최적화는 서로 다른 종목 2개 이상에서만 돈다 — ISSUES Q-25.

예전에는 종목 1개로도 잡이 떴다. 뉴스(Perplexity)까지 받고, 비로그인의 시간당 3회 중
1회를 쓴 뒤, 6초 후 "충분한 데이터를 가진 종목이 2개 미만입니다 (유효: ['AAPL'])" —
파이썬 리스트가 화면에 그대로 나갔다.

재는 것:
  · 1개·같은 종목 두 번은 **400** 이고, 비로그인 한도를 **쓰지 않으며**, 잡이 안 생긴다.
  · 시세가 모자라 나중에 실패하면 문장이 종목을 사람이 읽는 말로 적는다 (리스트 표기 없음),
    라우터가 그 문장을 사용자 문장으로 알아보고 400 으로 싣는다.

잡 실행(스레드)·저장소·레이트리밋은 `test_anon_rate_limit.py` 와 같은 방식으로 막는다.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.db import rate_limit_repo
from backend.routers import optimizer as opt
from backend.services import portfolio_optimizer as po
from backend.services.auth import optional_user
from backend.services.markets import market_param

# 무위험이자율(미 국채 3년 · 국고채 3년)은 바깥 출처다 — 이 파일의 테스트에서는 닫는다
# (출처를 못 받으면 대체값 + `risk_free.source="fallback"`, portfolio_optimizer._risk_free_for).
_REAL_US_TREASURY_3Y = po._us_treasury_3y


@pytest.fixture(autouse=True)
def _offline_risk_free(monkeypatch):
    monkeypatch.setattr(po, "_us_treasury_3y", lambda: None)
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro", lambda *a, **kw: {})


_PATH = "/api/optimizer/ai-optimize-job"


class _NoThread:
    def __init__(self, *a, **kw):
        pass

    def start(self):
        pass


@pytest.fixture
def app_client(monkeypatch):
    monkeypatch.setattr(opt._store, "_jobs", {}, raising=False)
    monkeypatch.setattr(opt._store, "_events", {}, raising=False)
    monkeypatch.setattr("backend.services.job_store._db", lambda: None)
    monkeypatch.setattr(opt.threading, "Thread", _NoThread)
    monkeypatch.setattr(opt, "ai_enabled_for", lambda user: True)
    limiter_calls: list = []
    monkeypatch.setattr(rate_limit_repo, "check_and_record",
                        lambda *a: (limiter_calls.append(a), (True, 0))[1])

    app = FastAPI()
    app.include_router(opt.router)
    app.dependency_overrides[market_param] = lambda: "US"
    app.dependency_overrides[optional_user] = lambda: None
    c = TestClient(app, raise_server_exceptions=False)
    c.limiter_calls = limiter_calls
    c.app_ = app
    return c


def _jobs() -> int:
    return len(opt._store._jobs) + len(opt._store._events)


@pytest.mark.parametrize("tickers", [["AAPL"], ["AAPL", "aapl"], ["AAPL", " AAPL "], ["AAPL", ""]])
def test_one_distinct_ticker_is_refused_before_the_limit_and_the_job(app_client, tickers):
    r = app_client.post(_PATH, json={"tickers": tickers})
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "2개 이상" in detail and "[" not in detail and "'" not in detail, detail
    assert app_client.limiter_calls == [], "a request that ends in 400 consumed an anonymous slot"
    assert _jobs() == 0


def test_signed_in_users_get_the_same_400(app_client):
    app_client.app_.dependency_overrides[optional_user] = lambda: {"uid": "u1"}
    r = app_client.post(_PATH, json={"tickers": ["MSFT"]})
    assert r.status_code == 400
    assert _jobs() == 0


def test_two_distinct_tickers_start_a_job(app_client):
    r = app_client.post(_PATH, json={"tickers": ["AAPL", "MSFT", "aapl"]})
    assert r.status_code == 200, r.text
    assert len(app_client.limiter_calls) == 1
    assert _jobs() > 0


def test_resolve_tickers_keeps_order_and_drops_duplicates():
    assert opt._resolve_tickers([" msft", "AAPL", "MSFT", "nvda"]) == ["MSFT", "AAPL", "NVDA"]


# ── 나중에 시세가 모자라 실패할 때의 문장 ─────────────────────────────────────

def _short_history_pipeline(monkeypatch, frame):
    monkeypatch.setattr("backend.db.ai_view_cache.get_ai_views", lambda m, h, t: {})
    monkeypatch.setattr("backend.db.ai_view_cache.save_ai_views", lambda m, h, v: None)
    monkeypatch.setattr(po, "_fetch_prices", lambda t, period="1y": frame[[x for x in t if x in frame]])
    monkeypatch.setattr(po, "_fetch_benchmark", lambda t, p: None)
    monkeypatch.setattr("backend.services.korea_macro.get_korea_macro",
                        lambda *a, **kw: {"y3": 3.0, "as_of": {"y3": "2026-12-01"}})
    monkeypatch.setattr(po, "_gather_fundamentals", lambda t: {x: {} for x in t})
    monkeypatch.setattr("backend.services.perplexity.search", lambda prompt, **kw: "")


def _frame(cols_rows: dict[str, int], n: int = 200) -> pd.DataFrame:
    idx = pd.bdate_range("2026-01-05", periods=n)
    rng = np.random.default_rng(0)
    data = {}
    for t, rows in cols_rows.items():
        s = pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, n))), index=idx)
        s.iloc[: n - rows] = np.nan            # 최근 `rows` 거래일만 있다 (신규 상장)
        data[t] = s
    return pd.DataFrame(data)


def test_insufficient_history_is_named_in_prose_and_reaches_the_user(monkeypatch):
    _short_history_pipeline(monkeypatch, _frame({"AAPL": 200, "NEWCO": 20}))
    with pytest.raises(ValueError) as ei:
        po.run_ai_optimization(["AAPL", "NEWCO"], holding_period_years=1.0, market="US")
    msg = str(ei.value)
    assert "[" not in msg and "'" not in msg, msg
    assert "NEWCO" in msg and "AAPL" in msg, msg
    assert "시세가 부족한 종목: NEWCO." in msg and "사용할 수 있는 종목: AAPL." in msg, msg

    status, sentence = opt._optimize_failure(ei.value, "test")
    assert (status, sentence) == (400, msg), "the router no longer recognises the user sentence"


def test_korean_tickers_are_named_by_company_name(monkeypatch):
    _short_history_pipeline(monkeypatch, _frame({"005930.KS": 200, "999990.KQ": 10}))
    monkeypatch.setattr("backend.services.markets.name_map_for",
                        lambda tickers, market=None: {"005930.KS": "삼성전자", "999990.KQ": "새상장"})
    with pytest.raises(ValueError) as ei:
        po.run_ai_optimization(["005930.KS", "999990.KQ"], holding_period_years=1.0, market="KR")
    msg = str(ei.value)
    assert "시세가 부족한 종목: 새상장." in msg and "사용할 수 있는 종목: 삼성전자." in msg, msg
    assert "005930" not in msg, msg
    assert opt._optimize_failure(ei.value, "test")[0] == 400


def test_no_usable_ticker_says_so():
    msg = po._insufficient_data_sentence([], ["AAA", "BBB"], "US")
    assert "사용할 수 있는 종목이 없습니다." in msg and "AAA, BBB" in msg
