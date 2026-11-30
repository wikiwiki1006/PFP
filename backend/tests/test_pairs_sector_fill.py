"""
페어 섹터 — '모름' 과 '다른 섹터' 를 가르고, 섹터 표가 실제로 차게 한다 (batch2c pairs-sector).

  1. 한국 페어 설명이 후보의 섹터가 **모를 뿐**인데 '같은 섹터에서 조건을 만족하는 종목이 없다' 고
     단정했다. 섹터 표는 수집 주기마다 20종목씩만 찼다 (yfinance `.info`). → `sector_basis` 가 모르는
     후보를 따로 세고(unknown_available · unknown_filled, 결과 판 v3), 한국 섹터는 네이버 업종으로
     상장 전체를 한 번에 채운다 (`sector_lookup._seed_kr_from_naver`, shared_cache 7일).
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


# ── 한국 섹터: 네이버 업종 일괄 ───────────────────────────────────────────────

def _naver_fake(pages_by_pass: list, total: int, calls: list):
    """업종 1(반도체) 의 쪽을 훑을 때마다 다른 순서(장중 등락률 순)를 준다."""
    state = {"pass": 0}

    def fake(sess, url, params):
        calls.append((url, dict(params)))
        if url == sl._NAVER_INDUSTRY_API:
            return {"totalCount": 3,
                    "groups": [{"no": 1, "name": "반도체와반도체장비", "totalCount": total},
                               {"no": 25, "name": "기타", "totalCount": 9999},
                               {"no": 7, "name": "은행", "totalCount": 1}]}
        if url.endswith("/7"):
            return {"totalCount": 1, "stocks": [
                {"itemCode": "105560", "stockEndType": "stock", "stockExchangeType": {"code": "KS"}}]}
        assert url.endswith("/1"), url
        page = params["page"]
        cur = pages_by_pass[min(state["pass"], len(pages_by_pass) - 1)]
        rows = cur[page - 1] if page - 1 < len(cur) else []
        if page == len(cur):
            state["pass"] += 1
        return {"totalCount": total, "stocks": rows}
    return fake


def _row(code, ex="KS", end="stock"):
    return {"itemCode": code, "stockEndType": end, "stockExchangeType": {"code": ex}}


def test_naver_seed_reads_again_until_every_member_is_seen(monkeypatch):
    """업종 목록은 등락률 순이고 정렬 인자를 받지 않는다 — 장중엔 쪽을 넘기는 사이 순위가 움직여
    한 종목이 두 쪽에 다 나오거나 어디에도 안 나온다 (2026-11-30 실측: 삼성전자가 빠졌다)."""
    monkeypatch.setattr(sl, "_NAVER_PAGE", 2)
    pass1 = [[_row("000660"), _row("005930")], [_row("000660"), _row("091990", "KQ")]]   # 042700 빠짐
    pass2 = [[_row("042700"), _row("005930")], [_row("000660"), _row("091990", "KQ")]]
    calls: list = []
    monkeypatch.setattr(sl, "_naver_json", _naver_fake([pass1, pass2], total=4, calls=calls))
    out, complete = sl._seed_kr_from_naver()
    assert complete is True
    assert out == {"000660.KS": "Technology", "005930.KS": "Technology", "042700.KS": "Technology",
                   "091990.KQ": "Technology", "105560.KS": "Financials"}
    assert not any(u.endswith("/25") for u, _ in calls), "'기타'(섹터 아님)를 받았다"


def test_naver_seed_says_incomplete_when_members_never_show(monkeypatch, caplog):
    monkeypatch.setattr(sl, "_NAVER_PAGE", 2)
    stuck = [[_row("000660"), _row("005930")], [_row("000660"), _row("123456", end="etf")]]
    monkeypatch.setattr(sl, "_naver_json", _naver_fake([stuck], total=5, calls=[]))
    out, complete = sl._seed_kr_from_naver()
    assert complete is False
    assert "123456.KS" not in out, "보통주가 아닌 행(ETF)에 섹터를 붙였다"
    assert "다 모으지 못했다" in caplog.text


def test_kr_sector_map_fills_the_whole_universe_from_the_bulk_source(cache, monkeypatch):
    calls = {"bulk": 0, "one": []}

    def bulk(market):
        calls["bulk"] += 1
        return {"005930.KS": "Technology", "000660.KS": "Technology", "105560.KS": "Financials"}, True
    monkeypatch.setattr(sl, "_seed_bulk", bulk, raising=False)
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: calls["one"].append(t) or None)
    uni = ["005930.KS", "000660.KS", "105560.KS", "999999.KQ"]
    got = sl.sector_map(uni, "KR", max_fetch=20)
    assert got == {"005930.KS": "Technology", "000660.KS": "Technology", "105560.KS": "Financials"}
    assert calls["one"] == ["999999.KQ"], "일괄 출처에 있는 종목까지 하나씩 조회했다"
    assert cache["ttls"][sl._SEED_KEY.format(market="KR")] == sl._SEED_TTL
    # 다른 인스턴스(메모리 없음)도 일괄 출처를 다시 부르지 않는다 — 공용 캐시를 읽는다
    md._cache.clear()
    cache["store"].pop("ticker_sectors:KR")
    assert sl.sector_map(uni, "KR", max_fetch=20)["005930.KS"] == "Technology"
    assert calls["bulk"] == 1


def test_partial_bulk_is_kept_only_briefly(cache, monkeypatch):
    monkeypatch.setattr(sl, "_seed_bulk", lambda m: ({"005930.KS": "Technology"}, False), raising=False)
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: None)
    sl.sector_map(["005930.KS"], "KR", max_fetch=5)
    assert cache["ttls"][sl._SEED_KEY.format(market="KR")] == sl._SEED_RETRY_TTL


def test_request_path_never_calls_the_bulk_source(cache, monkeypatch):
    """요청 경로(max_fetch=0)는 받아 둔 것만 — 일괄 출처(~90요청)는 수집기 몫이다."""
    monkeypatch.setattr(sl, "_seed_bulk",
                        lambda m: (_ for _ in ()).throw(AssertionError("요청 경로가 일괄 출처를 불렀다")),
                        raising=False)
    assert sl.sector_map(["005930.KS"], "KR", max_fetch=0) == {}
    cache["store"][sl._SEED_KEY.format(market="KR")] = {"sectors": {"005930.KS": "Technology"}, "complete": True}
    assert sl.sector_map(["005930.KS"], "KR", max_fetch=0) == {"005930.KS": "Technology"}


# ══════════════════════════════════════════════════════════════════════════════
# 2. 못 찾은 종목이 진행을 막지 않는다
# ══════════════════════════════════════════════════════════════════════════════

def test_failed_lookups_do_not_block_the_rest_of_the_universe(cache, monkeypatch):
    """검토 재현: 앞쪽 20종목이 섹터를 못 받으면 매번 같은 20개를 조회하고 표가 안 자랐다."""
    monkeypatch.setattr(sl, "_seed_bulk", lambda m: None, raising=False)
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
    monkeypatch.setattr(sl, "_seed_bulk", lambda m: None, raising=False)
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


def test_missing_total_count_is_not_called_complete(monkeypatch, caplog):
    """totalCount 가 없으면 0 으로 읽어 첫 쪽(100개)만 받고 '빠짐없이' 라고 했다 (repro.py A) —
    반도체 175 · 제약 174 의 절반이 7일 동안 빠진다."""
    rows = [{"itemCode": f"{i:06d}", "stockEndType": "stock", "stockExchangeType": {"code": "KS"}}
            for i in range(175)]

    def fake(sess, url, params):
        p = params["page"]
        return {"stocks": rows[(p - 1) * 100:p * 100]}              # totalCount 없음
    monkeypatch.setattr(sl, "_naver_json", fake)
    codes, ok = sl._naver_industry_codes(None, 278, "반도체와반도체장비")
    assert len(codes) == 175, "짧은 쪽이 올 때까지 넘기지 않았다"
    assert ok is False, "전체 수를 모르는데 '빠짐없이' 라고 했다"
    assert "totalCount" in caplog.text


def test_industry_list_is_checked_against_its_own_count(monkeypatch):
    def fake(sess, url, params):
        if url == sl._NAVER_INDUSTRY_API:
            return {"totalCount": 80, "groups": [{"no": 7, "name": "은행", "totalCount": 1}]}   # 79개가 빠졌다
        return {"totalCount": 1, "stocks": [_row("105560")]}
    monkeypatch.setattr(sl, "_naver_json", fake)
    out, complete = sl._seed_kr_from_naver()
    assert out == {"105560.KS": "Financials"} and complete is False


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


def test_energy_equipment_and_ticker_overrides(monkeypatch):
    """한국 '에너지장비및서비스' 는 풍력·태양광·연료전지 설비 — GICS 산업재. 업종이 어긋나는 개별 종목은
    보정 표가 덮는다 (지주사 SK㈜ → 산업재 등)."""
    def fake(sess, url, params):
        if url == sl._NAVER_INDUSTRY_API:
            return {"totalCount": 2, "groups": [{"no": 295, "name": "에너지장비및서비스", "totalCount": 2},
                                                {"no": 272, "name": "화학", "totalCount": 1}]}
        if url.endswith("/295"):
            return {"totalCount": 2, "stocks": [_row("112610"), _row("336260")]}     # 씨에스윈드 · 두산퓨얼셀
        return {"totalCount": 1, "stocks": [_row("034730")]}                     # SK㈜ (다른 업종으로 들어왔다고 치자)
    monkeypatch.setattr(sl, "_naver_json", fake)
    out, complete = sl._seed_kr_from_naver()
    assert complete is True
    assert out["112610.KS"] == "Industrials" and out["336260.KS"] == "Industrials"
    assert out["034730.KS"] == "Industrials", "개별 종목 보정이 업종 접기 뒤에 적용되지 않았다"
    assert {sl._NAVER_TICKER_OVERRIDE[c] for c in ("140410", "048410")} == {"Healthcare"}
    assert sl._NAVER_TICKER_OVERRIDE["298020"] == "Materials"
    assert all(sl.normalize_sector(v) == v for v in sl._NAVER_TICKER_OVERRIDE.values())


def test_seed_key_moved_past_the_first_mapping():
    """접기를 고쳤으니 판을 올린다 — 배포 직후 옛 접기(7일)를 읽지 않게."""
    assert sl._SEED_KEY.format(market="KR") != "ticker_sectors_seed:KR"
