"""
기동·종료가 lifespan 으로 돈다 (ISSUES O-4).

`@app.on_event("startup"/"shutdown")` 은 FastAPI 에서 deprecated 다. 옮길 때
지켜야 하는 것은 **순서와 실패 동작**이다:

  · 기동 → 서비스 → 종료. 기동 내용(런타임 가드 이후의 DB 풀·스키마 1회·
    자동 재연결·잡 정리)은 `main.on_startup()` 그대로다 — 그 내용은
    test_schema_failure_is_visible 가 직접 부른다.
  · 기동이 예외를 올리면 앱은 뜨지 않고, 종료 단계도 돌지 않는다
    (Starlette 기본 lifespan 이 on_event 핸들러를 부르던 방식과 같다).

여기서는 진짜 DB·스케줄러를 건드리지 않도록 두 함수를 바꿔 끼우고
lifespan 이 그것들을 부르는지만 잰다.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import backend.main as app_main


def test_no_deprecated_on_event_handlers_remain():
    """on_event 로 등록된 핸들러가 없어야 한다 — 있으면 lifespan 과 둘 중
    하나만 돌거나(Starlette 는 lifespan 이 있으면 on_event 를 무시한다)
    deprecated 경로가 그대로 남은 것이다."""
    assert app_main.app.router.on_startup == [], (
        "startup is still registered through the deprecated @app.on_event"
    )
    assert app_main.app.router.on_shutdown == [], (
        "shutdown is still registered through the deprecated @app.on_event"
    )


def test_lifespan_runs_startup_then_shutdown(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(app_main, "on_startup", lambda: calls.append("startup"))
    monkeypatch.setattr(app_main, "on_shutdown", lambda: calls.append("shutdown"))

    with TestClient(app_main.app):
        assert calls == ["startup"], f"startup did not run before serving: {calls}"
    assert calls == ["startup", "shutdown"], f"shutdown did not run on exit: {calls}"


def test_a_failing_startup_stops_the_app_and_skips_shutdown(monkeypatch):
    """기동 실패는 삼키지 않는다 — 운영 런타임 가드 같은 거부가 '뜬 척' 하면
    안 된다. 종료는 기동이 끝난 뒤에만 돈다 (on_event 때와 같다)."""
    calls: list[str] = []

    def boom():
        calls.append("startup")
        raise RuntimeError("기동 실패")

    monkeypatch.setattr(app_main, "on_startup", boom)
    monkeypatch.setattr(app_main, "on_shutdown", lambda: calls.append("shutdown"))

    with pytest.raises(RuntimeError, match="기동 실패"):
        with TestClient(app_main.app):
            pass
    assert calls == ["startup"], f"shutdown ran after a failed startup: {calls}"


def _drive_lifespan_then_cancel(app) -> None:
    """ASGI lifespan 을 직접 몰아 기동 완료까지 보낸 뒤 그 태스크를 취소한다 —
    강제 종료(asyncio.run 이 남은 태스크를 취소)에서 일어나는 일이다."""
    import asyncio

    async def run():
        inbox: asyncio.Queue = asyncio.Queue()
        await inbox.put({"type": "lifespan.startup"})
        sent: list[str] = []

        async def receive():
            return await inbox.get()

        async def send(msg):
            sent.append(msg["type"])

        task = asyncio.create_task(
            app({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}}, receive, send)
        )
        for _ in range(500):
            if "lifespan.startup.complete" in sent:
                break
            await asyncio.sleep(0.01)
        assert "lifespan.startup.complete" in sent, f"startup never completed: {sent}"
        task.cancel()
        try:
            await task
        except BaseException:  # 취소가 그대로 올라오는 것은 정상
            pass

    asyncio.run(run())


def test_shutdown_still_runs_when_the_lifespan_task_is_cancelled(monkeypatch):
    """기동이 끝난 뒤 lifespan 태스크가 취소돼도 종료(풀 반납·스케줄러 정지)는
    돈다. on_event 시절 Starlette 기본 lifespan 이 그랬다 — try/finally 없이
    `on_startup(); yield; on_shutdown()` 이면 취소 때 종료를 건너뛴다."""
    calls: list[str] = []
    monkeypatch.setattr(app_main, "on_startup", lambda: calls.append("startup"))
    monkeypatch.setattr(app_main, "on_shutdown", lambda: calls.append("shutdown"))

    _drive_lifespan_then_cancel(app_main.app)
    assert calls == ["startup", "shutdown"], f"shutdown skipped on cancellation: {calls}"
