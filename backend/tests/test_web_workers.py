"""
uvicorn 워커가 여럿일 때 (2026-12-08, Dockerfile WEB_CONCURRENCY).

프로세스가 둘이 되면 프로세스마다 갖는 것이 두 벌이 된다 — FMP 토큰 버킷, yfinance 동시 다운로드
세마포어와 sqlite 캐시 파일, DB 커넥션 풀, 기동 정비(스키마 DDL·잡 정리), 프로세스 안 스케줄러.
여기서는 각각이 의도대로 나뉘거나(FMP·yfinance), 일부러 나누지 않거나(DB 풀), 한 번만 도는지(기동
정비) 본다. DB·네트워크 없이. 진짜 프로세스 둘의 flock 은 리눅스에서만 돈다(운영 컨테이너).
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from backend import db
from backend.services import fmp

_REPO = Path(__file__).resolve().parents[2]
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32",
                                 reason="fcntl.flock·fork 는 유닉스에만 있다 (운영 컨테이너는 리눅스)")


# ── 워커 수 읽기 ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    (None, 1), ("", 1), ("1", 1), ("2", 2), ("4", 4), ("0", 1), ("-3", 1), ("two", 1),
])
def test_worker_count_comes_from_web_concurrency(raw, expected):
    env = {} if raw is None else {"WEB_CONCURRENCY": raw}
    assert db.web_workers(env) == expected
    assert fmp._workers(env) == expected, "fmp 와 db 가 워커 수를 다르게 읽는다"


def test_a_bad_worker_count_is_warned_once(caplog, monkeypatch):
    monkeypatch.setattr(db, "_warned_bad_workers", set())
    monkeypatch.setattr(fmp, "_warned_bad_workers", set())
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            db.web_workers({"WEB_CONCURRENCY": "lots"})
            fmp._workers({"WEB_CONCURRENCY": "lots"})
    said = [r.getMessage() for r in caplog.records if "WEB_CONCURRENCY" in r.getMessage()]
    assert len(said) == 2, f"같은 잘못된 값 경고가 반복됐다 (또는 빠졌다): {said}"


# ── DB 커넥션 상한: 워커마다, 나누지 않는다 ───────────────────────────────────

@pytest.mark.parametrize("workers", [None, "1", "2", "4"])
def test_pool_max_is_per_worker_and_not_split(workers):
    """요청·스레드풀·펼침 풀이 전부 프로세스마다라 커넥션 상한도 워커마다 그대로다 (리뷰 2026-12-08)."""
    env = {} if workers is None else {"WEB_CONCURRENCY": workers}
    assert db.default_pool_max(env) == 80
    assert db.default_pool_max({**env, "DB_POOL_MAX": "60"}) == 60


def test_pool_max_has_a_floor():
    assert db.default_pool_max({"DB_POOL_MAX": "1"}) == 4


def test_a_bad_pool_max_falls_back_to_the_default(caplog):
    with caplog.at_level(logging.WARNING):
        assert db.default_pool_max({"DB_POOL_MAX": "many", "WEB_CONCURRENCY": "2"}) == 80
    assert "DB_POOL_MAX" in caplog.text


def test_init_pool_keeps_the_full_cap_with_two_workers(monkeypatch):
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
    assert seen["maxconn"] == 80
    assert db._pool.minconn == 8                       # 유휴 유지 수도 워커마다


# ── FMP 속도 조절: 분당 내림, 초당 올림 ───────────────────────────────────────

def test_fmp_limits_are_unchanged_with_one_worker():
    assert fmp._rate_limits({}) == (5, 200)
    assert fmp._rate_limits({"WEB_CONCURRENCY": "1"}) == (5, 200)


def test_fmp_two_workers_split_the_instance_budget():
    assert fmp._rate_limits({"WEB_CONCURRENCY": "2"}) == (3, 100)


@pytest.mark.parametrize("workers", [2, 3, 4])
@pytest.mark.parametrize("per_min, per_sec", [(200, 5), (300, 10), (150, 3), (201, 1)])
def test_fmp_minute_total_never_grows_and_second_is_rounded_up(workers, per_min, per_sec):
    env = {"WEB_CONCURRENCY": str(workers),
           "FMP_MAX_PER_MINUTE": str(per_min), "FMP_MAX_PER_SECOND": str(per_sec)}
    s, m = fmp._rate_limits(env)
    assert m * workers <= per_min, "분당 합계가 늘었다 — 계정 한도(300)를 인스턴스 하나가 넘을 수 있다"
    assert m == per_min // workers
    # 초당은 올림: 합계가 설정 이상이되, 워커 수 - 1 을 넘게 늘지는 않는다.
    assert per_sec <= s * workers < per_sec + workers
    assert s >= 1 and m >= 1


def test_fmp_minute_budget_below_worker_count_is_warned(caplog):
    with caplog.at_level(logging.WARNING):
        s, m = fmp._rate_limits({"WEB_CONCURRENCY": "4", "FMP_MAX_PER_MINUTE": "2"})
    assert m == 1
    assert "FMP_MAX_PER_MINUTE" in caplog.text, "합계가 설정을 넘는데 말없이 지나갔다"


# ── yfinance: 동시 다운로드는 나누고, 캐시 파일은 워커마다 ─────────────────────

@pytest.fixture
def app_main():
    import backend.main as m
    return m


def test_yf_env_is_untouched_with_one_worker(app_main):
    assert app_main._per_worker_yf_env({}, 123) == {}
    assert app_main._per_worker_yf_env({"WEB_CONCURRENCY": "1", "YF_CONCURRENCY": "8"}, 123) == {}


def test_yf_env_with_two_workers(app_main):
    out = app_main._per_worker_yf_env({"WEB_CONCURRENCY": "2"}, 4242)
    assert out == {"YF_CONCURRENCY": "2", "YF_TZ_CACHE_DIR": "/tmp/py-yfinance-w4242"}
    out = app_main._per_worker_yf_env(
        {"WEB_CONCURRENCY": "3", "YF_CONCURRENCY": "8", "YF_TZ_CACHE_DIR": "/var/yf/"}, 7)
    assert out == {"YF_CONCURRENCY": "2", "YF_TZ_CACHE_DIR": "/var/yf-w7"}
    assert app_main._per_worker_yf_env({"WEB_CONCURRENCY": "8"}, 1)["YF_CONCURRENCY"] == "1", "하한 1"


def test_yf_env_leaves_a_bad_concurrency_for_market_cache_to_reject(app_main):
    out = app_main._per_worker_yf_env({"WEB_CONCURRENCY": "2", "YF_CONCURRENCY": "x"}, 9)
    assert "YF_CONCURRENCY" not in out, "잘못된 설정을 기본값으로 바꿔 숨겼다"
    assert out["YF_TZ_CACHE_DIR"].endswith("-w9")


def test_yf_env_reaches_market_cache_before_it_is_imported(tmp_path):
    """순서 계약: main 이 라우터(→ market_cache)를 import 하기 전에 환경을 바꿔야 market_cache 가 읽는다.
    새 프로세스에서 진짜 import 순서로 확인한다."""
    probe = (
        "import os, backend.main\n"
        "from backend.db import market_cache as mc\n"
        "print('|'.join([str(mc._YF_CONCURRENCY), mc._TZ_CACHE_DIR, str(os.getpid()),\n"
        "                os.environ.get('YF_CONCURRENCY', '-'), os.environ.get('YF_TZ_CACHE_DIR', '-')]))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "YF_CONCURRENCY"}
    env.update({"WEB_CONCURRENCY": "2", "YF_TZ_CACHE_DIR": str(tmp_path / "yf"),
                "PYTHONPATH": str(_REPO), "PYTHONIOENCODING": "utf-8"})
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", probe], cwd=str(_REPO), env=env,
                       capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert r.returncode == 0, r.stderr[-2000:]
    conc, cache_dir, pid, env_conc, env_dir = r.stdout.strip().splitlines()[-1].split("|")
    assert conc == "2", "market_cache 가 나누기 전 값(4)을 읽었다 — main 의 순서가 깨졌다"
    assert cache_dir == f"{tmp_path / 'yf'}-w{pid}"
    # uvicorn 감독도 앱을 import 하고 워커는 그 환경을 물려받는다 — 바꾼 값이 남으면 워커가 또 나눈다.
    assert (env_conc, env_dir) == ("-", str(tmp_path / "yf")), "환경을 되돌리지 않았다 — 워커가 두 번 나눈다"


# ── Dockerfile 계약 ───────────────────────────────────────────────────────────

def test_dockerfile_and_code_read_the_same_worker_variable(app_main):
    text = (_REPO / "Dockerfile").read_text(encoding="utf-8")
    cmd = [l for l in text.splitlines() if l.startswith("CMD ")]
    assert cmd and "--workers ${WEB_CONCURRENCY}" in cmd[-1], "uvicorn 이 WEB_CONCURRENCY 로 워커 수를 정하지 않는다"
    assert re.search(r"^ENV .*\bWEB_CONCURRENCY=1\b", text, re.M), "이미지 기본 워커 수가 1 이 아니다"
    # 권고한 시작 프로브 허용 시간 ≥ 240초(기본 TCP 프로브) > 두 번째 워커의 락 대기 상한.
    m = re.search(r"--startup-probe=\S*periodSeconds=(\d+)\S*failureThreshold=(\d+)", text)
    assert m, "Dockerfile 주석에 시작 프로브 권고가 없다"
    allowance = int(m.group(1)) * int(m.group(2))
    assert allowance >= 240, f"프로브 허용 {allowance}초 — 기본 TCP 프로브(240초)보다 짧다"
    assert app_main._STARTUP_LOCK_WAIT_SEC < allowance


# ── 기동 정비는 컨테이너에서 한 번 ────────────────────────────────────────────

def _lock_that_yields(value, waits=None):
    from contextlib import contextmanager

    @contextmanager
    def _lock(path, tag, wait):
        if waits is not None:
            waits.append(wait)
        yield value
    return _lock


@pytest.fixture
def two_workers(monkeypatch, tmp_path, app_main):
    """워커 2개 + 표식 디렉터리를 tmp 로. 락은 가짜(항상 잡힘) — Windows 에는 flock 이 없다."""
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    monkeypatch.setattr(app_main, "_container_file_lock", _lock_that_yields(True))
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
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    monkeypatch.setattr(app_main, "_container_file_lock", _lock_that_yields(None))
    calls = []
    for _ in range(2):
        app_main._once_per_container("schema", lambda: calls.append(1) or True)
    assert len(calls) == 2


def test_a_busy_lock_at_startup_runs_anyway_with_a_warning(monkeypatch, app_main, tmp_path, caplog):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    waits = []
    monkeypatch.setattr(app_main, "_container_file_lock", _lock_that_yields(False, waits))
    calls = []
    with caplog.at_level(logging.WARNING):
        assert app_main._once_per_container("schema", lambda: calls.append(1) or True) is True
    assert calls == [1], "기동 경로가 락을 못 잡았다고 정비를 건너뛰었다 — 기동이 멈추는 것보다 동시 실행이 낫다"
    assert waits == [app_main._STARTUP_LOCK_WAIT_SEC]
    assert "락 없이 진행" in caplog.text


def test_a_busy_lock_on_reconnect_skips_instead_of_waiting(monkeypatch, app_main, tmp_path):
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    waits = []
    monkeypatch.setattr(app_main, "_container_file_lock", _lock_that_yields(False, waits))
    calls = []
    got = app_main._once_per_container("schema", lambda: calls.append(1) or True,
                                       lock_wait=5.0, skip_if_busy=True)
    assert got is None and calls == []
    assert waits == [5.0]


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


def test_reconnect_while_a_sibling_holds_the_lock_does_not_block_or_cry_failure(
        monkeypatch, app_main, tmp_path):
    """기동 때 DB 가 없어 스키마를 못 했고, 재연결이 요청 스레드에서 올 때 형제가 적용 중이면
    짧게만 기다리고 건너뛴다 — '적용 실패' 오류도 남기지 않는다 (실패가 아니다)."""
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setenv("ENABLE_SCHEDULER", "false")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    waits = []
    monkeypatch.setattr(app_main, "_container_file_lock", _lock_that_yields(False, waits))
    hooks, schema_calls = [], []

    def _schema():
        schema_calls.append(1)
        return True

    with mock.patch("backend.db.init_pool", lambda *a, **kw: False), \
         mock.patch("backend.db.enable_auto_reconnect",
                    lambda on_reconnect=None: hooks.append(on_reconnect)), \
         mock.patch("backend.db.schema.init_schema", _schema), \
         mock.patch.object(app_main, "logger") as log:
        app_main.on_startup()
        assert hooks and callable(hooks[0])
        hooks[0]()                                          # 재연결
    assert schema_calls == [], "형제가 쥔 락을 무시하고 DDL 을 같이 돌렸다"
    assert waits == [app_main._RECONNECT_LOCK_WAIT_SEC]
    assert app_main._RECONNECT_LOCK_WAIT_SEC <= 10, "요청 스레드가 오래 기다린다 (Hosting 60초)"
    assert not log.error.called, f"건너뛴 것을 실패로 남겼다: {log.error.call_args_list}"


def test_reconnect_applies_the_schema_when_no_sibling_did(monkeypatch, app_main, tmp_path):
    """재연결 경로도 락이 비어 있으면 그대로 적용한다 (ISSUES Q-40 — 늦게 붙어도 스키마는 적용)."""
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setenv("ENABLE_SCHEDULER", "false")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    monkeypatch.setattr(app_main, "_container_file_lock", _lock_that_yields(True))
    hooks, schema_calls = [], []

    def _schema():
        schema_calls.append(1)
        return True

    with mock.patch("backend.db.init_pool", lambda *a, **kw: False), \
         mock.patch("backend.db.enable_auto_reconnect",
                    lambda on_reconnect=None: hooks.append(on_reconnect)), \
         mock.patch("backend.db.schema.init_schema", _schema):
        app_main.on_startup()
        hooks[0]()
        hooks[0]()                                          # 두 번째 재연결은 이 프로세스가 기억한다
    assert schema_calls == [1]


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


# ── 진짜 flock (리눅스) ───────────────────────────────────────────────────────

@_POSIX_ONLY
def test_real_flock_serialises_two_concurrent_callers(monkeypatch, app_main, tmp_path):
    """같은 프로세스의 두 스레드 — 파일을 따로 열면 서로 다른 열린 파일이라 flock 이 배타로 걸린다."""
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


def _child(tag: str, log_path: str, ok: bool) -> None:          # fork 된 자식 — 형제 워커 흉내
    import backend.main as m

    def _work():
        with open(log_path, "a") as f:
            f.write(f"s {os.getpid()}\n")
        time.sleep(0.4)
        with open(log_path, "a") as f:
            f.write(f"e {os.getpid()}\n")
        return ok

    m._once_per_container(tag, _work)


@_POSIX_ONLY
@pytest.mark.parametrize("ok", [True, False])
def test_real_flock_between_two_worker_processes(monkeypatch, app_main, tmp_path, ok):
    """진짜 상황 — 다른 PID, 같은 감독(이 프로세스). 성공이면 한 번만, 실패면 둘 다 돌되 차례로."""
    import multiprocessing as mp
    monkeypatch.setenv("WEB_CONCURRENCY", "2")
    monkeypatch.setattr(app_main, "_startup_marker_dir", lambda: tmp_path)
    log = tmp_path / "log.txt"
    ctx = mp.get_context("fork")
    ps = [ctx.Process(target=_child, args=("schema", str(log), ok)) for _ in range(2)]
    for p in ps:
        p.start()
    for p in ps:
        p.join(20)
    assert all(p.exitcode == 0 for p in ps)
    lines = log.read_text().split()
    events = [lines[i] for i in range(0, len(lines), 2)]
    pids = [lines[i] for i in range(1, len(lines), 2)]
    if ok:
        assert events == ["s", "e"], f"두 워커가 모두 돌았다: {lines}"
    else:
        assert events == ["s", "e", "s", "e"], f"두 워커가 겹쳐 돌았다: {lines}"
        assert pids[0] == pids[1] and pids[2] == pids[3] and pids[0] != pids[2]
