"""미국 기사 제목 한국어 번역 (services/headline_ko, 2026-12-09).

모델·DB 는 전부 대역이다 — 공용 캐시의 DB 자리(get_common_entries / save_common_many)는 dict 로,
모델 호출은 `_call_model` 로 바꾼다. 실제 Anthropic 호출은 없다.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from backend.services import headline_ko, news_feed, shared_cache

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def fake_db(monkeypatch):
    """공용 캐시의 DB 자리 — {키: 값}. 메모리 사본은 테스트 앞뒤로 지운다."""
    from backend.db import market_cache
    db: dict = {}
    touched: set = set()

    def get_entries(keys):
        touched.update(keys)
        return {k: (db[k], None) for k in keys if k in db}

    def save_many(rows):
        for k, v, _ttl in rows:
            touched.add(k)
            db[k] = v
        return True

    monkeypatch.setattr(market_cache, "get_common_entries", get_entries)
    monkeypatch.setattr(market_cache, "save_common_many", save_many)
    monkeypatch.setattr(shared_cache, "_maybe_purge", lambda: None)
    yield db
    for k in touched:
        shared_cache.forget(k.removesuffix(shared_cache.NEG_SUFFIX))


@pytest.fixture
def model(monkeypatch, fake_db):
    """AI 켜짐 + 키 있음 + 모델 대역. calls 에 묶음마다 제목 목록이 쌓인다."""
    calls: list[list[str]] = []
    state = {"reply": None}

    def fake(api_key, titles):
        calls.append(list(titles))
        if state["reply"] is not None:
            return state["reply"](titles)
        return "\n".join(f"{i}. [번역] {t}" for i, t in enumerate(titles, 1))

    monkeypatch.setattr(headline_ko, "_ai_on", lambda: True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(headline_ko, "_call_model", fake)
    return calls, state


def _uniq(s: str) -> str:
    return f"{s} {time.monotonic_ns()}"


# ── 캐시 ─────────────────────────────────────────────────────────────────────

def test_cache_hit_makes_no_model_call(model, fake_db):
    calls, _ = model
    t = _uniq("Apple beats estimates")
    fake_db[headline_ko.key_of("US", t)] = "애플, 예상치 웃돌아"
    assert headline_ko.translate_now([t], "US") == {t: "애플, 예상치 웃돌아"}
    assert calls == []
    # 메모리에 올라간 뒤에도 그대로 (DB 도 다시 안 본다)
    fake_db.clear()
    assert headline_ko.translate_now([t], "US") == {t: "애플, 예상치 웃돌아"}
    assert calls == []


def test_translated_once_then_cached(model, fake_db):
    calls, _ = model
    a, b = _uniq("Nvidia unveils chip"), _uniq("Fed holds rates")
    first = headline_ko.translate_now([a, b, a], "US")
    assert first == {a: f"[번역] {a}", b: f"[번역] {b}"}
    assert calls == [[a, b]]
    assert fake_db[headline_ko.key_of("US", a)] == f"[번역] {a}"
    headline_ko.translate_now([a, b], "US")
    assert len(calls) == 1          # 같은 제목은 두 번 옮기지 않는다


def test_batches_of_batch_size(model):
    calls, _ = model
    titles = [_uniq(f"Headline number {i}") for i in range(headline_ko.BATCH * 2 + 3)]
    got = headline_ko.translate_now(titles, "US")
    assert len(got) == len(titles)
    assert sorted(len(c) for c in calls) == [3, headline_ko.BATCH, headline_ko.BATCH]


# ── 실패 ─────────────────────────────────────────────────────────────────────

def test_count_mismatch_returns_original_and_marks_failure(model, fake_db, caplog):
    calls, state = model
    state["reply"] = lambda titles: "1. 하나만"
    a, b = _uniq("Tesla recalls cars"), _uniq("Oil prices climb")
    items = [{"headline": a}, {"headline": b}]
    with caplog.at_level("WARNING"):
        n = headline_ko.apply_to_items(items, "US", wait=5.0)
    assert n == 0
    assert [i["headline"] for i in items] == [a, b]
    assert all(i["title_original"] is None for i in items)
    assert "맞지 않는다" in caplog.text
    # 값은 저장하지 않고 짧은 실패 표식만 — 다음 조회는 모델을 다시 부르지 않는다
    assert headline_ko.key_of("US", a) not in fake_db
    assert fake_db.get(headline_ko.key_of("US", a) + shared_cache.NEG_SUFFIX) is True
    headline_ko.apply_to_items([{"headline": a}], "US", wait=5.0)
    assert len(calls) == 1


@pytest.mark.parametrize("reply", [
    "1. 하나\n2. 둘\n3. 셋",            # 개수 초과
    "1. 하나\n1. 둘",                   # 번호 겹침
    "번역 결과입니다\n1. 하나\n2. 둘",  # 다른 줄
    "1. 하나\n3. 둘",                   # 번호 빠짐
    "1. 하나\n2. ",                     # 빈 번역
])
def test_parse_numbered_rejects_malformed(reply):
    assert headline_ko.parse_numbered(reply, 2) is None


def test_parse_numbered_accepts_clean_list():
    assert headline_ko.parse_numbered("\n1. 가\n\n2) \"나\"\n", 2) == ["가", "나"]


def test_model_exception_returns_original(model, fake_db, caplog):
    calls, state = model

    def boom(titles):
        raise RuntimeError("overloaded")
    state["reply"] = boom
    t = _uniq("Amazon expands")
    with caplog.at_level("WARNING"):
        assert headline_ko.translate_now([t], "US") == {}
    assert "모델 호출 실패" in caplog.text
    assert headline_ko.key_of("US", t) not in fake_db


def test_refusal_is_not_cached_and_bisected(model, fake_db, caplog):
    calls, state = model
    bad, ok = _uniq("Refused headline"), _uniq("Fine headline")

    def reply(titles):
        if bad in titles:
            raise headline_ko._Refused("general_harms")
        return "\n".join(f"{i}. [번역] {t}" for i, t in enumerate(titles, 1))
    state["reply"] = reply
    with caplog.at_level("WARNING"):
        got = headline_ko.translate_now([bad, ok], "US")
    assert got == {ok: f"[번역] {ok}"}
    assert calls == [[bad, ok], [bad], [ok]]
    assert "거부" in caplog.text
    k = headline_ko.key_of("US", bad)
    assert k not in fake_db and k + shared_cache.NEG_SUFFIX not in fake_db   # 거부는 공용 캐시에 남기지 않는다
    # 이 프로세스에서는 쿨다운 동안 다시 묻지 않는다
    headline_ko.translate_now([bad], "US")
    assert len(calls) == 3


def test_ai_off_returns_original_without_model_call(monkeypatch, fake_db):
    calls = []
    monkeypatch.setattr(headline_ko, "_ai_on", lambda: False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(headline_ko, "_call_model", lambda k, t: calls.append(t) or "1. x")
    t = _uniq("Microsoft earnings")
    items = [{"headline": t}]
    assert headline_ko.apply_to_items(items, "US", wait=5.0) == 0
    assert items == [{"headline": t, "title_original": None}]
    assert headline_ko.translate_now([t], "US") == {}
    assert calls == []


def test_no_api_key_returns_original(monkeypatch, fake_db, caplog):
    calls = []
    monkeypatch.setattr(headline_ko, "_ai_on", lambda: True)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(headline_ko, "_call_model", lambda k, t: calls.append(t) or "1. x")
    with caplog.at_level("WARNING"):
        assert headline_ko.translate_now([_uniq("Meta news")], "US") == {}
    assert calls == [] and "ANTHROPIC_API_KEY" in caplog.text


# ── 시장 분리 ────────────────────────────────────────────────────────────────

def test_kr_is_not_translated(model):
    calls, _ = model
    items = [{"headline": _uniq("Samsung Electronics shares")}, {"headline": "삼성전자 주가 상승"}]
    before = [dict(i) for i in items]
    assert headline_ko.apply_to_items(items, "KR", wait=5.0) == 0
    assert items == before                       # 한국 응답에는 title_original 도 붙이지 않는다
    assert headline_ko.translate_now([items[0]["headline"]], "KR") == {}
    assert calls == []


def test_korean_titles_in_us_response_are_left_alone(model):
    calls, _ = model
    items = [{"headline": "삼성전자, 신제품 공개"}]
    assert headline_ko.apply_to_items(items, "US", wait=5.0) == 0
    assert items[0]["headline"] == "삼성전자, 신제품 공개" and items[0]["title_original"] is None
    assert calls == []


def test_key_has_market_and_no_personal_data():
    k = headline_ko.key_of("US", "Apple beats")
    assert re.fullmatch(r"news_title_ko:v1:US:[0-9a-f]{32}", k)
    assert headline_ko.key_of("US", " Apple beats ") == k
    assert "news_title_ko" in shared_cache.SHARED_PREFIXES


# ── 요청 경로 ────────────────────────────────────────────────────────────────

def test_request_path_returns_original_now_and_fills_in_background(model, fake_db):
    calls, _ = model
    t = _uniq("Broadcom guidance")
    items = [{"headline": t}]
    assert headline_ko.apply_to_items(items, "US", wait=0) == 0
    assert items[0]["headline"] == t and items[0]["title_original"] is None
    deadline = time.monotonic() + 5
    while headline_ko.key_of("US", t) not in fake_db and time.monotonic() < deadline:
        time.sleep(0.02)
    items = [{"headline": t}]
    assert headline_ko.apply_to_items(items, "US", wait=0) == 1
    assert items[0] == {"headline": f"[번역] {t}", "title_original": t}
    assert len(calls) == 1


def test_pending_counts_titles_in_flight_then_clears(model, fake_db, monkeypatch):
    """화면이 다시 받을지 정하는 `translation_pending` — 옮기는 중인 제목만 센다 (운영 2026-12-09:
    첫 조회는 1.5초만 기다려 원문이 왔고, 번역은 3~12초 뒤 끝났다)."""
    import threading
    gate = threading.Event()
    calls, state = model
    state["reply"] = lambda titles: (gate.wait(5), "\n".join(f"{i}. [번역] {t}" for i, t in enumerate(titles, 1)))[1]
    a, b = _uniq("Nvidia supplier"), _uniq("Tesla deliveries")
    monkeypatch.setattr(news_feed, "_macro_sources", lambda m: [("src", 5)])
    monkeypatch.setattr(news_feed, "_many", lambda f, l, w: {news_feed.macro_key("US", "src", 5): _macro_items([a, b])})
    import functools
    monkeypatch.setattr(headline_ko, "apply_to_items", functools.partial(headline_ko.apply_to_items, wait=0.05))
    out = news_feed.get_market_news("US")
    assert out["translated"] == 0 and out["translation_pending"] == 2
    gate.set()
    deadline = time.monotonic() + 5
    while headline_ko.pending([a, b], "US") and time.monotonic() < deadline:
        time.sleep(0.02)
    out = news_feed.get_market_news("US")
    assert out["translated"] == 2 and out["translation_pending"] == 0
    assert headline_ko.pending([a, b], "KR") == 0


def _macro_items(titles):
    return [{"ticker": "MACRO", "topic": None, "headline": h, "url": f"https://ex.com/{i}",
             "source": "Reuters", "datetime": int(time.time()) - 60} for i, h in enumerate(titles)]


def test_market_news_response_fields(model, monkeypatch):
    a, b = _uniq("Stocks rally on jobs data"), _uniq("Treasury yields slip")
    monkeypatch.setattr(news_feed, "_macro_sources", lambda m: [("src", 5)])
    monkeypatch.setattr(news_feed, "_many", lambda f, l, w: {news_feed.macro_key("US", "src", 5): _macro_items([a, b])})
    out = news_feed.get_market_news("US")
    assert out["translated"] == 2
    heads = {i["title_original"]: i["headline"] for i in out["items"]}
    assert heads == {a: f"[번역] {a}", b: f"[번역] {b}"}


def test_market_news_kr_untouched(model, monkeypatch):
    calls, _ = model
    a = _uniq("KOSPI closes higher")
    monkeypatch.setattr(news_feed, "_macro_sources", lambda m: [("src", 5)])
    monkeypatch.setattr(news_feed, "_many", lambda f, l, w: {news_feed.macro_key("KR", "src", 5): _macro_items([a])})
    out = news_feed.get_market_news("KR")
    assert out["translated"] == 0
    assert out["items"][0]["headline"] == a and "title_original" not in out["items"][0]
    assert calls == []


def test_stock_news_response_fields_and_cache_value_untouched(model, monkeypatch):
    a = _uniq("Apple supplier news")
    cached = [{"headline": a, "url": "https://ex.com/a", "source": "CNBC", "datetime": int(time.time()) - 60}]
    monkeypatch.setattr(news_feed, "_many", lambda f, l, w: {news_feed.stock_key("US", "AAPL", 8): cached})
    out = news_feed.get_stock_news(["AAPL"], "US", 8)
    row = out["items"][0]
    assert row["headline"] == f"[번역] {a}" and row["title_original"] == a and out["translated"] == 1
    assert cached[0]["headline"] == a and "title_original" not in cached[0]   # 공용 캐시 값은 원문 그대로


def test_translation_failure_never_empties_news(monkeypatch):
    a = _uniq("Netflix subscribers")
    monkeypatch.setattr(news_feed, "_macro_sources", lambda m: [("src", 5)])
    monkeypatch.setattr(news_feed, "_many", lambda f, l, w: {news_feed.macro_key("US", "src", 5): _macro_items([a])})

    def broken(*a_, **k_):
        raise RuntimeError("boom")
    monkeypatch.setattr(headline_ko, "apply_to_items", broken)
    out = news_feed.get_market_news("US")
    assert out["items"][0]["headline"] == a and out["items"][0]["title_original"] is None
    assert out["translated"] == 0


# ── 모델 요청 모양 (Haiku 5.5) ───────────────────────────────────────────────

def test_model_request_shape(monkeypatch):
    import anthropic
    seen = {}

    class _Resp:
        stop_reason = "end_turn"
        stop_details = None
        usage = None
        content = [type("B", (), {"type": "text", "text": "1. 가\n2. 나"})()]

    class _Msgs:
        def create(self, **kw):
            seen.update(kw)
            return _Resp()

    class _Client:
        def __init__(self, **kw):
            self.messages = _Msgs()

    monkeypatch.setattr(anthropic, "Anthropic", _Client)
    assert headline_ko._call_model("k", ["A", "B"]) == "1. 가\n2. 나"
    assert seen["model"] == "claude-haiku-5-5"
    assert seen["thinking"] == {"type": "disabled"}
    for banned in ("temperature", "top_p", "top_k"):
        assert banned not in seen
    assert seen["messages"][-1]["role"] == "user"          # prefill 없음
    assert "1. A\n2. B" in seen["messages"][-1]["content"]

    _Resp.stop_reason = "refusal"
    _Resp.stop_details = type("D", (), {"category": "cyber"})()
    with pytest.raises(headline_ko._Refused):
        headline_ko._call_model("k", ["A"])


def test_prompt_rules():
    s = headline_ko._SYSTEM
    assert "제목만 번역" in s and "고유명사" in s and "의견" in s and "번호. 번역" in s


# ── 브리핑 '관련 기사' ───────────────────────────────────────────────────────

def test_brief_news_list_uses_translation_and_label():
    from backend.services import daily_report as dr
    from backend.services.disclaimer import AI_LABEL_TITLE
    items = [{"title": "Apple beats", "link": "https://ex.com/a", "publisher": "Reuters", "time": "09:00"}]
    md = dr._news_list_md(items, ko={"Apple beats": "애플, 예상치 상회"})
    assert md.splitlines()[0] == f"* **관련 기사** ({AI_LABEL_TITLE}):"
    assert "[애플, 예상치 상회](https://ex.com/a)" in md and "Apple beats" not in md
    plain = dr._news_list_md(items)
    assert plain.splitlines()[0] == "* **관련 기사:**" and "Apple beats" in plain


def test_brief_listed_titles_skip_kr(model):
    calls, _ = model
    from backend.services import daily_report as dr
    us, kr = _uniq("Nvidia news"), _uniq("Samsung news")
    news = {"NVDA": [{"title": us}], "005930.KS": [{"title": kr}]}
    got = dr._listed_titles_ko(news, ["NVDA", "005930.KS"], "US")
    assert got == {us: f"[번역] {us}"}
    assert dr._listed_titles_ko(news, ["NVDA", "005930.KS"], "KR") == {}
    assert calls == [[us]]


def test_title_label_same_in_both_copies():
    from backend.services.disclaimer import AI_LABEL_TITLE
    tsx = (ROOT / "frontend/src/components/Disclaimer.tsx").read_text(encoding="utf-8")
    m = re.search(r"export const AI_LABEL_TITLE = '([^']*)'", tsx)
    assert m and m.group(1) == AI_LABEL_TITLE == "제목 번역: AI"
