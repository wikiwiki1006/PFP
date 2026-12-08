"""
전날 브리핑 — 그 세션 마감의 보유로 손익을 잰다 · 날짜와 출처를 지어내지 않는다 · 매매 지시 대신
평가·권유 없이 사실만 쓴다 (QA 2026-11-30 · 운영자 결정 2026-12-08). 모델은 부르지 않는다.

QA 에서 본 것:
  · 미국 11-27 세션 브리핑에 11-30 에 산 NVDA 가 들어가고 11-30 에 2주 판 뒤의 AAPL 8주로 손익을
    쟀다 — '+$43.04 (가중 약 +0.73%)', 카드 '1DAY (11/27)' 와 다른 수.
  · 한국 11-27 브리핑이 11-30 에 5주 판 뒤의 삼성전자 15주로 쟀다 — +₩348,000 (+5.78%). 그날
    보유는 20주다.
  · 미국 브리핑이 '11월 30일 나스닥 +2.31% 반등' 을 근거로 썼다 (기준 세션 뒤 날짜).
  · 한국 브리핑 출처가 '연합뉴스 계열' · '국내 경제지'.
  · '현금 … 활용한 AAPL 단기 모멘텀 추가 편입 … 을 검토할 시점이다' 같은 직접 권유.

현금 개념은 2026-12-03 에 없어졌다 — 보유·합계·프롬프트에 현금이 없고, 1일 손익률의 분모는
전 세션 마감 **보유 종목** 평가액(+ 그날 매수 금액)이다 (`price_series.portfolio_daily_change`).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
import zoneinfo

import pandas as pd
import pytest

from backend.services import ai_analysis
from backend.services import cash_ledger as cl
from backend.services import daily_report as dr
from backend.services import market_calendar as mc

ET = zoneinfo.ZoneInfo("America/New_York")
KST = zoneinfo.ZoneInfo("Asia/Seoul")


@pytest.fixture(autouse=True)
def _seams(monkeypatch):
    start = date(2026, 10, 1)
    days = frozenset(start + timedelta(days=i) for i in range(90)
                     if (start + timedelta(days=i)).weekday() < 5)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: days)
    monkeypatch.setattr("backend.db.is_available", lambda: False)      # 즉시 재수집 경로를 끈다
    monkeypatch.setattr(dr, "_volatility_entry", lambda market: None)


def _t(i, d, ticker, typ, q, price=1.0, origin="user"):
    return {"id": i, "date": d, "ticker": ticker, "type": typ, "q": q, "price": price,
            "memo": None, "origin": origin}


def _replayed(log, market, sector="Tech"):
    st = cl.replay_ledger(log, market)
    return {t: {"q": p.qty, "avg": p.avg, "sector": sector} for t, p in st.held().items()}


def _frame(monkeypatch, cols: dict, dates: list[str]):
    df = pd.DataFrame(cols, index=pd.DatetimeIndex(dates), dtype=float)
    monkeypatch.setattr("backend.services.market_data.get_close_df", lambda *a, **kw: df)
    return df


# ── 미국: 11-30 장 전에 적은 매매는 11-27 브리핑에 없다 ────────────────────────────

US_NOW = datetime(2026, 11, 30, 0, 52, tzinfo=ET)
US_LOG = [
    _t(131, "2026-09-02", "AAPL", "ADD", 10, 210.5),
    _t(132, "2026-09-15", "MSFT", "ADD", 5, 405.25),
    _t(150, "2026-11-30", "AAPL", "SOLD", 2, 360.0),
    _t(151, "2026-11-30", "NVDA", "ADD", 4, 180.25),
]
US_COLS = {"AAPL": [355.58, 358.54], "MSFT": [489.93, 492.85], "NVDA": [149.29, 150.49],
           "SPY": [680.0, 691.0], "^VIX": [28.3, 23.81], "^TNX": [4.85, 4.94]}
US_DATES = ["2026-11-25", "2026-11-27"]                       # 11-26 추수감사절 휴장
US_CHG = 10 * (358.54 - 355.58) + 5 * (492.85 - 489.93)       # 11-27 보유: AAPL 10 · MSFT 5
US_PCT = US_CHG / (10 * 355.58 + 5 * 489.93) * 100


def test_us_brief_uses_the_holdings_at_the_session_close(monkeypatch):
    _frame(monkeypatch, US_COLS, US_DATES)
    now_h = _replayed(US_LOG, "US")
    assert now_h["AAPL"]["q"] == 8 and "NVDA" in now_h
    pd_ = dr._fetch_price_data(now_h, "US", now=US_NOW, trade_log=US_LOG)
    assert pd_["__session"] == "2026-11-27"
    assert "NVDA" not in pd_, "세션 뒤에 산 종목이 그 세션 브리핑에 들어갔다"
    assert pd_["AAPL"]["qty"] == 10 and pd_["MSFT"]["qty"] == 5
    assert "__cash" not in pd_
    # 합계는 화면 1DAY 카드와 같은 정의 — 예전 '+$43.04 (약 +0.73%)'
    assert pd_["__pnl"]["val"] == pytest.approx(US_CHG, abs=0.01)
    assert pd_["__pnl"]["pct"] == pytest.approx(US_PCT, abs=1e-3)

    # 섹션 1 은 코드가 지표로 쓴다 (2026-12-08)
    s1 = dr.snapshot_section(pd_, "US", stats={}, facts={})
    assert f"* **전일 손익:** +${US_CHG:,.2f} ({US_PCT:+.2f}%)" in s1
    assert "현금" not in s1, "현금 줄이 남았다 — 현금 개념이 없다"
    assert "NVDA" not in s1


def test_us_brief_without_the_ledger_keeps_the_old_contract(monkeypatch):
    """원장을 안 주는 호출자는 예전처럼 받은 보유 그대로 — 합계 줄도 예전 모양."""
    _frame(monkeypatch, US_COLS, US_DATES)
    now_h = _replayed(US_LOG, "US")
    pd_ = dr._fetch_price_data(now_h, "US", now=US_NOW)
    assert pd_["AAPL"]["qty"] == 8 and "NVDA" in pd_
    assert "__pnl" not in pd_ and "__cash" not in pd_


# ── 한국: 11-30 에 판 뒤의 수량이 아니라 11-27 의 20주 ───────────────────────────

HY, SS = "000660.KS", "005930.KS"
KR_NOW = datetime(2026, 11, 30, 12, 0, tzinfo=KST)
KR_LOG = [
    _t(134, "2026-09-01", SS, "ADD", 20, 55_000),
    _t(135, "2026-09-10", HY, "ADD", 3, 180_000),
    _t(137, "2026-11-30", SS, "SOLD", 5, 190_000),
]
KR_COLS = {HY: [1_033_000.0, 1_110_000.0], SS: [171_300.0, 179_100.0],
           "^KS11": [4_900.0, 5_112.0], "^KQ11": [700.0, 712.0], "USDKRW=X": [1_342.6, 1_333.23]}
KR_DATES = ["2026-11-26", "2026-11-27"]


def test_kr_brief_uses_the_session_quantity(monkeypatch):
    monkeypatch.setattr(mc, "last_settled_kr_session", lambda now=None: date(2026, 11, 27))
    _frame(monkeypatch, KR_COLS, KR_DATES)
    now_h = _replayed(KR_LOG, "KR")
    assert now_h[SS]["q"] == 15
    pd_ = dr._fetch_price_data(now_h, "KR", now=KR_NOW, trade_log=KR_LOG)
    assert pd_[SS]["qty"] == 20
    want = 3 * (1_110_000 - 1_033_000) + 20 * (179_100 - 171_300)        # 387,000 (예전 348,000)
    assert pd_["__pnl"]["val"] == pytest.approx(want)
    # 분모: 11-26 마감 보유 평가액 3 × 1,033,000 + 20 × 171,300 = 6,525,000 (현금 없음)
    assert pd_["__pnl"]["pct"] == pytest.approx(want / 6_525_000 * 100, abs=1e-3)
    assert pd_[SS]["day_pnl"] == pytest.approx(20 * 7_800)


def test_kr_trades_inside_the_session_count_at_execution_prices(monkeypatch):
    """세션(11-27) 안에 판 종목 — '세션 중 전량 매도' 로 남고 체결가 손익이 합계에 든다."""
    monkeypatch.setattr(mc, "last_settled_kr_session", lambda now=None: date(2026, 11, 27))
    _frame(monkeypatch, KR_COLS, KR_DATES)
    log = KR_LOG[:2] + [_t(140, "2026-11-27", HY, "SOLD", 3, 1_100_000)]
    now_h = _replayed(log, "KR")
    pd_ = dr._fetch_price_data(now_h, "KR", now=KR_NOW, trade_log=log)
    assert pd_[HY]["sold_in_session"] is True and pd_[HY]["pos_val"] == 0
    assert pd_[HY]["day_pnl"] == pytest.approx(3 * (1_100_000 - 1_033_000))
    s1 = dr.snapshot_section(pd_, "KR", stats={}, facts={})
    assert f"* **세션 중 매매:** {HY}(전량 매도) — 손익은 체결가 기준" in s1


# ── 프롬프트: 날짜 · 출처 · 표현 규칙 ─────────────────────────────────────────────

def _us_prompt(monkeypatch):
    _frame(monkeypatch, US_COLS, US_DATES)
    now_h = _replayed(US_LOG, "US")
    pd_ = dr._fetch_price_data(now_h, "US", now=US_NOW, trade_log=US_LOG)
    rows = {t: dr._public_row(r) for t, r in pd_.items() if not t.startswith("__")}
    return dr._build_why_prompt(rows, {}, "US", date(2026, 11, 27),
                                kr_press="- Nasdaq +2.31% on Nov 30 (Reuters)")


def test_prompt_pins_every_market_move_to_the_session_date(monkeypatch):
    p = _us_prompt(monkeypatch)
    label = dr.session_label(date(2026, 11, 27))
    assert f"모든 시장 등락(지수·종목의 %·포인트·종가)은 기준 세션 {label} 의 것이다" in p
    assert f"{label} 아닌 날짜의 지수·종목 등락이 있어도 인용하지 말고" in p


def test_prompt_requires_concrete_outlets(monkeypatch):
    p = _us_prompt(monkeypatch)
    assert "위 목록에 적힌 매체명을 그대로 옮긴다" in p
    assert "'웹 수집(매체 미상)'" in p
    assert "'연합뉴스 계열'" in p and "'국내 경제지'" in p      # 금지 예로 실린다


def test_prompt_carries_the_objective_tone_rule_not_review_suggestions(monkeypatch):
    """브리핑은 '점검해 볼 거리' 도 쓰지 않는다 — 평가·권유·전망 없이 사실 요약 (운영자 결정 2026-12-08)."""
    p = _us_prompt(monkeypatch)
    assert dr.OBJECTIVE_TONE_RULE in p
    assert dr.REVIEW_TONE_RULE not in p
    assert "좋은 예:" not in p and "검토해 볼 만합니다" not in p
    assert "[검토해 볼 만한 점]" not in p and "기회 포착" not in p


@pytest.mark.parametrize("sectors", [True, False])
def test_feedback_prompt_carries_the_review_tone_rule(sectors):
    p = ai_analysis._analyst_feedback_prompt(20.0, 1.1, 0.5, "기술 +1.2%", sectors, "KR")
    assert dr.REVIEW_TONE_RULE in p
    assert "매매 방향성" not in p


def test_web_collectors_ask_for_the_session_and_exact_outlets(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(dr, "_perplexity_search", lambda q, market="US": seen.append(q) or "")
    dr._collect_us_news(["AAPL"], date(2026, 11, 27))
    dr._collect_korean_news([SS], {SS: "삼성전자"}, date(2026, 11, 27))
    for q in seen:
        assert "Reference trading session: 2026-11-27" in q
        assert "exact outlet" in q and "never a generic label" in q


# ── 생성 뒤 점검: 고치지 않고 경고만 (운영자 결정 2026-11-30 — 자동 바꿔 쓰기는 지웠다) ──────

@pytest.mark.parametrize("text, hit", [
    ("지금 매수하세요.", "매수하세요"),
    ("현금으로 편입하라.", "편입하라"),
    ("비중을 늘려라", "비중을 늘려라"),
    ("추가 매수할 시점이다.", "매수할 시점이다"),
    ("포지션 조정을 권장", "포지션 조정을 권장"),
    ("AAPL 비중 확대를 권장합니다.", "권장합니다"),
    ("분할 매수를 추천드립니다.", "추천드립니다"),
])
def test_checker_flags_direct_advice(text, hit):
    assert hit in dr.check_review_tone(text)


@pytest.mark.parametrize("text", [
    "AAPL 비중을 다시 확인해 보는 것도 방법입니다. 금리 민감도 관점에서 점검해 볼 수 있습니다.",
    "현금 활용 여부를 살펴볼 여지가 있습니다.",
    # 검증 2026-11-30 의 오탐 — 서술 · 매매가 아닌 행동
    "당국이 공매도 자제를 권고함에 따라 거래가 줄었다.",
    "실적을 확인할 시점이다.",
    "애널리스트 추천 등급은 '매수' 15건이다.",
    "이 종목은 단기 트레이딩에는 비추천합니다.",
])
def test_checker_leaves_review_style_and_narration_alone(text):
    assert dr.check_review_tone(text) == []


def test_there_is_no_automatic_rewriting_any_more():
    """제3자 발언·인용·제목을 바꿔 사실을 고쳤다 ('비추천합니다' → '비검토해 볼 만합니다')."""
    assert not hasattr(dr, "soften_review_tone")
    quoted = "「삼성전자, 지금 매수 추천합니다」 (한국경제 / 11/27) · 금융위원회는 투자 자제를 권고한다."
    assert dr.review_tone_pass(quoted, "시험") == quoted


def test_tone_rule_keeps_third_party_words_verbatim():
    rule = dr.REVIEW_TONE_RULE
    assert "'추천/권장/권고' 라는 말로 쓰지 마라" in rule
    assert "누가 한 말인지 밝혀 원문" in rule and "기사 제목은 따옴표 안에 원문 그대로" in rule


def test_generation_pass_regenerates_then_drops_advice_sentences(monkeypatch, caplog):
    """공용 요약이 표현 규칙을 어기면 한 번 다시 묻고, 그래도면 그 문장을 빼고 경고한다 (조용히 통과 금지)."""
    from backend.services import brief_digest
    from backend.services import market_data as md
    with md._cache_lock:
        for k in [k for k in md._cache if str(k).startswith("shared:brief_")]:
            md._cache.pop(k, None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: {
        "AAPL": {"chg_pct": 0.8, "close": 201.6, "prev": 200.0, "qty": 1, "pos_val": 201.6, "day_pnl": 1.6,
                 "as_of": "2026-11-27"},
        "__date": "2026년 11월 27일 (금)", "__session": "2026-11-27", "__missing": {}})
    monkeypatch.setattr(dr, "_collect_news", lambda pd_, market="US": {"AAPL": [
        {"title": "Apple demand steady", "publisher": "CNBC", "time": "11/27 10:00 ET",
         "link": "https://www.cnbc.com/a"}]})
    monkeypatch.setattr(dr, "_collect_us_news", lambda t, s=None, **kw: "")
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {})
    monkeypatch.setattr(dr, "_ticker_facts", lambda days: {})
    monkeypatch.setattr(brief_digest, "big_events", lambda market, **kw: {"status": "ok", "md": "* x [W1]",
                                                                         "session": "2026-11-30"})
    calls: list[str] = []
    body = ("애플 수요가 유지됐다고 보도됐다 [N1]. AAPL 비중 확대를 권장합니다. 지금 매수하세요. "
            "(국내 경제지 / 11/27)")

    def model(api_key, prompt, **kw):
        calls.append(prompt)
        return f"=== 블록: AAPL ===\n{body}"

    monkeypatch.setattr(dr, "_call_brief_model", model)
    with caplog.at_level(logging.INFO, logger="backend.services.daily_report"):
        report, _ = dr.generate_daily_report({"AAPL": {"q": 1, "avg": 1}}, lambda m: None, "US",
                                             trade_log=[])
    assert len(calls) == 2 and "직전 답이 표현 규칙을 어겼다" in calls[1]
    assert "애플 수요가 유지됐다고 보도됐다" in report
    assert "권장합니다" not in report and "매수하세요" not in report
    warned = " ".join(r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)
    assert "권장합니다" in warned and "매수하세요" in warned and "문장 2개를 뺐다" in warned
    assert "국내 경제지" in warned
    with md._cache_lock:
        for k in [k for k in md._cache if str(k).startswith("shared:brief_")]:
            md._cache.pop(k, None)


# ── 브리핑의 종목 줄 합 = 합계 (세션 뒤 기록이 섞여도) ─────────────────────────────

_BASE = US_LOG[:2]          # AAPL 10 · MSFT 5 — 11-27 뒤 사건 없음


def _rows_and_total(log):
    now_h = _replayed(log, "US")
    pd_ = dr._fetch_price_data(now_h, "US", now=US_NOW, trade_log=log)
    rows = {k: v for k, v in pd_.items() if not k.startswith("__")}
    return rows, pd_["__pnl"]


@pytest.mark.parametrize("late", [
    # 월요일 장 전의 ✎ 수정 (예전: AAPL 줄 +$59.20 · 합계 +0.5875%)
    [_t(200, "2026-11-30", "AAPL", "ADJUST", 10, 2_000.0)],
    # 월요일 장 전의 보유 등록 (예전: 합계 +0.5687%, 줄에는 NVDA 없음)
    [_t(201, "2026-11-30", "NVDA", "ADD", 20, 150.0, origin="registration")],
    # 옛 계정의 '원장 정정' (오늘 날짜, 표식 없는 옛 행)
    [{**_t(200, "2026-11-30", "AAPL", "ADJUST", 2, 400.0), "origin": None, "memo": "원장 정정"}],
], ids=["late-adjust", "late-registration", "legacy-reconcile"])
def test_brief_rows_add_up_to_the_total(monkeypatch, late):
    _frame(monkeypatch, US_COLS, US_DATES)
    rows, total = _rows_and_total(_BASE + late)
    assert set(rows) == {"AAPL", "MSFT"}
    assert rows["AAPL"]["qty"] == 10
    assert rows["AAPL"]["day_pnl"] == pytest.approx(10 * (358.54 - 355.58), abs=0.01)
    assert sum(r["day_pnl"] for r in rows.values()) == pytest.approx(total["val"], abs=0.01)
    assert total["val"] == pytest.approx(US_CHG, abs=0.01)
    assert total["pct"] == pytest.approx(US_PCT, abs=1e-3)


# ── 시세를 못 받은 것과 그 세션에 보유가 없었던 것은 다른 말이다 ─────────────────────

def test_price_failure_says_prices_not_holdings(monkeypatch, caplog):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr("backend.services.market_data.get_close_df", lambda *a, **kw: pd.DataFrame())
    now_h = _replayed(_BASE, "US")
    with caplog.at_level(logging.WARNING, logger="backend.services.daily_report"), \
            pytest.raises(RuntimeError) as ei:
        dr.generate_daily_report(now_h, lambda m: None, "US", trade_log=_BASE)
    msg = str(ei.value)
    assert msg.startswith("가격 데이터를 가져오지 못했습니다.") and "시세" in msg
    assert "보유한 종목이 없습니다" not in msg
    assert any("시세 프레임이 비었다" in r.getMessage() for r in caplog.records)
    from backend.routers.reports import _BRIEF_USER_REASONS
    from backend.routers._errors import user_sentence
    assert user_sentence(ei.value, _BRIEF_USER_REASONS) == msg       # 사용자에게 그대로 간다


def test_no_holdings_at_the_session_keeps_its_own_message(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    _frame(monkeypatch, US_COLS, US_DATES)
    log = [_t(2, "2026-11-30", "AAPL", "ADD", 10, 360.0)]
    monkeypatch.setattr(dr, "_brief_session", lambda market, now: date(2026, 11, 27))
    with pytest.raises(RuntimeError) as ei:
        dr.generate_daily_report(_replayed(log, "US"), lambda m: None, "US", trade_log=log)
    assert "그 세션에 보유한 종목이 없습니다" in str(ei.value)
