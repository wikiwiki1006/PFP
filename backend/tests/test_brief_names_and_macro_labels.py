"""
브리핑 종목명 (ISSUES L-1 · Q-26) 과 한국 매크로 블록의 지표 이름 (Q-23).

  · 한국 브리핑 소제목이 코드였다 — "005930.KS (-7.01%)", "005930·000660".
    프롬프트가 코드만 주고 형식도 `[Ticker]` 였다. 한국은 종목명을 싣고 종목명을 쓰게 한다.
  · 한국 매크로 PDF 가 "국고채 10년물 3.857% (전일 -2.38%)" 라고 썼다 — −2.38% 는 같은
    블록에 있던 미국 10년물의 등락이었다. 국고채(ECOS)에는 등락이 없다. 해외 줄에 머리를
    달고, 금리 등락은 bp 로 적고, 한국 지표 블록에 '등락 없음' 을 적는다.
"""
from __future__ import annotations

from datetime import date
from unittest import mock

import pandas as pd

from backend.services import ai_analysis, daily_report

_KR_PRICES = {
    "005930.KS": {"close": 71900, "chg_pct": -7.01, "day_pnl": -54_000, "pos_val": 719_000,
                  "sector": "Technology"},
    "000660.KS": {"close": 500_000, "chg_pct": 3.2, "day_pnl": 15_500, "pos_val": 1_000_000,
                  "sector": "Technology"},
    "__KOSPI": {"close": 2600, "chg_pct": -1.1},
    "__missing": {"373220.KS": "2026-11-21 종가 없음 (마지막 2026-11-20)"},
}
_KR_HOLDINGS = {"005930.KS": {"q": 10, "avg": 70000}, "000660.KS": {"q": 2, "avg": 400000},
                "373220.KS": {"q": 1, "avg": 400000}, "CASH": {"q": 1_000_000}}
_NAMES = {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스", "373220.KS": "LG에너지솔루션"}


def test_kr_brief_prompt_names_stocks_and_asks_for_names():
    # 섹션 1 (코드) — 종목명으로 적고, 데이터 없는 종목도 이름으로
    s1 = daily_report.snapshot_section(_KR_PRICES, "KR", names=_NAMES, stats={}, facts={})
    assert "삼성전자 -7.01%" in s1 and "SK하이닉스 +3.20%" in s1
    assert "* **데이터 없음:** LG에너지솔루션 — " in s1
    assert "005930.KS" not in s1
    # 섹션 2 공용 요약 프롬프트 — 종목명(코드)을 싣고 종목명으로 쓰게 한다
    rows = {t: daily_report._public_row(r) for t, r in _KR_PRICES.items() if not t.startswith("__")}
    p = daily_report._build_why_prompt(rows, {}, "KR", date(2026, 11, 21), names=_NAMES)
    assert "  삼성전자(005930.KS)" in p and "  SK하이닉스(000660.KS)" in p
    assert "종목명(괄호 앞 이름)으로 쓴다" in p


def test_us_brief_keeps_tickers():
    us = {"AAPL": {"close": 231.45, "chg_pct": 1.2, "day_pnl": 25.5, "pos_val": 2314.5,
                   "sector": "Technology"}, "__SPY": {"close": 560.0, "chg_pct": 0.3}}
    s1 = daily_report.snapshot_section(us, "US", stats={}, facts={})
    assert "AAPL +1.20%" in s1
    p = daily_report._build_why_prompt({"AAPL": daily_report._public_row(us["AAPL"])}, {}, "US",
                                       date(2026, 11, 21))
    assert "\n  AAPL\n" in p and "종목명(괄호 앞 이름)" not in p


def test_generate_passes_korean_names_to_the_prompt(monkeypatch):
    """공용 블록을 만드는 쪽이 한국 종목명을 찾아 요약 프롬프트에 넘긴다."""
    seen: dict = {}

    def fake_summarize(market, session, rows, news, **kw):
        seen.update(kw)
        return {t: "요약." for t in rows}

    monkeypatch.setattr(daily_report, "_summarize_news", fake_summarize)
    monkeypatch.setattr(daily_report, "_collect_news", lambda pd_, market="US": {})
    monkeypatch.setattr(daily_report, "_collect_korean_news", lambda *a, **k: "")
    monkeypatch.setattr(daily_report, "_ticker_stats", lambda days: {})
    monkeypatch.setattr("backend.services.markets.name_map_for", lambda t, m=None: _NAMES)
    rows = {t: daily_report._public_row(r) for t, r in _KR_PRICES.items() if not t.startswith("__")}
    out = daily_report._generate_why_blocks("KR", date(2026, 11, 21), rows, "key", lambda m: None)
    assert seen["names"] == _NAMES
    assert out["005930.KS"].startswith("### 📉 삼성전자 (-7.01%)")


# ── 한국 매크로 블록 ────────────────────────────────────────────────────────────

def _kr_market_block() -> str:
    idx = pd.bdate_range("2026-11-19", periods=2)
    frame = pd.DataFrame({
        "^KS11": [4853.85, 4900.0], "^KQ11": [644.51, 650.0], "USDKRW=X": [1346.13, 1350.0],
        "^GSPC": [6000.0, 6050.0], "^IXIC": [20000.0, 20100.0],
        "^TNX": [4.920, 4.803],
    }, index=idx)
    with mock.patch("backend.db.is_available", return_value=True), \
         mock.patch("backend.db.market_cache.get_prices_from_db", return_value=frame), \
         mock.patch("backend.services.market_data.volatility_index",
                    return_value={"value": 43.02, "change_pct": -3.1, "as_of": "2026-11-20"}), \
         mock.patch.object(ai_analysis, "build_macro_block", return_value="[한국 거시지표]\n  국고채 10년: 3.857%"):
        return ai_analysis.gather_yfinance_market_data("KR")


def test_kr_block_marks_foreign_rows_and_writes_rate_moves_in_bp():
    text = _kr_market_block()
    lines = text.splitlines()
    head = next(i for i, ln in enumerate(lines) if "해외 참고 지표" in ln)
    us10 = next(i for i, ln in enumerate(lines) if "미국 10년물 금리" in ln)
    kospi = next(i for i, ln in enumerate(lines) if ln.strip().startswith("KOSPI:"))
    assert kospi < head < us10, "foreign rows come after a heading that says they are not Korean"
    assert lines[us10].strip() == "미국 10년물 금리: 4.803% (전일 대비 -11.7bp)", lines[us10]
    assert "% d/d" not in lines[us10]


def test_kr_macro_block_says_it_has_no_daily_change():
    with mock.patch("backend.services.korea_macro.get_korea_macro", return_value={}), \
         mock.patch("backend.services.korea_macro.format_for_prompt",
                    return_value="[한국 거시지표]\n  국고채 10년: 3.857%"):
        block = ai_analysis.build_macro_block("KR")
    assert block.startswith("[한국 거시지표]\n  국고채 10년: 3.857%")
    assert "전일 대비 등락은 제공되지 않습니다" in block
