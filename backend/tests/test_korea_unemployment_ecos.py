"""한국 실업률은 한국은행 ECOS 에서 받는다 (운영자 결정 2026-12-04).

예전 출처 FRED(LRHUTTTTKRM156S, OECD 경유)는 두 달 늦어 12월 초에 '2026.09 기준' 이 나갔다.
ECOS 를 못 받으면 FRED 로 대체하되, 기준 월이 그대로 나가 늦은 값임이 드러나야 하고 출처 표식도 바뀐다.
"""
from backend.services import korea_macro as km
from backend.services import shared_cache


def _run(monkeypatch, unemp_series, fred=(2.6, "2026-09")):
    def fake_series(stat, cycle, item, months_back=26):
        if (stat, cycle, item) == km._UNEMP:
            return unemp_series
        return []
    monkeypatch.setattr(km, "_ecos_series", fake_series)
    monkeypatch.setattr(km, "_fred_unemployment", lambda: fred)
    monkeypatch.setattr(km, "_usdkrw", lambda: (1400.0, "2026-12-04"))
    monkeypatch.setattr(shared_cache, "get_or_fetch", lambda key, fetch, **kw: fetch())
    return km.get_korea_macro()


def test_unemployment_comes_from_ecos_seasonally_adjusted(monkeypatch):
    assert km._UNEMP == ("901Y027", "M", "I61BC/I28B")
    out = _run(monkeypatch, [("202609", 2.6), ("202610", 2.5)])
    assert out["unemployment"] == 2.5
    assert out["as_of"]["unemployment"] == "2026-10"
    assert out["source"] == "ECOS"


def test_falls_back_to_fred_with_its_own_month(monkeypatch):
    out = _run(monkeypatch, [])
    assert out["unemployment"] == 2.6
    assert out["as_of"]["unemployment"] == "2026-09"
    assert out["source"] == "ECOS+FRED"


def test_both_missing_is_none_not_zero(monkeypatch):
    out = _run(monkeypatch, [], fred=(None, None))
    assert out["unemployment"] is None
    assert out["as_of"]["unemployment"] is None
