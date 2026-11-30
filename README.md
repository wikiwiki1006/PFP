# ZOOPZOOP (PFP)

개인 투자 관리 플랫폼. 미국·한국 두 시장을 **완전히 분리해서** 다룬다.

- 운영: https://zoopzoop.ai.kr (Firebase 기본 주소 https://personalfinancialplatform.web.app 도 같은 사이트)
- 백엔드: FastAPI → Cloud Run (`pfp-backend`, asia-southeast1)
- 프론트: React 18 + TypeScript + Vite → Firebase Hosting (`/api/**` 는 Cloud Run 으로 리라이트)
- DB: PostgreSQL (Neon) · 인증: Firebase Auth (이메일 · 카카오 · 네이버)

## 화면

| 경로 | 화면 | 내용 |
|---|---|---|
| `/terminal` | 포트폴리오 | 보유·거래 입력, 자산곡선, 수익률·베타, 섹터 변동, 전날 브리핑·AI 피드백·뉴스 |
| `/macro` | 시장 시나리오 | 거시 이벤트를 입력하면 다중 에이전트가 시나리오 리포트를 생성 |
| `/optimizer` | 포트폴리오 최적화 | 입력한 종목으로 Black-Litterman + AI 뷰 최적화 (잡 기반) |
| `/timing` | 트레이딩 신호 | 시장 국면(ER), SMA/MACD/RSI 매매신호 스캔, 페어 트레이딩 탐색 |
| `/lens` | AI 리서치 | 종목·산업 리포트 생성, 과거 리포트 |

로그인 없이도 공개 시장 데이터는 보이고, 개인 패널은 예시 데이터로 흐리게 미리보기된다.

## 개발

```bash
./setup.sh      # 새 머신: venv · node_modules · backend/.env · secrets/ (gcloud 로그인 필요)
./dev.sh        # 백엔드 :8000 + 프론트 :3000 (로컬 DB)
```

테스트·빌드(커밋 전 필수):

```bash
PYTHONPATH=$PWD venv/Scripts/python.exe -m pytest backend/tests -q   # macOS/Linux: venv/bin/python
cd frontend && npm run build
```

개발 규칙·구조·배포·병렬 협업은 [CLAUDE.md](CLAUDE.md), 알려진 문제는 [ISSUES.md](ISSUES.md) 에 있다.
