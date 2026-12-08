"""
데일리 브리프 — 프레임이 기준 세션보다 뒤처진 티커는 같은 실행 안에서 받아 다시 읽는다
(`daily_report._refetch_behind`, QA 2026-11-25).

실측 (dev DB, 2026-11-25 01:20 KST = 11-24 11:20 ET, 기준 세션 11-23):
  · DB 의 SPY 는 11-20 까지였다 (마지막 기록 11-21).
  · `get_close_df` 는 그 낡은 프레임을 돌려주고 SPY 를 **백그라운드로만** 갱신했다.
  · 같은 실행 중 백그라운드가 11-23 종가(722.29)를 저장했지만(updated_at 01:19:34 KST)
    브리프는 이미 "벤치마크(S&P 500) 등락 데이터가 없어 대비 성과는 판단하지 않았습니다"
    로 나가 이력에 남았다.

여기서는 그 경로를 모킹으로 재현한다: 첫 프레임에 SPY 11-23 이 없고, 즉시 수집 뒤 DB
재조회에는 있다. 가로채는 곳: `market_data.get_close_df` · `backend.db.is_available` ·
`price_source.refresh_prices` · `market_cache.get_prices_from_db`. 시각은 `now=` 로 준다.

같은 파일에서 세션 표기의 요일(`(Mon)` → `(월)`)도 고정한다.
"""
from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from backend.services import daily_report as dr

nan = np.nan
US_H = {"AAPL": {"q": 10, "avg": 300.0, "sector": "Tech"}, "CASH": {"q": 5000.0}}
NOW = datetime.fromisoformat("2026-11-24T11:20:00-05:00")   # 장중 — 확정 세션은 11-23(월)
DATES = ["2026-11-19", "2026-11-20", "2026-11-23"]

# 첫 프레임: SPY·^TNX 만 11-23 행이 비었다 (DB 가 11-20 까지였던 상태)
STALE = {"AAPL": [349.21, 342.56, 349.08], "SPY": [715.87, 689.81, nan],
         "^VIX": [28.44, 35.89, 26.62], "^TNX": [5.04, 4.92, nan]}
# 즉시 수집 뒤 DB 재조회
FRESH = {"SPY": [715.87, 689.81, 722.29], "^TNX": [5.04, 4.92, 4.92]}


def _frame(cols: dict, dates=DATES) -> pd.DataFrame:
    return pd.DataFrame(cols, index=pd.DatetimeIndex(dates), dtype=float)


class _Seams:
    def __init__(self, monkeypatch, *, first: dict, db_after: dict | None,
                 db_available: bool = True, refresh_raises: bool = False):
        self.refresh_calls: list[list[str]] = []
        self.reread_calls: list[list[str]] = []

        def get_close_df(*a, **kw):
            return _frame(first)

        def refresh_prices(tickers, *a, **kw):
            self.refresh_calls.append(list(tickers))
            if refresh_raises:
                raise RuntimeError("FMP down")
            return {"written": 3, "fetched": len(tickers), "replaced": [], "failed": {}}

        def get_prices_from_db(tickers, period="2y", fill=True):
            self.reread_calls.append(list(tickers))
            assert fill is False, "the brief must re-read the sparse (fill=False) view"
            if db_after is None:
                return None
            return _frame({t: v for t, v in db_after.items() if t in tickers})

        monkeypatch.setattr("backend.services.market_data.get_close_df", get_close_df)
        monkeypatch.setattr("backend.db.is_available", lambda: db_available)
        monkeypatch.setattr("backend.services.price_source.refresh_prices", refresh_prices)
        monkeypatch.setattr("backend.db.market_cache.get_prices_from_db", get_prices_from_db)
        monkeypatch.setattr(dr, "_volatility_entry", lambda market: None)


def _chg(new: float, old: float) -> float:
    return round((new / old - 1) * 100, 2)


def test_a_benchmark_missing_from_the_first_frame_is_fetched_and_used(monkeypatch):
    """예전: `__SPY` 없음 → 프롬프트 'S&P 500: 데이터 없음' → 브리프가 대비 성과를 판단하지 않음."""
    seams = _Seams(monkeypatch, first=STALE, db_after=FRESH)

    out = dr._fetch_price_data(US_H, "US", now=NOW)

    assert seams.refresh_calls == [["SPY", "^TNX"]], \
        f"only the tickers behind the session should be fetched, got {seams.refresh_calls}"
    assert seams.reread_calls == [["SPY", "^TNX"]]
    assert out["__SPY"]["chg_pct"] == _chg(722.29, 689.81)
    assert out["__SPY"]["close"] == 722.29 and out["__SPY"]["prev"] == 689.81
    assert out["__TNX"]["chg_pct"] == 0.0          # 실제 보합 (4.92 → 4.92) — '없음' 과 다르다
    # 보유 종목·VIX 는 첫 프레임 그대로
    assert out["AAPL"]["chg_pct"] == _chg(349.08, 342.56)
    assert out["__VIX"]["chg_pct"] == _chg(26.62, 35.89)
    assert out["__missing"] == {}

    # 섹션 1 은 코드가 쓴다 (2026-12-08) — 다시 받은 벤치마크로 비교하고, 지표 줄에 '데이터 없음' 이 없다.
    s1 = dr.snapshot_section(out, "US", stats={"AAPL": {"vol_ratio": 1.0}}, facts={})
    assert f"S&P 500(SPY) {_chg(722.29, 689.81):+.2f}%" in s1
    assert "S&P 500(SPY) 데이터 없음" not in s1, "the brief still says the benchmark is missing"
    assert "데이터 없음" not in s1, "the snapshot still reports a missing benchmark/indicator"


def test_a_holding_behind_the_session_is_refetched_too(monkeypatch):
    """보유 종목도 같은 규칙이다 — 백그라운드 갱신을 기다리지 못해 '데이터 없음' 이 되던 자리."""
    first = {**STALE, "AAPL": [349.21, 342.56, nan], "SPY": [715.87, 689.81, 722.29],
             "^TNX": [5.04, 4.92, 4.92]}
    seams = _Seams(monkeypatch, first=first, db_after={"AAPL": [349.21, 342.56, 349.08]})

    out = dr._fetch_price_data(US_H, "US", now=NOW)

    assert seams.refresh_calls == [["AAPL"]]
    assert out["AAPL"]["chg_pct"] == _chg(349.08, 342.56)
    assert out["__missing"] == {}


def test_nothing_is_fetched_when_the_frame_already_has_the_session(monkeypatch):
    current = {**STALE, "SPY": [715.87, 689.81, 722.29], "^TNX": [5.04, 4.92, 4.92]}
    seams = _Seams(monkeypatch, first=current, db_after=FRESH)

    out = dr._fetch_price_data(US_H, "US", now=NOW)

    assert seams.refresh_calls == [] and seams.reread_calls == []
    assert out["__SPY"]["chg_pct"] == _chg(722.29, 689.81)


def test_still_missing_after_the_refetch_stays_missing_not_flat(monkeypatch):
    """출처에도 세션 종가가 아직 없으면(마감 직후 등) 그대로 '없음' — 0% 로 채우지 않는다 (§2.3)."""
    seams = _Seams(monkeypatch, first=STALE,
                   db_after={"SPY": [715.87, 689.81, nan], "^TNX": [5.04, 4.92, nan]})

    out = dr._fetch_price_data(US_H, "US", now=NOW)

    assert seams.refresh_calls == [["SPY", "^TNX"]], "tried exactly once"
    assert "__SPY" not in out and "__TNX" not in out
    s1 = dr.snapshot_section(out, "US", stats={}, facts={})
    assert "* **기준 지수:** S&P 500(SPY) 데이터 없음 — 비교하지 않음" in s1


def test_a_failed_refetch_does_not_fail_the_brief_and_is_logged(monkeypatch, caplog):
    seams = _Seams(monkeypatch, first=STALE, db_after=FRESH, refresh_raises=True)

    with caplog.at_level("WARNING", logger=dr.logger.name):
        out = dr._fetch_price_data(US_H, "US", now=NOW)

    assert seams.refresh_calls == [["SPY", "^TNX"]]
    assert "__SPY" not in out                      # 첫 프레임 그대로 — 없다고 적는다
    assert out["AAPL"]["chg_pct"] == _chg(349.08, 342.56)
    assert any("즉시 수집 실패" in r.getMessage() for r in caplog.records), \
        "the failed refetch left no warning"


def test_no_refetch_without_a_database(monkeypatch):
    """DB 없음 경로는 프레임이 출처에서 바로 온 것이다 — 다시 받아도 같다."""
    seams = _Seams(monkeypatch, first=STALE, db_after=FRESH, db_available=False)

    out = dr._fetch_price_data(US_H, "US", now=NOW)

    assert seams.refresh_calls == [] and "__SPY" not in out


# ── 세션 표기의 요일 ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("d, label", [
    (date(2026, 11, 23), "2026년 11월 23일 (월)"),
    (date(2026, 11, 24), "2026년 11월 24일 (화)"),
    (date(2026, 9, 23), "2026년 09월 23일 (수)"),
    (date(2026, 11, 26), "2026년 11월 26일 (목)"),
    (date(2026, 11, 27), "2026년 11월 27일 (금)"),
    (date(2026, 11, 28), "2026년 11월 28일 (토)"),
    (date(2026, 11, 29), "2026년 11월 29일 (일)"),
])
def test_the_session_label_uses_korean_weekdays(d, label):
    """예전: `strftime('… (%a)')` — C 로캘이라 `2026년 11월 23일 (Mon)` 이 제목·이력에 나갔다."""
    assert dr.session_label(d) == label


def test_the_brief_session_in_price_data_is_korean(monkeypatch):
    _Seams(monkeypatch, first={**STALE, "SPY": [715.87, 689.81, 722.29],
                               "^TNX": [5.04, 4.92, 4.92]}, db_after=None)
    out = dr._fetch_price_data(US_H, "US", now=NOW)
    assert out["__date"] == "2026년 11월 23일 (월)"


def test_old_history_titles_with_english_weekdays_read_in_korean():
    """이미 저장된 브리핑의 metadata.session 은 `(Mon)` 이다 — 이력 제목은 한글로 읽는다."""
    from backend.routers.reports import report_title
    old = {"type": "daily_brief", "metadata": {"session": "2026년 11월 23일 (Mon)"}}
    new = {"type": "daily_brief", "metadata": {"session": "2026년 11월 23일 (월)"}}
    assert report_title(old, "US") == "전날 브리핑 (미국) — 2026년 11월 23일 (월)"
    assert report_title(new, "US") == "전날 브리핑 (미국) — 2026년 11월 23일 (월)"
    assert report_title({"type": "daily_brief"}, "KR") == "전날 브리핑 (한국)"
