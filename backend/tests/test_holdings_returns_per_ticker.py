"""
종목별 툴팁 값 (운영자 요청 2026-12-04 — "그래프에 마우스를 대면 그날·그 기간의 종목별 수익률도") —
`holdings_returns.curve_points(holdings=True)` · `period_tickers`. 손 계산과 대조한다.

  · 곡선 점의 종목별 평가액·원가 합 = 점의 평가액·원가, 종목 평가손익률 = 그 종목 평가액 ÷ 원가 − 1
  · 기간 막대의 종목별 시간가중 수익률 — 매매 없이 들고만 있으면 가격 수익률, 기간 중 매수·매도는
    체결가부터·체결가까지, 일부 기간만 보유한 표지, 종목 기여도의 합 = 막대 값
  · 시세 없는 종목 (원가 평가 · 수익률 null) · 분할 환산 종목

DB·네트워크 없이 잰다.
"""
from __future__ import annotations

from datetime import date
from unittest import mock

import pandas as pd
import pytest

from backend.services import holdings_returns as hr
from backend.services import portfolio_calculator as pc
from backend.services import splits as sp


@pytest.fixture(autouse=True)
def _no_session_trim():
    with mock.patch.object(pc, "_trim_to_session", lambda df, market="US": df):
        yield


def _t(i, d, ticker, typ, q, price, origin="user"):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": origin}


# ── 두 종목: 처음 매수 → MSFT 추가 매수 → AAPL 전량 매도 → AAPL 재매수 ────────────────
#
#            10-30  11-02  11-03  11-04  11-05  11-06  11-09  11-10
#   AAPL      100    102    104    103    105    110    108    112
#   MSFT       50     51     49     50     52     53     55     54
#   거래    AAPL 10@100          MSFT 10   AAPL 매도       AAPL 5
#           MSFT 20@50           @49.5     10@106          @107

_DAYS = ["2026-10-30", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06",
         "2026-11-09", "2026-11-10"]
_FRAME = pd.DataFrame({"AAPL": [100, 102, 104, 103, 105, 110, 108, 112],
                       "MSFT": [50, 51, 49, 50, 52, 53, 55, 54],
                       "^GSPC": [1000, 1010, 1000, 1005, 1020, 1030, 1025, 1040]},
                      index=pd.DatetimeIndex(_DAYS), dtype=float)
_LOG = [_t(1, "2026-10-30", "AAPL", "ADD", 10, 100.0),
        _t(2, "2026-10-30", "MSFT", "ADD", 20, 50.0),
        _t(3, "2026-11-04", "MSFT", "ADD", 10, 49.5),
        _t(4, "2026-11-05", "AAPL", "SOLD", 10, 106.0),
        _t(5, "2026-11-09", "AAPL", "ADD", 5, 107.0)]


def _book():
    return hr.build_book(_LOG, _FRAME, "US", benchmarks=["^GSPC"])


def test_each_points_holdings_add_up_to_the_point():
    book = _book()
    assert hr.curve_tickers(book) == ["AAPL", "MSFT"]
    pts = {p["date"]: p for p in hr.curve_points(book, holdings=True)}
    # 11-04: AAPL 10 × 103 = 1,030 (원가 1,000) · MSFT 30 × 50 = 1,500 (원가 1,000 + 495) — 평가액 큰 순
    assert pts["2026-11-04"]["holdings"] == [
        [1, 1500.0, 1495.0, pytest.approx((1500 / 1495 - 1) * 100, abs=1e-4)],
        [0, 1030.0, 1000.0, 3.0]]
    # 11-06: AAPL 은 다 팔았다 — MSFT 30 × 53
    assert pts["2026-11-06"]["holdings"] == [[1, 1590.0, 1495.0,
                                              pytest.approx((1590 / 1495 - 1) * 100, abs=1e-4)]]
    # 11-09: 재매수 AAPL 5 × 108 = 540 (원가 535)
    assert pts["2026-11-09"]["holdings"][1] == [0, 540.0, 535.0,
                                                pytest.approx((540 / 535 - 1) * 100, abs=1e-4)]
    for p in pts.values():
        assert sum(h[1] for h in p["holdings"]) == pytest.approx(p["market_value"], abs=0.02)
        assert sum(h[2] for h in p["holdings"]) == pytest.approx(p["cost_basis"], abs=0.02)
    # 압축하지 않은 점은 예전 모양 그대로
    assert "holdings" not in hr.curve_points(book)[0]


def test_weekly_per_ticker_returns_hand_computed():
    bars = hr.period_returns(_book(), "1w", date(2026, 11, 10), ["^GSPC"],
                             names={"AAPL": "Apple", "MSFT": "Microsoft"})
    assert [b["label"] for b in bars] == ["10/26 주", "11/02 주", "11/09 주"]
    first, mid, last = ({x["ticker"]: x for x in b["tickers"]} for b in bars)

    # 10-30 종가에 샀다 — 체결가 = 종가라 둘 다 0%, 첫 기간은 첫 거래 세션부터라 '일부' 가 아니다
    assert first["AAPL"]["pct"] == 0.0 and first["MSFT"]["pct"] == 0.0
    assert not first["AAPL"]["partial_hold"] and not first["MSFT"]["partial_hold"]

    # 11/02 주 — AAPL: 102/100 · 104/102 · 103/104 · 매도일 (106 − 103)/103 → 106/100 − 1 = 6%,
    # 11-06 엔 없었다 → 일부 기간
    assert mid["AAPL"]["pct"] == pytest.approx(6.0, abs=1e-4)
    assert mid["AAPL"]["partial_hold"] is True and mid["AAPL"]["name"] == "Apple"
    # MSFT: 51/50 · 49/51 · 11-04 [20 × (50 − 49) + 10 × (50 − 49.5)] ÷ (20 × 49 + 10 × 49.5) · 52/50 · 53/52
    want = (51 / 50) * (49 / 51) * (1 + 25 / 1475) * (52 / 50) * (53 / 52) - 1
    assert mid["MSFT"]["pct"] == pytest.approx(want * 100, abs=1e-4)
    assert mid["MSFT"]["partial_hold"] is False
    assert [x["ticker"] for x in bars[1]["tickers"]] == ["AAPL", "MSFT"], "수익률 큰 순"

    # 11/09 주 — MSFT 는 매매 없이 들고만 있었다: 가격 수익률 54/53 − 1 그대로
    assert last["MSFT"]["pct"] == pytest.approx((54 / 53 - 1) * 100, abs=1e-4)
    # AAPL 은 11-09 에 107 에 다시 사서 108 → 112: 112/107 − 1, 기간 첫 세션부터 참여해 '일부' 가 아니다
    assert last["AAPL"]["pct"] == pytest.approx((112 / 107 - 1) * 100, abs=1e-4)
    assert last["AAPL"]["partial_hold"] is False


def test_contributions_add_up_to_the_bar():
    for iv in hr.INTERVALS:
        for b in hr.period_returns(_book(), iv, date(2026, 11, 10), ["^GSPC"]):
            cs = [x["contribution_pct"] for x in b["tickers"]]
            assert None not in cs
            assert sum(cs) == pytest.approx(b["portfolio_pct"], abs=1e-3), (iv, b["label"])


def test_a_single_ticker_book_has_the_bar_value_as_its_ticker_value():
    """종목이 하나면 종목 시간가중 수익률 = 막대 값 (같은 r_t 다)."""
    frame = _FRAME[["AAPL", "^GSPC"]]
    log = [r for r in _LOG if r["ticker"] == "AAPL"]
    book = hr.build_book(log, frame, "US", benchmarks=["^GSPC"])
    for iv in hr.INTERVALS:
        for b in hr.period_returns(book, iv, date(2026, 11, 10), ["^GSPC"]):
            (only,) = b["tickers"]
            assert only["pct"] == pytest.approx(b["portfolio_pct"], abs=1e-4)
            assert only["contribution_pct"] == pytest.approx(b["portfolio_pct"], abs=1e-4)


def test_an_unpriced_holding_is_at_cost_with_no_return():
    frame = pd.DataFrame({"AAPL": [100.0, 110.0, 121.0]},
                         index=pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04"]))
    log = [_t(1, "2026-11-02", "AAPL", "ADD", 10, 100.0), _t(2, "2026-11-02", "ZZZZ", "ADD", 5, 20.0)]
    book = hr.build_book(log, frame, "US")
    last = hr.curve_points(book, holdings=True)[-1]
    assert hr.curve_tickers(book) == ["AAPL", "ZZZZ"]
    assert last["holdings"] == [[0, 1210.0, 1000.0, 21.0], [1, 100.0, 100.0, None]]
    (bar,) = hr.period_returns(book, "1w", date(2026, 11, 4), [])
    t = {x["ticker"]: x for x in bar["tickers"]}
    assert t["AAPL"]["pct"] == pytest.approx(21.0, abs=1e-4)
    assert t["ZZZZ"]["pct"] is None and t["ZZZZ"]["contribution_pct"] is None, "0% 로 위장했다"
    assert [x["ticker"] for x in bar["tickers"]] == ["AAPL", "ZZZZ"], "값 없음은 뒤로"


def test_a_split_ticker_is_measured_in_current_units(monkeypatch):
    """NVDA 10주 @ $830.41 (분할 전, 원장 그대로) → 10:1 분할 → 20주 @ $120 → 30주 @ $125 매도.
    환산이 빠지면 매수일 평가손익률이 −90%, 분할 달 수익률이 −90% 로 나온다."""
    monkeypatch.setattr(sp, "histories", lambda tickers: {
        "NVDA": ([{"date": "2024-06-10", "ratio": 10.0}], sp.STATUS_OK)})
    log = [_t(1, "2024-05-01", "NVDA", "ADD", 10, 830.41),
           _t(2, "2024-06-10", "NVDA", "ADD", 20, 120.0),
           _t(3, "2024-07-01", "NVDA", "SOLD", 30, 125.0)]
    info = sp.split_info(["NVDA"], today={"NVDA": "2026-12-04"})
    frame = pd.DataFrame({"NVDA": [83.04, 85.0, 120.89, 121.79, 124.0, 126.0]},
                         index=pd.to_datetime(["2024-05-01", "2024-05-02", "2024-06-07", "2024-06-10",
                                               "2024-07-01", "2024-07-02"]))
    book = hr.build_book(info.adjust(log), frame, "US")
    pts = {p["date"]: p for p in hr.curve_points(book, holdings=True)}
    assert pts["2024-05-01"]["holdings"] == [
        [0, 8304.0, 8304.1, pytest.approx((8304.0 / 8304.1 - 1) * 100, abs=1e-4)]]
    assert pts["2024-07-02"]["holdings"] == [
        [0, 11340.0, pytest.approx(8028.08, abs=0.01),
         pytest.approx((90 * 126 / (10_704.10 * 90 / 120) - 1) * 100, abs=1e-3)]]
    bars = {b["label"]: b["tickers"][0] for b in hr.period_returns(book, "1m", date(2024, 7, 2), [])}
    june = (120.89 / 85.0) * (1 + (100 * (121.79 - 120.89) + 20 * (121.79 - 120.0))
                              / (100 * 120.89 + 20 * 120.0)) - 1
    assert bars["2024.06"]["pct"] == pytest.approx(june * 100, abs=1e-4)
    july = (1 + (120 * (124 - 121.79) + 30 * (125 - 124)) / (120 * 121.79)) * (126 / 124) - 1
    assert bars["2024.07"]["pct"] == pytest.approx(july * 100, abs=1e-4)
    assert all(b["partial_hold"] is False for b in bars.values())
