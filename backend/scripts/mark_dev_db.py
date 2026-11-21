"""
scripts/mark_dev_db.py
──────────────────────
지금 설정된 DB 에 개발 표식(`site_settings.db_role = "dev"`)을 쓴다.

    python -m backend.scripts.mark_dev_db

왜 필요한가
    로컬 개발과 pytest 는 운영 DB 의 **Neon 브랜치**(같은 데이터, 운영과 격리)에
    붙는다. 그런데 브랜치는 운영과 호스트 모양(ep-….neon.tech)도 DB 이름도
    같아서, 연결 정보만 보고는 "이게 브랜치인가 운영인가" 를 알 수 없다.
    호스트 이름을 코드에 박아 가르면 브랜치를 새로 팔 때마다 코드를 고쳐야
    하고, 빠뜨리면 조용히 운영에 붙는다.

    그래서 브랜치 쪽 DB 에만 표식 행을 써 둔다. `backend/tests/conftest.py` 는
    원격 호스트에 붙었을 때 이 행이 "dev" 일 때만 진행하고, 없으면 거절한다 —
    운영에는 이 행이 없다. 이 스크립트가 그 행을 쓰는 유일한 자리다.

무엇을 거부하나 (모르면 닫는다 — CLAUDE.md §1.3(c))
    1. 붙은 호스트가 **운영 비밀값 DATABASE_URL 의 호스트**와 같으면 거부한다.
       운영 호스트는 gcloud 로 Secret Manager 에서 읽는다(읽기만 한다).
       gcloud 가 없거나 인증이 안 돼 있어 운영 호스트를 **모르면 그것도
       거부한다.** 모르는 채로 표식을 쓰면 그 표식이 운영에 남을 수 있다.
    2. backend/.env 의 CONNECTION_STRING 호스트와 같아도 거부한다 — 그 변수는
       코드가 읽지 않는 운영 Neon 주소다 (CLAUDE.md §7.4).
    3. Neon 은 같은 엔드포인트를 `ep-xxx` 와 `ep-xxx-pooler` 두 이름으로 내
       준다. 접미사만 다른 같은 DB 라 떼고 비교한다 — 안 그러면 운영 비밀값은
       pooler, 내 설정은 직결 주소일 때 같은 DB 인데 다른 호스트로 읽힌다.

연결은 `backend.db` 와 같은 규칙이다: 환경의 DATABASE_URL, 없으면 backend/.env
(import 시 load_dotenv), 그것도 없으면 DB_HOST/DB_PORT/DB_NAME 의 로컬 설정.
즉 **pytest 가 붙을 바로 그 DB** 에 표식을 쓴다.

여러 번 실행해도 안전하다. 이미 "dev" 면 아무것도 바꾸지 않는다.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

import backend.db as db          # import 시 backend/.env 를 load_dotenv 한다

PROJECT = "personalfinancialplatform"
PROD_SECRET = "DATABASE_URL"


def _host_of_url(url: str) -> str:
    try:
        return (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def _endpoint(host: str) -> str:
    """비교용 호스트 — Neon 의 `-pooler` 접미사를 뗀다 (모듈 docstring 3)."""
    first, dot, rest = (host or "").lower().partition(".")
    if first.endswith("-pooler"):
        first = first[: -len("-pooler")]
    return first + dot + rest


def _prod_host_from_secret_manager() -> str | None:
    """운영 비밀값의 호스트. 읽지 못하면 None — 호출자는 그걸 거부로 다룬다.
    비밀값 본문(비밀번호 포함)은 어디에도 찍지 않는다."""
    gcloud = shutil.which("gcloud")
    if not gcloud:
        print("✗ gcloud 를 찾을 수 없습니다. 운영 호스트를 확인할 수 없으면 표식을 쓰지 않습니다.",
              file=sys.stderr)
        return None
    try:
        proc = subprocess.run(
            [gcloud, "secrets", "versions", "access", "latest",
             f"--secret={PROD_SECRET}", f"--project={PROJECT}"],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"✗ gcloud 실행 실패: {e}", file=sys.stderr)
        return None
    if proc.returncode != 0:
        tail = (proc.stderr.strip().splitlines() or ["(출력 없음)"])[-1]
        print(f"✗ 운영 비밀값 {PROD_SECRET} 을 읽지 못했습니다 (gcloud exit {proc.returncode}): {tail}",
              file=sys.stderr)
        print("  gcloud auth login && gcloud config set project " + PROJECT, file=sys.stderr)
        return None
    host = _host_of_url(proc.stdout)
    if not host:
        print(f"✗ 운영 비밀값 {PROD_SECRET} 에서 호스트를 읽어내지 못했습니다.", file=sys.stderr)
        return None
    return host


def main() -> int:
    if os.getenv("K_SERVICE") or os.getenv("GAE_ENV"):
        print("✗ 운영 환경에서는 실행할 수 없습니다. 로컬 개발용 스크립트입니다.", file=sys.stderr)
        return 1

    # 1) 운영 호스트를 먼저 확보한다. 모르면 DB 에 붙어 보지도 않는다.
    prod_host = _prod_host_from_secret_manager()
    if prod_host is None:
        print("✗ 운영 호스트를 모르는 채로는 표식을 쓰지 않습니다 (모르면 닫는다).", file=sys.stderr)
        return 1
    forbidden = {_endpoint(prod_host): f"운영 비밀값 {PROD_SECRET} 의 호스트"}
    cs_host = _host_of_url(os.getenv("CONNECTION_STRING", ""))
    if cs_host:
        forbidden.setdefault(_endpoint(cs_host), "backend/.env 의 CONNECTION_STRING 호스트")

    # 2) pytest 가 붙을 바로 그 DB 에 붙는다.
    # 안내 줄은 stderr 의 오류보다 먼저 보여야 한다 — stdout 버퍼를 비운다.
    print(f"▸ 연결 설정: {db._dsn_label()}", flush=True)
    if not db.init_pool(minconn=1, maxconn=2):
        print("✗ DB 에 연결할 수 없습니다. DATABASE_URL(backend/.env) 또는 DB_* 설정을 확인하세요.",
              file=sys.stderr)
        return 1
    try:
        with db.get_conn() as conn:
            host = (conn.info.host or "").lower()
            dbname = conn.info.dbname
            print(f"▸ 붙은 곳: host={host or '(unix socket)'} db={dbname}", flush=True)

            # 3) 운영이면 여기서 끝난다.
            why = forbidden.get(_endpoint(host))
            if why:
                print(f"✗ 거부: 붙은 호스트가 {why}와 같습니다. 운영 DB 에는 개발 표식을 쓰지 않습니다.",
                      file=sys.stderr)
                print("  DATABASE_URL 이 Neon **개발 브랜치**를 가리키는지 확인하세요 "
                      "(Secret Manager 의 DATABASE_URL_DEV).", file=sys.stderr)
                return 1

            # 4) 표식. site_settings 가 없는 빈 DB 면 앱 스키마부터 맞춘다 — 앱이
            #    기동할 때마다 스스로 돌리는 바로 그 DDL 이고 멱등이다. 운영이
            #    아님을 위에서 확인한 뒤라 여기서 DDL 을 돌려도 된다.
            with conn.cursor() as cur:
                cur.execute("SELECT to_regclass('public.site_settings') IS NOT NULL")
                has_table = bool(cur.fetchone()[0])
        if not has_table:
            from backend.db.schema import init_schema
            print("▸ site_settings 가 없어 앱 스키마를 먼저 적용합니다")
            if not init_schema():
                print("✗ 스키마 적용에 실패했습니다 — 표식을 쓰지 않습니다. 로그를 확인하세요.",
                      file=sys.stderr)
                return 1

        with db.get_conn() as conn:
            current = db.db_role(conn)
            if current == "dev":
                print(f"✓ 이미 개발 표식이 있습니다 (db_role = \"dev\") — 바꾸지 않음: {host}/{dbname}")
                return 0
            if current is not None:
                print(f"▸ 기존 표식 {current!r} 을 \"dev\" 로 바꿉니다")
            db.set_db_role(conn, "dev", updated_by="mark_dev_db")
            # 쓴 뒤 다시 읽어 확인한다 — "실행됐다" 가 아니라 "적용됐다" 를 본다.
            if db.db_role(conn) != "dev":
                print("✗ 표식을 썼는데 다시 읽으니 \"dev\" 가 아닙니다. 권한·트랜잭션을 확인하세요.",
                      file=sys.stderr)
                return 1
        print(f"✓ 개발 표식을 썼습니다 (site_settings.db_role = \"dev\"): {host}/{dbname}")
        return 0
    finally:
        db.close_pool()


if __name__ == "__main__":
    sys.exit(main())
