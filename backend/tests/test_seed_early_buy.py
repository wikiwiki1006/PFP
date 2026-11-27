"""
등록일보다 이른 매수 — 최초 입금(시드)에 넣는가, 현금에서 빼는가 (ISSUES N3). 실DB.

실측 재현: 11-02 에 등록(최초 입금 $1,750) → 10-01 날짜로 $20,000 입금 → AMZN 20@200
(10-05) → 10@220 (10-20). 현금이 $21,752.60 그대로였고 최초 입금이 1,750 → 7,950 으로
불었다. 안내 문장은 10-20 매수를 "최초 입금일(2026-10-05)보다 이른 매수" 라고 했다 —
이미 당겨진 날짜를 등록일로 불렀다.

규칙 (routers/portfolio.py `_funded_before_seed`): 등록일(원래 입금일 — `_seed_origin`)보다
이른 매수는 **그 시점까지 기록된 실제 입금으로 치를 수 없을 때만** 최초 입금에 넣는다.
치를 수 있으면 보통 매수다(현금이 준다). 응답 `initial_deposit_adjusted` 는
`original_date`(등록일)와 화면이 그대로 보여 줄 `message` 를 싣는다.

위반 문장의 종목 표기(한국은 이름)도 여기서 본다 — 그건 DB 없이.

test_ledger_writes 와 같은 방식이다 — 라우터 함수를 `_auth`·`market` 을 넣어 직접 부른다.
상장·시세 확인(`_resolve_ticker`, 네트워크)과 섹터 조회만 바꾼다.
"""
from __future__ import annotations

import pytest

from backend.db.portfolio_repo import get_holdings, get_trade_log
from backend.models.portfolio import AddTradeRequest, PortfolioSetupRequest, SetupHolding
from backend.routers import portfolio as prt
from backend.services import cash_ledger as cl

_SEED = prt._SEED_MEMO
_TAG = prt._EARLY_TAG


@pytest.fixture
def uid(db_uid, monkeypatch):
    # 티커 확인은 네트워크(상장 목록·시세) — 받은 그대로 정식 티커로 본다
    monkeypatch.setattr(prt, "_resolve_ticker",
                        lambda raw, market, known=frozenset(), label="": str(raw).upper().strip())
    monkeypatch.setattr(prt, "_fetch_sector", lambda t: "Technology")
    monkeypatch.setattr(prt, "_start_sector_lookup", lambda tickers, uid, market: None)
    return db_uid


def _auth(uid):
    return {"uid": uid}


def _trade(uid, market="US", **kw):
    return prt.add_trade_endpoint(AddTradeRequest(**kw), _auth=_auth(uid), market=market)


def _register(uid, market="US"):
    """11-02 등록 — MSFT 1주 @250 + 현금 1,500 → 최초 입금 1,750 (11-02, 메모 '포트폴리오 등록')."""
    out = prt.setup_portfolio(
        PortfolioSetupRequest(holdings=[SetupHolding(ticker="MSFT", q=1, price=250,
                                                     date="2026-11-02")], cash=1_500),
        _auth=_auth(uid), market=market)
    assert out["seed_deposit"] == pytest.approx(1_750) and out["first_date"] == "2026-11-02"


def _cash(uid, market="US") -> float:
    return float((get_holdings(uid, market=market).get("CASH") or {}).get("q", 0) or 0)


def _seed(uid, market="US") -> dict:
    return next(t for t in get_trade_log(uid, market=market)
                if t["type"] == "DEPOSIT" and str(t.get("memo") or "").startswith(_SEED))


def _assert_consistent(uid, market="US"):
    """holdings == 원장 재생 결과 (원장 단일화의 정의)."""
    h = get_holdings(uid, market=market)
    st = cl.replay_ledger(get_trade_log(uid, market=market), market)
    want = {t: round(p.qty, 6) for t, p in st.held().items()}
    got = {k: round(float(v["q"]), 6) for k, v in h.items() if k != "CASH"}
    assert got == want
    assert _cash(uid, market) == pytest.approx(float(cl.round_cash(st.cash, market)), abs=1e-9)
    assert [v for v in st.violations if v.kind == "cash"] == []


# ── N3 재현: 실제 입금이 먼저 있으면 보통 매수다 ────────────────────────────────

def test_a_real_deposit_before_the_buy_pays_for_it(uid):
    _register(uid)
    _trade(uid, ticker="CASH", type="DEPOSIT", q=20_000, date="2026-10-01")
    assert _cash(uid) == pytest.approx(21_500)

    r1 = _trade(uid, ticker="AMZN", type="BUY", q=20, price=200, date="2026-10-05")
    assert r1["initial_deposit_adjusted"] is None, "실제 입금으로 치를 수 있는 매수를 최초 입금에 넣었다"
    assert _TAG not in str(r1["record"]["memo"] or "")
    assert _cash(uid) == pytest.approx(21_500 - 4_000)

    r2 = _trade(uid, ticker="AMZN", type="BUY", q=10, price=220, date="2026-10-20")
    assert r2["initial_deposit_adjusted"] is None
    assert _cash(uid) == pytest.approx(21_500 - 4_000 - 2_200)

    seed = _seed(uid)
    assert (seed["date"], float(seed["q"]), seed["memo"]) == ("2026-11-02", pytest.approx(1_750), _SEED), (
        "최초 입금이 바뀌었다 — 실제 입금이 치른 매수다")
    _assert_consistent(uid)


# ── 실제 입금이 없으면 최초 입금이 치른다 — 기준은 원래 등록일 ─────────────────

def test_without_earlier_cash_the_seed_absorbs_the_buy_and_the_message_names_the_registration_date(uid):
    _register(uid)

    r1 = _trade(uid, ticker="AMZN", type="BUY", q=20, price=200, date="2026-10-05")
    a1 = r1["initial_deposit_adjusted"]
    assert a1 is not None
    assert (a1["previous_date"], a1["previous_q"]) == ("2026-11-02", pytest.approx(1_750))
    assert (a1["date"], a1["q"]) == ("2026-10-05", pytest.approx(5_750))
    assert (a1["original_date"], a1["original_q"]) == ("2026-11-02", pytest.approx(1_750))
    assert a1["buy_date"] == "2026-10-05" and a1["buy_amount"] == pytest.approx(4_000)
    assert "2026-10-05 매수는 포트폴리오 등록일(2026-11-02)보다 이르고" in a1["message"]
    assert "$4,000.00" in a1["message"] and "$1,750.00" in a1["message"]
    assert "$5,750.00" in a1["message"] and "현금 잔고는 그대로" in a1["message"]
    assert _cash(uid) == pytest.approx(1_500), "최초 입금이 치른 매수는 현금을 줄이지 않는다"

    # 두 번째 이른 매수 — 최초 입금은 이미 10-05 로 당겨졌다. 기준은 여전히 등록일 11-02.
    r2 = _trade(uid, ticker="AMZN", type="BUY", q=10, price=220, date="2026-10-20")
    a2 = r2["initial_deposit_adjusted"]
    assert a2 is not None
    assert a2["original_date"] == "2026-11-02"
    assert (a2["previous_date"], a2["previous_q"]) == ("2026-10-05", pytest.approx(5_750))
    assert (a2["date"], a2["q"]) == ("2026-10-05", pytest.approx(7_950))
    assert "2026-10-20 매수는 포트폴리오 등록일(2026-11-02)보다 이르고" in a2["message"]
    assert "등록일(2026-10-05)" not in a2["message"], "이미 당겨진 날짜를 등록일로 불렀다 (N3)"
    assert _cash(uid) == pytest.approx(1_500)

    seed = _seed(uid)
    assert seed["date"] == "2026-10-05" and float(seed["q"]) == pytest.approx(7_950)
    assert prt._seed_origin(seed)[:2] == ("2026-11-02", pytest.approx(1_750))
    _assert_consistent(uid)

    # 등록일 이후 매수는 처음부터 보통 매수다
    r3 = _trade(uid, ticker="AMZN", type="BUY", q=1, price=230, date="2026-11-10")
    assert r3["initial_deposit_adjusted"] is None
    assert _cash(uid) == pytest.approx(1_500 - 230)
    _assert_consistent(uid)


def test_real_cash_that_is_not_enough_leaves_the_buy_to_the_seed(uid):
    """10-01 에 $1,000 만 입금돼 있으면 $4,000 매수를 치를 수 없다 — 최초 입금이 치른다.
    일부만 실제 현금에서 내게 나누지 않는다 (되돌리기가 금액을 알 수 없다)."""
    _register(uid)
    _trade(uid, ticker="CASH", type="DEPOSIT", q=1_000, date="2026-10-01")
    r = _trade(uid, ticker="AMZN", type="BUY", q=20, price=200, date="2026-10-05")
    assert r["initial_deposit_adjusted"] is not None
    assert _cash(uid) == pytest.approx(2_500)
    _assert_consistent(uid)


def test_a_later_pre_registration_deposit_also_counts_as_real_cash(uid):
    """등록일 전 입금이 매수보다 늦어도 그 돈이 매수를 치른다 — 원장 검증과 같은 규칙
    (나중 입금이 앞선 부족분을 메운다). 등록 입금(등록일)은 이 계산에 들어가지 않는다."""
    _register(uid)
    _trade(uid, ticker="CASH", type="DEPOSIT", q=10_000, date="2026-10-25")
    r = _trade(uid, ticker="AMZN", type="BUY", q=20, price=200, date="2026-10-05")
    assert r["initial_deposit_adjusted"] is None
    assert _cash(uid) == pytest.approx(11_500 - 4_000)
    _assert_consistent(uid)


def test_deleting_an_absorbed_buy_restores_the_seed(uid):
    """되돌리기 — 최초 입금에 넣은 매수를 지우면 최초 입금이 등록 때 값으로 돌아온다."""
    _register(uid)
    r = _trade(uid, ticker="AMZN", type="BUY", q=20, price=200, date="2026-10-05")
    assert r["initial_deposit_adjusted"] is not None
    prt.delete_trade_endpoint(r["record"]["id"], _auth=_auth(uid), market="US")
    seed = _seed(uid)
    assert (seed["date"], float(seed["q"]), seed["memo"]) == ("2026-11-02", pytest.approx(1_750), _SEED)
    assert _cash(uid) == pytest.approx(1_500)
    _assert_consistent(uid)


# ── 위반 문장의 종목 표기 — 한국은 이름 (DB 없음) ─────────────────────────────

@pytest.fixture
def kr_names(monkeypatch):
    """이름 사전 캐시 대역. 원천 조회(`name_map` — 네이버·KRX)는 부르면 안 된다."""
    from backend.services import korea_universe as ku
    names = {"035420.KS": "NAVER", "005930.KS": "삼성전자"}
    real = ku._common
    monkeypatch.setattr(ku, "_common",
                        lambda key, remember_empty=False: names if key == ku._NAME_KEY else real(key, remember_empty))
    monkeypatch.setattr(ku, "name_map", lambda: (_ for _ in ()).throw(
        AssertionError("위반 문장이 이름 사전 원천(네트워크)을 불렀다 — 락 안이다")))
    return names


def _t(i, date, ticker, typ, q, price=1.0):
    return {"id": i, "date": date, "ticker": ticker, "type": typ, "q": q, "price": price}


def test_a_korean_oversell_message_uses_the_name(kr_names):
    st = cl.replay_ledger([_t(1, "2026-11-20", "CASH", "DEPOSIT", 1_000_000),
                           _t(2, "2026-11-20", "035420.KS", "ADD", 5, 160_000),
                           _t(3, "2026-11-25", "035420.KS", "SOLD", 6, 165_000)], "KR")
    v = next(x for x in st.violations if x.kind == "position")
    msg = prt._violation_message(v, "KR")
    assert msg == "2026-11-25 시점 NAVER 보유 수량(5주)보다 많이 매도할 수 없습니다 (매도 6주)."
    assert "035420" not in msg


def test_a_korean_cash_shortfall_message_uses_the_name_and_won(kr_names):
    st = cl.replay_ledger([_t(1, "2026-11-20", "CASH", "DEPOSIT", 100_000),
                           _t(2, "2026-11-21", "005930.KS", "ADD", 2, 71_900)], "KR")
    v = next(x for x in st.violations if x.kind == "cash")
    msg = prt._violation_message(v, "KR")
    assert msg.startswith("현금이 부족합니다.")      # 화면이 이 문구로 경고 상자를 고른다
    assert "삼성전자 매수" in msg and "₩143,800" in msg and "₩100,000" in msg
    assert "005930" not in msg


def test_a_korean_unheld_sale_and_adjust_use_the_name(kr_names):
    st = cl.replay_ledger([_t(1, "2026-11-20", "035420.KS", "SOLD", 1, 160_000)], "KR")
    assert prt._violation_message(st.violations[0], "KR").startswith("NAVER 미보유")
    st2 = cl.replay_ledger([_t(1, "2026-11-20", "CASH", "DEPOSIT", 1_000_000),
                            _t(2, "2026-11-20", "035420.KS", "ADD", 1, 160_000),
                            _t(3, "2026-11-21", "035420.KS", "ADJUST", -3, -480_000)], "KR")
    adj = next(x for x in st2.violations if x.trade_type == "ADJUST")
    assert prt._violation_message(adj, "KR").startswith("NAVER 보유 수량이 부족합니다.")


def test_a_us_message_keeps_the_ticker(kr_names):
    st = cl.replay_ledger([_t(1, "2026-11-20", "MSFT", "SOLD", 1, 400.0)], "US")
    assert prt._violation_message(st.violations[0], "US").startswith("MSFT 미보유")


def test_an_unknown_korean_code_falls_back_to_the_code(kr_names):
    st = cl.replay_ledger([_t(1, "2026-11-20", "123456.KQ", "SOLD", 1, 1_000)], "KR")
    assert prt._violation_message(st.violations[0], "KR").startswith("123456.KQ 미보유")


def test_a_broken_name_cache_still_gives_a_sentence(monkeypatch, caplog):
    from backend.services import korea_universe as ku

    def boom(*_a, **_k):
        raise RuntimeError("cache down")
    monkeypatch.setattr(ku, "_common", boom)
    st = cl.replay_ledger([_t(1, "2026-11-20", "035420.KS", "SOLD", 1, 160_000)], "KR")
    assert prt._violation_message(st.violations[0], "KR").startswith("035420.KS 미보유")
    assert any("종목명 사전 조회 실패" in r.getMessage() for r in caplog.records)
