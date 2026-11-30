"""
두 가지 잠복 결함 (2026-11-27 검토 nit).

1) `market_data.data_freshness` 가 NaT·NaN 기준일을 '최신' 으로 읽었다 — `str(pd.NaT)[:10]` 은
   'NaT', `str(nan)` 은 'nan' 이고 둘 다 문자열 비교로 '2026-…' 보다 커서 behind=False 로 나갔다
   (§2.3: 모르는 것을 '최신' 이라고 말하지 않는다). 날짜로 읽을 수 없으면 as_of=None·behind=None.
2) `signals._fetch_ohlc_settled` 가 tz 붙은 출처 인덱스를 tz 없는 캐시 인덱스와 비교해 TypeError 를
   냈다 — 바깥 except 가 옛 캐시를 behind=True 로 돌려주고 새로 받은 세션을 요청마다 버렸다.

네트워크·DB 없이 잰다.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from backend.services import market_data as md


# ── 1) data_freshness ────────────────────────────────────────────────────────

@pytest.fixture
def us_session(monkeypatch):
    monkeypatch.setattr(md, "last_session_for", lambda t: date(2026, 11, 25))


@pytest.mark.parametrize("bad", [pd.NaT, float("nan"), np.nan, "", "nan", "NaT", "None", "garbage"])
def test_unreadable_as_of_is_unknown_not_fresh(us_session, bad):
    fr = md.data_freshness("AAPL", bad)
    assert fr == {"as_of": None, "expected_as_of": "2026-11-25", "behind": None}


def test_empty_series_max_is_unknown(us_session):
    s = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    assert md.data_freshness("AAPL", s.index.max())["behind"] is None


@pytest.mark.parametrize("good, behind", [
    ("2026-11-25", False), ("2026-11-24", True), (date(2026, 11, 24), True),
    (pd.Timestamp("2026-11-25 16:00"), False), ("2026-11-26T00:00:00", False),
])
def test_readable_as_of_is_still_compared(us_session, good, behind):
    fr = md.data_freshness("AAPL", good)
    assert fr["behind"] is behind and fr["as_of"] == str(good)[:10]


# ── 2) _fetch_ohlc_settled: tz 붙은 출처 + tz 없는 캐시 ──────────────────────

def test_tz_aware_feed_replaces_naive_cache(monkeypatch):
    from backend.db import market_cache as mc
    from backend.routers import signals as sig

    cached = [{"date": d.strftime("%Y-%m-%d"), "Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5}
              for d in pd.bdate_range("2026-10-01", "2026-11-24")]
    saved: dict = {}
    monkeypatch.setattr(mc, "get_common", lambda key: cached)
    # 캔들 DB 캐시(`ohlc_df:raw:`) 쓰기만 모은다 — 다시 받은 결과를 나누는 공용 캐시(`ohlc_df:refetch:`)는 따로다.
    monkeypatch.setattr(mc, "save_common", lambda key, rows, **kw:
                        saved.setdefault(key, rows) if key.startswith("ohlc_df:raw:") else None)
    monkeypatch.setattr(md, "last_session_for", lambda t: date(2026, 11, 25))
    idx = pd.bdate_range("2026-10-01", "2026-11-25", tz="Asia/Seoul")
    feed = pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.6, "Volume": 10.0}, index=idx)
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: feed)

    df, behind = sig._fetch_ohlc_settled("005930.KS")
    assert behind is False
    assert df.index.tz is None
    assert df.index.max() == pd.Timestamp("2026-11-25")
    rows = next(iter(saved.values()))
    assert rows[-1]["date"] == "2026-11-25"
