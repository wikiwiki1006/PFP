"""
종목 상세 — 체결가 봉 잇기의 분할 가드 · 52주 경고 줄이기 (2026-11 검토 후속).

1) `_traded_bars` 는 6시간 공용 캐시의 미조정 1년치를 수정주가 캔들에 잇는다. 분할 당일 한쪽만
   분할이 반영돼 있으면 하루 등락이 −90%, 52주 고저가 두 기준(1010 / 100)으로 섞였다 (검토 재현,
   10:1 분할). 겹치는 날의 비율이 분할 모양으로 뛰면 잇지 않는다 — 받지 못한 것과 같게.
   배당(비율이 1 이하로 작게 바뀜)은 그대로 잇는다.
2) `_with_traded_s52w` 는 미조정 봉이 없을 때 **요청마다** 경고를 남겼다 (덧씌우기 경로는 매
   요청 온다). 종목마다 한 시간에 한 번, 덮은 수를 붙여서.

네트워크·DB 없이 잰다.
"""
from __future__ import annotations

import logging

import pandas as pd
import pytest

from backend.routers import ticker as tr


def _year(end: str = "2026-11-25", close: float = 1000.0) -> pd.DataFrame:
    idx = pd.bdate_range("2025-11-20", end)
    return pd.DataFrame({"High": close * 1.01, "Low": close * 0.99, "Close": close}, index=idx)


def _rows(closes: dict) -> list[dict]:
    return [{"date": d, "high": c * 1.01, "low": c * 0.99, "close": c} for d, c in closes.items()]


@pytest.fixture(autouse=True)
def _fresh_throttle(monkeypatch):
    monkeypatch.setattr(tr, "_warn_last", {})


# ── 1) 분할 가드 ──────────────────────────────────────────────────────────────

def test_stale_pre_split_year_is_not_joined_onto_split_adjusted_candles(monkeypatch):
    """캔들은 10:1 분할을 반영했고(100), 캐시된 1년치는 분할 전(1000) — 섞지 않는다."""
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: _year(close=1000.0))
    rows = _rows({"2026-11-24": 100.0, "2026-11-25": 100.5, "2026-11-26": 101.0})
    assert tr._traded_bars("NVDA", rows, True) is None
    # 그러면 헤더는 수정 종가로 잰다 (예전 동작) — −90% 가 아니다
    tail = tr._traded_tail(None, [("2026-11-25", 100.5), ("2026-11-26", 101.0)])
    assert tail == [("2026-11-25", 100.5), ("2026-11-26", 101.0)]
    perf = tr._with_traded_s52w({"s52w_high": 105.0, "s52w_low": 90.0}, None, "NVDA")
    assert perf["s52w_basis"] == "adjusted_close" and perf["s52w_high"] == 105.0


def test_split_applied_to_part_of_the_overlap_is_caught_by_the_jump(monkeypatch):
    """1년치가 분할을 중간까지만 반영했다 — 비율이 이웃한 날 사이에서 10배 뛴다."""
    frame = _year(close=100.0)
    frame.loc[frame.index < pd.Timestamp("2026-11-24"), "Close"] = 1000.0
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: frame)
    rows = _rows({"2026-11-20": 99.0, "2026-11-23": 99.5, "2026-11-24": 100.0, "2026-11-25": 100.5})
    assert tr._split_mismatch(frame, rows, True) is True
    assert tr._traded_bars("NVDA", rows, True) is None


def test_reverse_split_on_one_side_is_caught_by_the_level(monkeypatch):
    """1:10 역분할을 캔들만 반영 — 수정주가가 미조정보다 높을 수는 없다."""
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: _year(close=10.0))
    rows = _rows({"2026-11-24": 100.0, "2026-11-25": 100.0, "2026-11-26": 101.0})
    assert tr._traded_bars("XYZ", rows, True) is None


def test_dividend_ratio_is_not_a_split(monkeypatch):
    """배당 반영 수정주가는 미조정보다 조금 낮다 (배당락 전날까지) — 그대로 잇는다."""
    frame = _year(close=100.0)
    frame.loc[pd.Timestamp("2026-11-25"), "Close"] = 102.0
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: frame)
    rows = _rows({"2026-11-20": 97.0, "2026-11-24": 97.5, "2026-11-25": 100.5, "2026-11-26": 103.0})
    assert tr._split_mismatch(frame, rows, True) is False
    bars = tr._traded_bars("AAPL", rows, True)
    assert bars is not None
    assert tr._traded_tail(bars, []) == [("2026-11-25", 102.0), ("2026-11-26", 103.0)]


def test_traded_candles_skip_a_year_that_disagrees_on_shared_days(monkeypatch):
    """체결가 캔들(한국 등): 1년치가 겹치는 날에 다르면 앞쪽을 잇지 않고 캔들만 쓴다 (액면분할 당일)."""
    frame = _year(end="2026-11-26", close=2_500_000.0)          # 50:1 액면분할 전 값
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: frame)
    rows = _rows({"2026-11-25": 50_000.0, "2026-11-26": 50_500.0, "2026-11-27": 51_000.0})
    assert tr._traded_bars("005930.KS", rows, False) == rows

    ok = _year(end="2026-11-26", close=50_500.0)
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: ok)
    rows2 = _rows({"2026-11-26": 50_500.0, "2026-11-27": 51_000.0})
    bars = tr._traded_bars("005930.KS", rows2, False)
    assert bars[-2:] == rows2 and len(bars) > len(rows2)


def test_split_skip_logs_once_per_symbol(monkeypatch, caplog):
    monkeypatch.setattr(tr, "_raw_year_bars", lambda sym: _year(close=1000.0))
    rows = _rows({"2026-11-24": 100.0, "2026-11-25": 100.5})
    with caplog.at_level(logging.WARNING, logger=tr.logger.name):
        for _ in range(5):
            tr._traded_bars("NVDA", rows, True)
    assert sum("분할" in r.getMessage() for r in caplog.records) == 1


# ── 2) 52주 경고 줄이기 ───────────────────────────────────────────────────────

def test_s52w_fallback_warning_is_rate_limited_per_symbol(monkeypatch, caplog):
    perf = {"s52w_high": 1.0, "s52w_low": 0.5}
    with caplog.at_level(logging.WARNING, logger=tr.logger.name):
        for _ in range(20):
            assert tr._with_traded_s52w(perf, None, "AAPL")["s52w_basis"] == "adjusted_close"
        tr._with_traded_s52w(perf, None, "MSFT")
    msgs = [r.getMessage() for r in caplog.records if "52주 고저" in r.getMessage()]
    assert len(msgs) == 2
    assert any("AAPL" in m for m in msgs) and any("MSFT" in m for m in msgs)


def test_s52w_warning_returns_after_the_interval_with_the_skipped_count(monkeypatch, caplog):
    clock = [1_000.0]
    import time as _time
    monkeypatch.setattr(_time, "time", lambda: clock[0])
    perf = {"s52w_high": 1.0, "s52w_low": 0.5}
    with caplog.at_level(logging.WARNING, logger=tr.logger.name):
        for _ in range(3):
            tr._with_traded_s52w(perf, None, "AAPL")
        clock[0] += tr._WARN_EVERY_SEC + 1
        tr._with_traded_s52w(perf, None, "AAPL")
    msgs = [r.getMessage() for r in caplog.records if "52주 고저" in r.getMessage()]
    assert len(msgs) == 2
    assert "2번 더" in msgs[1]
