"""
브리핑 객관화 (운영자 결정 2026-12-08 — 투자자문업 위험 제거).

자본시장법 제6조의 투자자문업은 대가 요건이 없고, 대법원 2018도4413 은 '특정인' 을 **개별 사정을 반영한**
조언으로 읽는다. 개인 보유를 넣고 AI 가 평가·검토·제안을 쓰는 것이 핵심 위험이다. 그래서:

  · 섹션 1(포트폴리오 요약)은 코드가 **지표 문장만** 만든다 — 모델 호출 없음, 평가·권유 단어 없음.
  · 섹션 3(전날: 오늘 장 시작 전 빅 이벤트 · 장중: 지금 화제인 사건)은 **시장 공용** — 키는 시장 + 세션(또는
    시간 구간)뿐, 개인 데이터는 프롬프트·질의·키·저장값 어디에도 없다. lease 로 한 번만 만든다.
  · 모델이 쓴 글은 표현 검사(`check_objective_tone`)를 지나고, 어기면 한 번 다시 → 그래도면 그 문장을 빼고 경고.
  · 관리자 스위치 `ai_enabled` 가 꺼지면 공용 섹션을 새로 만들지 않고 그렇다고 적는다.

LLM·Perplexity·네트워크를 부르지 않는다 (전부 대역).
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime
import zoneinfo

import pytest

from backend.services import brief_digest as bd
from backend.services import daily_report as dr
from backend.services import intraday_report as ir
from backend.services import market_data as md
from backend.services import shared_cache as sc

ET = zoneinfo.ZoneInfo("America/New_York")
KST = zoneinfo.ZoneInfo("Asia/Seoul")

# 섹션 1 에 나오면 안 되는 평가·권유 말 (서술 문장에도)
_BANNED = ("집중", "위험", "점검", "검토", "고려", "주의", "권장", "권고", "추천", "기회", "유망", "과도",
           "쏠림", "편중", "바람직", "매수하", "매도하", "줄이", "늘리")


def _clear_brief_memory() -> None:
    with md._cache_lock:
        for k in [k for k in md._cache if str(k).startswith("shared:brief_")]:
            md._cache.pop(k, None)


@pytest.fixture(autouse=True)
def _fresh():
    _clear_brief_memory()
    yield
    _clear_brief_memory()


# ── 섹션 1: 지표만 ──────────────────────────────────────────────────────────────

def _us_rows():
    # NVDA 가 평가액의 90% — 예전 모델은 '집중도가 높다 · 점검해 볼 만하다' 를 썼다.
    return {
        "NVDA": {"close": 110.0, "prev": 115.79, "chg_pct": -5.0, "qty": 90, "pos_val": 9900.0,
                 "day_pnl": -521.1, "sector": "Technology", "as_of": "2026-11-25"},
        "KO": {"close": 70.0, "prev": 69.3, "chg_pct": 1.01, "qty": 10, "pos_val": 700.0,
               "day_pnl": 7.0, "sector": "Consumer Defensive", "as_of": "2026-11-25"},
        "XOM": {"close": 120.0, "prev": 116.4, "chg_pct": 3.09, "qty": 3, "pos_val": 360.0,
                "day_pnl": 10.8, "sector": None, "as_of": "2026-11-25"},
    }


def _us_price_data():
    return {**_us_rows(), "__missing": {}, "__date": "2026년 11월 25일 (수)", "__session": "2026-11-25",
            "__pnl": {"val": -503.3, "pct": -4.38}, "__SPY": {"close": 600.0, "prev": 598.0, "chg_pct": 0.33},
            "__VIX": {"close": 18.2, "chg_pct": 5.1}, "__TNX": {"close": 4.41, "chg_pct": -0.5}}


def test_snapshot_is_indicators_only_without_evaluation():
    stats = {"NVDA": {"vol_ratio": 3.4}, "KO": {"vol_ratio": 0.9}, "XOM": {"vol_ratio": None}}
    facts = {"KO": {"ex_div": 0.51}, "NVDA": {"earn": "2026-11-28"}, "XOM": {}}
    s1 = dr.snapshot_section(_us_price_data(), "US", stats=stats, facts=facts)
    assert s1.startswith("## 1. 포트폴리오 전일 요약 (Portfolio Snapshot)")
    # 사실 — 평가액·손익·지수 대비·기여·섹터 비중·큰 등락·거래량·배당락/실적일
    for want in ("* **보유 종목 평가액:** $10,960.00 (3종목)",
                 "* **전일 손익:** $-503.30 (-4.38%)",
                 "* **기준 지수 대비:** S&P 500(SPY) +0.33% · 포트폴리오 -4.38% · 차이 -4.71%p",
                 "**기여 하위:** NVDA ",
                 "Technology 90.3%",
                 "* **3% 이상 등락:** NVDA -5.00% · XOM +3.09%",
                 "NVDA 3.4배",
                 "KO 배당락일(주당 $0.51)",
                 "NVDA 실적 발표(예정)일 2026-11-28",
                 "섹터 정보 없음"):
        assert want in s1, (want, s1)
    # 평가·권유 없음 — 검사기로도, 낱말로도
    assert dr.check_objective_tone(s1) == []
    assert not [w for w in _BANNED if w in s1], [w for w in _BANNED if w in s1]


def test_snapshot_kr_uses_won_without_decimals_or_b():
    pd_ = {"005930.KS": {"close": 71900.0, "prev": 74500.0, "chg_pct": -3.49, "qty": 10, "pos_val": 719000.0,
                         "day_pnl": -26000.0, "sector": "Technology", "as_of": "2026-11-25"},
           "__missing": {}, "__date": "2026년 11월 25일 (수)", "__session": "2026-11-25",
           "__pnl": {"val": -26000.0, "pct": -3.49}, "__KOSPI": {"close": 2600.0, "chg_pct": -1.1}}
    s1 = dr.snapshot_section(pd_, "KR", names={"005930.KS": "삼성전자"}, stats={}, facts={})
    assert "* **보유 종목 평가액:** ₩719,000 (1종목)" in s1
    assert "* **전일 손익:** ₩-26,000 (-3.49%)" in s1 or "* **전일 손익:** -₩26,000 (-3.49%)" in s1
    assert "삼성전자 -3.49%" in s1 and "$" not in s1 and "B" not in s1.replace("Brief", "")
    assert dr.check_objective_tone(s1) == []


def test_snapshot_says_unknown_instead_of_zero():
    """지표를 못 읽으면 '확인하지 못함' — 0 이나 '없음' 으로 위장하지 않는다 (§2.3)."""
    s1 = dr.snapshot_section(_us_price_data(), "US", stats=None, facts=None)
    assert "* **거래량:** 확인하지 못함" in s1 and "* **배당락·실적 일정:** 확인하지 못함" in s1


def test_daily_brief_has_no_per_user_model_call(monkeypatch):
    """사용자별 모델 호출 0 — 섹션 2 블록이 이미 있고 섹션 3 이 공용이면 모델은 한 번도 불리지 않는다."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    pd_ = _us_price_data()
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(pd_))
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {})
    monkeypatch.setattr(dr, "_ticker_facts", lambda days: {})
    monkeypatch.setattr(dr, "_why_blocks", lambda pd_, tickers, key, log, market: {
        t: f"### {t}\n* **뉴스 요약:** 보도됐다." for t in tickers})
    monkeypatch.setattr(bd, "big_events", lambda market, **kw: {"status": "ok", "md": "* x", "session": "2026-11-26"})

    def forbidden(*a, **kw):
        raise AssertionError("사용자별 모델 호출")

    monkeypatch.setattr(dr, "_call_brief_model", forbidden)
    monkeypatch.setattr(dr, "_perplexity_search", forbidden)
    report, out = dr.generate_daily_report({"NVDA": {"q": 90, "avg": 1}}, lambda m: None, "US", trade_log=[])
    assert "## 1. 포트폴리오 전일 요약" in report and "## 3. 오늘 장 시작 전 빅 이벤트" in report
    assert "모니터링" not in report and "검토해 볼" not in report and "체크포인트" not in report
    assert "__shared_failed" not in out


# ── 표현 검사 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "분할 접근을 검토해 볼 만합니다.",
    "비중을 다시 고려해 볼 수 있습니다.",
    "금리 민감도를 점검해 볼 필요가 있습니다.",
    "점검 포인트는 실적이다.",
    "반도체 비중을 줄이는 것도 방법입니다.",
    "지금은 매수 기회다.",
    "AI 섹터는 유망하다.",
    "이 종목은 위험하다.",
    "변동성에 주의가 필요하다.",
    "포트폴리오 집중도가 높다.",
    "주가는 더 오를 것으로 보인다.",
    "하락은 수출 규제 때문이다.",
    "지금 매수하세요.",                          # 직접 권유(_DIRECT_ADVICE)도 함께 본다
])
def test_objective_checker_flags_evaluation_and_advice(text):
    assert dr.check_objective_tone(text), text


@pytest.mark.parametrize("text", [
    "금융감독원이 증권사 점검에 착수했다고 연합뉴스가 보도했다.",
    "골드만삭스는 비중확대 의견을 유지했다(로이터).",
    "애널리스트들은 매출이 늘 것으로 전망했다.",
    '"지금이 매수 기회" 라는 제목의 기사가 나왔다.',          # 따옴표 안 원문은 보지 않는다
    "11월 CPI 가 08:30 ET 에 발표된다.",
])
def test_objective_checker_leaves_narration_and_quotes(text):
    assert dr.check_objective_tone(text) == [], text


def test_review_checker_used_by_other_modules_is_unchanged():
    """`check_review_tone` 은 ai_analysis.check_opinion_tone(시나리오)도 쓴다 — 평가 표현은 넣지 않았다."""
    assert dr.check_review_tone("비중 확대 관점에서 검토해 볼 만합니다.") == []
    assert dr.check_review_tone("지금 매수하세요.") == ["매수하세요"]
    from backend.services import ai_analysis
    assert ai_analysis.check_opinion_tone("섹터 쏠림을 살펴볼 여지가 있습니다.") == []


def test_enforce_regenerates_once_then_keeps_clean_text(caplog):
    calls = []

    def again(hits):
        calls.append(hits)
        return "11월 CPI 가 발표됐다."

    with caplog.at_level(logging.WARNING, logger=dr.logger.name):
        out = dr.enforce_objective_tone("CPI 가 발표됐다. 매수 기회다.", "시험", regenerate=again)
    assert out == "11월 CPI 가 발표됐다." and len(calls) == 1 and "매수 기회" in calls[0]
    assert any("다시 만든다" in r.getMessage() for r in caplog.records)


def test_enforce_drops_sentences_when_still_violating(caplog):
    with caplog.at_level(logging.WARNING, logger=dr.logger.name):
        out = dr.enforce_objective_tone(
            "* **CPI:** CPI 가 발표된다. 매수 기회다.\n* **실적:** 유망한 종목이다.\n* **연준:** 의장 연설이 있다.",
            "시험", regenerate=lambda hits: "* **CPI:** 여전히 매수 기회다. CPI 가 발표된다.\n* **연준:** 연설이 있다.")
    assert out == "* **CPI:** CPI 가 발표된다.\n* **연준:** 연설이 있다."
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "문장 1개를 뺐다" in msgs


def test_enforce_without_regenerate_or_with_failed_regenerate_still_strips(caplog):
    def boom(hits):
        raise RuntimeError("model down")

    with caplog.at_level(logging.WARNING, logger=dr.logger.name):
        out = dr.enforce_objective_tone("발표가 있다. 점검해 볼 필요가 있다.", "시험", regenerate=boom)
    assert out == "발표가 있다."
    assert any("다시 만들기 실패" in r.getMessage() for r in caplog.records)


# ── 공용 섹션 3: 빅 이벤트 ─────────────────────────────────────────────────────

class _Env:
    """Perplexity·모델 대역 — 부른 질의·프롬프트를 남긴다."""

    def __init__(self, monkeypatch, *, web="- 11월 CPI 08:30 ET 발표 예정 (Reuters) [1]",
                 answers=None, slow: float = 0.0):
        from backend.services import perplexity
        self.queries: list[str] = []
        self.prompts: list[str] = []
        self.answers = list(answers or ["* **[경제지표] 미국 11월 CPI:** 08:30 ET 에 발표된다 [W1]"])
        self.slow = slow
        self.lock = threading.Lock()

        def search(q, *, market="US", max_tokens=1500, label="", sources=None, **kw):
            with self.lock:
                self.queries.append(q)
            if sources is not None and web:
                sources.append({"n": 1, "url": "https://www.reuters.com/cpi", "title": "CPI preview",
                                "date": "2026-12-07"})
            return web

        def model(api_key, prompt, *, system=None, max_tokens=4000, tools=None):
            if self.slow:
                time.sleep(self.slow)
            with self.lock:
                self.prompts.append(prompt)
                i = min(len(self.prompts), len(self.answers)) - 1
            assert tools is None
            return self.answers[i]

        monkeypatch.setattr(perplexity, "search", search)
        monkeypatch.setattr(dr, "_call_brief_model", model)
        monkeypatch.setattr(bd, "ai_enabled", lambda: True)
        monkeypatch.setattr(dr, "brief_session_date",
                            lambda market, now=None: date(2026, 12, 4) if market == "KR" else date(2026, 11, 25))


def test_events_key_is_market_and_session_only(monkeypatch):
    monkeypatch.setattr(dr, "brief_session_date",
                        lambda market, now=None: date(2026, 12, 4) if market == "KR" else date(2026, 11, 25))
    # 미국: 11-25 다음 정규장은 추수감사절(11-26)을 건너 11-27 · 한국: 금(12-04) 다음은 월(12-07)
    assert bd.events_session_date("US") == date(2026, 11, 27)
    assert bd.events_session_date("KR") == date(2026, 12, 7)
    assert bd.events_key("US", date(2026, 11, 27)) == "brief_events:v1:US:2026-11-27"
    assert bd.events_key("KR", date(2026, 12, 7)) == "brief_events:v1:KR:2026-12-07"
    assert "brief_events" in sc.SHARED_PREFIXES and "brief_hot" in sc.SHARED_PREFIXES
    assert "brief_intra_news" in sc.SHARED_PREFIXES


def test_events_are_made_once_and_identical_for_every_user(monkeypatch):
    env = _Env(monkeypatch)
    a = bd.big_events("US", api_key="k")
    b = bd.big_events("US", api_key="k")
    assert a["status"] == b["status"] == "ok" and a["md"] == b["md"]
    assert len(env.queries) == 1 and len(env.prompts) == 1
    assert "([reuters.com](https://www.reuters.com/cpi))" in a["md"]
    assert bd.events_section(a, "US") == bd.events_section(b, "US")
    sec = bd.events_section(a, "US")
    assert sec.startswith(bd.EVENTS_TITLE) and "모든 이용자에게 같은 공용 정리" in sec
    assert "2026년 11월 27일" in sec


def test_events_are_separate_per_market(monkeypatch):
    env = _Env(monkeypatch)
    us = bd.big_events("US", api_key="k")
    kr = bd.big_events("KR", api_key="k")
    assert us["session"] == "2026-11-27" and kr["session"] == "2026-12-07"
    assert len(env.queries) == 2
    assert "SOUTH KOREAN" in env.queries[1] and "SOUTH KOREAN" not in env.queries[0]
    assert "원화(조/억)" in env.prompts[1] and "원화(조/억)" not in env.prompts[0]
    found_us, _ = sc.peek("brief_events:v1:US:2026-11-27", mem_ttl=bd.EVENTS_TTL)
    found_kr, _ = sc.peek("brief_events:v1:KR:2026-12-07", mem_ttl=bd.EVENTS_TTL)
    assert found_us and found_kr


def test_concurrent_users_trigger_one_generation(monkeypatch):
    env = _Env(monkeypatch, slow=0.3)
    got: list = []
    threads = [threading.Thread(target=lambda: got.append(bd.big_events("US", api_key="k"))) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(got) == 6 and all(g["status"] == "ok" for g in got)
    assert len({g["md"] for g in got}) == 1
    assert len(env.prompts) == 1 and len(env.queries) == 1


def test_no_personal_data_in_shared_events(monkeypatch):
    """브리핑 전체를 돌려도 빅 이벤트의 질의·프롬프트·저장값에 보유·수량·손익이 없다."""
    env = _Env(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    pd_ = _us_price_data()
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(pd_))
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {})
    monkeypatch.setattr(dr, "_ticker_facts", lambda days: {})
    monkeypatch.setattr(dr, "_why_blocks", lambda *a, **kw: {t: "### x" for t in a[1]})
    report, _ = dr.generate_daily_report({"NVDA": {"q": 90, "avg": 77.7}}, lambda m: None, "US", trade_log=[])
    personal = ["NVDA", "KO", "XOM", "9900", "9,900", "503", "4.38", "77.7", "Technology"]
    for text in env.queries + env.prompts:
        assert not [p for p in personal if p in text], [p for p in personal if p in text]
    _found, stored = sc.peek("brief_events:v1:US:2026-11-27", mem_ttl=bd.EVENTS_TTL)
    assert set(stored) == {"md", "market", "session", "created_at"}
    assert not [p for p in personal if p in stored["md"]]
    assert "미국 11월 CPI" in report.split("## 3.", 1)[1]


def test_events_failure_is_short_lived_and_marks_brief_incomplete(monkeypatch, caplog):
    env = _Env(monkeypatch, web="")                         # 근거 수집이 비었다
    with caplog.at_level(logging.WARNING):
        a = bd.big_events("US", api_key="k")
        b = bd.big_events("US", api_key="k")
    assert a["status"] == b["status"] == "failed" and env.prompts == []
    assert len(env.queries) == 1, "실패 표식 동안 다시 부르면 사용자 수만큼 비용이 나간다"
    assert sc.peek("brief_events:v1:US:2026-11-27", mem_ttl=bd.EVENTS_TTL) == (True, None)
    assert any("근거 없이 만들지 않는다" in r.getMessage() for r in caplog.records)
    assert bd.EVENTS_FAILED in bd.events_section(a, "US")
    # 브리핑은 나가되 재사용 대상이 아니다 (routers/reports — complete=false)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    pd_ = _us_price_data()
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(pd_))
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {})
    monkeypatch.setattr(dr, "_ticker_facts", lambda days: {})
    monkeypatch.setattr(dr, "_why_blocks", lambda *a, **kw: {t: "### x" for t in a[1]})
    report, out = dr.generate_daily_report({"NVDA": {"q": 1, "avg": 1}}, lambda m: None, "US", trade_log=[])
    assert out["__shared_failed"] == ["events:failed"] and bd.EVENTS_FAILED in report


def test_events_tone_violation_regenerates_then_drops(monkeypatch, caplog):
    env = _Env(monkeypatch, answers=[
        "* **[경제지표] CPI:** 08:30 ET 발표 [W1]. 매수 기회다.",
        "* **[경제지표] CPI:** 08:30 ET 발표 [W1]. 지금은 비중을 줄이는 것이 바람직하다.\n"
        "* **[실적] 유망주:** 유망한 종목이다 [W1]."])
    with caplog.at_level(logging.WARNING):
        got = bd.big_events("US", api_key="k")
    assert len(env.prompts) == 2 and "직전 답이 표현 규칙을 어겼다" in env.prompts[1]
    assert got["status"] == "ok"
    assert "바람직" not in got["md"] and "유망" not in got["md"] and "매수 기회" not in got["md"]
    assert got["md"].startswith("* **[경제지표] CPI:** 08:30 ET 발표")
    assert any("문장" in r.getMessage() and "뺐다" in r.getMessage() for r in caplog.records)


def test_ai_switch_off_does_not_generate_and_says_so(monkeypatch):
    env = _Env(monkeypatch)
    monkeypatch.setattr(bd, "ai_enabled", lambda: False)
    got = bd.big_events("US", api_key="k")
    assert got["status"] == "disabled" and env.queries == [] and env.prompts == []
    sec = bd.events_section(got, "US")
    assert bd.AI_OFF in sec
    # 이미 만들어 둔 글은 보여 준다 (비용 없음)
    monkeypatch.setattr(bd, "ai_enabled", lambda: True)
    made = bd.big_events("US", api_key="k")
    monkeypatch.setattr(bd, "ai_enabled", lambda: False)
    again = bd.big_events("US", api_key="k")
    assert again["status"] == "ok" and again["md"] == made["md"] and len(env.prompts) == 1


def test_ai_switch_read_failure_is_treated_as_off(monkeypatch, caplog):
    def boom(user):
        raise RuntimeError("db down")

    monkeypatch.setattr("backend.services.auth.ai_enabled_for", boom)
    with caplog.at_level(logging.WARNING):
        assert bd.ai_enabled() is False
    assert any("꺼진 것으로" in r.getMessage() for r in caplog.records)


# ── 장중: 화제 사건 · 종목 뉴스 요약 키 ──────────────────────────────────────────

def test_hot_topics_key_is_market_and_hour_bucket():
    a = bd.hot_key("US", bd.hot_bucket("US", datetime(2026, 12, 7, 10, 5, tzinfo=ET)))
    b = bd.hot_key("US", bd.hot_bucket("US", datetime(2026, 12, 7, 10, 55, tzinfo=ET)))
    c = bd.hot_key("US", bd.hot_bucket("US", datetime(2026, 12, 7, 11, 1, tzinfo=ET)))
    k = bd.hot_key("KR", bd.hot_bucket("KR", datetime(2026, 12, 8, 10, 5, tzinfo=KST)))
    assert a == b == "brief_hot:v1:US:2026-12-07T10:00" and c == "brief_hot:v1:US:2026-12-07T11:00"
    assert k == "brief_hot:v1:KR:2026-12-08T10:00"


def test_hot_topics_shared_and_tone_checked(monkeypatch):
    env = _Env(monkeypatch, answers=["* **연준 의장 발언:** 10:00 ET 에 연설했다 [W1].\n"
                                     "* **둘째:** 발표 [W1].\n* **셋째:** 보도 [W1].\n* **넷째:** 잘린다 [W1]."])
    now = datetime(2026, 12, 7, 10, 32, tzinfo=ET)
    a = bd.hot_topics("US", now=now, api_key="k")
    b = bd.hot_topics("US", now=datetime(2026, 12, 7, 10, 50, tzinfo=ET), api_key="k")
    assert a["status"] == "ok" and a["md"] == b["md"] and len(env.prompts) == 1
    assert a["md"].count("\n* ") == 2, "2~3개 — 넷째 줄은 버린다"
    assert "2-3 most talked-about" in env.queries[0]
    sec = bd.hot_section(a, "US")
    assert sec.startswith(bd.HOT_TITLE) and "체크포인트" not in sec


def test_intraday_news_key_is_ticker_market_and_half_hour():
    assert ir.intra_news_key("AAPL", ir.news_bucket("AAPL", datetime(2026, 12, 7, 10, 32, tzinfo=ET))) \
        == "brief_intra_news:v1:US:2026-12-07T10:30:AAPL"
    # 한국 종목은 자기 시장(KST) 구간 — 미국 화면에서 불러도 같다
    assert ir.intra_news_key("005930.KS", ir.news_bucket("005930.KS", datetime(2026, 12, 7, 20, 10, tzinfo=ET))) \
        == "brief_intra_news:v1:KR:2026-12-08T10:00:005930.KS"
