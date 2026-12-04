"""AI 피드백의 지표는 포트폴리오 화면의 지표와 **같은 값**이다 (2026-12-04).

`POST /api/macro/analyst-feedback/auto` 는 지표를 따로 쟀다 — 5일치 **수정 종가** 프레임(배당 반영)과
1개월 희소 프레임으로 `calculate_metrics(holdings, close_df, raw_df, trade_log=…)` 를 불렀다. 그 경로에는
체결가 장부(§2.9 — 가격 단위는 체결가)도, 기간 벤치마크도, 장부 프레임(`curve_frame`)도 없어서 1W·1M·
베타·변동성·알파가 대개 None 이었고, 값이 나와도 화면(`/api/portfolio/metrics`)과 달랐다. 화면이
값을 보내지 않으면(첫 로드 전 등) 그 값이 프롬프트에 실렸고, `metrics_snapshot` 으로 저장됐다.

이제 `routers/portfolio.portfolio_metrics` — 화면의 `/metrics` 본문, 같은 사용자별 장부 캐시 — 를
그대로 쓴다. 여기서는 모델 호출을 가로채고(Anthropic 을 부르지 않는다) 프롬프트에 실린 베타·
1일 변동·변동성 지수와 저장되는 `metrics_snapshot` 이 화면의 `/metrics` 와 같은지 본다.
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import macro
from backend.routers import portfolio as prt
from backend.services import ai_analysis, market_calendar, market_data
from backend.services.auth import ai_feature_user

UID = "feedback-screen-uid"
ET = ZoneInfo("America/New_York")
KST = ZoneInfo("Asia/Seoul")
# 토요일 — 두 시장 모두 닫혀 있다 (실시간가 없음). 프레임은 금요일 11-20 까지.
_NOW = datetime(2026, 11, 21, 10, 0, tzinfo=ET)
_IDX = pd.bdate_range(end="2026-11-20", periods=70)
_STOCK = {"US": "AAPL", "KR": "005930.KS"}
_BASE = {"AAPL": 100.0, "005930.KS": 70000.0}


def _series(t: str) -> list[float]:
    """결정적인 흔들림 — 종목과 지수가 함께 움직여 베타·변동성이 값으로 나온다."""
    base = _BASE.get(t, 1000.0)
    amp = 0.012 if t in _BASE else 0.008
    out, px = [], base
    for i in range(len(_IDX)):
        px *= 1 + amp * math.sin(i * 0.9) + 0.0005
        out.append(round(px, 4))
    return out


_PERIOD_ROWS = {"5d": 5, "1mo": 21}


def _close_df(tickers, period="2y", ttl=3600, include_market=True, fill=True):
    """요청한 열을 같은 값으로. `period` 를 지킨다 — 예전 피드백 경로의 '5d' 창이 그대로 재현된다."""
    cols = list(dict.fromkeys(list(tickers) + (["^GSPC", "^KS11", "^VIX"] if include_market else [])))
    df = pd.DataFrame({t: ([20.0] * (len(_IDX) - 1) + [17.7]) if t == "^VIX" else _series(t)
                       for t in cols}, index=_IDX)
    n = _PERIOD_ROWS.get(period)
    return df.iloc[-n:] if n else df


@pytest.fixture
def world(monkeypatch):
    prompts: list[str] = []
    saved: list[dict] = []

    def ledger(market):
        t = _STOCK[market]
        return ({t: {"q": 10, "avg": _BASE[t], "sector": "Technology"}},
                [{"id": 1, "date": _IDX[0].strftime("%Y-%m-%d"), "ticker": t, "type": "ADD",
                  "q": 10, "price": _BASE[t], "memo": None, "origin": "user"}])

    def fake_model(prompt, *a, **kw):
        prompts.append(prompt)
        return "가로챈 모델 응답"

    def save_analysis(kind, key, result, ttl_hours=24, user_id=None):
        json.dumps(result)                       # 실제 저장(json.dumps)이 되는 모양인가
        saved.append(result)

    start = _IDX[0].date() - timedelta(days=30)
    weekdays = frozenset(start + timedelta(days=i) for i in range(160)
                         if (start + timedelta(days=i)).weekday() < 5)

    # 피드백 라우트 자신의 입력 (섹터 비중용 보유)
    monkeypatch.setattr(macro, "_load_holdings", lambda uid, market="US": dict(ledger(market)[0]))
    monkeypatch.setattr(macro, "_load_trade_log", lambda uid, market="US": list(ledger(market)[1]))
    # 예전 경로가 썼던 프레임도 같은 가짜로 (고치기 전 코드로 이 검사를 돌리면 차이가 드러난다)
    monkeypatch.setattr(macro, "get_close_df", _close_df, raising=False)
    monkeypatch.setattr(macro, "get_sector_changes",
                        lambda market: {etf: 1.2 for _, etf in market_data.sector_etfs_for(market)})
    # 포트폴리오 화면 경로의 바깥
    monkeypatch.setattr(prt, "get_ledger", lambda uid, market="US": ledger(market))
    monkeypatch.setattr(prt, "get_close_df", _close_df)
    monkeypatch.setattr(prt, "unadjusted_closes",
                        lambda tickers: {t: pd.Series(_series(t), index=_IDX) for t in tickers})
    monkeypatch.setattr(prt, "_inject_live", lambda df, market=None, extended_out=None: df)
    monkeypatch.setattr(prt, "_get_live_prices", lambda tickers: {})
    monkeypatch.setattr(prt, "_ensure_prev_close", lambda df, tickers: df)
    monkeypatch.setattr("backend.services.markets.name_map_for",
                        lambda tickers, market=None: {t: t for t in tickers})
    monkeypatch.setattr(market_data, "volatility_index",
                        lambda market: {"value": 43.02, "prev_close": 44.4, "change_pct": -3.11,
                                        "as_of": "2026-11-20", "label": "VKOSPI", "source": "investing"})
    # 모델·분석 캐시·시계
    monkeypatch.setattr(ai_analysis, "ANTHROPIC_API_KEY", "test-key-never-sent")
    monkeypatch.setattr(ai_analysis, "call_claude", fake_model)
    monkeypatch.setattr("backend.db.reports_repo.get_analysis", lambda *a, **k: None)
    monkeypatch.setattr("backend.db.reports_repo.save_analysis", save_analysis)
    monkeypatch.setattr(market_calendar, "now_et", lambda: _NOW)
    monkeypatch.setattr(market_calendar, "now_kst", lambda: _NOW.astimezone(KST))
    monkeypatch.setattr(market_calendar, "_krx_trading_days", lambda: weekdays)

    app = FastAPI()
    app.include_router(macro.router)
    app.dependency_overrides[ai_feature_user] = lambda: {"uid": UID}
    client = TestClient(app, raise_server_exceptions=False)
    return client, prompts, saved


def _line(prompt: str, head: str) -> str:
    return next(l for l in prompt.splitlines() if l.startswith(head))


@pytest.mark.parametrize("market, vol", [("US", "VIX"), ("KR", "VKOSPI")])
def test_prompt_inputs_are_the_screens_metrics(world, market, vol):
    client, prompts, saved = world
    r = client.post(f"/api/macro/analyst-feedback/auto?market={market}", json={})
    assert r.status_code == 200, r.text[:300]
    assert len(prompts) == 1

    screen = prt.get_metrics({"uid": UID}, market)      # 화면의 /metrics
    # 장부 지표가 값으로 나온다 — 예전 경로에서는 대개 None 이었다.
    for k in ("perf_1w", "perf_1m", "portfolio_beta", "volatility_pct", "today_change_pct"):
        assert screen.get(k) is not None, f"test setup: screen {k} is None"

    p = prompts[0]
    assert _line(p, "- 포트폴리오 베타:") == f"- 포트폴리오 베타: {screen['portfolio_beta']:.2f}"
    assert _line(p, "- 오늘 포트폴리오 변동률:") == (
        f"- 오늘 포트폴리오 변동률: {screen['today_change_pct']:+.2f}%")
    assert _line(p, f"- {vol} 지수:").startswith(f"- {vol} 지수: {screen['vix']:.1f} ")

    snap = r.json()["metrics_snapshot"]
    assert snap == json.loads(json.dumps(screen)), (
        "metrics_snapshot differs from the portfolio screen's /metrics: "
        + str({k: (snap.get(k), screen.get(k)) for k in screen if snap.get(k) != screen.get(k)}))
    assert saved and saved[0]["metrics_snapshot"] == snap


def test_screen_values_sent_by_the_client_still_win(world):
    """화면이 보낸 값이 있으면 그것이 먼저다 (같은 /metrics 에서 온 값 — 예전과 같은 계약)."""
    client, prompts, _ = world
    r = client.post("/api/macro/analyst-feedback/auto?market=US",
                    json={"portfolio_beta": 0.55, "today_chg_pct": -1.38})
    assert r.status_code == 200
    assert "- 포트폴리오 베타: 0.55" in prompts[0]
    assert "- 오늘 포트폴리오 변동률: -1.38%" in prompts[0]


def test_no_price_data_still_answers_without_metrics(world, monkeypatch, caplog):
    """화면이 '가격 데이터 없음'(400) 인 상태 — 피드백은 지표 없이(산출 불가) 만들고 그 사실을 남긴다."""
    client, prompts, _ = world
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: pd.DataFrame())
    with caplog.at_level("WARNING"):
        r = client.post("/api/macro/analyst-feedback/auto?market=US", json={})
    assert r.status_code == 200, r.text[:300]
    assert "- 포트폴리오 베타: 산출 불가" in prompts[0]
    assert "- 오늘 포트폴리오 변동률: 산출 불가" in prompts[0]
    assert r.json()["metrics_snapshot"] == {}
    assert any("포트폴리오 지표를 못 구했다" in rec.getMessage() for rec in caplog.records)
