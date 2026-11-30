"""
1DAY 분모의 남은 구멍 (2026-11-25 적대적 검토 → 검증자가 재현한 넷). DB·네트워크 없이 잰다.

`price_series.portfolio_daily_change` 는 분모의 현금에서 '전 세션 뒤 입출금' 을 되돌린다
(입출금은 성과가 아니다, §2.9). 그 '되돌릴 것' 을 고르는 규칙이 넷 다 틀렸다:

  A. '원장 정정' 현금 행(옛 계정의 첫 쓰기 때 `reconciliation_records` 가 오늘 날짜로 적는
     화면 현금 − 재생 현금)을 새 입금으로 되돌렸다. $50,000 현금이 분모에서 빠져 $1,000
     입금 하나에 1DAY 0.0815% → 1.249%.
  B. 미래 날짜 입금(옛 검증이 받은 2099-01-01)은 지금 현금에 이미 들어 있는데 날마다
     되돌렸다 — 0.3953% 가 0.578%.
  D. 전 세션 = 전 종목 `prev_as_of` 의 최댓값이라, 미국 포트폴리오에 BTC-USD 가 있으면
     월요일의 전 세션이 일요일이 됐다 — 토요일 $100,000 입금이 분모에 남아 0.3397% → 0.0198%.
  E. '되돌린 현금이 음수면 0'(원래 현금 먼저) 규칙이 현금 중립인 보유 등록(같은 금액 입금 +
     매수, `POST /holdings`)에도 걸려, 오늘 등록하면 이미 있던 현금이 분모에서 빠졌다 —
     0.8096% 가 0.9825%. 등록 입금은 짝 판정으로 뺀다 (`_registration_deposit_ids`).
  F. (재검토) E 를 처음엔 '입금 먼저'(min(순입금, 매수금))로 고쳤는데 그게 또 틀렸다 —
     교체 매매 날의 놀고 있는 입금이 분모에 남고(0.6292% → 0.5434%), 같은 날 출금이 등록
     면제를 지웠다(0.3855% → 0.4877%). 일반 입금은 '원래 현금 먼저, 입금은 모자란 만큼만'
     (원장 재생의 당김 규칙과 같다)이고, 보유 등록만 짝으로 뺀다.

기준은 언제나 '같은 일을 전 세션 날짜에 했으면 나왔을 값' · '화면 현금으로 잰 값' 이다.
보유·현금은 원장 재생 결과(화면과 같은 값)로 만든다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import zoneinfo

import pandas as pd
import pytest

from backend.services import cash_ledger as cl
from backend.services import market_calendar as mc
from backend.services import price_series as ps

ET = zoneinfo.ZoneInfo("America/New_York")

NOW = datetime(2026, 11, 24, 12, 57, tzinfo=ET)            # 화요일 미국 장중
RAW = pd.DataFrame({"AAPL": [340.0, 345.5, 349.08], "MSFT": [395.0, 398.0, 400.0]},
                   index=pd.to_datetime(["2026-11-19", "2026-11-20", "2026-11-23"]))
LIVE = {"AAPL": 353.44, "MSFT": 403.0}
AAPL_CHG = 10 * (353.44 - 349.08)                            # $43.60
AAPL_PREV = 10 * 349.08                                      # $3,490.80


@pytest.fixture(autouse=True)
def _kr_calendar(monkeypatch):
    # 한국 캘린더는 관측 기반이라 네트워크를 탄다 — 평일 전부로 바꾼다 (여기선 안 쓰지만 안전하게).
    start = date(2026, 10, 1)
    days = frozenset(start + timedelta(days=i) for i in range(120)
                     if (start + timedelta(days=i)).weekday() < 5)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: days)


def _t(i, d, ticker, typ, q, price=1.0, memo=None):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price, "memo": memo}


def _replayed(log, market="US"):
    """화면이 보는 보유·현금 — 원장 재생 결과."""
    st = cl.replay_ledger(log, market)
    out = {t: {"q": p.qty, "avg": p.cost / p.qty} for t, p in st.held().items()}
    out["CASH"] = {"q": float(cl.round_cash(st.cash, market)), "avg": 1.0}
    return out


def _pct(holdings, log, raw=RAW, live=LIVE, now=NOW, market="US"):
    return ps.portfolio_daily_change(holdings, raw, live, now, trade_log=log, market=market).chg_pct


def _write(log, screen, flow=None, today="2026-11-24"):
    """`_ledger_write` 를 메모리에서 — 정합화 거래(메모 '원장 정정')를 먼저 적고 그 위에 쓰기."""
    recs = cl.reconciliation_records(log, screen, "US", today)
    nxt = max(t["id"] for t in log) + 1
    out = list(log) + [{**r, "id": nxt + i} for i, r in enumerate(recs)]
    if flow is not None:
        out.append({**flow, "id": nxt + len(recs)})
    return out, recs


# ── A. '원장 정정' 은 새 돈이 아니다 ────────────────────────────────────────────

_LEGACY = [_t(1, "2025-01-02", "AAPL", "ADD", 10, 200.0)]     # 현금 입금 기록이 없는 옛 계정


@pytest.mark.parametrize("flow", [
    None,                                                          # 정정만 (현금과 무관한 쓰기)
    _t(0, "2026-11-24", "CASH", "DEPOSIT", 1_000.0),
    _t(0, "2026-11-24", "CASH", "WITHDRAW", 1_000.0),
])
def test_a_reconciliation_deposit_is_not_reverted(flow):
    screen = {"AAPL": {"q": 10, "avg": 200.0}, "CASH": {"q": 50_000.0, "avg": 1.0}}
    before = _pct(screen, _LEGACY)
    assert before == pytest.approx(AAPL_CHG / (AAPL_PREV + 50_000) * 100, abs=1e-3)

    log, recs = _write(_LEGACY, screen, flow)
    assert [r["memo"] for r in recs if r["ticker"] == "CASH"] == [cl.RECONCILE_CASH_MEMO]
    after_h = _replayed(log)
    moved = 0.0 if flow is None else (flow["q"] if flow["type"] == "DEPOSIT" else -flow["q"])
    assert after_h["CASH"]["q"] == pytest.approx(50_000 + moved), "정합화가 화면 현금을 지키지 못했다"
    # 예전: 정합화 입금까지 되돌려 분모가 $3,490.80 → 1.249%
    assert _pct(after_h, log) == pytest.approx(before, abs=1e-4)


@pytest.mark.parametrize("screen_cash, recon_type", [(13_000.0, "DEPOSIT"), (5_000.0, "WITHDRAW")])
def test_a_reconciliation_in_either_direction_keeps_the_screen_value(screen_cash, recon_type):
    log0 = [_t(1, "2025-01-02", "CASH", "DEPOSIT", 10_000.0), _t(2, "2025-01-02", "AAPL", "ADD", 10, 200.0)]
    screen = {"AAPL": {"q": 10, "avg": 200.0}, "CASH": {"q": screen_cash, "avg": 1.0}}
    before = _pct(screen, log0)
    log, recs = _write(log0, screen, _t(0, "2026-11-24", "CASH", "DEPOSIT", 1_000.0))
    assert [r["type"] for r in recs] == [recon_type]
    assert _pct(_replayed(log), log) == pytest.approx(before, abs=1e-4)
    assert before == pytest.approx(AAPL_CHG / (AAPL_PREV + screen_cash) * 100, abs=1e-3)


def test_a_only_the_reconciliation_row_is_skipped_not_a_real_deposit_of_the_same_size():
    """같은 금액·같은 날짜라도 메모가 '원장 정정' 이 아니면 새 돈이다 — 되돌린다."""
    screen = {"AAPL": {"q": 10, "avg": 200.0}, "CASH": {"q": 50_000.0, "avg": 1.0}}
    log, recs = _write(_LEGACY, screen)
    # 실제 입금 = 사용자 행 (정정 행은 이제 메모가 아니라 origin='reconcile' 로 고른다)
    real = [{**t, "memo": None, "origin": "user"} for t in log]
    assert _pct(_replayed(real), real) == pytest.approx(AAPL_CHG / AAPL_PREV * 100, abs=1e-3)


# ── B. 아직 오지 않은 날짜의 돈은 '전 마감 뒤에 들어온 돈' 이 아니다 ───────────────

_FUTURE = [_t(1, "2099-01-01", "CASH", "DEPOSIT", 5_000.0),        # 옛 검증이 받은 미래 날짜
           _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0)]
_DAYS = pd.to_datetime(["2026-11-18", "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25"])
_RAW6 = pd.DataFrame({"AAPL": [338.0, 340.0, 342.0, 344.0, 346.0, 348.0]}, index=_DAYS)


@pytest.mark.parametrize("now", [datetime(2026, 11, 24, 18, 0, tzinfo=ET),
                                 datetime(2026, 11, 25, 18, 0, tzinfo=ET)])
def test_b_a_future_dated_deposit_is_not_reverted_every_day(now):
    h = _replayed(_FUTURE)
    assert h["CASH"]["q"] == pytest.approx(1_600.0)      # 재생: 3,400 은 11-19 로 당겨지고 1,600 이 2099 에
    screen_cash = ps.portfolio_daily_change(h, _RAW6, None, now).chg_pct
    # 예전: 2099 의 $1,600 을 날마다 되돌려 0.578%
    assert _pct(h, _FUTURE, raw=_RAW6, live=None, now=now) == pytest.approx(screen_cash, abs=1e-4)


def test_b_a_reconciliation_dated_after_a_future_row_is_not_reverted_either():
    screen = {"AAPL": {"q": 10, "avg": 340.0}, "CASH": {"q": 21_600.0, "avg": 1.0}}
    log, recs = _write(_FUTURE, screen, today="2026-11-25")
    assert [r["date"] for r in recs] == ["2099-01-01"]
    now = datetime(2026, 11, 25, 18, 0, tzinfo=ET)
    got = _pct(_replayed(log), log, raw=_RAW6, live=None, now=now)
    assert got == pytest.approx(ps.portfolio_daily_change(screen, _RAW6, None, now).chg_pct, abs=1e-4)


# ── D. 전 세션은 포트폴리오 시장의 세션이다 (24시간 자산의 어제가 아니다) ─────────

_MON = datetime(2026, 11, 23, 12, 0, tzinfo=ET)
_D = pd.date_range("2026-11-02", "2026-11-22", freq="D")
_RAW_BTC = pd.DataFrame({
    "AAPL": pd.Series({d: 340.0 + i for i, d in enumerate(_D) if d.dayofweek < 5}),
    "BTC-USD": pd.Series({d: 90_000.0 + 10 * i for i, d in enumerate(_D)}),
}).sort_index()
_LIVE_BTC = {"AAPL": 360.0, "BTC-USD": 90_300.0}
_BOOK = [_t(1, "2026-11-02", "CASH", "DEPOSIT", 6_000.0),
         _t(2, "2026-11-03", "AAPL", "ADD", 10, 340.0),
         _t(3, "2026-11-03", "BTC-USD", "ADD", 0.01, 90_000.0)]


@pytest.mark.parametrize("flow_date", ["2026-11-21", "2026-11-22", "2026-11-23"])   # 토 · 일 · 월
def test_d_a_weekend_deposit_is_reverted_on_monday_with_a_crypto_holding(flow_date):
    base = _pct(_replayed(_BOOK), _BOOK, raw=_RAW_BTC, live=_LIVE_BTC, now=_MON)
    log = _BOOK + [_t(4, flow_date, "CASH", "DEPOSIT", 100_000.0)]
    # 예전(토·일): BTC 의 전일 종가 날짜(일요일)를 전 세션으로 써서 0.0198%
    assert _pct(_replayed(log), log, raw=_RAW_BTC, live=_LIVE_BTC, now=_MON) == pytest.approx(base, abs=1e-4)


def test_d_a_crypto_only_book_still_uses_its_own_previous_day():
    """세션 종목이 없으면 24시간 자산의 전일이 기준이다 — 분모가 그 값이라서."""
    log = [_t(1, "2026-11-02", "CASH", "DEPOSIT", 1_000.0),
           _t(2, "2026-11-03", "BTC-USD", "ADD", 0.01, 90_000.0),
           _t(3, "2026-11-22", "CASH", "DEPOSIT", 100.0)]              # 일요일 = BTC 의 전일
    raw = _RAW_BTC[["BTC-USD"]]
    live = {"BTC-USD": 90_300.0}
    with_sunday = _replayed(log)
    # 일요일 입금은 BTC 의 전일(일요일) 마감에 이미 들어 있다 → 분모에 남는다
    pc = ps.portfolio_daily_change(with_sunday, raw, live, _MON, trade_log=log, market="US")
    assert pc.chg_pct == pytest.approx(
        ps.portfolio_daily_change(with_sunday, raw, live, _MON).chg_pct, abs=1e-6)


# ── E. 현금 중립 보유 등록은 이미 있던 현금을 지우지 않는다 ─────────────────────

def _registration(day, prior_deposit=5_000.0):
    return [_t(1, "2026-11-19", "CASH", "DEPOSIT", prior_deposit),
            _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0),
            # POST /holdings/MSFT 와 같은 모양 — 같은 날 같은 금액의 입금 + 매수
            _t(3, day, "CASH", "DEPOSIT", 4_000.0, memo="MSFT 보유 등록"),
            _t(4, day, "MSFT", "ADD", 10, 400.0, memo="보유 등록")]


@pytest.mark.parametrize("prior_deposit, prior_cash", [(5_000.0, 1_600.0), (13_400.0, 10_000.0)])
def test_e_registering_a_holding_today_keeps_the_cash_already_there(prior_deposit, prior_cash):
    """2026-11-30 운영자 결정: 보유 등록은 기록이지 성과가 아니다 — 오늘 등록한 수량은 오늘 손익도
    분모도 없다 (곡선은 그 값을 그날 가격의 현물 흐름으로 뺀다). 그래서 오늘 등록 = 등록 없음.
    이미 있던 현금은 그대로 분모에 남는다 (이 시험의 원래 요점). 어제 등록했으면 전 세션부터 가진
    것이라 그 등락이 들어간다."""
    today = _registration("2026-11-24", prior_deposit)
    yesterday = _registration("2026-11-23", prior_deposit)
    without = today[:2]
    assert _replayed(today)["CASH"]["q"] == pytest.approx(prior_cash)
    want = AAPL_CHG / (AAPL_PREV + prior_cash) * 100
    # 예전: 1,600 → 0 으로 깎여 0.9825% · 10,000 → 6,000 으로 깎여 0.5456%
    assert _pct(_replayed(today), today) == pytest.approx(want, abs=1e-3)
    assert _pct(_replayed(today), today) == pytest.approx(_pct(_replayed(without), without), abs=1e-4)
    assert _pct(_replayed(yesterday), yesterday) == pytest.approx(
        (AAPL_CHG + 10 * (403.0 - 400.0)) / (AAPL_PREV + 10 * 400.0 + prior_cash) * 100, abs=1e-3)


def test_e_the_first_day_rule_still_holds_after_the_floor_change():
    """새 계정의 오늘 입금 + 오늘 매수 — 입금이 매수를 치렀다. 분모는 그 매수 금액.

    2026-11-30 정의 변경: 1DAY 는 세션 하루의 TWRR 이고 그날 체결한 매매는 **체결가로** 센다
    (`portfolio_daily_change` docstring). 예전 기대값 1.249% 는 오늘 $353 에 산 10주가 어제
    종가 $349.08 부터 있었던 것처럼 잰 값이다 — 실제 오늘 손익은 10 × (353.44 − 353) = $4.40."""
    log = [_t(1, "2026-11-24", "CASH", "DEPOSIT", 10_000.0),
           _t(2, "2026-11-24", "AAPL", "ADD", 10, 353.0)]
    assert _pct(_replayed(log), log) == pytest.approx(10 * (353.44 - 353.0) / (10 * 353.0) * 100,
                                                      abs=1e-3)


# ── F. 일반 입금은 '원래 현금 먼저' — 놀고 있는 입금은 매매가 있는 날에도 1DAY 를 안 움직인다 ──

_ROT_BASE = [_t(1, "2026-11-19", "CASH", "DEPOSIT", 10_000.0),
             _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0),
             _t(3, "2026-11-19", "MSFT", "ADD", 10, 395.0)]           # 현금 2,650


def _rotation(day):
    """판 돈으로 산 교체 매매 — 매도 5주 $1,745 · 매수 4주 $1,600, 현금 순 +$145."""
    return [_t(4, day, "AAPL", "SOLD", 5, 349.0), _t(5, day, "MSFT", "ADD", 4, 400.0)]


def test_f_an_idle_deposit_on_a_self_funded_rotation_day_does_not_move_1day():
    """재검토 재현 1 — '입금 먼저' 규칙은 매도 대금을 안 봐서 $5,000 중 $1,600 을 분모에 남겼다."""
    dep = [_t(6, "2026-11-24", "CASH", "DEPOSIT", 5_000.0)]
    without = _pct(_replayed(_ROT_BASE + _rotation("2026-11-24")), _ROT_BASE + _rotation("2026-11-24"))
    log = _ROT_BASE + _rotation("2026-11-24") + dep
    yday = _ROT_BASE + _rotation("2026-11-23") + dep
    # 2026-11-30 정의 변경(그날 매매는 체결가로): 오늘 $349 에 판 5주는 어제 종가 $349.08 보다
    # $0.40 싸게 판 것이라 그만큼 오늘 손실이다 — 63.40 / 10,140.80. 어제 한 교체 매매는 그
    # 손실이 어제 몫이라 0.6292% 로 남는다 (예전에는 둘이 같다고 봤다).
    assert without == pytest.approx(63.4 / 10_140.8 * 100, abs=1e-4)
    # 예전(입금 먼저): 0.5434%
    assert _pct(_replayed(log), log) == pytest.approx(without, abs=1e-4)
    assert _pct(_replayed(yday), yday) == pytest.approx(0.6292, abs=1e-4)


def test_f_a_same_day_withdrawal_does_not_cancel_the_registration():
    """재검토 재현 2 — 순입출금(4,000 − 5,000 < 0)으로 면제를 재면 등록 입금까지 되돌렸다."""
    log0 = [_t(1, "2026-11-19", "CASH", "DEPOSIT", 15_000.0),
            _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0)]              # 현금 11,600

    def reg(d):
        return [_t(3, d, "CASH", "DEPOSIT", 4_000.0, memo="MSFT 보유 등록"),
                _t(4, d, "MSFT", "ADD", 10, 400.0, memo="보유 등록")]
    wd = [_t(5, "2026-11-24", "CASH", "WITHDRAW", 5_000.0)]
    no_wd = log0 + reg("2026-11-24")
    today = log0 + reg("2026-11-24") + wd
    yday = log0 + reg("2026-11-23") + wd
    want = _pct(_replayed(no_wd), no_wd)
    # 2026-11-30 운영자 결정: 오늘 등록한 MSFT 는 기록이라 오늘 손익·분모에 없다 → AAPL 만.
    assert want == pytest.approx(AAPL_CHG / (AAPL_PREV + 11_600.0) * 100, abs=1e-4)
    # 예전(순입출금 기준): 0.4877%
    assert _pct(_replayed(today), today) == pytest.approx(want, abs=1e-4)
    # 어제 등록했으면 전 세션부터 보유 — MSFT 등락이 들어간다 (출금은 여전히 분모를 안 바꾼다)
    assert _pct(_replayed(yday), yday) == pytest.approx(0.3855, abs=1e-4)


def test_f_an_idle_deposit_on_a_day_existing_cash_paid_for_the_buy():
    """원래 현금($5,000)으로 충분한 매수 날의 $1,000 입금은 그 매수를 치르지 않았다.

    '입금 먼저' 는 이 입금이 매수를 치렀다고 보고 원래 현금 $1,000 을 분모에 되살렸다
    (1,470 → 2,470). 매수를 전 세션 날짜로 옮겨도, 입금이 없어도 1,470 이다."""
    log0 = [_t(1, "2026-11-19", "CASH", "DEPOSIT", 8_400.0),
            _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0)]              # 현금 5,000
    buy = lambda d: [_t(3, d, "MSFT", "ADD", 10, 353.0)]                  # noqa: E731
    dep = [_t(4, "2026-11-24", "CASH", "DEPOSIT", 1_000.0)]
    without = log0 + buy("2026-11-24")
    log = log0 + buy("2026-11-24") + dep
    yday = log0 + buy("2026-11-23") + dep
    want = _pct(_replayed(without), without)
    # 2026-11-30 정의 변경(그날 매매는 체결가로): 오늘 $353 에 산 MSFT 10주는 어제 종가 $400 이
    # 아니라 체결가부터 잰다 — (43.60 + 10 × (403 − 353)) / (3,490.80 + 5,000). 어제 날짜로 산
    # 경우는 그 $470 이 어제 몫이라 오늘 값과 다르다 (예전에는 같다고 봤다).
    assert want == pytest.approx((AAPL_CHG + 10 * (403.0 - 353.0)) / (AAPL_PREV + 5_000.0) * 100, abs=1e-3)
    assert _pct(_replayed(log), log) == pytest.approx(want, abs=1e-4)
    assert _pct(_replayed(yday), yday) == pytest.approx(
        (AAPL_CHG + 10 * 3.0) / (AAPL_PREV + 10 * 400.0 + 1_470.0) * 100, abs=1e-3)


def test_f_a_registration_on_a_day_with_a_sale_is_still_cash_neutral():
    """보유 등록 + 같은 날 다른 종목 매도 — '매수금 − 매도 대금' 으로 재면 매도 대금이 등록
    매수를 치른 것이 돼 등록 입금 일부가 되돌려졌다. 등록을 전 세션 날짜로 한 것과 같아야 한다."""
    def log(d):
        return [_t(1, "2026-11-19", "CASH", "DEPOSIT", 5_000.0),
                _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0),
                _t(3, d, "CASH", "DEPOSIT", 4_000.0, memo="MSFT 보유 등록"),
                _t(4, d, "MSFT", "ADD", 10, 400.0, memo="보유 등록"),
                _t(5, "2026-11-24", "AAPL", "SOLD", 5, 349.0)]
    # 2026-11-30 운영자 결정: 오늘 등록은 기록 — 등록이 없는 것과 같다 (어제 등록과는 다르다).
    no_reg = [t for t in log("2026-11-24") if t["id"] not in (3, 4)]
    assert _pct(_replayed(log("2026-11-24")), log("2026-11-24")) == pytest.approx(
        _pct(_replayed(no_reg), no_reg), abs=1e-4)


def test_f_a_broken_registration_pair_is_an_ordinary_deposit():
    """등록 매수의 단가를 고쳐 금액이 안 맞으면 짝이 아니다 — 일반 입금(원래 현금 먼저)."""
    from backend.services.price_series import _registration_deposit_ids
    pair = _registration("2026-11-24")
    assert _registration_deposit_ids(pair, "US") == frozenset({3})
    edited = [{**t, "price": 410.0} if t["id"] == 4 else t for t in pair]
    assert _registration_deposit_ids(edited, "US") == frozenset()
    other_day = [{**t, "date": "2026-11-23"} if t["id"] == 4 else t for t in pair]
    assert _registration_deposit_ids(other_day, "US") == frozenset()
    # 매수 하나에 등록 입금 둘이 짝지어지지 않는다
    twice = pair + [_t(9, "2026-11-24", "CASH", "DEPOSIT", 4_000.0, memo="MSFT 보유 등록")]
    assert len(_registration_deposit_ids(twice, "US")) == 1


def test_f_an_unmarked_deposit_funds_a_buy_only_for_the_shortfall():
    """메모 없는 오늘 입금 $4,000 + 오늘 매수 $4,000, 원래 현금 $1,600 — 원래 현금이 먼저 치르고
    입금은 모자란 $2,400 만 치렀다. 원장 재생이 같은 매수를 어제 날짜로 받으면 오늘 입금에서
    정확히 그만큼만 당기는 것과 같은 값이다."""
    def log(d):
        return [_t(1, "2026-11-19", "CASH", "DEPOSIT", 5_000.0),
                _t(2, "2026-11-19", "AAPL", "ADD", 10, 340.0),
                _t(3, "2026-11-24", "CASH", "DEPOSIT", 4_000.0),
                _t(4, d, "MSFT", "ADD", 10, 400.0)]
    assert _pct(_replayed(log("2026-11-24")), log("2026-11-24")) == pytest.approx(
        _pct(_replayed(log("2026-11-23")), log("2026-11-23")), abs=1e-4)
