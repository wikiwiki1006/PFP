"""
전날 브리핑 섹션 2(종목별 등락과 관련 뉴스)를 모든 사용자가 같이 쓴다 (운영자 요청 2026-12-07 · 객관화 2026-12-08).

"두 사용자가 겹치는 종목이 포함되면 해당 종목에 대한 분석과 뉴스 링크는 최초 사용자 때 만들어진 것을
저장해서 다른 사용자에게도 사용해서 똑같이 보여 주도록". 2026-12-08 부터 블록은 객관 지표 + 뉴스 요약이고,
섹션 1 은 코드가 지표로 만든다 (사용자별 모델 호출 없음).

  · 겹치는 종목의 블록은 두 사용자에게 글자 그대로 같다 (수량이 달라도) — 링크까지.
  · 블록을 만드는 모델 요청에는 아직 없는 종목만 실리고, 다 있으면 블록 요청은 0회다.
  · 블록 프롬프트·저장된 블록에 수량·손익·평가액·매입가가 없다. 종목의 그날 등락률(공개 시세)은 프롬프트에
    있다 — 섹션 2 는 등락의 배경을 보도에 기대어 설명한다 (운영자 결정 2026-12-09).
  · 섹션 2 는 등락을 구한 보유 종목 전부, 뉴스가 하나도 없는 종목은 '관련 뉴스 없음' 한 줄로 묶는다.
  · 키는 (종목 자기 시장, 그 시장 확정 세션, 티커) — 미국 16:00 ET · 한국 16:00 KST 경계에서 바뀐다.
  · 데이터 없는 종목은 블록이 없고 섹션 1 에 '데이터 없음' 으로만.
  · 실패는 저장하지 않는다 (짧은 실패 표식만) — 그 브리핑은 재사용 대상이 아니다.
  · 실DB 한 번: lease·저장·다른 프로세스(메모리 비움)가 DB 에서 읽음.

모델·웹 수집·시세는 전부 대역이다. 실제 Anthropic·Perplexity 를 부르지 않는다.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from backend.services import daily_report as dr
from backend.services import market_calendar as mc
from backend.services import market_data as md
from backend.services import shared_cache as sc

nan = np.nan


def _clear_why_memory() -> None:
    with md._cache_lock:
        for k in [k for k in md._cache if str(k).startswith("shared:" + dr._WHY_PREFIX)]:
            md._cache.pop(k, None)


@pytest.fixture(autouse=True)
def _fresh_blocks():
    _clear_why_memory()
    yield
    _clear_why_memory()


# ── 대역 ─────────────────────────────────────────────────────────────────────

_SESSION = "2026-11-25"
_NEWS = {
    "NVDA": [{"title": "Nvidia slides on export curbs", "publisher": "Reuters",
              "time": "11/25 10:02 ET", "link": "https://www.reuters.com/nvda-curbs"},
             {"title": "Nvidia guides above estimates", "publisher": "Reuters",
              "time": "11/25 16:20 ET", "link": "https://www.reuters.com/nvda-q3", "_after_close": True}],
    "AAPL": [{"title": "Apple holiday demand steady", "publisher": "CNBC",
              "time": "11/25 09:40 ET", "link": "https://www.cnbc.com/apple-holiday"}],
    "MSFT": [{"title": "Microsoft wins cloud deal", "publisher": "Bloomberg",
              "time": "11/25 11:00 ET", "link": "https://www.bloomberg.com/msft-cloud"}],
    "005930.KS": [{"title": "삼성전자, HBM 공급 확대", "publisher": "hankyung.com",
                   "time": "11/25 13:10 KST", "link": "https://www.hankyung.com/samsung-hbm"}],
}
_CHG = {"NVDA": -5.0, "AAPL": 1.4, "MSFT": 0.5, "005930.KS": 3.5}
_CLOSE = {"NVDA": 110.0, "AAPL": 200.0, "MSFT": 400.0, "005930.KS": 71900.0}


def _row(t, qty, avg, as_of=_SESSION):
    c = _CLOSE[t]
    chg = _CHG[t]
    prev = c / (1 + chg / 100)
    return {"close": c, "prev": prev, "chg_pct": chg, "qty": qty, "avg_cost": avg,
            "pos_val": round(c * qty, 2), "day_pnl": round((c - prev) * qty, 2),
            "total_pnl": round((c - avg) * qty, 2), "sector": "Tech", "as_of": as_of}


def _price_data(rows: dict, missing: dict | None = None, session=_SESSION, pnl=None) -> dict:
    out = dict(rows)
    out.update({"__missing": missing or {}, "__date": dr.session_label(date.fromisoformat(session)),
                "__session": session, "__SPY": {"close": 600.0, "prev": 598.0, "chg_pct": 0.33}})
    if pnl is not None:
        out["__pnl"] = pnl
    return out


class _Model:
    """블록 모델 대역 — 프롬프트의 '종목' 목록에서 종목을 읽어 요약을 쓰고, 그 종목의 첫 [N] 기사를 인용한다."""

    def __init__(self, fail: bool = False):
        self.prompts: list[str] = []
        self.fail = fail

    def __call__(self, api_key, prompt, *, system=None, max_tokens=4000, tools=None):
        if tools:                                    # 웹서치 대체 — 여기서는 결과 없음
            return ""
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("model down")
        out = []
        for line in _listed(prompt):
            m = re.match(r"\s*(?:(?P<name>[^\s(]+)\()?(?P<t>[A-Z0-9.^\-]+)\)?\s*$", line)
            label = m.group("name") or m.group("t")
            cite = re.search(r"\[" + re.escape(line.strip()) + r" 관련 뉴스\]\n  - \[(N\d+)\] \"([^\"]+)\"",
                             prompt)
            body = f"{label} 관련 보도가 나왔다 [{cite.group(1)}]." if cite else "수집된 관련 뉴스가 없습니다."
            out.append(f"=== 블록: {m.group('t')} ===\n{body}\n")
        return "\n".join(out)

    def tickers_asked(self, i: int) -> list[str]:
        return sorted(re.match(r"\s*(?:[^\s(]+\()?([A-Z0-9.]+)", ln).group(1) for ln in _listed(self.prompts[i]))


def _listed(prompt: str) -> list[str]:
    sect = prompt.split("=== 종목 ===", 1)[1].split("=== 관련 뉴스 ===", 1)[0]
    # 목록 줄은 `  삼성전자(005930.KS) — 2026년 … 전일 대비 +3.50%` — 등락 꼬리는 떼고 종목 표기만
    return [ln.split(" — ", 1)[0] for ln in sect.strip("\n").splitlines() if ln.strip()]


class _User:
    """한 사용자의 브리핑 — 시세·뉴스·지표·빅 이벤트는 대역. 사용자별 모델 호출은 없어야 한다."""

    def __init__(self, monkeypatch, price_data: dict, news=None):
        self.mp, self.pd, self.news = monkeypatch, price_data, news if news is not None else _NEWS

    def run(self, market="US"):
        mp = self.mp
        mp.setattr(dr, "_fetch_price_data", lambda h, m, now=None, trade_log=None: dict(self.pd))
        mp.setattr(dr, "_collect_news", lambda pd_, market="US": {t: v for t, v in self.news.items() if t in pd_})
        holdings = {t: {"q": r["qty"], "avg": r["avg_cost"]} for t, r in self.pd.items()
                    if not t.startswith("__")}
        report, out = dr.generate_daily_report(holdings, lambda m: None, market, trade_log=[])
        return report, out


@pytest.fixture
def model(monkeypatch):
    m = _Model()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-never-sent")
    monkeypatch.setattr(dr, "_call_brief_model", m)
    monkeypatch.setattr(dr, "_collect_us_news", lambda t, s=None, **kw: "")
    monkeypatch.setattr(dr, "_collect_korean_news", lambda t, n, s=None, **kw: "")
    monkeypatch.setattr(dr, "_perplexity_search", lambda q, market="US": "")
    monkeypatch.setattr("backend.services.markets.name_map_for",
                        lambda tickers, m=None: {"005930.KS": "삼성전자"})
    monkeypatch.setattr(dr, "_ticker_stats", lambda days: {t: {"vol_ratio": 1.5, "lo52": 50.0, "hi52": 150.0,
                                                               "pos52": 60} for t in days})
    from backend.services import brief_digest
    monkeypatch.setattr(brief_digest, "big_events", lambda market, **kw: {
        "status": "ok", "md": "* **[경제지표] 공용 일정:** 발표 예정이다.", "session": "2026-11-26",
        "created_at": "2026-11-25T22:00:00+00:00"})
    return m


def _section2(report: str) -> str:
    return report.split(dr._SECTION2_TITLE, 1)[1].split("## 3.", 1)[0]


def _block(report: str, label: str) -> str:
    s2 = _section2(report)
    m = re.search(r"^### [^\n]*" + re.escape(label) + r" [^\n]*\n(?:(?!^### )[\s\S])*", s2, re.M)
    assert m, f"{label} 블록이 섹션 2 에 없다:\n{s2}"
    return m.group(0).rstrip().rstrip("-").rstrip()


# ── 섹션 2 종목 고르기 (코드가 정한다) ───────────────────────────────────────────

def test_why_it_moved_rule_is_deterministic():
    def pd_(chgs):
        return {**{t: {"chg_pct": c} for t, c in chgs.items()}, "__missing": {"ZZZ": "없음"}}
    # 등락을 구한 보유 종목 전부 (운영자 요청 2026-12-09) · |등락| 큰 순, 같은 크기는 티커 순
    assert dr.why_it_moved_tickers(pd_({"A": 3.0, "B": -7.0, "C": 4.0, "D": -3.5, "E": 0.1})) == \
        ["B", "C", "D", "A", "E"]
    assert dr.why_it_moved_tickers(pd_({"A": 0.2, "B": -0.2, "C": 5.0, "D": 0.0, "E": -1.0})) == \
        ["C", "E", "A", "B", "D"]
    thirty = {f"T{i:02d}": (i - 15) / 10 for i in range(30)}
    assert len(dr.why_it_moved_tickers(pd_(thirty))) == 30, "개수 상한으로 자르지 않는다"
    assert dr.why_it_moved_tickers(pd_({"A": 0.5})) == ["A"]
    assert dr.why_it_moved_tickers({"__missing": {"A": "x"}}) == []


# ── 두 사용자: 겹치는 종목은 글자 그대로 같고, 모델에는 새 종목만 ─────────────────────────

def test_overlapping_block_is_identical_and_only_new_tickers_go_to_the_model(monkeypatch, model):
    a = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 10, 100.0), "AAPL": _row("AAPL", 20, 150.0)}))
    rep_a, out_a = a.run()
    assert len(model.prompts) == 1 and model.tickers_asked(0) == ["AAPL", "NVDA"]

    b = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 777, 123.45), "MSFT": _row("MSFT", 3, 300.0)}))
    rep_b, out_b = b.run()
    assert len(model.prompts) == 2 and model.tickers_asked(1) == ["MSFT"], "이미 있는 NVDA 를 다시 물었다"

    nvda_a, nvda_b = _block(rep_a, "NVDA"), _block(rep_b, "NVDA")
    assert nvda_a == nvda_b
    # 링크도 같다 — 처음 만든 사용자의 수집 기사 주소 (요약의 출처 링크 + 관련 기사 목록)
    assert "](https://www.reuters.com/nvda-curbs)" in nvda_a
    assert "* **지표:** 종가 $110.00 · 전일 대비 -5.00% · 거래량 20일 평균의 1.5배" in nvda_a
    # 마감 뒤 기사는 블록에 없다 (그 세션의 사실이 아니다)
    assert "nvda-q3" not in nvda_a
    assert "__why_failed" not in out_a and "__why_failed" not in out_b
    # 섹션 1 은 사용자마다 — 코드가 각자의 수치로 만든다 (사용자별 모델 호출은 없다: 모델 요청은 블록 2번뿐)
    assert rep_a.split("## 2.", 1)[0] != rep_b.split("## 2.", 1)[0]
    # 순서: 섹션 1 → 2 → 3 → 고지
    from backend.services.disclaimer import AI_LABEL_BRIEF
    assert rep_a.index("## 1.") < rep_a.index("## 2.") < rep_a.index("## 3.") < rep_a.index(AI_LABEL_BRIEF.strip())
    assert "공용 일정" in rep_a.split("## 3.", 1)[1]


def test_no_block_model_call_when_every_block_exists(monkeypatch, model):
    _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0), "AAPL": _row("AAPL", 1, 1.0),
                                    "MSFT": _row("MSFT", 1, 1.0)})).run()
    assert len(model.prompts) == 1
    c = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 50, 90.0), "AAPL": _row("AAPL", 5, 210.0),
                                        "MSFT": _row("MSFT", 9, 350.0)}))
    rep, _ = c.run()
    assert len(model.prompts) == 1, "모든 블록이 있는데 블록 모델을 또 불렀다 (사용자별 모델 호출도 없어야 한다)"
    assert [ln for ln in _section2(rep).splitlines() if ln.startswith("### ")] == [
        "### 📉 NVDA (-5.00%)", "### 🚀 AAPL (+1.40%)", "### 🚀 MSFT (+0.50%)"]


# ── 공용 프롬프트·블록에 개인 정보가 없다 ─────────────────────────────────────────

def test_shared_prompt_and_blocks_carry_no_personal_numbers(monkeypatch, model):
    rows = {"NVDA": _row("NVDA", 777, 123.45), "AAPL": _row("AAPL", 333, 187.65)}
    u = _User(monkeypatch, _price_data(rows, pnl={"val": -3885.0, "pct": -4.21}))
    rep, _ = u.run()
    # 수량·매입가·손익(합계·비율)·평가액 — 프롬프트에는 '개인 정보를 쓰지 마라' 는 규칙 문장이 있어
    # 낱말이 아니라 값으로 본다. 종목의 그날 등락률은 공개 시세라 싣는다 (보도에 기댄 등락 설명, 2026-12-09).
    personal = ["777", "333", "123.45", "187.65", "3,885", "4.21", "85,470", "66,600", "P&L"]
    assert len(model.prompts) == 1
    for p in model.prompts:
        leaked = [s for s in personal if s in p]
        assert not leaked, f"공용 블록 프롬프트에 개인 정보: {leaked}"
        assert "전일 대비 -5.00%" in p and "전일 대비 +1.40%" in p
    for k in (dr.why_block_key("NVDA", date(2026, 11, 25)), dr.why_block_key("AAPL", date(2026, 11, 25))):
        found, v = sc.peek(k, mem_ttl=dr._WHY_TTL)
        assert found and v["md"]
        assert not [s for s in personal + ["평가액", "수량", "매입"] if s in v["md"]]
        assert set(v) == {"md", "ticker", "market", "session", "chg_pct", "created_at"}
    # 섹션 1 은 그 사용자의 수치 — 합계 = 1DAY 카드 정의(`__pnl`)
    s1 = rep.split("## 2.", 1)[0]
    assert "* **전일 손익:** -$3,885.00 (-4.21%)" in s1          # 부호는 통화 기호 앞 (§2.4)


# ── 세션이 바뀌면 새 블록 — 종목 자기 시장의 확정 시각 ─────────────────────────────────

def test_next_session_gets_a_new_block(monkeypatch, model):
    _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0)})).run()
    rep2, _ = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0, as_of="2026-11-26")},
                                             session="2026-11-26")).run()
    assert len(model.prompts) == 2
    assert "2026년 11월 26일" in model.prompts[1] and "2026년 11월 25일" not in model.prompts[1]
    assert dr.why_block_key("NVDA", date(2026, 11, 25)) != dr.why_block_key("NVDA", date(2026, 11, 26))


def _krx(until: date) -> frozenset:
    start = date(2026, 6, 1)
    return frozenset(start + timedelta(days=i) for i in range((until - start).days + 1)
                     if (start + timedelta(days=i)).weekday() < 5)


@pytest.mark.parametrize("market, holdings, cols, now_before, now_after", [
    ("KR", {"005930.KS": {"q": 10, "avg": 70000, "sector": "Tech"}},
     {"005930.KS": [70000, 71000, 72500], "^KS11": [7000, 7010, 7050], "^KQ11": [780, 781, 785],
      "USDKRW=X": [1380, 1381, 1382]},
     "2026-09-18T15:59:00+09:00", "2026-09-18T16:01:00+09:00"),
    ("US", {"AAPL": {"q": 10, "avg": 200.0, "sector": "Tech"}},
     {"AAPL": [228, 230, 233], "SPY": [555, 557, 560], "^VIX": [16, 17, 15], "^TNX": [4.1, 4.2, 4.3]},
     "2026-09-18T15:59:00-04:00", "2026-09-18T16:01:00-04:00"),
], ids=["KR-16:00KST", "US-16:00ET"])
def test_block_session_flips_at_the_settle_time(monkeypatch, market, holdings, cols, now_before, now_after):
    frame = pd.DataFrame(cols, index=pd.DatetimeIndex(["2026-09-16", "2026-09-17", "2026-09-18"]),
                         dtype=float)
    monkeypatch.setattr(mc, "_krx_trading_days", lambda: _krx(date(2026, 9, 18)))
    monkeypatch.setattr("backend.services.market_data.get_close_df", lambda *a, **kw: frame.copy())
    monkeypatch.setattr(dr, "_volatility_entry", lambda market: None)
    monkeypatch.setattr("backend.db.is_available", lambda: False)
    (t,) = holdings
    keys = []
    for now in (now_before, now_after):
        out = dr._fetch_price_data(holdings, market, now=datetime.fromisoformat(now))
        sess = dr._why_session(t, out[t], out, market)
        keys.append(dr.why_block_key(t, sess))
    assert keys == [f"brief_why:v3:{market}:2026-09-17:{t}", f"brief_why:v3:{market}:2026-09-18:{t}"]


def test_block_market_is_the_tickers_own_market_not_the_brief_market(monkeypatch, model):
    """미국 브리핑에 들어 있는 한국 종목은 한국 키·한국 세션·KST 로 만들고, 한국 브리핑 사용자가 그대로 쓴다."""
    assert dr.why_block_key("005930.KS", date(2026, 11, 25)).startswith("brief_why:v3:KR:2026-11-25:")
    assert dr.why_block_key("AAPL", date(2026, 11, 25)).startswith("brief_why:v3:US:")
    us_user = _User(monkeypatch, _price_data({"AAPL": _row("AAPL", 1, 1.0),
                                              "005930.KS": _row("005930.KS", 1, 1.0)}))
    rep_us, _ = us_user.run("US")
    assert len(model.prompts) == 2          # 시장별로 따로 (규칙·시간대가 다르다)
    kr_prompt = next(p for p in model.prompts if "005930.KS" in p)
    assert model.tickers_asked(model.prompts.index(kr_prompt)) == ["005930.KS"]
    assert "15:30 KST" in kr_prompt and "삼성전자(005930.KS)" in kr_prompt and "AAPL 관련 뉴스" not in kr_prompt
    rep_kr, _ = _User(monkeypatch, _price_data({"005930.KS": _row("005930.KS", 99, 60000.0)})).run("KR")
    assert len(model.prompts) == 2
    assert _block(rep_us, "삼성전자") == _block(rep_kr, "삼성전자")
    # 한국 종목 블록은 미국 브리핑 안에서도 원화 (통화는 티커로, §2.4)
    assert "종가 ₩71,900 ·" in _block(rep_us, "삼성전자")


# ── 데이터 없는 종목 · 실패 ───────────────────────────────────────────────────

def test_missing_data_ticker_has_no_block_and_says_no_data(monkeypatch, model):
    u = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0)},
                                       missing={"ZZZQ": "2026-11-25 종가 없음 (마지막 2026-11-24)"}))
    rep, _ = u.run()
    assert all("ZZZQ" not in p for p in model.prompts)
    assert "ZZZQ" not in _section2(rep)
    assert "* **전일 손익:** 확인하지 못함 (시세 없음: ZZZQ)" in rep.split("## 2.", 1)[0]
    assert not [k for k in md._cache if "ZZZQ" in str(k)]


def test_failed_blocks_are_not_stored_and_mark_the_brief_incomplete(monkeypatch, model):
    model.fail = True
    rep, out = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0)})).run()
    assert out["__why_failed"] == ["NVDA"]
    assert dr._WHY_FAILED_NOTE in _section2(rep) and "### 📉 NVDA (-5.00%)" in _section2(rep)
    key = dr.why_block_key("NVDA", date(2026, 11, 25))
    assert sc.peek(key, mem_ttl=dr._WHY_TTL) == (True, None)        # 실패 표식만 (값 아님)
    # 실패 표식 동안은 다시 부르지 않는다 — 표식이 지나면 다시 만든다
    _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0)})).run()
    assert len(model.prompts) == 1
    sc.forget(key)
    model.fail = False
    rep3, out3 = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0)})).run()
    assert len(model.prompts) == 2 and "__why_failed" not in out3
    assert dr._WHY_FAILED_NOTE not in rep3


def test_malformed_model_output_is_not_stored(monkeypatch, model):
    monkeypatch.setattr(dr, "_call_brief_model", lambda *a, **kw: "형식을 무시한 글 [N1]")
    _rep, out = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0)})).run()
    assert out["__why_failed"] == ["NVDA"]
    assert sc.peek(dr.why_block_key("NVDA", date(2026, 11, 25)), mem_ttl=dr._WHY_TTL) == (True, None)


def test_ticker_without_any_news_skips_the_model(monkeypatch, model):
    """뉴스(헤드라인·웹 수집)가 하나도 없는 종목은 모델을 부르지 않고, 섹션 2 끝의 '관련 뉴스 없음' 한 줄로
    묶인다 (운영자 요청 2026-12-09). 저장된 블록은 그대로 '수집된 관련 뉴스가 없습니다.' 다."""
    rep, out = _User(monkeypatch, _price_data({"NVDA": _row("NVDA", 1, 1.0), "AAPL": _row("AAPL", 1, 1.0)}),
                     news={"AAPL": _NEWS["AAPL"]}).run()
    assert len(model.prompts) == 1 and model.tickers_asked(0) == ["AAPL"] and "__why_failed" not in out
    s2 = _section2(rep)
    assert "### 📉 NVDA" not in s2 and "* **관련 뉴스 없음:** NVDA -5.00%" in s2
    assert "### 🚀 AAPL (+1.40%)" in s2
    _found, v = sc.peek(dr.why_block_key("NVDA", date(2026, 11, 25)), mem_ttl=dr._WHY_TTL)
    assert "* **뉴스 요약:** 수집된 관련 뉴스가 없습니다." in v["md"] and dr._is_no_news_block(v["md"])


# ── 조립 ─────────────────────────────────────────────────────────────────────

def test_split_blocks_keeps_only_requested_well_formed_blocks():
    text = ("=== 블록: NVDA ===\n엔비디아 관련 보도 [N1].\n두 번째 문장 [N2].\n\n---\n"
            "=== 블록: ZZZ ===\n요청 안 한 종목\n"
            "=== 블록: AAPL ===\n### 제목을 쓴 블록\n")
    assert dr._split_why_blocks(text, ["NVDA", "AAPL"]) == {"NVDA": "엔비디아 관련 보도 [N1]. 두 번째 문장 [N2]."}


def test_source_markers_become_outlet_links_only_for_collected_urls():
    catalog = [("N1", "NVDA", {"title": "t", "publisher": "Reuters", "link": "https://www.reuters.com/a"}),
               ("N2", "NVDA", {"title": "t2", "publisher": "CNBC", "link": None}),
               ("W1", "", {"title": "w", "link": "https://www.bloomberg.com/x"})]
    out = dr.link_source_markers("가 [N1]. 나 [N2]. 다 ([N1], [W1]). 라 [N9].", catalog)
    assert out == ("가 ([Reuters](https://www.reuters.com/a)). 나. "
                   "다 ([Reuters](https://www.reuters.com/a), [bloomberg.com](https://www.bloomberg.com/x)). 라.")


# ── 실DB: lease · 저장 · 다른 프로세스가 DB 에서 읽는다 ─────────────────────────────

@pytest.fixture
def live_tag(live_db):
    t = "ZZBR" + uuid.uuid4().hex[:6].upper()
    yield t
    from backend import db
    with db.get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM common_cache WHERE cache_type LIKE %s", (f"%{t}%",))


def test_blocks_are_shared_through_the_database(monkeypatch, model, live_tag):
    from backend.db.market_cache import _LEASE_PREFIX, get_common_entries
    t = live_tag
    _CHG[t], _CLOSE[t] = -4.0, 50.0
    try:
        news = {t: [{"title": "Test co falls", "publisher": "Reuters", "time": "11/25 10:00 ET",
                     "link": "https://www.reuters.com/testco"}]}
        pd1 = _price_data({t: _row(t, 5, 40.0)})
        monkeypatch.setattr(dr, "_collect_news", lambda pd_, market="US": news)
        got1 = dr._why_blocks(pd1, [t], "k", lambda m: None, "US")
        assert len(model.prompts) == 1 and got1[t]
        key = dr.why_block_key(t, date(2026, 11, 25))
        rows = get_common_entries([key, _LEASE_PREFIX + key, key + sc.NEG_SUFFIX])
        assert key in rows and rows[key][0]["md"] == got1[t]
        assert _LEASE_PREFIX + key not in rows and key + sc.NEG_SUFFIX not in rows
        _clear_why_memory()                                 # 다른 인스턴스 / 재시작
        pd2 = _price_data({t: _row(t, 999, 1.0)})
        got2 = dr._why_blocks(pd2, [t], "k", lambda m: None, "US")
        assert got2[t] == got1[t] and len(model.prompts) == 1
    finally:
        _CHG.pop(t, None)
        _CLOSE.pop(t, None)
