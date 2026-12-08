"""
브리핑 객관화 (운영자 결정 2026-12-08 — 투자자문업 위험 제거).

자본시장법 제6조의 투자자문업은 대가 요건이 없고, 대법원 2018도4413 은 '특정인' 을 **개별 사정을 반영한**
조언으로 읽는다. 개인 보유를 넣고 AI 가 평가·검토·제안을 쓰는 것이 핵심 위험이다. 그래서:

  · 섹션 1(포트폴리오 요약)은 코드가 **지표 문장만** 만든다 — 모델 호출 없음, 평가·권유 단어 없음.
    2026-12-09 부터 손익·기준 지수 대비·최고 상승/최대 하락·기여 상위/하위 다섯 가지만 (운영자 요청).
  · 섹션 2(종목별 뉴스 요약)는 등락의 배경을 **보도에 기대어** 설명한다 (2026-12-09) — 검사는 원인 단정을
    보지 않고(`news_cause=True`) 평가·권유·전망은 그대로 본다.
  · 섹션 3(전날: 오늘 장 시작 전 빅 이벤트 · 장중: 지금 화제인 사건)은 **시장 공용** — 키는 시장 + 세션(또는
    시간 구간)뿐, 개인 데이터는 프롬프트·질의·키·저장값 어디에도 없다. lease 로 한 번만 만든다. 2~3개만.
  · 모델이 쓴 글은 표현 검사(`check_objective_tone`)를 지나고, 어기면 한 번 다시 → 그래도면 그 문장을 빼고 경고.
  · 관리자 스위치 `ai_enabled` 가 꺼지면 공용 섹션을 새로 만들지 않고 그렇다고 적는다.
  · 섹션 구성을 설명하던 안내 문단은 없다. 끝의 법정 고지·AI 생성물 표기는 그대로다.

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


# 섹션 1 에서 뺀 줄 (운영자 요청 2026-12-09) — 어느 하나라도 되살아나면 실패한다
_REMOVED_S1 = ("평가액", "섹터", "3% 이상", "거래량", "배당락", "실적", "데이터 없음:", "시장 지표", "VIX",
               "TNX", "KOSDAQ", "원/달러", "매매:", "상승·하락 종목 수", "합산 불가", "시간가중", "체결가")


def _s1_items(s1: str) -> list[str]:
    """섹션 1 의 목록 줄 머리('* **전일 손익:**' → '전일 손익')."""
    import re
    return [re.match(r"\* \*\*([^*]+):\*\*", ln).group(1) for ln in s1.splitlines() if ln.startswith("* **")]


def test_snapshot_shows_only_the_allowed_figures_us():
    s1 = dr.snapshot_section(_us_price_data(), "US")
    assert s1 == ("## 1. 포트폴리오 전일 요약 (Portfolio Snapshot)\n"
                  "> 2026년 11월 25일 (수) 마감 기준\n"
                  "* **전일 손익:** -$503.30 (-4.38%)\n"
                  "* **기준 지수 대비:** -4.71%p (포트폴리오 -4.38% · S&P 500(SPY) +0.33%)\n"
                  "* **최고 상승:** XOM +3.09% · **최대 하락:** NVDA -5.00%\n"
                  "* **기여 상위:** XOM +0.09%p · KO +0.06%p · **기여 하위:** NVDA -4.55%p\n"
                  "\n---\n"), s1
    assert _s1_items(s1) == ["전일 손익", "기준 지수 대비", "최고 상승", "기여 상위"]
    assert not [w for w in _REMOVED_S1 if w in s1], [w for w in _REMOVED_S1 if w in s1]
    # 평가·권유 없음 — 검사기로도, 낱말로도
    assert dr.check_objective_tone(s1) == []
    assert not [w for w in _BANNED if w in s1], [w for w in _BANNED if w in s1]


def test_snapshot_shows_only_the_allowed_figures_kr_in_won():
    """원화는 소수점 없이 ₩, 큰 금액에도 B 없음, $ 없음 (§2.4). 기여는 상위·하위 각 2개까지."""
    rows = {"005930.KS": (71900.0, 74500.0, -3.49, 10, -26000.0), "000660.KS": (512000.0, 500000.0, 2.4, 3, 36000.0),
            "373220.KS": (400000.0, 401000.0, -0.25, 2, -2000.0), "035420.KS": (200000.0, 201000.0, -0.5, 1, -1000.0)}
    pd_ = {t: {"close": c, "prev": p, "chg_pct": g, "qty": q, "pos_val": c * q, "day_pnl": pnl, "sector": "Tech",
               "as_of": "2026-11-25"} for t, (c, p, g, q, pnl) in rows.items()}
    pd_.update({"__missing": {}, "__date": "2026년 11월 25일 (수)", "__session": "2026-11-25",
                "__pnl": {"val": 7000.0, "pct": 0.22}, "__KOSPI": {"close": 2600.0, "chg_pct": -1.1},
                "__KOSDAQ": {"close": 780.0, "chg_pct": 0.4}, "__USDKRW": {"close": 1380.0, "chg_pct": 0.2}})
    names = {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스", "373220.KS": "LG에너지솔루션", "035420.KS": "NAVER"}
    s1 = dr.snapshot_section(pd_, "KR", names=names)
    assert "* **전일 손익:** +₩7,000 (+0.22%)" in s1           # 부호는 기호 앞 (화면 formatMoney 와 같다)
    assert "* **기준 지수 대비:** +1.32%p (포트폴리오 +0.22% · KOSPI -1.10%)" in s1
    assert "* **최고 상승:** SK하이닉스 +2.40% · **최대 하락:** 삼성전자 -3.49%" in s1
    contrib = [ln for ln in s1.splitlines() if ln.startswith("* **기여 상위:**")][0]
    assert contrib.startswith("* **기여 상위:** SK하이닉스 +") and "**기여 하위:** 삼성전자 -" in contrib
    assert contrib.count("%p") == 3, "하위는 2개까지 (NAVER·LG에너지솔루션 중 작은 쪽은 빠진다)"
    assert _s1_items(s1) == ["전일 손익", "기준 지수 대비", "최고 상승", "기여 상위"]
    assert "$" not in s1 and "B" not in s1.replace("Brief", "")
    assert not __import__("re").search(r"₩[\d,]+\.\d", s1), "원화에 소수점"
    assert not [w for w in _REMOVED_S1 if w in s1], [w for w in _REMOVED_S1 if w in s1]
    assert "005930.KS" not in s1
    assert dr.check_objective_tone(s1) == []


def test_snapshot_says_unknown_instead_of_zero():
    """모르는 값은 '확인하지 못함' / '—' — 0 으로 위장하지 않는다 (§2.3). 시세 없는 종목은 짧게 한 번만."""
    pd_ = _us_price_data()
    pd_["__missing"] = {"AMD": "2026-11-25 종가 없음 (마지막 2026-11-24)"}
    pd_.pop("__SPY")
    s1 = dr.snapshot_section(pd_, "US")
    assert "* **전일 손익:** 확인하지 못함 (시세 없음: AMD)" in s1
    assert "* **기준 지수 대비:** — (S&P 500(SPY) 시세 확인하지 못함)" in s1
    assert "* **기여:** 확인하지 못함 (시세 없음: AMD)" in s1
    assert "+0.00" not in s1 and "$0.00" not in s1 and "2026-11-24" not in s1     # 사유 목록은 싣지 않는다
    # 수익률만 모르면 금액은 적고 수익률은 '—'
    pd2 = _us_price_data()
    pd2.pop("__pnl")
    s2 = dr.snapshot_section(pd2, "US")
    assert "* **전일 손익:** -$503.30 (수익률 —)" in s2
    assert "* **기준 지수 대비:** — (S&P 500(SPY) +0.33%)" in s2
    # 오른 종목이 없으면 '없음' (0% 종목을 '최고 상승' 으로 올리지 않는다)
    pd3 = {"A": {"chg_pct": -1.0, "prev": 10.0, "qty": 1, "day_pnl": -0.1}, "__missing": {}}
    assert "* **최고 상승:** 없음 · **최대 하락:** A -1.00%" in dr.snapshot_section(pd3, "US")


def test_daily_brief_has_no_per_user_model_call(monkeypatch):
    """사용자별 모델 호출 0 — 섹션 2 블록이 이미 있고 섹션 3 이 공용이면 모델은 한 번도 불리지 않는다."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    pd_ = _us_price_data()
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(pd_))
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {})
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
    # 브리핑 전용 평가 패턴(`_EVALUATIVE`)은 그 검사에 섞이지 않았다 — 다른 모듈의 동작은 그 모듈 몫이라 고정하지 않는다
    assert not set(dr._EVALUATIVE) & set(dr._DIRECT_ADVICE)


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

        def model(api_key, prompt, *, system=None, max_tokens=4000, tools=None, cut="block"):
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
        _pin_clock(monkeypatch)


def _pin_clock(monkeypatch):
    """기준 세션(미국 11-25 수 · 한국 12-04 금) 마감 뒤 저녁으로 시계를 고정한다 — 빅 이벤트 키의 하한이 오늘이다."""
    monkeypatch.setattr(dr, "brief_session_date",
                        lambda market, now=None: date(2026, 12, 4) if market == "KR" else date(2026, 11, 25))
    monkeypatch.setattr(bd, "_local_now", lambda market, now=None: (
        datetime(2026, 12, 4, 20, 0, tzinfo=KST) if market == "KR" else datetime(2026, 11, 25, 20, 0, tzinfo=ET)))


def test_events_key_is_market_and_session_only(monkeypatch):
    _pin_clock(monkeypatch)
    # 미국: 11-25 다음 정규장은 추수감사절(11-26)을 건너 11-27 · 한국: 금(12-04) 다음은 월(12-07)
    assert bd.events_session_date("US") == date(2026, 11, 27)
    assert bd.events_session_date("KR") == date(2026, 12, 7)
    assert bd.events_key("US", date(2026, 11, 27)) == "brief_events:v2:US:2026-11-27"
    assert bd.events_key("KR", date(2026, 12, 7)) == "brief_events:v2:KR:2026-12-07"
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
    assert sec.startswith(bd.EVENTS_TITLE) and "공용 정리" not in sec      # 안내 문구 없음 (2026-12-09)
    assert "2026년 11월 27일" in sec


def test_events_are_separate_per_market(monkeypatch):
    env = _Env(monkeypatch)
    us = bd.big_events("US", api_key="k")
    kr = bd.big_events("KR", api_key="k")
    assert us["session"] == "2026-11-27" and kr["session"] == "2026-12-07"
    assert len(env.queries) == 2
    assert "SOUTH KOREAN" in env.queries[1] and "SOUTH KOREAN" not in env.queries[0]
    assert "원화(조/억)" in env.prompts[1] and "원화(조/억)" not in env.prompts[0]
    found_us, _ = sc.peek("brief_events:v2:US:2026-11-27", mem_ttl=bd.EVENTS_TTL)
    found_kr, _ = sc.peek("brief_events:v2:KR:2026-12-07", mem_ttl=bd.EVENTS_TTL)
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
    monkeypatch.setattr(dr, "_why_blocks", lambda *a, **kw: {t: "### x" for t in a[1]})
    report, _ = dr.generate_daily_report({"NVDA": {"q": 90, "avg": 77.7}}, lambda m: None, "US", trade_log=[])
    personal = ["NVDA", "KO", "XOM", "9900", "9,900", "503", "4.38", "77.7", "Technology"]
    for text in env.queries + env.prompts:
        assert not [p for p in personal if p in text], [p for p in personal if p in text]
    _found, stored = sc.peek("brief_events:v2:US:2026-11-27", mem_ttl=bd.EVENTS_TTL)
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
    assert sc.peek("brief_events:v2:US:2026-11-27", mem_ttl=bd.EVENTS_TTL) == (True, None)
    assert any("근거 없이 만들지 않는다" in r.getMessage() for r in caplog.records)
    assert bd.EVENTS_FAILED in bd.events_section(a, "US")
    # 브리핑은 나가되 재사용 대상이 아니다 (routers/reports — complete=false)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    pd_ = _us_price_data()
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(pd_))
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {})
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
    assert a == b == "brief_hot:v2:US:2026-12-07T10:00" and c == "brief_hot:v2:US:2026-12-07T11:00"
    assert k == "brief_hot:v2:KR:2026-12-08T10:00"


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
        == "brief_intra_news:v2:US:2026-12-07T10:30:AAPL"
    # 한국 종목은 자기 시장(KST) 구간 — 미국 화면에서 불러도 같다
    assert ir.intra_news_key("005930.KS", ir.news_bucket("005930.KS", datetime(2026, 12, 7, 20, 10, tzinfo=ET))) \
        == "brief_intra_news:v2:KR:2026-12-08T10:00:005930.KS"


# ── 리뷰 반영 (2026-12-08) — 재현 먼저 ───────────────────────────────────────────

def test_violation_in_bold_heading_is_dropped_with_the_line(caplog):
    """`* **[분류] 제목:**` 머리의 위반은 문장만 빼서는 안 남는다 — 줄째 뺀다 (예전: 그대로 저장됐다)."""
    text = ("* **[증권가] 반도체 매수 기회 부각:** 골드만삭스가 보고서를 냈다 [W1].\n"
            "* **유망 업종 정리:** 증권사 리포트가 나왔다 [W1].\n"
            "* **[경제지표] CPI:** 08:30 ET 발표 [W1].")
    with caplog.at_level(logging.WARNING, logger=dr.logger.name):
        out = dr.enforce_objective_tone(text, "시험", regenerate=lambda hits: text)
    assert out == "* **[경제지표] CPI:** 08:30 ET 발표 [W1]."
    assert dr.check_objective_tone(out) == []
    assert any("문장 2개를 뺐다" in r.getMessage() for r in caplog.records)


def test_strip_output_never_keeps_a_violation():
    """불변식 — 문장 경계를 넘는 표현이어도 남기지 않는다."""
    for text in ("* **CPI:** 발표가 있다. 유망한 종목이다.",
                 "* **매수 기회:** 발표가 있다.",
                 "실적을 냈다. 업황이 유망하다. 배당을 정했다."):
        out, removed = dr.strip_tone_sentences(text)
        assert dr.check_objective_tone(out) == [] and removed, (text, out)


def test_events_heading_violation_is_not_stored(monkeypatch, caplog):
    bad = "* **[증권가] 반도체 매수 기회:** 골드만삭스가 보고서를 냈다 [W1].\n* **[경제지표] CPI:** 08:30 ET 발표 [W1]."
    env = _Env(monkeypatch, answers=[bad, bad])
    got = bd.big_events("US", api_key="k")
    assert len(env.prompts) == 2 and got["status"] == "ok"
    assert "매수 기회" not in got["md"] and "CPI" in got["md"]
    _found, stored = sc.peek("brief_events:v2:US:2026-11-27", mem_ttl=bd.EVENTS_TTL)
    assert "매수 기회" not in stored["md"]


def test_dropping_a_sentence_keeps_markers_on_their_own_sentence():
    """'문장. [N1]' 꼴에서 문장을 빼도 근거 표식이 다른 문장으로 옮겨 붙지 않는다."""
    out, removed = dr.strip_tone_sentences("실적을 발표했다. [N1] 업황이 유망하다. [N2] 배당을 결정했다. [N3]")
    assert out == "실적을 발표했다. [N1] 배당을 결정했다. [N3]"
    assert removed == ["업황이 유망하다. [N2]"]
    out, _ = dr.strip_tone_sentences("A사는 신제품을 발표했다.[W2] 매수 기회다. [W3] B사는 배당을 냈다 [W4].")
    assert out == "A사는 신제품을 발표했다.[W2] B사는 배당을 냈다 [W4]."


@pytest.mark.parametrize("text", [
    "기대감에 힘입어 주가가 올랐다.",
    "금리 인하 영향으로 주가가 하락했다.",
    "실적 발표 여파로 하락했다.",
    "호재로 작용할 전망이다.",
    "상승세가 이어질 전망이다.",
    "주가가 오를 것으로 예상한다.",
    "추가 상승 가능성이 높다.",
    "수혜가 기대된다.",
    "변동성 확대가 우려된다.",
    "이번 발표는 악재다.",
    "저평가 상태다.",
    "투자 매력이 높다.",
    "긍정적인 신호다.",
    "분할 매수 전략이 유효하다.",
    "유망 업종을 정리했다.",
    "* **[증권가] 반도체 업종 유망 리포트:** 삼성증권이 리포트를 냈다 [W1]",
    "\u201c이 종목은 유망하다\u201d고 판단된다.",      # 제 평가를 따옴표로 감싸도 걸린다
])
def test_objective_checker_flags_causes_forecasts_and_evaluations(text):
    assert dr.check_objective_tone(text), text


@pytest.mark.parametrize("text", [
    "금융감독원은 증권사 내부통제를 점검할 것이라고 밝혔다.",
    "중소벤처기업부는 유망 스타트업 100곳을 선정했다.",
    "로이터는 금리 인하 영향으로 주가가 하락했다고 보도했다.",
    "골드만삭스는 추가 상승 가능성이 높다고 밝혔다.",
    "이는 골드만삭스의 전망이다.",
    "회사는 실적 부진이 환율 때문이다라고 설명했다 [N1].",
    "골드만삭스는 \u201c반도체는 유망하다\u201d고 밝혔다.",   # 누가 한 말인지 밝힌 인용
])
def test_objective_checker_leaves_reported_facts(text):
    assert dr.check_objective_tone(text) == [], text


def test_signed_money_puts_sign_before_currency_symbol():
    assert dr._signed_money(-1234.56, "USD") == "-$1,234.56"
    assert dr._signed_money(1234.56, "USD") == "+$1,234.56"
    assert dr._signed_money(-26000.0, "KRW") == "-₩26,000"
    assert dr._signed_money(0.0, "KRW") == "₩0"
    assert dr._signed_money(-0.001, "USD") == "$0.00"
    assert dr._signed_money(None, "USD") == "—"


# ── 섹션 2: 보도에 기댄 등락 설명은 허용, 평가·권유·전망은 그대로 막는다 (2026-12-09) ─────────────

_NEWS_CAUSES = [
    "엔비디아가 중국 수출 규제를 받는다는 보도가 나왔고, 이 소식에 주가가 5.0% 내렸다 [N1].",
    "실적 발표 뒤 주가가 3.1% 올랐다 [N2].",
    "수출 규제 보도 영향으로 주가가 하락했다 [N1].",
    "하락은 수출 규제 보도 때문이다 [N1].",
    "신제품 공개 기대감에 힘입어 주가가 올랐다 [N3].",
]


@pytest.mark.parametrize("text", _NEWS_CAUSES)
def test_section2_checker_allows_news_attributed_causes(text):
    assert dr.check_objective_tone(text, news_cause=True) == [], text


def test_sections_1_and_3_still_flag_causal_claims():
    """섹션 1·3 은 예전 규칙 그대로 — 원인 단정도 건다 (기본값 news_cause=False)."""
    assert dr.check_objective_tone("하락은 수출 규제 보도 때문이다 [N1].")
    assert dr.check_objective_tone("신제품 공개 기대감에 힘입어 주가가 올랐다 [N3].")


@pytest.mark.parametrize("text", [
    "이번 보도는 호재다.",                              # 평가
    "엔비디아는 저평가 상태다.",
    "투자 매력이 높다.",
    "AI 섹터는 유망하다.",
    "지금은 매수 기회다.",
    "분할 매수를 검토해 볼 만합니다.",                  # 권유
    "지금 매수하세요.",
    "비중을 줄이는 것이 바람직하다.",
    "추가 상승이 이어질 전망이다.",                     # 전망
    "주가가 더 오를 것으로 예상된다.",
    "반등 가능성이 높다.",
    "규제 강화의 신호로 풀이된다.",                     # 보도에 기대지 않은 제 해석
])
def test_section2_checker_still_flags_evaluation_advice_and_forecast(text):
    assert dr.check_objective_tone(text, news_cause=True), text


def test_section2_strip_keeps_causes_and_drops_evaluation():
    text = ("수출 규제 보도가 나왔고 이 소식에 주가가 5.0% 내렸다 [N1]. 이번 하락은 매수 기회다. "
            "주가가 더 오를 것으로 예상된다. 실적 발표 뒤 반등했다 [N2].")
    out, removed = dr.strip_tone_sentences(text, news_cause=True)
    assert out == "수출 규제 보도가 나왔고 이 소식에 주가가 5.0% 내렸다 [N1]. 실적 발표 뒤 반등했다 [N2]."
    assert len(removed) == 2
    assert dr.check_objective_tone(out, news_cause=True) == []


def test_section2_summarizer_keeps_causes_and_strips_evaluation(monkeypatch, caplog):
    """공용 요약 경로 — 보도에 기댄 원인 문장은 다시 묻지도 빼지도 않고, 평가 문장만 한 번 다시 → 빼기."""
    rows = {"NVDA": {"close": 110.0, "prev": 115.79, "chg_pct": -5.0, "as_of": "2026-11-25"}}
    news = {"NVDA": [{"title": "Nvidia slides on export curbs", "publisher": "Reuters", "time": "11/25 10:02 ET",
                      "link": "https://www.reuters.com/nvda"}]}
    prompts: list[str] = []
    good = "수출 규제 보도가 나왔고, 이 소식에 주가가 5.0% 내렸다 [N1]."

    def model(api_key, prompt, **kw):
        prompts.append(prompt)
        return f"=== 블록: NVDA ===\n{good} 이번 하락은 매수 기회다."

    monkeypatch.setattr(dr, "_call_brief_model", model)
    with caplog.at_level(logging.WARNING, logger=dr.logger.name):
        out = dr._summarize_news("US", date(2026, 11, 25), rows, news, api_key="k", kr_press="", names={},
                                 what="시험")
    assert len(prompts) == 2 and "직전 답이 표현 규칙을 어겼다" in prompts[1]
    assert "매수 기회" not in out["NVDA"] and "이 소식에 주가가 5.0% 내렸다" in out["NVDA"]
    assert "](https://www.reuters.com/nvda)" in out["NVDA"]
    # 원인 문장만이면 다시 묻지 않는다
    prompts.clear()
    monkeypatch.setattr(dr, "_call_brief_model", lambda api_key, prompt, **kw: prompts.append(prompt)
                        or f"=== 블록: NVDA ===\n{good}")
    out = dr._summarize_news("US", date(2026, 11, 25), rows, news, api_key="k", kr_press="", names={},
                             what="시험")
    assert len(prompts) == 1 and "이 소식에 주가가 5.0% 내렸다" in out["NVDA"]


def test_section2_prompt_asks_for_news_attributed_causes():
    rows = {"NVDA": {"close": 110.0, "prev": 115.79, "chg_pct": -5.0, "as_of": "2026-11-25"}}
    p = dr._build_why_prompt(rows, {}, "US", date(2026, 11, 25))
    assert dr.NEWS_CAUSE_TONE_RULE in p and dr.OBJECTIVE_TONE_RULE not in p
    assert "주가가 오르거나 내린 배경을 수집된 뉴스로 설명한다" in p
    assert "이 소식에 주가가 4.2% 올랐다" in p                        # 보도에 기댄 예시
    assert "원인을 지어내지 말고" in p and "등락과 직접 관련된 보도는 수집되지 않았다." in p
    assert "  NVDA — 2026년 11월 25일 (수) 종가 전일 대비 -5.00%" in p
    for banned in ("'유망'", "'저평가'", "'호재'", "'매수'", "'검토해 볼'", "'~할 전망이다'", "'가능성이 높다'"):
        assert banned in dr.NEWS_CAUSE_TONE_RULE, banned
    # 예전 금지 문구 ('원인·결과로 잇지 마라') 는 없다
    assert "원인·결과로 잇지 마라" not in p


def test_section2_shared_keys_are_bumped():
    assert dr.why_block_key("NVDA", date(2026, 11, 25)) == "brief_why:v3:US:2026-11-25:NVDA"
    assert ir.intra_news_key("AAPL", "2026-12-07T10:30") == "brief_intra_news:v2:US:2026-12-07T10:30:AAPL"
    assert ir.intra_news_key("AAPL", "2026-12-07T10:30", -1.2) == \
        "brief_intra_news:v2:US:2026-12-07T10:30:AAPL:down"
    assert dr._BRIEF_REUSE_FORMAT == "v3"


# ── 섹션 3: 2~3개만 ─────────────────────────────────────────────────────────────

_FIVE = ("* **[경제지표] CPI:** 08:30 ET 발표 [W1].\n* **[중앙은행] FOMC:** 의사록 공개 [W1].\n"
         "* **[실적] 오라클:** 장 마감 뒤 발표 [W1].\n* **[정부] 관세:** 발표 [W1].\n* **[사건] 다섯째:** 보도 [W1].")


def test_events_are_capped_at_three_items(monkeypatch):
    env = _Env(monkeypatch, answers=[_FIVE])
    got = bd.big_events("US", api_key="k")
    assert got["status"] == "ok" and got["md"].count("\n") == 2, got["md"]
    assert "오라클" in got["md"] and "관세" not in got["md"] and "다섯째" not in got["md"]
    assert "2~3개만 고른다" in env.prompts[0] and "3개를 넘기지 마라" in env.prompts[0]
    sec = bd.events_section(got, "US")
    assert sum(1 for ln in sec.splitlines() if ln.startswith("* ")) == 3


def test_events_with_fewer_than_two_items_keep_what_is_there(monkeypatch):
    _Env(monkeypatch, answers=["* **[경제지표] CPI:** 08:30 ET 발표 [W1]."])
    got = bd.big_events("US", api_key="k")
    assert got["status"] == "ok" and got["md"].startswith("* **[경제지표] CPI:**") and "\n" not in got["md"]


def test_section_render_caps_even_an_overlong_stored_value():
    d = {"status": "ok", "md": _FIVE, "session": "2026-11-27", "created_at": "2026-11-26T22:00:00+00:00"}
    for sec in (bd.events_section(d, "US"), bd.hot_section(d, "US")):
        assert sum(1 for ln in sec.splitlines() if ln.startswith("* ")) == 3


# ── 안내 문구는 없고 고지·AI 표기는 있다 ──────────────────────────────────────────────

_META = ("모든 이용자에게 같은 공용", "공용 정리", "권유하거나 종목을 평가하지 않습니다", "원인을 단정하지 않습니다",
         "시스템이 계산한 것이고", "분마다 새로")


def test_daily_brief_has_no_meta_notes_but_keeps_disclaimer_and_ai_label(monkeypatch):
    from backend.services.disclaimer import AI_LABEL_BRIEF, DISCLAIMER_MARKER
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    pd_ = _us_price_data()
    monkeypatch.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(pd_))
    monkeypatch.setattr(dr, "_why_blocks", lambda pd_, tickers, key, log, market: {
        t: f"### {t}\n* **뉴스 요약:** 보도됐다." for t in tickers})
    monkeypatch.setattr(bd, "big_events", lambda market, **kw: {
        "status": "ok", "md": "* **[경제지표] CPI:** 발표 [W1].", "session": "2026-11-26",
        "created_at": "2026-11-25T22:00:00+00:00"})
    report, _ = dr.generate_daily_report({"NVDA": {"q": 90, "avg": 1}}, lambda m: None, "US", trade_log=[])
    assert report.startswith("# 📊 ALPHA TERMINAL DAILY BRIEF (2026년 11월 25일 (수) 정산(미국 동부시간))\n\n## 1.")
    assert not [m for m in _META if m in report], [m for m in _META if m in report]
    assert "> 2026년 11월 25일 (수) 마감 기준" in report                     # 기준 시각 한 줄은 남는다
    assert DISCLAIMER_MARKER in report and report.rstrip().endswith(AI_LABEL_BRIEF)


def test_section2_and_3_renderers_have_no_meta_notes():
    s2 = dr._why_section(["NVDA"], {"NVDA": "### x\n* **뉴스 요약:** 보도됐다."}, _us_price_data())
    assert s2.startswith(dr._SECTION2_TITLE + "\n\n### x")
    d = {"status": "ok", "md": "* **CPI:** 발표 [W1].", "session": "2026-11-27",
         "created_at": "2026-11-26T22:00:00+00:00"}
    for sec in (s2, bd.events_section(d, "US"), bd.hot_section(d, "US")):
        assert not [m for m in _META if m in sec], (sec, [m for m in _META if m in sec])
    hot = bd.hot_section(d, "US")
    assert hot.splitlines()[1] == "> 11/26 17:00 ET 정리"
    assert not hasattr(dr, "_SECTION2_NOTE")


def test_contribution_denominator_is_session_start_holdings():
    """세션 중 전량 매도한 종목도 분모(세션 시작 평가액)에 든다 — 기여가 2배로 부풀지 않는다."""
    rows = {"A": {"prev": 100.0, "qty": 10, "q_prev": 10.0, "day_pnl": 50.0},
            "B": {"prev": 100.0, "qty": 0.0, "q_prev": 10.0, "day_pnl": 50.0, "sold_in_session": True}}
    c = dr._contributions(rows, {})
    assert c == {"A": pytest.approx(2.5), "B": pytest.approx(2.5)}
    # q_prev 가 없으면 예전처럼 (지금 수량, 전량 매도 종목은 분모에서 뺀다)
    rows = {"A": {"prev": 100.0, "qty": 10, "day_pnl": 50.0}}
    assert dr._contributions(rows, {}) == {"A": pytest.approx(5.0)}


def _kr_clock(monkeypatch, settled: date):
    monkeypatch.setattr(dr, "brief_session_date", lambda market, now=None: settled)


def test_kr_events_key_moves_past_weekday_holidays(monkeypatch):
    """평일 공휴일 다음 날 아침에도 지난 공휴일 날짜에 머물지 않는다 (예전: 화요일 아침 키가 월요일)."""
    _kr_clock(monkeypatch, date(2026, 12, 4))              # 월(12-07)이 휴장이라 확정 세션은 금요일
    tue_morning = datetime(2026, 12, 8, 8, 0, tzinfo=KST)
    assert bd.events_session_date("KR", tue_morning) == date(2026, 12, 8)
    thu_after_3day_break = datetime(2026, 12, 10, 8, 0, tzinfo=KST)   # 월~수 연휴
    assert bd.events_session_date("KR", thu_after_3day_break) == date(2026, 12, 10)
    # 한계(docstring): 공휴일 당일은 캘린더가 미래 공휴일을 몰라 그날이 키다
    assert bd.events_session_date("KR", datetime(2026, 12, 7, 8, 0, tzinfo=KST)) == date(2026, 12, 7)


def test_kr_events_key_after_close_before_settle_is_next_day(monkeypatch):
    """15:30~16:00 KST(확정 세션이 아직 어제)에는 이미 끝난 오늘이 아니라 다음 거래일."""
    _kr_clock(monkeypatch, date(2026, 12, 7))
    assert bd.events_session_date("KR", datetime(2026, 12, 8, 15, 45, tzinfo=KST)) == date(2026, 12, 9)
    assert bd.events_session_date("KR", datetime(2026, 12, 8, 15, 0, tzinfo=KST)) == date(2026, 12, 8)


def test_us_events_key_floor_is_harmless(monkeypatch):
    monkeypatch.setattr(dr, "brief_session_date", lambda market, now=None: date(2026, 11, 25))
    assert bd.events_session_date("US", datetime(2026, 11, 25, 20, 0, tzinfo=ET)) == date(2026, 11, 27)
    monkeypatch.setattr(dr, "brief_session_date", lambda market, now=None: date(2026, 12, 4))
    assert bd.events_session_date("US", datetime(2026, 12, 7, 8, 0, tzinfo=ET)) == date(2026, 12, 7)


def test_events_query_uses_market_local_date(monkeypatch):
    """질의의 'Today' 는 거래소 시각의 날짜 — 한국 아침 07시에 UTC 날짜(하루 전)가 들어가지 않는다."""
    env = _Env(monkeypatch)
    monkeypatch.setattr(bd, "_local_now", lambda market, now=None: datetime(2026, 12, 7, 7, 0, tzinfo=KST))
    bd.big_events("KR", api_key="k")
    assert "Today is 2026-12-07." in env.queries[0]


def test_events_made_after_open_say_so():
    base = {"status": "ok", "md": "* **[경제지표] CPI:** 발표 [W1].", "session": "2026-12-08"}
    early = bd.events_section({**base, "created_at": "2026-12-07T23:00:00+00:00"}, "KR")   # 08:00 KST
    late = bd.events_section({**base, "created_at": "2026-12-08T01:30:00+00:00"}, "KR")    # 10:30 KST
    assert "정규장 시작 뒤 정리" not in early and "정규장 시작 뒤 정리" in late


def test_created_label_failure_is_logged(caplog):
    with caplog.at_level(logging.WARNING):
        assert bd._created_label("not-a-time", "US") == "정리 시각 미상"
    assert any("정리 시각을 읽지 못했다" in r.getMessage() for r in caplog.records)


def test_truncated_list_output_keeps_complete_lines(monkeypatch):
    """목록 출력이 길이 한도에서 잘리면 마지막 줄만 버린다 (예전: 구분 줄이 없어 글 전체가 버려졌다)."""
    import anthropic

    class _Resp:
        stop_reason = "max_tokens"
        content = [type("B", (), {"text": "* **A:** 하나 [W1].\n* **B:** 둘 [W1].\n* **C:** 잘린 문"})()]

    class _Client:
        def __init__(self, api_key=None):
            self.messages = self

        def create(self, **kw):
            return _Resp()

    monkeypatch.setattr(anthropic, "Anthropic", _Client)
    assert dr._call_brief_model("k", "p", cut="line") == "* **A:** 하나 [W1].\n* **B:** 둘 [W1]."
    assert dr._call_brief_model("k", "p") == ""                      # 블록 출력은 예전 그대로


def test_why_prompt_keeps_each_block_to_its_own_ticker():
    rows = {"AAPL": {"close": 1.0, "chg_pct": 1.0}, "MSFT": {"close": 1.0, "chg_pct": -1.0}}
    p = dr._build_why_prompt(rows, {}, "US", date(2026, 11, 25))
    assert "블록마다 그 종목의 이야기만 쓴다" in p
