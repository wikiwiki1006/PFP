"""
직접 시나리오 = 산업·요인 설명만 · AI PICK 은 그대로 (운영자 결정 2026-12-08).

투자자문업(자본시장법 제6조 — 대가 요건 없음, 대법원 2018도4413 '특정' = 개별 사정 반영) 위험을 없앤다.
이용자가 사건 문장을 써서 돌리는 직접 시나리오에서 종목 판정(투자 전략 · 종목별 영향 · 최종 판정)을 빼고,
종목 입력('분석 대상 종목' · '포트폴리오에서 불러오기')도 없앴다. AI PICK(매주 공용 리포트)은 같은
에이전트 코드를 쓰므로 갈래 인자(`variant`)로 나눴고, **AI PICK 의 프롬프트·항목은 바이트 단위로 같아야 한다.**

모델·뉴스 검색은 부르지 않는다 — 프롬프트 문자열과 호출 기록만 본다.

AI PICK 해시를 **일부러** 바꿨다면(프롬프트 수정) 이 파일 아래 `_PICK_*` 값을 새로 재서 바꾼다 —
재는 방법은 `_pick_prompt_hashes()` · `_pick_run_hash()` 를 그대로 부르면 된다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import types
from unittest import mock

import pytest

from backend.services import ai_analysis as A

_TODAY = "2026-01-02 (금)"


# ── AI PICK: 바뀌지 않는다 ─────────────────────────────────────────────────────

def _pick_prompt_hashes() -> dict[str, str]:
    out = {}
    with mock.patch.object(A, "_today", return_value=_TODAY):
        for m in ("US", "KR"):
            for prev, lim in (([], A.CONTEXT_CHAR_LIMIT), (["앞 결과 하나", "앞 결과 둘"], A.PHASE2_CONTEXT_LIMIT)):
                ags = A._build_agents("관세 인상", "AAPL (Apple)\nMSFT", prev_results=prev,
                                      context_limit=lim, market=m)
                s = json.dumps(ags, ensure_ascii=False, sort_keys=True)
                out[f"{m}:{len(prev)}"] = hashlib.sha256(s.encode()).hexdigest()
    out["modes"] = hashlib.sha256(json.dumps(A.ANALYSIS_MODES, sort_keys=True).encode()).hexdigest()
    return out


# 2026-12-08 갈래를 나누기 **전** 코드에서 잰 값.
_PICK_PROMPTS = {
    "US:0": "2c5d38bf0d49b7df83e3f43914bcbb1f146d18b59e6b275b42c96b1413d14adb",
    "US:2": "63d159925d12c7e6cb9c3c92b43350e9d9c8c51c23978a8583454bd15840bca9",
    "KR:0": "88c555728647764f1b1e0ea24fdfda64eb3675667a97b9ae2648d429bdfd2299",
    "KR:2": "4f5290c273c8b88b5d30d68463fcfb08a5bf8db72da6286512e85ab16c0e135c",
    "modes": "11e63e9898f48e6b8a1f20413781c5dcbf60d2fad707eb367e897188930edaae",
}


def test_ai_pick_prompts_and_items_are_byte_identical():
    assert _pick_prompt_hashes() == _PICK_PROMPTS
    assert A.ANALYSIS_MODES == {"fast": [1, 6, 9], "standard": [1, 3, 6, 8, 9],
                                "full": [1, 2, 3, 4, 5, 6, 7, 8, 9]}


def _pick_run_hash(model_key: str, mode: str, market: str, **kw) -> str:
    """run_macro_agents 의 AI PICK 경로가 모델에 보내는 것 전부(프롬프트·모델·토큰·맥락)와 결과 항목."""
    calls = []

    def fake(prompt, model, max_tokens, perplexity_ctx="", should_cancel=None):
        calls.append([prompt, model, max_tokens, perplexity_ctx])
        return "본문 " + str(max_tokens)

    with mock.patch.object(A, "_today", return_value=_TODAY), \
         mock.patch.object(A, "gather_yfinance_market_data", return_value="시장 지표"), \
         mock.patch.object(A, "gather_news_block", return_value="뉴스 블록"), \
         mock.patch.object(A, "_company_names", return_value={"AAPL": "Apple"}), \
         mock.patch.object(A, "call_claude", side_effect=fake):
        out = A.run_macro_agents("관세 인상", ["AAPL", "MSFT"], model_key=model_key, mode=mode,
                                 market=market, **kw)
    s = json.dumps({"calls": sorted(calls),
                    "out": [[a["id"], a["name"], a["text"], a["ok"]] for a in out]},
                   ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(s.encode()).hexdigest()


_PICK_RUNS = {
    ("haiku", "fast", "US"): "12f7d598fca39c3bcaec808bb4dc7374b0423b3615a7adab705fb5d121c760f4",
    ("haiku", "fast", "KR"): "9de2e2ddbc06e1b6e02c3ea0eb443b540d09a191bd28a4e893b64734aba6f2a5",
    ("haiku", "full", "US"): "96cd13f78b04e2f4350e9d9f25c7f1efe06bce279a6ed6bda85523a062f59454",
    ("haiku", "full", "KR"): "9e2c8ca70749c238d8286a9c5ade794d72c9c146d9553f429d9aa8604cde985a",
    ("sonnet", "fast", "US"): "9e2864bf7640c586543c9f0ee2f1d8da0ca92d37b6b3562ff443df74521bfea5",
    ("sonnet", "fast", "KR"): "68a50e6965f8cca096063dfcec0331a7adb91a1c07b8ebcef384ce9fe08ac059",
    ("sonnet", "full", "US"): "73cb6be04969abf5aa4baa6c7623bd600c3ba6b45c61a2f0b6f60450cd4e0f28",
    ("sonnet", "full", "KR"): "cea84b86f8af917b8f55370b29e7cfc6c3ed1e6a36ebbe070ab0cd902832823e",
}


@pytest.mark.parametrize("key", sorted(_PICK_RUNS))
def test_ai_pick_run_is_byte_identical(key):
    model_key, mode, market = key
    assert _pick_run_hash(model_key, mode, market) == _PICK_RUNS[key], "기본 갈래(AI PICK)가 바뀌었다"
    assert _pick_run_hash(model_key, mode, market, variant=A.VARIANT_PICK) == _PICK_RUNS[key]


def test_ai_pick_generation_uses_the_pick_variant(monkeypatch):
    """scenario_picks 는 갈래를 넘기지 않는다 → 기본(VARIANT_PICK). 넘긴다면 VARIANT_PICK 이어야 한다."""
    from backend.services import scenario_picks as SPK
    seen: list[dict] = []

    def fake_run(**kw):
        seen.append(kw)
        return [{"id": 1, "name": "이벤트 분석", "text": "본문", "ok": True},
                {"id": 8, "name": "종목별 영향", "ok": True,
                 "text": '[{"ticker": "AAPL", "impact": "긍정", "reason": "r", "horizon": "단기(1개월)"}]'},
                {"id": 9, "name": "최종 판정", "ok": True,
                 "text": '{"cards": [{"title": "기본", "headline": "h", "summary": "s", "color": "info"}]}'}]

    monkeypatch.setattr(A, "run_macro_agents", fake_run)
    value = SPK.generate_one("US", {"prompt": "관세"}, "full", require_news=False)
    assert seen and seen[0].get("variant", A.VARIANT_PICK) == A.VARIANT_PICK
    assert seen[0]["tickers"], "AI PICK 은 시장 대표 종목으로 종목별 영향을 그대로 만든다"
    assert value["result"]["verdict_cards"] and value["result"]["ticker_impacts"]


# ── 직접 시나리오: 산업·요인 설명만 ───────────────────────────────────────────

_DIRECT_LABELS = {1: "이벤트 분석", 2: "역사적 유사 사례", 3: "시장 반응 전망",
                  4: "섹터 영향 분석", 5: "현재 vs 과거 비교", 7: "리스크 요인"}


def _direct(market: str, prev=None) -> dict[int, dict]:
    with mock.patch.object(A, "_today", return_value=_TODAY):
        return {a["id"]: a for a in A._build_direct_agents("관세 인상", prev_results=prev, market=market)}


def test_direct_items_are_explanations_only():
    assert A.DIRECT_ANALYSIS_MODES == {"fast": [1, 3, 4], "standard": [1, 2, 3, 4, 7],
                                       "full": [1, 2, 3, 4, 5, 7]}
    for ids in A.DIRECT_ANALYSIS_MODES.values():
        assert not {6, 8, 9} & set(ids), "투자 전략·종목별 영향·최종 판정은 직접 시나리오에 없다"
        assert all(i <= 7 for i in ids)
    for m in ("US", "KR"):
        ags = _direct(m)
        assert {i: a["label"] for i, a in ags.items()} == _DIRECT_LABELS
        assert "리스크 관리" not in {a["label"] for a in ags.values()}


# 범위 규칙 블록(금지어를 일부러 담고 있다)을 뺀 에이전트 고유 틀에 남으면 안 되는 말.
_FORBIDDEN_IN_TEMPLATE = (
    "비중", "매수", "매도", "확신도", "예상 수익률", "예상 하락률", "수익률 범위", "목표가",
    "모델 포트폴리오", "자산 배분", "자산배분", "대표 종목", "티커", "ticker", "종목",
    "헤지", "손절", "청산", "포지션", "관점", "JSON", "추천", "유망", "AAPL", "삼성전자",
    "확률",
)


@pytest.mark.parametrize("market", ["US", "KR"])
def test_direct_prompts_have_no_stock_or_weight_instructions(market):
    rule = A.direct_scope_rule()
    for prev in (None, ["앞 결과"]):
        for ag_id, ag in _direct(market, prev).items():
            assert rule in ag["prompt"], f"#{ag_id} 범위 규칙 누락"
            body = ag["prompt"].replace(rule, "")
            left = [w for w in _FORBIDDEN_IN_TEMPLATE if w in body]
            assert not left, f"직접 시나리오 #{ag_id}({ag['label']}) 틀에 종목 판정·비중 지시: {left}"
            # AI PICK 의 표현 규칙(비중 의견·모델 포트폴리오 예시를 허용)이 섞이면 안 된다.
            assert A.scenario_opinion_rule(market) not in ag["prompt"]


def test_direct_scope_rule_forbids_the_judgment_family():
    rule = A.direct_scope_rule()
    for w in ("종목", "비중", "자산배분", "목표가", "예상 수익률", "확신도", "헤지", "보유"):
        assert w in rule, w


def _run_direct(mode: str, market: str = "US", tickers=("AAPL", "005930.KS"), reply="본문"):
    calls = []

    def fake(prompt, model, max_tokens, perplexity_ctx="", should_cancel=None):
        calls.append(prompt + "\n" + perplexity_ctx)
        return reply

    names = mock.Mock(return_value={"AAPL": "Apple"})
    with mock.patch.object(A, "gather_yfinance_market_data", return_value="시장 지표"), \
         mock.patch.object(A, "gather_news_block", return_value="뉴스 블록"), \
         mock.patch.object(A, "_company_names", names), \
         mock.patch.object(A, "call_claude", side_effect=fake):
        out = A.run_macro_agents("관세 인상", list(tickers), model_key="haiku", mode=mode,
                                 market=market, variant=A.VARIANT_DIRECT)
    return out, calls, names


@pytest.mark.parametrize("mode", ["fast", "standard", "full"])
def test_direct_run_ignores_tickers_and_runs_only_explanations(mode, caplog):
    with caplog.at_level(logging.WARNING, logger=A.logger.name):
        out, calls, names = _run_direct(mode)
    assert [a["id"] for a in out] == A.DIRECT_ANALYSIS_MODES[mode]
    assert len(calls) == len(A.DIRECT_ANALYSIS_MODES[mode])
    assert not any("AAPL" in c or "005930" in c or "Apple" in c for c in calls), "종목이 프롬프트에 실렸다"
    names.assert_not_called()
    assert any("쓰지 않는다" in r.getMessage() for r in caplog.records)


def test_direct_run_unknown_mode_falls_back_to_fast_explanations():
    out, _calls, _ = _run_direct("nope", tickers=())
    assert [a["id"] for a in out] == A.DIRECT_ANALYSIS_MODES["fast"]


def test_direct_run_warns_on_off_scope_output(caplog):
    with caplog.at_level(logging.WARNING, logger=A.logger.name):
        out, _c, _n = _run_direct("fast", tickers=(), reply="반도체 비중 확대 관점, 확신도 80점")
    assert all(a["text"] == "반도체 비중 확대 관점, 확신도 80점" for a in out), "고치지 않는다 — 경고만"
    assert any("범위 밖 표현" in r.getMessage() for r in caplog.records)


def test_check_direct_scope():
    assert A.check_direct_scope("에너지 업종은 유가 경로로 우호적일 수 있다") == []
    assert "확신도" in A.check_direct_scope("확신도 70점")
    assert "모델 포트폴리오" in A.check_direct_scope("모델 포트폴리오 예시 비중 10%")


def test_unknown_variant_is_an_error_not_the_pick_layout():
    with pytest.raises(ValueError):
        A.run_macro_agents("관세", [], variant="mystery")
    with pytest.raises(ValueError):
        A._agents_for("mystery", "관세", "", None, A.CONTEXT_CHAR_LIMIT, "US")


# ── 라우터: 직접 시나리오 잡 · 옛 저장본 · 모드 목록 ───────────────────────────

class _SyncThread:
    def __init__(self, target=None, daemon=None, name=None):
        self._target = target

    def start(self):
        self._target()


class _FakeStore:
    def __init__(self):
        self.done: dict = {}

    def cancel_token(self, job_id):
        return lambda: False

    def update_if(self, job_id, expect, data):
        self.done[job_id] = data
        return True


def test_router_runs_direct_variant_and_drops_tickers(monkeypatch, caplog):
    from backend.models.macro import MacroAnalysisRequest
    from backend.routers import macro as M
    store = _FakeStore()
    saved: list[dict] = []
    seen: list[dict] = []
    monkeypatch.setattr(M, "threading", types.SimpleNamespace(Thread=_SyncThread))
    monkeypatch.setattr(M, "_store", store)
    monkeypatch.setattr(M, "_job_set", lambda *a, **k: None)
    monkeypatch.setattr(M, "resolve_model_tier", lambda *a, **k: "basic")
    monkeypatch.setattr(M, "save_report", lambda *a, **k: saved.append({"a": a, "k": k}) or 1)

    def fake_run(**kw):
        seen.append(kw)
        return [{"id": 1, "name": "이벤트 분석", "text": "x", "elapsed": 1.0, "ok": True}]

    monkeypatch.setattr(M, "run_macro_agents", fake_run)
    req = MacroAnalysisRequest(event="관세 인상", tickers=["AAPL", "NVDA"], mode="standard")
    with caplog.at_level(logging.WARNING, logger=M.logger.name):
        started = M.analyze_macro(req, _auth={"uid": "u1"}, market="KR")
    assert seen[0]["variant"] == A.VARIANT_DIRECT
    assert seen[0]["tickers"] == [] and seen[0]["market"] == "KR"
    assert any("종목 2개" in r.getMessage() for r in caplog.records)
    result = store.done[started["job_id"]]["result"]
    assert result["scenario_kind"] == M.DIRECT_KIND
    for k in ("verdict_cards", "ticker_impacts", "portfolio_actions"):
        assert k not in result
    stored = json.loads(saved[0]["a"][1])
    assert stored["scenario_kind"] == M.DIRECT_KIND and "ticker_impacts" not in stored
    assert saved[0]["k"]["scope"] == "private" and saved[0]["k"]["market"] == "KR"


def test_request_model_still_accepts_old_clients_with_tickers():
    from backend.models.macro import MacroAnalysisRequest
    req = MacroAnalysisRequest(event="e", tickers=["AAPL"])
    assert req.tickers == ["AAPL"]          # 받되(422 아님) 라우터가 버린다


def _legacy_report() -> dict:
    return {
        "event": "관세",
        "agents": [{"id": i, "name": f"a{i}", "text": f"t{i}", "ok": True} for i in range(1, 10)],
        "verdict_cards": [{"title": "기본"}],
        "ticker_impacts": [{"ticker": "AAPL", "impact": "긍정"}],
        "news_unavailable": False,
    }


def test_old_saved_report_is_trimmed_on_read(monkeypatch):
    from backend.routers import macro as M
    monkeypatch.setattr(M, "get_report_content",
                        lambda name, uid: json.dumps(_legacy_report(), ensure_ascii=False))
    out = M.get_macro_report("macro_20261201_x.json", _auth={"uid": "u1"}, market="US")
    assert [a["id"] for a in out["agents"]] == [1, 2, 3, 5]
    assert out["legacy_trimmed"] is True
    for k in ("verdict_cards", "ticker_impacts"):
        assert k not in out
    assert out["event"] == "관세" and out["news_unavailable"] is False


def test_old_format_portfolio_actions_and_bad_ids_are_dropped():
    from backend.routers import macro as M
    data = {"event": "e", "portfolio_actions": [{"ticker": "AAPL", "action": "매도"}],
            "agents": [{"id": "1", "text": "a"}, {"id": None, "text": "?"}, {"id": 8, "text": "b"}, "junk"]}
    out = M._direct_view(data)
    assert [a["text"] for a in out["agents"]] == ["a"]
    assert "portfolio_actions" not in out and out["legacy_trimmed"] is True


def test_current_format_report_passes_through():
    from backend.routers import macro as M
    data = {"event": "e", "scenario_kind": M.DIRECT_KIND,
            "agents": [{"id": i, "text": "x"} for i in (1, 2, 3, 4, 5, 7)]}
    assert M._direct_view(data) == data


def test_modes_endpoint_lists_direct_modes():
    from backend.routers import macro as M
    assert M.list_modes()["modes"] == A.DIRECT_ANALYSIS_MODES


# ── 반박 리뷰 (2026-12-08) — 뉴스 재료 · 사후 점검 · 옛 기록 ──────────────────────

def _news_hash(market: str, **kw) -> str:
    """뉴스 블록 경로 전체(Perplexity 에 보내는 프롬프트·인자와 돌아온 블록)."""
    seen = []
    with mock.patch.object(A, "_today", return_value=_TODAY), \
         mock.patch.object(A, "_call_perplexity", side_effect=lambda p, **k: seen.append([p, k]) or "- news item"):
        blk = A.gather_news_block("관세 인상", market, **kw)
    s = json.dumps({"prompts": seen, "block": blk}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(s.encode()).hexdigest()


# 2026-12-08 갈래를 나누기 **전** 코드(dev @2d3bc58)에서 잰 값 — AI PICK 의 뉴스 검색은 그대로다.
_PICK_NEWS = {
    "US": "55da805c81e6f5fd84196693b6015cdad6f36d374dba96f9581d13e3308033c0",
    "KR": "e51feaedc50d0e5ef0ca67ab5f35dde60481d752dea3240e2129a50d11fde9e9",
}


@pytest.mark.parametrize("market", ["US", "KR"])
def test_ai_pick_news_prompt_is_byte_identical(market):
    assert _news_hash(market) == _PICK_NEWS[market]
    assert _news_hash(market, variant=A.VARIANT_PICK) == _PICK_NEWS[market]


def _direct_news_prompt(market: str) -> str:
    seen = []
    with mock.patch.object(A, "_call_perplexity", side_effect=lambda p, **k: seen.append(p) or ""):
        A.gather_perplexity_context("관세 인상", market, variant=A.VARIANT_DIRECT)
    assert len(seen) == 1
    return seen[0]


@pytest.mark.parametrize("market", ["US", "KR"])
def test_direct_news_prompt_asks_for_industries_not_companies_or_sell_side(market):
    p = _direct_news_prompt(market)
    low = p.lower()
    for w in ("korea-listed companies", "us-listed companies", "companies directly affected",
              "sell-side", "brokerage", "samsung", "sk hynix", "hyundai"):
        assert w not in low, f"직접 시나리오 뉴스 검색이 종목·증권사 의견을 요청한다: {w!r}"
    assert "industr" in low and "price target" in low   # 산업 단위로 묻고, 목표가·의견은 빼라고 한다
    assert ("SOUTH KOREA" in p) == (market == "KR")      # 시장 방향은 그대로 (§2.1)


def test_unknown_variant_news_is_an_error():
    with pytest.raises(ValueError):
        A.gather_perplexity_context("관세", "US", variant="mystery")


def test_direct_run_strips_analyst_calls_from_news(caplog):
    """뉴스 검색이 증권사 의견·목표가를 실어 와도 직접 시나리오 에이전트에는 가지 않는다 (재현 R3)."""
    calls, prompts = [], []
    news = ("- Tariff hike lifts shipping rates; exporters face margin squeeze (Reuters, 2026-12-07)\n"
            "- Samsung Electronics upgraded to Buy, TP 120,000\n"
            "- 증권가, 반도체 목표주가 일제히 상향\n"
            "- Analysts move to overweight on Korean exporters\n"
            "- KRW weakens past 1,450 as foreign outflows continue")
    with caplog.at_level(logging.INFO, logger=A.logger.name), \
         mock.patch.object(A, "gather_yfinance_market_data", return_value="시장"), \
         mock.patch.object(A, "_call_perplexity", side_effect=lambda p, **k: prompts.append(p) or news), \
         mock.patch.object(A, "call_claude",
                           side_effect=lambda p, m, t, perplexity_ctx="", should_cancel=None:
                           calls.append(perplexity_ctx) or "본문"):
        A.run_macro_agents("관세 인상", [], model_key="haiku", mode="fast", market="KR",
                           variant=A.VARIANT_DIRECT)
    fed = [c for c in calls if "Perplexity" in c]      # 뉴스를 받는 에이전트(이벤트 분석·시장 반응 전망)
    assert fed, "뉴스를 받는 에이전트가 있어야 한다"
    for c in fed:
        for w in ("Buy", "TP 120,000", "목표주가", "overweight"):
            assert w not in c, f"증권사 의견이 직접 시나리오 에이전트에 들어갔다: {w}"
        assert "shipping rates" in c and "KRW weakens" in c, "사실 보도까지 지우면 안 된다"
    assert "sell-side" not in prompts[0].lower()
    assert any("3줄" in r.getMessage() for r in caplog.records), "뺀 줄 수를 로그로 남긴다"


def test_pick_news_block_keeps_analyst_lines():
    news = "- Samsung Electronics upgraded to Buy, TP 120,000"
    with mock.patch.object(A, "_call_perplexity", return_value=news):
        assert news in A.gather_news_block("관세", "KR")


# 재현 R1 — 사후 점검이 종목·티커·비중 의견의 변형을 못 잡았다.
_OFF_SCOPE_SAMPLES = [
    "반도체 업종에서는 삼성전자와 SK하이닉스가 가장 큰 수혜를 받을 수 있다.",
    "NVDA, AAPL 은 긍정적 영향이 예상된다.",
    "에너지 비중을 늘리는 것이 유리해 보인다.",
    "방산주 매수 의견이 우세하다.",
    "조선 수혜주에 관심이 모인다.",
    "목표 주가는 12만 원이다.",
    "엔비디아와 테슬라가 영향을 받는다.",
    "005930.KS 는 수출 비중이 크다.",
]


@pytest.mark.parametrize("text", _OFF_SCOPE_SAMPLES)
def test_check_direct_scope_catches_stock_mentions_and_opinion_variants(text, monkeypatch):
    monkeypatch.setattr(A, "_kr_stock_names", lambda: ["삼성전자", "SK하이닉스", "대상", "기아"])
    assert A.check_direct_scope(text), f"경고 없이 통과: {text}"


@pytest.mark.parametrize("text", [
    "KOSPI 와 KOSDAQ 이 약세, VIX 상승, FOMC 이후 USD/KRW 1,450원.",
    "GDP·CPI·PCE 둔화와 ECB·BOJ 정책 차이, WTI 유가, AI·HBM·EV 수요.",
    "S&P500 과 NASDAQ 의 ETF 자금 흐름, 미국 10Y 금리, OPEC 감산.",
    "분석 대상 산업은 반도체와 2차전지다. 애플리케이션 수요가 늘었다.",
    "섹터 비중이 큰 지수는 변동성이 커질 수 있다.",
])
def test_check_direct_scope_leaves_macro_vocabulary_alone(text, monkeypatch):
    # 두 글자 이름('대상' '동서')은 일반어와 겹쳐 사전에서 거른다 — 사전 읽기 단계부터 태운다.
    from backend.services import korea_universe as KU
    monkeypatch.setattr(KU, "cached_name_dict",
                        lambda: {"005930.KS": "삼성전자", "001680.KS": "대상", "026960.KS": "동서", "000270.KS": "기아"})
    assert A.check_direct_scope(text) == []
    assert A.check_direct_scope("기아와 삼성전자") == ["기아", "삼성전자"]


def test_kr_name_lookup_failure_is_logged_not_raised(monkeypatch, caplog):
    from backend.services import korea_universe as KU

    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(KU, "cached_name_dict", boom)
    with caplog.at_level(logging.WARNING, logger=A.logger.name):
        assert A._kr_stock_names() == []
    assert any("종목명" in r.getMessage() for r in caplog.records)


def test_direct_run_warning_counts_off_scope_hits(caplog, monkeypatch):
    monkeypatch.setattr(A, "_kr_stock_names", lambda: [])
    with caplog.at_level(logging.WARNING, logger=A.logger.name):
        _run_direct("fast", tickers=(), reply="NVDA 와 AAPL 은 수혜주, 비중을 늘리는 관점")
    msgs = [r.getMessage() for r in caplog.records if "범위 밖 표현" in r.getMessage()]
    assert msgs and all("건" in m for m in msgs)


def test_old_saved_report_drops_kept_items_with_stock_or_weight_talk(monkeypatch):
    """옛 1·2·3·5 항목은 옛 표현 규칙(비중 의견 허용)으로 쓰였다 — 범위 밖 표현이 있으면 그 항목도 뺀다."""
    from backend.routers import macro as M
    monkeypatch.setattr(A, "_kr_stock_names", lambda: [])
    data = {"event": "e", "agents": [
        {"id": 1, "text": "관세가 오르면 수출 업종의 마진이 줄 수 있다."},
        {"id": 2, "text": "2018년에는 XLU 비중 확대 관점이 유효했다."},
        {"id": 3, "text": "NVDA 는 긍정적 영향."},
        {"id": 5, "text": "그때와 지금은 금리 수준이 다르다."},
    ]}
    out = M._direct_view(data)
    assert [a["id"] for a in out["agents"]] == [1, 5]
    assert out["legacy_trimmed"] is True
