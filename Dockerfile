# Cloud Run 용 FastAPI 백엔드 이미지.
# 프론트엔드는 Firebase Hosting 이 서빙하므로 여기엔 포함하지 않는다.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 의존성 먼저 설치 — 소스만 바뀐 재빌드에서 이 레이어를 재사용한다
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/

# Cloud Run 은 PORT 를 주입한다 (기본 8080).
# 서버리스라 백그라운드 스케줄러는 끈다 — 인스턴스가 0으로 내려가면 못 돈다.
ENV PORT=8080 ENABLE_SCHEDULER=false
EXPOSE 8080

# 워커(프로세스) 수 — WEB_CONCURRENCY (2026-12-08).
#
# 인스턴스는 2 vCPU 인데 파이썬 프로세스 하나는 GIL 때문에 사실상 1코어만 쓴다. 워커 2개면 놀던 코어를
# 쓴다. 워커가 여럿이면 코드가 하는 일 (WEB_CONCURRENCY 를 읽는다):
#   · FMP 속도 조절(fmp._rate_limits) — 인스턴스 합계를 나눈다. 분당은 내림(200 → 100씩, 계정 한도 쪽),
#     초당은 올림(5 → 3씩, 요청 하나의 처리량을 반 아래로 떨어뜨리지 않게).
#   · yfinance(main._per_worker_yf_env) — 동시 다운로드 YF_CONCURRENCY 를 인스턴스 합계로 보고 나누고
#     (4 → 2씩), sqlite 캐시 디렉터리를 워커마다 따로 쓴다 (/tmp/py-yfinance-w<pid>).
#   · DB 커넥션 상한은 나누지 않는다 — 워커마다 80, 인스턴스 160 (이유: db.default_pool_max).
#   · 기동 정비(스키마·잡 정리)는 컨테이너에서 한 워커만 하고(main._once_per_container), 프로세스 안
#     스케줄러는 켜지 않는다.
#
# **이미지 기본값은 1 이다.** 2 로 올리기 전에 Cloud Run 시작 프로브를 HTTP /health 로 바꿔야 한다:
# 워커가 여럿이면 uvicorn(0.49) 부모가 앱을 한 번 import 한 뒤 포트를 **먼저** 열고, 워커는 그 뒤에
# import·기동(lifespan: DB 풀·스키마)한다. 기본 TCP 프로브는 포트만 보므로 ① 워커가 준비되기 전에 새
# 인스턴스·새 리비전으로 요청이 와서 몇 초씩 기다리고, ② 워커의 기동(lifespan)이 실패해도 부모는 포트를
# 쥔 채 워커를 계속 되살린다 — 배포가 거절되지 않고 응답 못 하는 리비전이 트래픽을 받는다.
# (import 오류와 main._refuse_unsafe_runtime 의 기동 거부는 부모가 import 할 때 나므로 포트를 열기 전에
# 부모가 죽는다 — 이건 워커 1개일 때처럼 배포가 거절된다.)
# 워커 1개일 때는 기동이 끝나야 포트가 열리고, 실패하면 프로세스가 끝나 배포가 거절된다.
# 메모리: 부모도 앱을 import 하므로 워커 2개면 앱이 세 벌 올라간다(부모는 요청을 받지 않는다).
#
# 프로브 허용 시간(periodSeconds × failureThreshold)은 기본 TCP 프로브와 같은 **240초 이상**으로 둔다.
# 두 번째 워커는 스키마 락을 STARTUP_LOCK_WAIT_SEC(120초)까지 기다리고, 첫 워커의 스키마 적용도 다른
# 인스턴스의 DDL 에 걸리면 수십 초가 걸린다 — 그동안 두 워커 다 기동 중이면 프로브에 답할 프로세스가 없다.
# 관계: STARTUP_LOCK_WAIT_SEC(120) < 프로브 허용(240). 하나를 바꾸면 다른 것도 본다.
#
# 올리는 법 (재빌드 없이, 되돌릴 때는 WEB_CONCURRENCY=1):
#   gcloud run services update pfp-backend --region asia-southeast1 \
#     --startup-probe=httpGet.path=/health,periodSeconds=5,timeoutSeconds=3,failureThreshold=48 \
#     --update-env-vars=WEB_CONCURRENCY=2
# 켠 뒤 볼 것: 메모리 사용률(워커마다 pandas 등을 따로 올린다), 로그의 'Child process [..] died',
# 미국 collect-prices 한 번의 소요 시간 — 요청 하나는 한 워커의 FMP 분당 100 안에서 돌므로 120종목이면
# 60초를 넘길 수 있고, 같은 요청의 장부 미리 받기(internal._COLLECT_PREWARM_UNTIL 120초 예산)가 줄어든다.
# attempt-deadline(미국 540초) 안인지 확인한다. 모자라면 FMP_MAX_PER_MINUTE 를 같이 올린다(계정 한도 300).
#
# 워커 생존 확인: 부모가 0.5초마다 묻고 이 시간 안에 답이 없으면 워커를 죽이고 새로 띄운다(진행 중 요청도
# 같이 죽는다). uvicorn 기본 5초는 GIL 을 오래 쥐는 계산이나 요청 밖 CPU 스로틀링에 걸릴 수 있어 늘린다.
ENV WEB_CONCURRENCY=1 WORKER_HEALTHCHECK_TIMEOUT=60

CMD exec uvicorn backend.main:app --host 0.0.0.0 --port ${PORT} --workers ${WEB_CONCURRENCY} --timeout-worker-healthcheck ${WORKER_HEALTHCHECK_TIMEOUT}
