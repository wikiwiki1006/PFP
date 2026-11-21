#!/usr/bin/env bash
# 로컬 개발 실행 — 백엔드 + 프론트엔드.
#
#   ./dev.sh                로컬 DB, 포트 8000/3000 (기본)
#   ./dev.sh --prod-db      운영 DB (조회·재현용, 쓰기 주의)
#   ./dev.sh --slot 1       포트 8001/3001 — 병렬 worktree 용
#   ./dev.sh --slot 2 --db-branch test    창 전용 DB (db-targets.env 참고)
#   ./dev.sh --neon         Neon 개발 브랜치 (연결 문자열이 있으면 옵션 없이도 기본)
#   ./dev.sh --slot 1 --auth-emulator   인증을 로컬 에뮬레이터로 (운영과 분리)
#   ./dev.sh --scheduler                백그라운드 수집을 켠다 (기본은 꺼짐)
#
# 로그인은 고정 테스트 계정 dev@pfp.local 로만 한다 (인증 에뮬레이터 전용 —
# --auth-emulator 로 띄운 창에서만 존재한다). 비밀번호는 리포에 없다:
# Secret Manager 의 TEST_USER_PASSWORD 를 ./seed-test-user.sh 가 받아
# 에뮬레이터에 시드한다. 에뮬레이터를 다시 띄웠으면 시드도 다시 돌린다.
#
# Firebase 프로젝트는 로컬과 운영이 같다. 그래서 로컬에서 아무 이메일로나
# 가입하면 실서비스 계정과 섞이고, 운영에 있는 이메일로는 가입도 안 된다.
# 계정을 하나로 고정하면 그런 충돌이 없다.
#
# --slot 은 병렬 창(worktree)마다 포트를 갈라 준다. 슬롯 N 은 백엔드
# 8000+N, 프론트 3000+N 을 쓴다. 창을 여러 개 띄우면서 슬롯을 안 주면
# strictPort 때문에 두 번째 창이 즉시 실패한다 — 의도된 동작이다.
# 조용히 다른 포트로 옮겨가면 두 창이 같은 백엔드를 보고 있는 걸
# 눈치채지 못한다.
#
# --db-branch 는 db-targets.env 의 PFP_DB_<이름> 이다 (로컬 도커의 창 전용 DB).
# 창마다 DB 를 갈라 두지 않으면 한 창의 테스트가 다른 창의 holdings 를 밀어낸다
# (기본키가 (user_id, market, ticker) 라 같은 종목이 서로 덮인다).
#
# --neon 은 운영 DB 의 Neon **개발 브랜치**에 붙는다 (같은 데이터, 운영과 격리).
# 연결 문자열은 환경변수 DATABASE_URL_DEV → db-targets.env 의 PFP_DB_neon →
# Secret Manager 의 DATABASE_URL_DEV 순으로 찾는다. 한 곳에서라도 찾히면
# --db-branch/--prod-db 가 없을 때 **옵션 없이도 기본**이다. 못 찾으면
# 로컬 DB(backend/.env 설정)로 돌아가고 한 줄로 알린다.
#   ./dev.sh --neon         브랜치를 명시 — 못 찾으면 돌아가지 않고 실패한다
set -euo pipefail
cd "$(dirname "$0")"

# venv 인터프리터 — macOS/Linux 는 bin/python, Windows 는 Scripts/python.exe
if   [ -x ./venv/bin/python ];         then PY=./venv/bin/python
elif [ -x ./venv/Scripts/python.exe ]; then PY=./venv/Scripts/python.exe
else echo "venv 가 없습니다 (./setup.sh 를 먼저 돌리세요)"; exit 1
fi

SLOT=0
PROD_DB=0
DB_BRANCH=""
NEON=0
AUTH_EMU=0
SCHEDULER=0

while [ $# -gt 0 ]; do
  case "$1" in
    --prod-db)   PROD_DB=1; shift ;;
    --slot)      SLOT="${2:?--slot 에 숫자가 필요합니다}"; shift 2 ;;
    --db-branch) DB_BRANCH="${2:?--db-branch 에 이름이 필요합니다}"; shift 2 ;;
    --neon)      NEON=1; shift ;;
    --auth-emulator) AUTH_EMU=1; shift ;;
    --scheduler)     SCHEDULER=1; shift ;;
    -h|--help)   sed -n '2,35p' "$0"; exit 0 ;;
    *)           echo "알 수 없는 옵션: $1"; exit 1 ;;
  esac
done

case "$SLOT" in ''|*[!0-9]*) echo "--slot 은 0 이상의 정수여야 합니다: $SLOT"; exit 1 ;; esac

BE_PORT=$((8000 + SLOT))
FE_PORT=$((3000 + SLOT))

# 포트가 이미 물려 있으면 여기서 멈춘다. 백엔드를 띄운 뒤 프론트가 실패하면
# 고아 uvicorn 이 남는다.
# lsof 는 Windows Git Bash 에 없다. 없으면 netstat 으로 본다.
port_busy() {
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
  elif command -v netstat >/dev/null 2>&1; then
    netstat -ano -p tcp 2>/dev/null | grep -qE "[:.]$1[[:space:]].*(LISTENING|LISTEN)"
  else
    return 1   # 검사할 수단이 없으면 막지 않는다. vite 의 strictPort 가 뒤에서 잡는다.
  fi
}
for p in "$BE_PORT" "$FE_PORT"; do
  if port_busy "$p"; then
    echo "포트 $p 가 이미 사용 중입니다."
    # 대부분은 '다른 창' 이 아니라 **자기 이전 실행의 고아**다. 아래 trap 은
    # taskkill //T 로 트리째 정리하지만, 창을 닫거나 밖에서 죽이면 trap 이
    # 아예 안 돈다. 그러면 uvicorn --reload 의 자식이 소켓을 물고 남는다.
    #
    # 그 상태에서 '다른 슬롯을 쓰라' 는 조언은 틀렸다. 고아가 **낡은 코드로
    # 계속 응답**하므로, 슬롯을 옮기면 옛 서버가 살아 있는 채로 새 서버가
    # 하나 더 뜬다. 실제로 한 창이 지운 라우트가 계속 200 을 주는 것을 보고
    # 멀쩡한 삭제를 되돌릴 뻔했다.
    if command -v netstat >/dev/null 2>&1 && command -v taskkill >/dev/null 2>&1; then
      pids=$(netstat -ano -p tcp 2>/dev/null              | grep -E "[:.]$p[[:space:]].*LISTENING" | awk '{print $NF}' | sort -u)
      for pid in $pids; do
        echo "  PID $pid 이 물고 있습니다:  taskkill //PID $pid //T //F"
      done
      echo "  //T 를 빼지 마세요 — 부모만 죽고 --reload 자식이 소켓을 물고 남습니다."
    fi
    echo "  다른 창이 정말 쓰고 있는 것이면 --slot 을 바꾸세요."
    exit 1
  fi
done

# ── 백그라운드 수집 ───────────────────────────────────────────────────────────
#
# main.py 의 기본값은 ENABLE_SCHEDULER=false 다. 켜면 기동할 때마다
# 공통 티커 프리패치(2년치) + SP500 전 종목 수집 + 1분 주기 스케줄러가 돈다.
# 운영(Cloud Run)도 꺼져 있고 Cloud Scheduler 가 바깥에서 깨운다. 병렬 개발에서 켜면:
#
#   - 창이 다섯이면 같은 수집이 다섯 번 돈다. yfinance 는 IP 단위로 막으므로
#     한 사람이 레이트리밋에 걸리면 다섯 창이 같이 죽는다.
#   - 창마다 DB 가 다르니 캐시가 공유되지 않아 중복이 그대로 5배가 된다.
#   - 측정 중에 행 수가 저절로 늘어 벤치마크 기준값이 이동한다.
#
# 그래서 로컬 기본은 끔. 수집 경로 자체를 시험해야 하면 --scheduler 로 켜되,
# 한 번에 한 창만 켜라.
if [ "$SCHEDULER" = 1 ]; then
  export ENABLE_SCHEDULER=true
  echo "▸ 수집: 켜짐 — 다른 창도 켜져 있으면 yfinance 레이트리밋에 걸립니다"
else
  export ENABLE_SCHEDULER=false
  echo "▸ 수집: 꺼짐 (시세는 온디맨드로만) · 켜려면 --scheduler"
fi

# ── 인증 에뮬레이터 ───────────────────────────────────────────────────────────
#
# 이 변수들은 **파일에 쓰지 않는다.** 이 프로세스의 환경으로만 넘긴다.
#
# firebase_admin 은 FIREBASE_AUTH_EMULATOR_HOST 가 보이면 ID 토큰의 서명 검증을
# 건너뛴다 (_token_gen.py: `if emulated: verified_claims = payload`). 그 값이
# backend/.env 에 남아 있으면 deploy.sh 가 그 백엔드를 cloudflared 로 인터넷에
# 공개하는 순간 누구나 토큰을 위조할 수 있다. deploy.sh 에 가드가 있지만,
# 애초에 파일에 남기지 않는 것이 맞다.
#
# 프론트는 VITE_USE_AUTH_EMULATOR 를 본다. vite 의 loadEnv 가 process.env 에서
# VITE_ 접두사 키를 그대로 가져가므로 .env.local 파일이 필요 없다.
#
# 백엔드와 프론트는 반드시 같이 켜야 한다. 한쪽만 켜면 가입은 되는데 로그인은
# 안 되는 상태가 된다 (routers/auth.py 의 IDENTITY_TOOLKIT 주석 참고).
if [ "$AUTH_EMU" = 1 ]; then
  if ! port_busy 9099; then
    echo "인증 에뮬레이터가 9099 에 떠 있지 않습니다."
    echo ""
    echo "먼저 다른 창에서 띄우세요 (한 번만 — 다섯 슬롯이 같이 씁니다):"
    echo "    ./auth-emulator.sh"
    echo ""
    echo "에뮬레이터 없이 그냥 돌리려면 --auth-emulator 를 빼세요. 다만 그러면"
    echo "운영 Firebase 인증에 붙으므로 새 계정을 만들면 안 됩니다."
    exit 1
  fi
  export FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:9099
  export VITE_USE_AUTH_EMULATOR=true
  echo "▸ 인증: 에뮬레이터 127.0.0.1:9099 (운영 계정과 분리됨)"
else
  echo "▸ 인증: 운영 Firebase — 새 계정을 만들지 마세요 (로컬 로그인은 --auth-emulator 로)"
fi

# 프론트가 죽었을 때 고아 uvicorn 이 남지 않게 한다. pkill 은 Git Bash 에 없어서
# 백엔드 PID 를 직접 들고 있다가 죽인다 — Windows 에선 --reload 가 자식을 하나 더
# 띄우므로 taskkill //T 로 트리째 정리한다.
BE_PID=""
cleanup() {
  if [ -n "$BE_PID" ]; then
    if command -v taskkill >/dev/null 2>&1; then
      WINPID="$(ps -p "$BE_PID" -o winpid= 2>/dev/null | tr -d ' ')"
      [ -n "$WINPID" ] && taskkill //PID "$WINPID" //T //F >/dev/null 2>&1 || true
    fi
    kill "$BE_PID" 2>/dev/null || true
  fi
  pkill -P $$ 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# ── Neon 개발 브랜치 ──────────────────────────────────────────────────────────
#
# 로컬 개발의 기본 DB 는 운영 DB 의 Neon **브랜치**다 — 같은 데이터, 운영과
# 격리. 연결 문자열은 먼저 찾히는 곳의 것을 쓴다:
#
#   1. 환경변수 DATABASE_URL_DEV
#   2. db-targets.env 의 PFP_DB_neon
#   3. Secret Manager 의 DATABASE_URL_DEV (gcloud 읽기 — 인증이 있어야 한다)
#
# 운영은 Secret DATABASE_URL 이고 --prod-db 로만 건다. 둘을 섞지 않는다 —
# 브랜치가 운영과 호스트 모양·DB 이름이 같아서 겉으로는 구별이 안 되므로,
# pytest 는 브랜치의 site_settings.db_role = "dev" 표식을 보고 붙는다
# (backend/scripts/mark_dev_db.py 가 쓴다. 운영 호스트면 거부한다).
#
# 어디서 찾았는지와 호스트는 찍는다. 비밀번호는 절대 찍지 않는다.
NEON_URL=""
NEON_SRC=""
resolve_neon_url() {
  if [ -n "${DATABASE_URL_DEV:-}" ]; then
    NEON_URL="$DATABASE_URL_DEV"; NEON_SRC="환경변수 DATABASE_URL_DEV"; return 0
  fi
  if [ -f ./db-targets.env ]; then
    # shellcheck disable=SC1091
    . ./db-targets.env
    if [ -n "${PFP_DB_neon:-}" ]; then
      NEON_URL="$PFP_DB_neon"; NEON_SRC="db-targets.env 의 PFP_DB_neon"; return 0
    fi
  fi
  if command -v gcloud >/dev/null 2>&1; then
    local url
    url="$(gcloud secrets versions access latest \
      --secret=DATABASE_URL_DEV --project=personalfinancialplatform 2>/dev/null || true)"
    if [ -n "$url" ]; then
      NEON_URL="$url"; NEON_SRC="Secret Manager DATABASE_URL_DEV"; return 0
    fi
  fi
  return 1
}
# 연결 문자열에서 호스트만. '@' 는 마지막 것을 기준으로 자른다 — 비밀번호에
# '@' 가 있어도 호스트에는 없다.
url_host() { printf '%s' "$1" | sed -E 's#^.*@##; s#[/?].*$##'; }

if [ "$PROD_DB" = 1 ]; then
  [ -n "$DB_BRANCH" ] && { echo "--prod-db 와 --db-branch 는 함께 쓸 수 없습니다"; exit 1; }
  [ "$NEON" = 1 ]     && { echo "--prod-db 와 --neon 은 함께 쓸 수 없습니다"; exit 1; }
  echo "▸ 백엔드 ($BE_PORT) — 운영 DB. 쓰기 작업에 주의하세요"
  DB_URL="$(gcloud secrets versions access latest \
    --secret=DATABASE_URL --project=personalfinancialplatform)"
elif [ -n "$DB_BRANCH" ]; then
  [ "$NEON" = 1 ] && { echo "--db-branch 와 --neon 은 함께 쓸 수 없습니다"; exit 1; }
  # 창마다 다른 DB 를 준다. 이름 하나로 두 가지를 가리킬 수 있다:
  #   - 로컬 postgres 의 창 전용 데이터베이스 (pfp_develop 등)
  #   - Neon 브랜치
  # 어느 쪽이든 연결 문자열을 PFP_DB_<이름> 환경변수에서 찾는다.
  #
  # 그 변수들은 db-targets.env 에 모아 둔다 (gitignore). 파일로 두는 이유는
  # 창마다 export 를 다시 하게 하면 하나가 빠뜨렸을 때 조용히 공유 DB 로
  # 떨어지기 때문이다 — 그러면 격리했다고 믿는 채로 서로 덮어쓴다.
  [ -f ./db-targets.env ] && . ./db-targets.env
  VAR="PFP_DB_${DB_BRANCH//-/_}"
  DB_URL="${!VAR:-}"
  if [ -z "$DB_URL" ]; then
    echo "$VAR 가 설정되어 있지 않습니다."
    echo "db-targets.env 에 있어야 합니다. 통합 세션에 요청하세요."
    [ -f ./db-targets.env ] && {
      echo "현재 db-targets.env 에 있는 이름:"
      grep -o '^PFP_DB_[A-Za-z0-9_]*' ./db-targets.env | sed 's/^PFP_DB_/  /'
    }
    exit 1
  fi
  echo "▸ 백엔드 ($BE_PORT) — DB '$DB_BRANCH'"
elif [ "$NEON" = 1 ]; then
  if ! resolve_neon_url; then
    echo "Neon 개발 브랜치 연결 문자열을 찾지 못했습니다. 다음 중 한 곳에 있어야 합니다:"
    echo "  1. 환경변수 DATABASE_URL_DEV"
    echo "  2. db-targets.env 의 PFP_DB_neon"
    echo "  3. Secret Manager 의 DATABASE_URL_DEV  (gcloud auth login 이 먼저)"
    echo "브랜치는 Neon 콘솔에서 운영 DB 로부터 만들고, 그 연결 문자열을 위 중 한 곳에 둡니다."
    echo "로컬 DB 로 돌리려면 --neon 을 빼거나 --db-branch <이름> 을 쓰세요."
    exit 1
  fi
  DB_URL="$NEON_URL"
  echo "▸ 백엔드 ($BE_PORT) — Neon 개발 브랜치 · $NEON_SRC · host=$(url_host "$NEON_URL")"
elif resolve_neon_url; then
  # 기본값: 브랜치 연결 문자열이 있으면 그것. 로컬 DB 를 원하면 --db-branch.
  DB_URL="$NEON_URL"
  echo "▸ 백엔드 ($BE_PORT) — Neon 개발 브랜치 (기본) · $NEON_SRC · host=$(url_host "$NEON_URL")"
else
  DB_URL="${DATABASE_URL:-}"
  echo "▸ 백엔드 ($BE_PORT) — 로컬 DB (backend/.env 설정) · Neon 브랜치 연결 문자열이 없어 --neon 기본값을 쓰지 못함"
fi

# ⚠ --reload 를 믿지 마라. 이 환경에서는 조용히 동작하지 않는다.
#
# 측정한 것 (Windows · watchfiles 1.2.0 · uvicorn):
#
#   --reload 만          → 한 번도 발동하지 않는다. cwd 전체를 감시하는데
#                          venv/(664M) 와 frontend/node_modules(402M) 가 그
#                          아래에 있다. main.py 를 touch 해도 워커 PID 가
#                          그대로다.
#   --reload-dir backend → 처음 한 번만 발동하고 그 뒤로 죽는다. 같은 파일을
#                          두 번째 touch 하면 아무 반응이 없다.
#
# 둘 다 **조용히** 실패한다. 프로세스는 --reload 를 달고 정상 기동하고 로그에
# "Started reloader process ... using WatchFiles" 까지 찍힌다.
#
# 더 나쁜 형태가 하나 더 관측됐다. 파일을 **통째로 다시 쓰면**(읽어서 문자열
# 바꾸고 전체 덮어쓰기 — 에디터의 atomic save 와 같은 모양) 두 가지가 갈린다:
#
#   한 파일 → "detected changes ... Reloading" 은 찍히는데 그 뒤에
#             "Application startup complete" 가 없다. 요청은 옛 코드로 응답한다.
#   다른 파일 → reload 메시지 자체가 안 나온다.
#
# 앞의 것이 특히 위험하다 — **로그가 리로드했다고 말하는데 안 했다.** 로그를
# 근거로 삼으면 검증이 반대로 답한다.
#
# 실제로 09:36 에 띄운 서버가 오후까지 09:36 코드를 서빙했고, 그날 고친 것을
# 브라우저로 확인한 것이 전부 옛 코드였다. 고친 것을 화면에서 확인했다고
# 믿는 상태가 제일 나쁘다 — 검증이 실패할 수 없는 형태다.
#
# 그래서: **백엔드를 고쳤으면 이 스크립트를 다시 띄워라.** 리로드 로그가
# 찍혔는지 확인하려면
#     grep "detected changes" <로그>
# 가 편집할 때마다 늘어나는지 보면 된다. 안 늘어나면 워처는 죽은 것이다.
#
# --reload-dir backend 는 남겨 둔다. 한 번이라도 도는 편이 낫고, cwd 전체를
# 훑느라 느려지는 것도 막는다.
RELOAD_OPTS="--reload --reload-dir backend"
if [ -n "$DB_URL" ]; then
  DATABASE_URL="$DB_URL" "$PY" -m uvicorn backend.main:app $RELOAD_OPTS --port "$BE_PORT" &
else
  "$PY" -m uvicorn backend.main:app $RELOAD_OPTS --port "$BE_PORT" &
fi
BE_PID=$!

echo "▸ 리로드: 믿지 마세요 — 백엔드를 고쳤으면 이 스크립트를 다시 띄우세요"
# 비밀번호는 찍지 않는다 — 리포에도 없다 (Secret TEST_USER_PASSWORD, 파일 머리 참고).
echo "▸ 프론트엔드 ($FE_PORT)  ·  로그인: dev@pfp.local (에뮬레이터 창 전용 · ./seed-test-user.sh 로 시드)"
(cd frontend && PFP_FE_PORT="$FE_PORT" PFP_BE_PORT="$BE_PORT" npm run dev)
