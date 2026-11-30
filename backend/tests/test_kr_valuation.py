"""
한국 종목 P/E — 네이버 integration 에서 받고, 실패하면 시총 ÷ TTM 순이익 (services/kr_valuation).

증상(2026-11-27 운영 보고): 한국 종목을 검색하면 종목 상세의 P/E 가 언제나 N/A.
원인: yfinance 가 한국 종목에는 `trailingPE` 키를 아예 주지 않는다 (흑자 대형주 포함,
6종목 전부). 대신 주는 `forwardPE`(삼성 2.32)·`pegRatio`(0.14)는 엉터리라 퀀트 밸류
점수가 거의 만점이 됐다.

바깥 네트워크는 부르지 않는다 — 네이버 응답은 실측 모양(2026-11-27, 000660)을 그대로 쓴다.
"""
from __future__ import annotations

import logging

import pandas as pd
import pytest

from backend.services import kr_valuation as kv
from backend.services import market_data as md


def _payload(code="005930", per="5.64배", eps="31,809원", cns_per="3.94배", cns_eps="45,515원",
             pbr="1.93배", bps="92,903원", dy="3.45%"):
    return {
        "itemCode": code, "stockName": "삼성전자",
        "totalInfos": [
            {"code": "lastClosePrice", "key": "전일", "value": "171,300"},
            {"code": "marketValue", "key": "시총", "value": "1,049조 4,070억"},
            {"code": "per", "key": "PER", "value": per, "valueDesc": "2026.09."},
            {"code": "eps", "key": "EPS", "value": eps, "valueDesc": "2026.09."},
            {"code": "cnsPer", "key": "추정PER", "value": cns_per},
            {"code": "cnsEps", "key": "추정EPS", "value": cns_eps},
            {"code": "pbr", "key": "PBR", "value": pbr, "valueDesc": "2026.09."},
            {"code": "bps", "key": "BPS", "value": bps, "valueDesc": "2026.09."},
            {"code": "dividendYieldRatio", "key": "배당수익률", "value": dy, "valueDesc": "2026.02."},
        ],
    }


# 야후 info 의 실측 모양 (2026-11-27, 005930.KS) — trailingPE 키가 없다.
_YAHOO_SAMSUNG = {
    "longName": "Samsung Electronics Co., Ltd.", "currency": "KRW", "financialCurrency": "KRW",
    "currentPrice": 179100.0, "marketCap": 1166286155415552,
    "netIncomeToCommon": 212870843334656, "forwardPE": 2.3189611, "pegRatio": 0.14,
    "trailingPegRatio": 0.0836, "returnOnEquity": 0.41577, "profitMargins": 0.35808998,
    "dividendYield": 10.05,
}


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    """프로세스 캐시를 비우고, DB 캐시는 메모리 사전으로 바꾼다."""
    with md._cache_lock:
        for k in [k for k in md._cache if k.startswith("naver_valuation:")]:
            md._cache.pop(k, None)
    store: dict = {}
    monkeypatch.setattr("backend.db.market_cache.get_common", lambda k: store.get(k))
    monkeypatch.setattr("backend.db.market_cache.save_common",
                        lambda k, v, ttl_seconds=3600: store.__setitem__(k, v))
    yield store
    with md._cache_lock:
        for k in [k for k in md._cache if k.startswith("naver_valuation:")]:
            md._cache.pop(k, None)


@pytest.fixture
def naver(monkeypatch):
    """네이버 응답 대역. calls 에 요청 주소가 쌓인다. resp 를 예외로 두면 실패."""
    state = {"calls": [], "resp": _payload()}

    def fake(url):
        state["calls"].append(url)
        r = state["resp"]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(kv, "_http_get_json", fake)
    return state


# ── 문자열 파싱 ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text, want", [
    ("5.64배", 5.64), ("31,809원", 31809.0), ("-66.99배", -66.99), ("3.45%", 3.45),
    ("827.93배", 827.93), ("-10,307원", -10307.0), ("1,110,000", 1110000.0),
    ("N/A", None), ("-", None), ("", None), (None, None), ("1,049조 4,070억", None),
])
def test_parse_number(text, want):
    assert kv.parse_number(text) == want


def test_parse_integration_maps_fields():
    got = kv.parse_integration(_payload(), "005930")
    assert got == {"trailingPE": 5.64, "forwardPE": 3.94, "priceToBook": 1.93,
                   "trailingEps": 31809.0, "bookValue": 92903.0, "forwardEps": 45515.0,
                   "dividendYieldPct": 3.45, "asOf": "2026.09."}


def test_loss_maker_na_is_none_not_zero():
    """LG에너지솔루션 실측: PER N/A · EPS -10,307원 · 추정PER -66.99배."""
    got = kv.parse_integration(_payload("373220", per="N/A", eps="-10,307원", cns_per="-66.99배",
                                        cns_eps="-4,717원", dy="N/A"), "373220")
    assert got["trailingPE"] is None and got["forwardPE"] is None
    assert got["trailingEps"] == -10307.0            # 음수 EPS 는 측정값이다
    assert got["dividendYieldPct"] is None


def test_etf_has_no_valuation_but_is_not_a_failure():
    """KODEX 200(069500) 실측: stockEndType 'etf', totalInfos 에 per/eps 가 없다."""
    got = kv.parse_integration({"itemCode": "069500", "stockEndType": "etf",
                                "totalInfos": [{"code": "nav", "value": "76,975.85"}]}, "069500")
    assert got["trailingPE"] is None and got["forwardPE"] is None and got["priceToBook"] is None


@pytest.mark.parametrize("bad", [
    {"itemCode": "005930"},                                         # totalInfos 없음
    {"itemCode": "005930", "totalInfos": [{"code": "marketValue", "value": "1조"}]},
    {"itemCode": "000660", "totalInfos": _payload()["totalInfos"]},  # 다른 종목
    ["not", "a", "dict"],
])
def test_unexpected_shape_raises(bad):
    with pytest.raises(ValueError):
        kv.parse_integration(bad, "005930")


# ── 적용 ──────────────────────────────────────────────────────────────────────

def test_kr_info_gets_naver_values_and_drops_yahoo_peg_and_forward(naver):
    out = kv.apply_kr_valuation("005930.KS", _YAHOO_SAMSUNG)
    assert out["trailingPE"] == 5.64 and out["forwardPE"] == 3.94
    assert out["priceToBook"] == 1.93 and out["trailingEps"] == 31809.0
    assert out["pegRatio"] is None and out["trailingPegRatio"] is None
    assert out["valuationSource"] == "naver"
    # 야후 배당수익률(특별배당 ×4 연환산, 10.05)은 버리고 네이버 값을 싣는다 — 리포트가
    # 야후 값으로 '10% 넘는 배당수익률' 을 썼다 (QA 2026-11-30). 실지급 12개월이 있으면
    # 그쪽이 먼저다 (reconcile_kr_dividend_yield, 종목 상세 D-1).
    assert out["dividendYield"] == 3.45 and out["naverDividendYield"] == 3.45
    assert _YAHOO_SAMSUNG["forwardPE"] == 2.3189611, "입력 사전을 고치지 않는다"
    assert naver["calls"] == ["https://m.stock.naver.com/api/stock/005930/integration"]


def test_dividend_filled_from_naver_only_when_missing(naver):
    info = {k: v for k, v in _YAHOO_SAMSUNG.items() if k != "dividendYield"}
    assert kv.apply_kr_valuation("005930.KS", info)["dividendYield"] == 3.45


def test_kosdaq_suffix_is_kr(naver):
    naver["resp"] = _payload("247540", per="827.93배", eps="111원", cns_per="-759.50배")
    out = kv.apply_kr_valuation("247540.KQ", {"forwardPE": 256.3})
    assert out["trailingPE"] == 827.93 and out["forwardPE"] is None


def test_us_info_is_untouched(naver):
    info = {"trailingPE": 39.6, "forwardPE": 33.6, "pegRatio": 3.94}
    assert kv.apply_kr_valuation("AAPL", info) == info
    assert naver["calls"] == []


def test_naver_failure_falls_back_to_market_cap_over_ttm_net_income(naver, caplog):
    naver["resp"] = ConnectionError("blocked")
    with caplog.at_level(logging.WARNING, logger=kv.logger.name):
        out = kv.apply_kr_valuation("005930.KS", _YAHOO_SAMSUNG)
    assert out["trailingPE"] == pytest.approx(1166286155415552 / 212870843334656, rel=1e-4)  # ≈5.48
    assert out["valuationSource"] == "yahoo_derived"
    assert out["forwardPE"] is None and out["pegRatio"] is None, "실패해도 야후 엉터리 값은 버린다"
    assert "네이버 밸류에이션 조회 실패" in caplog.text


@pytest.mark.parametrize("over", [
    {"netIncomeToCommon": -2411769888768},          # 적자 (LG에너지솔루션)
    {"netIncomeToCommon": None},
    {"financialCurrency": "USD"},                   # 통화가 다르면 나누지 않는다
    {"marketCap": None},
])
def test_fallback_gives_none_when_not_computable(naver, over):
    naver["resp"] = ConnectionError("blocked")
    out = kv.apply_kr_valuation("373220.KS", {**_YAHOO_SAMSUNG, **over})
    assert out["trailingPE"] is None and out["valuationSource"] is None


def test_failure_is_not_cached_as_a_value(naver, _fresh_cache):
    naver["resp"] = ConnectionError("blocked")
    assert kv.fetch_naver_valuation("005930.KS") is None
    assert _fresh_cache == {}, "실패는 DB 캐시에 넣지 않는다"
    # 짧은 실패 표식 — 바로 다시 두드리지 않는다
    assert kv.fetch_naver_valuation("005930.KS") is None and len(naver["calls"]) == 1
    # 표식이 만료되면 다시 묻고, 성공하면 그 값이 캐시된다
    with md._cache_lock:
        md._cache.pop(kv._cache_key("005930"), None)
    naver["resp"] = _payload()
    assert kv.fetch_naver_valuation("005930.KS")["trailingPE"] == 5.64
    assert len(naver["calls"]) == 2
    assert _fresh_cache[kv._cache_key("005930")]["trailingPE"] == 5.64


def test_success_is_cached_with_market_in_key(naver, _fresh_cache):
    kv.fetch_naver_valuation("005930.KS")
    kv.fetch_naver_valuation("005930.KS")
    assert len(naver["calls"]) == 1
    assert list(_fresh_cache) == ["naver_valuation:v1:KR:005930"]


# ── 소비자: 종목 상세 · 퀀트 · 최적화 · 리포트 ─────────────────────────────────

class _YT:
    def __init__(self, info):
        self.info = info
        self.financials = pd.DataFrame()


def test_ticker_fundamentals_kr_reads_naver(monkeypatch, naver):
    from backend.routers import ticker as tr
    monkeypatch.setattr(tr.yf, "Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    info, ok = tr._fundamentals("005930.KS")
    assert ok and info["trailingPE"] == 5.64 and info["pegRatio"] is None


def test_ticker_fundamentals_fallback_is_not_ok_for_db_cache(monkeypatch, naver):
    """대체 값으로 나간 본문은 ticker_analytics(24h)에 넣지 않는다 — 곧 네이버로 다시 받는다."""
    from backend.routers import ticker as tr
    naver["resp"] = ConnectionError("blocked")
    monkeypatch.setattr(tr.yf, "Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    info, ok = tr._fundamentals("005930.KS")
    assert ok is False and info["trailingPE"] == pytest.approx(5.479, abs=1e-3)


def test_quant_value_score_no_longer_uses_yahoo_peg_for_kr(naver):
    """야후 PEG 0.05 면 밸류 98점이었다. 이제 네이버 추정PER(대역 3.94 → 100-9.85)로 잰다."""
    from backend.services.quant_metrics import compute_quant_score
    naver["resp"] = _payload("000660", cns_per="3.94배")
    close =pd.Series([100.0 + i for i in range(60)],
                      index=pd.bdate_range("2026-08-01", periods=60))
    yahoo = {"pegRatio": 0.05, "forwardPE": 2.07}
    before = compute_quant_score(close, yahoo)["factors"]["value"]
    after = compute_quant_score(close, kv.apply_kr_valuation("000660.KS", yahoo))["factors"]["value"]
    assert before == 98 and after == round(100 - 3.94 * 2.5)


def test_optimizer_fundamentals_kr(monkeypatch, naver):
    from backend.services import portfolio_optimizer as po
    monkeypatch.setattr("yfinance.Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    got = po._gather_fundamentals(["005930.KS"])["005930.KS"]
    assert got["pe_trailing"] == 5.64 and got["pe_forward"] == 3.94
    assert got["pb_ratio"] == 1.93 and got["peg_ratio"] is None


def test_report_equity_block_kr_trailing_pe(monkeypatch, naver):
    from backend.services import report_writer as rw
    monkeypatch.setattr(rw, "_as_of", lambda market: "2026년 11월 27일")
    monkeypatch.setattr("backend.services.korea_universe.lookup", lambda t: {"name": "삼성전자"})
    monkeypatch.setattr(rw.yf, "Ticker", lambda s: _YT(dict(_YAHOO_SAMSUNG)))
    _, text, raw = rw.gather_equity_yfinance("005930.KS", "KR")
    assert raw["trailingPE"] == 5.64 and raw["forwardPE"] == 3.94
    assert "Trailing P/E: 5.6x [A]" in text and "2.3" not in text.split("Forward P/E")[1][:20]
