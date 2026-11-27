"""
막 끝난 한국 세션의 일봉 Close 가 NaN 일 때 공식 종가는 차트 메타데이터에서 온다.

2026-11-25 01:05~01:45 KST (KRX 11-24 세션 마감 약 10시간 뒤): 야후 일봉의 11-24 행은
Open·High·Low·Volume 은 있고 Close 만 NaN 이었다. 상단 띠·현재가가 14:59 1분봉으로
나갔다 — 코스피 5,038.81 +7.01% (공식 5,006.03 +6.32%), 삼성전자 191,400 (공식 189,400).
메타데이터(regularMarketPrice)는 같은 시각에 공식 종가를 줬다.

여기서 재는 것
  · NaN 종가 → 메타 종가로 정산, 고저·거래량은 일봉 행 값, 전일종가는 일봉
  · 메타 결과는 (티커, 날짜)마다 한 번 — 다시 묻지 않고, 공식 종가 대기가 풀린다
  · 메타 실패는 5분에 한 번만 다시 묻고, 그동안 1분봉 값과 대기 상태가 남는다 (로그)
  · 메타 체결일이 그 세션이 아니면 쓰지 않는다
  · 확정 전에 받은 일봉에는 메타를 묻지 않는다 (일봉을 다시 받는다)
  · 장중에 받은 일봉의 Close(그 순간의 현재가)는 마감 뒤 공식 종가로 쓰이지 않는다
  · 캘린더가 그 세션을 놓쳐도(Close NaN 으로 다시 만들어짐) 일봉 흔적으로 대기를 안다
  · 한 번의 정산에서 메타를 묻는 종목 수에 상한이 있다
yfinance 는 대역이다 (네트워크 없음).
"""
from __future__ import annotations

import logging
import sys
import types
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from backend.services import live_quotes as lq
from backend.services import market_calendar as mcal

TUE = date(2026, 11, 24)
MON = date(2026, 11, 23)
SYM = "005930.KS"
# 2026-11-24 15:30:09 KST
META_TS = int(datetime(2026, 11, 24, 6, 30, 9, tzinfo=timezone.utc).timestamp())


def _meta(price=189_400.0, ts=META_TS, hi=193_700.0, lo=187_500.0, vol=17_079_045):
    return {"regularMarketPrice": price, "regularMarketTime": ts,
            "regularMarketDayHigh": hi, "regularMarketDayLow": lo,
            "regularMarketVolume": vol, "exchangeTimezoneName": "Asia/Seoul"}


def _daily(tickers, last_close=float("nan")):
    idx = pd.to_datetime(["2026-11-20", "2026-11-23", "2026-11-24"])
    cols = pd.MultiIndex.from_product([["Close", "High", "Low", "Volume"], tickers])
    rows = []
    for c, h, l, v in ([183_100.0, 189_300.0, 181_400.0, 1.0],
                       [177_500.0, 179_600.0, 171_500.0, 2.0],
                       [last_close, 193_700.0, 187_500.0, 18_443_412.0]):
        rows.append([c] * len(tickers) + [h] * len(tickers) + [l] * len(tickers) + [v] * len(tickers))
    return pd.DataFrame(rows, index=idx, columns=cols)


class _FakeYF:
    def __init__(self, meta=None, meta_exc=None, last_close=float("nan")):
        self.meta, self.meta_exc, self.last_close = meta, meta_exc, last_close
        self.downloads: list = []
        self.meta_calls: list = []

    def download(self, tickers, **kw):
        tickers = list(tickers)
        self.downloads.append(tickers)
        return _daily(tickers, self.last_close)

    def Ticker(self, sym):
        outer = self

        class _T:
            history_metadata = None

            def history(self, **kw):
                outer.meta_calls.append((sym, kw))
                if outer.meta_exc is not None:
                    raise outer.meta_exc
                self.history_metadata = outer.meta
                return pd.DataFrame()
        return _T()


@pytest.fixture
def fake(monkeypatch):
    f = _FakeYF(meta=_meta())
    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(
        download=f.download, Ticker=f.Ticker))
    monkeypatch.setattr(lq, "_kr_daily", {})
    monkeypatch.setattr(lq, "_kr_meta_close", {})
    monkeypatch.setattr(lq, "_kr_meta_tried", {})
    _at(monkeypatch, 2026, 11, 25, 1, 30)
    monkeypatch.setattr(mcal, "last_completed_kr_session", lambda now=None: TUE)
    return f


def _at(monkeypatch, y, m, d, hh, mm):
    """KST 시계와 epoch 시계(캐시 나이·재시도 간격)를 같은 순간에 고정한다."""
    import time
    fixed = datetime(y, m, d, hh, mm, tzinfo=mcal.KST)
    monkeypatch.setattr(mcal, "now_kst", lambda: fixed)
    monkeypatch.setattr(time, "time", lambda: fixed.timestamp())


def _minute(sym=SYM, price=191_400.0):
    # 1분봉에서 만든 값 — 14:59 의 191,400
    return {sym: {"price": price, "prev_close": 177_000.0,
                  "day_high": 193_700.0, "day_low": 187_500.0, "volume": 15_000_000.0}}, {sym: TUE}


def test_nan_close_is_settled_from_metadata(fake):
    out, days = _minute()
    lq._settle_kr_with_daily(out, days)
    q = out[SYM]
    assert q["price"] == 189_400.0, "14:59 1분봉 값이 종가로 나갔다"
    assert q["prev_close"] == 177_500.0                       # 11-23 일봉
    assert round(q["change_1d_pct"], 2) == 6.70
    assert q["volume"] == 18_443_412.0, "거래량은 일봉 행(하루 전체)이 먼저다"
    assert (q["day_high"], q["day_low"]) == (193_700.0, 187_500.0)
    assert len(fake.meta_calls) == 1
    assert lq.kr_official_close_pending(SYM) is False


def test_metadata_is_asked_once_per_ticker_and_day(fake):
    for _ in range(4):
        out, days = _minute()
        lq._settle_kr_with_daily(out, days)
        assert out[SYM]["price"] == 189_400.0
    assert len(fake.meta_calls) == 1, f"메타를 매번 다시 물었다: {fake.meta_calls}"
    # 메타로 종가를 알았으니 일봉도 5분마다 다시 받지 않는다
    lq._kr_daily[SYM]["at"] -= lq._KR_DAILY_REFETCH_SEC + 1
    assert lq._kr_daily_needs_fetch(SYM, TUE) is False


def test_metadata_failure_keeps_the_minute_value_pending_and_throttled(fake, caplog):
    fake.meta_exc = RuntimeError("Too Many Requests")
    with caplog.at_level(logging.WARNING, logger="backend.services.live_quotes"):
        out, days = _minute()
        lq._settle_kr_with_daily(out, days)
        assert out[SYM]["price"] == 191_400.0          # 1분봉 값이 남는다 (지어내지 않는다)
        assert lq.kr_official_close_pending(SYM) is True
        out, days = _minute()
        lq._settle_kr_with_daily(out, days)            # 5분 안 — 다시 묻지 않는다
    assert len(fake.meta_calls) == 1
    warned = [r for r in caplog.records if "공식 종가를 못 받은" in r.getMessage()]
    assert len(warned) == 1, caplog.text
    # 5분이 지나면 다시 묻는다
    fake.meta_exc = None
    lq._kr_meta_tried[(SYM, TUE)] -= lq._KR_DAILY_REFETCH_SEC + 1
    out, days = _minute()
    lq._settle_kr_with_daily(out, days)
    assert out[SYM]["price"] == 189_400.0
    assert len(fake.meta_calls) == 2


def test_metadata_from_another_session_is_not_used(fake):
    # 체결 시각이 11-25 (다음 장) — 11-24 의 종가가 아니다
    fake.meta = _meta(price=200_000.0, ts=META_TS + 86_400)
    out, days = _minute()
    lq._settle_kr_with_daily(out, days)
    assert out[SYM]["price"] == 191_400.0
    assert lq.kr_official_close_pending(SYM) is True


def test_daily_fetched_before_the_settle_time_does_not_ask_metadata(fake, monkeypatch):
    """16:00 전에 받은 일봉에 종가가 없는 것은 당연하다 — 메타가 아니라 일봉을 다시 받는다."""
    _at(monkeypatch, 2026, 11, 24, 16, 2)
    settle = lq._kr_settle_epoch(TUE)
    lq._kr_daily[SYM] = {"at": settle - 60, "rows": {MON: (177_500.0, 1, 1, 1),
                                                     TUE: (None, None, None, None)}}
    out, days = _minute()
    lq._settle_kr_with_daily(out, days)      # 받은 지 3분 — 일봉도 메타도 묻지 않는다
    assert fake.downloads == [] and fake.meta_calls == []
    assert out[SYM]["price"] == 191_400.0
    assert lq.kr_official_close_pending(SYM) is True

    _at(monkeypatch, 2026, 11, 24, 16, 10)   # 5분이 지났다 → 일봉을 다시 받는다 (확정 뒤)
    out, days = _minute()
    lq._settle_kr_with_daily(out, days)
    assert len(fake.downloads) == 1
    assert len(fake.meta_calls) == 1         # 확정 뒤에 받은 일봉도 NaN → 그때 메타
    assert out[SYM]["price"] == 189_400.0


def test_an_intraday_daily_close_is_not_served_as_the_official_close(monkeypatch, fake):
    """장중에 받은 일봉의 오늘 Close 는 그 순간의 현재가다 — 마감 뒤에 공식 종가로 쓰면 안 된다.

    일봉 캐시는 12시간 산다. 11:00 에 받은 오늘 행의 Close 를 저장해 두면, 16:00 이 지나
    `_kr_day_is_settled` 가 참이 되는 순간 그 11:00 값이 '공식 종가' 로 나갔다.
    """
    _at(monkeypatch, 2026, 11, 24, 11, 0)
    fake.last_close = 190_000.0                             # 야후가 장중 Close 를 현재가로 채운다
    out, days = _minute()
    lq._settle_kr_with_daily(out, days)
    assert lq._kr_daily[SYM]["rows"][TUE][0] is None, "장중 Close 를 공식 종가로 저장했다"
    assert out[SYM]["price"] == 191_400.0                   # 장중엔 1분봉 그대로

    _at(monkeypatch, 2026, 11, 24, 17, 0)                   # 마감 뒤 — 캐시는 6시간 전 것
    assert lq.kr_official_close_pending(SYM) is True
    assert lq._kr_daily_needs_fetch(SYM, TUE) is True
    fake.last_close = 189_400.0                             # 확정 뒤 일봉에는 공식 종가가 있다
    out, days = _minute()
    lq._settle_kr_with_daily(out, days)
    assert out[SYM]["price"] == 189_400.0
    assert fake.meta_calls == []                            # 일봉에 있으니 메타는 안 묻는다


def test_pending_sees_the_session_even_when_the_calendar_dropped_it(fake, monkeypatch):
    """KRX 캘린더는 Close 로 개장일을 센다 — 11-24 Close 가 NaN 이면 그 날이 빠진다."""
    monkeypatch.setattr(mcal, "last_completed_kr_session", lambda now=None: MON)
    lq._kr_daily[SYM] = {"at": lq._kr_settle_epoch(TUE) + 60,
                         "rows": {MON: (177_500.0, 1, 1, 1), TUE: (None, 193_700.0, 187_500.0, 1.0)}}
    assert lq.kr_official_close_pending(SYM) is True
    lq.remember_official_close(SYM, lq.session_close_from_meta(_meta()))
    assert lq.kr_official_close_pending(SYM) is False
    assert lq.kr_latest_official_close(SYM) == (TUE, 189_400.0)


def test_metadata_requests_per_settle_are_capped(fake, monkeypatch):
    monkeypatch.setattr(lq, "_KR_META_MAX_PER_CALL", 3)
    syms = [f"{100000 + i:06d}.KS" for i in range(7)]
    out = {s: {"price": 1.0, "prev_close": 1.0} for s in syms}
    lq._settle_kr_with_daily(out, {s: TUE for s in syms})
    assert len(fake.meta_calls) == 3
    assert sum(lq.kr_official_close_pending(s) for s in syms) == 4


def test_session_close_from_meta_parsing():
    rec = lq.session_close_from_meta(_meta())
    assert rec["day"] == TUE and rec["close"] == 189_400.0 and rec["high"] == 193_700.0
    # yfinance 가 정리한 메타는 체결 시각이 Timestamp 다
    ts = pd.Timestamp(META_TS, unit="s", tz="UTC").tz_convert("Asia/Seoul")
    assert lq.session_close_from_meta(_meta(ts=ts))["day"] == TUE
    assert lq.session_close_from_meta(_meta(price=None)) is None
    assert lq.session_close_from_meta(_meta(price=float("nan"))) is None
    assert lq.session_close_from_meta({}) is None
    no_hl = lq.session_close_from_meta(_meta(hi=None, lo=0, vol=None))
    assert (no_hl["high"], no_hl["low"], no_hl["volume"]) == (None, None, None)


def test_remember_only_accepts_settled_korean_sessions(fake, monkeypatch):
    rec = lq.session_close_from_meta(_meta())
    assert lq.remember_official_close("AAPL", rec) is False
    _at(monkeypatch, 2026, 11, 24, 15, 40)                  # 16:00 전 — 아직 확정 아님
    assert lq.remember_official_close(SYM, rec) is False
    _at(monkeypatch, 2026, 11, 24, 16, 5)
    assert lq.remember_official_close(SYM, rec) is True
