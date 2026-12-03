/**
 * lib/seoRoutes.ts
 * ────────────────
 * 앱 경로별 제목·설명 — 검색 결과에 보이는 문장이다.
 *
 * 두 곳이 읽는다:
 *   · scripts/postbuild.mjs — 빌드 때 경로마다 이 문장을 넣은 HTML(dist/terminal.html …)을
 *     만든다. 앱은 자바스크립트로 그려서 검색 로봇(특히 네이버)이 경로마다 같은 제목만 봤다.
 *   · components/Layout.tsx — 화면을 옮길 때 document.title 을 바꾼다.
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node 가 빌드 때 바로 읽는다).
 */

export const SITE_URL = 'https://zoopzoop.ai.kr'
export const SITE_NAME = '줍줍 ZOOPZOOP'

export interface RouteMeta {
  path: string
  title: string
  description: string
}

export const ROUTE_META: RouteMeta[] = [
  {
    path: '/terminal',
    title: '포트폴리오 — 수익률·위험 지표 한눈에 | 줍줍 ZOOPZOOP',
    description: '거래 기록으로 보유 수량·평단가·실현 손익을 계산하고, 보유 종목 수익률 추이와 기간별 S&P 500·코스피 대비 성과·베타를 보여 주는 주식 포트폴리오 화면이에요.',
  },
  {
    path: '/macro',
    title: '시장 시나리오 분석 — 금리·환율·유가가 내 종목에 미치는 영향 | 줍줍 ZOOPZOOP',
    description: '매주 갱신되는 시장 시나리오 8개 중 하나를 고르거나 직접 입력하면, AI 분석가들이 금리·환율·업종 영향을 나눠 살펴보고 정리해요.',
  },
  {
    path: '/optimizer',
    title: 'AI 포트폴리오 최적화 — Black-Litterman·HRP 비중 계산 | 줍줍 ZOOPZOOP',
    description: '지수 대비 균형수익률과 AI 전망을 결합한 Black-Litterman, 샤프 최대화, HRP, 목표 수익률 최소 위험 비중을 같은 기준으로 비교해요.',
  },
  {
    path: '/timing',
    title: '트레이딩 신호 — 이동평균·MACD·RSI 기술적 지표 | 줍줍 ZOOPZOOP',
    description: 'S&P 500과 한국 대표 350종목을 이동평균·MACD·RSI로 살피고, 카우프만 효율성 비율로 시장 국면을 나눠 보여 줘요. 매매 권유가 아닌 참고 지표예요.',
  },
  {
    path: '/lens',
    title: 'AI 주식·산업 리서치 리포트 | 줍줍 ZOOPZOOP',
    description: '재무·밸류에이션·최근 뉴스를 모아 종목과 산업 리포트를 만들고 PDF로 내려받을 수 있어요. AI가 만든 내용에는 AI 생성물이라고 표시해요.',
  },
  {
    path: '/privacy',
    title: '개인정보 처리방침 | 줍줍 ZOOPZOOP',
    description: '줍줍(ZOOPZOOP)이 처리하는 개인정보 항목, 보유 기간, 처리 위탁과 국외 이전, 생성형 AI 활용, 이용자의 권리와 행사 방법을 안내합니다.',
  },
  {
    path: '/terms',
    title: '이용약관 | 줍줍 ZOOPZOOP',
    description: '줍줍(ZOOPZOOP) 서비스 이용 조건, 회원가입, 생성형 AI 활용 고지, 투자 판단 책임, 탈퇴와 분쟁 해결을 정한 이용약관입니다.',
  },
]

/** 경로의 제목. 모르는 경로면 null (호출자가 기본 제목을 쓴다). */
export function titleForPath(pathname: string): string | null {
  const hit = ROUTE_META.find((r) => pathname === r.path || pathname.startsWith(r.path + '/'))
  return hit ? hit.title : null
}
