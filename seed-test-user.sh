#!/usr/bin/env bash
# 인증 에뮬레이터에 고정 테스트 계정(dev@pfp.local)을 만들고 두 시장 포트폴리오를 채운다.
#
#   ./seed-test-user.sh
#
# 에뮬레이터의 인증 저장소는 운영과 완전히 별개라, 켜고 나면 계정이 하나도
# 없다. 한 번 시드하면 다섯 창이 전부 그 계정으로 로그인한다 (저장소를
# 공유하므로 창마다 돌릴 필요는 없다). 포트폴리오는 **이 창의 DB** 에 들어가므로
# 그건 창마다 돌린다 (backend/.env 의 DB_NAME 이 가리키는 곳).
#
# 에뮬레이터를 내렸다 다시 띄우면 데이터가 사라지므로 다시 돌린다.
#
# 비밀번호는 리포에 없다. Secret Manager 의 TEST_USER_PASSWORD 를 받아 이 호출의
# 프로세스 환경으로만 넘긴다 — 파일에 쓰지 않는다. 예전에는 dev.sh 머리에 평문으로
# 있었고, 그 계정이 운영 Firebase 에 생기는 순간 공개 리포의 비밀번호로 운영에
# 들어갈 수 있었다 (ISSUES S-1).
set -euo pipefail
cd "$(dirname "$0")"

if   [ -x ./venv/bin/python ];         then PY=./venv/bin/python
elif [ -x ./venv/Scripts/python.exe ]; then PY=./venv/Scripts/python.exe
else echo "venv 가 없습니다 (./setup.sh 를 먼저 돌리세요)"; exit 1
fi

PORT=9099
if ! (command -v netstat >/dev/null 2>&1 &&
      netstat -ano -p tcp 2>/dev/null | grep -qE "[:.]$PORT[[:space:]].*(LISTENING|LISTEN)"); then
  echo "인증 에뮬레이터가 $PORT 에 떠 있지 않습니다. 먼저 ./auth-emulator.sh 를 돌리세요."
  exit 1
fi

# 이미 환경에 있으면 그 값을 쓴다 (gcloud 없는 머신에서 값을 직접 넘길 때).
# 없으면 Secret Manager 에서 받는다. gcloud 의 stderr 는 가리지 않는다 — "인증이
# 안 됐다" 와 "권한이 없다" 는 거기에만 찍힌다.
if [ -z "${TEST_USER_PASSWORD:-}" ]; then
  if ! command -v gcloud >/dev/null 2>&1; then
    echo "gcloud 가 없습니다. Secret Manager 에서 TEST_USER_PASSWORD 를 받으려면 Cloud SDK 가 필요합니다." >&2
    echo "  https://cloud.google.com/sdk/docs/install 설치 후  gcloud auth login" >&2
    echo "  (값을 이미 알고 있으면  TEST_USER_PASSWORD=... ./seed-test-user.sh  로 넘겨도 된다)" >&2
    exit 1
  fi
  if ! TEST_USER_PASSWORD="$(gcloud secrets versions access latest \
         --secret=TEST_USER_PASSWORD --project=personalfinancialplatform)" \
     || [ -z "$TEST_USER_PASSWORD" ]; then
    echo "Secret Manager 에서 TEST_USER_PASSWORD 를 받지 못했습니다." >&2
    echo "  gcloud auth login 이 돼 있는지, 그 계정에 secretmanager.versions.access 권한이 있는지 확인하세요." >&2
    exit 1
  fi
fi

# 변수는 이 호출에만 준다. 파일에 남기지 않는 이유는 dev.sh 주석 참고 (§7.8).
echo "▸ 에뮬레이터에 dev@pfp.local 시드 + 포트폴리오(US/KR)"
TEST_USER_PASSWORD="$TEST_USER_PASSWORD" FIREBASE_AUTH_EMULATOR_HOST=127.0.0.1:$PORT \
  "$PY" -m backend.scripts.seed_test_user
