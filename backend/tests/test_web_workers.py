"""
uvicorn 워커가 여럿일 때 인스턴스 합계가 늘지 않는가 (2026-12-08, Dockerfile WEB_CONCURRENCY).

프로세스가 둘이 되면 프로세스마다 갖는 것이 두 벌이 된다 — DB 커넥션 풀 상한, FMP 토큰 버킷,
기동 정비(스키마 DDL·잡 정리), 프로세스 안 스케줄러. 그대로 두면 인스턴스 하나가 FMP 분당 400 을
보내 계정 한도 300 을 혼자 넘고, 두 워커의 스키마 DDL 이 겹쳐 DeadlockDetected 로 한쪽이 "적용 실패"
를 남긴다. 여기서는 그 넷이 워커 수를 읽어 나눠 갖거나 한 번만 도는지 본다. DB·네트워크 없이.
"""
from __future__ import annotations

import logging
import threading
import time
from unittest import mock

import pytest

from backend import db
from backend.services import fmp


# ── 워커 수 읽기 ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    (None, 1), ("", 1), ("1", 1), ("2", 2), ("4", 4), ("0", 1), ("-3", 1), ("two", 1),
])
def test_worker_count_comes_from_web_concurrency(raw, expected):
    env = {} if raw is None else {"WEB_CONCURRENCY": raw}
    assert db.web_workers(env) == expected
    assert fmp._workers(env) == expected, "fmp 와 db 가 워커 수를 다르게 읽는다"


# ── DB 커넥션 상한 ────────────────────────────────────────────────────────────

def test_pool_max_is_unchanged_with_one_worker():
    assert db.default_pool_max({}) == 80
    assert db.default_pool_max({"WEB_CONCURRENCY": "1"}) == 80
    assert db.default_pool_max({"DB_POOL_MAX": "60"}) == 60


@pytest.mark.parametrize("workers", [2, 3, 4, 5])
@pytest.mark.parametrize("total", [80, 81, 100, 30])
def test_pool_max_is_split_so_the_instance_total_never_grows(workers, total):
    per = db.default_pool_max({"WEB_CONCURRENCY": str(workers), "DB_POOL_MAX": str(total)})
    assert per * workers <= total, f"워커 {workers}개 × {per} 가 인스턴스 합계 {total} 를 넘는다"
    assert per >= total // workers


def test_pool_max_two_workers_default_is_forty_each():
    assert db.default_pool_max({"WEB_CONCURRENCY": "2"}) == 40


def test_pool_max_has_a_floor():
    assert db.default_pool_max({"WEB_CONCURRENCY": "8", "DB_POOL_MAX": "10"}) == 4


def test_a_bad_pool_max_falls_back_to_the_default(caplog):
    with caplog.at_level(logging.WARNING):
        assert db.default_pool_max({"DB_POOL_MAX": "many", "WEB_CONCURRENCY": "2"}) == 40
    assert "DB_POOL_MAX" in caplog.text


def test_init_pool_uses_the_per_worker_share(monkeypatch):
    seen = {}

    class _Pool:
        def __init__(self, minconn, maxconn, **kw):
            seen["maxconn"] = maxconn
            self.minconn, self.maxconn = minconn, maxconn

    monkeypatch.setattr(db, "_PSYCOPG2_OK", True)
    monkeypatch.setattr(db, "ThreadedConnectionPool", _Pool)
    monkeypatch.setattr(db, "_pool", db._pool)        # 끝나면 원래 풀로 되돌린다
    monkeypatch.delenv("DB_POOL_MAX", raising=False)
    monkeypatch.delenv("DB_POOL_KEEP_IDLE", raising=False)
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    assert db.init_pool() is True
    assert seen["maxconn"] == 40
    # 유휴 유지 수(8)는 워커마다다 — 요청 하나의 펼침 폭은 그 프로세스 안의 일이다.
    assert db._pool.minconn == 8


# ── FMP 속도 조절 ─────────────────────────────────────────────────────────────

def test_fmp_limits_are_unchanged_with_one_worker():
    assert fmp._rate_limits({}) == (5, 200)
    assert fmp._rate_limits({"WEB_CONCURRENCY": "1"}) == (5, 200)


def test_fmp_two_workers_split_the_instance_budget():
    assert fmp._rate_limits({"WEB_CONCURRENCY": "2"}) == (2, 100)


@pytest.mark.parametrize("workers", [2, 3, 4])
@pytest.mark.parametrize("per_min, per_sec", [(200, 5), (300, 10), (150, 3)])
def test_fmp_instance_total_never_grows(workers, per_min, per_sec):
    env = {"WEB_CONCURRENCY": str(workers),
           "FMP_MAX_PER_MINUTE": str(per_min), "FMP_MAX_PER_SECOND": str(per_sec)}
    s, m = fmp._rate_limits(env)
    assert m * workers <= per_min, "분당 합계가 늘었다 — 계정 한도(300)를 인스턴스 하나가 넘을 수 있다"
    assert s * workers <= max(per_sec, workers), "초당 합계가 늘었다"
    assert s >= 1 and m >= 1


# ── 기동 정비는 컨테이너에서 한 번 ────────────────────────────────────────────

@pytest.fixture
def app_main():
    import backend.main as m
    return m


@pytest.fixture
def two_workers(monkeypatch, tmp_path, app_main):
    """워커 2개 + 표식 디렉터리를 tmp 로. 락은 가짜(항상 잡힘) — Windows 에는 flock 이 없다."""
    from contextlib import contextmanager

    @contextmanager
    def _fake_lock(path, tag):
        yield True

    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    monkeypatch.setattr(app_main, "_container_file_lock", _fake_lock)
    return tmp_path


def test_one_worker_runs_every_time(monkeypatch, app_main, tmp_path):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    calls = []
    for _ in range(2):
        assert app_main._once_per_container("t", lambda: calls.append(1) or True) is True
    assert len(calls) == 2, "워커 1개인데 기동 정비를 건너뛰었다 — 예전 동작이 바뀌면 안 된다"
    assert not list(tmp_path.iterdir()), "워커 1개인데 표식을 남겼다"


def test_the_second_worker_skips_what_the_first_finished(two_workers, app_main):
    calls = []
    assert app_main._once_per_container("schema", lambda: calls.append(1) or True) is True
    assert app_main._once_per_container("schema", lambda: calls.append(2) or True) is True
    assert calls == [1]


def test_a_failure_leaves_no_marker_so_the_next_worker_retries(two_workers, app_main):
    calls = []
    assert app_main._once_per_container("schema", lambda: calls.append(1) or False) is False
    assert app_main._once_per_container("schema", lambda: calls.append(2) or True) is True
    assert calls == [1, 2]


def test_the_marker_belongs_to_one_supervisor(two_workers, app_main, monkeypatch):
    """다음 기동(다른 감독 프로세스)에는 다시 적용한다 — 새 코드의 DDL 을 건너뛰면 안 된다."""
    calls = []
    monkeypatch.setattr(app_main.os, "getppid", lambda: 1111)
    app_main._once_per_container("schema", lambda: calls.append(1) or True)
    monkeypatch.setattr(app_main.os, "getppid", lambda: 2222)
    app_main._once_per_container("schema", lambda: calls.append(2) or True)
    assert calls == [1, 2]


def test_tags_are_independent(two_workers, app_main):
    calls = []
    app_main._once_per_container("schema", lambda: calls.append("s") or True)
    app_main._once_per_container("purge-jobs", lambda: calls.append("p") or True)
    assert calls == ["s", "p"]


def test_without_flock_it_runs_as_before(monkeypatch, app_main, tmp_path):
    """락이 없는 OS 에서는 표식도 믿지 않는다 — 동시에 돌던 예전 동작 그대로."""
    from contextlib import contextmanager

    @contextmanager
    def _no_lock(path, tag):
        yield None

    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    monkeypatch.setattr(app_main, "_container_file_lock", _no_lock)
    calls = []
    for _ in range(2):
        app_main._once_per_container("schema", lambda: calls.append(1) or True)
    assert len(calls) == 2


def _run_startup(app_main, schema_calls, purge_calls):
    def _schema():
        schema_calls.append(1)
        return True

    with mock.patch("backend.db.init_pool", lambda *a, **kw: True), \
         mock.patch("backend.db.enable_auto_reconnect", lambda **kw: None), \
         mock.patch("backend.db.schema.init_schema", _schema), \
         mock.patch("backend.routers.reports._store") as store:
        store.purge_stale.side_effect = lambda: purge_calls.append(1) or 0
        app_main.on_startup()


def test_two_workers_starting_apply_the_schema_once(two_workers, app_main, monkeypatch):
    monkeypatch.setenv("ENABLE_SCHEDULER", "false")
    schema_calls, purge_calls = [], []
    _run_startup(app_main, schema_calls, purge_calls)      # 워커 1
    _run_startup(app_main, schema_calls, purge_calls)      # 워커 2 (같은 감독)
    assert schema_calls == [1], "두 워커가 모두 스키마 DDL 을 돌렸다"
    assert purge_calls == [1], "두 워커가 모두 잡 정리를 돌렸다"


def test_the_in_process_scheduler_stays_off_with_two_workers(two_workers, app_main, monkeypatch):
    monkeypatch.setenv("ENABLE_SCHEDULER", "true")
    with mock.patch("backend.db.scheduler.start") as start, \
         mock.patch("backend.db.scheduler.trigger_sp500_if_missed") as trigger, \
         mock.patch.object(app_main, "_prefetch_common_tickers") as prefetch, \
         mock.patch.object(app_main, "logger") as log:
        _run_startup(app_main, [], [])
    assert not start.called and not trigger.called and not prefetch.called, \
        "워커 2개인데 프로세스 안 스케줄러가 켜졌다 — 같은 수집이 워커 수만큼 돈다"
    said = " ".join(str(c) for c in log.error.call_args_list)
    assert "WEB_CONCURRENCY=1" in said, f"꺼진 이유와 켜는 법을 남기지 않았다: {said!r}"


@pytest.mark.skipif(not hasattr(__import__("os"), "fork") or __import__("sys").platform == "win32",
                    reason="fcntl.flock 은 유닉스에만 있다 (운영 컨테이너는 리눅스)")
def test_real_flock_serialises_two_concurrent_callers(monkeypatch, app_main, tmp_path):
    """진짜 flock — 두 스레드가 같은 파일을 따로 열면 서로 다른 열린 파일이라 flock 이 배타로 걸린다."""
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    inside, peak, calls = [0], [0], []
    guard = threading.Lock()

    def _work():
        with guard:
            inside[0] += 1
            peak[0] = max(peak[0], inside[0])
        time.sleep(0.3)
        calls.append(1)
        with guard:
            inside[0] -= 1
        return True

    ts = [threading.Thread(target=app_main._once_per_container, args=("schema", _work)) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert peak[0] == 1, "두 호출이 동시에 안에 있었다"
    assert calls == [1], "뒤 호출이 표식을 보고 건너뛰지 않았다"
