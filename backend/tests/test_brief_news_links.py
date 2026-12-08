"""
전날 브리핑의 뉴스 제목 링크 (운영자 요청 2026-11-30).

브리핑의 '주요 관련 뉴스' 제목을 눌러 기사를 열 수 있게 한다. 링크 주소는 **모델이 쓰지
않는다** — 프롬프트의 헤드라인마다 번호 표식([N3])을 붙이고, 생성 뒤 `link_cited_news` 가
표식을 수집한 기사의 URL 로 바꾼다. 모델이 직접 쓴 링크는 수집한 URL 이 아니면 글자로 푼다.

옛 코드에는 번호도 링크 단계도 없어 이 파일의 검사는 전부 실패한다. 렌더 결과는 실제
CommonMark 파서(markdown-it-py)로 확인한다 — 손으로 정규식을 맞춰 보면 자기 읽기만 검증된다.

LLM·네트워크를 부르지 않는다.
"""
from __future__ import annotations

import re

import pytest
from markdown_it import MarkdownIt

from backend.services import daily_report as dr

_MD = MarkdownIt("commonmark")
_REAL_COLLECT_US = dr._collect_us_news


def _hrefs(md: str) -> list[str]:
    return re.findall(r'<a href="([^"]*)"', _MD.render(md))


def _anchor_texts(md: str) -> list[str]:
    return re.findall(r"<a [^>]*>(.*?)</a>", _MD.render(md))


_PRICES = {
    "NVDA": {"close": 110.0, "chg_pct": -5.0, "pos_val": 1100.0, "day_pnl": -55.0, "sector": "Tech",
             "as_of": "2026-11-25"},
    "AAPL": {"close": 200.0, "chg_pct": 1.4, "pos_val": 2000.0, "day_pnl": 28.0, "sector": "Tech",
             "as_of": "2026-11-25"},
    "__date": "2026년 11월 25일 (수)", "__session": "2026-11-25",
}
_NEWS = {
    "AAPL": [
        {"title": "Apple Stock Has 3 Things Going for It in 2027", "publisher": "24/7 Wall Street",
         "time": "11/24 17:03 ET", "link": "https://247wallst.com/apple-2027/"},
    ],
    "NVDA": [
        {"title": "Trump open to pardoning Jensen Huang if needed", "publisher": "CNBC",
         "time": "11/25 02:09 ET", "link": "https://www.cnbc.com/2026/11/25/trump-huang.html"},
        {"title": "Nvidia guides above estimates", "publisher": "Reuters",
         "time": "11/25 16:20 ET", "link": "https://www.reuters.com/nvda-q3", "_after_close": True},
    ],
}


def _catalog():
    return dr._news_catalog(_NEWS, _PRICES)


# ── 번호 목록과 프롬프트 ────────────────────────────────────────────────────────

def test_catalog_numbers_follow_prompt_order():
    """번호는 프롬프트의 종목 순서(등락 오름차순) 그대로 — NVDA(-5%) 기사가 먼저."""
    got = [(nid, t, n["title"][:12]) for nid, t, n in _catalog()]
    assert got == [("N1", "NVDA", "Trump open t"), ("N2", "NVDA", "Nvidia guide"),
                   ("N3", "AAPL", "Apple Stock ")]


def _rows(prices: dict) -> dict:
    return {t: dr._public_row(r) for t, r in prices.items() if not t.startswith("__")}


def test_prompt_carries_the_same_ids_and_no_urls():
    """섹션 2 공용 요약 프롬프트 — 마감 전 기사만, 번호는 `_news_catalog(마감 전)` 와 같다."""
    from datetime import date
    p = dr._build_why_prompt(_rows(_PRICES), _NEWS, "US", date(2026, 11, 25))
    assert '[N1] "Trump open to pardoning Jensen Huang if needed" (CNBC, 11/25 02:09 ET)' in p
    assert '[N2] "Apple Stock Has 3 Things Going for It in 2027"' in p
    # 마감 뒤 기사는 공용 요약에 싣지 않는다 (그 세션의 사실이 아니다)
    assert "Nvidia guides above estimates" not in p
    # 모델에게 주소를 주지 않는다 — 주소가 없으면 지어낼 재료도 없다
    assert "cnbc.com" not in p and "https://" not in p
    rules = p.split("=== 지시사항 ===", 1)[1]
    assert "번호 표식" in rules and "URL·마크다운 링크는 쓰지 마라" in rules


# ── 표식 → 링크 ──────────────────────────────────────────────────────────────

def test_marker_before_and_after_the_quote_become_links():
    report = (
        '* **주요 관련 뉴스:**\n'
        '  - [N1] "Trump open to pardoning Jensen Huang if needed" (CNBC / 11/25 02:09 ET)\n'
        '  - "Apple Stock Has 3 Things Going for It in 2027" [N3] (24/7 Wall Street / 11/24 17:03 ET)\n'
    )
    out = dr.link_cited_news(report, _catalog())
    assert "[N1]" not in out and "[N3]" not in out
    assert _hrefs(out) == ["https://www.cnbc.com/2026/11/25/trump-huang.html",
                           "https://247wallst.com/apple-2027/"]
    assert _anchor_texts(out) == ["Trump open to pardoning Jensen Huang if needed",
                                  "Apple Stock Has 3 Things Going for It in 2027"]
    # 출처·시각 줄은 그대로
    assert "(CNBC / 11/25 02:09 ET)" in out


def test_invented_links_are_unlinked_to_text():
    """모델이 쓴 주소는 수집한 것이 아니면 눌리지 않는다 — 지어낸 URL 일 수 있다."""
    report = (
        '- "Nvidia beats" [기사](https://evil.example/x) · [클릭](javascript:alert(1))\n'
        '- ![추적](https://tracker.example/p.gif) <https://made-up.example/a>\n'
        '- [참조][r1]\n'
        '\n[r1]: https://made-up.example/ref\n'
        '- [원문](https://www.reuters.com/nvda-q3)\n'
    )
    out = dr.link_cited_news(report, _catalog())
    assert _hrefs(out) == ["https://www.reuters.com/nvda-q3"]       # 수집한 주소만 남는다
    assert "javascript:" not in out and "made-up.example/ref" not in out
    assert "기사" in out and "클릭" in out and "추적" in out        # 글자는 남긴다
    assert "<img" not in _MD.render(out)


def test_unknown_or_mismatched_ids_do_not_link():
    report = (
        '- [N99] "Some headline the model made up" (Reuters / 11/25)\n'
        # 번호는 N1(Trump…) 인데 제목은 다른 기사 — 잘못 붙인 번호에 링크를 걸지 않는다
        '- [N1] "Apple Stock Has 3 Things Going for It in 2027" (CNBC / 11/25)\n'
        '- [N1, N3] 둘 다 참고\n'
    )
    out = dr.link_cited_news(report, _catalog())
    assert re.search(r"\[N\d", out) is None, "표식이 본문에 남았다"
    # 둘째 줄은 번호가 틀렸지만 제목이 수집한 AAPL 기사와 정확히 같다 → 그 기사로 링크
    assert _hrefs(out) == ["https://247wallst.com/apple-2027/"]
    assert '"Some headline the model made up"' in out


def test_markers_in_body_sentences_leave_no_empty_parens():
    """실측(2026-11-30 미국 라이브): 모델이 본문 문장에 인용 표식을 달았고, 표식만 지우면
    '높아졌고(,)' · '확인()' 이 남았다. 괄호째 지운다."""
    report = ("* **핵심 원인:** 기대가 높아졌고([N1], [N3]), 확인([N2])이 이어졌다 [N1][N3]. "
              "소송 공지 [N1, N2] 도 있었다. 7.6% 하락한 상태（[N3]）로.\n")
    out = dr.link_cited_news(report, _catalog())
    assert out == ("* **핵심 원인:** 기대가 높아졌고, 확인이 이어졌다. "
                   "소송 공지 도 있었다. 7.6% 하락한 상태로.\n")


def test_marker_inside_the_quote_and_quote_followed_by_prose():
    """실측: '"[N20] OpenAI countersues…" 헤드라인(Reuters / …)' — 표식이 따옴표 안, 닫는 따옴표
    뒤가 문장이다. 링크하고 따옴표 안에 공백이 남지 않는다."""
    report = ('* 마감 후 보도된 "[N2] Nvidia guides above estimates" 헤드라인(Reuters / 11/25 16:20 ET)은\n'
              '* 그리고 [N3] "Apple Stock Has 3 Things Going for It in 2027" 이라는 기사\n')
    out = dr.link_cited_news(report, _catalog())
    assert _hrefs(out) == ["https://www.reuters.com/nvda-q3", "https://247wallst.com/apple-2027/"]
    assert '" Nvidia' not in out and re.search(r"\[N\d", out) is None
    assert '헤드라인(Reuters / 11/25 16:20 ET)은' in out


def test_translated_title_is_not_linked():
    out = dr.link_cited_news('- [N1] "트럼프, 젠슨 황 사면 가능성 언급" (CNBC / 11/25)\n', _catalog())
    assert _hrefs(out) == [] and "[N1]" not in out
    assert '"트럼프, 젠슨 황 사면 가능성 언급"' in out


def test_unsafe_collected_url_is_never_linked():
    """수집한 기사라도 http(s) 가 아니면 링크하지 않는다."""
    news = {"AAPL": [{"title": "Apple headline one", "publisher": "X", "time": "t",
                      "link": "javascript:alert(document.cookie)"},
                     {"title": "Apple headline two", "publisher": "X", "time": "t",
                      "link": "https://ok.example/a b"}]}
    cat = dr._news_catalog(news, {"AAPL": {"chg_pct": 1.0}})
    out = dr.link_cited_news('- [N1] "Apple headline one"\n- [N2] "Apple headline two"\n', cat)
    assert _hrefs(out) == [] and "javascript" not in out and "[N" not in out


def test_brackets_in_title_and_parens_in_url_survive():
    """한국 기사 제목의 [단독] · 주소의 괄호가 링크 문법을 깨지 않는다."""
    news = {"005930.KS": [{"title": '[단독] 삼성 "HBM4 공급" 확대', "publisher": "hankyung.com",
                           "time": "11/25 11:00 KST",
                           "link": "https://www.hankyung.com/article/2026(1125)?a=1&b=2"}]}
    cat = dr._news_catalog(news, {"005930.KS": {"chg_pct": 6.7}})
    out = dr.link_cited_news('  - [N1] "[단독] 삼성 "HBM4 공급" 확대" (한국경제 / 11/25 11:00 KST)\n', cat)
    assert _hrefs(out) == ["https://www.hankyung.com/article/2026%281125%29?a=1&amp;b=2"]
    assert _anchor_texts(out) == ['[단독] 삼성 &quot;HBM4 공급&quot; 확대']
    assert "(한국경제 / 11/25 11:00 KST)" in out


def test_exact_title_without_marker_is_linked_once_unambiguous():
    report = '- "Nvidia guides above estimates" (Reuters / 11/25 16:20 ET)\n- "Other text"\n'
    out = dr.link_cited_news(report, _catalog())
    assert _hrefs(out) == ["https://www.reuters.com/nvda-q3"]
    # 같은 제목이 두 주소로 수집됐으면 어느 쪽인지 모른다 — 링크하지 않는다
    news = {"A": [{"title": "Same title here", "link": "https://a.example/1"}],
            "B": [{"title": "Same title here", "link": "https://b.example/2"}]}
    cat = dr._news_catalog(news, {"A": {"chg_pct": 1.0}, "B": {"chg_pct": 2.0}})
    assert _hrefs(dr.link_cited_news('- "Same title here"\n', cat)) == []


def test_text_without_news_is_unchanged():
    body = "# 브리프\n\n* **특이 사항:** 벤치마크 대비 아웃퍼폼.\n* **[모니터링 리스크]:** VIX: 26 수준\n"
    assert dr.link_cited_news(body, _catalog()) == body


# ── 생성 경로 — 저장되는 본문에 링크가 들어간다 ───────────────────────────────────
# 2026-12-08 부터 모델은 섹션 2 공용 요약만 쓴다 (`_call_brief_model`). 섹션 1 은 코드, 섹션 3 은
# 시장 공용(`brief_digest.big_events`) — 여기서는 대역으로 막는다.

def _clear_brief_memory() -> None:
    from backend.services import market_data as md
    with md._cache_lock:
        for k in [k for k in md._cache if str(k).startswith("shared:brief_")]:
            md._cache.pop(k, None)


@pytest.fixture
def brief_env(monkeypatch):
    _clear_brief_memory()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(_PRICES))
    monkeypatch.setattr(dr, "_collect_news", lambda pd_, market="US": {t: v for t, v in _NEWS.items() if t in pd_})
    monkeypatch.setattr(dr, "_collect_us_news", lambda t, s=None, **kw: "")
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {})
    monkeypatch.setattr(dr, "_ticker_facts", lambda days: {})
    from backend.services import brief_digest
    monkeypatch.setattr(brief_digest, "big_events", lambda market, **kw: {
        "status": "ok", "md": "* **[경제지표] 일정:** 발표 예정이다.", "session": "2026-11-26",
        "created_at": "2026-11-25T22:00:00+00:00"})
    yield
    _clear_brief_memory()


def _blocks_model(bodies: dict, seen: dict | None = None):
    """공용 요약 모델 대역 — 프롬프트의 '종목' 목록 순서대로 `bodies[티커]` 를 블록으로 돌려준다."""
    def call(api_key, prompt, **kw):
        if seen is not None:
            seen.setdefault("prompts", []).append(prompt)
        listed = prompt.split("=== 종목 ===", 1)[1].split("=== 관련 뉴스 ===", 1)[0].split()
        return "\n".join(f"=== 블록: {t} ===\n{bodies.get(t, '수집된 관련 뉴스가 없습니다.')}" for t in listed)
    return call


def test_generate_daily_report_stores_links_and_keeps_disclaimer_last(monkeypatch, brief_env):
    seen: dict = {}
    monkeypatch.setattr(dr, "_call_brief_model", _blocks_model({
        "NVDA": "트럼프 대통령이 사면 가능성을 언급했다고 보도됐다 [N1]. "
                "다른 글 ([출처](https://invented.example/x)).",
        "AAPL": "애플 관련 전망 기사가 나왔다 [N2]."}, seen))
    report, _ = dr.generate_daily_report({"NVDA": {"q": 1, "avg": 1}, "AAPL": {"q": 1, "avg": 1}},
                                         lambda m: None, "US", trade_log=[])
    assert '[N1] "Trump open' in seen["prompts"][0]
    hrefs = _hrefs(report)
    assert "https://www.cnbc.com/2026/11/25/trump-huang.html" in hrefs
    assert "invented.example" not in "".join(hrefs)
    assert not re.search(r"\[[NW]\d", report)
    from backend.services.disclaimer import AI_LABEL_BRIEF
    assert report.rstrip().endswith(AI_LABEL_BRIEF.strip()) or AI_LABEL_BRIEF.strip() in report[-400:]


def test_link_failure_still_ships_the_brief_without_markers(monkeypatch, brief_env, caplog):
    monkeypatch.setattr(dr, "_call_brief_model", _blocks_model({"NVDA": "사면 언급이 보도됐다 [N1]."}))

    def boom(*a, **kw):
        raise RuntimeError("x")

    monkeypatch.setattr(dr, "link_cited_news", boom)
    with caplog.at_level("WARNING", logger="backend.services.daily_report"):
        report, _ = dr.generate_daily_report({"NVDA": {"q": 1, "avg": 1}}, lambda m: None, "US",
                                             trade_log=[])
    assert "[N1]" not in report and "사면 언급이 보도됐다" in report
    assert any("링크 연결 실패" in r.getMessage() for r in caplog.records)


# ── 웹 수집(Perplexity) 출처 — [W] 번호 (운영자 요청 후속 2026-11-30) ────────────────
# 한국 라이브 브리핑이 링크 0개였다: 모델이 주소 없는 웹 수집 요약만 인용했다. Perplexity 응답의
# 출처 주소(citations · search_results)를 [W] 번호로 실어 같은 방식으로 링크한다. 주소는 그
# 응답에 있던 http(s) 것만 쓴다.

_PPLX_BODY = {
    "choices": [{"message": {"content":
        "- SK hynix jumped on buyback hopes (Maeil Business, 11/30) [1][3]\n"
        "- KOSPI recovered 5,000 (Yonhap) [2]\n- Unsourced claim [7]"}}],
    "citations": ["https://www.mk.co.kr/news/stock/111", "javascript:alert(1)",
                  "https://www.yna.co.kr/view/222"],
    "search_results": [
        {"title": "SK하이닉스 자사주 매입 확대", "url": "https://www.mk.co.kr/news/stock/111", "date": "2026-11-30"},
        {"title": "코스피 5000 회복", "url": "javascript:alert(1)"},
        {"title": "반도체주 급등", "url": "https://www.yna.co.kr/view/222", "date": "2026-11-30"},
    ],
}


def test_perplexity_search_keeps_response_sources(monkeypatch):
    from backend.services import perplexity
    monkeypatch.setattr(perplexity, "_post", lambda *a, **k: _PPLX_BODY)
    got: list = []
    text = perplexity.search("q", market="KR", sources=got)
    assert text.startswith("- SK hynix")
    assert [(s["n"], s["url"], s["title"]) for s in got] == [
        (1, "https://www.mk.co.kr/news/stock/111", "SK하이닉스 자사주 매입 확대"),
        (2, "javascript:alert(1)", "코스피 5000 회복"),
        (3, "https://www.yna.co.kr/view/222", "반도체주 급등"),
    ]
    # citations 가 없으면 search_results 순서
    only = {"search_results": [{"title": "A", "url": "https://a.example/1"}]}
    assert perplexity.response_sources(only) == [
        {"n": 1, "url": "https://a.example/1", "title": "A", "date": ""}]


def test_web_block_is_renumbered_with_only_safe_api_urls():
    reg: list = [{"id": "W1", "title": "earlier", "link": "https://x.example/0", "date": ""}]
    src = [{"n": 1, "url": "https://www.mk.co.kr/news/stock/111", "title": "SK하이닉스 자사주 매입 확대", "date": "2026-11-30"},
           {"n": 2, "url": "javascript:alert(1)", "title": "코스피", "date": ""},
           {"n": 3, "url": "https://www.yna.co.kr/view/222", "title": "", "date": ""}]
    out = dr._number_web_sources(_PPLX_BODY["choices"][0]["message"]["content"], src, reg)
    # 번호는 브리핑 전체에서 이어진다 (W1 은 앞 블록 것)
    assert "buyback hopes (Maeil Business, 11/30) [W2][W3]" in out
    assert "KOSPI recovered 5,000 (Yonhap)\n" in out        # javascript 출처의 [2] 는 지운다
    assert "[7]" not in out and "Unsourced claim" in out
    assert '  - [W2] "SK하이닉스 자사주 매입 확대" (mk.co.kr, 2026-11-30)' in out
    assert "  - [W3] (yna.co.kr)" in out
    assert "javascript" not in out
    assert [r["id"] for r in reg] == ["W1", "W2", "W3"]


def test_perplexity_search_outside_a_brief_is_unchanged(monkeypatch):
    from backend.services import perplexity
    monkeypatch.setattr(perplexity, "_post", lambda *a, **k: _PPLX_BODY)
    assert dr._WEB_SOURCES.get() is None
    assert dr._perplexity_search("q", market="KR") == _PPLX_BODY["choices"][0]["message"]["content"]


def test_web_markers_link_to_api_urls_without_title_match():
    cat = _catalog() + dr._web_catalog([
        {"id": "W1", "title": "SK하이닉스 자사주 매입 확대", "link": "https://www.mk.co.kr/news/stock/111"}])
    report = ('  - [W1] "SK hynix surges on buyback hopes" (Maeil Business / 11/30)\n'
              '  - [W9] "Made-up web item" (Reuters)\n')
    out = dr.link_cited_news(report, cat)
    # 영문 요약 제목이라도 그 응답의 주소로 링크 (웹 출처는 제목 대조 없음)
    assert _hrefs(out) == ["https://www.mk.co.kr/news/stock/111"]
    assert _anchor_texts(out) == ["SK hynix surges on buyback hopes"]
    assert re.search(r"\[[NW]\d", out) is None and '"Made-up web item"' in out


def test_generate_daily_report_links_web_sources_end_to_end(monkeypatch, brief_env):
    from backend.services import perplexity
    monkeypatch.setattr(perplexity, "_post", lambda *a, **k: _PPLX_BODY)
    monkeypatch.setattr(dr, "_collect_us_news", _REAL_COLLECT_US)     # 웹 수집은 실제 경로 (응답만 대역)
    seen: dict = {}
    monkeypatch.setattr(dr, "_call_brief_model", _blocks_model({
        "NVDA": "사면 언급이 보도됐다 [N1]. 반도체주가 보도됐다 [W2]."}, seen))
    report, _ = dr.generate_daily_report({"NVDA": {"q": 1, "avg": 1}, "AAPL": {"q": 1, "avg": 1}},
                                         lambda m: None, "US", trade_log=[])
    p = seen["prompts"][0]
    assert "[W1][W2]" in p and "출처 목록" in p
    hrefs = _hrefs(report)
    assert "https://www.cnbc.com/2026/11/25/trump-huang.html" in hrefs
    assert "https://www.yna.co.kr/view/222" in hrefs
    assert dr._WEB_SOURCES.get() is None, "번호표가 브리핑 뒤에도 열려 있다"


def test_korean_prompt_prefers_naver_headlines_for_why_it_moved():
    kr_prices = {"005930.KS": {"close": 1.0, "chg_pct": 7.0, "pos_val": 1.0, "day_pnl": 0.1,
                               "sector": "IT", "as_of": "2026-11-27"},
                 "__date": "2026년 11월 27일 (금)", "__session": "2026-11-27"}
    from datetime import date
    kr = dr._build_why_prompt(_rows(kr_prices), {}, "KR", date(2026, 11, 27))
    us = dr._build_why_prompt(_rows(_PRICES), _NEWS, "US", date(2026, 11, 25))
    for p in (kr, us):
        assert "[W번호]" in p and "출처 목록" in p
    assert "요약은 이 목록을 첫 근거로" in kr
    assert "1개 이상 [N] 번호로 인용한다" in kr
    assert "첫 근거로" not in us
