"""
매매 타이밍 화면 운영 QA (2026-11-30) 후속 — 옛 코드에서 실패하는 검사.

  1. 수집기 유니버스 밖 한국 ETF(069500.KS 등)의 신호 점수 기준일이 11-24 에 묶였다 — 종가는 11-27
     인데 거래량은 11-24 (요청 경로의 갱신이 종가만 받았다). 거래량이 뒤처지면 요청 경로가 거래량까지
     받는다 (확정 세션 규칙 · shared_cache 로 한 번만 · 기록은 save_prices_to_db 한 곳)
  2. 페어 결과 메모리 캐시(10분)가 프레임 갱신 뒤에도 옛 결과를 냈다 — 프레임 캐시와 같이 지운다
  3. 한국 ETF·지수 검색 ('069500' · 'KODEX 200' · '코스피') · 못 푼 입력은 '찾지 못했다' (시장 탓 아님)
  4. 한국 종목 국면 '5년' 이 실제로는 2년치 — yfinance 로 얕게 쌓인 종목은 5년을 받고, 응답이 실제
     시작일을 밝힌다
  5. BTC-USD 국면이 주말 봉을 버리고 금요일에서 끝나도 '최신' 이었다
  6. 미국 조기 폐장일(반일장) 스캔이 반일 거래량을 하루 평균과 비교해 '거래량 조건 완화' 로 떨어졌다

네트워크·DB 없이 잰다 (시계·캘린더·출처·DB 함수는 대역).
"""
from __future__ import annotations

import types
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException

from backend.db import market_cache as mc
from backend.routers import signals as sig
from backend.services import korea_universe as ku
from backend.services import market_calendar as mcal
from backend.services import market_data as md
from backend.services import price_source
from backend.services.trading_signals import sma_macd_rsi_scan

# conftest 가 테스트마다 ETF 목록 받기(공공데이터포털)를 막는다 — 파싱을 재는 시험은 원래 함수를 여기서 잡아 둔다.
_REAL_ETF_FETCH = ku.fetch_etf_etn_listing

# 2026-11-30 (월) 10:00 KST — 한국 마지막 확정 세션은 11-27 (금). 오늘도 캘린더에 있다 (§2.5).
NOW_KST = datetime(2026, 11, 30, 10, 0, tzinfo=mcal.KST)
KRX_DAYS = frozenset(d.date() for d in pd.bdate_range("2021-06-01", "2026-11-30"))


@pytest.fixture(autouse=True)
def env(monkeypatch):
    md._cache.clear()
    monkeypatch.setattr(mcal, "now_kst", lambda: NOW_KST)
    monkeypatch.setattr(mcal, "now_et", lambda: NOW_KST.astimezone(mcal.ET))
    monkeypatch.setattr(mcal, "_krx_trading_days", lambda: KRX_DAYS)
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    yield
    md._cache.clear()


def _bdays(end: str, n: int) -> pd.DatetimeIndex:
    return pd.bdate_range(end=end, periods=n)


def _walk(idx, start=10_000.0, seed=5) -> pd.Series:
    rng = np.random.default_rng(seed)
    return pd.Series(start + np.cumsum(rng.normal(0, start * 0.01, len(idx))), index=idx)


# ══════════════════════════════════════════════════════════════════════════════
# 1. 거래량만 뒤처진 종목 — 요청 경로가 거래량까지 받는다
# ══════════════════════════════════════════════════════════════════════════════

ETF = "069500.KS"


@pytest.fixture
def volume_db(monkeypatch):
    """거래량이 11-24 에서 멈춘 DB. refresh_prices 가 거래량과 함께 받으면 11-27 까지 찬다."""
    # written 은 출처가 '새 세션을 줬는지' 와 무관하게 늘 크다 — save_prices_to_db 는 겹쳐 받은 지난 행까지
    # upsert 한 모든 행 수를 돌려준다. 새 세션이 실제로 왔는지는 arrives 가 정한다.
    state = {"vol_end": "2026-11-24", "calls": [], "written": 480, "arrives": True}
    closes = _walk(_bdays("2026-11-27", 300), 80_000.0)

    def get_volume(tickers, period="1y"):
        idx = _bdays(state["vol_end"], 297 if state["vol_end"] == "2026-11-24" else 300)
        return pd.DataFrame({ETF: pd.Series(1e6, index=idx)})

    def last_days(tickers):
        return {t: (date.fromisoformat(state["vol_end"]) if t == ETF else None) for t in tickers}

    def fake_refresh(tickers, period="2y", *, with_volume=True, inter_batch_sleep=0.0):
        state["calls"].append((list(tickers), with_volume))
        if with_volume and state["arrives"]:
            state["vol_end"] = "2026-11-27"
        return {"written": state["written"], "fetched": len(tickers), "replaced": [], "failed": {}}

    monkeypatch.setattr(mc, "get_volume_from_db", get_volume)
    monkeypatch.setattr(md, "_last_volume_days", last_days)
    monkeypatch.setattr(mc, "get_price_bounds",
                        lambda tickers, recent_days=20: {t: {"first": date(2024, 9, 3)} for t in tickers})
    monkeypatch.setattr(price_source, "refresh_prices", fake_refresh)
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: {"as_of": "2026-11-27", "scores": {}})
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: pd.DataFrame({ETF: closes}))
    return state


def test_score_outside_universe_refreshes_stale_volume(volume_db):
    out = sig.signal_score(ticker=ETF, market="KR", _quota=None)
    assert out["basis"] == "on_demand"
    assert (out["as_of"], out["behind"]) == ("2026-11-27", False), (
        "거래량이 11-24 에서 멈춘 채로 점수 기준일이 11-24 에 묶였다 — 종가는 11-27 이 있다")
    assert volume_db["calls"] == [([ETF], True)], "거래량을 받지 않았다 (with_volume)"


def test_volume_refresh_is_once_per_session_even_if_source_has_nothing(volume_db):
    volume_db["arrives"] = False                # 야후에 아직 그 세션이 없다 (지난 행만 다시 upsert)
    first = sig.signal_score(ticker=ETF, market="KR", _quota=None)
    assert first["as_of"] == "2026-11-24" and first["behind"] is True      # 정직한 표지
    md._cache.pop(f"signal_score_volume::{ETF}", None)
    sig.signal_score(ticker=ETF, market="KR", _quota=None)
    assert len(volume_db["calls"]) == 1, "같은 세션의 거래량을 요청마다 다시 받았다"


def test_cache_hit_is_not_reported_as_refreshed(volume_db):
    """같은 세션의 두 번째 요청은 출처를 부르지 않고, 캐시도 비우지 않는다 (2026-11-30 검증 — 캐시 히트가
    '갱신' 으로 보고돼 요청마다 종가 프레임 캐시를 비우고 세대 번호를 올렸다)."""
    volume_db["arrives"] = False
    assert md.refresh_stale_volume([ETF]) == []
    md._cache_put("frame_probe", "F")
    md._remember_close_key("frame_probe", [ETF])
    g0 = md._prices_written_gen
    for _ in range(5):
        assert md.refresh_stale_volume([ETF]) == []
    assert len(volume_db["calls"]) == 1
    assert md._prices_written_gen == g0 and md._cache_get("frame_probe", 999) == "F"


def test_missing_session_is_retried_after_the_short_ttl(volume_db):
    volume_db["arrives"] = False
    md.refresh_stale_volume([ETF])
    hit = [v for k, v in md._cache.items() if k.startswith("shared:volume_refresh:") and ETF in k]
    assert hit and hit[0][2] == md._VOLUME_REFRESH_EMPTY_TTL, (
        "기대 세션이 아직 없는데 지난 행 upsert 수(written)만 보고 6시간을 박았다")
    volume_db["arrives"] = True
    md._cache.clear()                                   # 30분이 지났다
    assert md.refresh_stale_volume([ETF]) == [ETF]
    hit = [v for k, v in md._cache.items() if k.startswith("shared:volume_refresh:") and ETF in k]
    assert hit[0][2] == md._VOLUME_REFRESH_TTL


@pytest.mark.parametrize("t", ["^TNX", "^IRX", "^KS11", "USDKRW=X", "CL=F", "BTC-USD", "7203.T"])
def test_series_without_volume_are_not_refetched(volume_db, monkeypatch, t):
    monkeypatch.setattr(md, "_last_volume_days", lambda ts: {x: None for x in ts})
    g0 = md._prices_written_gen
    for _ in range(3):
        assert md.refresh_stale_volume([t]) == []
    assert volume_db["calls"] == [] and md._prices_written_gen == g0


def test_short_listing_with_current_volume_is_fresh(volume_db, monkeypatch):
    """상장 220일이 안 된 종목 — 행 수는 모자라도 마지막 세션의 거래량이 있으면 받지 않는다."""
    from backend.db import market_cache
    monkeypatch.setattr(market_cache, "get_volume_stale_tickers",
                        lambda ts, **k: (_ for _ in ()).throw(AssertionError("행 수로 판정했다")))
    volume_db["vol_end"] = "2026-11-27"
    assert md.refresh_stale_volume([ETF]) == [] and volume_db["calls"] == []


def test_last_volume_days_reads_the_last_volume(monkeypatch):
    from backend import db as _db
    monkeypatch.setattr(_db, "is_available", lambda: True)
    monkeypatch.setattr(mc, "get_volume_from_db", lambda ts, period="1y": pd.DataFrame(
        {ETF: [1.0, 2.0, None]}, index=pd.to_datetime(["2026-11-24", "2026-11-25", "2026-11-26"])))
    assert md._last_volume_days([ETF, "000660.KS"]) == {ETF: date(2026, 11, 25), "000660.KS": None}
    monkeypatch.setattr(_db, "is_available", lambda: False)
    assert md._last_volume_days([ETF]) is None


def test_fresh_volume_is_not_refetched(volume_db):
    volume_db["vol_end"] = "2026-11-27"
    sig.signal_score(ticker=ETF, market="KR", _quota=None)
    assert volume_db["calls"] == []


def test_request_path_close_refreshes_carry_volume(monkeypatch):
    calls = []
    monkeypatch.setattr(price_source, "refresh_prices",
                        lambda tickers, **kw: calls.append(kw.get("with_volume")) or {"written": 0})
    monkeypatch.setattr(md, "_sync_inflight", {})
    monkeypatch.setattr(md, "_recently_unfetchable", lambda t: set())
    md._sync_refresh(["QAZWSX1"], "1y")

    class _Now:
        def __init__(self, target, daemon=None):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(md, "threading", types.SimpleNamespace(Thread=_Now))
    monkeypatch.setattr(md, "_bg_last_attempt", {})
    md._bg_refresh_tickers(["QAZWSX2"], "1y")
    assert calls == [True, True], "요청 경로의 갱신이 종가만 받아 거래량이 뒤처진 채 남는다"


# ══════════════════════════════════════════════════════════════════════════════
# 2. 페어 결과 캐시는 프레임 캐시와 같이 지워진다
# ══════════════════════════════════════════════════════════════════════════════

def test_pairs_result_cache_is_cleared_with_the_frame(monkeypatch):
    frame = {"end": "2026-11-25"}

    def close_df(tickers, **kw):
        idx = _bdays(frame["end"], 300)
        return pd.DataFrame({t: _walk(idx, 50.0 + i, seed=i) for i, t in enumerate(tickers)})

    def detail(ticker, df, candidates, **kw):
        last = df.index.max().strftime("%Y-%m-%d")
        return {"best": {"ticker": "PEP", "correlation": 0.9},
                "matches": [{"ticker": "PEP", "correlation": 0.9, "sector": "Consumer Defensive",
                             "same_sector": True}],
                "chart": [{"date": last, "a": 1.0, "b": 1.0, "spread": 0.0}]}

    monkeypatch.setattr(sig, "_universe_for", lambda m: ["KO", "PEP", "PG"])
    monkeypatch.setattr(sig, "pair_sectors", lambda ts, m: {t: "Consumer Defensive" for t in ts})
    monkeypatch.setattr(sig, "get_common", lambda key: "Consumer Defensive" if key.startswith("sector_info") else None)
    monkeypatch.setattr(sig, "get_close_df", close_df)
    monkeypatch.setattr(sig, "pairs_auto_detail", detail)

    # 11-30 10:00 KST = 11-29 20:00 ET → 미국 마지막 확정 세션 11-27
    a = sig.pairs_auto(ticker="KO", threshold_pct=4.0, top_n=5, market="US", _quota=None)
    assert a["chart"][-1]["date"] == "2026-11-25" and a["behind"] is True
    frame["end"] = "2026-11-27"                         # 백그라운드 갱신이 11-27 을 썼다
    md._note_prices_written(["PEP"])
    b = sig.pairs_auto(ticker="KO", threshold_pct=4.0, top_n=5, market="US", _quota=None)
    assert b["chart"][-1]["date"] == "2026-11-27", "프레임이 갱신됐는데 10분짜리 옛 페어 결과가 나갔다"
    assert b["behind"] is False


# ══════════════════════════════════════════════════════════════════════════════
# 3. 한국 ETF·지수 검색 · 못 푼 입력의 문장
# ══════════════════════════════════════════════════════════════════════════════

ETF_ROWS = [{"ticker": "069500.KS", "name": "KODEX 200", "kind": "etf"},
            {"ticker": "229200.KS", "name": "KODEX 코스닥150", "kind": "etf"},
            {"ticker": "102110.KS", "name": "TIGER 200", "kind": "etf"}]


@pytest.fixture
def kr_lists(monkeypatch):
    monkeypatch.setattr(ku, "get_listed_all", lambda refresh=False: [
        {"ticker": "005930.KS", "name": "삼성전자"}, {"ticker": "000660.KS", "name": "SK하이닉스"}])
    monkeypatch.setattr(ku, "name_map", lambda: {"005930.KS": "삼성전자", "000660.KS": "SK하이닉스"})
    monkeypatch.setattr(ku, "get_scan_universe", lambda: ["005930.KS", "000660.KS"])
    monkeypatch.setattr(ku, "etf_listing", lambda fetch=True: list(ETF_ROWS))


def test_kr_search_finds_etfs_by_code_and_name(kr_lists):
    assert ku.search_listed("069500")[0] == {"ticker": "069500.KS", "name": "KODEX 200"}
    assert ku.search_listed("KODEX 200")[0] == {"ticker": "069500.KS", "name": "KODEX 200"}
    # 브랜드로 치면 순자산이 큰 것부터
    assert [r["ticker"] for r in ku.search_listed("KODEX")] == ["069500.KS", "229200.KS"]


def test_kr_search_finds_indices_by_korean_name(kr_lists):
    assert ku.search_listed("코스피", include_index=True)[0] == {"ticker": "^KS11", "name": "코스피"}
    assert ku.search_listed("코스닥", include_index=True)[0] == {"ticker": "^KQ11", "name": "코스닥"}
    assert ku.search_listed("kospi", include_index=True)[0]["ticker"] == "^KS11"


def test_kr_search_leaves_indices_out_by_default(kr_lists):
    """포트폴리오·최적화 칸(기본 검색)에는 지수가 나오지 않는다 — '코스피' 가 ^KS11 로 풀려 최적화에
    들어갔다 (2026-11-30 검증). 국면·종목 상세만 `indices=true` 로 켠다."""
    assert all(not r["ticker"].startswith("^") for r in ku.search_listed("코스피"))
    from backend.routers import portfolio as prt
    assert all(not r["ticker"].startswith("^")
               for r in prt.ticker_search(q="코스피", limit=5, market="KR"))
    assert prt.ticker_search(q="코스피", limit=5, market="KR", indices=True)[0]["ticker"] == "^KS11"


def test_optimizer_rejects_indices():
    from backend.routers import optimizer as opt
    with pytest.raises(HTTPException) as e:
        opt._resolve_tickers(["^KS11", "005930.KS", "000660.KS"])
    assert e.value.status_code == 400 and "지수는 최적화 종목으로 넣을 수 없습니다" in e.value.detail
    assert opt._resolve_tickers(["069500.KS", "005930.KS"]) == ["069500.KS", "005930.KS"]


def test_alphanumeric_codes_resolve(monkeypatch):
    """2024년부터의 새 코드(영숫자 6자리, 예: 0043B0 ETF)도 코드로 친 입력이 풀린다."""
    monkeypatch.setattr(ku, "get_listed_all", lambda refresh=False: [])
    monkeypatch.setattr(ku, "name_map", lambda: {})
    monkeypatch.setattr(ku, "get_scan_universe", lambda: [])
    monkeypatch.setattr(ku, "etf_listing",
                        lambda fetch=True: [{"ticker": "0043B0.KS", "name": "TIGER 테스트", "kind": "etf"}])
    assert ku.search_listed("0043B0")[0]["ticker"] == "0043B0.KS"
    assert ku.search_listed("0043b0")[0]["ticker"] == "0043B0.KS"
    assert ku.lookup("0043b0")["ticker"] == "0043B0.KS"
    assert sig._resolve_typed("0043b0", "KR") == "0043B0.KS"
    monkeypatch.setattr(ku, "lookup", lambda t: None)
    with pytest.raises(HTTPException) as e:
        sig.pairs_auto(ticker="0099Z0", threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert "찾지 못했습니다" in e.value.detail


def test_new_shared_keys_are_purged():
    from backend.services import shared_cache as sc
    assert {"volume_refresh", "kr_etf_listing"} <= set(sc.SHARED_PREFIXES)


def test_kr_lookup_knows_etfs(kr_lists):
    assert ku.lookup("069500") == {"ticker": "069500.KS", "name": "KODEX 200", "is_etf": True}
    assert ku.lookup("005930")["is_etf"] is False


def test_scan_universe_stays_etf_free(monkeypatch):
    monkeypatch.setattr(ku, "etf_listing", lambda fetch=True: list(ETF_ROWS))
    store = {"kr_scan_universe": ["005930.KS", "069500.KS", "000660.KS"], "kr_name_map": {}}
    monkeypatch.setattr(ku, "_common", lambda key, remember_empty=False: store.get(key))
    assert ku.get_scan_universe() == ["005930.KS", "000660.KS"]


def test_etf_listing_parse(monkeypatch):
    import json

    from backend.services import datagokr

    monkeypatch.setenv("DATA_GO_KR_API_KEY", "k" * 64)

    def body(items):
        return json.dumps({"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                                        "body": {"numOfRows": 1000, "pageNo": 1, "totalCount": len(items),
                                                 "items": {"item": items} if items else ""}}})

    etf_items = [{"basDt": "20261127", "srtnCd": "069500", "itmsNm": "KODEX 200", "mrktTotAmt": "9000"},
                 {"basDt": "20261127", "srtnCd": "", "itmsNm": "빈 코드", "mrktTotAmt": "1"}]

    def fake_get(url, params):
        if "getETFPriceInfo" in url:
            return body(etf_items)
        raise datagokr.DataGoKrError("HTTP 503", code="503")

    monkeypatch.setattr(datagokr, "_http_get", fake_get)
    out = _REAL_ETF_FETCH()
    assert out == {"rows": [{"ticker": "069500.KS", "name": "KODEX 200", "kind": "etf"}], "etn_ok": False}

    # 최근 평일 어디에도 ETF 가 없으면(빈 목록) 성공으로 저장하지 않는다
    monkeypatch.setattr(datagokr, "_http_get", lambda url, params: body([]))
    with pytest.raises(RuntimeError):
        _REAL_ETF_FETCH()


def test_unresolvable_input_says_not_found_not_wrong_market(monkeypatch):
    monkeypatch.setattr(ku, "lookup", lambda t: None)
    for typed in ("KODEX 200", "069500", "코스피"):
        with pytest.raises(HTTPException) as e:
            sig.pairs_auto(ticker=typed, threshold_pct=5.0, top_n=5, market="KR", _quota=None)
        assert e.value.status_code == 400
        assert "찾지 못했습니다" in e.value.detail and "시장의 종목이 아닙니다" not in e.value.detail, typed
        with pytest.raises(HTTPException) as e:
            sig.market_regime(ticker=typed, years=1, window=20, threshold=0.3, market="KR", _quota=None)
        assert "찾지 못했습니다" in e.value.detail, typed
    # 다른 시장의 티커는 여전히 시장을 말한다
    with pytest.raises(HTTPException) as e:
        sig.pairs_auto(ticker="AAPL", threshold_pct=5.0, top_n=5, market="KR", _quota=None)
    assert "시장의 종목이 아닙니다" in e.value.detail


def test_six_digit_code_is_resolved_on_the_server(monkeypatch):
    monkeypatch.setattr(ku, "lookup", lambda t: {"ticker": "069500.KS", "name": "KODEX 200", "is_etf": True}
                        if t == "069500" else None)
    assert sig._resolve_typed("069500", "KR") == "069500.KS"
    assert sig._resolve_typed("069500", "US") == "069500"        # 미국 화면은 건드리지 않는다
    s = _walk(_bdays("2026-11-27", 300))
    seen = []
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: seen.append(t) or pd.DataFrame({t[0]: s}))
    out = sig.market_regime(ticker="069500", years=1, window=20, threshold=0.3, market="KR", _quota=None)
    assert out["ticker"] == "069500.KS" and seen == [["069500.KS"]]


# ══════════════════════════════════════════════════════════════════════════════
# 4. 국면의 실제 시작일 · yfinance 얕은 종목은 5년을 받는다
# ══════════════════════════════════════════════════════════════════════════════

def test_regime_says_its_real_start_when_data_is_shorter(monkeypatch):
    short = _walk(pd.bdate_range("2024-10-08", "2026-11-27"), 180_000.0)
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: pd.DataFrame({"005930.KS": short}))
    out = sig.market_regime(ticker="005930.KS", years=5, window=20, threshold=0.3, market="KR", _quota=None)
    assert out["period_short"] is True
    assert "2024-10-08" < out["period_start"] < "2024-12-01"
    assert out["period_start"] == out["chart_data"][0]["date"]

    md._cache.clear()
    one = sig.market_regime(ticker="005930.KS", years=1, window=20, threshold=0.3, market="KR", _quota=None)
    assert one["period_short"] is False


def test_regime_full_retention_is_not_short(monkeypatch):
    full = _walk(pd.bdate_range("2021-11-30", "2026-11-27"), 2_500.0)
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: pd.DataFrame({"^KS11": full}))
    out = sig.market_regime(ticker="^KS11", years=5, window=20, threshold=0.3, market="KR", _quota=None)
    assert out["period_short"] is False, "보관 5년을 다 쓰고 ER 워밍업만 빠진 것을 '짧다' 고 했다"


def test_yfinance_refresh_fills_shallow_tickers_to_retention(monkeypatch):
    cutoff = price_source.retention_cutoff()
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: {
        "005930.KS": {"first": date(2024, 9, 3)},
        "000660.KS": {"first": cutoff + timedelta(days=3)},
    })
    calls = []
    monkeypatch.setattr(mc, "_yf_download_ohlcv_batched",
                        lambda tickers, period, **kw: calls.append((sorted(tickers), period))
                        or (pd.DataFrame(), pd.DataFrame()))
    price_source.refresh_prices(["005930.KS", "000660.KS", "035420.KS"], period="2y", with_volume=True)
    assert sorted(calls) == [(["000660.KS"], "2y"), (["005930.KS", "035420.KS"], "5y")], (
        "2년만 쌓인 한국 종목이 5년을 받지 않아 국면 '5년' 이 2년치였다")


def test_yfinance_refresh_without_bounds_keeps_one_download(monkeypatch):
    monkeypatch.setattr(mc, "get_price_bounds", lambda tickers, recent_days=20: None)
    calls = []
    monkeypatch.setattr(mc, "_yf_download_batched",
                        lambda tickers, period, **kw: calls.append((sorted(tickers), period)) or pd.DataFrame())
    price_source.refresh_prices(["005930.KS", "000660.KS"], period="2y", with_volume=False)
    assert calls == [(["000660.KS", "005930.KS"], "2y")]


# ══════════════════════════════════════════════════════════════════════════════
# 5. 24시간 자산 — 주말 봉을 지우지 않고, 마지막 날까지 왔는지 잰다
# ══════════════════════════════════════════════════════════════════════════════

def _btc_frame(end: str):
    idx = pd.date_range(end=end, periods=500, freq="D")
    s = _walk(idx, 90_000.0)

    def get(tickers, **kw):
        df = pd.DataFrame({"BTC-USD": s})
        if kw.get("fill", True):
            df = df[df.index.dayofweek < 5]             # get_close_df(fill=True) 와 같다
        return df
    return get


def test_btc_regime_keeps_weekends_and_is_current(monkeypatch):
    # 11-30 10:00 KST = 11-30 01:00 UTC → 다 끝난 마지막 일봉은 11-29 (일)
    monkeypatch.setattr(sig, "get_close_df", _btc_frame("2026-11-29"))
    out = sig.market_regime(ticker="BTC-USD", years=1, window=20, threshold=0.3, market="US", _quota=None)
    dates = [p["date"] for p in out["chart_data"]]
    assert dates[-1] == "2026-11-29" and "2026-11-28" in dates, "주말 봉을 버렸다"
    assert (out["as_of"], out["expected_as_of"], out["behind"]) == ("2026-11-29", "2026-11-29", False)


def test_btc_ending_friday_is_behind(monkeypatch):
    monkeypatch.setattr(sig, "get_close_df", _btc_frame("2026-11-27"))
    out = sig.market_regime(ticker="BTC-USD", years=1, window=20, threshold=0.3, market="US", _quota=None)
    assert out["behind"] is True, "금요일에서 끝난 BTC 국면을 '최신' 이라고 했다"


def test_fx_freshness_skips_the_weekend():
    # 월 01:00 UTC → 환율의 마지막 일봉은 금요일
    assert md.data_freshness("USDKRW=X", "2026-11-27") == {
        "as_of": "2026-11-27", "expected_as_of": "2026-11-27", "behind": False}
    assert md.data_freshness("USDKRW=X", "2026-11-26")["behind"] is True
    # 선물은 거래소 휴장일을 몰라 잴 수 없다 — 예전처럼 False
    assert md.data_freshness("CL=F", "2026-11-01")["behind"] is False


# ══════════════════════════════════════════════════════════════════════════════
# 6. 미국 조기 폐장일 — 반일 거래량을 하루 평균과 비교하지 않는다
# ══════════════════════════════════════════════════════════════════════════════

def _us_scan(end: str):
    idx = _bdays(end, 260)
    tickers = [f"QA{i:02d}" for i in range(30)]
    close = pd.DataFrame({t: pd.Series(100.0 + np.arange(260) * (0.2 + i * 0.01), index=idx)
                          for i, t in enumerate(tickers)})
    vol = pd.DataFrame(1e6, index=idx, columns=tickers)
    vol.iloc[-1] = 4e5                                   # 반일장 — 평소의 40%
    return sma_macd_rsi_scan(close, vol, top_n=10)


def test_early_close_scan_does_not_call_it_a_volume_relaxation():
    assert mcal.is_us_early_close(date(2026, 11, 27))
    out = _us_scan("2026-11-27")
    assert out["early_close_session"] is True
    assert "조기 폐장일" in out["long_filter_note"], out["long_filter_note"]
    assert len(out["long_picks"]) == 10


def test_normal_day_keeps_the_volume_relaxation_ladder():
    out = _us_scan("2026-11-25")
    assert out["early_close_session"] is False
    assert out["long_filter_note"] == "거래량 조건 제외"
