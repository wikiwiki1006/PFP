"""
IX 주당 적정가 읽기의 두 구멍 (batch 2A 'report-ix' 검토에서 나온 것).

1) 대시 뒤의 맨 연도 — '$164 — 2027 FCF 기준' · '$164 – 2030 터미널 가정' · '$164-2027 회계연도'
   를 $164~$2,027 범위로 읽어 HEADER Bull $500 이 그 안에 들어갔다. 진짜 불일치가 통과로 숨었다
   (§2.3 — 실패가 성공처럼 보인다). 통화 표지 없는 19xx·20xx 가 앞 가격과 자릿수가 안 맞으면
   범위의 끝이 아니다.
2) 요약 표는 '| 시나리오 | 주당 적정가 |' 머리로만 알아봤다. 첫 머리가 '구분'(HEADER 표의 하우스
   스타일)이거나 비어 있거나, 값 머리가 '최종 적정가'·'적정가'·'목표 주가' 면 앞의 DCF 가정 표
   (Bear/Base/Bull 열)가 이겨 맞게 쓴 리포트에 불일치 2건이 떴다. 저장본 68 의 '| 방법 | … |
   목표주가 |' 멀티플 표는 여전히 요약 표가 아니어야 한다 — '구분' 머리여도 P/E·PEG 행이면 아니다.
"""
from __future__ import annotations

import pytest

from backend.services import report_writer as rw


def _equity(header: str, ix: str) -> str:
    parts = ["## HEADER", header, ""]
    for sid, title in rw.EQUITY_SECTIONS[1:]:
        body = {"IX": ix}.get(sid) or f"{title} 본문이다. 사십 자를 넘기도록 내용을 충분히 적어 둔다."
        parts += [f"## {title}", body, ""]
    return "\n".join(parts)


def _vm(issues):
    return [i["message"] for i in issues if i["code"] == "valuation_mismatch"]


_F = {"price": 200.0, "market_cap": 500e9, "currency": "USD"}
_H500 = ("투자의견: BUY\n현재주가: $200.00 [A]\n시가총액: $500.00B [A]\n"
         "Bull 목표주가: $500.00\nBear 목표주가: $150.00")
_H280 = _H500.replace("$500.00", "$280.00")


# ── 1) 대시 뒤의 맨 연도 ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "적정주가 $164 — 2027 FCF 기준",
    "적정주가 $164 – 2030 터미널 가정",
    "적정주가 $164-2027 회계연도 기준",
])
def test_a_bare_year_after_a_dash_is_not_the_top_of_a_range(text):
    p = rw._prices_in(text)[0]
    assert (p.lo, p.hi) == (164.0, 164.0)


@pytest.mark.parametrize("text", [
    "적정주가 $164 — 2027 FCF 기준",
    "적정주가 $164 – 2030 터미널 가정",
    "적정주가 $164-2027 회계연도 기준",
])
def test_the_real_bull_mismatch_is_reported_again(text):
    ix = f"- **Bull 시나리오** (WACC 7%): {text}\n- **Bear 시나리오** (WACC 9%): 적정주가 $150\n"
    msgs = _vm(rw.check_report(_equity(_H500, ix), kind="equity", market="US", facts=_F))
    assert len(msgs) == 1 and "Bull" in msgs[0]


@pytest.mark.parametrize("text, lo, hi", [
    ("$1950–2100", 1950.0, 2100.0),          # 앞 가격이 그 자릿수면 범위
    ("$1,950–2,100", 1950.0, 2100.0),
    ("$164–$2027", 164.0, 2027.0),           # 끝에도 통화 표지가 있으면 범위로 믿는다
    ("$438–512", 438.0, 512.0),
])
def test_genuine_ranges_still_read_as_ranges(text, lo, hi):
    p = rw._prices_in(text)[0]
    assert (p.lo, p.hi) == (pytest.approx(lo), pytest.approx(hi))


def test_a_bare_table_cell_ending_in_a_year_is_not_a_range():
    assert rw._prices_in("164–2027", "USD") == []
    p = rw._prices_in("164–180", "USD")[0]
    assert (p.lo, p.hi) == (164.0, 180.0)


# ── 2) 요약 표 머리의 변형 ───────────────────────────────────────────────────────

_DCF = ("### DCF 가정\n| 항목 | Bear | Base | Bull |\n| --- | --- | --- | --- |\n"
        "| WACC | 9.0% | 8.0% | 7.0% |\n| DCF 주당 가치 | $120 | $190 | $300 |\n\n"
        "DCF 50% + EV/EBITDA 50% 가중.\n\n")


def _summary(head0: str, vhead: str) -> str:
    return (f"| {head0} | {vhead} |\n| --- | --- |\n"
            "| Bull | $280 |\n| Base | $210 |\n| Bear | $150 |\n")


@pytest.mark.parametrize("head0, vhead", [
    ("구분", "주당 적정가"),
    ("", "주당 적정가"),
    ("시나리오", "최종 적정가"),
    ("시나리오", "적정가"),
    ("구분", "목표 주가"),
    ("**구분**", "**최종 적정가 ($)**"),
])
def test_summary_table_header_variants_win_over_the_dcf_table(head0, vhead):
    ix = _DCF + _summary(head0, vhead)
    vals = rw.ix_fair_values(ix)
    assert {k: p.lo for k, p in vals.items()} == {"bull": 280.0, "base": 210.0, "bear": 150.0}
    assert _vm(rw.check_report(_equity(_H280, ix), kind="equity", market="US", facts=_F)) == []


def test_a_methods_table_under_gubun_is_not_a_summary():
    """저장본 68 모양 — 첫 머리만 '구분' 으로 바꿨다. P/E·PEG 행이면 멀티플 표다."""
    methods = ("| 구분 | 2026E EPS ($) | 적용 멀티플 | 목표주가 ($) |\n| --- | --- | --- | --- |\n"
               "| Forward P/E (보수) | $7.53 | 25x | $188.33 |\n"
               "| PEG (기준) | $7.53 | 16.8x | $126.23 |\n")
    vals, summary = rw._table_read(rw._md_tables(methods)[0])
    assert vals and summary is False
    rows = ("| 시나리오 | 적정주가 ($) |\n| --- | --- |\n"
            "| Bull | $290.97 |\n| Base | $196.02 |\n| Bear | $90.56 |\n")
    got = rw.ix_fair_values(rows + "\n" + methods)
    assert {k: p.lo for k, p in got.items()} == {"bull": 290.97, "base": 196.02, "bear": 90.56}


def test_a_trailing_contribution_table_does_not_become_the_summary():
    ix = (_DCF + _summary("시나리오", "주당 적정가") + "\n"
          "| 시나리오 | 확률 | 확률가중 목표주가 기여 |\n| --- | --- | --- |\n"
          "| Bull | 30% | $84 |\n| Base | 50% | $105 |\n| Bear | 20% | $30 |\n")
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bull": 280.0, "base": 210.0, "bear": 150.0}


def test_a_columns_table_with_a_final_target_row_is_a_summary():
    ix = ("| 시나리오 | WACC | 주당 적정가 (DCF) |\n| --- | --- | --- |\n"
          "| Bull | 7% | $300 |\n| Base | 8% | $190 |\n| Bear | 9% | $120 |\n\n"
          "| 구분 | Bear | Base | Bull |\n| --- | --- | --- | --- |\n| 최종 목표주가 | $150 | $210 | $280 |\n")
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bull": 280.0, "base": 210.0, "bear": 150.0}
    assert _vm(rw.check_report(_equity(_H280, ix), kind="equity", market="US", facts=_F)) == []


def test_the_dcf_assumption_table_row_is_not_a_final_summary():
    """'**DCF 적정주가**' 행은 계산 중간값 — 요약 표로 치지 않는다 (뒤 요약 표가 이긴다)."""
    dcf = ("| 가정 항목 | 기본(Base) | 낙관(Bull) | 보수(Bear) |\n| --- | --- | --- | --- |\n"
           "| WACC | 7.5% | 7.0% | 8.5% |\n| **DCF 적정주가** | **$190** | **$300** | **$120** |\n")
    vals, summary = rw._table_read(rw._md_tables(dcf)[0])
    assert vals and summary is False


# ── 2C 검토 뒤 (batch 2C verify) ─────────────────────────────────────────────────
# 3) '구분' 머리의 교차 검증 표('| 구분 | 2027E EPS | 적용 P/E | 적정주가 |', Bull/Base/Bear 행)가
#    앞의 '| 시나리오 | 확률 | 주당 적정가 |' 요약 표를 이겼다 — 방법 이름이 행이 아니라 열 머리에
#    있었다. '시나리오' 라고 적힌 요약 표는 '구분' 표보다 먼저다.
# 4) 방법 이름 정규식이 대소문자를 무시하고 낱말 안까지 봐 'Severe'(EV) · 'Pessimistic'(PE) ·
#    'Upside'(PS) 같은 시나리오 설명을 멀티플 표 표시로 읽었다.
# 5) 연도 판정이 끝 값 뒤의 단위를 보기 전에 범위를 버려 '$1200–2000B' 가 1주 가격이 됐고,
#    1.5배 기준이 '$1,200–2000' · '₩1,330–2026' · bare '1300-2000' 같은 진짜 범위를 버렸다.

_HDR250 = ("투자의견: BUY\n현재주가: $200.00 [A]\n시가총액: $500.00B [A]\n"
           "Bull 목표주가: $250.00\nBear 목표주가: $150.00")
_SUM_SC = ("| 시나리오 | 확률 | 주당 적정가 |\n|---|---|---|\n| Bull | 25% | $250.00 |\n"
           "| Base | 50% | $200.00 |\n| Bear | 25% | $150.00 |\n")
_PE_CROSS = ("| 구분 | 2027E EPS | 적용 P/E | 적정주가 |\n|---|---|---|---|\n| Bull | $10.00 | 30x | $300.00 |\n"
             "| Base | $9.00 | 25x | $225.00 |\n| Bear | $8.00 | 20x | $160.00 |\n")
_DCF3 = ("| 시나리오 | WACC | 터미널 성장 | DCF 가치 |\n|---|---|---|---|\n| Bull | 8% | 3% | $280.00 |\n"
         "| Base | 9% | 2.5% | $210.00 |\n| Bear | 10% | 2% | $120.00 |\n")


def _gubun_summary(bull, base, bear, a=250, b=200, c=150):
    return (f"| 구분 | 확률 | 주당 적정가 |\n|---|---|---|\n| {bull} | 25% | ${a}.00 |\n"
            f"| {base} | 50% | ${b}.00 |\n| {bear} | 25% | ${c}.00 |\n")


def test_a_gubun_cross_check_table_with_a_method_column_does_not_beat_the_summary():
    ix = _SUM_SC + "\n교차 검증:\n\n" + _PE_CROSS
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bull": 250.0, "base": 200.0, "bear": 150.0}
    assert _vm(rw.check_report(_equity(_HDR250, ix), kind="equity", market="US", facts=_F)) == []
    _, summary = rw._table_read(rw._md_tables(_PE_CROSS)[0])
    assert summary is False


def test_an_explicit_scenario_summary_wins_over_a_later_gubun_summary():
    ix = _SUM_SC + "\n\n" + _gubun_summary("Bull", "Base", "Bear", 999, 888, 777)
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bull": 250.0, "base": 200.0, "bear": 150.0}


@pytest.mark.parametrize("labels", [
    ("Bull (Upside)", "Base (Expected)", "Bear (Severe recession)"),
    ("Bull", "Base", "Bear (Pessimistic)"),
    ("Bull (Super cycle)", "Base (Operating plan)", "Bear (Prime rate shock)"),
])
def test_scenario_descriptions_are_not_method_names(labels):
    ix = _DCF3 + "\n\n" + _gubun_summary(*labels)
    assert {k: p.lo for k, p in rw.ix_fair_values(ix).items()} == {"bull": 250.0, "base": 200.0, "bear": 150.0}
    assert _vm(rw.check_report(_equity(_HDR250, ix), kind="equity", market="US", facts=_F)) == []


@pytest.mark.parametrize("word", ["Severe", "Revenue", "Pessimistic", "Expected", "Upside",
                                  "Operating", "Super", "Prime", "pe ratio", "per share"])
def test_method_regex_does_not_match_inside_words(word):
    assert not rw._METHOD_ROW.search(word)


@pytest.mark.parametrize("label", ["Forward P/E (보수)", "PEG (기준)", "EV/EBITDA", "적용 P/E", "PER 배수",
                                   "DCF", "멀티플", "Trading multiples", "PBR"])
def test_method_regex_still_matches_method_names(label):
    assert rw._METHOD_ROW.search(label)


@pytest.mark.parametrize("text", ["$1200–2000B", "₩1,200–2000억", "$1,300-2000M"])
def test_a_total_range_ending_in_a_year_like_number_is_still_a_total(text):
    assert rw._prices_in(text) == []


@pytest.mark.parametrize("text, cur, lo, hi", [
    ("$1,200–2000", None, 1200.0, 2000.0),
    ("$1250–1950", None, 1250.0, 1950.0),
    ("₩1,330–2026", None, 1330.0, 2026.0),
    ("₩1,000–2000만", None, 1e7, 2e7),
    ("1300-2000", "KRW", 1300.0, 2000.0),
    ("$1000-2000", None, 1000.0, 2000.0),
])
def test_genuine_ranges_ending_in_a_year_like_number(text, cur, lo, hi):
    p = rw._prices_in(text, cur)[0]
    assert (p.lo, p.hi) == (pytest.approx(lo), pytest.approx(hi))


@pytest.mark.parametrize("text", ["$1,500 — 2027 FCF 기준", "$1,800 — 2027 기준", "$164–2027e", "$164 – 2030"])
def test_years_with_year_context_or_far_above_the_price_are_not_range_ends(text):
    p = rw._prices_in(text)[0]
    assert p.lo == p.hi
