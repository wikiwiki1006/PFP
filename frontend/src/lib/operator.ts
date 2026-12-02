/**
 * lib/operator.ts
 * ───────────────
 * 운영자(개인정보 보호책임자) 정보 — **이 파일 한 곳에만 둔다.**
 *
 * 읽는 곳:
 *   · pages/policies/Privacy.tsx  보호책임자·고충처리 연락처 (개인정보 보호법 제30조①6호, 제31조)
 *   · pages/policies/Terms.tsx    연락처
 *   · components/Layout.tsx       앱 하단 문의 이메일
 *   · scripts/postbuild.mjs       소개 페이지(landing.html) 푸터에 이 이메일이 그대로 있는지 검사한다 —
 *                                 정적 HTML 이라 이 상수를 import 할 수 없어 같은 값을 손으로 적어 두었다.
 *                                 이메일을 바꾸면 landing.html 도 같이 고친다 (다르면 빌드가 실패한다).
 *
 * 값은 운영자가 사이트 공개용으로 준 것이다 (2026-12-02). 도메인 메일(@zoopzoop.ai.kr)은 수신 설정이
 * 없어 쓰지 않는다.
 *
 * 이 파일은 React·`@/` 를 import 하지 않는다 (node 가 빌드 때 바로 읽는다).
 */

export const OPERATOR = {
  /** 개인정보 보호책임자 성명 — 개인 운영자 본인 (법 제31조②: 지정하지 않으면 대표자가 책임자) */
  name: '신윤환',
  /** 문의·권리 행사·고충처리 이메일 */
  email: 'wikiwiki041006@gmail.com',
  /** 문의 전화 */
  phone: '010-5651-2438',
} as const

/** 정책 문서(처리방침·이용약관) 경로 — 가입 화면이 정한 값을 그대로 쓴다 (한 곳). */
export { PRIVACY_PATH, TERMS_PATH } from '../components/auth/signupConsent.ts'
