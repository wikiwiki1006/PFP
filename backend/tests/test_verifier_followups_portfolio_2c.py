"""
2C 검증 후속 — 포트폴리오 (2026-11-30).

3) /ticker-price 미국: 상장 목록 조회 실패·DB 없음·빈 목록은 503. '목록이 있고 그 심볼이 없다' 만 404.
4) 이른 매수(origin='seed')를 PUT 으로 더 이른 날짜의 입금으로 바꾸면 그 행이 시드를 가로채 현금
   +$200 이 생겼다 → 유형·종목을 바꾼 수정은 origin 을 'user' 로 내리고, 시드는 가장 먼저 기록된
   표식 입금이다.
5) scripts/mark_seed_origin: 이른 매수는 시드의 원래 입금일보다 이를 때만, 옛 NULL 시드가 있으면
   사용자 입금을 시드로 올리지 않는다.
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


# ── 4) 이른 매수를 입금으로 고치면 시드가 아니다 ──────────────────────────────

def test_seed_is_the_first_created_marked_deposit():
    seed = {"id": 10, "date": "2026-11-02", "ticker": "CASH", "type": "DEPOSIT", "q": 1950,
            "origin": "seed", "memo": "포트폴리오 등록"}
    hijack = {"id": 12, "date": "2026-09-01", "ticker": "CASH", "type": "DEPOSIT", "q": 100,
              "origin": "seed", "memo": "입금"}
    assert prt._seed_deposit([hijack, seed])["id"] == 10
    # 표식 없는 옛 행은 예전처럼 가장 이른 날짜
    a = {"id": 3, "date": "2026-05-01", "ticker": "CASH", "type": "DEPOSIT", "q": 1, "origin": None,
         "memo": "포트폴리오 등록"}
    b = {"id": 2, "date": "2026-06-01", "ticker": "CASH", "type": "DEPOSIT", "q": 1, "origin": None,
         "memo": "포트폴리오 등록"}
    assert prt._seed_deposit([a, b])["id"] == 3


@pytest.fixture
def uid(db_uid, monkeypatch):
    monkeypatch.setattr(prt, "_resolve_ticker",
                        lambda raw, market, known=frozenset(), label="": str(raw).upper().strip())
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    monkeypatch.setattr(prt, "_start_sector_lookup", lambda tickers, uid, market: None)
    return db_uid


def test_converting_an_early_buy_into_an_earlier_deposit_does_not_hijack_the_seed(uid):
    from backend.db.portfolio_repo import get_holdings, get_trade_log
    from backend.models.portfolio import AddTradeRequest, PortfolioSetupRequest, SetupHolding
    a = {"uid": uid}
    prt.setup_portfolio(PortfolioSetupRequest(
        holdings=[SetupHolding(ticker="MSFT", q=1, price=250, date="2026-11-02")], cash=1_500),
        _auth=a, market="US")
    prt.add_trade_endpoint(AddTradeRequest(ticker="AMZN", type="BUY", q=1, price=200, date="2026-10-05"),
                           _auth=a, market="US")
    early = next(t for t in get_trade_log(uid) if t["ticker"] == "AMZN")
    assert early["origin"] == "seed"
    prt.update_trade_endpoint(early["id"], prt.UpdateTradeRequest(
        date="2026-09-01", ticker="CASH", type="DEPOSIT", q=100, price=None, memo="입금"),
        _auth=a, market="US")
    log = get_trade_log(uid)
    conv = next(t for t in log if t["id"] == early["id"])
    assert conv["origin"] == "user"
    seed = prt._seed_deposit(log)
    assert seed["id"] != early["id"]
    assert (str(seed["date"])[:10], float(seed["q"])) == ("2026-11-02", pytest.approx(1_750))
    assert float(get_holdings(uid)["CASH"]["q"]) == pytest.approx(1_600)


# ── 5) 시드 표식 정정 스크립트 ────────────────────────────────────────────────

def _insert(uid, rows):
    import backend.db as db
    ids = []
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            for r in rows:
                cur.execute(
                    """INSERT INTO trade_log(user_id, market, trade_date, ticker, trade_type, qty, price,
                                             memo, origin, created_at)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (uid, r.get("market", "US"), r["date"], r["ticker"], r["type"], r["q"],
                     r.get("price", 1.0), r["memo"], r["origin"], r["at"]))
                ids.append(cur.fetchone()[0])
    return ids


def _targets(uid, cutoff):
    import backend.db as db
    from backend.scripts import mark_seed_origin as mso
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            return {r[0] for r in mso.find_targets(cur, cutoff, uid)}


T0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
CUT = T0 + timedelta(hours=1)


def test_script_keeps_a_user_deposit_when_a_legacy_null_seed_exists(db_uid):
    legacy, user_dep = _insert(db_uid, [
        {"date": "2026-06-01", "ticker": "CASH", "type": "DEPOSIT", "q": 5000, "memo": "포트폴리오 등록",
         "origin": None, "at": T0 - timedelta(days=30)},
        {"date": "2026-11-10", "ticker": "CASH", "type": "DEPOSIT", "q": 100, "memo": "포트폴리오 등록 보충",
         "origin": "user", "at": T0},
    ])
    assert _targets(db_uid, CUT) == set()


def test_script_promotes_only_early_buys_dated_before_the_original_seed_date(db_uid):
    dep, early, late, legacy_early = _insert(db_uid, [
        {"date": "2026-10-01", "ticker": "CASH", "type": "DEPOSIT", "q": 1950,
         "memo": "포트폴리오 등록 (원래 입금 2026-11-02 · 1750)", "origin": "user", "at": T0},
        {"date": "2026-10-05", "ticker": "AMZN", "type": "ADD", "q": 1, "price": 200,
         "memo": "최초 입금에 포함", "origin": "user", "at": T0 + timedelta(minutes=1)},
        {"date": "2026-11-15", "ticker": "AAPL", "type": "ADD", "q": 1, "price": 100,      # 등록일 뒤
         "memo": "내 메모 · 최초 입금에 포함", "origin": "user", "at": T0 + timedelta(minutes=2)},
        {"date": "2026-11-02", "ticker": "NVDA", "type": "ADD", "q": 1, "price": 100,      # 같은 날 = 이르지 않다
         "memo": "최초 입금에 포함", "origin": "user", "at": T0 + timedelta(minutes=3)},
    ])
    assert _targets(db_uid, CUT) == {dep, early}


def test_script_early_buys_of_a_legacy_seed_use_its_date(db_uid):
    legacy, early, late = _insert(db_uid, [
        {"date": "2026-06-01", "ticker": "CASH", "type": "DEPOSIT", "q": 5000, "memo": "포트폴리오 등록",
         "origin": None, "at": T0 - timedelta(days=30)},
        {"date": "2026-05-01", "ticker": "AMZN", "type": "ADD", "q": 1, "price": 200,
         "memo": "최초 입금에 포함", "origin": "user", "at": T0},
        {"date": "2026-07-01", "ticker": "AAPL", "type": "ADD", "q": 1, "price": 100,
         "memo": "최초 입금에 포함", "origin": "user", "at": T0},
    ])
    assert _targets(db_uid, CUT) == {early}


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
