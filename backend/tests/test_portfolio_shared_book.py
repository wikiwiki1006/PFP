"""
포트폴리오 첫 화면 성능 (2026-12-04) — 값은 그대로, 같은 일을 한 번만.

  · 장부 공유 (`routers/portfolio._shared_book`) — /metrics·/equity-curve·/period-returns·/holdings-detail 이
    같은 원장이면 장부를 한 번만 만든다. (사용자, 시장) 마다 하나, **입력 지문**(원장 내용 + 장부에 들어가는
    가격 프레임)이 같으면 다시 쓴다 (2026-12-08 — 예전 키의 '분' 은 60초 폴링마다 다시 만들게 했다).
    원장이 바뀌면(다른 인스턴스의 쓰기도) · 실시간가가 바뀌면 새로 만들고, 사용자·시장이 다르면 섞이지
    않는다 (§2.1·§2.2). 수명 상한(입력 일부 실패면 60초)·크기 상한. 동시에 물어도 한 번만 만든다.
    원장 쓰기(`_ledger_write`)는 그 사용자의 장부를 비운다.
  · 장부 프레임과 분할 이력을 나란히 — 환산 전 원장으로 만든 프레임이 환산 뒤 원장의 프레임과 같아야 한다.
  · 이름 일괄 조회 (`markets.name_map_for`) — 미국 종목 이름을 한 문장으로. 규칙은 `display_name` 과 같다.
  · 수집기의 장부 미리 받기 (`services/ledger_prewarm`) — 종목 수·시간 한도, 실패는 경고만.
  · 응답 압축 (main.py GZipMiddleware) — /api/** 의 no-store 는 그대로.

DB·네트워크 없이 잰다.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date
from unittest import mock

import pandas as pd
import pytest

from backend.services import portfolio_calculator as pc

_DAYS = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
_FRAME = pd.DataFrame({"AAPL": [100.0, 110.0, 105.0, 120.0],
                       "^GSPC": [1000.0, 1010.0, 1000.0, 1020.0],
                       "^IXIC": [500.0, 505.0, 500.0, 510.0]},
                      index=pd.DatetimeIndex(_DAYS))


def _t(i, d, ticker, typ, q, price):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": "user"}


@pytest.fixture
def api(monkeypatch):
    """라우터를 실물로 — 저장소·가격 프레임·실시간·이름만 바꾸고, 프레임을 몇 번 만드는지 센다."""
    from backend.routers import portfolio as prt
    from backend.services import market_data

    monkeypatch.setattr(pc, "_trim_to_session", lambda df, market="US": df)
    state = {"ledger": {("u1", "US"): ({"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"}},
                                       [_t(1, "2026-11-02", "AAPL", "ADD", 10, 100.0)])},
             "frames": 0, "ledger_reads": 0, "builds": 0}

    def get_ledger(uid, market="US"):
        state["ledger_reads"] += 1
        h, log = state["ledger"].get((uid, market), ({}, []))
        return {k: dict(v) for k, v in h.items()}, [dict(r) for r in log]

    def get_close_df(tickers, **kw):
        if kw.get("fill", True):      # 장부 프레임만 센다 (/metrics 의 1DAY 희소 프레임은 fill=False)
            state["frames"] += 1
        return _FRAME.copy()

    monkeypatch.setattr(prt, "get_ledger", get_ledger)
    monkeypatch.setattr(prt, "get_close_df", get_close_df)
    monkeypatch.setattr(prt, "unadjusted_closes",
                        lambda tickers: {t: _FRAME[t].copy() for t in tickers if t in _FRAME.columns})
    monkeypatch.setattr(prt, "_inject_live", lambda df, market=None, extended_out=None: df)
    monkeypatch.setattr(prt, "_get_live_prices", lambda tickers: {})
    monkeypatch.setattr(prt, "_ensure_prev_close", lambda df, tickers: df)
    monkeypatch.setattr(prt, "_market_today", lambda market: date(2026, 11, 5))
    monkeypatch.setattr("backend.services.markets.name_map_for",
                        lambda tickers, market=None: {t: f"{t} Inc." for t in tickers})
    monkeypatch.setattr(market_data, "volatility_index", lambda market: {"value": None})
    real_build = prt._build_shared_book

    def counted_build(*a, **k):
        # 장부를 몇 번 만드는지 — 가격 프레임(지문)은 요청마다 다시 읽는다 (운영에서는 메모리 캐시라 싸다).
        state["builds"] += 1
        return real_build(*a, **k)
    monkeypatch.setattr(prt, "_build_shared_book", counted_build)
    return prt, state


def _three(prt, uid="u1", market="US"):
    auth = {"uid": uid}
    return (prt.get_metrics(auth, market), prt.get_equity_curve(auth, market),
            prt.get_period_returns("1m", auth, market))


def test_three_endpoints_share_one_frame_and_book(api):
    prt, state = api
    m, curve, per = _three(prt)
    # 장부는 한 번 (예전: 엔드포인트마다 한 번 = 3번). 원장은 엔드포인트마다 읽는다 — 그게 키다.
    assert state["builds"] == 1
    assert state["ledger_reads"] == 3
    assert curve["points"][-1]["return_pct"] == pytest.approx(20.0)
    assert m["total_return_pct"] is not None and per["periods"]


def test_shared_values_equal_a_fresh_build(api):
    """캐시에서 나온 응답 = 캐시 없이 새로 만든 응답 (같은 입력이면 같은 값)."""
    prt, state = api
    first = _three(prt)
    prt._book_clear()
    again = _three(prt)
    assert first == again
    assert state["builds"] == 2


def test_a_ledger_change_rebuilds_even_without_forget(api):
    """다른 인스턴스가 거래를 고쳐도(이 프로세스의 `_book_forget` 없이) 원장 내용이 키라 새 장부다."""
    prt, state = api
    before = prt.get_equity_curve({"uid": "u1"}, "US")
    h, log = state["ledger"][("u1", "US")]
    state["ledger"][("u1", "US")] = (h, log + [_t(2, "2026-11-04", "AAPL", "SOLD", 5, 105.0)])
    after = prt.get_equity_curve({"uid": "u1"}, "US")
    assert state["builds"] == 2
    assert len(after["trades"]) == len(before["trades"]) + 1


def test_a_trade_edit_with_same_count_rebuilds(api):
    """거래 수·id 가 그대로인 ✎ 수정(수량만 바뀜)도 바로 반영된다 — 지문은 거래 내용 전부다."""
    prt, state = api
    before = prt.get_metrics({"uid": "u1"}, "US")
    h, log = state["ledger"][("u1", "US")]
    edited = [dict(log[0], q=20)]
    state["ledger"][("u1", "US")] = ({"AAPL": {**h["AAPL"], "q": 20}}, edited)
    after = prt.get_metrics({"uid": "u1"}, "US")
    assert state["builds"] == 2
    assert after["holdings_value"] == pytest.approx(2 * before["holdings_value"])


def test_users_and_markets_do_not_share(api):
    prt, state = api
    state["ledger"][("u2", "US")] = state["ledger"][("u1", "US")]      # 같은 원장 내용, 다른 사용자
    state["ledger"][("u1", "KR")] = state["ledger"][("u1", "US")]      # 같은 원장 내용, 다른 시장
    prt.get_equity_curve({"uid": "u1"}, "US")
    prt.get_equity_curve({"uid": "u2"}, "US")
    assert state["builds"] == 2
    prt.get_equity_curve({"uid": "u1"}, "KR")
    assert state["builds"] == 3
    assert set(prt._book_cache) == {("u1", "US"), ("u2", "US"), ("u1", "KR")}
    assert prt._book_cache[("u1", "US")].sb is not prt._book_cache[("u2", "US")].sb
    assert prt._book_cache[("u1", "US")].sb is not prt._book_cache[("u1", "KR")].sb
    out = prt.get_equity_curve({"uid": "u3"}, "KR")                    # 빈 원장
    assert out["is_empty"] is True


def test_ledger_write_forgets_that_users_book(api):
    prt, state = api
    state["ledger"][("u2", "US")] = state["ledger"][("u1", "US")]
    prt.get_equity_curve({"uid": "u1"}, "US")
    prt.get_equity_curve({"uid": "u2"}, "US")
    prt._book_forget("u1", "US")
    assert set(prt._book_cache) == {("u2", "US")}


def test_ledger_write_path_calls_forget():
    """`_ledger_write` 가 끝에서 그 사용자·시장의 장부를 비운다 (소스 계약)."""
    import inspect
    from backend.routers import portfolio as prt
    src = inspect.getsource(prt._ledger_write)
    assert "_book_forget(uid, market)" in src


def test_same_inputs_reuse_the_book_across_minutes(api, monkeypatch):
    """원장·가격이 그대로면 분이 바뀌어도(60초 폴링) 다시 만들지 않는다 — 수명 상한까지만."""
    prt, state = api
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    first = prt.get_metrics({"uid": "u1"}, "US")
    for step in (30, 60, 60, 300):               # 30초 · 90초 · 150초 · 450초
        clock["t"] += step
        assert prt.get_metrics({"uid": "u1"}, "US") == first
    assert state["builds"] == 1
    clock["t"] += prt._BOOK_MAX_AGE              # 상한을 넘기면 지문이 같아도 새로 만든다
    prt.get_metrics({"uid": "u1"}, "US")
    assert state["builds"] == 2


def test_a_live_price_change_rebuilds(api, monkeypatch):
    """장부에 들어가는 실시간가가 바뀌면 새 장부 — 바뀐 값이 응답에 들어간다. 그대로면 다시 쓴다."""
    prt, state = api
    live = {"AAPL": 120.0}

    def inject(df, market=None, extended_out=None):
        df = df.copy()
        df.loc[df.index[-1], "AAPL"] = live["AAPL"]
        return df
    monkeypatch.setattr(prt, "_inject_live", inject)
    c1 = prt.get_equity_curve({"uid": "u1"}, "US")
    c2 = prt.get_equity_curve({"uid": "u1"}, "US")
    assert state["builds"] == 1 and c1 == c2
    live["AAPL"] = 130.0
    c3 = prt.get_equity_curve({"uid": "u1"}, "US")
    assert state["builds"] == 2
    assert c3["points"][-1]["return_pct"] == pytest.approx(30.0)
    assert c1["points"][-1]["return_pct"] == pytest.approx(20.0)


def test_extended_hours_cell_is_part_of_the_price_fingerprint(api, monkeypatch):
    """값이 같아도 시간외 체결 칸 표시가 바뀌면 새 장부 (곡선 마지막 점의 '시간외 가격' 판정, O-3)."""
    prt, state = api
    ext = {}

    def inject(df, market=None, extended_out=None):
        if extended_out is not None:
            extended_out.update(ext)
        return df
    monkeypatch.setattr(prt, "_inject_live", inject)
    prt.get_equity_curve({"uid": "u1"}, "US")
    ext["AAPL"] = "2026-11-05"
    prt.get_equity_curve({"uid": "u1"}, "US")
    assert state["builds"] == 2
    assert prt._book_cache[("u1", "US")].sb.extended == {"AAPL": "2026-11-05"}


def test_session_cutoff_change_rebuilds(api, monkeypatch):
    """같은 프레임이라도 세션 자르기(시계 — 장이 열리면 오늘 행)가 달라지면 새 장부."""
    prt, state = api
    cut = {"rows": 3}
    monkeypatch.setattr(pc, "_trim_to_session", lambda df, market="US": df.iloc[:cut["rows"]])
    a = prt.get_equity_curve({"uid": "u1"}, "US")
    cut["rows"] = 4
    b = prt.get_equity_curve({"uid": "u1"}, "US")
    assert state["builds"] == 2
    assert len(b["points"]) == len(a["points"]) + 1


def test_degraded_book_lives_only_60s(api, monkeypatch):
    """체결가 이력을 못 받아 수정 종가로 잰 장부는 예전처럼 60초만 — 출처가 살아나면 곧 따라간다."""
    prt, state = api
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    monkeypatch.setattr(prt, "unadjusted_closes", lambda tickers: {t: None for t in tickers})
    m = prt.get_metrics({"uid": "u1"}, "US")
    assert m["price_basis"] == "adjusted"
    clock["t"] += 30
    prt.get_metrics({"uid": "u1"}, "US")
    assert state["builds"] == 1
    clock["t"] += prt._BOOK_DEGRADED_MAX_AGE
    monkeypatch.setattr(prt, "unadjusted_closes",
                        lambda tickers: {t: _FRAME[t].copy() for t in tickers if t in _FRAME.columns})
    assert prt.get_metrics({"uid": "u1"}, "US")["price_basis"] == "traded"
    assert state["builds"] == 2


def test_cache_size_is_capped_lru(api, monkeypatch):
    prt, state = api
    monkeypatch.setattr(prt, "_BOOK_MAX_ENTRIES", 3)
    for u in ("a", "b", "c"):
        state["ledger"][(u, "US")] = state["ledger"][("u1", "US")]
        prt.get_equity_curve({"uid": u}, "US")
    prt.get_equity_curve({"uid": "a"}, "US")            # a 를 최근으로
    state["ledger"][("d", "US")] = state["ledger"][("u1", "US")]
    prt.get_equity_curve({"uid": "d"}, "US")
    assert set(prt._book_cache) == {("a", "US"), ("c", "US"), ("d", "US")}   # 가장 오래 안 쓴 b 가 빠졌다


def test_expired_entries_are_swept_on_insert(api, monkeypatch):
    prt, state = api
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    state["ledger"][("u2", "US")] = state["ledger"][("u1", "US")]
    prt.get_equity_curve({"uid": "u1"}, "US")
    clock["t"] += prt._BOOK_MAX_AGE + 1
    prt.get_equity_curve({"uid": "u2"}, "US")
    assert set(prt._book_cache) == {("u2", "US")}


def test_holdings_detail_uses_the_same_book(api, monkeypatch):
    """/holdings-detail 도 같은 장부(분할 환산 · 채움 프레임)를 쓴다 — 60초 폴링마다 따로 만들지 않는다."""
    prt, state = api
    monkeypatch.setattr(prt, "_attach_ex_dividend", lambda rows: None)
    prt.get_metrics({"uid": "u1"}, "US")
    rows = prt.get_holdings_detail_endpoint({"uid": "u1"}, "US")
    rows2 = prt.get_holdings_detail_endpoint({"uid": "u1"}, "US")
    assert state["builds"] == 1
    assert rows == rows2
    assert [r["ticker"] for r in rows] == ["AAPL"] and rows[0]["current_price"] == pytest.approx(120.0)


def test_metrics_says_whether_prices_can_move(api, monkeypatch):
    """화면의 주기 조회 간격 판정 (`prices_can_move`) — 보유·기준 지수 중 하나라도 움직일 수 있으면 true.
    판정은 티커별 게이트(`market_calendar.price_can_move`, §2.7) 그대로다."""
    prt, state = api
    from backend.services import market_calendar as cal
    moving = set()
    monkeypatch.setattr(cal, "price_can_move", lambda t: t in moving)
    assert prt.get_metrics({"uid": "u1"}, "US")["prices_can_move"] is False
    moving.add("AAPL")
    assert prt.get_metrics({"uid": "u1"}, "US")["prices_can_move"] is True
    moving.clear()
    moving.add("^KS11")                                  # 빈 한국 원장 — 기준 지수로 판정
    out = prt.get_metrics({"uid": "u9"}, "KR")
    assert out["is_empty"] is True and out["prices_can_move"] is True
    # AI 피드백의 metrics_snapshot 도 화면의 /metrics 와 같다 (같은 함수)
    assert prt.portfolio_metrics("u1", "US") == prt.get_metrics({"uid": "u1"}, "US")

    def boom(t):
        raise RuntimeError("calendar down")
    monkeypatch.setattr(cal, "price_can_move", boom)
    assert prt.get_metrics({"uid": "u1"}, "US")["prices_can_move"] is True   # 모르면 예전처럼 60초


def test_concurrent_requests_build_once(api, monkeypatch):
    prt, state = api
    gate = threading.Event()
    real = prt._ledger_frame

    def slow_frame(*a, **k):
        gate.wait(2)
        return real(*a, **k)
    monkeypatch.setattr(prt, "_ledger_frame", slow_frame)
    out, errs = [], []

    def call(fn):
        try:
            out.append(fn())
        except Exception as e:      # pragma: no cover — 실패면 아래 assert 가 보여 준다
            errs.append(e)
    ts = [threading.Thread(target=call, args=(f,)) for f in (
        lambda: prt.get_metrics({"uid": "u1"}, "US"),
        lambda: prt.get_equity_curve({"uid": "u1"}, "US"),
        lambda: prt.get_period_returns("1w", {"uid": "u1"}, "US"))]
    for t in ts:
        t.start()
    time.sleep(0.2)
    gate.set()
    for t in ts:
        t.join(5)
    assert not errs and len(out) == 3
    assert state["builds"] == 1


def _run_threads(fns):
    out, errs = [], []

    def call(fn):
        try:
            out.append(fn())
        except Exception as e:      # pragma: no cover — 실패면 호출자의 assert 가 보여 준다
            errs.append(e)
    ts = [threading.Thread(target=call, args=(f,)) for f in fns]
    for t in ts:
        t.start()
    return ts, out, errs


def test_concurrent_requests_after_a_price_change_rebuild_once(api, monkeypatch):
    """장부가 캐시에 있고 실시간가가 바뀐 뒤 동시에 물으면 — 셋 다 새 가격 지문을 재고 기다리다가, 먼저 만든
    하나의 장부(같은 가격 지문)를 나눠 받는다. 새 장부는 한 번만."""
    prt, state = api
    live = {"AAPL": 120.0}

    def inject(df, market=None, extended_out=None):
        df = df.copy()
        df.loc[df.index[-1], "AAPL"] = live["AAPL"]
        return df
    monkeypatch.setattr(prt, "_inject_live", inject)
    prt.get_metrics({"uid": "u1"}, "US")
    assert state["builds"] == 1
    live["AAPL"] = 130.0
    gate = threading.Event()
    real = prt._ledger_frame

    def slow_frame(*a, **k):
        gate.wait(2)
        return real(*a, **k)
    monkeypatch.setattr(prt, "_ledger_frame", slow_frame)
    ts, out, errs = _run_threads([
        lambda: prt.get_metrics({"uid": "u1"}, "US"),
        lambda: prt.get_equity_curve({"uid": "u1"}, "US"),
        lambda: prt.get_period_returns("1w", {"uid": "u1"}, "US")])
    time.sleep(0.2)
    gate.set()
    for t in ts:
        t.join(5)
    assert not errs and len(out) == 3
    assert state["builds"] == 2                              # 처음 하나 + 새 가격으로 하나
    curve = next(o for o in out if "points" in o)
    assert curve["points"][-1]["return_pct"] == pytest.approx(30.0)


def test_a_waiter_with_a_newer_ledger_rejects_a_slow_old_ledger_build(api, monkeypatch):
    """옛 원장으로 늦게 끝난 빌드가 (기다리던 요청보다 뒤 순번으로) 들어와도, 새 원장을 읽은 요청은 그것을
    받지 않고 새로 만든다 — 순번보다 원장 지문이 먼저다."""
    prt, state = api
    entered, gate = threading.Event(), threading.Event()
    real = prt._ledger_frame
    calls = {"n": 0}

    def slow_frame(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:                                  # 옛 원장 빌드만 붙잡는다
            entered.set()
            gate.wait(2)
        return real(*a, **k)
    monkeypatch.setattr(prt, "_ledger_frame", slow_frame)
    ts_old, out_old, errs_old = _run_threads([lambda: prt.get_equity_curve({"uid": "u1"}, "US")])
    assert entered.wait(2)
    h, log = state["ledger"][("u1", "US")]
    state["ledger"][("u1", "US")] = (h, log + [_t(2, "2026-11-04", "AAPL", "SOLD", 5, 105.0)])
    ts_new, out_new, errs_new = _run_threads([lambda: prt.get_equity_curve({"uid": "u1"}, "US")])
    time.sleep(0.2)
    gate.set()
    for t in ts_old + ts_new:
        t.join(5)
    assert not errs_old and not errs_new
    assert state["builds"] == 2
    assert len(out_new[0]["trades"]) == len(out_old[0]["trades"]) + 1
    # 캐시에 남은 것도 새 원장의 장부다
    assert len(prt._book_cache[("u1", "US")].sb.trades) == 2


def test_permanent_traded_fallback_keeps_the_normal_life(api, monkeypatch):
    """출처가 살아도 안 바뀌는 대체(이력 없음 · 분할 반영 어긋남 · 겹치는 날 없음)는 보통 수명 — 60초로
    두면 그 사용자는 폴링마다 같은 값을 다시 만든다. 일시 실패('unavailable')만 60초다."""
    prt, state = api
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    monkeypatch.setattr(prt, "unadjusted_closes",
                        lambda tickers: {t: pd.Series(dtype=float) for t in tickers})   # 'empty'
    m = prt.get_metrics({"uid": "u1"}, "US")
    assert m["price_basis"] == "adjusted" and m["adjusted_tickers"] == ["AAPL"]
    clock["t"] += prt._BOOK_DEGRADED_MAX_AGE + 30
    assert prt.get_metrics({"uid": "u1"}, "US") == m
    assert state["builds"] == 1
    assert prt._book_cache[("u1", "US")].max_age == prt._BOOK_MAX_AGE


def test_cache_bytes_are_capped(api, monkeypatch):
    """개수만이 아니라 어림 바이트로도 자른다 (5년·10종목 장부 ≈ 4.5MB 실측) — 합이 맞는지도."""
    prt, state = api
    monkeypatch.setattr(prt, "_book_entry_bytes", lambda sb: 100)
    monkeypatch.setattr(prt, "_BOOK_MAX_BYTES", 250)
    for u in ("a", "b", "c"):
        state["ledger"][(u, "US")] = state["ledger"][("u1", "US")]
        prt.get_equity_curve({"uid": u}, "US")
    assert set(prt._book_cache) == {("b", "US"), ("c", "US")}
    assert prt._book_bytes == 200
    prt._book_forget("b", "US")
    assert prt._book_bytes == 100
    prt._book_clear()
    assert prt._book_bytes == 0


def test_one_oversized_book_is_still_kept(api, monkeypatch):
    prt, state = api
    monkeypatch.setattr(prt, "_book_entry_bytes", lambda sb: 10_000)
    monkeypatch.setattr(prt, "_BOOK_MAX_BYTES", 250)
    prt.get_equity_curve({"uid": "u1"}, "US")
    prt.get_equity_curve({"uid": "u1"}, "US")
    assert set(prt._book_cache) == {("u1", "US")} and state["builds"] == 1


def test_entry_size_estimate_grows_with_history(api):
    prt, state = api
    prt.get_equity_curve({"uid": "u1"}, "US")
    sb = prt._book_cache[("u1", "US")].sb
    n = prt._book_entry_bytes(sb)
    assert n > 0 and prt._book_cache[("u1", "US")].nbytes == n
    assert n >= len(sb.book.dates) * prt._BOOK_BYTES_PER_CELL


def test_expired_entries_are_swept_on_read_too(api, monkeypatch):
    """넣기가 없는 조용한 인스턴스에도 묵은 장부(탈퇴자 포함)가 수명 넘어 남지 않는다 — 읽기 경로가 정리한다."""
    prt, state = api
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(time, "time", lambda: clock["t"])
    prt.get_equity_curve({"uid": "u1"}, "US")
    clock["t"] += max(prt._BOOK_MAX_AGE, prt._BOOK_SWEEP_EVERY) + 1
    assert prt._book_peek("someone", "US", "fp", time.time()) is None
    assert not prt._book_cache and prt._book_bytes == 0


def test_holdings_detail_survives_a_book_failure(api, monkeypatch, caplog):
    """공유 장부가 실패해도 보유 표는 예전 가벼운 경로(분할 환산 + 종가 프레임)로 그린다 — 경고를 남긴다.
    DB 혼잡(DBBusy → 503)은 그대로 올린다."""
    prt, state = api
    monkeypatch.setattr(prt, "_attach_ex_dividend", lambda rows: None)
    good = prt.get_holdings_detail_endpoint({"uid": "u1"}, "US")
    prt._book_clear()
    monkeypatch.setattr(prt, "_build_shared_book", mock.Mock(side_effect=RuntimeError("raw closes down")))
    with caplog.at_level(logging.WARNING, logger="backend.routers.portfolio"):
        rows = prt.get_holdings_detail_endpoint({"uid": "u1"}, "US")
    assert rows == good
    assert any("공유 장부 실패" in r.getMessage() for r in caplog.records)
    from backend.db import DBBusy
    monkeypatch.setattr(prt, "_build_shared_book", mock.Mock(side_effect=DBBusy("busy")))
    with pytest.raises(DBBusy):
        prt.get_holdings_detail_endpoint({"uid": "u1"}, "US")


def test_frame_from_unadjusted_ledger_equals_adjusted(api, monkeypatch):
    """장부 프레임을 분할 환산과 나란히 만들 수 있는 근거 — 환산 전 원장으로 만든 프레임(열·기간)이
    환산 뒤 원장으로 만든 것과 같다. 분할(4:1) 전 매수와 그 뒤 일부 매도, 바로잡힐 보유 캐시."""
    prt, state = api
    from backend.services import splits
    monkeypatch.setattr(splits, "histories",
                        lambda tickers: {str(t).upper(): ([{"date": "2026-11-03", "ratio": 4.0}]
                                                          if str(t).upper() == "AAPL" else [], splits.STATUS_OK)
                                         for t in tickers})
    hold = {"AAPL": {"q": 10, "avg": 100.0, "sector": "Tech"}}          # 분할 전 단위로 남은 캐시
    log = [_t(1, "2026-11-02", "AAPL", "ADD", 10, 400.0), _t(2, "2026-11-04", "AAPL", "SOLD", 8, 105.0)]
    sv = splits.view(hold, "US", trade_log=log)
    seen = []
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: seen.append((tuple(tickers), kw)) or _FRAME.copy())
    raw_frame = prt._ledger_frame(hold, log, "US")
    adj_frame = prt._ledger_frame(sv.holdings, sv.trades, "US")
    assert seen[0] == seen[1]
    pd.testing.assert_frame_equal(raw_frame, adj_frame)


def test_frame_is_rebuilt_when_the_split_view_changes_frame_inputs(api, monkeypatch):
    """근거가 깨지는 원장(환산 뒤 보유 종목 집합이 달라짐)이면 환산 뒤 원장으로 프레임을 다시 만든다 —
    값은 예전 순서(환산 → 프레임)와 같아야 한다."""
    prt, state = api
    from backend.services import splits
    real_view = splits.view

    def view(holdings, market, **kw):
        sv = real_view(holdings, market, **kw)
        return splits.LedgerView(holdings={**sv.holdings, "MSFT": {"q": 1, "avg": 50.0, "sector": "Tech"}},
                                 trades=sv.trades, info=sv.info)
    monkeypatch.setattr(prt._splits, "view", view)
    asked = []
    monkeypatch.setattr(prt, "get_close_df", lambda tickers, **kw: asked.append(tuple(tickers)) or _FRAME.copy())
    prt.get_equity_curve({"uid": "u1"}, "US")
    assert len(asked) == 2
    assert "MSFT" not in asked[0] and "MSFT" in asked[1]


def test_frame_failure_is_not_cached(api, monkeypatch):
    prt, state = api
    monkeypatch.setattr(prt, "get_close_df", mock.Mock(side_effect=RuntimeError("db down")))
    with pytest.raises(RuntimeError):
        prt.get_equity_curve({"uid": "u1"}, "US")
    assert not prt._book_cache


def test_raw_close_warm_failure_only_warns(api, monkeypatch, caplog):
    """체결가 종가 미리 받기가 예외여도 장부는 만들어지고 경고가 남는다 (프레임이 다시 받는다)."""
    prt, state = api
    calls = {"n": 0}

    def flaky(tickers):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("source down")
        return {t: _FRAME[t].copy() for t in tickers if t in _FRAME.columns}
    monkeypatch.setattr(prt, "unadjusted_closes", flaky)
    with caplog.at_level(logging.WARNING, logger="backend.routers.portfolio"):
        curve = prt.get_equity_curve({"uid": "u1"}, "US")
    assert curve["points"]
    assert calls["n"] == 2


# ── 이름 일괄 조회 ──────────────────────────────────────────────────────────────

class _Cur:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchall(self):
        return self.rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Conn:
    def __init__(self, cur):
        self.cur = cur

    def cursor(self):
        return self.cur

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_us_names_come_from_one_query(monkeypatch):
    from backend import db
    from backend.services import markets
    cur = _Cur([("AAPL", "Apple Inc.", False), ("SPY", "  ", True)])
    monkeypatch.setattr(db, "is_available", lambda: True)
    monkeypatch.setattr(db, "get_conn", lambda: _Conn(cur))
    out = markets.name_map_for(["AAPL", "SPY", "ZZZZ"], "US")
    assert out == {"AAPL": "Apple Inc.", "SPY": "SPY", "ZZZZ": "ZZZZ"}     # 빈 이름·없는 종목은 티커
    assert len(cur.sql) == 1 and sorted(cur.sql[0][1][0]) == ["AAPL", "SPY", "ZZZZ"]


def test_us_names_match_display_name(monkeypatch):
    """일괄 조회 = 종목마다 `display_name(t, "US")` (예전 규칙)."""
    from backend import db
    from backend.services import markets
    rows = {"AAPL": ("AAPL", " Apple Inc. ", False), "BRK.B": ("BRK.B", "Berkshire", False)}

    class _Lookup(_Cur):
        def execute(self, sql, params=None):
            super().execute(sql, params)
            keys = params[0] if isinstance(params[0], list) else [params[0]]
            self.rows = [rows[k] for k in keys if k in rows]

        def fetchone(self):
            return self.rows[0] if self.rows else None
    cur = _Lookup([])
    monkeypatch.setattr(db, "is_available", lambda: True)
    monkeypatch.setattr(db, "get_conn", lambda: _Conn(cur))
    tickers = ["AAPL", "brk.b", "NONE"]
    assert markets.name_map_for(tickers, "US") == {t: markets.display_name(t, "US") for t in tickers}


def test_us_name_lookup_failure_shows_tickers(monkeypatch, caplog):
    from backend import db
    from backend.services import markets

    def boom():
        raise RuntimeError("db down")
    monkeypatch.setattr(db, "is_available", lambda: True)
    monkeypatch.setattr(db, "get_conn", boom)
    with caplog.at_level(logging.WARNING):
        assert markets.name_map_for(["AAPL"], "US") == {"AAPL": "AAPL"}
    assert any("일괄 조회 실패" in r.getMessage() for r in caplog.records)


# ── 수집기의 장부 미리 받기 ──────────────────────────────────────────────────────

@pytest.fixture
def prewarm_env(monkeypatch):
    from backend.db import portfolio_repo
    from backend.services import ledger_prewarm, market_data, splits
    seen = {"splits": [], "raw": []}
    monkeypatch.setattr(portfolio_repo, "ledger_tickers",
                        lambda market, limit=500: ["AAPL", "MSFT", "^GSPC", "NVDA"][:limit])
    monkeypatch.setattr(splits, "histories", lambda ts: seen["splits"].append(list(ts)) or {})
    monkeypatch.setattr(market_data, "unadjusted_closes", lambda ts: seen["raw"].append(list(ts)) or {})
    return ledger_prewarm, seen


def test_prewarm_fills_both_caches_for_eligible_tickers(prewarm_env):
    lp, seen = prewarm_env
    out = lp.prewarm("US")
    assert out["tickers"] == 3 and out["warmed"] == 3 and out["remaining"] == 0     # 지수는 빼고
    assert sum(seen["splits"], []) == ["AAPL", "MSFT", "NVDA"]
    assert sum(seen["raw"], []) == ["AAPL", "MSFT", "NVDA"]


def test_prewarm_respects_ticker_cap_and_budget(prewarm_env, monkeypatch, caplog):
    lp, seen = prewarm_env
    assert lp.prewarm("US", max_tickers=2)["tickers"] == 2
    monkeypatch.setattr(lp, "CHUNK", 1)
    with caplog.at_level(logging.WARNING):
        out = lp.prewarm("US", budget_seconds=0)
    assert out["warmed"] == 0 and out["remaining"] == 3
    assert any("다음 주기" in r.getMessage() for r in caplog.records)


def test_prewarm_failures_only_warn(prewarm_env, monkeypatch, caplog):
    lp, seen = prewarm_env
    from backend.db import portfolio_repo
    from backend.services import market_data
    monkeypatch.setattr(market_data, "unadjusted_closes", mock.Mock(side_effect=RuntimeError("down")))
    with caplog.at_level(logging.WARNING):
        out = lp.prewarm("US")
    assert out["failed_steps"] == 1 and out["warmed"] == 3
    monkeypatch.setattr(portfolio_repo, "ledger_tickers", mock.Mock(side_effect=RuntimeError("db")))
    assert lp.prewarm("US")["error"] is True


def test_collector_calls_prewarm():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "routers/internal.py").read_text(encoding="utf-8")
    body = src.split("def collect_prices", 1)[1].split("\ndef ", 1)[0]
    assert "_ledger_prewarm(mkt, budget_seconds=" in body       # 요청 전체 한도에서 남은 시간만


# ── 응답 압축 ──────────────────────────────────────────────────────────────────

def test_api_responses_are_gzipped_and_still_no_store():
    from fastapi.testclient import TestClient
    from backend import main
    route = "/api/__perf_gzip_probe"

    @main.app.get(route)
    def _probe(small: int = 0):
        return {"x": "가"} if small else {"x": "가" * 4000}
    # frontend/dist 가 있으면 main 이 SPA 전체 받기 라우트를 단다 — 나중에 더한 시험 라우트가 그 뒤에 서서 404 가 된다.
    # 시험 라우트를 맨 앞으로 옮긴다 (빌드 산출물 유무와 무관하게).
    _r = main.app.router.routes.pop()
    main.app.router.routes.insert(0, _r)
    try:
        c = TestClient(main.app)
        r = c.get(route, headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200
        assert r.headers.get("content-encoding") == "gzip"
        assert r.headers.get("cache-control") == "no-store, max-age=0"
        assert r.json()["x"] == "가" * 4000
        r2 = c.get(route, headers={"Accept-Encoding": "identity"})
        assert r2.headers.get("content-encoding") is None
        r3 = c.get(route, params={"small": 1}, headers={"Accept-Encoding": "gzip"})   # 1KB 미만은 그대로
        assert r3.headers.get("content-encoding") is None
        assert r3.headers.get("cache-control") == "no-store, max-age=0"
    finally:
        main.app.router.routes[:] = [r for r in main.app.router.routes if getattr(r, "path", "") != route]
