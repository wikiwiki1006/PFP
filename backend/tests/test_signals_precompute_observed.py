"""
수집기의 페어·신호 사전 계산은 **실제 관측치**로 한다 · 사용자 문장의 조사는 받침으로 고른다.

  1. `scheduler._precompute_pairs`·`_update_signal_scan` 이 유니버스를 ffill 한 프레임으로 계산했다.
     그 날 행이 없는 종목(01:00 KST 의 삼성전자 — 11-24 가 아직 없다)에 전날 종가가 복사돼, 페어
     차트 끝이 지어낸 11-24 점이 되고 라우터(`_pairs_tail_observed`)가 매번 다시 계산했다. 스캔
     점수는 복사된 '보합일' 까지 RSI·MACD 에 넣었고 그 종목이 스캔 날짜 후보 목록에 올랐다.
  2. 사전 계산은 캐시가 있으면 건너뛰어, 새 세션이 들어와도 25시간 동안 전 세션 차트가 나갔다.
  3. 페어 시장 불일치 문구가 '는' 을 고정했다 — "삼성 는 현재 선택한 시장의…" (ISSUES Q-12).

네트워크·DB 없이 잰다 (DB 읽기·공용 캐시는 대역).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from backend.db import market_cache as mc
from backend.db import scheduler as sch
from backend.routers import signals as sig
from backend.services import market_data as md
from backend.services import sector_lookup as sl
from backend.services.korean_text import josa, final_consonant
from backend.services.trading_signals import pairs_precomputed_key
from backend.services.trading_signals import score_ticker_both_sides

SYM = "005930.KS"
UNIVERSE = [SYM, "000660.KS", "035420.KS"]
LAST = pd.Timestamp("2026-11-24")
SECTORS = {SYM: "Technology", "000660.KS": "Technology", "035420.KS": "Communication Services"}


def _sparse() -> pd.DataFrame:
    """01:00 KST 의 market_prices — SK하이닉스·NAVER 는 11-24 가 있고 삼성전자는 11-23 에서 끝난다."""
    idx = pd.bdate_range(end="2026-11-24", periods=260)
    rng = np.random.default_rng(11)
    base = np.cumsum(rng.normal(0, 1, 260))
    df = pd.DataFrame({
        SYM:         180_000 + 900 * base + rng.normal(0, 300, 260),
        "000660.KS": 1_100_000 + 5_000 * base + rng.normal(0, 2_000, 260),
        "035420.KS": 200_000 + 600 * base + rng.normal(0, 900, 260),
    }, index=idx).round(0)
    df.loc[LAST, SYM] = np.nan
    return df


def _volume(sparse: pd.DataFrame) -> pd.DataFrame:
    rng = np.random.default_rng(3)
    v = pd.DataFrame(rng.uniform(5e5, 2e6, sparse.shape), index=sparse.index, columns=sparse.columns)
    return v.where(sparse.notna()).round(0)


@pytest.fixture
def db(monkeypatch):
    """market_prices(희소) · 공용 캐시 대역. fill=True 는 get_prices_from_db 의 ffill 을 흉내 낸다."""
    md._cache.clear()
    sparse = _sparse()
    store: dict = {}
    seen: list = []

    def get_close_df(tickers, period="2y", ttl=300, include_market=True, fill=True):
        seen.append(("close_df", fill))
        f = sparse[[t for t in tickers if t in sparse.columns]]
        return f if not fill else f.ffill()

    def get_prices_from_db(tickers, period="2y", fill=True):
        seen.append(("prices", fill))
        f = sparse[[t for t in tickers if t in sparse.columns]]
        return f if not fill else f.ffill()

    monkeypatch.setattr(md, "get_close_df", get_close_df)
    monkeypatch.setattr(sig, "get_close_df", get_close_df)        # 라우터의 관측치 검사
    monkeypatch.setattr(mc, "get_prices_from_db", get_prices_from_db)
    monkeypatch.setattr(mc, "get_volume_from_db", lambda tickers, period="1y": _volume(sparse))
    monkeypatch.setattr(mc, "get_common", lambda k: store.get(k))
    monkeypatch.setattr(mc, "save_common", lambda k, v, ttl_seconds=None: store.__setitem__(k, v))
    monkeypatch.setattr(sch, "_universe_for", lambda m: list(UNIVERSE))
    monkeypatch.setattr(sch, "_pairs_targets", lambda m, u: [SYM, "000660.KS"])
    # 섹터(같은 섹터 우선 — Q-13)는 대역으로. 한국 단건 조회는 yfinance `.info` 다.
    monkeypatch.setattr(sl, "_fetch_one_uncached", lambda t: SECTORS.get(t))
    monkeypatch.setattr(sl, "_fill_from_dart", lambda table, tickers, limit: (0, []))   # 한국 일괄 출처(Open DART 업종)
    monkeypatch.setattr(mc, "get_common_entries", lambda keys: {})
    return {"sparse": sparse, "store": store, "seen": seen}


# ══════════════════════════════════════════════════════════════════════════════
# 1. 페어 사전 계산
# ══════════════════════════════════════════════════════════════════════════════

def test_precomputed_pairs_pass_the_routers_observed_tail_check(db):
    sch._precompute_pairs("KR")
    assert ("close_df", False) in db["seen"] and ("close_df", True) not in db["seen"], \
        "사전 계산이 ffill 프레임을 읽었다"
    pre = db["store"][pairs_precomputed_key(SYM)]
    assert pre["chart"][-1]["date"] == "2026-11-23", "삼성전자 11-23 종가를 복사한 11-24 점으로 끝났다"
    assert sig._pairs_tail_observed(SYM, pre) is True
    # 두 종목 모두 11-24 가 있는 페어는 11-24 에서 끝난다 (관측치로 계산해도 최신은 최신)
    other = db["store"][pairs_precomputed_key("000660.KS")]
    assert other["charts"]["035420.KS"][-1]["date"] == "2026-11-24"
    assert sig._pairs_tail_observed("000660.KS", other) is True


def test_precompute_refreshes_a_cached_result_once_the_session_arrives(db):
    sch._precompute_pairs("KR")
    key = pairs_precomputed_key(SYM)
    assert db["store"][key]["chart"][-1]["date"] == "2026-11-23"
    db["sparse"].loc[LAST, SYM] = 181_500.0                       # 삼성전자 11-24 가 들어왔다
    sch._precompute_pairs("KR")
    assert db["store"][key]["chart"][-1]["date"] == "2026-11-24", \
        "캐시가 있다고 건너뛰어 새 세션이 25시간 동안 반영되지 않았다"
    assert sig._pairs_tail_observed(SYM, db["store"][key]) is True


def test_precompute_keeps_a_result_whose_tail_is_still_current(db, monkeypatch):
    sch._precompute_pairs("KR")
    import backend.services.trading_signals as ts
    monkeypatch.setattr(ts, "pairs_auto_detail",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("최신 결과를 다시 계산했다")))
    sch._precompute_pairs("KR")                                    # 아무것도 바뀌지 않았다


def test_precompute_replaces_an_old_forward_filled_result(db):
    """고치기 전에 저장된 결과(ffill 프레임 · 지어낸 11-24 끝)는 다시 계산한다."""
    from backend.services.trading_signals import pairs_auto_detail
    key = pairs_precomputed_key(SYM)
    db["store"][key] = pairs_auto_detail(SYM, db["sparse"].ffill(), UNIVERSE[1:], threshold_pct=5.0, top_n=5)
    assert db["store"][key]["chart"][-1]["date"] == "2026-11-24"
    sch._precompute_pairs("KR")
    assert db["store"][key]["chart"][-1]["date"] == "2026-11-23"
    assert sig._pairs_tail_observed(SYM, db["store"][key]) is True


# ══════════════════════════════════════════════════════════════════════════════
# 2. 신호 스캔
# ══════════════════════════════════════════════════════════════════════════════

def test_scan_is_computed_from_each_tickers_own_observations(db):
    sch._update_signal_scan("KR")
    assert ("prices", False) in db["seen"] and ("prices", True) not in db["seen"], \
        "스캔이 ffill 프레임을 읽었다"
    scan = db["store"]["signal_scan:v4:KR"]
    assert scan["as_of"] == "2026-11-24"                           # 시장의 마지막 세션
    sparse, vol = db["sparse"], _volume(db["sparse"])
    own = sparse[SYM].dropna()
    # 점수는 삼성전자가 실제로 거래된 날만으로 잰 값 — 복사된 11-24 '보합일' 이 MACD·RSI 에 없다
    expect = score_ticker_both_sides(SYM, own, vol[SYM].reindex(own.index), min_history=210)
    got = scan["scores"][SYM]
    assert got["price"] == own.iloc[-1]
    assert got["long"]["rsi"] == expect["long"]["rsi"] and got["long"]["macd_hist"] == expect["long"]["macd_hist"]
    ffilled = score_ticker_both_sides(SYM, sparse[SYM].ffill(), vol[SYM], min_history=210)
    # Wilder RSI 는 0 변동일에 평균 이득·손실이 같은 비율로 줄어 그대로지만, MACD 는 EMA 가 한 칸 더 간다
    assert ffilled["long"]["macd_hist"] != got["long"]["macd_hist"], "시나리오 확인: ffill 하면 MACD 가 달라진다"


def test_scan_score_as_of_is_verified_from_the_precomputed_scan(db):
    sch._update_signal_scan("KR")
    scan = db["store"]["signal_scan:v4:KR"]
    assert sig._scan_score_as_of(SYM, scan["as_of"], scan["scores"][SYM]["price"]) == ("2026-11-23", True)
    assert sig._scan_score_as_of("000660.KS", scan["as_of"],
                                 scan["scores"]["000660.KS"]["price"]) == ("2026-11-24", True)


def test_scan_picks_only_tickers_observed_on_the_scan_day(db):
    """목록의 표지는 '스캔 날짜 종가 기준' 이다 — 그 날 거래가 없는 종목은 목록에 올리지 않는다."""
    # 목록은 이제 이동평균 조건을 충족한 종목만 싣는다 (2026-12-08 — 예전에는 완화 마지막 단계가
    # 남은 종목 전부로 채웠다). 그래서 세 종목 모두에 같은 상승 추세를 얹어 조건을 충족하게 한다 —
    # 삼성전자가 빠진다면 그 이유는 조건이 아니라 '스캔 날짜에 관측치 없음' 뿐이다.
    sp = db["sparse"]
    sp.iloc[:, :] = sp.to_numpy() * np.exp(np.linspace(0.0, 1.0, len(sp)))[:, None]
    own = sp[SYM].dropna()
    assert score_ticker_both_sides(SYM, own, _volume(sp)[SYM].reindex(own.index))["long_filter_pass"],         "시나리오 확인: 삼성전자도 자기 관측치로는 상승 조건을 충족한다"
    sch._update_signal_scan("KR")
    scan = db["store"]["signal_scan:v4:KR"]
    picked = {p["ticker"] for p in scan["long_picks"] + scan["short_picks"]}
    assert picked, "시나리오 확인: 조건을 충족한 다른 종목은 목록에 오른다"
    assert SYM not in picked, "11-23 에서 끝난 종목이 11-24 스캔 목록에 올랐다"
    assert SYM in scan["scores"]                                   # 상세 점수는 남는다


def test_router_fallback_scan_reads_the_same_observations(db, monkeypatch):
    monkeypatch.setattr(sig, "get_common", lambda k: None)
    monkeypatch.setattr(sig, "save_common", lambda *a, **k: None)
    monkeypatch.setattr(sig, "_universe_for", lambda m: list(UNIVERSE))
    out = sig._load_or_compute_scan("KR")
    assert ("prices", True) not in db["seen"], "즉석 스캔이 ffill 프레임을 읽었다"
    assert out["scores"][SYM]["price"] == db["sparse"][SYM].dropna().iloc[-1]


# ══════════════════════════════════════════════════════════════════════════════
# 3. 조사 (ISSUES Q-12)
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("word, pair, expected", [
    ("삼성", "은는", "삼성은"),
    ("하이브", "은는", "하이브는"),
    ("삼성전자", "이가", "삼성전자가"),
    ("셀트리온", "이가", "셀트리온이"),
    ("가격", "을를", "가격을"),
    ("수량", "을를", "수량을"),
    ("평단", "과와", "평단과"),
    ("매도", "과와", "매도와"),
    ("서울", "으로", "서울로"),            # ㄹ 받침은 '로'
    ("부산", "으로", "부산으로"),
    ("미국", "으로", "미국으로"),
    ("코스피", "으로", "코스피로"),
    # 숫자 — 읽는 소리로
    ("005930", "은는", "005930은"),        # 영
    ("2", "은는", "2는"),                  # 이
    ("3", "이가", "3이"),                  # 삼
    ("6", "을를", "6을"),                  # 육
    ("9", "을를", "9를"),                  # 구
    ("1", "으로", "1로"),                  # 일 — ㄹ
    ("7", "으로", "7로"),                  # 칠 — ㄹ
    ("3", "으로", "3으로"),                # 삼
    # 라틴 문자 — 읽는 법이 하나가 아니다 (NAVER=네이버 · R=알) → 두 형태
    ("AAPL", "은는", "AAPL은(는)"),
    ("NAVER", "이가", "NAVER이(가)"),
    ("005930.KS", "을를", "005930.KS을(를)"),
    ("KT&G", "으로", "KT&G(으)로"),
    # 괄호 덧말·따옴표는 건너뛴다
    ("삼성전자(005930)", "은는", "삼성전자(005930)는"),
    ("'삼성'", "은는", "'삼성'은"),
    ("", "은는", "은(는)"),
])
def test_josa(word, pair, expected):
    assert josa(word, pair) == expected


def test_josa_rejects_an_unknown_pair():
    with pytest.raises(ValueError):
        josa("삼성", "는은")


def test_final_consonant_unknown_is_none():
    assert final_consonant("AAPL") is None and final_consonant("") is None
    assert final_consonant("팔") == (True, True) and final_consonant("가") == (False, False)
