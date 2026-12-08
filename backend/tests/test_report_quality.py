"""
리포트 품질 — 입력 정리 + 출력 규칙 검사 + 한 번 고쳐 쓰기 (ISSUES Q-22 · Q-23).

운영자 결정(2026-11-23): 사실 확인용 두 번째 LLM 패스는 하지 않는다. 대신
  (1) 입력 정리 — 비현실적인 재무 값은 넘기지 않는다 (`FUNDAMENTAL_BOUNDS`),
      영문 단위가 붙은 원화 금액은 조·억·만으로 바꿔 넘긴다 (`normalize_krw_amounts`)
  (2) 출력 규칙 검사 — `check_report` 가 기계적으로 잰다. 걸리면 문제가 된 섹션만
      **한 번** 고쳐 쓰게 하고, 그래도 남으면 경고를 붙여 낸다 (조용히 내보내지 않는다).

모델은 부르지 않는다. 고쳐 쓰기 경로는 모델 대역(함수)으로 잰다.
실제 사례는 첫 사용자 점검(2026-11-22)과 dev DB 의 저장본에서 가져왔다:
  SK하이닉스 forwardPE 2.069 / Bear ₩2,640,000 > 현재 ₩1,443,000 / X 섹션 없음,
  조선 KPI 표 "₩437.7bn", 산업 HEADER 를 표로 쓴 것.
"""
from __future__ import annotations

import pandas as pd
import pytest

from backend.services import report_writer as rw
from backend.services.job_store import JobCancelled


# ── 입력: 재무 값 경계 표 ────────────────────────────────────────────────────────

@pytest.mark.parametrize("field, value, ok", [
    ("trailingPE", 0, False), ("trailingPE", -12.5, False), ("trailingPE", 0.01, True),
    ("trailingPE", 999.9, True), ("trailingPE", 1000, False),
    ("forwardPE", 1000, False), ("forwardPE", 25.0, True),
    ("dividendYield", 0, True), ("dividendYield", 25, True), ("dividendYield", 25.01, False),
    ("dividendYield", -0.1, False),
    ("marketCap", 0, False), ("marketCap", -1e9, False), ("marketCap", 1.0, True),
    ("currentPrice", 0, False), ("currentPrice", 71900, True),
    ("beta", 5, True), ("beta", 5.1, False), ("beta", -5, False),
    ("grossMargins", 1.0, True), ("grossMargins", 1.01, False), ("grossMargins", -1.0, True),
    ("profitMargins", 0.856, True), ("profitMargins", 1.2, False),
    ("revenueGrowth", 2.568, True), ("revenueGrowth", 10.5, False), ("revenueGrowth", -1.0, True),
    ("fullTimeEmployees", 0, False),
    ("unknownField", -1, True),          # 표에 없는 필드는 판단하지 않는다
    ("trailingPE", None, True),          # 값이 없으면 판단하지 않는다
])
def test_fundamental_bounds_table(field, value, ok):
    assert rw._in_bounds(field, value) is ok


def test_every_bound_has_a_label_and_a_sane_range():
    for field, b in rw.FUNDAMENTAL_BOUNDS.items():
        assert b.label, field
        if b.lo is not None and b.hi is not None:
            assert b.lo < b.hi, field


def _sk_hynix_raw(**over) -> dict:
    """dev DB 저장본(2026-10-13 SK하이닉스)의 yfinance 입력 모양."""
    raw = {"ticker": "000660.KS", "currentPrice": 1443000.0, "marketCap": 1026081981202432,
           "trailingPE": None, "forwardPE": 2.069, "dividendYield": 0.09,
           "profitMargins": 0.85619, "revenueGrowth": 2.568, "targetMeanPrice": 3141024.8,
           "fiftyTwoWeekHigh": 2987000.0, "fiftyTwoWeekLow": 406500.0,
           "currency": "KRW", "financialCurrency": "KRW"}
    raw.update(over)
    return raw


_SK_ANNUAL = {"2025": {"net_income": 42.92e12}, "2024": {"net_income": 19.79e12}}


def test_forward_pe_far_below_market_cap_over_net_income_is_dropped():
    """trailingPE 가 없어도 시총 ÷ 최근 연간 순이익(≈23.9x)과 비교해 2.069 를 거른다."""
    raw = _sk_hynix_raw()
    dropped = rw._sanitize_fundamentals(raw, _SK_ANNUAL)
    assert raw["forwardPE"] is None
    assert [d["field"] for d in dropped] == ["forwardPE"]
    assert "2025년 순이익" in dropped[0]["reason"]
    assert dropped[0]["value"] == 2.069, "원래 값은 응답·로그용으로 남는다"


def test_forward_pe_is_checked_against_trailing_when_present():
    raw = {"currentPrice": 100.0, "trailingPE": 30.0, "forwardPE": 5.0}
    assert [d["field"] for d in rw._sanitize_fundamentals(raw)] == ["forwardPE"]
    kept = {"currentPrice": 96.99, "trailingPE": 28.53, "forwardPE": 27.49}   # KO
    assert rw._sanitize_fundamentals(kept) == [] and kept["forwardPE"] == 27.49


def test_a_plausible_korean_forward_pe_survives():
    """대조군 — LIG디펜스 29.0x (시총 ₩15.47조 ÷ 순이익 ₩5,000억 ≈ 31x)."""
    raw = _sk_hynix_raw(forwardPE=29.02, marketCap=15.47e12)
    assert rw._sanitize_fundamentals(raw, {"2025": {"net_income": 0.5e12}}) == []


def test_target_prices_outside_five_times_are_dropped():
    raw = {"currentPrice": 100.0, "targetMeanPrice": 600.0, "targetLowPrice": 90.0}
    dropped = rw._sanitize_fundamentals(raw)
    assert [d["field"] for d in dropped] == ["targetMeanPrice"] and raw["targetLowPrice"] == 90.0


def test_inverted_52_week_range_is_dropped():
    raw = {"fiftyTwoWeekHigh": 50.0, "fiftyTwoWeekLow": 80.0}
    rw._sanitize_fundamentals(raw)
    assert raw["fiftyTwoWeekHigh"] is None and raw["fiftyTwoWeekLow"] is None


def test_equity_block_says_unknown_instead_of_quoting_the_bad_value(monkeypatch):
    """yfinance 경로 전체 — 프롬프트에 Forward P/E 줄이 없고 '확인 불가' 가 있다."""
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 22일")
    monkeypatch.setattr("backend.services.korea_universe.lookup",
                        lambda t: {"name": "SK하이닉스"})
    # 한국 종목의 야후 forwardPE 는 이제 kr_valuation 이 먼저 버린다 — 이 테스트는 공급자가
    # 엉터리 값을 줬을 때의 정리(_sanitize_fundamentals)를 재므로 그 단계를 건너뛴다.
    monkeypatch.setattr("backend.services.kr_valuation.apply_kr_valuation",
                        lambda sym, info: dict(info or {}))
    fin =pd.DataFrame({pd.Timestamp("2025-12-31"): [97.15e12, 42.92e12],
                        pd.Timestamp("2024-12-31"): [66.19e12, 19.79e12]},
                       index=["Total Revenue", "Net Income"])

    class _T:
        info = {"longName": "SK hynix Inc.", "currency": "KRW", "financialCurrency": "KRW",
                "currentPrice": 1443000.0, "marketCap": 1026081981202432, "forwardPE": 2.069,
                "dividendYield": 0.09}
        financials = fin
    monkeypatch.setattr(rw.yf, "Ticker", lambda t: _T())
    name, text, raw = rw.gather_equity_yfinance("000660.KS", "KR")
    assert name == "SK하이닉스"
    assert "Forward P/E" not in text.split("【확인 불가")[0], text
    assert "Forward P/E: 확인 불가" in text and "2.069" not in text and "2.1x" not in text
    assert raw["forwardPE"] is None and raw["data_quality"][0]["field"] == "forwardPE"
    assert "현재주가: ₩1,443,000 [A]" in text


def test_industry_coverage_drops_implausible_values(monkeypatch):
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 22일")
    monkeypatch.setattr("backend.services.market_data.get_close_df",
                        lambda *a, **k: pd.DataFrame())
    monkeypatch.setattr("backend.services.korea_universe.lookup", lambda t: {"name": "HD현대중공업"})
    monkeypatch.setattr("backend.services.kr_valuation.fetch_kr_valuation", lambda sym, live_price=None: None)

    class _T:
        info = {"shortName": "HD HHI", "currency": "KRW", "currentPrice": 400000.0,
                "marketCap": 35e12, "trailingPE": -40.0, "revenueGrowth": 0.12}
    monkeypatch.setattr(rw.yf, "Ticker", lambda t: _T())
    meta = {"name_kr": "조선 & 기계", "benchmark": "KRX 조선", "coverage": "329180.KS"}
    text, raw = rw.gather_industry_yfinance(meta, "KR")
    line = next(ln for ln in text.splitlines() if "329180.KS" in ln)
    assert "P/E" not in line.split("확인 불가")[0] and "확인 불가: Trailing P/E" in line, line
    assert raw["coverage_data"]["329180.KS"]["trailingPE"] is None


def test_industry_market_index_fallback_is_not_called_the_benchmark(monkeypatch):
    """조선 리포트가 KOSPI +40.7% 를 '조선 섹터' 벤치마크로 적었다 (Q-23)."""
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 22일")
    idx = pd.bdate_range("2025-11-21", periods=3)
    monkeypatch.setattr("backend.services.market_data.get_close_df",
                        lambda *a, **k: pd.DataFrame({"^KS11": [3000.0, 3500.0, 4221.0]}, index=idx))
    meta = {"name_kr": "조선 & 기계", "benchmark": "KRX 조선", "coverage": ""}
    text, _ = rw.gather_industry_yfinance(meta, "KR")
    assert "시장 전체 지수 1년 수익률" in text and "벤치마크 성과로 쓰지 말 것" in text
    assert "【벤치마크 ETF 1년 수익률】" not in text


# ── 입력: 원화 영문 단위 정리 ────────────────────────────────────────────────────

@pytest.mark.parametrize("text, expected", [
    ("operating profit of KRW 11.4 trillion", "operating profit of ₩11.40조"),
    ("W437.7 billion order", "₩4,377.00억 order"),            # billion 은 10억 — 437.7억이 아니다
    ("₩130.5bn을", "₩1,305.00억을"),
    ("437.7 billion won", "₩4,377.00억"),
    ("437.7bn 원", "₩4,377.00억"),
    ("Samsung (KRW 1.2tn)", "Samsung (₩1.20조)"),
    ("₩500B.", "₩5,000.00억."),
    ("₩5m", "₩500만"),
    # 건드리지 않는 것
    ("$3.2 billion", "$3.2 billion"),
    ("KRW 71,900", "KRW 71,900"),
    ("₩71,900 M&A", "₩71,900 M&A"),
    ("₩1,026조", "₩1,026조"),
    ("W3C standard", "W3C standard"),
    ("₩2.5 Bear", "₩2.5 Bear"),
])
def test_normalize_krw_amounts(text, expected):
    assert rw.normalize_krw_amounts(text) == expected


def test_perplexity_results_reach_the_model_in_korean_units(monkeypatch):
    from backend.services import perplexity
    body = {"choices": [{"message": {"content": "Hanwha Ocean booked KRW 437.7 billion."}}]}
    monkeypatch.setattr(perplexity, "_post", lambda *a, **k: body)
    assert perplexity.search("q", market="KR") == "Hanwha Ocean booked ₩4,377.00억."
    assert perplexity.search("q", market="KR", normalize_krw=False) == \
        "Hanwha Ocean booked KRW 437.7 billion."


# ── 출력: HEADER · 금액 읽기 ─────────────────────────────────────────────────────

@pytest.mark.parametrize("header", [
    "투자의견: BUY\n현재주가: ₩1,443,000 [A]\nBull 목표주가: ₩4,000,000\nBear 목표주가: ₩2,640,000",
    "**투자의견:** BUY\n\n**현재주가:** ₩1,443,000 [A]\n\n**Bull 목표주가:** ₩4,000,000\n\n**Bear 목표주가:** ₩2,640,000",
    "**투자의견**: BUY\n- **현재주가**: ₩1,443,000 [A]\n- Bull 목표주가: ₩4,000,000\n- Bear 목표주가: ₩2,640,000",
    "| 항목 | 수치 |\n| --- | --- |\n| **투자의견** | BUY |\n| **현재주가** | ₩1,443,000 [A] |\n"
    "| **Bull 목표주가** | ₩4,000,000 |\n| **Bear 목표주가** | ₩2,640,000 |",
    "```\n투자의견:     BUY\n현재주가:     ₩1,443,000 [A]\nBull 목표주가: ₩4,000,000\nBear 목표주가: ₩2,640,000\n```",
])
def test_header_fields_reads_every_shape_the_model_wrote(header):
    f = rw.header_fields(header)
    assert f["opinion"] == "BUY"
    assert f["price"].startswith("₩1,443,000")
    assert f["bull"] == "₩4,000,000" and f["bear"] == "₩2,640,000"


def test_industry_header_table_is_read():
    """dev DB 저장본(AI 데이터센터 연결 인프라)의 표 모양 HEADER."""
    f = rw.header_fields("| 항목 | 수치 |\n| --- | --- |\n| **의견** | OVERWEIGHT |\n"
                         "| **12개월 수익률 전망** | +38.5% [E] |\n| **Bull Case** | +72% |\n"
                         "| **Bear Case** | −31% |")
    assert f == {"opinion": "OVERWEIGHT", "ret12m": "+38.5% [E]", "bull": "+72%", "bear": "−31%"}


@pytest.mark.parametrize("text, value, currency, unit", [
    ("₩1,443,000 [A]", 1443000.0, "KRW", None),
    ("$4.20T", 4.2e12, "USD", "T"),
    ("$417.24B [A]", 417.24e9, "USD", "B"),
    ("₩1,026.08조 [A]", 1026.08e12, "KRW", "조"),
    ("₩1조 2,000억", 1.2e12, "KRW", "조"),
    ("1,443,000원", 1443000.0, "KRW", None),
    ("2026-10-13 기준 ₩1,443,000", 1443000.0, "KRW", None),
    ("−₩5,334억", -5334e8, "KRW", "억"),
    ("$550 (−8%)", 550.0, "USD", None),
])
def test_parse_money(text, value, currency, unit):
    m = rw.parse_money(text)
    assert m is not None and m.value == pytest.approx(value) and m.currency == currency and m.unit == unit


@pytest.mark.parametrize("text, value", [("+72%", 72.0), ("−31% [E]", -31.0), ("-5.5%", -5.5),
                                         ("없음", None)])
def test_parse_pct(text, value):
    assert rw.parse_pct(text) == value


# ── 출력: 규칙 검사 ──────────────────────────────────────────────────────────────

def _equity(header: str, *, drop: tuple = (), extra: dict | None = None) -> str:
    """HEADER + II~X 를 갖춘 종목 리포트. `drop` 의 섹션은 빼고, `extra` 로 본문을 바꾼다."""
    parts = ["## HEADER", header, ""]
    for sid, title in rw.EQUITY_SECTIONS[1:]:
        if sid in drop:
            continue
        body = (extra or {}).get(sid, f"{title} 본문이다. 사십 자를 넘기도록 내용을 충분히 적어 둔다.")
        parts += [f"## {title}", body, ""]
    return "\n".join(parts)


_KR_HEADER = ("투자의견: BUY\n현재주가: ₩1,443,000 [A]\n시가총액: ₩1,026.08조 [A]\n"
              "Bull 목표주가: ₩2,000,000\nBear 목표주가: ₩1,100,000")
_KR_FACTS = {"price": 1443000.0, "market_cap": 1026081981202432, "currency": "KRW"}


def _codes(issues):
    return sorted((i["code"], i["section"]) for i in issues)


def test_a_clean_report_passes():
    assert rw.check_report(_equity(_KR_HEADER), kind="equity", market="KR", facts=_KR_FACTS) == []


def test_won_with_bn_is_caught_where_it_was_written():
    raw = _equity(_KR_HEADER, extra={"VI": "| KPI | 값 |\n| --- | --- |\n| 수주잔고 | ₩437.7bn [A] |"})
    issues = rw.check_report(raw, kind="equity", market="KR", facts=_KR_FACTS)
    assert _codes(issues) == [("krw_unit", "VI")]
    assert "₩437.7bn" in issues[0]["message"]


def test_bear_target_above_the_price_is_caught():
    """SK하이닉스 저장본 — Bull ₩4,000,000 · 현재 ₩1,443,000 · Bear ₩2,640,000."""
    header = _KR_HEADER.replace("₩2,000,000", "₩4,000,000").replace("₩1,100,000", "₩2,640,000")
    issues = rw.check_report(_equity(header), kind="equity", market="KR", facts=_KR_FACTS)
    assert _codes(issues) == [("target_order", "HEADER")]
    assert "Bear ₩2,640,000" in issues[0]["message"]


def test_bull_below_the_price_is_caught_too():
    header = _KR_HEADER.replace("₩2,000,000", "₩1,400,000")
    assert _codes(rw.check_report(_equity(header), kind="equity", market="KR",
                                  facts=_KR_FACTS)) == [("target_order", "HEADER")]


def test_targets_without_a_valuation_section_are_caught():
    issues = rw.check_report(_equity(_KR_HEADER, drop=("IX",)), kind="equity", market="KR",
                             facts=_KR_FACTS)
    assert _codes(issues) == [("missing_section", "IX")]
    assert "적정주가 산출" in issues[0]["message"]


def test_header_price_and_market_cap_must_match_the_input():
    header = _KR_HEADER.replace("₩1,443,000", "₩1,600,000").replace("₩1,026.08조", "₩102.6조")
    codes = _codes(rw.check_report(_equity(header), kind="equity", market="KR", facts=_KR_FACTS))
    assert ("price_mismatch", "HEADER") in codes and ("mcap_mismatch", "HEADER") in codes


def test_rounding_inside_the_tolerance_is_not_a_mismatch():
    header = _KR_HEADER.replace("₩1,026.08조", "₩1,026조")
    assert rw.check_report(_equity(header), kind="equity", market="KR", facts=_KR_FACTS) == []


def test_dollar_sign_on_a_won_stock_and_price_in_jo_are_caught():
    header = _KR_HEADER.replace("Bear 목표주가: ₩1,100,000", "Bear 목표주가: ₩1.1조") \
                       .replace("Bull 목표주가: ₩2,000,000", "Bull 목표주가: $2,000")
    codes = _codes(rw.check_report(_equity(header), kind="equity", market="KR", facts=_KR_FACTS))
    assert ("currency_mismatch", "HEADER") in codes and ("price_unit", "HEADER") in codes


def test_conclusion_must_repeat_the_header_targets():
    x = "결론이다. **최종 투자의견: BUY | 목표주가: ₩2,500,000 (Bull) / ₩1,100,000 (Bear)**"
    issues = rw.check_report(_equity(_KR_HEADER, extra={"X": x}), kind="equity", market="KR",
                             facts=_KR_FACTS)
    assert _codes(issues) == [("conclusion_mismatch", "X")]


def test_missing_header_fields_are_named():
    header = "투자의견: BUY\n현재주가: ₩1,443,000 [A]"
    issues = rw.check_report(_equity(header), kind="equity", market="KR", facts=_KR_FACTS)
    assert {i["message"] for i in issues} >= {"HEADER 에 'Bull 목표주가' 값이 없습니다.",
                                              "HEADER 에 'Bear 목표주가' 값이 없습니다.",
                                              "HEADER 에 '시가총액' 값이 없습니다."}


def test_a_us_report_is_checked_in_dollars():
    header = ("투자의견: HOLD\n현재주가: $424.00 [A]\n시가총액: $690.50B [A]\n"
              "Bull 목표주가: $520.00\nBear 목표주가: $550.00")          # AMD 사례
    facts = {"price": 424.0, "market_cap": 690.5e9, "currency": "USD"}
    assert _codes(rw.check_report(_equity(header), kind="equity", market="US", facts=facts)) == \
        [("target_order", "HEADER")]


def _industry(header: str, *, drop: tuple = ()) -> str:
    parts = ["# 조선 & 기계 산업 리포트", "## LENS CAPITAL RESEARCH | 2026년 11월 22일", "---",
             "## HEADER", header, ""]
    for sid, title in rw.INDUSTRY_SECTIONS[1:]:
        if sid not in drop:
            parts += [f"## {title}", f"{title} 본문이다. 사십 자를 넘기도록 내용을 충분히 적어 둔다.", ""]
    return "\n".join(parts)


def test_industry_report_with_title_lines_and_a_table_header_passes():
    header = "| 항목 | 수치 |\n| --- | --- |\n| **의견** | OVERWEIGHT |\n| **Bull** | +32% |\n| **Bear** | −15% |"
    assert rw.check_report(_industry(header), kind="industry", market="KR") == []


def test_industry_bear_must_be_negative():
    issues = rw.check_report(_industry("의견: OVERWEIGHT\nBull: +30%\nBear: +5%"),
                             kind="industry", market="KR")
    assert _codes(issues) == [("bull_bear_sign", "HEADER")]


def test_industry_missing_section_is_caught():
    issues = rw.check_report(_industry("의견: NEUTRAL\nBull: +10%\nBear: −10%", drop=("VI",)),
                             kind="industry", market="KR")
    assert _codes(issues) == [("missing_section", "VI")]


def test_the_warning_block_is_not_checked_again():
    """경고 문장이 '₩437.7bn' 을 인용한다 — 다시 검사할 때(캐시 재사용) 그걸 또 잡으면 안 된다."""
    raw = _equity(_KR_HEADER) + "\n\n" + rw._quality_warning_block(
        ["원화 금액에 영문 단위가 쓰였습니다 ('₩437.7bn')"])
    assert rw.check_report(raw, kind="equity", market="KR", facts=_KR_FACTS) == []


# ── 한 번 고쳐 쓰기 ──────────────────────────────────────────────────────────────

_BROKEN = _equity(_KR_HEADER.replace("₩1,100,000", "₩2,640,000"), drop=("X",))
_FIXED = ("## HEADER\n" + _KR_HEADER + "\n\n"
          "## II. 투자의견 요약 (Executive Summary)\n고친 요약이다. Bear ₩1,100,000 으로 내렸다. 충분히 길게 적는다.\n\n"
          "## X. 종합 결론 (Conclusion)\n새로 쓴 결론이다. "
          "**최종 투자의견: BUY | 목표주가: ₩2,000,000 (Bull) / ₩1,100,000 (Bear)**\n")


class _Model:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        out = self.outputs.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out


def _templates():
    return rw._template_blocks(rw._equity_prompt_part1("000660.KS", "SK하이닉스", "KR") + "\n"
                               + rw._equity_prompt_part2("000660.KS", "SK하이닉스", "KR"))


def test_a_clean_report_is_not_sent_back():
    model = _Model()
    raw, warnings, repaired = rw._quality_pass(_equity(_KR_HEADER), kind="equity", market="KR",
                                               facts=_KR_FACTS, templates=_templates(), repair=model)
    assert model.prompts == [] and warnings == [] and repaired is False


def test_won_units_are_fixed_in_place_without_asking_the_model(caplog):
    """₩437.7bn = ₩4,377억 — 환산이 정확하니 고쳐 쓰기 한 번을 쓰지 않는다."""
    import logging
    raw = _equity(_KR_HEADER, extra={"VI": "| KPI | 값 |\n| --- | --- |\n| 수주잔고 | ₩437.7bn [A] |"})
    model = _Model()
    with caplog.at_level(logging.INFO):
        out, warnings, repaired = rw._quality_pass(raw, kind="equity", market="KR", facts=_KR_FACTS,
                                                   templates=_templates(), repair=model)
    assert model.prompts == [] and warnings == [] and repaired is False
    assert "₩4,377.00억 [A]" in out and "bn" not in out
    assert any("원화 영문 단위 1건" in r.getMessage() for r in caplog.records)


def test_one_repair_fixes_only_the_offending_sections():
    model = _Model(_FIXED)
    raw, warnings, repaired = rw._quality_pass(_BROKEN, kind="equity", market="KR",
                                               facts=_KR_FACTS, templates=_templates(), repair=model)
    assert len(model.prompts) == 1
    prompt = model.prompts[0]
    assert "[다시 쓸 섹션] HEADER, II, X" in prompt
    assert "Bear ₩2,640,000" in prompt, "the problem is stated"
    assert "## X. 종합 결론 (Conclusion)" in prompt and "[결론 3~4문장]" in prompt, \
        "a missing section is asked for in the template's format"
    assert "## VI." not in prompt, "sections without problems are not sent"
    assert warnings == [] and repaired is True
    ids = [rw._key_id(k) for k, _ in rw.section_list(raw)]
    assert ids == [sid for sid, _ in rw.EQUITY_SECTIONS], "order kept, X inserted at the end"
    assert "고친 요약이다" in raw and "VI. 재무제표 & KPI 분석 (Financials) 본문이다" in raw


def test_a_missing_conclusion_is_written_against_the_decided_header():
    """X 만 새로 쓰게 했더니 HEADER 를 못 보고 다른 목표주가를 썼다 (2026-11-23 실측).
    HEADER 를 고치지 않을 때도 참고로 싣는다 — 그리고 모델이 그걸 되풀이해도 원문 HEADER 는 그대로."""
    raw = _equity(_KR_HEADER, drop=("X",))
    echo = ("## HEADER\n투자의견: SELL\n\n## X. 종합 결론 (Conclusion)\n결론이다. "
            "**최종 투자의견: BUY | 목표주가: ₩2,000,000 (Bull) / ₩1,100,000 (Bear)**\n")
    model = _Model(echo)
    out, warnings, repaired = rw._quality_pass(raw, kind="equity", market="KR", facts=_KR_FACTS,
                                               templates=_templates(), repair=model)
    assert "[다시 쓸 섹션] X" in model.prompts[0]
    assert "확정된 HEADER" in model.prompts[0] and "Bull 목표주가: ₩2,000,000" in model.prompts[0]
    assert warnings == [] and repaired is True
    assert "투자의견: SELL" not in out, "HEADER was not a target, so the echo is ignored"


def test_problems_left_after_the_repair_are_attached_not_hidden():
    model = _Model(_FIXED.replace("Bear 목표주가: ₩1,100,000", "Bear 목표주가: ₩2,640,000"))
    raw, warnings, repaired = rw._quality_pass(_BROKEN, kind="equity", market="KR",
                                               facts=_KR_FACTS, templates=_templates(), repair=model)
    assert len(model.prompts) == 1, "only one repair call"
    assert warnings and any("목표주가 순서" in w for w in warnings)
    assert rw.QUALITY_WARNING_MARKER in raw.splitlines()[-len(warnings) - 1]
    assert raw.rstrip().endswith(warnings[-1])


def test_a_report_broken_beyond_repair_is_not_rewritten():
    model = _Model()
    raw, warnings, repaired = rw._quality_pass("본문만 있다", kind="equity", market="KR",
                                               facts=_KR_FACTS, templates=_templates(), repair=model)
    assert model.prompts == [], "rewriting 10 sections is a regeneration, not a repair"
    assert len(warnings) == len(rw.EQUITY_SECTIONS) and repaired is False
    assert rw.QUALITY_WARNING_MARKER in raw


def test_a_failed_repair_call_still_ships_with_warnings(caplog):
    model = _Model(RuntimeError("overloaded"))
    raw, warnings, repaired = rw._quality_pass(_BROKEN, kind="equity", market="KR",
                                               facts=_KR_FACTS, templates=_templates(), repair=model)
    assert warnings and repaired is False and rw.QUALITY_WARNING_MARKER in raw
    assert any("고쳐 쓰기 실패" in r.getMessage() for r in caplog.records)


def test_cancellation_during_the_repair_propagates():
    model = _Model(JobCancelled())
    with pytest.raises(JobCancelled):
        rw._quality_pass(_BROKEN, kind="equity", market="KR", facts=_KR_FACTS,
                         templates=_templates(), repair=model)


def test_repair_output_without_the_asked_sections_changes_nothing():
    model = _Model("죄송합니다. 다시 쓰겠습니다.")
    raw, warnings, repaired = rw._quality_pass(_BROKEN, kind="equity", market="KR",
                                               facts=_KR_FACTS, templates=_templates(), repair=model)
    assert repaired is False and warnings
    assert raw.startswith(_BROKEN.rstrip())


def test_splice_replaces_duplicates_and_keeps_title_lines_out():
    raw = "# 제목\n\n## HEADER\n옛 헤더\n\n## II. 요약\n옛 요약\n\n## II. 요약\n중복된 요약\n"
    out = rw._splice_sections(raw, "설명 문장\n## II. 요약\n새 요약\n", ["II"])
    assert out.count("## II.") == 1 and "새 요약" in out and "중복된 요약" not in out
    assert "설명 문장" not in out and out.startswith("# 제목")


# ── 리포트 생성 전체 — 모델 대역 ────────────────────────────────────────────────

_P1 = ("## HEADER\n" + _KR_HEADER.replace("₩1,100,000", "₩2,640,000") + "\n\n"
       + "\n".join(f"## {t}\n{t} 본문이다. 사십 자를 넘기도록 내용을 충분히 적어 둔다.\n"
                   for sid, t in rw.EQUITY_SECTIONS[1:5]))
_P2 = "\n".join(f"## {t}\n{t} 본문이다. 사십 자를 넘기도록 내용을 충분히 적어 둔다.\n"
                for sid, t in rw.EQUITY_SECTIONS[5:9])          # VI~IX, X 없음


@pytest.fixture
def writer(monkeypatch):
    calls: list[str] = []
    outputs = [_P1, _P2, _FIXED]

    def fake_llm(prompt, system="", max_tokens=0, should_cancel=None):
        calls.append(prompt)
        return outputs.pop(0)

    monkeypatch.setattr(rw, "gather_equity_yfinance",
                        lambda t, market="US": ("SK하이닉스", "【SK하이닉스 데이터】",
                                                {"currentPrice": 1443000.0,
                                                 "marketCap": 1026081981202432,
                                                 "currency": "KRW"}))
    monkeypatch.setattr(rw, "gather_equity_perplexity", lambda *a, **k: "news")
    monkeypatch.setattr(rw, "_call_haiku", fake_llm)
    return calls


def test_equity_report_runs_the_quality_pass(writer):
    out = rw.write_equity_report("000660.KS", "basic", market="KR")
    assert len(writer) == 3, "two phases + one repair"
    assert "앞 단계에서 확정한 HEADER" in writer[1] and "₩2,640,000" in writer[1], \
        "phase 2 sees the HEADER phase 1 decided"
    assert out["quality_warnings"] == [] and out["quality_repaired"] is True
    assert out["from_cache"] is False and out["cached_at"] is None and out["generated_at"]
    assert out["raw"].rstrip().endswith("AI 생성물입니다."), "the disclaimer stays last"
    assert any(k.startswith("X.") for k in out["sections"])


def test_cancel_before_the_repair_makes_no_third_call(writer):
    n = {"i": 0}

    def cancel_after_two_llm_calls():
        n["i"] += 1
        return len(writer) >= 2
    with pytest.raises(JobCancelled):
        rw.write_equity_report("000660.KS", "basic", market="KR",
                               should_cancel=cancel_after_two_llm_calls)
    assert len(writer) == 2


# ── 프롬프트 ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("market", ["KR", "US"])
def test_section_table_matches_the_prompt_templates(market):
    """검사의 섹션 표와 템플릿의 제목이 갈라지면 멀쩡한 리포트가 '섹션 없음' 이 된다."""
    eq_single = rw._equity_prompt("005930.KS", "삼성전자", market)
    eq_parts = _templates() if market == "KR" else rw._template_blocks(
        rw._equity_prompt_part1("AAPL", "Apple", market) + rw._equity_prompt_part2("AAPL", "Apple", market))
    for sid, title in rw.EQUITY_SECTIONS:
        assert f"## {title}" in eq_single, title
        assert eq_parts[sid].startswith(f"## {title}"), title
    meta = next(iter(rw.industries_for(market).values()))
    ind_single = rw._industry_prompt(meta, market)
    ind_parts = rw._template_blocks(rw._industry_prompt_part1(meta, market)
                                    + rw._industry_prompt_part2(meta, market))
    for sid, title in rw.INDUSTRY_SECTIONS:
        assert f"## {title}" in ind_single, title
        assert ind_parts[sid].startswith(f"## {title}"), title


def test_kr_repair_prompt_keeps_the_won_rules():
    """프롬프트 규칙(test_prompt_rules A1·A3)을 고쳐 쓰기 지시에도 건다."""
    import re
    issues = rw.check_report(_BROKEN, kind="equity", market="KR", facts=_KR_FACTS)
    prompt = rw._repair_prompt(_BROKEN, issues, ["HEADER", "II", "X"], kind="equity",
                               market="KR", templates=_templates())
    assert "$" not in prompt
    assert not re.search(r"₩[\d,.]+\s*[BMT](?![a-zA-Z])", prompt)
    assert "조·억·만" in prompt


def test_kr_stance_spells_out_the_billion_conversion():
    stance = rw._market_stance("KR")
    assert "₩4,377억" in stance and "billion 은 10억" in stance


def test_header_rules_are_in_both_prompt_families():
    assert "`라벨: 값`" in rw._equity_prompt_part1("AAPL", "Apple", "US")
    assert "Bear 목표주가 < 현재주가 < Bull 목표주가" in rw._equity_prompt("AAPL", "Apple", "US")
    meta = next(iter(rw.industries_for("KR").values()))
    assert "`라벨: 값`" in rw._industry_prompt_part1(meta, "KR")
    assert "## VI." in rw._industry_prompt_part2(meta, "KR", header="의견: NEUTRAL")
    assert "의견: NEUTRAL" in rw._industry_prompt_part2(meta, "KR", header="의견: NEUTRAL")
