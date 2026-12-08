"""
한국 신호 스캔·페어 유니버스에서 ETF·ETN·리츠·펀드를 뺀다 — ISSUES Q-13.

화면은 "KOSPI200·KOSDAQ150 종목" 이라고 적는데 매수 목록에 'TIGER CD금리투자KIS(합성)'·
'KODEX 머니마켓액티브'(RSI 100), 매도에 'KODEX 반도체'·'맥쿼리인프라' 가 올랐고, 삼성전자의
1위 페어가 그 종목을 담은 'RISE 삼성전자SK하이닉스채권혼합50' 이었다.

- 1순위는 구조 신호: 네이버 시총 응답의 `stockEndType`(stock/etf/etn)
- 리츠·인프라펀드·선박펀드·스팩은 'stock' 으로 온다 → 이름 규칙(`is_fund_name`) 한 곳
- 예전에 저장된 유니버스도 `get_scan_universe` 가 거른다 (수집기·스캔·페어가 모두 지난다)
- 페어 후보·스캔 목록에서도 빠진다

이름은 2026-11-23 네이버 시총 페이지의 실제 이름이다.
"""
from __future__ import annotations

from unittest import mock

import pytest

from backend.services import korea_universe as ku

FUNDS = [
    "TIGER CD금리투자KIS(합성)", "KODEX 머니마켓액티브", "KODEX 반도체", "KODEX 200", "KODEX 200TR",
    "TIGER 미국S&P500", "RISE 삼성전자SK하이닉스채권혼합50", "KODEX 레버리지", "ACE 미국나스닥100",
    "SOL 미국배당다우존스", "PLUS 고배당주", "HANARO 200", "KBSTAR 200", "ARIRANG 고배당주",
    "KIWOOM 국고채10년", "TIMEFOLIO K컬처액티브", "1Q 미국S&P500", "KoAct 배당성장액티브",
    "신한 레버리지 WTI원유 선물 ETN", "삼성 인버스 2X 코스닥150 선물 ETN",
    "맥쿼리인프라", "KB발해인프라", "SK리츠", "롯데리츠", "ESR켄달스퀘어리츠", "신한알파리츠",
    "코람코라이프인프라리츠", "이리츠코크렙", "제이알글로벌리츠", "동북아12호", "하나금융25호스팩",
]
STOCKS = [
    "삼성전자", "SK하이닉스", "NAVER", "메리츠금융지주", "NICE인프라", "HK이노엔", "BNK금융지주",
    "KB금융", "LG에너지솔루션", "HD현대중공업", "POSCO홀딩스", "KT&G", "S-Oil", "HMM", "CJ",
    "SOLUM", "에이스테크", "파워로직스", "흥국화재", "한국전력", "현대차", "카카오뱅크",
]


@pytest.fixture(autouse=True)
def _clean():
    ku.clear_memory_cache()
    saved = set(ku._structural_funds)
    ku._structural_funds.clear()
    yield
    ku.clear_memory_cache()
    ku._structural_funds.clear()
    ku._structural_funds.update(saved)


@pytest.mark.parametrize("name", FUNDS)
def test_fund_names_are_recognised(name):
    assert ku.is_fund_name(name), f"{name!r} is a fund/ETF/REIT but passes as a stock"


@pytest.mark.parametrize("name", STOCKS)
def test_operating_companies_are_not_funds(name):
    assert not ku.is_fund_name(name), f"{name!r} is an operating company but is filtered out"


def test_marketcap_ranking_skips_etf_and_etn_structurally(monkeypatch):
    """공식 출처는 ETF·ETN 을 증권상품시세(따로)로 준다 — 그 목록에 있는 티커는 이름과 상관없이 뺀다.
    리츠·인프라펀드는 주식시세에 주식으로 오므로 이름 규칙으로 가린다."""
    def r(name, mcap):
        return {"name": name, "mcap": mcap, "close": 1.0, "shares": 1.0}
    rows = {"005930.KS": r("삼성전자", 900.0), "069500.KS": r("KODEX 200", 800.0),
            "000660.KS": r("SK하이닉스", 700.0),
            "123450.KS": r("이름만 보면 주식 같은 ETF", 600.0),          # 이름 규칙에 안 걸려도
            "580010.KS": r("무슨무슨 ETN 같은 상품", 550.0),
            "395400.KS": r("SK리츠", 500.0),                             # 주식으로 오는 리츠
            "035420.KS": r("NAVER", 400.0), "005935.KS": r("삼성전자우", 390.0),   # 우선주는 스캔 밖
            "247540.KQ": r("에코프로비엠", 300.0), "063570.KQ": r("NICE인프라", 200.0)}
    etfs = [{"ticker": "069500.KS", "name": "KODEX 200", "kind": "etf"},
            {"ticker": "123450.KS", "name": "이름만 보면 주식 같은 ETF", "kind": "etf"},
            {"ticker": "580010.KS", "name": "무슨무슨 ETN 같은 상품", "kind": "etn"}]
    monkeypatch.setattr("backend.services.datagokr.stock_table", lambda **k: {"basDt": "20261127", "rows": rows})
    monkeypatch.setattr(ku, "etf_listing", lambda fetch=True: list(etfs))
    monkeypatch.setattr(ku, "_common", lambda key, remember_empty=False: None)
    universe, names = ku.fetch_top_by_marketcap()
    assert universe == ["005930.KS", "000660.KS", "035420.KS", "247540.KQ", "063570.KQ"]
    assert {"069500.KS", "123450.KS", "580010.KS", "395400.KS"} <= ku._structural_funds
    assert "069500.KS" not in names


def test_old_cached_universe_is_filtered_on_read(monkeypatch):
    """구조 신호 없이 만든 예전 유니버스(7일 캐시)도 읽을 때 걸러진다."""
    store = {
        ku._SCAN_KEY: ["005930.KS", "488770.KS", "000660.KS", "459580.KS", "088980.KS", "035420.KS"],
        ku._NAME_KEY: {"005930.KS": "삼성전자", "488770.KS": "KODEX 머니마켓액티브",
                       "000660.KS": "SK하이닉스", "459580.KS": "KODEX CD금리액티브(합성)",
                       "088980.KS": "맥쿼리인프라", "035420.KS": "NAVER"},
    }
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: store.get(k))
    assert ku.get_scan_universe() == ["005930.KS", "000660.KS", "035420.KS"]


def test_structural_fund_set_is_used_without_names(monkeypatch):
    store = {ku._SCAN_KEY: ["005930.KS", "999990.KS"], ku._FUND_KEY: ["999990.KS"]}
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: store.get(k))
    assert ku.get_scan_universe() == ["005930.KS"]
    assert ku.is_fund("999990.KS") and not ku.is_fund("005930.KS")
    assert ku.is_fund("SPY") is False                    # 미국 ETF 는 이 규칙의 대상이 아니다


def test_rebuild_saves_the_structural_set(monkeypatch):
    saved = {}
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: saved.get(k))
    monkeypatch.setattr("backend.db.market_cache.save_common",
                        lambda k, v, ttl_seconds=0: saved.__setitem__(k, v))
    full = [f"{i:05d}0.KS" for i in range(ku.KOSPI_TOP + ku.KOSDAQ_TOP)]

    def fake_fetch():
        ku._structural_funds.add("069500.KS")
        return full, {}
    monkeypatch.setattr(ku, "fetch_top_by_marketcap", fake_fetch)
    ku.rebuild_scan_universe()
    assert saved[ku._FUND_KEY] == ["069500.KS"]


def test_pairs_candidates_and_precomputed_results_exclude_funds(monkeypatch):
    from backend.routers import signals as sig
    # 기준일 표지(뒤처짐)는 여기서 재지 않는다 — KRX 캘린더(네트워크)에 닿지 않게.
    monkeypatch.setattr("backend.services.market_data.last_session_for", lambda t: None)
    seen = {}
    monkeypatch.setattr(sig, "_universe_for",
                        lambda m: ["005930.KS", "000660.KS", "069500.KS", "035420.KS"])
    monkeypatch.setattr(ku, "_fund_lookup", lambda: ({"069500.KS"}, {}))
    stale = {"best": {"ticker": "069500.KS"}, "matches": [{"ticker": "069500.KS"}]}
    monkeypatch.setattr(sig, "get_common", lambda key: stale if key.startswith("pairs_precomputed") else None)
    monkeypatch.setattr(sig, "save_common", lambda *a, **k: None)
    monkeypatch.setattr(sig, "get_close_df", lambda t, **kw: __import__("pandas").DataFrame())

    def fake_detail(ticker, close_df, candidates, threshold_pct, top_n, **_kw):
        seen["candidates"] = list(candidates)
        return {"matches": [{"ticker": "000660.KS"}], "best": {"ticker": "000660.KS"}}
    monkeypatch.setattr(sig, "pairs_auto_detail", fake_detail)
    monkeypatch.setattr(sig, "_cached", lambda key, ttl, fn: fn())
    monkeypatch.setattr("backend.services.market_data.is_known_missing", lambda t: False)
    monkeypatch.setattr(sig, "is_known_missing", lambda t: False)
    monkeypatch.setattr(sig.price_source, "route", lambda t: ("yf",))
    import yfinance
    monkeypatch.setattr(yfinance, "download", lambda *a, **k: __import__("pandas").DataFrame())
    monkeypatch.setattr(sig, "remember_missing_ticker", lambda t: False)
    sector = {"sector_info::005930.KS": "Technology", "sector_info::000660.KS": "Technology"}
    monkeypatch.setattr(sig, "get_common",
                        lambda key: stale if key.startswith("pairs_precomputed") else sector.get(key))
    out = sig.pairs_auto(ticker="005930.KS", threshold_pct=5.0, top_n=5, market="KR")
    assert "069500.KS" not in seen["candidates"]
    assert out["best"]["ticker"] == "000660.KS", "a stale precomputed ETF pair was served"


def test_scan_picks_drop_funds_from_an_old_scan_cache(monkeypatch):
    from backend.routers import signals as sig
    # 기준일 표지(뒤처짐)는 여기서 재지 않는다 — KRX 캘린더(네트워크)에 닿지 않게.
    monkeypatch.setattr("backend.services.market_data.last_session_for", lambda t: None)
    cached = {"long_picks": [{"ticker": "459580.KS"}, {"ticker": "005930.KS"}],
              "short_picks": [{"ticker": "091160.KS"}], "as_of": "2026-11-20", "scores": {}}
    monkeypatch.setattr(sig, "_load_or_compute_scan", lambda m: cached)
    monkeypatch.setattr(ku, "_fund_lookup", lambda: ({"459580.KS"}, {"091160.KS": "KODEX 반도체"}))
    monkeypatch.setattr(ku, "name_map", lambda: {"005930.KS": "삼성전자"})
    out = sig.signal_scan(top_n=10, market="KR")
    assert [p["ticker"] for p in out["long_picks"]] == ["005930.KS"]
    assert out["short_picks"] == []
