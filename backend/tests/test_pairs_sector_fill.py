"""
페어 섹터 — '모름' 과 '다른 섹터' 를 가르고, 섹터 표가 실제로 차게 한다 (batch2c pairs-sector).

  1. 한국 페어 설명이 후보의 섹터가 **모를 뿐**인데 '같은 섹터에서 조건을 만족하는 종목이 없다' 고
     단정했다. 섹터 표는 수집 주기마다 20종목씩만 찼다 (yfinance `.info`). → `sector_basis` 가 모르는
     후보를 따로 세고(unknown_available · unknown_filled, 결과 판 v3), 한국 섹터는 일괄 출처로 채운다 —
     2026-12-08 부터 Open DART 기업개황 업종(KSIC → GICS, `sector_lookup._bulk_sectors`, 회사마다 30일).
     그 전에는 네이버 업종(비공식)이었다.
  2. `sector_map` 이 못 찾은 티커를 기억하지 않아 유니버스 앞쪽의 못 찾는 종목들이 매번 `max_fetch`
     를 다 썼다 (표가 자라지 않았다). → 6시간 음성 캐시. `/pairs-auto` 의 `sector_info::` 는
     'Unknown' 도 7일 두었다 → 짧게.
  3. 요청 경로의 사전 계산 검사(`_pairs_tail_observed`)가 차트 끝만 봐서 수정주가 교체를 놓쳤다.
     → 화면에 나가는 차트의 지난 가격도 지금 DB 종가와 맞춘다.
  4. 기술 차트가 '뒤처짐' 동안 인스턴스마다 10분에 한 번 출처를 다시 불렀다. → 다시 받은 결과를
     shared_cache 로 나눈다 (확정 봉만).

네트워크·DB 없이 잰다 (common_cache 는 사전 대역).
"""
from __future__ import annotations

import time
from datetime import date

import numpy as np
import pandas as pd
import pytest

from backend.db import market_cache as mc
from backend.routers import signals as sig
from backend.services import market_data as md
from backend.services import sector_lookup as sl
from backend.services import trading_signals as ts
from backend.services.trading_signals import pairs_auto_detail, pairs_precomputed_key


# ── 공용 캐시 대역 (common_cache 한 표) ───────────────────────────────────────

@pytest.fixture
def cache(monkeypatch):
    """{키: 값} · 저장 수명은 ttls 에. shared_cache 의 메모리 사본(market_data._cache)도 비운다."""
    md._cache.clear()
    store: dict = {}
    ttls: dict = {}

    def save(key, data, ttl_seconds=3600):
        store[key] = data
        ttls[key] = ttl_seconds

    monkeypatch.setattr(mc, "get_common", lambda key: store.get(key))
    monkeypatch.setattr(mc, "save_common", save)
    monkeypatch.setattr(mc, "get_common_entries",
                        lambda keys: {k: (store[k], 1e6) for k in keys if k in store})
    monkeypatch.setattr(mc, "try_lease", lambda *a, **k: None)      # DB 없음 — 프로세스 안에서만 가른다
    monkeypatch.setattr(mc, "release_lease", lambda *a, **k: None)
    yield {"store": store, "ttls": ttls}
    md._cache.clear()


# ══════════════════════════════════════════════════════════════════════════════
# 1. 모르는 후보는 따로 센다
# ══════════════════════════════════════════════════════════════════════════════

A = "005930.KS"


def _frame(cols: dict, n: int = 300, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    f = rng.normal(0, 0.01, n)
    idx = pd.bdate_range(end="2026-11-24", periods=n)
    out = {}
    for name, noise in cols.items():
        r = f + rng.normal(0, noise, n)
        out[name] = 100 * np.exp(np.cumsum(r))
    return pd.DataFrame(out, index=idx).round(2)


def test_unknown_candidates_are_counted_apart_from_other_sectors():
    """검토 재현: 기준 Technology · 후보 10개 섹터 모름(실은 일부 Technology) → 예전 sector_basis 는
    {same_available 0, other_filled 5} 뿐이라 화면이 '같은 섹터 종목이 없다' 고 단정했다."""
    cols = {A: 0.002, **{f"U{i}": 0.003 + i * 0.001 for i in range(10)}, "FIN": 0.004}
    frame = _frame(cols)
    sectors = {A: "Technology", "FIN": "Financials"}         # U0..U9 는 모름
    res = pairs_auto_detail(A, frame, [c for c in frame if c != A], top_n=5, sectors=sectors)
    b = res["sector_basis"]
    assert b["same_available"] == 0
    assert b["unknown_available"] == 10, "섹터를 모르는 후보 수를 세지 않았다"
    assert b["unknown_filled"] == sum(1 for m in res["matches"] if m["sector"] == "Unknown")
    assert b["unknown_filled"] >= 4


def test_result_version_moved_past_v2():
    """v2 결과에는 모르는 후보 수가 없다 — 그 결과를 읽으면 화면이 다시 단정한다."""
    assert ts.PAIRS_CACHE_VERSION not in ("v1", "v2")
    assert "::v2::" not in pairs_precomputed_key(A)


# ── 한국 섹터: Open DART 기업개황 업종(KSIC) ───────────────────────────────────

@pytest.fixture
def dart(monkeypatch):
    """Open DART 대역 — 고유번호 표와 기업개황(induty_code). asked 에 물은 고유번호가 쌓인다."""
    from backend.services import opendart
    induty = {"00126380": "264", "00164779": "261", "00688996": "64110", "00181712": "64992",
              "00999999": "99999"}
    codes = {"005930": "00126380", "000660": "00164779", "105560": "00688996", "034730": "00181712",
             "123450": "00999999"}
    state = {"asked": [], "induty": induty, "codes": codes, "limit_after": None, "names": {}}

    def company(corp):
        if state["limit_after"] is not None and len(state["asked"]) >= state["limit_after"]:
            raise opendart.DartUnavailable("요청 한도 초과(020)", status="020")
        state["asked"].append(corp)
        if corp not in state["induty"]:
            raise opendart.DartNoData("013", status="013")
        ko, en = state["names"].get(corp, ("", ""))
        return {"status": "000", "corp_code": corp, "induty_code": state["induty"][corp],
                "corp_name": ko, "corp_name_eng": en}
    monkeypatch.setattr(opendart, "corp_codes", lambda: state["codes"])
    monkeypatch.setattr(opendart, "company", company)
    return state


def test_kr_sector_map_fills_the_universe_from_dart(cache, dart, monkeypatch):
    one: list = []
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: one.append(t) or None)
    uni = ["005930.KS", "000660.KS", "105560.KS", "999999.KQ"]
    got = sl.sector_map(uni, "KR", max_fetch=20)
    assert got == {"005930.KS": "Technology", "000660.KS": "Technology", "105560.KS": "Financials"}
    assert one == ["999999.KQ"], "공시 표에 있는 종목까지 하나씩 조회했다"
    assert cache["ttls"][sl._DART_TABLE_KEY] == sl._DART_TABLE_TTL
    row = cache["store"][sl._DART_TABLE_KEY]["999999.KQ"]
    assert row["sector"] is None and row["why"] == "no_corp_code", "고유번호가 없는 종목을 기억하지 않았다"
    # 다른 인스턴스(메모리 없음)도 공시를 다시 묻지 않는다 — 공용 표를 읽는다
    n = len(dart["asked"])
    md._cache.clear()
    cache["store"].pop("ticker_sectors:v3:KR")
    assert sl.sector_map(uni, "KR", max_fetch=20)["005930.KS"] == "Technology"
    assert len(dart["asked"]) == n


def test_fill_is_capped_per_collector_call(cache, dart, monkeypatch):
    """회사마다 한 번 묻는 API 라 한 번에 조금씩 — 하루 한도(약 20,000건)와 수집 호출 시간을 지킨다."""
    monkeypatch.setattr(sl, "_DART_FILL_PER_RUN", 2)
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: None)
    uni = ["005930.KS", "000660.KS", "105560.KS"]
    sl.sector_map(uni, "KR", max_fetch=1)
    assert len(dart["asked"]) == 2
    sl.sector_map(uni, "KR", max_fetch=1)
    assert len(dart["asked"]) == 3, "다음 호출이 남은 종목을 이어받지 않았다"


def test_request_path_never_calls_dart(cache, dart):
    """요청 경로(max_fetch=0)는 받아 둔 표만 — 공시 조회는 수집기 몫이다."""
    assert sl.sector_map(["005930.KS"], "KR", max_fetch=0) == {}
    assert dart["asked"] == []
    cache["store"][sl._DART_TABLE_KEY] = {"005930.KS": {"induty": "264", "sector": "Technology", "at": time.time()}}
    assert sl.sector_map(["005930.KS"], "KR", max_fetch=0) == {"005930.KS": "Technology"}


def test_ambiguous_and_unknown_ksic_codes_are_not_guessed(cache, dart, monkeypatch, caplog):
    """지주회사(64992)는 금융지주·사업지주가 섞여 정하지 않는다. 표에 없는 코드(99999)는 경고만 —
    둘 다 단건 조회(야후)로 넘어간다. 보정 표에 있는 지주사(SK㈜)는 보정 값을 쓴다."""
    one: list = []
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: one.append(t) or None)
    import logging
    with caplog.at_level(logging.WARNING, logger=sl.logger.name):
        got = sl.sector_map(["034730.KS", "123450.KQ"], "KR", max_fetch=5)
    assert got == {"034730.KS": "Industrials"}, "보정 표(SK㈜ → 산업재)가 적용되지 않았다"
    assert one == ["123450.KQ"]
    assert "KSIC 표에 없는 업종 코드" in caplog.text and "123450.KQ=99999" in caplog.text
    table = cache["store"][sl._DART_TABLE_KEY]
    assert table["034730.KS"]["induty"] == "64992" and table["034730.KS"]["sector"] is None


def test_daily_limit_stops_the_run_and_keeps_what_was_read(cache, dart, monkeypatch):
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: None)
    dart["limit_after"] = 1
    got = sl.sector_map(["005930.KS", "000660.KS", "105560.KS"], "KR", max_fetch=1)
    assert got == {"005930.KS": "Technology"}
    assert set(cache["store"][sl._DART_TABLE_KEY]) == {"005930.KS"}, "한도에 걸린 종목을 '모름' 으로 굳혔다"


def test_without_a_key_nothing_is_filled_and_it_says_so(cache, monkeypatch, caplog):
    import logging
    monkeypatch.delenv("DART_API_KEY", raising=False)
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: None)
    with caplog.at_level(logging.WARNING):
        assert sl.sector_map(["005930.KS"], "KR", max_fetch=5) == {}
    assert "Open DART" in caplog.text
    assert sl._DART_TABLE_KEY not in cache["store"], "키가 없는데 '모름' 을 표에 적었다"


def test_stale_rows_are_asked_again_after_thirty_days(cache, dart, monkeypatch):
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: None)
    old = time.time() - sl._DART_REFRESH_SEC - 10
    cache["store"][sl._DART_TABLE_KEY] = {"005930.KS": {"induty": "26", "sector": "Technology", "at": old},
                                         "000660.KS": {"induty": "261", "sector": "Technology", "at": time.time()}}
    sl.sector_map(["005930.KS", "000660.KS"], "KR", max_fetch=5)
    assert dart["asked"] == ["00126380"]
    assert cache["store"][sl._DART_TABLE_KEY]["005930.KS"]["induty"] == "264"


# ══════════════════════════════════════════════════════════════════════════════
# 2. 못 찾은 종목이 진행을 막지 않는다
# ══════════════════════════════════════════════════════════════════════════════

def test_failed_lookups_do_not_block_the_rest_of_the_universe(cache, monkeypatch):
    """검토 재현: 앞쪽 20종목이 섹터를 못 받으면 매번 같은 20개를 조회하고 표가 안 자랐다."""
    monkeypatch.setattr(sl, "_fill_from_dart", lambda table, tickers, limit: (0, []))
    uni = [f"{i:06d}.KS" for i in range(30)]
    bad = set(uni[:20])
    asked: list = []
    monkeypatch.setattr(sl, "_fetch_one_uncached",
                        lambda t: asked.append(t) or (None if t in bad else "Industrials"))
    sl.sector_map(uni, "KR", max_fetch=20)
    assert asked == uni[:20]
    asked.clear()
    got = sl.sector_map(uni, "KR", max_fetch=20)
    assert asked == uni[20:], "최근에 못 찾은 종목을 또 조회했다"
    assert set(got) == set(uni[20:])


def test_failed_lookups_are_retried_after_the_miss_window(cache, monkeypatch):
    monkeypatch.setattr(sl, "_fill_from_dart", lambda table, tickers, limit: (0, []))
    asked: list = []
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: asked.append(t) or None)
    t0 = time.time()
    monkeypatch.setattr(time, "time", lambda: t0)
    sl.sector_map(["000001.KS"], "KR", max_fetch=5)
    sl.sector_map(["000001.KS"], "KR", max_fetch=5)
    assert asked == ["000001.KS"]
    monkeypatch.setattr(time, "time", lambda: t0 + sl._MISS_TTL + 1)
    sl.sector_map(["000001.KS"], "KR", max_fetch=5)
    assert asked == ["000001.KS", "000001.KS"], "음성 캐시가 끝난 뒤 다시 조회하지 않았다"


def test_pairs_badge_cache_keeps_unknown_only_briefly(monkeypatch):
    """`/pairs-auto` 단건 섹터 캐시가 'Unknown' 을 7일 두면 그 종목은 일주일 동안 같은 섹터 후보가
    될 수 없다."""
    frame = _frame({A: 0.002, "X1": 0.003, "X2": 0.004})
    md._cache.clear()
    saved: dict = {}
    monkeypatch.setattr(sig, "_universe_for", lambda m: list(frame.columns))
    monkeypatch.setattr("backend.services.korea_universe._fund_lookup", lambda: (set(), {}))
    monkeypatch.setattr(sig, "get_close_df", lambda tickers, **k: frame[[t for t in tickers if t in frame]])
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    monkeypatch.setattr("backend.services.market_data.last_session_for", lambda t: None)
    monkeypatch.setattr(sig, "get_common", lambda key: None)
    monkeypatch.setattr(sig, "save_common", lambda k, v, ttl_seconds=None: saved.__setitem__(k, (v, ttl_seconds)))
    monkeypatch.setattr(sig.price_source, "route", lambda t: ("fmp", t, True))
    monkeypatch.setattr(sig.fmp, "profile", lambda sym: {})                  # 섹터를 주지 않는다
    monkeypatch.setattr(sig, "pair_sectors", lambda tickers, market, max_fetch=0: {"X1": "Energy"})
    monkeypatch.setattr(sig, "_cached", lambda key, ttl, fn: fn())
    sig.pairs_auto(ticker=A, threshold_pct=5.0, top_n=2, market="KR", _quota=None)
    v, ttl = saved[f"sector_info::{A}"]
    assert v == "Unknown"
    assert ttl <= 6 * 3600, f"'Unknown' 을 {ttl}초 두었다"


# ══════════════════════════════════════════════════════════════════════════════
# 3. 요청 경로의 사전 계산 검사 — 지난 이력까지
# ══════════════════════════════════════════════════════════════════════════════

def _pairs_frame() -> pd.DataFrame:
    return _frame({A: 0.002, "SAME": 0.003, "OTHER": 0.006, "FAR": 0.02}, seed=11)


def test_precomputed_chart_with_readjusted_history_is_not_served(monkeypatch):
    frame = _pairs_frame()
    pre = pairs_auto_detail(A, frame, ["SAME", "OTHER", "FAR"], top_n=3,
                            sectors={A: "Technology", "SAME": "Technology"})
    db = {"frame": frame}
    monkeypatch.setattr(sig, "get_close_df", lambda tickers, **k: db["frame"][[t for t in tickers if t in db["frame"]]])
    assert sig._pairs_tail_observed(A, pre) is True
    # 배당 뒤 5년치 교체 — 30일 전까지 ×0.9, 마지막 종가는 그대로
    f = frame.copy()
    f.loc[f.index[:-30], "SAME"] = (f.loc[f.index[:-30], "SAME"] * 0.9).round(2)
    db["frame"] = f
    assert pre["charts"]["SAME"][-1]["b"] == f["SAME"].iloc[-1], "시나리오: 끝점은 그대로"
    assert sig._pairs_tail_observed(A, pre) is False, "지난 종가가 바뀌었는데 끝점만 보고 '최신' 이라 했다"


def test_history_check_ignores_points_before_the_observation_window(monkeypatch):
    """관측 창(2년)의 시작은 하루씩 움직인다 — 창 앞의 점이 없다고 '바뀌었다' 고 하지 않는다."""
    frame = _pairs_frame()
    pre = pairs_auto_detail(A, frame, ["SAME", "OTHER"], top_n=2)
    monkeypatch.setattr(sig, "get_close_df", lambda tickers, **k: frame.iloc[40:][[t for t in tickers if t in frame]])
    assert sig._pairs_tail_observed(A, pre) is True


# ══════════════════════════════════════════════════════════════════════════════
# 4. 기술 차트 — 뒤처진 동안 다시 받는 것을 인스턴스끼리 나눈다
# ══════════════════════════════════════════════════════════════════════════════

def _ohlc(end: str, n: int = 120) -> pd.DataFrame:
    idx = pd.bdate_range(end=end, periods=n)
    c = pd.Series(np.linspace(180_000, 190_000, n), index=idx)
    return pd.DataFrame({"Open": c, "High": c + 500, "Low": c - 500, "Close": c, "Volume": 1e6})


def test_behind_refetch_is_shared_between_instances(cache, monkeypatch):
    T = "005930.KS"
    old = _ohlc("2026-11-23")
    cache["store"][sig._ohlc_db_key(T)] = [
        {"date": d.strftime("%Y-%m-%d"), "Open": r.Open, "High": r.High, "Low": r.Low, "Close": r.Close}
        for d, r in old.iterrows()]
    monkeypatch.setattr(md, "last_session_for", lambda t: date(2026, 11, 24))
    fetched: list = []
    # 출처에도 아직 11-24 가 없다 + 확정 전 11-25 장중 봉이 끼어 있다
    feed = pd.concat([old, _ohlc("2026-11-25", 1)])
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: fetched.append(t) or feed)

    df, behind = sig._fetch_ohlc_settled(T)
    assert behind is True and df.index.max() == pd.Timestamp("2026-11-23")
    md._cache.clear()                                    # 다른 인스턴스 (메모리 없음)
    df2, behind2 = sig._fetch_ohlc_settled(T)
    assert behind2 is True and df2.index.max() == pd.Timestamp("2026-11-23")
    assert fetched == [T], f"뒤처진 동안 인스턴스마다 출처를 다시 불렀다 ({len(fetched)}번)"

    shared = [v for k, v in cache["store"].items() if k.startswith("ohlc_df:refetch:")]
    assert shared, "다시 받은 결과를 공용 캐시에 두지 않았다"
    assert max(shared[0]["index"]) == "2026-11-23", "확정 전 봉(11-25)을 공용 캐시에 넣었다 (§2.6)"
    assert all(k.split(":", 1)[0] == "ohlc_df" for k in cache["store"] if "refetch" in k), \
        "만료 행 정리(OTHER_CACHE_PREFIXES 의 ohlc_df)에 걸리는 첫 마디여야 한다"
    assert cache["store"][sig._ohlc_db_key(T)][-1]["date"] == "2026-11-23", "새 세션 없이 12시간 캐시를 덮었다"


def test_next_settled_session_is_fetched_fresh(cache, monkeypatch):
    """키에 마지막 확정 세션이 들어간다 — 새 세션이 확정되면 나눠 둔 옛 결과를 쓰지 않는다."""
    T = "005930.KS"
    session = {"d": date(2026, 11, 24)}
    monkeypatch.setattr(md, "last_session_for", lambda t: session["d"])
    feeds = [_ohlc("2026-11-23"), _ohlc("2026-11-25")]
    fetched: list = []
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: fetched.append(t) or feeds[len(fetched) - 1])
    cache["store"][sig._ohlc_db_key(T)] = [
        {"date": d.strftime("%Y-%m-%d"), "Open": r.Open, "High": r.High, "Low": r.Low, "Close": r.Close}
        for d, r in _ohlc("2026-11-23").iterrows()]
    sig._fetch_ohlc_settled(T)
    md._cache.clear()
    session["d"] = date(2026, 11, 25)
    df, behind = sig._fetch_ohlc_settled(T)
    assert len(fetched) == 2 and behind is False and df.index.max() == pd.Timestamp("2026-11-25")


def test_unjudged_cutoff_is_not_shared(cache, monkeypatch):
    """확정 세션을 판정하지 못하면 봉을 거르지 못한다 — 그 프레임은 나누지 않는다 (§2.3·§2.6)."""
    T = "005930.KS"
    monkeypatch.setattr(md, "last_session_for", lambda t: (_ for _ in ()).throw(RuntimeError("calendar")))
    monkeypatch.setattr(md, "unadjusted_ohlcv", lambda t, start, end=None: _ohlc("2026-11-25"))
    df, _ = sig._fetch_ohlc_settled(T)
    assert df is not None
    assert not [k for k in cache["store"] if k.startswith("ohlc_df:")], cache["store"].keys()


# ══════════════════════════════════════════════════════════════════════════════
# 검토 2026-11-30 (verify2c) 후속
# ══════════════════════════════════════════════════════════════════════════════

def test_kr_bulk_table_beats_old_yahoo_single_lookups(monkeypatch):
    """한국은 네이버 일괄 표가 이긴다 — 7일 남은 야후 단건 값이 SK스퀘어를 금융으로 덮어
    SK하이닉스와 다른 섹터가 됐다 (repro_overlay.py). 단건 값은 표에 없는 종목만 채운다."""
    nav = {"000660.KS": "Technology", "402340.KS": "Technology"}
    monkeypatch.setattr(sl, "sector_map", lambda tickers, market, max_fetch=0: {t: nav[t] for t in tickers if t in nav})
    yahoo = {"sector_info::402340.KS": ("Financial Services", 3600.0),
             "sector_info::NEW.KQ": ("Healthcare", 3600.0)}
    monkeypatch.setattr(mc, "get_common_entries", lambda keys: {k: yahoo[k] for k in keys if k in yahoo})
    out = ts.pair_sectors(["000660.KS", "402340.KS", "NEW.KQ"], "KR")
    assert out["402340.KS"] == "Technology", "야후 단건 값이 네이버 일괄 표를 덮었다"
    assert ts.sector_key(out["000660.KS"]) == ts.sector_key(out["402340.KS"])
    assert out["NEW.KQ"] == "Healthcare", "표에 없는 종목은 단건 값으로 채워야 한다"


def test_us_badge_cache_still_wins_over_the_wiki_table(monkeypatch):
    """미국은 예전 그대로 — 배지(야후·FMP 원문)와 같은 값을 쓴다 (sector_key 로 같은 체계다)."""
    monkeypatch.setattr(sl, "sector_map", lambda tickers, market, max_fetch=0: {"AMZN": "Consumer Discretionary"})
    monkeypatch.setattr(mc, "get_common_entries",
                        lambda keys: {"sector_info::AMZN": ("Consumer Cyclical", 3600.0)})
    assert ts.pair_sectors(["AMZN"], "US") == {"AMZN": "Consumer Cyclical"}


def test_request_path_does_not_call_wikipedia(cache, monkeypatch):
    """요청 경로(max_fetch=0)에서 미국 표가 비면 위키피디아를 불렀다 — 실패하면 요청마다 최대 10초 (repro.py B)."""
    n = {"wiki": 0}
    monkeypatch.setattr(sl, "_seed_us_from_wikipedia", lambda: n.__setitem__("wiki", n["wiki"] + 1) or {})
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: None)
    for _ in range(3):
        assert sl.sector_map(["KO", "PEP"], "US", max_fetch=0) == {}
    assert n["wiki"] == 0
    monkeypatch.setattr(sl, "_seed_us_from_wikipedia", lambda: {"KO": "Consumer Staples"})
    assert sl.sector_map(["KO"], "US", max_fetch=5) == {"KO": "Consumer Staples"}     # 수집기 경로는 채운다


def test_full_table_ttl_is_renewed_by_the_collector(cache, monkeypatch):
    """바뀔 때만 쓰면 다 찬 표(미국)는 30일 뒤 조용히 사라졌다."""
    key = "ticker_sectors:US"
    cache["store"][key] = {"KO": "Consumer Staples"}
    remaining = {"v": sl._CACHE_TTL * 0.9}
    monkeypatch.setattr(mc, "get_common_entries",
                        lambda keys: {k: (cache["store"][k], remaining["v"]) for k in keys if k in cache["store"]})
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: None)
    cache["ttls"].clear()
    sl.sector_map(["KO"], "US", max_fetch=5)
    assert key not in cache["ttls"], "수명이 넉넉한데 다시 썼다"
    remaining["v"] = sl._CACHE_TTL * 0.3
    sl.sector_map(["KO"], "US", max_fetch=0)
    assert key not in cache["ttls"], "요청 경로가 표를 다시 썼다"
    sl.sector_map(["KO"], "US", max_fetch=5)
    assert cache["ttls"].get(key) == sl._CACHE_TTL, "수명이 절반 넘게 지났는데 수집기가 밀지 않았다"


def test_ticker_overrides_are_valid_sector_names():
    """KSIC 접기가 GICS 와 어긋나는 개별 종목은 보정 표가 덮는다 (지주사 SK㈜ → 산업재 등)."""
    assert {sl._KR_TICKER_OVERRIDE[c] for c in ("140410", "048410")} == {"Healthcare"}
    assert sl._KR_TICKER_OVERRIDE["298020"] == "Materials"
    assert all(sl.normalize_sector(v) == v for v in sl._KR_TICKER_OVERRIDE.values())


def test_kr_table_key_moved_past_the_naver_mapping():
    """출처를 바꿨으니 한국 표의 판을 올린다 — 배포 직후 옛 네이버 접기(30일)를 읽지 않게. 미국 표는 그대로."""
    assert sl._cache_key("KR") == "ticker_sectors:v3:KR"
    assert sl._cache_key("US") == "ticker_sectors:US"


# ── 2026-12-08 라이브 대조 뒤 (DART 업종 vs 네이버, GICS 기준) ──────────────────────

def test_financial_holding_companies_are_financials_by_name(cache, dart, monkeypatch):
    """금융지주회사법상 금융지주는 상호에 '금융지주' 를 쓴다 — 지주회사 코드(64992·649)라도 이름이 금융지주면 Financials.
    사업지주(LG)는 정하지 않고 단건 조회(야후)로 간다."""
    one: list = []
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: one.append(t) or None)
    dart["codes"].update({"086790": "C1", "003550": "C2", "999990": "C3", "175330": "C4"})
    dart["induty"].update({"C1": "64992", "C2": "64992", "C3": "649", "C4": "649"})
    dart["names"].update({"C1": ("하나금융지주", "Hana Financial Group Inc."), "C2": ("LG", "LG Corp."),
                          "C3": ("가나지주", "GANA FINANCIAL GROUP CO., LTD"), "C4": ("JB금융지주", "")})
    got = sl.sector_map(["086790.KS", "003550.KS", "999990.KS", "175330.KS"], "KR", max_fetch=10)
    assert got == {"086790.KS": "Financials", "999990.KS": "Financials", "175330.KS": "Financials"}
    assert one == ["003550.KS"], "사업지주는 야후 단건 조회로"
    assert cache["store"][sl._DART_TABLE_KEY]["003550.KS"]["why"] == "deliberate_none"


def test_three_digit_codes_that_straddle_sectors_go_to_the_single_lookup(cache, dart, monkeypatch):
    """'292'(특수 목적용 기계)는 반도체 장비(2927)를 품는다 — 3자리만 오면 정하지 않고 야후가 채운다."""
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: {"042700.KQ": "Technology"}.get(t))
    dart["codes"].update({"042700": "D1", "240810": "D2", "012450": "D3"})
    dart["induty"].update({"D1": "292", "D2": "29271", "D3": "29241"})
    got = sl.sector_map(["042700.KQ", "240810.KQ", "012450.KS"], "KR", max_fetch=10)
    assert got == {"042700.KQ": "Technology", "240810.KQ": "Technology", "012450.KS": "Industrials"}


def test_table_rows_are_refolded_with_the_current_ksic_table(cache, monkeypatch):
    """표를 고치면 30일 재조회를 기다리지 않는다 — 저장된 행의 sector 가 아니라 induty 로 다시 접는다."""
    import time
    cache["store"][sl._DART_TABLE_KEY] = {
        "042700.KQ": {"induty": "292", "sector": "Industrials", "at": time.time(), "why": None},
        "005930.KS": {"induty": "264", "sector": "Technology", "at": time.time(), "why": None},
        "066570.KS": {"induty": "264", "sector": "Technology", "at": time.time(), "why": None}}
    got = sl._bulk_sectors("KR", may_fetch=False)
    assert got == {"005930.KS": "Technology", "066570.KS": "Consumer Discretionary"},         "옛 접기(292 → Industrials)가 남았거나 LG전자 개별 지정이 빠졌다"


def test_hanwha_systems_is_industrials_by_override(cache, monkeypatch):
    """한화시스템은 방산 전자 — GICS 항공우주·방위(Industrials). 업종 코드가 IT 쪽이어도 개별 지정이 이긴다 (2026-12-09)."""
    import time
    cache["store"][sl._DART_TABLE_KEY] = {
        "272210.KS": {"induty": "264", "sector": "Technology", "at": time.time(), "why": None}}
    assert sl._bulk_sectors("KR", may_fetch=False) == {"272210.KS": "Industrials"}
