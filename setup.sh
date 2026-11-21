#!/usr/bin/env bash
# 새 머신에서 클론한 뒤 한 번 돌린다.
#
#   git clone https://github.com/wikiwiki1006/PFP.git pfp
#   cd pfp && ./setup.sh
#
# git 은 추적되는 파일만 준다. 개발에 필요한 것 중 추적되지 않는 게 셋이고,
# 없으면 백엔드가 기동조차 하지 않는다:
#
#   venv/                  파이썬 의존성
#   frontend/node_modules  프론트 의존성
#   backend/.env           DB·API 키          → Secret Manager 에서 받는다
#
# secrets/firebase-admin.json 은 **선택**이다. 로컬 인증은 에뮬레이터를 쓴다
# (./auth-emulator.sh → ./seed-test-user.sh → ./dev.sh --auth-emulator).
#
# 비밀값은 리포에 없다. gcloud 로그인이 되어 있어야 한다:
#   gcloud auth login && gcloud config set project personalfinancialplatform
#
# DB 는 운영 DB 의 Neon **개발 브랜치**다 (같은 데이터, 운영과 격리). 그 연결
# 문자열이 Secret Manager 에 DATABASE_URL_DEV 로 있으면 backend/.env 의
# DATABASE_URL 로 적어 pytest 와 python -c 도 거기에 붙게 한다. 아직 없으면
# 로컬 도커 postgres 설정(DB_*)을 적는다. 운영(Secret DATABASE_URL)은 어느
# 쪽에도 적지 않는다 — ./dev.sh --prod-db 로만 그때 명시적으로 건다.
#
# macOS/Linux 와 Windows(Git Bash) 양쪽에서 돈다. venv 인터프리터 경로가 다르고
# (bin/python vs Scripts/python.exe) Windows 에는 lsof 가 없다 — dev.sh 와 같은
# 방식으로 탐지한다. 멱등이라 여러 번 돌려도 된다.
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
PROJECT=personalfinancialplatform

say(){ printf '\n\033[1m▸ %s\033[0m\n' "$1"; }
warn(){ printf '  \033[33m! %s\033[0m\n' "$1"; }
note(){ printf '  %s\n' "$1"; }

# venv 인터프리터 — macOS/Linux 는 bin/python, Windows 는 Scripts/python.exe
venv_python() {
  if   [ -x venv/bin/python ];         then echo venv/bin/python
  elif [ -x venv/Scripts/python.exe ]; then echo venv/Scripts/python.exe
  else return 1
  fi
}

# 포트가 리스닝 중인가. lsof 는 Windows Git Bash 에 없다 — 없으면 netstat 으로 본다.
port_busy() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
  elif command -v netstat >/dev/null 2>&1; then
    netstat -ano -p tcp 2>/dev/null | grep -qE "[:.]$1[[:space:]].*(LISTENING|LISTEN)"
  else
    return 1   # 검사할 수단이 없으면 "없다" 로 본다 — 기동 시 연결 실패가 알려 준다.
  fi
}

# 연결 문자열에서 호스트만. '@' 는 마지막 것을 기준으로 자른다 — 비밀번호에
# '@' 가 있어도 호스트에는 없다. 비밀번호는 어디에도 찍지 않는다.
url_host() { printf '%s' "$1" | sed -E 's#^.*@##; s#[/?].*$##'; }

# ── 1. 파이썬 ────────────────────────────────────────────
say "파이썬 가상환경"
if PY="$(venv_python)"; then
  echo "  이미 있음 — $("$PY" -V 2>&1)"
else
  SYS_PY=""
  for c in python3.12 python3.11 python3 python; do
    command -v "$c" >/dev/null 2>&1 || continue
    # Windows 스토어의 python3 스텁은 실행하면 안내문만 내고 실패한다 — 건너뛴다.
    v="$("$c" -c 'import sys;print("%d%d"%sys.version_info[:2])' 2>/dev/null)" || continue
    [ "$v" -ge 311 ] 2>/dev/null && { SYS_PY="$c"; break; }
  done
  [ -n "$SYS_PY" ] || { echo "  python 3.11+ 이 필요합니다"; exit 1; }
  echo "  $SYS_PY ($("$SYS_PY" -V 2>&1)) 로 생성"
  "$SYS_PY" -m venv venv
  PY="$(venv_python)" || { echo "  venv 를 만들었는데 인터프리터를 찾지 못했습니다 (venv/bin, venv/Scripts 확인)"; exit 1; }
  "$PY" -m pip install -q --upgrade pip
  "$PY" -m pip install -q -r requirements.txt
  [ -f requirements-dev.txt ] && "$PY" -m pip install -q -r requirements-dev.txt
  echo "  의존성 설치 완료"
fi
# venv 의 uvicorn 실행파일 셔뱅은 옛 경로를 가리켜 깨져 있을 수 있다.
# 항상 "$PY" -m uvicorn 으로 부른다 — 스크립트도 전부 그렇게 한다.

# ── 2. 프론트 ────────────────────────────────────────────
say "프론트엔드 의존성"
if [ -d frontend/node_modules ]; then
  echo "  이미 있음"
else
  command -v npm >/dev/null 2>&1 || { echo "  node/npm 이 필요합니다"; exit 1; }
  (cd frontend && npm ci --silent 2>/dev/null || npm install --silent)
  echo "  설치 완료"
fi

# ── 3. 비밀값 ────────────────────────────────────────────
say "비밀값 (Secret Manager)"
HAVE_GCLOUD=0
if command -v gcloud >/dev/null 2>&1 && \
   gcloud auth print-access-token >/dev/null 2>&1; then HAVE_GCLOUD=1; fi

sm(){ gcloud secrets versions access latest --secret="$1" --project="$PROJECT" 2>/dev/null; }

# Neon 개발 브랜치 연결 문자열. 아직 없으면 빈 값 — 그때는 로컬 postgres 설정을 쓴다.
DEV_DB_URL=""
if [ "$HAVE_GCLOUD" = 1 ]; then DEV_DB_URL="$(sm DATABASE_URL_DEV || true)"; fi

if [ -f backend/.env ]; then
  echo "  backend/.env 이미 있음 — 건드리지 않음"
  if grep -qsE '^DATABASE_URL=' backend/.env; then
    note "DATABASE_URL → host=$(url_host "$(grep -E '^DATABASE_URL=' backend/.env | head -1 | cut -d= -f2-)")"
  elif [ -n "$DEV_DB_URL" ]; then
    note "Secret DATABASE_URL_DEV(Neon 개발 브랜치)가 있는데 backend/.env 에는 DATABASE_URL 이 없습니다."
    note "브랜치로 옮기려면 backend/.env 에 DATABASE_URL=<그 값> 을 넣고 DB_* 줄을 지우세요."
  fi
elif [ "$HAVE_GCLOUD" = 1 ]; then
  {
    echo "# setup.sh 가 Secret Manager 에서 생성했다. 커밋되지 않는다."
    echo "#"
    echo "# backend/db/__init__.py 는 DATABASE_URL 을 DB_* 보다 우선한다. 그래서 여기에는"
    echo "# 운영 URL(Secret DATABASE_URL)을 절대 넣지 않는다 — 넣으면 로컬 개발과 pytest 가"
    echo "# 조용히 운영 DB 에 붙는다. 운영은 ./dev.sh --prod-db 로 그때만 명시적으로 건다."
    echo "#"
    echo "# CONNECTION_STRING 은 코드가 읽지 않는다. 운영 Neon 주소를 적어 두는 자리이고,"
    echo "# 이름이 DATABASE_URL 과 어긋나 있는 것 자체가 안전장치다 — 승격시키지 마라"
    echo "# (CLAUDE.md §7.4). mark_dev_db.py 는 이 호스트와 같으면 표식 쓰기를 거부한다."
    if [ -n "$DEV_DB_URL" ]; then
      echo "#"
      echo "# DATABASE_URL 은 운영 DB 의 Neon **개발 브랜치**다 (Secret DATABASE_URL_DEV)."
      echo "# 같은 데이터, 운영과 격리. pytest 와 python -c 도 여기에 붙는다."
      echo "# 브랜치에는 site_settings.db_role = \"dev\" 표식이 있어야 pytest 가 붙는다:"
      echo "#     python -m backend.scripts.mark_dev_db"
      echo "DATABASE_URL=$DEV_DB_URL"
    else
      echo "#"
      echo "# Secret DATABASE_URL_DEV(Neon 개발 브랜치)가 아직 없어 로컬 postgres 를 가리킨다."
      echo "# 도커 postgres(5433) 안의 창 전용 DB 다. DB_NAME=postgres 는 쓰지 않는다 — 그건"
      echo "# 모든 창이 복제해 온 원본 템플릿이라 테스트 가드가 거부한다 (CLAUDE.md §7.4)."
      echo "DB_HOST=localhost"
      echo "DB_PORT=5433"
      echo "DB_NAME=pfp_main"
      echo "DB_USER=${USER:-postgres}"
      echo "DB_PASSWORD="
    fi
    for k in ANTHROPIC_API_KEY PERPLEXITY_API_KEY KOREA_BANK_API_KEY \
             KAKAO_REST_API_KEY KAKAO_CLIENT_SECRET \
             NAVER_CLIENT_ID NAVER_CLIENT_SECRET; do
      echo "$k=$(sm "$k" || true)"
    done
  } > backend/.env
  chmod 600 backend/.env
  MISSING="$(grep -cE '^[A-Z_]+_KEY=$|^[A-Z_]+_SECRET=$|^[A-Z_]+_ID=$' backend/.env || true)"
  [ "$MISSING" -gt 0 ] && warn "값이 비어 있는 키가 $MISSING 개 있습니다 — backend/.env 를 확인하세요"
  if [ -n "$DEV_DB_URL" ]; then
    echo "  backend/.env 생성 (DATABASE_URL = Neon 개발 브랜치 host=$(url_host "$DEV_DB_URL") · 운영은 ./dev.sh --prod-db 로만)"
  else
    echo "  backend/.env 생성 (로컬 DB · Secret DATABASE_URL_DEV 가 생기면 다시 돌리거나 DATABASE_URL 을 직접 넣는다)"
  fi
else
  warn "gcloud 인증이 없어 backend/.env 를 만들지 못했습니다."
  warn "  gcloud auth login && gcloud config set project $PROJECT"
  warn "  이후 ./setup.sh 를 다시 돌리세요."
fi

mkdir -p secrets
if [ -f secrets/firebase-admin.json ]; then
  echo "  secrets/firebase-admin.json 이미 있음 (운영 Firebase 토큰을 로컬에서 검증할 때 쓴다)"
elif [ "$HAVE_GCLOUD" = 1 ] && sm FIREBASE_ADMIN_JSON > secrets/firebase-admin.json 2>/dev/null \
     && [ -s secrets/firebase-admin.json ]; then
  chmod 600 secrets/firebase-admin.json
  echo "  secrets/firebase-admin.json 받음"
else
  rm -f secrets/firebase-admin.json
  # 실패가 아니다. 로컬 인증은 에뮬레이터를 쓰므로 이 파일 없이 로그인된다.
  # (Secret FIREBASE_ADMIN_JSON 은 지금 없다. 운영 토큰을 로컬에서 검증해야 할 때만
  #  그 이름으로 올려 두면 다음 setup.sh 가 받는다.)
  note "secrets/firebase-admin.json 없음 — 로컬 인증은 에뮬레이터를 쓰므로 필요 없다:"
  note "    ./auth-emulator.sh  →  ./seed-test-user.sh  →  ./dev.sh --auth-emulator"
fi

# ── DB ───────────────────────────────────────────────────
if grep -qsE '^DATABASE_URL=' backend/.env; then
  say "DB — Neon 개발 브랜치"
  note "backend/.env 의 DATABASE_URL 을 쓴다 (로컬 postgres 는 필요 없다)."
  note "브랜치에 개발 표식이 없으면 pytest 가 붙지 않는다. 한 번 돌린다 (멱등·운영 호스트면 거부):"
  note "    PYTHONPATH=\$PWD $PY -m backend.scripts.mark_dev_db"
else
  say "로컬 PostgreSQL"
  DB_PORT_LOCAL="$(grep -E '^DB_PORT=' backend/.env 2>/dev/null | head -1 | cut -d= -f2- || true)"
  DB_PORT_LOCAL="${DB_PORT_LOCAL:-5433}"
  if port_busy "$DB_PORT_LOCAL"; then
    echo "  $DB_PORT_LOCAL 리스닝 확인"
  else
    warn "$DB_PORT_LOCAL 에 PostgreSQL 이 없습니다. 로컬 개발은 여기에 붙는다."
    warn "  도커:   CLAUDE.md §7.4 (로컬 도커 postgres 5433, 창별 pfp_* DB)"
    warn "  macOS:  brew install postgresql@16 && brew services start postgresql@16  (이때는 DB_PORT=5432)"
    warn "  스키마는 기동 시 init_schema() 가 자동 적용하므로 빈 DB 면 된다."
    warn "  Neon 개발 브랜치를 쓰려면 Secret DATABASE_URL_DEV 를 만들고 ./setup.sh 를 다시 돌린다."
  fi
fi

if [ ! -f frontend/.env.local ]; then
  echo "VITE_USE_AUTH_EMULATOR=false" > frontend/.env.local
  echo "  frontend/.env.local 생성 (Firebase 웹 설정은 공개값이라 .env.example 기본값을 쓴다)"
fi

# ── 4. 검증 ─────────────────────────────────────────────
say "검증"
# 게이트 명령을 파이프에 물리지 않는다 — `| tail -1` 은 종료코드를 삼켜 깨진
# 스위트가 통과로 읽힌다 (CLAUDE.md §6). 로그로 받고 종료코드를 그대로 보여 준다.
PYTEST_LOG="$ROOT/setup-pytest.log"
BUILD_LOG="$ROOT/setup-build.log"
rc=0; "$PY" -m pytest backend/tests -q > "$PYTEST_LOG" 2>&1 || rc=$?
echo "  $(tail -n 1 "$PYTEST_LOG")"
echo "  pytest exit=$rc  (로그: $PYTEST_LOG)"
if [ "$rc" -ne 0 ]; then
  warn "pytest 가 실패했습니다. 실DB 테스트가 전부 ERROR 면 DB 에 붙지 못한 것이다 — 위 DB 절을 보라."
fi
rc=0; (cd frontend && npm run build > "$BUILD_LOG" 2>&1) || rc=$?
echo "  npm run build exit=$rc  (로그: $BUILD_LOG)"
if [ "$rc" -ne 0 ]; then
  warn "npm run build 가 실패했습니다 — 로그를 확인하세요."
fi

say "완료"
cat <<EOF
  단독 개발:   ./dev.sh            (Neon 개발 브랜치가 있으면 그것이 기본 · 로컬 DB 는 --db-branch)
  병렬 개발:   CLAUDE.md 의 "병렬 에이전트 협업" 절을 따른다.
               ./worktree-setup.sh <역할> <슬롯>
EOF
