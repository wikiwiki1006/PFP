"""
리포트 섹션 파서 (ISSUES Q-20 · Q-21). 프론트 `lib/reportSections.ts` 와 같은 규칙이고,
같은 입력으로 frontend/e2e/unit/reportSections.test.mjs 가 같은 답을 확인한다.
"""
from backend.services.report_writer import _parse_sections, section_list

RAW = "\n".join([
    "# THE COCA-COLA COMPANY (KO) — LENS CAPITAL RESEARCH",
    "**2026년 11월 23일 기준 | NYSE: KO**",
    "",
    "---",
    "",
    "## HEADER",
    "",
    "```",
    "투자의견:     BUY",
    "현재주가:     $96.99 [A]",
    "Bull 목표주가: $112.00",
    "```",
    "",
    "## II. 투자의견 요약 (Executive Summary)",
    "Bull 과 Bear 의 근거를 비교한다. 이 문단은 사십 자를 넘는 본문이다.",
    "## III. 기업 개요 (Company Overview)",
    "코카콜라는 1886년 애틀랜타에서 창업했다. 이 문단도 충분히 길다.",
    "# THE COCA-COLA COMPANY (KO) — LENS CAPITAL RESEARCH",
    "## 기업분석 보고서 (섹션 VI–X)",
    "---",
    "## VI. 재무제표 & KPI 분석 (Financials)",
    "매출과 영업이익의 추이를 표로 정리한다. 이 문단도 충분히 길다.",
    "## X. 종합 결론 (Conclusion)",
    "결론.",
])


def test_sections_keep_their_written_order_and_case():
    assert [k for k, _ in section_list(RAW)] == [
        "header",
        "II._투자의견_요약_(Executive_Summary)",
        "III._기업_개요_(Company_Overview)",
        "VI._재무제표_&_KPI_분석_(Financials)",
        "X._종합_결론_(Conclusion)",
    ]


def test_the_title_block_does_not_steal_the_header_section():
    header = dict(section_list(RAW))["header"]
    assert "투자의견:     BUY" in header
    assert "기준" not in header, "the title block landed in header again"


def test_legacy_dict_view_still_carries_raw():
    d = _parse_sections(RAW)
    assert d["_raw"] == RAW and "header" in d


# ── 프론트 짝과 실제 node 로 대조 (CLAUDE.md §2.4) ────────────────────────────
# 같은 규칙을 손으로 옮긴 두 구현이다. 각자 테스트만 있으면 각자 자기 읽기만
# 검증된다 — 같은 입력을 진짜 node 에 넣어 결과가 같은지 본다. node 가 없으면
# skip 이 아니라 fail 이다 (test_sector_labels_match 와 같은 이유).
import json
import pathlib
import shutil
import subprocess

import pytest

_TS = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "reportSections.ts"

CASES = {
    "deep_two_batches": RAW,
    "header_variant": "# T\n## HEADER — 투자 요약\n투자의견: BUY\n## II. 요약\n" + "본문 " * 20,
    "subheading_kept": "# T\n## II. 요약\n# 핵심 리스크\n" + "본문 " * 20,
    "fence_is_body": "# T\n## II. 요약\n```\n## 코드 안의 제목\n# 가정\n```\n" + "본문 " * 20,
    "emoji_fragment": "# T\n## 참고\n" + "😀" * 39 + "\n## III. 개요\n" + "본문 " * 20,
}


def _node_parse(raw: str) -> list:
    node = shutil.which("node")
    if not node:
        pytest.fail("node is not on PATH — the frontend twin cannot be compared (CLAUDE.md §2.4)")
    script = (
        "import(process.argv[1]).then(m => { let s = '';"
        " process.stdin.on('data', d => s += d);"
        " process.stdin.on('end', () => process.stdout.write(JSON.stringify(m.parseSectionList(s)))) })"
    )
    proc = subprocess.run([node, "-e", script, _TS.as_uri()], input=raw.encode("utf-8"),
                          capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    return json.loads(proc.stdout.decode("utf-8"))


@pytest.mark.parametrize("name", sorted(CASES))
def test_frontend_twin_parses_identically(name):
    raw = CASES[name]
    assert _node_parse(raw) == [list(x) for x in section_list(raw)]


def test_rules_that_the_twins_must_share():
    d = dict(section_list(CASES["header_variant"]))
    assert "header" in d, "'## HEADER — …' must still be the header section"
    assert "# 핵심 리스크" in dict(section_list(CASES["subheading_kept"]))["II._요약"]
    fenced = dict(section_list(CASES["fence_is_body"]))
    assert list(fenced) == ["II._요약"] and "## 코드 안의 제목" in fenced["II._요약"]
    assert [k for k, _ in section_list(CASES["emoji_fragment"])] == ["III._개요"]
