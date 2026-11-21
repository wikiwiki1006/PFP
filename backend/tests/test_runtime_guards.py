"""
운영에서 인증이 빠진 채 기동하는 것을 main.py 가 거부하는지.

두 변수가 문제다.

  FIREBASE_AUTH_EMULATOR_HOST  firebase_admin 이 이 변수를 보면 ID 토큰의 서명
                               검증을 건너뛴다 — 운영에 들어가면 누구나 토큰을
                               위조해 임의 사용자로 들어온다 (§7.8, ISSUES S-5).
  ALLOW_INSECURE_DEV_AUTH      코드에서 없앤 우회 스위치. 배포 설정에 참으로
                               남아 있으면 그 설정이 낡았다는 뜻이다 (ISSUES S-4).

deploy.sh 에 에뮬레이터 가드가 있지만 Cloud Run 배포는 그 스크립트를 거치지
않는다. 그래서 가드는 앱이 만들어지기 **전** import 시점에 돈다 — 막히면
프로세스가 뜨지 않으므로 "보호가 빠진 채 200" 인 상태가 생기지 않는다.

`os.environ` 을 흉내내지 않는다. 판정 함수가 매핑을 받으므로 dict 로 직접
묻는다 — main 을 다시 import 할 필요가 없다.
"""
from __future__ import annotations

import ast
import pathlib

import pytest

from backend.main import _refuse_unsafe_runtime

MAIN_PY = pathlib.Path(__file__).resolve().parent.parent / "main.py"


# ── 운영 + 위험 변수 → 거부 ──────────────────────────────────────────────────

@pytest.mark.parametrize("platform", [
    {"K_SERVICE": "pfp-backend"},
    {"GAE_ENV": "standard"},
])
def test_managed_runtime_with_emulator_host_refuses(platform):
    with pytest.raises(RuntimeError, match="FIREBASE_AUTH_EMULATOR_HOST"):
        _refuse_unsafe_runtime({**platform, "FIREBASE_AUTH_EMULATOR_HOST": "127.0.0.1:9099"})


@pytest.mark.parametrize("value", ["1", "true", "yes", "TRUE", " Yes "])
def test_managed_runtime_with_stale_dev_switch_refuses(value):
    with pytest.raises(RuntimeError, match="ALLOW_INSECURE_DEV_AUTH"):
        _refuse_unsafe_runtime({"K_SERVICE": "pfp-backend", "ALLOW_INSECURE_DEV_AUTH": value})


# ── 운영 + 깨끗한 환경 → 통과 ────────────────────────────────────────────────

def test_managed_runtime_clean_env_passes():
    _refuse_unsafe_runtime({"K_SERVICE": "pfp-backend"})


def test_managed_runtime_tolerates_empty_or_false_values():
    """빈 문자열은 '설정 안 됨' 이고, false 는 꺼진 스위치다 — 둘 다 거부 사유가 아니다."""
    _refuse_unsafe_runtime({
        "K_SERVICE": "pfp-backend",
        "FIREBASE_AUTH_EMULATOR_HOST": "   ",
        "ALLOW_INSECURE_DEV_AUTH": "false",
    })


# ── 로컬 → 건드리지 않는다 ───────────────────────────────────────────────────

def test_local_with_emulator_passes():
    """에뮬레이터는 로컬 개발의 정상 경로다 (./dev.sh --auth-emulator)."""
    _refuse_unsafe_runtime({"FIREBASE_AUTH_EMULATOR_HOST": "127.0.0.1:9099"})


def test_local_with_dev_switch_passes():
    """로컬에서는 거부할 것이 없다 — 스위치를 읽는 코드가 없으니 아무 일도 안 일어난다."""
    _refuse_unsafe_runtime({"ALLOW_INSECURE_DEV_AUTH": "true"})


def test_empty_env_passes():
    _refuse_unsafe_runtime({})


# ── 가드가 실제로 앱보다 먼저 불리는지 ───────────────────────────────────────

def test_guard_runs_at_import_before_app_is_created():
    """`_refuse_unsafe_runtime(os.environ)` 이 모듈 최상위에, `app = FastAPI(...)` 보다
    앞에 있어야 한다. 함수만 있고 부르지 않으면 가드가 아니다 — 그 결함은 실행으로는
    드러나지 않으므로(로컬에서는 항상 통과) 소스에서 본다."""
    tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"))
    call_line = app_line = None
    for node in tree.body:
        if (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "_refuse_unsafe_runtime"):
            args = node.value.args
            assert len(args) == 1 and ast.unparse(args[0]) == "os.environ"
            call_line = node.lineno
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "app" for t in node.targets)):
            app_line = app_line or node.lineno
    assert call_line is not None, "main.py 가 _refuse_unsafe_runtime(os.environ) 을 부르지 않는다"
    assert app_line is not None
    assert call_line < app_line, "가드가 app 생성보다 뒤에 있다"
