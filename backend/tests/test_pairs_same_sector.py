"""
페어는 **같은 섹터를 먼저** 고른다 · 사전 계산은 창 전체가 그대로일 때만 건너뛴다.

  1. ISSUES Q-13 (운영자 결정 2026-11-27): 페어 후보를 섹터와 무관하게 상관 순으로 골랐다. 같은
     섹터 후보를 먼저 채우고, 모자라면 다른 섹터로 채우되 API·화면에 '다른 섹터' 로 표시한다.
     섹터를 모르는 후보는 '같다' 고 할 근거가 없어 다른 섹터 쪽이다. 섹터 구분 없이 저장된 옛
     결과를 읽지 않게 캐시 키에 판(v2)이 들어간다.
  2. `scheduler._pairs_cache_current` 가 차트의 마지막 점만 봐서, 수정주가 교체(배당·분할 뒤
     5년치를 통째로 바꾼다 — 과거 종가가 바뀌고 마지막 종가는 그대로)를 놓치고 옛 차트·상관을
     25시간 냈다 (검토 2026-11-27 재현: 30일 전까지 ×0.9 → '최신' 판정).

네트워크·DB 없이 잰다.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd
import pytest

from backend.db import market_cache as mc
from backend.db import scheduler as sch
from backend.routers import signals as sig
from backend.services import korea_universe as ku
from backend.services import market_data as md
from backend.services import sector_lookup as sl
from backend.services import trading_signals as ts
from backend.services.trading_signals import (
    pair_sectors, pairs_auto_detail, pairs_precomputed_key, sector_key,
)

A = "005930.KS"


def _frame(n: int = 300) -> pd.DataFrame:
    """A 와의 상관: OTHER_HI > UNKNOWN_HI > SAME_LO > SAME_GICS > OTHER_LO (수익률 기준)."""
    rng = np.random.default_rng(7)
    f = rng.normal(0, 0.01, n)                      # 공통 요인
    def path(beta, noise):
        r = beta * f + rng.normal(0, noise, n)
        return 100 * np.exp(np.cumsum(r))
    idx = pd.bdate_range(end="2026-11-24", periods=n)
    return pd.DataFrame({
        A:            path(1.0, 0.002),
        "OTHER_HI":   path(1.0, 0.002),
        "UNKNOWN_HI": path(1.0, 0.003),
        "SAME_LO":    path(1.0, 0.008),
        "SAME_GICS":  path(1.0, 0.012),
        "OTHER_LO":   path(1.0, 0.03),
    }, index=idx).round(2)


SECTORS = {
    A:           "Technology",
    "OTHER_HI":  "Financial Services",
    "SAME_LO":   "Technology",
    "SAME_GICS": "Information Technology",       # GICS 표기 — 같은 섹터다
    "OTHER_LO":  "Energy",
    # UNKNOWN_HI: 섹터 모름
}
CANDS = ["OTHER_HI", "UNKNOWN_HI", "SAME_LO", "SAME_GICS", "OTHER_LO"]


# ══════════════════════════════════════════════════════════════════════════════
# 1. 고르는 규칙 (pairs_auto_detail)
# ══════════════════════════════════════════════════════════════════════════════

def test_scenario_correlation_order_ignores_sector():
    """시나리오 확인: 섹터를 안 보면 다른 섹터·섹터 미상이 1·2위다."""
    res = pairs_auto_detail(A, _frame(), CANDS, top_n=5)
    assert [m["ticker"] for m in res["matches"]][:2] == ["OTHER_HI", "UNKNOWN_HI"]


def test_same_sector_first_then_other_sectors_marked():
    res = pairs_auto_detail(A, _frame(), CANDS, top_n=4, sectors=SECTORS)
    got = [(m["ticker"], m["same_sector"]) for m in res["matches"]]
    assert got == [("SAME_LO", True), ("SAME_GICS", True), ("OTHER_HI", False), ("UNKNOWN_HI", False)], \
        "같은 섹터 후보를 먼저 채우고, 모자란 자리만 다른 섹터(섹터 미상 포함)로 채워야 한다"
    assert res["best"]["ticker"] == "SAME_LO"
    assert res["chart"] == res["charts"]["SAME_LO"]
    assert set(res["charts"]) == {"SAME_LO", "SAME_GICS", "OTHER_HI", "UNKNOWN_HI"}
    by = {m["ticker"]: m["sector"] for m in res["matches"]}
    assert by["UNKNOWN_HI"] == "Unknown" and by["SAME_GICS"] == "Information Technology"
    # 섹터를 모르는 후보(UNKNOWN_HI)는 따로 센다 — '다른 섹터' 와 '모름' 은 다른 사실이다 (v3).
    assert res["sector_basis"] == {"base": "Technology", "same_available": 2, "other_filled": 2,
                                   "unknown_available": 1, "unknown_filled": 1}


def test_enough_same_sector_candidates_leave_no_other_sector():
    res = pairs_auto_detail(A, _frame(), CANDS, top_n=2, sectors=SECTORS)
    assert [m["ticker"] for m in res["matches"]] == ["SAME_LO", "SAME_GICS"]
    assert all(m["same_sector"] for m in res["matches"])
    assert res["sector_basis"]["other_filled"] == 0


def test_unknown_base_sector_is_not_same_as_anything():
    """기준 종목의 섹터를 모르면 같은 섹터라고 할 후보가 없다 — 전부 다른 섹터 쪽, base=None."""
    sectors = {k: v for k, v in SECTORS.items() if k != A}
    res = pairs_auto_detail(A, _frame(), CANDS, top_n=3, sectors=sectors)
    assert [m["ticker"] for m in res["matches"]] == ["OTHER_HI", "UNKNOWN_HI", "SAME_LO"]
    assert not any(m["same_sector"] for m in res["matches"])
    assert res["sector_basis"]["base"] is None


@pytest.mark.parametrize("label", ["Unknown", "Other", "", None, "  "])
def test_placeholder_sectors_never_match(label):
    assert sector_key(label) is None
    sectors = {A: label, "SAME_LO": label}
    res = pairs_auto_detail(A, _frame(), CANDS, top_n=5, sectors=sectors)
    assert not any(m["same_sector"] for m in res["matches"]), "'Unknown' 끼리를 같은 섹터로 묶었다"


def test_yahoo_and_gics_labels_are_the_same_sector():
    assert sector_key("Consumer Cyclical") == sector_key("Consumer Discretionary")
    assert sector_key("Financial Services") == sector_key("Financials")


# ══════════════════════════════════════════════════════════════════════════════
# 2. 섹터 표 (pair_sectors) — 공용 캐시 둘의 합
# ══════════════════════════════════════════════════════════════════════════════

def test_pair_sectors_merges_the_bulk_table_and_the_pairs_badge_cache(monkeypatch):
    calls = {}
    monkeypatch.setattr(sl, "sector_map", lambda t, m, max_fetch=0: calls.setdefault("map", (m, max_fetch)) and
                        {"X": "Technology", "Y": "Consumer Discretionary"})
    monkeypatch.setattr(mc, "get_common_entries", lambda keys: {
        "sector_info::Y": ("Consumer Cyclical", 100.0), "sector_info::Z": ("Unknown", 100.0)})
    out = pair_sectors(["X", "Y", "Z"], "US")
    assert out == {"X": "Technology", "Y": "Consumer Cyclical"}       # 'Unknown' 은 모름
    assert calls["map"] == ("US", 0), "요청 경로는 캐시만 읽어야 한다 (max_fetch=0)"


def test_pair_sectors_failure_is_logged_not_hidden(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(sl, "sector_map", boom)
    monkeypatch.setattr(mc, "get_common_entries", lambda keys: None)
    with caplog.at_level(logging.WARNING):
        assert pair_sectors(["X"], "KR") == {}
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "섹터 표를 읽지 못했다" in msgs and "단건 캐시를 읽지 못했다" in msgs


# ══════════════════════════════════════════════════════════════════════════════
# 3. 라우터 (/pairs-auto)
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture
def router_env(monkeypatch):
    frame = _frame()
    md._cache.clear()
    seen_keys: list = []
    badge = {"sector_info::UNKNOWN_HI": None}          # 단건 조회 대역 (출처 = FMP/yfinance)
    monkeypatch.setattr(sig, "_universe_for", lambda m: [A] + CANDS)
    monkeypatch.setattr(ku, "_fund_lookup", lambda: (set(), {}))
    monkeypatch.setattr(sig, "get_close_df", lambda tickers, **k: frame[[t for t in tickers if t in frame]])
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    monkeypatch.setattr("backend.services.market_data.last_session_for", lambda t: None)

    def get_common(key):
        seen_keys.append(key)
        if key.startswith("sector_info::"):
            return badge.get(key)
        return None
    monkeypatch.setattr(sig, "get_common", get_common)
    monkeypatch.setattr(sig, "save_common", lambda *a, **k: None)
    # 단건 조회의 출처(FMP profile)가 섹터를 주지 않는 종목 — 네트워크에 닿지 않게
    monkeypatch.setattr(sig.price_source, "route", lambda t: ("fmp", t, True))
    monkeypatch.setattr(sig.fmp, "profile", lambda sym: {})
    monkeypatch.setattr(ts, "pair_sectors", lambda tickers, market, max_fetch=0:
                        {t: SECTORS[t] for t in tickers if t in SECTORS})
    monkeypatch.setattr(sig, "pair_sectors", ts.pair_sectors)
    monkeypatch.setattr(sig, "_cached", lambda key, ttl, fn: (seen_keys.append(key), fn())[1])
    return {"frame": frame, "keys": seen_keys, "badge": badge}


def test_router_prefers_same_sector_and_marks_other_sector(router_env):
    out = sig.pairs_auto(ticker=A, threshold_pct=3.0, top_n=3, market="KR", _quota=None)
    assert [(m["ticker"], m["same_sector"]) for m in out["matches"]] == \
        [("SAME_LO", True), ("SAME_GICS", True), ("OTHER_HI", False)]
    assert out["best"]["ticker"] == "SAME_LO"
    assert out["base_sector"] == "Technology"
    assert out["sector_basis"]["other_filled"] == 1


def test_router_looks_up_unknown_picks_and_reranks_once(router_env):
    """고른 종목의 섹터를 모르면 그 자리에서 조회한다 — 같은 섹터로 밝혀지면 다시 고른다."""
    router_env["badge"]["sector_info::UNKNOWN_HI"] = "Technology"
    out = sig.pairs_auto(ticker=A, threshold_pct=3.0, top_n=4, market="KR", _quota=None)
    got = [(m["ticker"], m["same_sector"]) for m in out["matches"]]
    assert got[0] == ("UNKNOWN_HI", True), got
    assert {t for t, same in got if same} == {"UNKNOWN_HI", "SAME_LO", "SAME_GICS"}
    by = {m["ticker"]: m["sector"] for m in out["matches"]}
    assert by["UNKNOWN_HI"] == "Technology", "배지와 '같은 섹터' 판정이 다른 값에서 나왔다"


def test_router_cache_keys_carry_the_result_version(router_env):
    sig.pairs_auto(ticker=A, threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    keys = router_env["keys"]
    assert pairs_precomputed_key(A) in keys
    assert f"pairs_precomputed::{A}::5.0::5" not in keys, "섹터 구분 없는 옛 사전 계산 키를 읽었다"
    mem = [k for k in keys if k.startswith("pairs_auto::")]
    assert mem and all(k.startswith(f"pairs_auto::KR::{ts.PAIRS_CACHE_VERSION}::") for k in mem)


def test_router_serves_precomputed_sector_fields(router_env, monkeypatch):
    pre = pairs_auto_detail(A, router_env["frame"], CANDS, top_n=5, sectors=SECTORS)
    real = sig.get_common
    monkeypatch.setattr(sig, "get_common", lambda k: pre if k == pairs_precomputed_key(A) else real(k))
    monkeypatch.setattr(sig, "_pairs_tail_observed", lambda t, r: True)
    monkeypatch.setattr(sig, "_cached", lambda *a: (_ for _ in ()).throw(AssertionError("다시 계산했다")))
    out = sig.pairs_auto(ticker=A, threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert out["base_sector"] == "Technology"
    assert [m["same_sector"] for m in out["matches"]] == [True, True, False, False, False]


# ══════════════════════════════════════════════════════════════════════════════
# 4. 수집기의 사전 계산 — 섹터 · 창 전체 지문
# ══════════════════════════════════════════════════════════════════════════════

@pytest.fixture
def sched_env(monkeypatch):
    md._cache.clear()
    state = {"frame": _frame(), "sectors": dict(SECTORS), "store": {}, "computed": 0}
    monkeypatch.setattr(md, "get_close_df", lambda tickers, **k: state["frame"])
    monkeypatch.setattr(mc, "get_common", lambda k: state["store"].get(k))
    monkeypatch.setattr(mc, "save_common", lambda k, v, ttl_seconds=None: state["store"].__setitem__(k, v))
    monkeypatch.setattr(sch, "_universe_for", lambda m: [A] + CANDS)
    monkeypatch.setattr(sch, "_pairs_targets", lambda m, u: [A])
    monkeypatch.setattr(ts, "pair_sectors", lambda tickers, market, max_fetch=0: dict(state["sectors"]))
    real = ts.pairs_auto_detail

    def counted(*a, **k):
        state["computed"] += 1
        return real(*a, **k)
    monkeypatch.setattr(ts, "pairs_auto_detail", counted)
    return state


def test_precompute_saves_a_same_sector_result_under_the_versioned_key(sched_env):
    sch._precompute_pairs("KR")
    pre = sched_env["store"][pairs_precomputed_key(A)]
    assert pre["best"]["ticker"] == "SAME_LO"
    assert pre["sector_basis"]["base"] == "Technology"
    assert f"pairs_precomputed::{A}::5.0::5" not in sched_env["store"]


def test_precompute_skips_when_nothing_changed(sched_env):
    sch._precompute_pairs("KR")
    sch._precompute_pairs("KR")
    assert sched_env["computed"] == 1


def test_precompute_recomputes_after_a_readjusted_history(sched_env):
    """배당·분할 뒤 5년치 교체 — 과거 종가가 바뀌고 마지막 종가는 그대로다."""
    sch._precompute_pairs("KR")
    old = sched_env["store"][pairs_precomputed_key(A)]
    f = sched_env["frame"].copy()
    f.loc[f.index[:-30], "SAME_LO"] = (f.loc[f.index[:-30], "SAME_LO"] * 0.9).round(2)
    sched_env["frame"] = f
    assert f["SAME_LO"].iloc[-1] == old["chart"][-1]["b"], "시나리오: 마지막 점은 그대로"
    sch._precompute_pairs("KR")
    assert sched_env["computed"] == 2, "과거 종가가 바뀌었는데 마지막 점만 보고 '최신' 으로 건너뛰었다"
    new = sched_env["store"][pairs_precomputed_key(A)]
    assert new["chart"][0]["b"] != old["chart"][0]["b"]


def test_precompute_recomputes_when_the_sector_table_fills_in(sched_env):
    """한국 섹터 표는 수집 주기마다 조금씩 찬다 — 새로 알게 된 같은 섹터 후보가 반영돼야 한다."""
    sch._precompute_pairs("KR")
    assert sched_env["store"][pairs_precomputed_key(A)]["best"]["ticker"] == "SAME_LO"
    sched_env["sectors"]["UNKNOWN_HI"] = "Technology"
    sch._precompute_pairs("KR")
    assert sched_env["computed"] == 2
    assert sched_env["store"][pairs_precomputed_key(A)]["best"]["ticker"] == "UNKNOWN_HI"


def test_router_candidate_cap_keeps_same_sector_names(router_env, monkeypatch):
    """후보 200개 상한을 유니버스 순서로 자르면 같은 섹터 종목이 밀려났다 (KO 의 PEP·PG)."""
    filler = [f"F{i:03d}" for i in range(250)]                 # 앞쪽 250개는 다른 섹터
    monkeypatch.setattr(sig, "_universe_for", lambda m: [A] + filler + CANDS)
    seen = {}

    def fake_detail(ticker, close_df, candidates, threshold_pct, top_n, sectors=None):
        seen["c"] = list(candidates)
        return {"matches": [], "best": None}
    monkeypatch.setattr(sig, "pairs_auto_detail", fake_detail)
    with pytest.raises(Exception):
        sig.pairs_auto(ticker=A, threshold_pct=3.0, top_n=3, market="KR", _quota=None)
    assert len(seen["c"]) == 200
    assert seen["c"][:2] == ["SAME_LO", "SAME_GICS"], "같은 섹터 후보가 상한 앞에 오지 않았다"
