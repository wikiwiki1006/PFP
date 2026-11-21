"""실시간 주입은 **티커별 세션 날짜**에, 가격이 변할 수 있는 종목에만 들어간다.

`_inject_live` 는 `_is_market_open()`(미국 정규장 여부) 하나로 프레임 전체를
막고 있었다 (ISSUES B-4). KRX 정규장은 ET 로 20:00~02:30 이라 미국장이 닫힌
시간이다 — 한국 보유의 오늘 행은 자산곡선에 한 번도 들어가지 않았고, 미국
장중에는 닫힌 KRX 종목까지 조회가 나갔다. 날짜도 하나(ET)로 잡아, 한국장이
열려 있는 KST 오전의 실시간가는 ET 로 **전날** 행에 들어갔다.

여기서 재는 것
  · 한국장 중 — 한국 종목은 **KST 오늘** 행에 실시간가가 들어가고, 미국 종목은
    값을 지어내지 않고 ffill 로만 연장된다
  · 미국장 중 — 거울상. 미국 종목은 **ET 오늘** 행, 한국 종목은 ffill 만
  · 실시간가가 없으면 프레임은 그대로다
  · 실시간가가 와도 가격이 변할 수 없는 종목은 넣지 않는다 (게이트는 이 함수
    자신의 계약이지 `_get_live_prices` 의 호출 순서에 기대지 않는다)

벽시계에 기대지 않는다. `now_kst`/`now_et` 를 고정하고 `price_can_move` 를
티커별로 정해 준다 — 안 그러면 이 검사의 답이 실행 시각(과 KRX 관측 캘린더
를 받으러 바깥으로 나가는지)에 달린다.
"""
from __future__ import annotations

from datetime import datetime
from unittest.mock import patch
import zoneinfo

import pandas as pd
import pytest

from backend.services import live_prices as lp
from backend.services import market_calendar as mc

KST = zoneinfo.ZoneInfo("Asia/Seoul")
ET = zoneinfo.ZoneInfo("America/New_York")

US = "AAPL"
KR = "005930.KS"

# 프레임에 있는 마지막 3거래일 (목·금·월). 2026-09-08(화)이 '오늘' 이다.
DAYS = pd.to_datetime(["2026-09-03", "2026-09-04", "2026-09-07"])

# 한국 정규장 10:00 KST — ET 로는 **전날** 21:00 이다. 두 날짜가 다르다는 것이
# 이 검사의 핵심이라, 자정 근처가 아닌 시각을 고른다.
KR_SESSION = datetime(2026, 9, 8, 10, 0, tzinfo=KST)    # ET 2026-09-07 21:00
KST_TODAY = pd.Timestamp("2026-09-08")

# 미국 정규장 11:00 ET — KST 로는 **다음날** 00:00 이다.
US_SESSION = datetime(2026, 9, 8, 11, 0, tzinfo=ET)     # KST 2026-09-09 00:00
ET_TODAY = pd.Timestamp("2026-09-08")


def _frame() -> pd.DataFrame:
    return pd.DataFrame(
        {US: [180.0, 181.0, 182.0], KR: [69000.0, 69500.0, 70000.0]},
        index=DAYS,
    )


def _at(when: datetime):
    """두 시계를 같은 순간에 고정한다. `_session_today` 는 호출 시점에 모듈에서
    읽으므로 모듈 속성을 갈아끼우면 된다."""
    return patch.multiple(
        mc,
        now_et=lambda *a, **k: when.astimezone(ET),
        now_kst=lambda *a, **k: when.astimezone(KST),
    )


def _assert_untouched(out: pd.DataFrame, frame: pd.DataFrame, ticker: str) -> None:
    """이 종목은 기존 값이 그대로이고, 새 행이 있다면 마지막 값의 ffill 연장일 뿐이다."""
    pd.testing.assert_series_equal(out.loc[frame.index, ticker], frame[ticker])
    extra = out.index.difference(frame.index)
    for d in extra:
        assert out.loc[d, ticker] == frame[ticker].iloc[-1], (
            f"{ticker} 의 {d.date()} 칸에 {out.loc[d, ticker]} — 실시간가가 없는 "
            f"종목인데 마지막 값 {frame[ticker].iloc[-1]} 의 연장이 아니다")


def test_korean_ticker_lands_on_its_kst_date_during_krx_hours(monkeypatch):
    """한국장 중: 삼성전자는 KST 오늘(09-08) 행에, AAPL 은 ffill 연장만."""
    frame = _frame()
    monkeypatch.setattr(lp, "_get_live_prices", lambda tickers: {KR: 71000.0})
    monkeypatch.setattr(mc, "price_can_move", lambda t: t == KR)

    with _at(KR_SESSION):
        out = lp._inject_live(frame)

    assert KST_TODAY in out.index, f"KST 오늘 행이 없다: {[str(d.date()) for d in out.index]}"
    assert out.loc[KST_TODAY, KR] == 71000.0
    # ET 날짜(09-07)로 잡았으면 전날 확정 종가를 실시간가로 덮었을 것이다
    assert out.loc[pd.Timestamp("2026-09-07"), KR] == 70000.0
    _assert_untouched(out, frame, US)
    # 입력 프레임은 건드리지 않는다 — get_close_df 의 메모리 캐시가 이 객체를 공유한다
    assert list(frame.index) == list(DAYS)
    assert frame[KR].iloc[-1] == 70000.0


def test_us_ticker_lands_on_its_et_date_during_us_hours(monkeypatch):
    """미국장 중: AAPL 은 ET 오늘(09-08) 행에, 삼성전자는 ffill 연장만.

    KST 로는 이미 09-09 다. 날짜를 KST 로 잡으면 미국 실시간가가 **내일** 행에
    들어간다.
    """
    frame = _frame()
    monkeypatch.setattr(lp, "_get_live_prices", lambda tickers: {US: 190.0})
    monkeypatch.setattr(mc, "price_can_move", lambda t: t == US)

    with _at(US_SESSION):
        out = lp._inject_live(frame)

    assert ET_TODAY in out.index, f"ET 오늘 행이 없다: {[str(d.date()) for d in out.index]}"
    assert pd.Timestamp("2026-09-09") not in out.index, "KST 날짜(내일)에 들어갔다"
    assert out.loc[ET_TODAY, US] == 190.0
    _assert_untouched(out, frame, KR)


def test_no_live_price_leaves_the_frame_as_it_was(monkeypatch):
    frame = _frame()
    monkeypatch.setattr(lp, "_get_live_prices", lambda tickers: {})
    monkeypatch.setattr(mc, "price_can_move", lambda t: True)

    with _at(KR_SESSION):
        out = lp._inject_live(frame)

    pd.testing.assert_frame_equal(out, _frame())
    assert len(out.index) == len(DAYS), "실시간가가 없는데 행이 생겼다"


@pytest.mark.parametrize("when, mover, frozen, live", [
    (KR_SESSION, KR, US, {KR: 71000.0, US: 190.0}),
    (US_SESSION, US, KR, {KR: 71000.0, US: 190.0}),
])
def test_a_quote_for_a_ticker_that_cannot_move_is_not_injected(monkeypatch, when, mover, frozen, live):
    """`_get_live_prices` 가 닫힌 시장의 값(만료 직전 캐시 등)을 함께 돌려줘도
    `_inject_live` 는 스스로 다시 묻는다. 안 그러면 이 함수의 '티커별 게이트' 는
    호출 순서에 기댄 약속이 된다."""
    frame = _frame()
    monkeypatch.setattr(lp, "_get_live_prices", lambda tickers: dict(live))
    monkeypatch.setattr(mc, "price_can_move", lambda t: t == mover)

    with _at(when):
        out = lp._inject_live(frame)

    _assert_untouched(out, frame, frozen)
    assert live[mover] in out[mover].values
    assert live[frozen] not in out[frozen].values, f"{frozen} 은 닫혀 있는데 실시간가가 들어갔다"
