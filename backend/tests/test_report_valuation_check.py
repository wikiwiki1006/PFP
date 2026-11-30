"""
IX 의 주당 적정가 ↔ HEADER 목표주가 검사 (ISSUES Q-23 나머지).

HEADER 는 Bull/Bear 목표주가 둘만 적는다. 그래서 IX 의 Bull·Bear 주당 적정가는 HEADER 의
같은 시나리오 값과 같아야 하고(±2%), Base(또는 하나만 낸 DCF 적정주가)는 Bear~Bull 사이여야
한다. 아래 IX 조각은 dev DB `reports` 저장본(2026-08~11)에서 실제로 나온 모양을 줄인 것이다 —
저장본 30여 건 거의 전부가 HEADER 와 IX 가 달랐다 (삼성전자 Bull ₩520,000 vs IX ₩420,000).
"""
from __future__ import annotations

import re

import pytest

from backend.services import report_writer as rw


def _equity(header: str, ix: str, *, x: str | None = None) -> str:
    parts = ["## HEADER", header, ""]
    for sid, title in rw.EQUITY_SECTIONS[1:]:
        body = {"IX": ix, "X": x}.get(sid) or f"{title} 본문이다. 사십 자를 넘기도록 내용을 충분히 적어 둔다."
        parts += [f"## {title}", body, ""]
    return "\n".join(parts)


_KR_HEADER = ("투자의견: BUY\n현재주가: ₩183,100 [A]\n시가총액: ₩1,083.00조 [A]\n"
              "Bull 목표주가: ₩520,000\nBear 목표주가: ₩140,000")
_KR_FACTS = {"price": 183100.0, "market_cap": 1083e12, "currency": "KRW"}
_US_HEADER = ("투자의견: HOLD\n현재주가: $96.99 [A]\n시가총액: $417.24B [A]\n"
              "Bull 목표주가: $112.00\nBear 목표주가: $86.00")
_US_FACTS = {"price": 96.99, "market_cap": 417.24e9, "currency": "USD"}

# 삼성전자 저장본(2026-11-23) — 행이 시나리오, '주당 적정가' 열
_IX_KR_ROWS = """### DCF 평가액 산출

| 시나리오 | 2026~2030 FCF 합계 (조 원) | 터미널 값 (조 원) | 현재가치 (할인 7% WACC) | 주당 적정가 |
| --- | --- | --- | --- | --- |
| **Bull 시나리오** | ₩250~280 [E] | ₩280~320 [E] | ₩380~420 [E] | ₩{bull} [E] |
| **Base 시나리오** | ₩220~250 [E] | ₩250~280 [E] | ₩330~360 [E] | ₩{base} [E] |
| **Bear 시나리오** | ₩180~210 [E] | ₩200~240 [E] | ₩260~290 [E] | ₩{bear} [E] |

**Bull 가정 (₩{bull}):**
- 메모리 가격 추가 상승 [E]
"""

# KO 저장본(2026-11-23) — 열이 시나리오, '**DCF 적정주가**' 행
_IX_US_COLS = """### 1. DCF 핵심 가정

| 가정 항목 | 기본(Base) [E] | 낙관(Bull) [E] | 보수(Bear) [E] |
| --- | --- | --- | --- |
| 기준 FCF (FY2026E) | $10.5B | $10.5B | $10.5B |
| WACC | 7.5% | 7.0% | 8.5% |
| 발행주식수 | 4.30B | 4.30B | 4.30B |
| **DCF 적정주가** | **${base}** | **${bull}** | **${bear}** |

### 3. 멀티플 기반 보조 밸류에이션

| 방법론 | 가정 [E] | 산출 주가 [E] |
| --- | --- | --- |
| Forward P/E | FY2027E EPS $3.53 × 27x | $95.31 |
"""


def _vm(issues):
    return [i for i in issues if i["code"] == "valuation_mismatch"]


# ── 읽기 ────────────────────────────────────────────────────────────────────────

def test_kr_rows_table_is_read_in_won():
    v = rw.ix_fair_values(_IX_KR_ROWS.format(bull="420,000", base="360,000", bear="290,000"))
    assert {k: (p.lo, p.currency) for k, p in v.items()} == {
        "bull": (420000.0, "KRW"), "base": (360000.0, "KRW"), "bear": (290000.0, "KRW")}


def test_us_columns_table_is_read():
    v = rw.ix_fair_values(_IX_US_COLS.format(base="99.00", bull="112.50", bear="78.00"))
    assert {k: p.lo for k, p in v.items()} == {"base": 99.0, "bull": 112.5, "bear": 78.0}


def test_target_column_wins_over_per_share_value_column():
    """ANET 저장본 — 같은 표에 '주당 가치' 와 '목표주가'. HEADER 와 비교할 값은 목표주가."""
    ix = ("| 시나리오 | 2026E 매출 | PV (DCF) | 주당 가치 | 목표주가 |\n| --- | --- | --- | --- | --- |\n"
          "| **보수 (downside)** | $11.87B [E] | $52.8B [E] | $210.2 | **$155.00** [E] |\n"
          "| **기준 (base)** | $13.51B [E] | $68.5B [E] | $272.8 | **$218.50** [E] |\n"
          "| **낙관 (upside)** | $15.37B [E] | $87.2B [E] | $348.6 | **$289.00** [E] |")
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bear": 155.0, "base": 218.5, "bull": 289.0}


def test_two_target_columns_take_the_last_one():
    """AAPB(레버리지 ETF) 저장본 — 'AAPL 목표가' · 'AAPB 추정 목표가'. 이 종목 값은 뒤쪽."""
    ix = ("| 시나리오 | AAPL 목표가 (USD) | 레버리지 | AAPB 추정 목표가 (USD) |\n| --- | --- | --- | --- |\n"
          "| **Bull** | $430 | 2.0배 | $49.80 [E] |\n| **Base** | $355 | 2.0배 | $41.25 [E] |\n"
          "| **Bear** | $310 | 2.0배 | $36.12 [E] |")
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bull": 49.8, "base": 41.25, "bear": 36.12}


def test_bare_numbers_take_the_column_currency():
    """ASTS 저장본 — '주당가치 ($)' 열에 숫자만."""
    ix = ("| 시나리오 | Terminal Value ($M) | 주당가치 ($) |\n| --- | --- | --- |\n"
          "| **Bull Case** | 8,500 | 142.5 |\n| **Base Case** | 5,200 | 85.6 |\n| **Bear Case** | 2,000 | 25.0 |")
    v = rw.ix_fair_values(ix)
    assert v["bull"].lo == 142.5 and v["bull"].currency == "USD" and v["bear"].lo == 25.0


def test_scenario_lines_are_read():
    """GDDY · CAT · 삼성전자 저장본 — 시나리오 이름으로 시작하는 줄."""
    ix = ("> **기준 시나리오** (WACC 9.5%, g 3.0%): 적정주가 **$115 [E]**\n"
          "> **Bull 시나리오** (WACC 8.0%, g 3.5%): **$164 [E]**\n"
          "> Bear Case (WACC 11.3%, g 1.5%) → **$81.0** [E]\n"
          "- **Bull: 2026~2028 매출 $280B→$340B, 영업이익률 45%**")
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"base": 115.0, "bull": 164.0, "bear": 81.0}


def test_single_dcf_value_skips_the_jo_totals():
    """SK하이닉스 저장본 — 식 안의 ₩627.26조(지분가치)는 1주 가격이 아니다."""
    ix = ("**적정 주식가치 = (EV - 부채) = ₩698.26조 - ₩71.0조 = ₩627.26조**\n\n"
          "**DCF 기반 적정주가 = ₩627.26조 ÷ 706백만주 = ₩888,644원** [E]")
    v = rw.ix_fair_values(ix)
    assert list(v) == ["base"] and v["base"].lo == 888644.0 and v["base"].currency == "KRW"


def test_analyst_target_and_eps_are_not_fair_values():
    ix = ("- 애널리스트 평균 목표주가: **$975.61 [E]**\n"
          "- Forward P/E 26x [E] × EPS $25.5 [E] = **$663 [E]** (보수적)\n"
          "| 항목 | 값 |\n| --- | --- |\n| 기준 EPS | $3.53 |")
    assert rw.ix_fair_values(ix) == {}


@pytest.mark.parametrize("text, lo, hi, cur", [
    ("₩180,000~200,000", 180000.0, 200000.0, "KRW"),
    ("$438~$512", 438.0, 512.0, "USD"),
    ("₩42만", 420000.0, 420000.0, "KRW"),
    ("₩289,300원", 289300.0, 289300.0, "KRW"),
    ("**$423.40/주** [기본안]", 423.40, 423.40, "USD"),
])
def test_price_tokens(text, lo, hi, cur):
    p = rw._prices_in(text)[0]
    assert (p.lo, p.hi, p.currency) == (pytest.approx(lo), pytest.approx(hi), cur)


@pytest.mark.parametrize("text", ["₩55~65조 [E]", "$1,840B", "₩4,377억", "$10.5B", "WACC 7.5%"])
def test_totals_and_percentages_are_not_prices(text):
    assert rw._prices_in(text) == []


# ── 검사 ────────────────────────────────────────────────────────────────────────

def test_consistent_ix_passes():
    ix = _IX_KR_ROWS.format(bull="520,000", base="300,000", bear="140,000")
    assert rw.check_report(_equity(_KR_HEADER, ix), kind="equity", market="KR", facts=_KR_FACTS) == []


def test_samsung_stored_mismatch_is_caught_in_won():
    """삼성전자 저장본 그대로 — HEADER Bull ₩520,000 · Bear ₩140,000 vs IX ₩420,000 · ₩290,000."""
    ix = _IX_KR_ROWS.format(bull="420,000", base="360,000", bear="290,000")
    issues = _vm(rw.check_report(_equity(_KR_HEADER, ix), kind="equity", market="KR", facts=_KR_FACTS))
    assert [i["section"] for i in issues] == ["IX", "IX"]
    msgs = " / ".join(i["message"] for i in issues)
    assert "Bull 주당 적정가(₩420,000)" in msgs and "Bull 목표주가(₩520,000)" in msgs
    assert "Bear 주당 적정가(₩290,000)" in msgs and "Bear 목표주가(₩140,000)" in msgs
    assert "$" not in msgs and not re.search(r"₩[\d,.]+\s*[BMT](?![a-zA-Z])", msgs), "CLAUDE §2.4"


def test_rounding_inside_two_percent_is_not_a_mismatch_but_beyond_is():
    """KO 저장본 — Bull $112.50 vs HEADER $112.00 (0.45%) 는 통과, Bear $78 vs $86 은 걸린다."""
    ix = _IX_US_COLS.format(base="99.00", bull="112.50", bear="78.00")
    issues = _vm(rw.check_report(_equity(_US_HEADER, ix), kind="equity", market="US", facts=_US_FACTS))
    assert len(issues) == 1 and "Bear 주당 적정가($78.00)" in issues[0]["message"] \
        and "Bear 목표주가($86.00)" in issues[0]["message"]
    ok = _IX_US_COLS.format(base="99.00", bull="112.50", bear="87.50")      # 1.7%
    assert _vm(rw.check_report(_equity(_US_HEADER, ok), kind="equity", market="US", facts=_US_FACTS)) == []


def test_a_range_holding_the_header_value_passes():
    ix = ("| 시나리오 | 주당 적정가 |\n| --- | --- |\n| Bull | ₩500,000~540,000 [E] |\n"
          "| Base | ₩300,000 [E] |\n| Bear | ₩180,000~200,000 [E] |")
    issues = _vm(rw.check_report(_equity(_KR_HEADER, ix), kind="equity", market="KR", facts=_KR_FACTS))
    assert len(issues) == 1 and "Bear 주당 적정가(₩180,000~₩200,000)" in issues[0]["message"]


def test_base_outside_the_header_range_is_caught():
    """SK하이닉스 저장본 — 'DCF 목표주가 ₩582,700' 인데 HEADER Bear ₩1,200,000."""
    header = ("투자의견: BUY\n현재주가: ₩1,647,000 [A]\n시가총액: ₩1,199.00조 [A]\n"
              "Bull 목표주가: ₩2,850,000 [E]\nBear 목표주가: ₩1,200,000 [E]")
    ix = "| 항목 | 값 | 비고 |\n| --- | --- | --- |\n| **DCF 목표주가** | **₩582,700** | 414.2조 ÷ 711M |"
    issues = _vm(rw.check_report(_equity(header, ix), kind="equity", market="KR",
                                 facts={"price": 1647000.0, "currency": "KRW"}))
    assert len(issues) == 1
    assert "기준(Base) 주당 적정가(₩582,700)" in issues[0]["message"]
    assert "₩1,200,000~₩2,850,000" in issues[0]["message"]


def test_dollar_fair_value_on_a_won_stock_is_a_currency_mismatch():
    ix = "| 시나리오 | 주당 적정가 |\n| --- | --- |\n| Bull | $520 |\n| Bear | ₩140,000 |"
    issues = _vm(rw.check_report(_equity(_KR_HEADER, ix), kind="equity", market="KR", facts=_KR_FACTS))
    assert len(issues) == 1 and "다른 통화" in issues[0]["message"] and "Bull" in issues[0]["message"]


def test_unreadable_ix_is_not_called_wrong():
    ix = "### DCF\n시나리오마다 따로 나눈 표라 읽지 못한다. 사십 자를 넘기도록 내용을 충분히 적어 둔다."
    assert rw.check_report(_equity(_KR_HEADER, ix), kind="equity", market="KR", facts=_KR_FACTS) == []


def test_header_values_already_flagged_are_not_compared_again():
    """HEADER Bull 이 달러로 적혔으면 currency_mismatch 하나만 — IX 와 또 비교하지 않는다."""
    header = _KR_HEADER.replace("Bull 목표주가: ₩520,000", "Bull 목표주가: $520")
    ix = _IX_KR_ROWS.format(bull="520,000", base="300,000", bear="140,000")
    codes = [i["code"] for i in rw.check_report(_equity(header, ix), kind="equity", market="KR",
                                                facts=_KR_FACTS)]
    assert "currency_mismatch" in codes and "valuation_mismatch" not in codes


# ── 고쳐 쓰기 ────────────────────────────────────────────────────────────────────

class _Model:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.outputs.pop(0)


def _templates(market="KR"):
    t, n = ("000660.KS", "SK하이닉스") if market == "KR" else ("KO", "Coca-Cola")
    return rw._template_blocks(rw._equity_prompt_part1(t, n, market) + "\n"
                               + rw._equity_prompt_part2(t, n, market))


def test_mismatch_is_sent_back_for_ix_with_the_decided_header():
    raw = _equity(_KR_HEADER, _IX_KR_ROWS.format(bull="420,000", base="360,000", bear="290,000"))
    fixed = "## IX. 적정주가 산출 (Valuation)\n" + _IX_KR_ROWS.format(bull="520,000", base="300,000",
                                                                    bear="140,000")
    model = _Model(fixed)
    out, warnings, repaired = rw._quality_pass(raw, kind="equity", market="KR", facts=_KR_FACTS,
                                               templates=_templates(), repair=model)
    assert len(model.prompts) == 1
    p = model.prompts[0]
    assert "[다시 쓸 섹션] IX" in p
    assert "Bull 주당 적정가(₩420,000)" in p, "the warning feeds the rewrite prompt"
    assert "확정된 HEADER" in p and "Bull 목표주가: ₩520,000" in p
    assert "IX 의 Bull/Bear 시나리오 주당 적정가는 HEADER" in p
    assert "$" not in p
    assert warnings == [] and repaired is True and "₩420,000" not in out


def test_mismatch_left_after_repair_is_attached():
    raw = _equity(_KR_HEADER, _IX_KR_ROWS.format(bull="420,000", base="360,000", bear="290,000"))
    model = _Model("## IX. 적정주가 산출 (Valuation)\n"
                   + _IX_KR_ROWS.format(bull="430,000", base="360,000", bear="140,000"))
    out, warnings, repaired = rw._quality_pass(raw, kind="equity", market="KR", facts=_KR_FACTS,
                                               templates=_templates(), repair=model)
    assert repaired is True and len(warnings) == 1 and "₩430,000" in warnings[0]
    assert rw.QUALITY_WARNING_MARKER in out and out.rstrip().endswith(warnings[-1])


def test_target_order_repair_includes_ix_when_ix_states_targets():
    """HEADER 의 Bear 를 고치면 IX 의 Bear 도 같이 고쳐야 한다 — 아니면 재검사에서 다시 걸린다."""
    header = _KR_HEADER.replace("Bear 목표주가: ₩140,000", "Bear 목표주가: ₩290,000") \
                       .replace("Bull 목표주가: ₩520,000", "Bull 목표주가: ₩420,000")
    header = header.replace("₩183,100", "₩280,000")      # Bear ₩290,000 > 현재가
    facts = {**_KR_FACTS, "price": 280000.0}
    raw = _equity(header, _IX_KR_ROWS.format(bull="420,000", base="360,000", bear="290,000"))
    issues = rw.check_report(raw, kind="equity", market="KR", facts=facts)
    assert [i["code"] for i in issues] == ["target_order"]
    present = {sid for sid, _ in rw._split_blocks(raw)[1] if sid}
    assert rw._repair_targets(issues, "equity", present, frozenset({"IX"})) == ["HEADER", "II", "IX", "X"]
    model = _Model("## HEADER\n" + _KR_HEADER + "\n")
    rw._quality_pass(raw, kind="equity", market="KR", facts=facts, templates=_templates(), repair=model)
    assert "[다시 쓸 섹션] HEADER, II, IX, X" in model.prompts[0]


# ── 프롬프트 ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("market, sym", [("KR", "₩XXX,XXX"), ("US", "$XXX.XX")])
def test_ix_template_asks_for_the_scenario_table(market, sym):
    t, n = ("005930.KS", "삼성전자") if market == "KR" else ("AAPL", "Apple")
    for prompt in (rw._equity_prompt(t, n, market), rw._equity_prompt_part2(t, n, market)):
        ix = rw._template_blocks(prompt)["IX"]
        assert "| 시나리오 | 주당 적정가 |" in ix and f"| Bull | {sym} |" in ix
        assert "HEADER 의 Bull·Bear 목표주가와 같은 값" in ix
        if market == "KR":
            assert "$" not in ix


# ── 요약 표 · 고쳐 쓰기 한도 · 열 단위 · 대시 범위 (검증 지적 2026-11-27) ─────────────────

# 새 IX 템플릿 모양 — DCF 가정 표(열이 Bear/Base/Bull)가 앞, 최종 요약 표가 끝.
_IX_TEMPLATE_SHAPE = """### DCF 가정
| 항목 | Bear | Base | Bull |
| --- | --- | --- | --- |
| WACC | 9.0% | 8.0% | 7.0% |
| DCF 주당 가치 | $120 | $190 | $300 |

DCF 50% + EV/EBITDA 50% 가중으로 최종 적정가를 낸다.

| 시나리오 | 주당 적정가 |
| --- | --- |
| Bull | ${bull} |
| Base | ${base} |
| Bear | ${bear} |
"""
_US_HEADER_280 = ("투자의견: BUY\n현재주가: $200.00 [A]\n시가총액: $500.00B [A]\n"
                  "Bull 목표주가: $280.00\nBear 목표주가: $150.00")
_US_FACTS_200 = {"price": 200.0, "market_cap": 500e9, "currency": "USD"}


def test_closing_summary_table_wins_over_the_dcf_columns_table():
    """템플릿이 끝에 두는 '| 시나리오 | 주당 적정가 |' 를 읽는다 — 앞의 DCF 표(가중 전 값)가 아니라."""
    ix = _IX_TEMPLATE_SHAPE.format(bull=280, base=210, bear=150)
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bull": 280.0, "base": 210.0, "bear": 150.0}
    raw = _equity(_US_HEADER_280, ix)
    assert _vm(rw.check_report(raw, kind="equity", market="US", facts=_US_FACTS_200)) == []


def test_last_summary_table_wins_and_a_methods_table_is_not_a_summary():
    """요약 표가 둘이면 마지막 것. '| 방법 | … | 목표주가 |' 멀티플 표는 'Forward P/E (보수)' 가
    시나리오처럼 읽혀도 요약 표가 아니다 (저장본 68 — 앞의 DCF 시나리오 표를 그대로 쓴다)."""
    two = ("| 시나리오 | 적정주가 ($) |\n| --- | --- |\n| Bull | $300 |\n| Bear | $120 |\n\n"
           "본문.\n\n| 시나리오 | 주당 적정가 |\n| --- | --- |\n| Bull | $280 |\n| Bear | $150 |\n")
    assert {k: p.lo for k, p in rw.ix_fair_values(two).items()} == {"bull": 280.0, "bear": 150.0}
    methods = ("| 시나리오 | 기업가치 ($B) | 적정주가 ($) |\n| --- | --- | --- |\n"
               "| **Bull (강세)** | $3,433.4 | **$290.97** |\n| **Base (기본)** | $2,313.0 | **$196.02** |\n"
               "| **Bear (약세)** | $1,068.6 | **$90.56** |\n\n"
               "| 방법 | 적용 멀티플 | 목표주가 ($) |\n| --- | --- | --- |\n"
               "| **Forward P/E (보수)** | 18.5x | $188.33 |\n| **PEG 비율 (1.0 기준)** | 12.4x | $126.23 |\n")
    assert {k: p.lo for k, p in rw.ix_fair_values(methods).items()} == {
        "bull": 290.97, "base": 196.02, "bear": 90.56}


def _equity_without(header: str, ix: str, drop: str) -> str:
    title = dict(rw.EQUITY_SECTIONS)[drop]
    raw = _equity(header, ix)
    start = raw.index(f"## {title}\n")
    end = raw.index("\n## ", start + 1) + 1
    return raw[:start] + raw[end:]


def test_ix_does_not_push_the_header_target_fix_over_the_section_limit():
    """target_order + 빠진 VII + 값이 적힌 IX → HEADER·II·VII·X 만으로 고쳐 쓴다 (IX 를 붙이면 5개라
    한도 4 를 넘어 HEADER 수정까지 통째로 건너뛰었다). 뺀 IX 의 문제는 지시에 싣지 않는다."""
    header = _US_HEADER_280.replace("Bull 목표주가: $280.00", "Bull 목표주가: $180.00")   # Bull < 현재가
    raw = _equity_without(header, _IX_TEMPLATE_SHAPE.format(bull=280, base=210, bear=150), "VII")
    codes = [(i["code"], i["section"]) for i in rw.check_report(raw, kind="equity", market="US",
                                                                facts=_US_FACTS_200)]
    assert ("target_order", "HEADER") in codes and ("missing_section", "VII") in codes \
        and ("valuation_mismatch", "IX") in codes
    model = _Model("## HEADER\n" + _US_HEADER_280 + "\n")
    rw._quality_pass(raw, kind="equity", market="US", facts=_US_FACTS_200, templates=_templates("US"),
                     repair=model)
    assert len(model.prompts) == 1, "the HEADER target-order fix must not be skipped because of IX"
    p = model.prompts[0]
    assert "[다시 쓸 섹션] HEADER, II, VII, X" in p
    assert "주당 적정가($280.00)" not in p and "IX 의 Bull/Bear 시나리오 주당 적정가는 HEADER" not in p


def test_ix_still_joins_when_within_the_limit_and_alone_it_is_fixed_alone():
    present = {sid for sid, _ in rw.EQUITY_SECTIONS}
    order = [{"code": "target_order", "section": "HEADER", "message": "m"}]
    vm = [{"code": "valuation_mismatch", "section": "IX", "message": "m"}]
    assert rw._repair_targets(order + vm, "equity", present, frozenset({"IX"})) == ["HEADER", "II", "IX", "X"]
    assert rw._repair_targets(vm, "equity", present) == ["IX"]
    over = order + vm + [{"code": "missing_section", "section": "VII", "message": "m"}]
    assert rw._repair_targets(over, "equity", present, frozenset({"IX"})) == ["HEADER", "II", "VII", "X"]


def test_totals_column_in_jo_won_is_not_read_as_a_per_share_price():
    """'DCF 가치 (조원)' 열의 350.2 는 ₩350 이 아니다 — 1주 가격 열('주당 적정가 (원)')을 읽는다."""
    ix = ("| 시나리오 | 주당 적정가 (원) | DCF 가치 (조원) |\n| --- | --- | --- |\n"
          "| Bull | 520,000 | 350.2 |\n| Base | 300,000 | 280.1 |\n| Bear | 140,000 | 120.5 |")
    v = rw.ix_fair_values(ix)
    assert {k: (p.lo, p.currency) for k, p in v.items()} == {
        "bull": (520000.0, "KRW"), "base": (300000.0, "KRW"), "bear": (140000.0, "KRW")}
    assert _vm(rw.check_report(_equity(_KR_HEADER, ix), kind="equity", market="KR", facts=_KR_FACTS)) == []
    us = ("| 시나리오 | 주당 적정가 ($) | DCF 가치 ($B) |\n| --- | --- | --- |\n"
          "| Bull | 280 | 350.2 |\n| Bear | 150 | 120.5 |")
    assert {k: p.lo for k, p in rw.ix_fair_values(us).items()} == {"bull": 280.0, "bear": 150.0}


def test_totals_row_in_a_scenario_columns_table_is_skipped():
    ix = ("| 항목 | Bear | Base | Bull |\n| --- | --- | --- | --- |\n"
          "| 주당 적정가 (원) | 140,000 | 300,000 | 520,000 |\n| DCF 가치 (조원) | 120.5 | 280.1 | 350.2 |")
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {
        "bear": 140000.0, "base": 300000.0, "bull": 520000.0}


@pytest.mark.parametrize("head, cell, value", [("주당 적정가 (만원)", "52", 520000.0),
                                               ("주당 적정가 (천원)", "520", 520000.0)])
def test_per_share_column_scale_is_applied(head, cell, value):
    ix = f"| 시나리오 | {head} |\n| --- | --- |\n| Bull | {cell} |\n| Bear | 14 |"
    v = rw.ix_fair_values(ix)
    assert v["bull"].lo == value and v["bull"].currency == "KRW"


@pytest.mark.parametrize("text, lo, hi", [
    ("$438–$512", 438.0, 512.0),
    ("$438 – $512 [E]", 438.0, 512.0),
    ("₩180,000—200,000", 180000.0, 200000.0),
    ("$438-512", 438.0, 512.0),
    ("$280 - $150 = $130", 280.0, 280.0),          # 뺄셈이지 범위가 아니다
    ("$164 – 2026E 기준", 164.0, 164.0),           # 연도
])
def test_dash_ranges(text, lo, hi):
    p = rw._prices_in(text)[0]
    assert (p.lo, p.hi) == (pytest.approx(lo), pytest.approx(hi))


def test_dash_total_range_is_still_a_total():
    assert rw._prices_in("₩55–65조 [E]") == [] and rw._prices_in("$1.5–2.0B") == []


def test_en_dash_range_holding_the_header_value_passes():
    ix = "- **Bull 시나리오** (WACC 7%): 적정주가 $438–$512\n- **Bear 시나리오** (WACC 9%): 적정주가 $150\n"
    header = _US_HEADER_280.replace("Bull 목표주가: $280.00", "Bull 목표주가: $500.00")
    assert _vm(rw.check_report(_equity(header, ix), kind="equity", market="US", facts=_US_FACTS_200)) == []
