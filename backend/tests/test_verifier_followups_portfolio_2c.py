"""
2C 검증 후속 — 포트폴리오 (2026-11-30).

3) /ticker-price 미국: 상장 목록 조회 실패·DB 없음·빈 목록은 503. '목록이 있고 그 심볼이 없다' 만 404.
4) 유형·종목을 바꾼 수정은 origin 을 'user' 로 내린다 (서버가 만든 행의 표식이 새 거래에 남지 않게).
   (예전 4)·5) 의 시드 입금·mark_seed_origin 시험은 현금 삭제(2026-12-03)로 지웠다.)
6) history_window: 휴장일(미국 추수감사절 · 한국 추석)의 첫 거래는 잘림이 아니다 — 그 시장 캘린더.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi import HTTPException

from backend.routers import portfolio as prt


# ── 3) /ticker-price 미국 목록 확인 실패 ──────────────────────────────────────

class _Cur:
    def __init__(self, rows, fail=False):
        self.rows, self.fail, self.sql = list(rows), fail, []

    def execute(self, sql, params=None):
        if self.fail:
            raise RuntimeError("server closed the connection unexpectedly")
        self.sql.append(sql)

    def fetchone(self):
        return self.rows.pop(0)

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


@pytest.fixture
def us_price(monkeypatch):
    import backend.db as db
    monkeypatch.setattr("backend.services.markets.universe_lookup", lambda sym, market=None: None)

    def setup(available=True, rows=(), fail=False):
        cur = _Cur(rows, fail)
        monkeypatch.setattr(db, "is_available", lambda: available)
        monkeypatch.setattr(db, "get_conn", lambda: _Conn(cur))
        return cur
    return setup


def _price(sym="ZZQQ"):
    return prt.get_ticker_price(sym, _auth={"uid": "u1"}, market="US")


def test_db_down_is_503_not_404(us_price):
    us_price(available=False)
    with pytest.raises(HTTPException) as ei:
        _price()
    assert ei.value.status_code == 503 and "미국 종목 목록" in ei.value.detail


def test_listing_query_failure_is_503_and_hides_the_error(us_price):
    us_price(fail=True)
    with pytest.raises(HTTPException) as ei:
        _price()
    assert ei.value.status_code == 503 and "server closed" not in ei.value.detail


def test_empty_listing_is_503(us_price):
    us_price(rows=[None, (False,)])
    with pytest.raises(HTTPException) as ei:
        _price()
    assert ei.value.status_code == 503


def test_only_a_loaded_listing_without_the_symbol_is_404(us_price):
    us_price(rows=[None, (True,)])
    with pytest.raises(HTTPException) as ei:
        _price()
    assert ei.value.status_code == 404


def test_a_transient_first_miss_finds_the_row_on_recheck(us_price, monkeypatch):
    """첫 조회가 순간 실패(None)였고 다시 보니 있다 — 시세 단계로 넘어간다 (404 가 아니다)."""
    us_price(rows=[("ZZQQ", "ZZ Corp", False)])
    seen = {}

    def fake_quote(sym, **kw):
        seen["sym"] = sym
        return {"price": 12.5}
    monkeypatch.setattr("backend.services.live_quotes.get_quote", fake_quote)
    out = _price()
    assert seen["sym"] == "ZZQQ" and out["price"] == pytest.approx(12.5) and out["name"] == "ZZ Corp"


# ── 4) 유형·종목을 바꾼 수정은 사용자의 새 거래다 ─────────────────────────────
#
# 예전 4) 는 '이른 매수(origin=seed)를 입금으로 고치면 시드를 가로챈다' 였다 — 현금 삭제(2026-12-03)로
# 시드 입금이 없어졌다. 남는 규칙: 서버가 만든 행의 표식은 유형·종목을 바꾼 수정에 이어지지 않는다.
# 보유 등록(origin 'registration')을 다른 종목의 매수로 고치면 그건 체결이다 — 기록으로 남으면 그날
# 손익이 빠진다.

@pytest.fixture
def uid(db_uid, monkeypatch):
    monkeypatch.setattr(prt, "_resolve_ticker",
                        lambda raw, market, known=frozenset(), label="": str(raw).upper().strip())
    monkeypatch.setattr(prt, "_ledger_tickers", lambda uid, market: set())
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    monkeypatch.setattr(prt, "_start_sector_lookup", lambda tickers, uid, market: None)
    return db_uid


def test_editing_a_registration_into_another_ticker_drops_the_marker(uid):
    from backend.db.portfolio_repo import get_trade_log
    from backend.models.portfolio import HoldingItem
    a = {"uid": uid}
    prt.add_holding("NVDA", HoldingItem(q=2, avg=120, date="2026-11-02"), _auth=a, market="US")
    reg = get_trade_log(uid)[0]
    assert reg["origin"] == "registration"
    # 같은 종목·유형의 수정(수량만)은 표식을 지킨다
    prt.update_trade_endpoint(reg["id"], prt.UpdateTradeRequest(
        date="2026-11-02", ticker="NVDA", type="ADD", q=3, price=120), _auth=a, market="US")
    assert get_trade_log(uid)[0]["origin"] == "registration"
    # 다른 종목으로 바꾸면 사용자의 새 매수다
    prt.update_trade_endpoint(reg["id"], prt.UpdateTradeRequest(
        date="2026-11-02", ticker="AMD", type="ADD", q=3, price=120), _auth=a, market="US")
    conv = get_trade_log(uid)[0]
    assert conv["ticker"] == "AMD" and conv["origin"] == "user"


# ── 6) 휴장일의 첫 거래 ───────────────────────────────────────────────────────

def _frame(start: str, n=5):
    return pd.DataFrame({"X": [1.0] * n}, index=pd.bdate_range(start, periods=n))


def test_us_thanksgiving_first_trade_is_not_truncated():
    from backend.services import portfolio_calculator as pc
    today = date(2026, 11, 27)
    # 2025-11-27 목요일 추수감사절 (NYSE 휴장) → 곡선은 11-28 금요일부터
    w = pc.history_window([{"date": "2025-11-27"}], _frame("2025-11-28"), today=today, market="US", curve_frame=True)
    assert w["history_truncated"] is False
    # 평일 거래일(수)이면 하루가 빠졌다
    w = pc.history_window([{"date": "2025-11-26"}], _frame("2025-11-28"), today=today, market="US", curve_frame=True)
    assert w["history_truncated"] is True and w["history_reason"] == "no_prices"


def test_kr_chuseok_first_trade_is_judged_on_the_korean_calendar(monkeypatch):
    from backend.services import market_calendar as mc
    from backend.services import portfolio_calculator as pc
    chuseok = {date(2025, 10, 6), date(2025, 10, 7), date(2025, 10, 8), date(2025, 10, 9)}
    monkeypatch.setattr(mc, "is_kr_trading_day", lambda d: d.weekday() < 5 and d not in chuseok)
    today = date(2026, 11, 27)
    w = pc.history_window([{"date": "2025-10-06"}], _frame("2025-10-10"), today=today, market="KR", curve_frame=True)
    assert w["history_truncated"] is False
    # 같은 날짜라도 미국 캘린더로는 거래일 — 시장을 섞지 않는다 (§2.1)
    w = pc.history_window([{"date": "2025-10-06"}], _frame("2025-10-10"), today=today, market="US", curve_frame=True)
    assert w["history_truncated"] is True
