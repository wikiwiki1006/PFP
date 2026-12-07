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
