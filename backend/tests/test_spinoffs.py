"""
미국 스핀오프 — 원가 배분 (운영자 결정 2026-12-04, ISSUES '미국 스핀오프', `services/splits` docstring '스핀오프').

가격 출처는 스핀오프일 전 가격을 남는 비율 f 로 조정한다 (GE 2024-04-02 → GE Vernova: FMP 6269:5000,
f = 0.7976 — 2024-04-01 실제 $175.36 · 출처 $139.86). 주식 수는 그대로다. 예전 장부는 이 비율을 버려 스핀오프
전 매수가 매수일에 −20% 가짜 손실로 보였다. 손으로 계산한 값과 대조한다 (계산이 쉽게 f = 0.8, 비율 1.25):

  ① 스핀오프 전 매수 → 스핀오프 → 뒤 매도: 곡선 · r_t · 원가 · 평단 · 실현 손익
  ② 스핀오프 전 매도는 실제 달러 손익 · 휴장일에 적은 그 전 날짜 거래
  ③ 출처 해석 (FMP 'spin-off' · 분할답지 않은 'stock-split' · 야후 비율) · 이상한 비율
  ④ 이력을 모르면 스핀오프도 모른다 — split_unavailable 로 밝힌다
  ⑤ holdings 캐시가 원가 배분 전 값이면 읽기는 배분 뒤 값, 정합화는 정정을 만들지 않는다
  ⑥ 그날 종가 자동 입력 — 스핀오프 전 날짜는 그날 실제 가격
  ⑦ 스핀오프 없는 종목은 그대로 · 재생 일정을 다시 재생해도 사건이 두 번 들어가지 않는다
"""
from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest

from backend.services import cash_ledger as cl
from backend.services import holdings_returns as hr
from backend.services import splits as sp
from backend.services.portfolio_calculator import realized_pnl_from_log
from backend.services.splits import histories as _real_histories

TODAY = {"GE": "2026-12-04", "AAPL": "2026-12-04"}
# 실제 GE: 2021 역분할 1:8 + 2024-04-02 스핀오프. 손계산을 위해 스핀오프 비율은 1.25 (f = 0.8).
GE_EVENTS = [{"date": "2021-08-02", "ratio": 0.125},
             {"date": "2024-04-02", "ratio": 1.25, "spinoff": True, "kind": "spin-off"}]


def _fake_histories(table: dict, unavailable=()):
    def h(tickers):
        out = {}
        for t in dict.fromkeys(tickers or []):
            t = str(t).upper().strip()
            if not t:
                continue
            out[t] = ((None, sp.STATUS_UNAVAILABLE) if t in unavailable
                      else (list(table.get(t, [])), sp.STATUS_OK))
        return out
    return h


@pytest.fixture
def events_of(monkeypatch):
    def use(table: dict, unavailable=()):
        monkeypatch.setattr(sp, "histories", _fake_histories(table, unavailable))
    return use


def _t(i, d, ticker, typ, q, price, **kw):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price, **kw}


def _frame(rows: dict) -> pd.DataFrame:
    idx = pd.DatetimeIndex([pd.Timestamp(d) for d in rows])
    cols = sorted({c for v in rows.values() for c in v})
    return pd.DataFrame([[rows[d].get(c) for c in cols] for d in rows], index=idx, columns=cols)


# 출처 가격 (스핀오프 조정됨) — 스핀오프 전 실제 가격 = 출처 ÷ 0.8
GE_FRAME = {"2024-03-27": {"GE": 80.0}, "2024-03-28": {"GE": 80.0}, "2024-04-01": {"GE": 80.0},
            "2024-04-02": {"GE": 78.0}, "2024-04-03": {"GE": 82.0}, "2024-04-04": {"GE": 90.0}}
GE_LOG = [
    _t(1, "2024-03-28", "GE", "ADD", 10, 100.0),     # 실제 체결가 (출처 80 ÷ 0.8)
    _t(2, "2024-04-04", "GE", "SOLD", 5, 90.0),      # 스핀오프 뒤
]


def _info():
    return sp.split_info(["GE", "AAPL"], today=TODAY)


# ── ① 스핀오프 전 매수 → 보유 → 뒤 매도 ─────────────────────────────────────────

def test_split_info_separates_spin_offs_from_splits(events_of):
    events_of({"GE": GE_EVENTS})
    info = _info()
    assert info.events_of("GE") == [("2021-08-02", 0.125)]
    assert info.spinoffs_of("GE") == [("2024-04-02", 0.8)]
    adj = info.adjust(GE_LOG)
    assert adj[0]["spinoffs"] == [["2024-04-02", 0.8]]
    assert (adj[0]["q"], adj[0]["price"], adj[0]["split_ratio"]) == (10, 100.0, 1.0), "수량·단가는 그대로"
    assert "spinoffs" not in adj[1], "스핀오프 뒤 거래에는 표식이 없다"
    assert "spinoffs" not in GE_LOG[0], "원본을 고쳤다"


def test_replay_allocates_the_cost_on_the_spin_off_day(events_of):
    events_of({"GE": GE_EVENTS})
    adj = _info().adjust(GE_LOG)
    st = cl.replay_ledger(adj, "US")
    pos = st.positions["GE"]
    # 원가 1,000 × 0.8 = 800 → 5주 매도 뒤 400, 평단 80
    assert pos.qty == pytest.approx(5.0) and pos.cost == pytest.approx(400.0) and pos.avg == pytest.approx(80.0)
    assert st.trades == 2, "원가 배분 사건은 거래 수에 들지 않는다"
    assert [r["type"] for r in st.schedule] == ["ADD", "SPINOFF", "SOLD"]
    # 실현 손익: (90 − 80) × 5 = 50 (원가 배분 없이는 (90 − 100) × 5 = −50)
    r = realized_pnl_from_log(adj)
    assert r.pnl == pytest.approx(50.0) and r.cost == pytest.approx(400.0)
    # 예전 동작(표식 없음)
    assert realized_pnl_from_log(GE_LOG).pnl == pytest.approx(-50.0)


def test_curve_has_no_fake_drop_and_r_t_is_the_adjusted_return(events_of):
    events_of({"GE": GE_EVENTS})
    book = hr.build_book(_info().adjust(GE_LOG), _frame(GE_FRAME), "US")
    pts = {p["date"]: p for p in hr.curve_points(book)}
    # 매수일: 10주 × 실제 100 = 1,000 vs 원가 1,000 → 0% (예전: 출처 80 으로 평가해 −20%)
    assert pts["2024-03-28"]["market_value"] == pytest.approx(1000.0)
    assert pts["2024-03-28"]["return_pct"] == pytest.approx(0.0)
    assert pts["2024-04-01"]["return_pct"] == pytest.approx(0.0)
    # 스핀오프일: 10 × 78 = 780 vs 원가 800 → −2.5% (원가 배분 없이는 −22%)
    assert pts["2024-04-02"]["market_value"] == pytest.approx(780.0)
    assert pts["2024-04-02"]["cost_basis"] == pytest.approx(800.0)
    assert pts["2024-04-02"]["return_pct"] == pytest.approx(-2.5)
    assert pts["2024-04-03"]["return_pct"] == pytest.approx(2.5)
    # r_t: 그날 = 출처 조정 가격 수익률 78/80 − 1 (넘어간 가치는 자본 반환)
    r = dict(zip(book.dates, book.daily_return))
    assert r["2024-04-01"] == pytest.approx(0.0)
    assert r["2024-04-02"] == pytest.approx(78 / 80 - 1)
    assert r["2024-04-03"] == pytest.approx(82 / 78 - 1)
    assert r["2024-04-04"] == pytest.approx(10 * (90 - 82) / (10 * 82))
    # 종목 몫 = 포트폴리오 (종목 하나)
    i = book.dates.index("2024-04-02")
    num, den = book.ticker_flows[i]["GE"]
    assert num / den == pytest.approx(78 / 80 - 1) and den == pytest.approx(800.0)
    # 매도 표식: 실현 손익은 배분된 평단(80) 기준
    sell = [m for m in hr.trade_markers(book) if m["side"] == "SELL"][0]
    assert sell["realized_pnl"] == pytest.approx(50.0) and sell["realized_pct"] == pytest.approx(12.5)
    assert book.spinoffs == [{"ticker": "GE", "date": "2024-04-02", "factor": 0.8}]
    # 기간 막대(달) — 4월: 78/80 × 82/78 × 90/82 − 1 = 90/80 − 1, 3월: 0
    bars = {b["label"]: b for b in hr.period_returns(book, "1m", date(2024, 4, 30))}
    assert bars["2024.04"]["portfolio_pct"] == pytest.approx((90 / 80 - 1) * 100, abs=1e-3)
    assert bars["2024.03"]["portfolio_pct"] == pytest.approx(0.0)
    tk = bars["2024.04"]["tickers"][0]
    assert tk["contribution_pct"] == pytest.approx(bars["2024.04"]["portfolio_pct"], abs=1e-3)


def test_the_old_behaviour_was_a_fake_loss_on_the_buy_day(events_of):
    """재현 — 스핀오프 정보 없이(예전 동작) 같은 장부를 만들면 매수일에 −20% 다."""
    events_of({"GE": [GE_EVENTS[0]]})
    book = hr.build_book(_info().adjust(GE_LOG), _frame(GE_FRAME), "US")
    pts = {p["date"]: p for p in hr.curve_points(book)}
    assert pts["2024-03-28"]["return_pct"] == pytest.approx(-20.0)


# ── ② 스핀오프 전 매도 · 휴장일 거래 ─────────────────────────────────────────────

def test_a_sale_before_the_spin_off_realizes_real_dollars(events_of):
    events_of({"GE": GE_EVENTS})
    log = [_t(1, "2024-03-27", "GE", "ADD", 10, 100.0), _t(2, "2024-03-28", "GE", "SOLD", 4, 110.0)]
    adj = _info().adjust(log)
    assert realized_pnl_from_log(adj).pnl == pytest.approx(40.0), "4 × (110 − 100) — 실제 달러"
    book = hr.build_book(adj, _frame(GE_FRAME), "US")
    sell = [m for m in hr.trade_markers(book) if m["side"] == "SELL"][0]
    assert sell["realized_pnl"] == pytest.approx(40.0)
    st = cl.replay_ledger(adj, "US")
    assert st.positions["GE"].cost == pytest.approx(6 * 100 * 0.8)
    r = dict(zip(book.dates, book.daily_return))
    assert r["2024-03-28"] == pytest.approx(4 * 10 / 1000), "매도분 4 × (110 − 100), 출처 가격이 실제로 돌아왔다"


def test_a_trade_dated_on_the_holiday_before_a_monday_spin_off(events_of):
    """2024-03-29 성금요일(휴장)에 적은 매수 → 다음 세션(스핀오프일 04-01 월) 행에 붙는다. 매수가는 옛 가격."""
    events_of({"GE": [{"date": "2024-04-01", "ratio": 1.25, "spinoff": True}]})
    frame = _frame({"2024-03-28": {"GE": 80.0}, "2024-04-01": {"GE": 78.0}, "2024-04-02": {"GE": 80.0}})
    log = [_t(1, "2024-03-29", "GE", "ADD", 10, 100.0)]
    book = hr.build_book(_info().adjust(log), frame, "US")
    pts = {p["date"]: p for p in hr.curve_points(book)}
    assert pts["2024-04-01"]["cost_basis"] == pytest.approx(800.0)
    assert pts["2024-04-01"]["return_pct"] == pytest.approx(-2.5)
    r = dict(zip(book.dates, book.daily_return))
    assert r["2024-04-01"] == pytest.approx(10 * (78 - 80) / (10 * 80))


def test_a_trade_on_the_spin_off_day_is_already_after_it(events_of):
    events_of({"GE": GE_EVENTS})
    log = [_t(1, "2024-04-02", "GE", "ADD", 10, 78.0)]
    adj = _info().adjust(log)
    assert "spinoffs" not in adj[0]
    assert cl.replay_ledger(adj, "US").positions["GE"].cost == pytest.approx(780.0)


# ── ③ 출처 해석 ────────────────────────────────────────────────────────────────

def test_cached_history_rows_become_spin_offs(monkeypatch):
    """`splits:v1` 값의 skipped(FMP spin-off · 분할답지 않은 stock-split · 야후 비율) → 스핀오프 표식."""
    from backend.services import fmp
    rows = [
        {"symbol": "X", "date": "2024-04-02", "numerator": 6269, "denominator": 5000, "splitType": "spin-off"},
        {"symbol": "X", "date": "2023-10-02", "numerator": 141, "denominator": 125, "splitType": "stock-split"},
        {"symbol": "X", "date": "2021-08-02", "numerator": 1, "denominator": 8, "splitType": "stock-split"},
        {"symbol": "X", "date": "2020-01-02", "numerator": 125, "denominator": 141, "splitType": "stock-split"},
    ]
    monkeypatch.setattr(fmp, "splits", lambda sym: rows)
    val = sp._fetch_fmp("X", "X")
    spins = sp._spinoffs_of(val, "X")
    assert [(e["date"], e["ratio"]) for e in spins] == [("2024-04-02", 6269 / 5000), ("2023-10-02", 141 / 125)]
    assert all(e["spinoff"] for e in spins)
    # 분할답지 않은 병합(125:141 < 1)은 스핀오프가 아니다 — 쓰지 않는다


def test_real_histories_carry_spin_offs_from_the_cache(monkeypatch):
    """원래 `histories` — 캐시 값의 skipped 에서 스핀오프를 표식과 함께 싣는다 (예비 사본도 같다)."""
    from backend.services import shared_cache
    val = {"src": "fmp", "events": [{"date": "2021-08-02", "ratio": 0.125}],
           "skipped": [{"date": "2024-04-02", "ratio": 1.2538, "kind": "spin-off"}]}
    monkeypatch.setattr(shared_cache, "get_or_fetch_many", lambda fetches, **kw: {k: val for k in fetches})
    evs, st = _real_histories(["GE"])["GE"]
    assert st == sp.STATUS_OK
    assert [e["date"] for e in evs] == ["2021-08-02", "2024-04-02"]
    assert evs[1]["spinoff"] is True and "spinoff" not in evs[0]
    # 출처 실패 → 예비 사본에서도 스핀오프를 읽는다
    monkeypatch.setattr(shared_cache, "get_or_fetch_many", lambda fetches, **kw: {})
    monkeypatch.setattr(shared_cache, "peek", lambda key, mem_ttl=None: (True, val))
    evs, st = _real_histories(["GE"])["GE"]
    assert st == sp.STATUS_STALE and evs[1]["spinoff"] is True


# ── ④ 이력을 모르면 ───────────────────────────────────────────────────────────────

def test_unknown_history_is_said_not_pretended(events_of):
    events_of({}, unavailable=("GE",))
    v = sp.view({"GE": {"q": 10, "avg": 100.0}}, "US", trade_log=GE_LOG)
    assert v.unavailable == ["GE"], "모름은 응답 split_unavailable 로 밝힌다"
    assert v.spinoffs_applied() == {}
    assert all("spinoffs" not in r for r in v.trades)


def test_close_on_is_503_for_a_past_day_when_the_history_is_unknown(events_of, monkeypatch):
    from backend.services import close_on as co
    from backend.services import market_calendar as mcal
    events_of({}, unavailable=("GE",))
    monkeypatch.setattr(co, "_cached_close", lambda *a, **k: pytest.fail("단위를 모르는 값을 받았다"))
    with pytest.raises(co.CloseOnError) as e:
        co.close_on("GE", date(2024, 3, 28), now=datetime(2026, 12, 2, 11, tzinfo=mcal.ET))
    assert e.value.status == 503


# ── ⑤ holdings 캐시 ────────────────────────────────────────────────────────────

def test_a_cache_synced_before_the_allocation_is_read_allocated(events_of):
    events_of({"GE": GE_EVENTS})
    log = [GE_LOG[0]]
    hold = {"GE": {"q": 10, "avg": 100.0, "sector": "Industrials"}}       # 원가 배분 전 재생 결과
    v = sp.view(hold, "US", trade_log=log)
    assert v.fixed == ["GE"]
    assert v.holdings["GE"]["q"] == 10 and v.holdings["GE"]["avg"] == pytest.approx(80.0)
    assert v.spinoffs_applied() == {"GE": [{"date": "2024-04-02", "factor": 0.8}]}
    assert cl.reconciliation_records(log, hold, "US", "2026-12-04", splits=v.info) == []


def test_a_cache_with_a_later_split_but_no_allocation_is_stale(events_of):
    """스핀오프 뒤에 분할이 난 종목 — 예전 캐시는 분할은 알고 원가 배분은 모른다 (분할 k=전부 · 스핀오프 m=0)."""
    events_of({"GE": [{"date": "2023-01-04", "ratio": 1.25, "spinoff": True},
                      {"date": "2024-06-10", "ratio": 2.0}]})
    log = [_t(1, "2022-06-01", "GE", "ADD", 10, 100.0)]
    hold = {"GE": {"q": 20, "avg": 50.0}}
    v = sp.view(hold, "US", trade_log=log)
    assert v.fixed == ["GE"] and v.holdings["GE"]["avg"] == pytest.approx(40.0)
    assert cl.reconciliation_records(log, hold, "US", "2026-12-04", splits=v.info) == []


def test_view_loads_the_log_when_a_holding_has_a_spin_off(events_of):
    events_of({"GE": GE_EVENTS[1:]})
    calls = []
    sp.view({"GE": {"q": 10, "avg": 100.0}}, "US", load_trade_log=lambda: calls.append(1) or [GE_LOG[0]])
    assert calls == [1]


# ── ⑥ 그날 종가 ─────────────────────────────────────────────────────────────────

def test_close_on_gives_the_real_price_before_a_spin_off(events_of, monkeypatch):
    from backend.services import close_on as co
    from backend.services import market_calendar as mcal
    events_of({"GE": [{"date": "2021-08-02", "ratio": 0.125},
                      {"date": "2024-04-02", "ratio": 6269 / 5000, "spinoff": True}]})
    keys = []

    def cached(sym, day, today, now=None, split_epoch=""):
        keys.append(split_epoch)
        return {"date_used": day.isoformat(), "close": {"2024-03-28": 139.99, "2024-04-02": 136.47}[day.isoformat()]}
    monkeypatch.setattr(co, "_cached_close", cached)
    now = datetime(2026, 12, 2, 11, tzinfo=mcal.ET)
    out = co.close_on("GE", date(2024, 3, 28), now=now)
    assert out["close"] == 175.52, "FMP non-split-adjusted 2024-03-28 실제 종가"
    assert out["close_split_adjusted"] == 139.99
    assert out["split_ratio"] == pytest.approx(6269 / 5000)
    assert co.close_on("GE", date(2024, 4, 2), now=now)["close"] == 136.47, "스핀오프일은 이미 새 가격"
    assert set(keys) == {"2024-04-02"}, "캐시 키에 마지막 사건일 — 새 스핀오프 뒤 옛 값을 쓰지 않는다"


# ── ⑦ 스핀오프 없는 종목 · 일정 재생 ─────────────────────────────────────────────

def test_a_ticker_without_spin_offs_is_unchanged(events_of):
    events_of({"GE": GE_EVENTS})
    log = [_t(1, "2024-03-27", "AAPL", "ADD", 3, 170.0), _t(2, "2024-04-03", "AAPL", "SOLD", 1, 172.0)]
    frame = _frame({d: {"AAPL": 170.0 + k} for k, d in enumerate(GE_FRAME)})
    adj = _info().adjust(log)
    assert all("spinoffs" not in r for r in adj)
    st = cl.replay_ledger(adj, "US")
    assert all("factor" not in r for r in st.schedule)
    a, b = hr.build_book(adj, frame, "US"), hr.build_book(log, frame, "US")
    assert hr.curve_points(a, holdings=True) == hr.curve_points(b, holdings=True)
    assert a.daily_return == b.daily_return and a.spinoffs == []


def test_replaying_the_schedule_again_does_not_double_the_allocation(events_of):
    """1DAY·브리핑은 `effective_trade_log` 를 잘라 다시 재생한다 — 사건이 한 번만 들어가야 한다."""
    events_of({"GE": GE_EVENTS})
    adj = _info().adjust(GE_LOG + [_t(3, "2024-03-29", "GE", "ADD", 1, 100.0)])
    sched = cl.effective_trade_log(adj, "US")
    assert sum(1 for r in sched if r["type"] == "SPINOFF") == 1
    again = cl.replay_ledger([r for r in sched if r["date"] <= "2024-04-03"], "US")
    assert again.positions["GE"].cost == pytest.approx(11 * 100 * 0.8)

