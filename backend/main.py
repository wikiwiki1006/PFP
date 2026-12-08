"""
backend/main.py
────────────────
FastAPI 앱 진입점.
개발: uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000
배포: APP_ENV=production ALLOWED_ORIGINS=https://yourdomain.com uvicorn backend.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import json
import logging
import math
import os

import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any, Mapping

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse

# ── 환경 설정 ─────────────────────────────────────────────────────────────────
APP_ENV = os.getenv("APP_ENV", "development")  # "development" | "production"
_is_prod = APP_ENV == "production"


# ── 운영에서 인증이 빠진 채 뜨는 것을 막는다 ───────────────────────────────────
#
# 앱을 만들기 전에, import 시점에 돈다. 여기서 막히면 프로세스가 기동 자체를
# 못 하므로 "보호가 빠진 채 200 을 돌려주는" 상태(§1.3(c))가 생기지 않는다.
#
# · FIREBASE_AUTH_EMULATOR_HOST — firebase_admin 은 이 변수가 보이면 ID 토큰의
#   **서명 검증을 건너뛴다** (_token_gen.py: `if emulated: verified_claims =
#   payload`, kid·alg 검사도 `not emulated` 조건이라 같이 빠진다). 남는 검사는
#   aud/iss/sub 뿐이고 셋 다 호출자가 스스로 적는 값이라, 운영에 이 변수가
#   들어가면 누구나 토큰을 위조해 임의 사용자로 들어온다. deploy.sh 에 같은
#   가드가 있지만 그건 cloudflared 경로만 본다 — Cloud Run 배포(gcloud run
#   deploy)는 그 스크립트를 거치지 않는다 (ISSUES S-5). 그래서 기동 시점에 본다.
# · ALLOW_INSECURE_DEV_AUTH — 코드에서 **없앴다** (services/auth.py). 켜면 토큰
#   없이 X-User-Id 헤더를 믿던 스위치다. 이제 읽는 곳이 없으니 켜 둬도 동작은
#   안 하지만, 배포 설정에 이 값이 참으로 남아 있다는 것은 그 설정이 낡았다는
#   뜻이다. 조용히 무시하면 다음에 누가 스위치를 되살리는 순간 바로 열린다 —
#   낡은 설정은 고치게 만든다.
#
# 운영 판별은 K_SERVICE(Cloud Run)·GAE_ENV(App Engine) 다 — 플랫폼이 자동으로
# 넣어 주므로 "운영이라고 적는 걸 잊은" 경우가 없다. 로컬은 건드리지 않는다:
# 에뮬레이터는 로컬 개발의 정상 경로다 (§7.8).
def _refuse_unsafe_runtime(env: Mapping[str, str]) -> None:
    """운영 런타임에 인증을 무력화하는 변수가 있으면 RuntimeError — 기동 거부."""
    managed = bool(env.get("K_SERVICE") or env.get("GAE_ENV"))
    if not managed:
        return
    if (env.get("FIREBASE_AUTH_EMULATOR_HOST") or "").strip():
        raise RuntimeError(
            "기동 거부: 운영 환경(K_SERVICE/GAE_ENV)에 FIREBASE_AUTH_EMULATOR_HOST 가 "
            "설정돼 있습니다. 에뮬레이터 모드에서는 ID 토큰 서명 검증이 생략돼 누구나 "
            "토큰을 위조해 임의 사용자로 로그인할 수 있습니다. 배포 설정에서 이 변수를 "
            "제거한 뒤 다시 배포하세요 (CLAUDE.md §7.8)."
        )
    if (env.get("ALLOW_INSECURE_DEV_AUTH") or "").strip().lower() in ("1", "true", "yes"):
        raise RuntimeError(
            "기동 거부: 운영 환경(K_SERVICE/GAE_ENV)에 ALLOW_INSECURE_DEV_AUTH 가 켜져 "
            "있습니다. 이 스위치는 코드에서 제거됐으므로(services/auth.py) 이 값이 남아 "
            "있는 배포 설정은 낡은 것입니다. 배포 설정에서 변수를 제거한 뒤 다시 배포하세요."
        )


_refuse_unsafe_runtime(os.environ)


# ── 워커가 여럿이면 yfinance 설정을 워커별로 (라우터 import 전에) ─────────────────
#
# `db/market_cache` 는 import 때 두 값을 읽는다 — 동시 다운로드 세마포어 `YF_CONCURRENCY`(기본 4)와
# sqlite 캐시(tz·쿠키·isin) 위치 `YF_TZ_CACHE_DIR`(기본 /tmp/py-yfinance). 둘 다 프로세스마다 따로라
# uvicorn 워커가 여럿이면(`WEB_CONCURRENCY`, Dockerfile) 성질이 바뀐다 (리뷰 2026-12-08):
#   · 세마포어가 워커마다 4 → 인스턴스 8. yfinance 는 IP 단위로 막고 한국 시세·재무는 전부 이 경로다
#     (CLAUDE.md §3). 그래서 워커가 여럿이면 YF_CONCURRENCY 를 **인스턴스 합계**로 보고 워커 수로 내림
#     나눈다(하한 1). 워커 2개: 2 씩, 합계 4 (예전과 같다).
#   · 캐시 파일을 두 프로세스가 같이 쓰면 market_cache._SafeYfCache 의 프로세스 안 잠금이 듣지 않아
#     sqlite busy 대기 중 다른 스레드가 '캐시 없이 진행' 으로 빠지고(쿠키를 다시 받는다), 다시 뜬 워커의
#     import 시 `_repair_yf_cache_dir` 가 형제 워커가 막 만든 파일을 '테이블 없음' 으로 지울 수 있다.
#     그래서 워커마다 자기 디렉터리를 쓴다 (`<기본>-w<pid>`). 캐시는 속도용이라 워커마다 한 번 더 받을 뿐이다.
# 워커 1개면 아무것도 바꾸지 않는다 — 예전과 같다. market_cache 가 import 되기 **전**이어야 하므로
# 라우터 import 보다 위에 둔다 (테스트가 하위 프로세스로 이 순서를 확인한다).
def _per_worker_yf_env(env: Mapping[str, str], pid: int) -> dict:
    """워커가 여럿일 때 이 워커가 써야 할 yfinance 환경변수. 워커 1개면 빈 dict."""
    from backend.db import web_workers
    w = web_workers(env)
    if w <= 1:
        return {}
    base = (env.get("YF_TZ_CACHE_DIR") or "").strip() or "/tmp/py-yfinance"
    out = {"YF_TZ_CACHE_DIR": f"{base.rstrip('/')}-w{pid}"}
    raw = (env.get("YF_CONCURRENCY") or "").strip()
    try:
        total = int(raw) if raw else 4
    except ValueError:
        return out              # 잘못된 값은 그대로 둔다 — market_cache 가 예전처럼 import 때 드러낸다
    out["YF_CONCURRENCY"] = str(max(1, total // w))
    return out


# 환경은 market_cache 를 import 하는 **그 순간에만** 바꾸고 되돌린다. uvicorn 0.49 는 워커를 띄우기 전에
# 감독 프로세스에서도 앱을 import 하고(main.run → config.load_app), 워커는 spawn 으로 감독의 환경을
# 물려받는다 — 바꾼 채 두면 워커가 이미 나눈 값을 또 나누고(4 → 2 → 1) 디렉터리 이름이 겹겹이 붙었다
# (로컬 스모크 실측 2026-12-08).
_PER_WORKER_ENV = _per_worker_yf_env(os.environ, os.getpid())
if _PER_WORKER_ENV:
    _saved_env = {k: os.environ.get(k) for k in _PER_WORKER_ENV}
    os.environ.update(_PER_WORKER_ENV)
    try:
        import backend.db.market_cache  # noqa: F401,E402 — 위 값을 import 때 읽는다
    finally:
        for _k, _v in _saved_env.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v


def _clean_floats(obj: Any) -> Any:
    """NaN / Inf float 값을 재귀적으로 None 으로 교체 (JSON 직렬화 오류 방지)."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _clean_floats(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        cleaned = [_clean_floats(v) for v in obj]
        return cleaned if isinstance(obj, list) else tuple(cleaned)
    return obj


class SafeJSONResponse(JSONResponse):
    """NaN/Inf 를 null 로 변환하는 JSON 응답 클래스."""
    def render(self, content: Any) -> bytes:
        return json.dumps(
            _clean_floats(content),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")

from backend.db import DBBusy
from backend.routers import internal, admin, portfolio, market, macro, signals, optimizer, reports, ticker, auth

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(name)s: %(message)s")
logger = logging.getLogger(__name__)

# ── OS fd 한도 상향 (yfinance 대량 다운로드시 Too many open files 방지) ─────────
try:
    import resource as _resource
    _soft, _hard = _resource.getrlimit(_resource.RLIMIT_NOFILE)
    _target = min(8192, _hard)
    if _target > _soft:
        _resource.setrlimit(_resource.RLIMIT_NOFILE, (_target, _hard))
        logger.info(f"fd 한도 상향: {_soft} → {_target}")
except ImportError:
    pass  # Windows — resource 모듈 없음, 정상
except Exception as _e:
    logger.warning(f"fd 한도 상향 실패: {_e}")


# ── 워커가 여럿일 때 기동 정비는 컨테이너에서 한 번 ─────────────────────────────
#
# Dockerfile 은 `WEB_CONCURRENCY` 만큼 uvicorn 워커(프로세스)를 띄운다 (2026-12-08). 워커마다 이
# 모듈을 따로 import 하고 lifespan 을 따로 돌리므로, 아무것도 안 하면 스키마 적용(ALTER TABLE 수십 개,
# 각각 배타 락)과 잡 정리가 **같은 순간에 두 번** 돈다. 두 DDL 이 겹치면 DeadlockDetected 로 한쪽이
# 실패해 "스키마 적용 실패" 오류를 남기고(사실은 다른 워커가 적용했다), 아니어도 운영 표에 배타 락을
# 두 번 건다. 그래서 같은 컨테이너의 워커들은 파일 락으로 **차례로** 들어가고, 먼저 성공한 워커가
# 남긴 표식이 있으면 뒤 워커는 건너뛴다.
#
# 표식은 감독 프로세스(uvicorn 부모) PID 로 이름 짓는다 — 같은 기동의 형제끼리만 공유하고, 다음 기동
# (새 컨테이너·로컬 재시작)에는 새로 한다. Cloud Run 의 /tmp 는 인스턴스마다 새것이다. 감독이 죽은
# 워커를 다시 띄우면 그 워커는 표식을 보고 건너뛴다 — 스키마는 이미 이 코드로 적용됐다.
# 인스턴스 **사이**의 동시 적용은 여기서 막지 않는다 (예전과 같다).
#
# 워커가 1개이거나 fcntl 이 없으면(Windows 로컬) 아무것도 하지 않고 그냥 돈다 — 예전 동작이다.
#
# 기다리는 상한 `_STARTUP_LOCK_WAIT_SEC`(120초)는 Cloud Run 시작 프로브 허용 시간(240초, Dockerfile 주석의
# 권고값)보다 확실히 작아야 한다 — 두 워커가 모두 기동 중이면 프로브에 답할 프로세스가 없다.
# 재연결 경로(요청 스레드 안)는 `_RECONNECT_LOCK_WAIT_SEC`(5초)만 기다리고 못 잡으면 건너뛴다.
_STARTUP_LOCK_WAIT_SEC = float(os.getenv("STARTUP_LOCK_WAIT_SEC", "120"))
_RECONNECT_LOCK_WAIT_SEC = 5.0


def _web_workers() -> int:
    from backend.db import web_workers
    return web_workers()


def _startup_marker_dir() -> Path:
    import tempfile
    return Path(tempfile.gettempdir())


@contextmanager
def _container_file_lock(path: Path, tag: str, wait: float):
    """같은 컨테이너의 프로세스끼리 배타 락 (fcntl.flock). 잡았으면 True, `wait` 초 기다려도 못 잡았으면
    False, 이 OS 에 flock 이 없으면(Windows) None 을 내준다."""
    try:
        import fcntl
    except ImportError:          # Windows — 로컬은 워커 1개로 띄운다
        yield None
        return
    import time as _t
    with open(path, "a+") as lf:
        deadline = _t.monotonic() + wait
        locked = False
        while True:
            try:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if _t.monotonic() >= deadline:
                    break
                _t.sleep(0.2)
        try:
            yield locked
        finally:
            if locked:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def _once_per_container(tag: str, fn, lock_wait: "float | None" = None,
                        skip_if_busy: bool = False) -> "bool | None":
    """`fn()`(성공이면 참)을 이 컨테이너의 워커들 중 **처음 성공한 하나만** 돌리게 한다.

    다른 워커가 이미 성공했으면 돌리지 않고 True. 실패했으면 표식을 남기지 않으므로 다음 워커가
    다시 해 본다. 락은 `lock_wait`(기본 `_STARTUP_LOCK_WAIT_SEC`)초까지 기다린다. 못 잡으면(앞 워커가
    DB 를 기다리며 멈춤):
      · 기동 경로(`skip_if_busy=False`) — 경고를 남기고 락 없이 돈다. 기동이 영영 멈추는 것보다 예전
        동작(동시 실행)이 낫다.
      · 재연결 경로(`skip_if_busy=True`) — 이번에는 건너뛰고 None. 사용자 요청 스레드가 형제 워커의
        스키마 적용을 최대 120초 기다리면 Hosting 의 60초 끊김을 넘는다(리뷰 2026-12-08). 락을 쥔 형제가
        바로 그 일을 하는 중이다.
    """
    if _web_workers() <= 1:
        return bool(fn())
    wait = _STARTUP_LOCK_WAIT_SEC if lock_wait is None else lock_wait
    base = _startup_marker_dir() / f"pfp-startup-{os.getppid()}-{tag}"
    done = base.with_name(base.name + ".done")
    with _container_file_lock(base.with_name(base.name + ".lock"), tag, wait) as locked:
        if locked is None:       # 락이 없는 OS — 표식도 믿지 않고 예전처럼 돈다
            return bool(fn())
        if done.exists():
            logger.info(f"기동 정비 '{tag}' — 같은 컨테이너의 다른 워커가 이미 마쳤다. 건너뛴다.")
            return True
        if not locked:
            if skip_if_busy:
                logger.info(f"기동 정비 '{tag}' — 다른 워커가 {wait:.0f}초 넘게 하고 있어 이번에는 건너뛴다.")
                return None
            logger.warning(
                f"기동 정비 '{tag}' — 다른 워커가 {wait:.0f}초 넘게 쥐고 있어 "
                "락 없이 진행한다 (두 워커가 동시에 돌 수 있다)."
            )
        ok = bool(fn())
        if ok:
            try:
                done.touch()
            except OSError as e:
                logger.warning(f"기동 정비 '{tag}' 표식을 남기지 못했다 — 다른 워커가 다시 한다: {e}")
        return ok

# ── 기동·종료 ─────────────────────────────────────────────────────────────────
#
# `@app.on_event("startup"/"shutdown")` 은 deprecated 라 lifespan 으로 옮겼다
# (ISSUES O-4). 기동·종료의 내용은 아래 `on_startup()`/`on_shutdown()` 에 그대로
# 있고 여기서는 순서만 정한다 — Starlette 의 기본 lifespan 이 on_event 핸들러를
# 부르던 것과 같다: 기동(예외는 그대로 올라가 기동 실패) → 서비스 → 종료.
# 기동이 실패하면 종료 단계는 돌지 않는다 (on_event 때와 같다).
# 기동이 끝난 뒤에는 어떻게 끝나든(정상 종료·lifespan 태스크 취소·예외) 종료를
# 돈다 — Starlette 의 on_event 경로는 yield 지점에 취소가 와도 종료 핸들러를
# 불렀다. try 없이 두면 강제 종료 때 풀 반납·스케줄러 정지를 건너뛴다.
# 두 함수는 부를 때 모듈 전역에서 이름으로 찾는다 — 테스트가 직접 부르거나
# 바꿔 끼울 수 있다.
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    on_startup()          # try 밖 — 기동 실패는 종료 없이 그대로 올라간다
    try:
        yield
    finally:
        on_shutdown()


app = FastAPI(
    title="ZOOPZOOP API",
    description="포트폴리오 관리 · 시장 데이터 · AI 거시경제 분석 · 매매 신호",
    version="2.0.0",
    # 프로덕션에서는 API 문서 비공개
    docs_url=None if _is_prod else "/docs",
    redoc_url=None if _is_prod else "/redoc",
    openapi_url=None if _is_prod else "/openapi.json",
    default_response_class=SafeJSONResponse,
    lifespan=_lifespan,
)

# ── CORS ──────────────────────────────────────────────────────────────────────
# 개발: 모든 Origin 허용 (로컬 + LAN 모두 접근 가능)
# 프로덕션: ALLOWED_ORIGINS 환경변수로 허용 Origin 명시 (쉼표 구분)
#   예) ALLOWED_ORIGINS=https://mypfp.com,https://www.mypfp.com
_raw_origins = os.getenv("ALLOWED_ORIGINS", "")
_cors_origins: list[str] = (
    [o.strip() for o in _raw_origins.split(",") if o.strip()]
    if _is_prod and _raw_origins
    else ["*"]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    # X-User-ID 는 뺐다 — 서버가 그 헤더를 읽는 경로가 더는 없다 (services/auth.py).
    allow_headers=["Authorization", "Content-Type"],
)

# ── 응답 압축 ─────────────────────────────────────────────────────────────────
#
# 자산곡선(/api/portfolio/equity-curve)은 점마다 그날 보유 종목을 싣는다 — 미국 7종목 57KB, 분할 계정
# 145KB, 기간별 1주 막대 33~80KB. JSON 은 반복이 많아 gzip 으로 1/5~1/10 이 된다 (휴대폰 회선에서 체감).
# 아래 no-store 미들웨어보다 **먼저** 더한다(= 안쪽) — 바깥에 두면 BaseHTTPMiddleware 가 본문을 조각으로
# 넘겨 크기 기준(1KB)이 먹지 않고 작은 응답까지 압축했다. 헤더는 바깥 미들웨어가 그대로 덧붙인다.
# 작은 응답(1KB 미만)은 압축 비용이 이득보다 커 그대로 보낸다. 클라이언트가 Accept-Encoding: gzip 을 보낼 때만 압축한다.
app.add_middleware(GZipMiddleware, minimum_size=1024)


# ── API 응답 캐시 금지 ────────────────────────────────────────────────────────
#
# Firebase Hosting 이 /api/** 응답을 기본값으로 10분 캐시한다. 그래서 코드를
# 고쳐 배포해도 옛 응답이 그대로 나갔고, 실제로 삼성전자 조회가 고쳐진 뒤에도
# 404 가 계속 반환됐다(x-cache: HIT). 더 나쁜 것은 사용자별 데이터가 섞일 수
# 있다는 점이다 — 포트폴리오 응답이 캐시되면 다른 사람에게 갈 수 있다.
#
# firebase.json 에도 같은 규칙을 뒀지만, 앞단 설정이 바뀌어도 새지 않도록
# 서버가 직접 붙인다.
@app.middleware("http")
async def _no_cache_api(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


# ── 라우터 등록 ────────────────────────────────────────────────────────────────
app.include_router(internal.router)
app.include_router(admin.router)
app.include_router(admin.public_router)
app.include_router(auth.router)
app.include_router(portfolio.router)
app.include_router(market.router)
app.include_router(macro.router)
app.include_router(signals.router)
app.include_router(optimizer.router)
app.include_router(reports.router)
app.include_router(ticker.router)


# ── DB 가 바쁠 때는 503 ────────────────────────────────────────────────────────
#
# backend/db 는 fastapi 를 import 하지 않는다 (services/auth.py 가 유일한 경계다).
# 그래서 db 계층은 HTTPException 대신 도메인 예외를 올린다:
#
#   DBBusy ├─ PoolExhausted        커넥션 부족
#          └─ WriteLockUnavailable 쓰기 락 획득 실패
#
# 둘 다 "지금은 안 되지만 다시 시도하면 된다" 이므로 503 이다. 이 핸들러가
# 없으면 500 + "Internal Server Error" 로 나가는데, 그건 사용자에게 우리가
# 망가졌다고만 말하고 재시도해도 되는지를 알려주지 않는다. 프론트는 detail 을
# 그대로 띄우므로 여기서 준 문장이 화면에 보인다.
@app.exception_handler(DBBusy)
async def _db_busy_handler(request, exc: DBBusy):
    # 원인이 셋이다(커넥션 부족·쓰기 락·연결 불가). 예전 문구는 연결 불가도
    # "사용량 초과" 로 적어 장애 원인을 잘못 가리켰다 (ISSUES Q-41).
    logger.warning(f"DB 일시 불가로 503 ({type(exc).__name__}): {request.url.path} — {exc}")
    return JSONResponse(status_code=503, content={"detail": str(exc)})


# ── 시작 (lifespan 이 부른다) ─────────────────────────────────────────────────
def on_startup():
    """DB 연결 풀 초기화 → 스키마 생성 → 스케줄러 시작 → 초기 프리패치."""
    from backend.db import enable_auto_reconnect, init_pool
    from backend.db.schema import init_schema
    from backend.db import scheduler

    # 워커가 여럿이면 기동 로그가 워커 수만큼 찍힌다 — 어느 워커의 것인지 가를 수 있게 남긴다.
    if _web_workers() > 1:
        logger.info(f"워커 기동 (pid {os.getpid()}, 감독 {os.getppid()}, 워커 {_web_workers()}개, "
                    f"워커별 설정 {_PER_WORKER_ENV})")

    # 미국 시세·재무의 1차 출처. 키가 없으면 조용히 yfinance 로 돌므로 기동 때 남긴다.
    from backend.services import fmp
    fmp.log_status()
    # 한국 상장목록·시총·ETF(공공데이터포털)와 업종·재무·배당(Open DART)의 공식 출처. 키가 없으면 그 기능이
    # '받을 수 없음' 으로 닫히므로(빈 값을 성공으로 내지 않는다) 기동 때 남긴다.
    from backend.services import datagokr, opendart
    datagokr.log_status()
    opendart.log_status()

    schema_applied = False

    def _apply_schema(from_reconnect: bool = False) -> None:
        # 이 프로세스에서 한 번 성공하면 다시 돌리지 않는다. 재연결마다 DDL
        # (ALTER TABLE 수십 개, 각각 잠깐 배타 락)을 사용자 요청 안에서 다시 돌릴
        # 이유가 없다 — 장애 중 끊겼다 붙은 것이지 스키마가 바뀐 게 아니다.
        nonlocal schema_applied
        if schema_applied:
            return
        # 실패해도 기동은 계속하지만(가용성), 그 사실이 로그에 분명히 남아야
        # 한다. 스키마가 안 맞으면 저장 경로가 통째로 죽고 증상은 한참 뒤에
        # 나타난다 — 원인과 증상이 멀어서 신호가 없으면 아무도 못 찾는다.
        # 워커가 여럿이면 컨테이너에서 한 워커만 적용하고 나머지는 그 결과를 쓴다 (`_once_per_container`).
        # 재연결 경로는 사용자 요청 스레드 안이다 — 형제 워커가 적용 중이면 오래 기다리지 않고 건너뛴다
        # (그 형제가 적용하고, 실패하면 형제가 오류를 남긴다).
        if from_reconnect:
            result = _once_per_container("schema", init_schema,
                                         lock_wait=_RECONNECT_LOCK_WAIT_SEC, skip_if_busy=True)
        else:
            result = _once_per_container("schema", init_schema)
        if result is None:
            return
        if result:
            schema_applied = True
        else:
            logger.error(
                "DB 스키마 적용 실패 — 새 코드가 옛 스키마 위에서 돕니다. "
                "저장 경로가 실패할 수 있습니다 (CLAUDE.md §7.4)."
            )

    # 풀을 잃거나(장애) 기동 때 못 붙었어도 요청이 오면 다시 붙는다. 늦게 붙은
    # 경우에도 스키마는 적용해야 하므로 같은 함수를 넘긴다 (ISSUES Q-40).
    enable_auto_reconnect(on_reconnect=lambda: _apply_schema(from_reconnect=True))

    db_ok = init_pool()
    if not db_ok:
        logger.warning("DB 미연결 — 요청이 오면 다시 연결을 시도합니다.")
        return

    _apply_schema()

    # 완료된 잡은 DB 에 계속 쌓인다. 폴링은 길어야 몇 분이면 끝나므로
    # 하루 지난 것은 지운다. 기동 때 한 번으로는 부족했다 — 인스턴스가 오래 살면 며칠씩 남아
    # 처리방침의 '24시간' 을 넘겼다. 이제 수집기 주기(db/scheduler → job_store.purge_stale_jobs)가
    # 주로 지우고, 여기서는 기동 직후 한 번 더 지운다.
    def _purge_jobs() -> bool:
        from backend.routers.reports import _store as _reports_store
        n = _reports_store.purge_stale()
        if n:
            logger.info(f"오래된 잡 {n}건 정리")
        return True

    try:
        _once_per_container("purge-jobs", _purge_jobs)
    except Exception as e:
        logger.warning(f"잡 정리 건너뜀: {e}")

    # 서버리스(Cloud Run 등)에서는 요청이 없으면 인스턴스가 0으로 내려가므로
    # 백그라운드 스레드 스케줄러가 신뢰성 있게 돌지 않는다. 그런 환경에서는
    # ENABLE_SCHEDULER=false 로 꺼두고, 시세는 온디맨드 경로로만 수집한다.
    # 기본값은 false 다. 이 리포에서 true 로 세팅하는 실행 경로가 하나도 없다 —
    # Dockerfile 은 false, dev.sh 는 --scheduler 를 줬을 때만 true. 그래서 기본
    # true 는 아무도 쓰지 않으면서 환경변수를 주지 않은 사람만 함정에 빠뜨렸다:
    # 문서의 uvicorn 예시로 그대로 띄우면 프리패치·SP500 수집·1분
    # 스케줄러가 조용히 돌았고, 병렬 창 다섯이면 그게 다섯 배가 된다.
    # 켜는 쪽을 명시하게 한다.
    if os.getenv("ENABLE_SCHEDULER", "false").lower() not in ("1", "true", "yes"):
        logger.info("ENABLE_SCHEDULER=false — 백그라운드 스케줄러/프리패치 비활성화")
        return

    # 프로세스 안 스케줄러는 워커마다 하나씩 돈다 — 워커 N개면 같은 수집이 N번 돌아 yfinance 에 같이
    # 막힌다 (§3, 로컬 창 여럿이 그랬다). 워커가 여럿이면 켜지 않는다. 운영 수집은 Cloud Scheduler 가
    # 바깥에서 깨운다 — 이 스케줄러를 쓰는 건 `dev.sh --scheduler`(워커 1개)뿐이다.
    workers = _web_workers()
    if workers > 1:
        logger.error(
            f"ENABLE_SCHEDULER 가 켜져 있지만 워커가 {workers}개다 — 워커마다 같은 수집이 돌므로 "
            "프로세스 안 스케줄러를 켜지 않는다. 수집을 시험하려면 WEB_CONCURRENCY=1 로 띄운다."
        )
        return

    # 백그라운드 스레드로 공통 티커 프리패치 (앱 시작을 블로킹하지 않음)
    threading.Thread(target=_prefetch_common_tickers, daemon=True).start()
    # 수집을 놓쳤으면 백그라운드에서 즉시 SP500 전 종목 수집 + pairs 사전계산
    scheduler.trigger_sp500_if_missed()
    # 1분 주기 공통 데이터 스케줄러 시작
    scheduler.start()


def _prefetch_common_tickers():
    """
    자주 사용되는 지수·ETF·종목 데이터를 DB에 미리 수집.
    stale 티커만 yfinance 호출하므로 반복 실행 시 빠름.
    """
    from backend.services.market_data import ALWAYS_FETCH, SECTOR_ETF_TICKERS
    from backend.db.market_cache import prefetch_tickers

    all_common = list(set(ALWAYS_FETCH + SECTOR_ETF_TICKERS))
    logger.info(f"백그라운드 프리패치 시작: {len(all_common)}개 티커")
    prefetch_tickers(all_common, period="2y")
    logger.info("백그라운드 프리패치 완료")


# ── 종료 (lifespan 이 부른다) ─────────────────────────────────────────────────
def on_shutdown():
    from backend.db import close_pool
    from backend.db import scheduler

    scheduler.stop()
    close_pool()
    logger.info("스케줄러 정지 및 DB 연결 풀 종료")


# ── 헬스체크 ─────────────────────────────────────────────────────────────────
#
# /health 와 /api/health 는 **같은 함수**다. 운영 도메인(Firebase Hosting)은
# /api/** 만 Cloud Run 으로 넘기므로 /health 는 밖에서 404 였다 — 외부 모니터링을
# 걸 주소가 없었다 (ISSUES B-9). /api/ 경로는 위 미들웨어가 no-store 를 붙이므로
# 캐시된 'ok' 가 장애를 가리지도 않는다. /health 는 Cloud Run 자체 점검과
# 기존 스크립트가 쓰므로 그대로 둔다.
def health():
    from backend.db import is_available
    from backend.db.market_cache import is_snapshot_fresh
    return {
        "status":          "ok",
        "db":              "ok" if is_available() else "unavailable",
        "snapshot_fresh":  is_snapshot_fresh(max_age_seconds=90),
    }


app.add_api_route("/health", health, methods=["GET"])
app.add_api_route("/api/health", health, methods=["GET"])


# ── 프론트엔드 정적 파일 서빙 (SPA 지원) ─────────────────────────────────────────
# `npm run build` 후 frontend/dist 가 있으면 활성화.
# API 라우터가 먼저 등록됐으므로 /api/* 는 이 블록에 도달하지 않음.
_frontend_dist = Path(__file__).parent.parent / "frontend" / "dist"
if _frontend_dist.exists():
    try:
        from fastapi.staticfiles import StaticFiles
        from fastapi.responses import FileResponse as _FileResponse

        # Vite 번들 에셋 (/assets/*)
        _assets = _frontend_dist / "assets"
        if _assets.exists():
            app.mount("/assets", StaticFiles(directory=str(_assets)), name="vite-assets")

        # 루트 정적 파일 (favicon.svg 등) — index.html 제외
        for _sf in _frontend_dist.iterdir():
            if _sf.is_file() and _sf.name != "index.html":
                @app.get(f"/{_sf.name}", include_in_schema=False)
                def _serve_root_file(p=_sf):
                    return _FileResponse(str(p))

        # SPA catch-all: React Router가 처리하는 모든 경로에 index.html 반환
        # 반드시 마지막에 등록 — API 라우트가 먼저 매칭됨
        @app.get("/{full_path:path}", include_in_schema=False)
        def _serve_spa(full_path: str):
            # /api/* 는 SPA 경로가 아니다. 여기까지 왔다는 건 그런 엔드포인트가
            # 없다는 뜻이므로, index.html 대신 404 JSON 을 돌려준다.
            # (API 클라이언트가 HTML 을 받아 파싱에 실패하면 원인 파악이 어렵다.)
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="존재하지 않는 API 경로입니다.")
            return _FileResponse(str(_frontend_dist / "index.html"))

        logger.info(f"프론트엔드 정적 파일 서빙 활성화: {_frontend_dist}")
    except ImportError:
        logger.warning("aiofiles 미설치 — pip install aiofiles")


# ── 직접 실행 시 uvicorn 내장 서버 ────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "backend.main:app",
        host="0.0.0.0",
        port=8000,
        reload=APP_ENV != "production",
        log_level="info",
    )
