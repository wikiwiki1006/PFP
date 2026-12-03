"""
주식 분할 전 거래의 자동 환산 (운영자 결정 2026-12-04) — services/splits.py.

증권사 원장대로 'NVDA 10주 @ $830.41, 2024-05-01' 을 넣으면 장부가 그 거래를 분할 반영 단위(100주 @
$83.041)로 재생한다. 기록은 입력 그대로 남는다. 손으로 계산한 값과 대조한다:

  ① 분할 전 매수(원장 단위) → 분할 → 분할 후 추가 매수 → 일부 매도 → 곡선 · 평단 · 실현 손익
  ② 역분할(병합 1:8)
  ③ 분할일 당일·전날·주말의 거래 경계 (분할일 = ex-date, 그날 거래는 새 단위)
  ④ 분할 이력 출처 실패 — 환산 없이 계산하고 응답이 밝힌다 · 그날 종가는 503 · 예비 사본
  ⑤ 한국 액면분할 + 무상증자 (에코프로 5:1 · 1.02)
  ⑥ holdings 캐시가 예전 분할 기준일 때 — 읽기는 지금 단위, 정합화는 정정을 만들지 않는다
  ⑦ 출처 해석 — FMP 스핀오프 제외 · yfinance 한국 비율 그대로 · 예고된 분할은 아직 없다
  ⑧ 쓰기 경로(가짜 저장소 — 실DB 흐름은 슬롯 7 서버로 scen-split 계정에서 확인했다) — 분할 전 매수보다
     많은 분할 후 매도가 통과하고 holdings 가 지금 단위 · 낡은 캐시는 정정 없이 다시 쓰인다
  ⑨ 그날 종가 자동 입력 — 분할 전 날짜는 그날 실제 가격 (증권사 원장 가격과 10% 이내)

네트워크 없이 잰다. conftest 가 `splits.histories` 를 '분할 없음' 으로 바꿔 두므로 여기서는 자기 대역으로
다시 바꾼다. 원래 `histories` 는 import 시점에 잡아 둔다.
"""
from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import HTTPException

from backend.services import cash_ledger as cl
from backend.services import holdings_returns as hr
from backend.services import splits as sp
from backend.services.splits import histories as _real_histories

NVDA_SPLITS = [{"date": "2021-07-20", "ratio": 4.0}, {"date": "2024-06-10", "ratio": 10.0}]
ECOPRO_SPLITS = [{"date": "2021-05-28", "ratio": 0.830153}, {"date": "2024-04-25", "ratio": 5.0},
                 {"date": "2025-02-27", "ratio": 1.02}]
GE_SPLITS = [{"date": "2021-08-02", "ratio": 0.125}]


def _fake_histories(table: dict, unavailable=()):
    """{티커: [이벤트]} → histories 대역. `unavailable` 의 티커는 '모름'."""
    def h(tickers):
        out = {}
        for t in dict.fromkeys(tickers or []):
            t = str(t).upper().strip()
            if not t:
                continue
            if t in unavailable:
                out[t] = (None, sp.STATUS_UNAVAILABLE)
            else:
                out[t] = (list(table.get(t, [])), sp.STATUS_OK)
        return out
    return h


@pytest.fixture
def splits_of(monkeypatch):
    def use(table: dict, unavailable=()):
        monkeypatch.setattr(sp, "histories", _fake_histories(table, unavailable))
    return use


def _t(i, d, ticker, typ, q, price, **kw):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price, **kw}


def _frame(rows: dict) -> pd.DataFrame:
    """{날짜: {종목: 종가}} → 프레임 (종가는 분할 반영 — 출처 그대로의 지금 단위)."""
    idx = pd.DatetimeIndex([pd.Timestamp(d) for d in rows])
    cols = sorted({c for v in rows.values() for c in v})
    return pd.DataFrame([[rows[d].get(c) for c in cols] for d in rows], index=idx, columns=cols)


# ── ① 분할 전 매수 → 분할 → 분할 후 매수 → 일부 매도 ──────────────────────────────

NVDA_LOG = [
    _t(1, "2024-05-01", "NVDA", "ADD", 10, 830.41),     # 분할 전 — 증권사 원장 그대로
    _t(2, "2024-06-10", "NVDA", "ADD", 20, 120.0),      # 분할일 당일 — 이미 새 단위
    _t(3, "2024-07-01", "NVDA", "SOLD", 30, 125.0),     # 분할 뒤 — 분할 전 매수(10주)보다 많다
]


def test_adjust_converts_pre_split_trades_and_keeps_the_originals(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    info = sp.split_info(["NVDA"], today={"NVDA": "2026-12-04"})
    adj = info.adjust(NVDA_LOG)
    assert [(r["q"], r["price"], r["split_ratio"]) for r in adj] == [
        (100.0, pytest.approx(83.041), 10.0), (20, 120.0, 1.0), (30, 125.0, 1.0)]
    assert adj[0]["q_raw"] == 10 and adj[0]["price_raw"] == 830.41
    assert adj[0]["q"] * adj[0]["price"] == pytest.approx(10 * 830.41), "원가 q × p 는 그대로다"
    assert NVDA_LOG[0]["q"] == 10 and "split_ratio" not in NVDA_LOG[0], "원본을 고쳤다"


def test_replay_in_current_units_hand_computed(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    info = sp.split_info(["NVDA"], today={"NVDA": "2026-12-04"})
    st = cl.replay_ledger(info.adjust(NVDA_LOG), "US")
    assert st.violations == [], "분할 후 30주 매도는 분할 전 10주(= 100주) 안이다"
    pos = st.positions["NVDA"]
    # 매수 원가 8,304.10 + 2,400 = 10,704.10 / 120주 → 평단 89.200833…, 30주 매도 → 90주 · 원가 8,028.075
    assert pos.qty == pytest.approx(90.0)
    assert pos.cost == pytest.approx(10_704.10 * 90 / 120)
    assert pos.avg == pytest.approx(10_704.10 / 120)
    r = __import__("backend.services.portfolio_calculator", fromlist=["x"]).realized_pnl_from_log(
        info.adjust(NVDA_LOG))
    assert r.pnl == pytest.approx(round(30 * 125.0 - 30 * 10_704.10 / 120, 2))   # 1,073.98
    # 환산 없이 재생하면(예전 동작) 10 + 20 − 30 = 0주 — 실제로는 90주를 갖고 있다
    assert cl.replay_ledger(NVDA_LOG, "US").held() == {}


def test_curve_points_and_markers_hand_computed(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    info = sp.split_info(["NVDA"], today={"NVDA": "2026-12-04"})
    frame = _frame({"2024-05-01": {"NVDA": 83.04}, "2024-05-02": {"NVDA": 85.0},
                    "2024-06-07": {"NVDA": 120.89}, "2024-06-10": {"NVDA": 121.79},
                    "2024-07-01": {"NVDA": 124.0}, "2024-07-02": {"NVDA": 126.0}})
    book = hr.build_book(info.adjust(NVDA_LOG), frame, "US")
    pts = {p["date"]: p for p in hr.curve_points(book)}
    # 매수일: 100주 × 83.04 = 8,304.00 vs 원가 8,304.10 → −0.0012% (환산이 없으면 −90%)
    assert pts["2024-05-01"]["market_value"] == 8304.0
    assert pts["2024-05-01"]["return_pct"] == pytest.approx((8304.0 / 8304.1 - 1) * 100, abs=1e-4)
    # 분할일 매수 뒤: 120주 × 121.79 = 14,614.80 vs 10,704.10
    assert pts["2024-06-10"]["market_value"] == pytest.approx(120 * 121.79)
    assert pts["2024-06-10"]["return_pct"] == pytest.approx((120 * 121.79 / 10_704.10 - 1) * 100, abs=1e-4)
    # 매도 뒤: 90주 × 124 = 11,160 vs 8,028.075
    assert pts["2024-07-01"]["cost_basis"] == pytest.approx(8028.08, abs=0.01)
    assert pts["2024-07-02"]["market_value"] == pytest.approx(90 * 126.0)
    # 분할일 전후 r_t: 금요일 100주 × 120.89 → 월요일 121.79 (가격은 이미 분할 반영 — 점프 없음)
    i = book.dates.index("2024-06-10")
    want = (100 * (121.79 - 120.89) + 20 * (121.79 - 120.0)) / (100 * 120.89 + 20 * 120.0)
    assert book.daily_return[i] == pytest.approx(want)

    m = hr.trade_markers(book, {"NVDA": "NVIDIA"})
    buy, _, sell = m
    assert (buy["qty"], buy["price"], buy["amount"]) == (10, 830.41, 8304.1), "표식은 입력 그대로"
    assert (buy["split_ratio"], buy["qty_adjusted"]) == (10.0, 100.0)
    assert buy["price_adjusted"] == pytest.approx(83.041)
    assert (sell["qty"], sell["price"], sell["split_ratio"]) == (30, 125.0, 1.0)
    assert sell["realized_pnl"] == pytest.approx(30 * 125.0 - 30 * 10_704.10 / 120, abs=0.01)
    assert sell["realized_pct"] == pytest.approx((125.0 / (10_704.10 / 120) - 1) * 100, abs=1e-3)


# ── ② 역분할 ──────────────────────────────────────────────────────────────────

def test_reverse_split_shrinks_the_quantity_and_raises_the_unit_cost(splits_of):
    splits_of({"GE": GE_SPLITS})
    info = sp.split_info(["GE"], today={"GE": "2026-12-04"})
    log = [_t(1, "2021-07-01", "GE", "ADD", 80, 12.5),        # 병합 전 80주 @ 12.5 → 10주 @ 100
           _t(2, "2021-09-01", "GE", "SOLD", 5, 110.0)]
    adj = info.adjust(log)
    assert (adj[0]["q"], adj[0]["price"], adj[0]["split_ratio"]) == (10.0, 100.0, 0.125)
    st = cl.replay_ledger(adj, "US")
    assert st.positions["GE"].qty == pytest.approx(5.0)
    assert st.positions["GE"].avg == pytest.approx(100.0)
    from backend.services.portfolio_calculator import realized_pnl_from_log
    assert realized_pnl_from_log(adj).pnl == pytest.approx(50.0)          # (110 − 100) × 5
    # 병합 뒤 10주를 넘게 팔면 위반이다 (원본 80주로 읽으면 통과해 버린다)
    over = info.adjust(log + [_t(3, "2021-09-02", "GE", "SOLD", 6, 110.0)])
    assert [v.ticker for v in cl.replay_ledger(over, "US").violations] == ["GE"]


# ── ③ 분할일 경계 ─────────────────────────────────────────────────────────────

def test_the_ex_date_is_already_new_units_and_the_weekend_before_is_old(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    info = sp.split_info(["NVDA"], today={"NVDA": "2026-12-04"})
    assert info.ratio_after("NVDA", "2024-06-07") == 10.0      # 금요일 — 분할 전
    assert info.ratio_after("NVDA", "2024-06-08") == 10.0      # 토요일 — 아직 새 단위로 거래된 적 없다
    assert info.ratio_after("NVDA", "2024-06-10") == 1.0       # 분할일(ex-date) — 새 단위
    assert info.ratio_after("NVDA", "2021-07-19") == 40.0      # 두 분할 모두 뒤
    assert info.ratio_after("NVDA", "2021-07-20") == 10.0


def test_a_split_and_trades_on_the_same_day(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    info = sp.split_info(["NVDA"], today={"NVDA": "2026-12-04"})
    log = [_t(1, "2024-06-07", "NVDA", "ADD", 2, 1208.88),     # 전날 — 옛 단위
           _t(2, "2024-06-10", "NVDA", "ADD", 5, 121.79),      # 분할일 — 새 단위
           _t(3, "2024-06-10", "NVDA", "SOLD", 20, 122.0)]     # 분할일에 25주 중 20주 매도
    st = cl.replay_ledger(info.adjust(log), "US")
    assert st.violations == []
    assert st.positions["NVDA"].qty == pytest.approx(5.0)
    assert st.positions["NVDA"].cost == pytest.approx((2 * 1208.88 + 5 * 121.79) * 5 / 25)


def test_a_future_split_is_not_applied(splits_of):
    splits_of({"ABC": [{"date": "2027-01-15", "ratio": 2.0}]})
    info = sp.split_info(["ABC"], today={"ABC": "2026-12-04"})
    assert info.events_of("ABC") == []
    assert info.adjust([_t(1, "2026-11-02", "ABC", "ADD", 3, 50.0)])[0]["q"] == 3


def test_adjust_rows_keep_the_cost_change_of_an_adjust(splits_of):
    """✎ 정정(ADJUST)의 price 는 원가 합계의 변화 — 수량만 환산한다."""
    splits_of({"NVDA": NVDA_SPLITS})
    info = sp.split_info(["NVDA"], today={"NVDA": "2026-12-04"})
    adj = info.adjust([_t(1, "2024-05-01", "NVDA", "ADD", 10, 830.41),
                       _t(2, "2024-05-02", "NVDA", "ADJUST", 2, 1700.0)])
    assert (adj[1]["q"], adj[1]["price"]) == (20.0, 1700.0)
    pos = cl.replay_ledger(adj, "US").positions["NVDA"]
    assert pos.qty == pytest.approx(120.0) and pos.cost == pytest.approx(8304.1 + 1700.0)
    assert sp.trade_fields(adj[1])["price_adjusted"] is None


# ── ④ 출처 실패 ───────────────────────────────────────────────────────────────

def test_unknown_history_is_computed_without_conversion_and_said_so(splits_of):
    splits_of({}, unavailable={"NVDA"})
    v = sp.view({"NVDA": {"q": 10, "avg": 830.41, "sector": "Technology"}}, "US",
                trade_log=[NVDA_LOG[0]])
    assert v.unavailable == ["NVDA"]
    assert v.trades[0]["q"] == 10 and v.trades[0]["split_ratio"] == 1.0
    assert v.holdings["NVDA"]["q"] == 10, "모르면 캐시를 건드리지 않는다"
    assert sp.trade_fields(v.trades[0], v.info)["split_checked"] is False


@pytest.fixture
def memory_only_cache(monkeypatch):
    """공용 캐시를 프로세스 메모리로만 — 시험 값이 개발 DB 의 common_cache 에 남지 않게."""
    from backend.db import market_cache as mc
    from backend.services import market_data as md
    monkeypatch.setattr(mc, "get_common_entries", lambda keys: None)
    monkeypatch.setattr(mc, "save_common", lambda *a, **k: None)
    monkeypatch.setattr(mc, "save_common_many", lambda rows: False)
    monkeypatch.setattr(mc, "try_lease", lambda *a, **k: None)
    monkeypatch.setattr(mc, "try_lease_many", lambda *a, **k: None)
    monkeypatch.setattr(mc, "release_lease", lambda *a, **k: None)
    monkeypatch.setattr(mc, "release_leases", lambda *a, **k: None, raising=False)
    md._cache.clear()
    yield
    md._cache.clear()


def test_real_histories_falls_back_to_the_backup_then_says_unknown(monkeypatch, memory_only_cache):
    monkeypatch.setattr(sp, "histories", _real_histories)
    calls = {"n": 0}

    def ok(t):
        calls["n"] += 1
        from backend.services import shared_cache
        val = {"src": "fmp", "events": [{"date": "2024-06-10", "ratio": 10.0}], "skipped": []}
        shared_cache.store(sp._key(t, sp._BACKUP_KEY), val, ttl=sp._BACKUP_TTL)
        return val
    monkeypatch.setattr(sp, "_fetch", ok)
    assert sp.histories(["ZSPLT"])["ZSPLT"] == ([{"date": "2024-06-10", "ratio": 10.0}], "ok")

    # 본 캐시가 사라지고 출처가 막혔다 → 예비 사본
    from backend.services import shared_cache
    shared_cache.forget(sp._key("ZSPLT"))
    monkeypatch.setattr(sp, "_fetch", lambda t: None)
    evs, st = sp.histories(["ZSPLT"])["ZSPLT"]
    assert st == sp.STATUS_STALE and evs[0]["ratio"] == 10.0

    # 예비 사본도 없는 종목 → 모름 ('분할 없음' 이 아니다)
    assert sp.histories(["ZNONE"])["ZNONE"] == (None, sp.STATUS_UNAVAILABLE)
    # 지수·환율은 분할이 없는 종류 — 조회하지 않는다
    assert sp.histories(["^GSPC"])["^GSPC"] == ([], sp.STATUS_NOT_APPLICABLE)


def test_close_on_is_503_for_a_past_day_when_the_history_is_unknown(splits_of, monkeypatch):
    from backend.services import close_on as co
    from backend.services import market_calendar as mcal
    splits_of({}, unavailable={"NVDA"})
    monkeypatch.setattr(co, "_cached_close", lambda *a, **k: pytest.fail("단위를 모르는 값을 받았다"))
    with pytest.raises(co.CloseOnError) as e:
        co.close_on("NVDA", date(2024, 5, 1), now=datetime(2026, 12, 2, 11, tzinfo=mcal.ET))
    assert e.value.status == 503 and "분할" in e.value.message


def test_a_write_with_an_unknown_history_says_so(splits_of, monkeypatch):
    """쓰기는 막지 않는다 — 기록은 단위와 무관하게 맞다. 응답이 밝힌다."""
    from backend.models.portfolio import AddTradeRequest
    from backend.routers import portfolio as prt
    splits_of({}, unavailable={"NVDA"})
    state = {"holdings": {}, "log": []}
    _fake_repo(monkeypatch, prt, state)
    out = prt._add_trade_locked(AddTradeRequest(ticker="NVDA", type="ADD", q=10, price=830.41,
                                                date="2024-05-01"), "u", "US")
    assert out["split_unavailable"] == ["NVDA"]
    assert state["holdings"]["NVDA"]["q"] == 10


def test_reconciliation_does_not_judge_a_ticker_with_an_unknown_history(splits_of):
    """캐시는 지난 쓰기에서 환산된 값(100주)인데 지금은 이력을 모른다 — 환산 없는 재생(10주)과의 차이를
    정정 거래로 남기면 이력을 다시 알게 됐을 때 190주가 된다. 판단하지 않는다."""
    splits_of({}, unavailable={"NVDA"})
    info = sp.split_info(["NVDA"])
    hold = {"NVDA": {"q": 100, "avg": 83.041}}
    assert cl.reconciliation_records([NVDA_LOG[0]], hold, "US", "2026-12-04", splits=info) == []


# ── ⑤ 한국 액면분할 + 무상증자 ─────────────────────────────────────────────────

def test_kr_face_split_then_bonus_issue_hand_computed(splits_of):
    splits_of({"086520.KQ": ECOPRO_SPLITS})
    info = sp.split_info(["086520.KQ"], today={"086520.KQ": "2026-12-04"})
    log = [_t(1, "2024-03-04", "086520.KQ", "ADD", 50, 517_000.0),   # 분할 전 50주
           _t(2, "2024-06-03", "086520.KQ", "SOLD", 50, 100_000.0)]  # 5:1 뒤 250주 중 50주
    adj = info.adjust(log)
    assert adj[0]["split_ratio"] == pytest.approx(5.1) and adj[0]["q"] == pytest.approx(255.0)
    assert adj[1]["split_ratio"] == pytest.approx(1.02) and adj[1]["q"] == pytest.approx(51.0)
    st = cl.replay_ledger(adj, "KR")
    pos = st.positions["086520.KQ"]
    # (250 − 50) × 1.02 = 204주, 원가 25,850,000 × 204/255 = 20,680,000
    assert pos.qty == pytest.approx(204.0)
    assert pos.cost == pytest.approx(20_680_000.0)
    from backend.services.portfolio_calculator import realized_pnl_from_log
    # 분할 뒤 평단 103,400 에서 100,000 에 50주 → −170,000 (원본 단위로 계산한 것과 같다)
    assert realized_pnl_from_log(adj).pnl == pytest.approx(-170_000.0)


# ── ⑥ holdings 캐시가 예전 분할 기준 ────────────────────────────────────────────

def test_a_cache_synced_before_the_split_is_read_in_current_units(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    log = [NVDA_LOG[0]]
    hold = {"NVDA": {"q": 10, "avg": 830.41, "sector": "Technology"}}    # 환산 전 재생 결과
    v = sp.view(hold, "US", trade_log=log)
    assert v.fixed == ["NVDA"]
    assert v.holdings["NVDA"]["q"] == 100 and v.holdings["NVDA"]["avg"] == pytest.approx(83.041)
    assert v.holdings["NVDA"]["sector"] == "Technology"
    assert hold["NVDA"]["q"] == 10, "원본 dict 를 고쳤다"
    # 정합화는 이 행에 정정 거래를 만들지 않는다 — 만들면 예전 단위를 지키는 거래가 된다
    assert cl.reconciliation_records(log, hold, "US", "2026-12-04", splits=v.info) == []


def test_a_cache_synced_between_two_splits_is_also_stale(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    log = [_t(1, "2021-01-04", "NVDA", "ADD", 1, 520.0)]
    hold = {"NVDA": {"q": 4, "avg": 130.0}}           # 첫 분할(4:1)만 알던 때의 값
    v = sp.view(hold, "US", trade_log=log)
    assert v.holdings["NVDA"]["q"] == 40 and v.holdings["NVDA"]["avg"] == pytest.approx(13.0)


def test_a_mismatch_unrelated_to_splits_is_left_to_reconciliation(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    log = [NVDA_LOG[0]]
    hold = {"NVDA": {"q": 12, "avg": 830.41}}         # 어느 분할 목록으로도 안 나오는 값
    v = sp.view(hold, "US", trade_log=log)
    assert v.fixed == [] and v.holdings["NVDA"]["q"] == 12
    recs = cl.reconciliation_records(log, hold, "US", "2026-12-04", splits=v.info)
    assert len(recs) == 1 and recs[0]["q"] == pytest.approx(12 - 100)


def test_view_reads_the_log_only_when_a_holding_has_splits(splits_of):
    splits_of({"NVDA": NVDA_SPLITS})
    calls = []
    v = sp.view({"AAPL": {"q": 1, "avg": 1.0}}, "US", load_trade_log=lambda: calls.append(1) or [])
    assert calls == [] and v.trades is None
    sp.view({"NVDA": {"q": 10, "avg": 830.41}}, "US",
            load_trade_log=lambda: calls.append(1) or [NVDA_LOG[0]])
    assert calls == [1]


# ── ⑦ 출처 해석 ───────────────────────────────────────────────────────────────

def test_fmp_rows_drop_spin_offs_and_keep_reverse_splits_and_stock_dividends(monkeypatch):
    from backend.services import fmp
    rows = [
        {"symbol": "X", "date": "2024-04-02", "numerator": 6269, "denominator": 5000, "splitType": "spin-off"},
        {"symbol": "X", "date": "2023-10-02", "numerator": 141, "denominator": 125, "splitType": "stock-split"},
        {"symbol": "X", "date": "2021-08-02", "numerator": 1, "denominator": 8, "splitType": "stock-split"},
        {"symbol": "X", "date": "2020-05-01", "numerator": 21, "denominator": 20, "splitType": "stock-dividend"},
        {"symbol": "X", "date": "2019-03-01", "numerator": 3, "denominator": 2, "splitType": "stock-split"},
    ]
    monkeypatch.setattr(fmp, "splits", lambda sym: rows)
    out = sp._fetch_fmp("X", "X")
    assert [(e["date"], e["ratio"]) for e in out["events"]] == [
        ("2019-03-01", 1.5), ("2020-05-01", 1.05), ("2021-08-02", 0.125)]
    assert {e["date"] for e in out["skipped"]} == {"2024-04-02", "2023-10-02"}


def test_fmp_failure_is_none_not_empty(monkeypatch):
    from backend.services import fmp

    def boom(sym):
        raise fmp.FMPError("timeout")
    monkeypatch.setattr(fmp, "splits", boom)
    assert sp._fetch_fmp("X", "X") is None


def test_yfinance_kr_keeps_bonus_issues_and_us_drops_spin_off_ratios(monkeypatch):
    import yfinance as yf

    def ticker(sym):
        tz = "Asia/Seoul" if sym.endswith(".KQ") else "America/New_York"
        idx = pd.DatetimeIndex(["2021-05-28", "2024-04-25", "2025-02-27", "2025-03-04"]).tz_localize(tz)
        vals = [0.830153, 5.0, 1.02, 0.0] if sym.endswith(".KQ") else [1.253, 0.125, 4.0, 0.0]
        return SimpleNamespace(history=lambda **kw: pd.DataFrame(
            {"Close": [1.0] * 4, "Stock Splits": vals}, index=idx))
    monkeypatch.setattr(yf, "Ticker", ticker)
    kr = sp._fetch_yf("086520.KQ")
    assert [(e["date"], e["ratio"]) for e in kr["events"]] == [
        ("2021-05-28", 0.830153), ("2024-04-25", 5.0), ("2025-02-27", 1.02)]
    us = sp._fetch_yf("GE")
    assert [(e["date"], e["ratio"]) for e in us["events"]] == [("2024-04-25", 0.125), ("2025-02-27", 4.0)]


def test_yfinance_empty_history_is_a_failure(monkeypatch):
    import yfinance as yf
    monkeypatch.setattr(yf, "Ticker", lambda sym: SimpleNamespace(history=lambda **kw: pd.DataFrame()))
    assert sp._fetch_yf("086520.KQ") is None


def test_split_cache_keys_carry_the_market_and_are_purged():
    from backend.services import shared_cache as sc
    assert sp._key("NVDA") == "splits:v1:US:NVDA"
    assert sp._key("086520.KQ") == "splits:v1:KR:086520.KQ"
    assert {"splits", "splits_last"} <= set(sc.SHARED_PREFIXES)


# ── ⑧ 쓰기 경로 (가짜 저장소 — 재생·검사·동기화의 흐름) ──────────────────────────

def _fake_repo(monkeypatch, prt, state):
    """routers/portfolio 의 저장소 함수를 dict 로 — 락·트랜잭션은 그대로 통과시킨다."""
    import contextlib
    nid = {"n": 0}

    def add_trade(rec, uid, market="US"):
        nid["n"] += 1
        state["log"].append({**rec, "id": nid["n"], "origin": rec.get("origin", "user")})
        return nid["n"]

    def save_holding(t, q, avg, sector="Other", uid=None, market="US"):
        state["holdings"][t] = {"q": q, "avg": avg, "sector": sector}

    def delete_holding(t, uid=None, market="US", with_trades=False):
        state["holdings"].pop(t, None)

    monkeypatch.setattr(prt, "transaction", contextlib.nullcontext)
    monkeypatch.setattr(prt, "get_holdings", lambda uid, market="US": {k: dict(v) for k, v in state["holdings"].items()})
    monkeypatch.setattr(prt, "get_trade_log", lambda uid, market="US": [dict(r) for r in state["log"]])
    monkeypatch.setattr(prt, "add_trade", add_trade)
    monkeypatch.setattr(cl, "save_holding", save_holding)
    monkeypatch.setattr(cl, "delete_holding", delete_holding)
    monkeypatch.setattr(prt, "_market_today", lambda market: date(2026, 12, 4))


def test_a_post_split_sale_larger_than_the_pre_split_buy_is_accepted(splits_of, monkeypatch):
    from backend.models.portfolio import AddTradeRequest
    from backend.routers import portfolio as prt
    splits_of({"NVDA": NVDA_SPLITS})
    state = {"holdings": {}, "log": []}
    _fake_repo(monkeypatch, prt, state)

    def trade(**kw):
        return prt._add_trade_locked(AddTradeRequest(**kw), "u", "US")
    trade(ticker="NVDA", type="ADD", q=10, price=830.41, date="2024-05-01")
    assert state["holdings"]["NVDA"]["q"] == 100, "보유 표는 지금 단위 (10주가 아니다)"
    assert state["holdings"]["NVDA"]["avg"] == pytest.approx(83.041)
    out = trade(ticker="NVDA", type="SOLD", q=30, price=125.0, date="2024-07-01")
    assert "split_unavailable" not in out
    assert state["holdings"]["NVDA"]["q"] == 70
    assert state["log"][0]["q"] == 10 and state["log"][0]["price"] == 830.41, "기록은 입력 그대로"
    # 분할 후 단위로 100주를 넘게 팔면 거부한다 (보유 ≥ 0)
    with pytest.raises(HTTPException) as e:
        trade(ticker="NVDA", type="SOLD", q=71, price=125.0, date="2024-07-02")
    assert e.value.status_code == 400


def test_a_stale_cache_is_rewritten_by_the_next_write_without_an_adjust(splits_of, monkeypatch):
    from backend.models.portfolio import AddTradeRequest
    from backend.routers import portfolio as prt
    splits_of({"NVDA": NVDA_SPLITS})
    state = {"holdings": {"NVDA": {"q": 10, "avg": 830.41, "sector": "Technology"}},
             "log": [dict(NVDA_LOG[0], origin="user")]}
    _fake_repo(monkeypatch, prt, state)
    prt._add_trade_locked(AddTradeRequest(ticker="NVDA", type="ADD", q=1, price=180.0,
                                          date="2026-12-01"), "u", "US")
    assert [r["type"] for r in state["log"]] == ["ADD", "ADD"], "정정 거래(ADJUST)를 만들었다"
    assert state["holdings"]["NVDA"]["q"] == 101


def test_get_trades_carries_the_conversion(splits_of, monkeypatch):
    from backend.routers import portfolio as prt
    splits_of({"NVDA": NVDA_SPLITS})
    monkeypatch.setattr(prt, "get_trade_log", lambda uid, market="US": [dict(r) for r in NVDA_LOG])
    rows = prt.get_trades(_auth={"uid": "u"}, market="US")
    assert (rows[0]["q"], rows[0]["price"]) == (10, 830.41), "q·price 는 입력 그대로"
    assert (rows[0]["split_ratio"], rows[0]["qty_adjusted"]) == (10.0, 100.0)
    assert rows[0]["price_adjusted"] == pytest.approx(83.041) and rows[0]["split_checked"] is True
    assert (rows[2]["split_ratio"], rows[2]["qty_adjusted"], rows[2]["price_adjusted"]) == (1.0, 30, 125.0)
    assert "q_raw" not in rows[0], "내부 필드를 내보냈다"


# ── ⑨ 그날 종가 — 분할 전 날짜는 그날 실제 가격 ─────────────────────────────────

def test_close_on_gives_the_pre_split_price_on_a_pre_split_day(splits_of, monkeypatch):
    from backend.services import close_on as co
    from backend.services import market_calendar as mcal
    splits_of({"NVDA": NVDA_SPLITS})
    keys = []

    def cached(sym, day, today, now=None, split_epoch=""):
        keys.append(split_epoch)
        return {"date_used": day.isoformat(), "close": {"2024-05-01": 83.041, "2024-06-10": 121.79,
                                                        "2024-06-08": 120.888}[day.isoformat()]}
    monkeypatch.setattr(co, "_cached_close", cached)
    now = datetime(2026, 12, 2, 11, tzinfo=mcal.ET)
    out = co.close_on("NVDA", date(2024, 5, 1), now=now)
    assert out["close"] == 830.41 and out["split_ratio"] == 10.0 and out["close_split_adjusted"] == 83.04
    # 증권사 원장 가격과 비교 — 화면의 10% 확인창(priceDeviation)이 뜨지 않는다
    assert abs(830.41 / out["close"] - 1) < 0.10
    assert co.close_on("NVDA", date(2024, 6, 10), now=now)["close"] == 121.79   # 분할일은 새 단위
    sat = co.close_on("NVDA", date(2024, 6, 8), now=now)                        # 토요일 → 금요일 종가, 옛 단위
    assert sat["close"] == 1208.88 and sat["split_ratio"] == 10.0
    assert set(keys) == {"2024-06-10"}, "캐시 키에 마지막 분할일이 들어가야 새 분할 뒤 옛 값을 안 쓴다"


def test_close_on_kr_bonus_issue_is_whole_won(splits_of, monkeypatch):
    from backend.services import close_on as co
    from backend.services import market_calendar as mcal
    splits_of({"086520.KQ": ECOPRO_SPLITS})
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: frozenset())
    monkeypatch.setattr(co, "_cached_close",
                        lambda sym, day, today, now=None, split_epoch="": {"date_used": "2024-03-04",
                                                                           "close": 101_372.546875})
    out = co.close_on("086520.KQ", date(2024, 3, 4), now=datetime(2026, 12, 2, 17, tzinfo=mcal.KST))
    assert out["close"] == 517_000 and out["split_ratio"] == pytest.approx(5.1)
