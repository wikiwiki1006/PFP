/**
 * lib/seoRoutes.ts
 * ────────────────
 * 앱 경로별 제목·설명 — 검색 결과에 보이는 문장이다.
 *
 * 세 곳이 읽는다:
 *   · scripts/postbuild.mjs — 빌드 때 경로마다 이 문장을 넣은 HTML(dist/terminal.html …)을
 *     만든다. 앱은 자바스크립트로 그려서 검색 로봇(특히 네이버)이 경로마다 같은 제목만 봤다.
 *     본문(h1·소개 문단)은 lib/seoContent.ts — 앱 번들에 싣지 않으려고 파일을 나눴다.
 *   · components/Layout.tsx — 화면을 옮길 때 document.title 을 바꾼다.
 *   · e2e/unit/seoStatic.test.mjs — 글자 수·이름 표기를 검사한다.
 *
 * 이름 표기는 'ZOOPZOOP(줍줍)' 하나다 (운영자 결정 2026-12-04). '줍줍' 은 무순위 청약·저가 매수를
 * 뜻하는 흔한 말이라 단독으로는 이 사이트를 가리키지 못한다 — 소개 페이지(landing.html)의 제목·
 * og:site_name·구조화 데이터도 같은 표기이고, postbuild 가 어긋나면 빌드를 멈춘다.
 *
 * 메인(`/`)과 각 화면의 제목·설명은 2026-12-04 에 한 번 정리했다. 네이버는 검색 노출만 보고
 * 제목·설명을 자주 바꾸면 불이익을 줄 수 있다고 한다 — 기능이 바뀔 때만 고친다.
 * 설명은 80자 안팎(네이버 '사이트 간단 체크' 의 메인 권장치), 같은 낱말을 되풀이하지 않는다.
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node 가 빌드 때 바로 읽는다).
 */

export const SITE_URL = 'https://zoopzoop.ai.kr'
export const SITE_NAME = 'ZOOPZOOP(줍줍)'

/** 소개 페이지(`/`)의 제목 — landing.html 의 <title> 과 같아야 한다 (postbuild 가 검사). */
export const HOME_TITLE = 'ZOOPZOOP(줍줍) | 주식 포트폴리오 관리·수익률 분석'

export interface RouteMeta {
  path: string
  title: string
  description: string
}

export const ROUTE_META: RouteMeta[] = [
  {
    path: '/terminal',
    title: '주식 포트폴리오 수익률·위험 지표 | ZOOPZOOP(줍줍)',
    description: '미국·한국 주식 거래 기록으로 보유 수량·평단가·실현 손익을 계산하고, 보유 종목 수익률을 S&P 500·코스피와 같은 기간으로 비교해요.',
  },
  {
    path: '/macro',
    title: '시장 시나리오 분석 | ZOOPZOOP(줍줍)',
    description: '금리·환율·유가 같은 사건을 넣으면 AI 분석가 9명이 과거 사례, 업종 영향, 내 종목 영향을 나눠 분석해요. 매주 시나리오 8개를 준비해요.',
  },
  {
    path: '/optimizer',
    title: '포트폴리오 최적화(블랙-리터만) | ZOOPZOOP(줍줍)',
    description: 'Black-Litterman·샤프 최대·HRP·목표 수익률, 네 방식의 비중과 위험 지표를 같은 기준으로 나란히 비교해요.',
  },
  {
    path: '/timing',
    title: '트레이딩 신호(MACD·RSI) | ZOOPZOOP(줍줍)',
    description: 'S&P 500과 한국 대표 350종목을 이동평균·MACD·RSI로 살피고, 효율성 비율로 시장 국면을 나눠 보여 줘요. 매매 권유가 아니에요.',
  },
  {
    path: '/lens',
    title: 'AI 주식·산업 리서치 리포트 | ZOOPZOOP(줍줍)',
    description: '재무·밸류에이션·최근 뉴스를 모아 종목과 산업 리포트를 만들고 PDF로 내려받아요. AI가 만든 내용에는 AI 생성물이라고 표시해요.',
  },
  {
    path: '/privacy',
    title: '개인정보 처리방침 | ZOOPZOOP(줍줍)',
    description: '처리하는 개인정보 항목과 보유 기간, 처리 위탁과 국외 이전, 생성형 AI 활용, 이용자의 권리와 행사 방법을 안내합니다.',
  },
  {
    path: '/terms',
    title: '이용약관 | ZOOPZOOP(줍줍)',
    description: '서비스 이용 조건, 회원가입, 생성형 AI 활용 고지, 투자 판단 책임, 탈퇴와 분쟁 해결을 정한 이용약관입니다.',
  },
]

/** 앱 하단 탭과 같은 이름·순서 (components/Layout.tsx 의 navItems). */
export const APP_NAV: { path: string; label: string }[] = [
  { path: '/terminal', label: '포트폴리오' },
  { path: '/macro', label: '시장 시나리오' },
  { path: '/optimizer', label: '포트폴리오 최적화' },
  { path: '/timing', label: '트레이딩 신호' },
  { path: '/lens', label: 'AI 리서치' },
]

/** 없는 주소(404) 화면의 본문 — dist/404.html 과 앱의 NotFound 화면이 같은 문장을 쓴다. */
export const NOT_FOUND_TEXT = {
  h1: '페이지를 찾을 수 없어요',
  body: '주소가 바뀌었거나 없는 페이지예요. 아래에서 원하는 화면으로 이동해 주세요.',
}

/** 없는 주소의 제목 — dist/404.html 과 앱의 NotFound 화면이 같이 쓴다. */
export const NOT_FOUND_TITLE = `페이지를 찾을 수 없어요 | ${SITE_NAME}`

/** 경로의 제목. 모르는 경로면 null (호출자가 기본 제목을 쓴다).
 *  정확히 같은 경로만 맞춘다 — `/terminal/x` 는 이제 없는 주소(NotFound)다. */
export function titleForPath(pathname: string): string | null {
  const hit = ROUTE_META.find((r) => pathname === r.path)
  return hit ? hit.title : null
}
