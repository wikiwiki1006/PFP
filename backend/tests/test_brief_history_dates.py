"""
과거 브리핑 목록의 제목에 **분석 날짜**가 있는가 (운영자 보고 2026-11-27, 미국·한국 둘 다).

이력 제목은 서버의 `report_title` 이 만들고, 화면(`lib/reportHistory.historyRowTitle`)은
서버 제목이 있으면 그것을 그대로 쓴다. 날짜는 `metadata.session` 에서만 읽었는데 그 값은
2026-11-24 부터 저장했다 — 그 전 브리핑(개발 DB 실측: 미국·한국 대부분)은 제목이
`전날 브리핑 (미국)` 뿐이었고, 서버 제목이 있으니 화면의 파일명 시각 해석도 돌지 않았다.

날짜의 뜻은 **브리핑이 다룬 세션**이다: metadata.session → 본문 첫 줄 머리말
(`# 📊 ALPHA TERMINAL DAILY BRIEF (2026년 11월 18일 (Wed) 정산(…))`) → 작성 시각을 그
시장 시간대 날짜로 (`… 작성`, 세션과 구별).
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.routers import reports
from backend.services.auth import current_user

US_HEAD = ("# 📊 ALPHA TERMINAL DAILY BRIEF (2026년 11월 18일 (Wed) 정산(미국 동부시간))\n\n"
           "## 1. 포트폴리오 전일 요약 (Portfolio Snapshot)\n")
KR_HEAD = ("# 📊 ALPHA TERMINAL DAILY BRIEF (2026년 10월 15일 (Thu) 정산(한국시간))\n\n"
           "## 1. 포트폴리오 전일 요약 (Portfolio Snapshot)\n")


def _brief(name, *, meta=None, head=None, created_at="2026-11-19T16:17:26+00:00"):
    return {"name": name, "type": "daily_brief", "metadata": meta or {"user_id": "u1"},
            "created_at": created_at, "size": 1_500, "head": head}


@pytest.mark.parametrize("row, market, title", [
    # 옛 행 — metadata 에 session 이 없다. 머리말의 날짜를 쓰고 요일은 한글로.
    (_brief("daily_brief_20261119_1617.md", head=US_HEAD), "US",
     "전날 브리핑 (미국) — 2026년 11월 18일 (수)"),
    (_brief("daily_brief_20261015_0741.md", head=KR_HEAD), "KR",
     "전날 브리핑 (한국) — 2026년 10월 15일 (목)"),
    # 새 행 — metadata.session 이 먼저다 (머리말과 달라도).
    (_brief("daily_brief_US_20261125_1357.md", meta={"session": "2026년 11월 24일 (화)"},
            head=US_HEAD), "US", "전날 브리핑 (미국) — 2026년 11월 24일 (화)"),
    # 머리말에도 날짜가 없다 — 작성 시각을 **그 시장 시간대**의 날짜로, '작성' 을 붙여.
    # 2026-11-18 23:30 UTC = 미국 동부 11-18 18:30 · 한국 11-19 08:30.
    (_brief("daily_brief_20261118_2330.md", head="# 전날 브리핑\n\n본문",
            created_at="2026-11-18T23:30:00+00:00"), "US",
     "전날 브리핑 (미국) — 2026년 11월 18일 (수) 작성"),
    (_brief("daily_brief_20261118_2330.md", head="# 전날 브리핑\n\n본문",
            created_at="2026-11-18T23:30:00+00:00"), "KR",
     "전날 브리핑 (한국) — 2026년 11월 19일 (목) 작성"),
    # 머리말을 안 실은 행(다른 경로)도 created_at 으로 날짜가 있다.
    (_brief("daily_brief_20261118_2330.md", created_at="2026-11-18T23:30:00+00:00"), "KR",
     "전날 브리핑 (한국) — 2026년 11월 19일 (목) 작성"),
])
def test_every_brief_title_has_its_date(row, market, title):
    assert reports.report_title(row, market) == title


def test_unreadable_created_at_is_logged_not_invented(caplog):
    """날짜를 모르면 지어내지 않는다 — 날짜 없는 제목 + 경고 (§2.3)."""
    row = _brief("daily_brief_x.md", created_at="not-a-date")
    with caplog.at_level("WARNING"):
        assert reports.report_title(row, "US") == "전날 브리핑 (미국)"
    assert any("created_at" in r.getMessage() for r in caplog.records)


def test_history_route_titles_old_rows_with_dates(monkeypatch):
    """경로 끝까지 — 옛 행 셋이 전부 날짜가 든 제목으로 나가고, 본문 머리는 응답에 없다."""
    rows = [_brief("daily_brief_20261119_1617.md", head=US_HEAD),
            _brief("daily_brief_20261118_2330.md", head="# 전날 브리핑\n",
                   created_at="2026-11-18T23:30:00+00:00"),
            _brief("daily_brief_US_20261125_1357.md",
                   meta={"session": "2026년 11월 24일 (화)"}, head=US_HEAD)]
    seen = {}

    def fake_list(uid, report_type=None, limit=30, market="US"):
        seen["market"] = market
        return rows

    monkeypatch.setattr(reports, "list_reports", fake_list)
    app = FastAPI()
    app.include_router(reports.router)
    app.dependency_overrides[current_user] = lambda: {"uid": "u1"}
    c = TestClient(app)
    out = c.get("/api/reports/daily-brief/history?market=US").json()
    assert seen["market"] == "US"
    assert [h["title"] for h in out] == [
        "전날 브리핑 (미국) — 2026년 11월 18일 (수)",
        "전날 브리핑 (미국) — 2026년 11월 18일 (수) 작성",
        "전날 브리핑 (미국) — 2026년 11월 24일 (화)",
    ]
    assert all("head" not in h for h in out)
    # 전체 이력에도 같은 제목, 본문 머리는 싣지 않는다.
    allh = c.get("/api/reports/history?market=US").json()
    assert allh[0]["title"] == "전날 브리핑 (미국) — 2026년 11월 18일 (수)"
    assert all("head" not in h for h in allh)


def test_brief_file_title_reads_the_session_from_the_body(monkeypatch):
    """이력에서 연 브리핑의 제목도 같은 날짜 — 예전에는 날짜 없이 `전날 브리핑 (한국)`."""
    monkeypatch.setattr(reports, "get_report_content", lambda fn, uid: KR_HEAD + "본문")
    app = FastAPI()
    app.include_router(reports.router)
    app.dependency_overrides[current_user] = lambda: {"uid": "u1"}
    r = TestClient(app).get("/api/reports/daily-brief/file/daily_brief_20261015_0741.md?market=KR")
    assert r.status_code == 200
    assert r.json()["title"] == "전날 브리핑 (한국) — 2026년 10월 15일 (목)"


# ── 실DB: 저장소가 브리핑 본문 머리를 싣는가 ──────────────────────────────────────
#
# `head` 는 SQL(`left(content, 300)`)이 만든다 — 커서를 모킹하면 내가 SQL 을 어떻게
# 읽었는지만 검증된다. 붙는 DB 는 `live_db` 가 확인한다.

_PREFIX = "__TEST_BRIEFDATE_"
UID = f"{_PREFIX}u"


@pytest.fixture
def brief_user(live_db):
    from backend.db import get_conn
    from backend.db import users_repo as ur

    def purge():
        with get_conn() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM reports WHERE LEFT(user_id, %s) = %s", (len(_PREFIX), _PREFIX))
            cur.execute("DELETE FROM users WHERE LEFT(id, %s) = %s", (len(_PREFIX), _PREFIX))

    purge()
    assert ur.upsert_user(UID, email=f"{UID}@example.com") is True
    yield UID
    purge()


def test_list_reports_carries_brief_head_per_market(brief_user):
    from backend.db import reports_repo as rr
    assert rr.save_report("daily_brief_20261119_1617.md", US_HEAD + "x" * 2000,
                          report_type="daily_brief", metadata={"user_id": brief_user},
                          user_id=brief_user, market="US") is not None
    assert rr.save_report("daily_brief_20261015_0741.md", KR_HEAD,
                          report_type="daily_brief", metadata={"user_id": brief_user},
                          user_id=brief_user, market="KR") is not None
    assert rr.save_report(f"{_PREFIX}lens.md", "# 종목 리포트", report_type="equity_research",
                          metadata={"ticker": "AAPL"}, user_id=brief_user, market="US") is not None

    us = rr.list_reports(brief_user, report_type="daily_brief", market="US")
    kr = rr.list_reports(brief_user, report_type="daily_brief", market="KR")
    assert [r["name"] for r in us] == ["daily_brief_20261119_1617.md"]   # 시장 격리
    assert [r["name"] for r in kr] == ["daily_brief_20261015_0741.md"]
    assert us[0]["head"] == (US_HEAD + "x" * 2000)[:300]                  # 머리만, 본문 전체 아님
    assert reports.report_title(us[0], "US") == "전날 브리핑 (미국) — 2026년 11월 18일 (수)"
    assert reports.report_title(kr[0], "KR") == "전날 브리핑 (한국) — 2026년 10월 15일 (목)"
    # 다른 종류는 본문을 읽지 않는다.
    lens = [r for r in rr.list_reports(brief_user, market="US") if r["type"] == "equity_research"]
    assert lens and lens[0]["head"] is None
