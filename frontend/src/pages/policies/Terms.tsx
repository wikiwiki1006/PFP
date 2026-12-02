/**
 * pages/policies/Terms.tsx — 이용약관 (/terms, 로그인 없이 열림)
 * ──────────────────────────────────────────────────────────────
 * 가입 화면의 '(필수) 이용약관에 동의합니다' 가 가리키는 문서다.
 *
 * · 버전 TERMS_VERSION 은 components/auth/signupConsent.ts 한 곳에서 가져온다 — 가입 때
 *   users.terms_version 에 기록되는 값이다 (backend/routers/auth.py 의 사본과 테스트가 대조한다).
 *   약관을 고치면 그 버전을 올리고, TERMS_EFFECTIVE 와 '부칙' 에 시행일을 더한다.
 * · 제7조(생성형 AI 활용)는 AI 기본법 제31조①의 사전고지 수단이다 (시행령 제23조①1호: 약관 기재).
 * · 제8조의 면책 문구는 Disclaimer.tsx 의 DISCLAIMER_TEXT 를 그대로 보여 준다 — 화면 하단·리포트의
 *   고지와 글자 하나 다르지 않게. 그 문구는 backend/services/disclaimer.py 와 쌍이라 여기서 고치지 않는다.
 * · 약관규제법 제7조: 운영자의 고의·중과실 책임을 빼는 조항은 무효다 — 면책 조항마다 그 단서를 둔다.
 */
import { Link } from 'react-router-dom'
import PolicyDoc, { type PolicySection } from './PolicyDoc'
import { DISCLAIMER_TEXT } from '@/components/Disclaimer'
import { TERMS_VERSION } from '@/components/auth/signupConsent'
import { OPERATOR, PRIVACY_PATH } from '@/lib/operator'

/** 이 약관 본문의 시행일 (버전 TERMS_VERSION 과 같은 날). */
const TERMS_EFFECTIVE = '2026년 12월 2일'

const mail = <a href={`mailto:${OPERATOR.email}`}>{OPERATOR.email}</a>

const sections: PolicySection[] = [
  {
    id: 'purpose',
    title: '목적',
    body: (
      <p>
        이 약관은 {OPERATOR.name}(이하 ‘운영자’)이 제공하는 줍줍(ZOOPZOOP, 이하 ‘서비스’)을 이용하는 조건과 절차,
        운영자와 회원의 권리·의무를 정합니다.
      </p>
    ),
  },
  {
    id: 'service',
    title: '서비스 내용',
    body: (
      <>
        <p>서비스는 미국·한국 주식 투자 기록과 분석을 돕는 도구입니다.</p>
        <ul>
          <li>포트폴리오: 거래 기록으로 보유 종목·현금을 관리하고 수익률·위험 지표를 보여 줍니다.</li>
          <li>시장 시나리오: 금리·환율·업종 변화가 관심 종목에 줄 수 있는 영향을 분석합니다.</li>
          <li>포트폴리오 최적화: 여러 방법으로 계산한 종목 비중을 비교합니다.</li>
          <li>트레이딩 신호: 기술적 지표와 시장 국면을 보여 줍니다.</li>
          <li>AI 리서치: 종목·산업 리포트와 전날 브리핑을 만듭니다.</li>
        </ul>
        <p>서비스는 현재 <strong>테스트 단계이며 무료</strong>입니다. 유료로 바꾸게 되면 미리 알리고 따로 동의를 받습니다.</p>
      </>
    ),
  },
  {
    id: 'signup',
    title: '회원가입',
    body: (
      <ul>
        <li><strong>만 14세 이상</strong>만 가입할 수 있습니다.</li>
        <li>이메일 또는 구글·카카오·네이버 계정으로 가입하며, 이 약관에 동의하고 만 14세 이상임을 확인해야 가입이 끝납니다.</li>
        <li>다른 사람의 정보로 가입하면 안 됩니다. 그런 사실이 확인되면 운영자는 계정을 정지하거나 삭제할 수 있습니다.</li>
        <li>가입과 이용에 필요한 개인정보는 <Link to={PRIVACY_PATH}><strong>개인정보 처리방침</strong></Link>에 따라 처리합니다.</li>
      </ul>
    ),
  },
  {
    id: 'account',
    title: '계정 관리',
    body: (
      <ul>
        <li>계정과 비밀번호는 회원이 직접 관리합니다. 다른 사람에게 빌려주거나 넘길 수 없습니다.</li>
        <li>계정이 도용된 것을 알게 되면 바로 비밀번호를 바꾸고 운영자에게 알려 주세요.</li>
        <li>회원이 입력한 보유 종목·거래 기록이 정확한지는 회원이 확인해야 합니다. 분석 결과는 입력한 기록을 바탕으로 계산됩니다.</li>
      </ul>
    ),
  },
  {
    id: 'prohibited',
    title: '금지 행위',
    body: (
      <>
        <p>회원과 이용자는 다음 행위를 해서는 안 됩니다.</p>
        <ul>
          <li>다른 사람의 계정을 쓰거나 다른 사람을 사칭하는 행위</li>
          <li>자동화 도구로 서비스를 대량 호출하거나, 이용 한도를 피하려고 여러 계정·IP 를 쓰는 행위</li>
          <li>서비스의 보안 장치를 우회하거나 서버·데이터베이스에 허락 없이 접근하는 행위</li>
          <li>서비스 화면·리포트를 운영자 허락 없이 상업적으로 재판매하거나 대량으로 다시 배포하는 행위</li>
          <li>서비스 결과물을 이용해 다른 사람에게 투자를 권유하거나, 운영자가 보증한 것처럼 알리는 행위</li>
          <li>법령이나 공공질서에 어긋나는 내용을 입력하는 행위</li>
        </ul>
      </>
    ),
  },
  {
    id: 'ai',
    title: '생성형 AI 활용 고지와 AI 결과물 표시',
    body: (
      <ul>
        <li>
          <strong>이 서비스는 생성형 AI 를 활용해 운영됩니다.</strong> 전날 브리핑, AI 애널리스트 피드백, 시장 시나리오 분석,
          AI 포트폴리오 최적화, 종목·산업 리서치 리포트는 생성형 AI(Anthropic Claude, Perplexity)가 작성하거나 작성에 참여합니다.
        </li>
        <li>AI 가 만든 결과물에는 <strong>‘AI 생성물’</strong>이라는 사실을 표시합니다.</li>
        <li>
          AI 결과물은 사실과 다르거나, 오래된 정보에 기대거나, 계산이 틀릴 수 있습니다. 중요한 내용은 원래 자료로 확인해 주세요.
          부적절한 답변을 발견하면 {mail} 로 알려 주세요.
        </li>
        <li>AI 기능을 쓸 때 AI 사업자에게 보내는 정보와 그 처리는 개인정보 처리방침의 ‘생성형 AI 활용에 관한 사항’에 있습니다.</li>
      </ul>
    ),
  },
  {
    id: 'investment',
    title: '투자 판단과 책임',
    body: (
      <>
        <blockquote>{DISCLAIMER_TEXT}</blockquote>
        <ul>
          <li>서비스가 보여 주는 정보와 분석은 투자 참고자료일 뿐이며, 특정 종목의 매수·매도를 권유하지 않습니다.</li>
          <li>투자 결정과 그 결과에 대한 책임은 회원에게 있습니다.</li>
          <li>
            시세·재무·뉴스는 외부 데이터 제공자에게서 받아 오므로 늦거나 빠지거나 틀릴 수 있습니다. 운영자는 정확한 정보를
            제공하려고 노력하지만 완전함을 보장하지 않습니다.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'change',
    title: '서비스의 변경과 중단',
    body: (
      <ul>
        <li>테스트 단계이므로 기능이 바뀌거나, 추가되거나, 없어질 수 있습니다. 중요한 변경은 미리 서비스 화면에 알립니다.</li>
        <li>점검, 장애, 외부 데이터·AI 업체의 사정으로 서비스 전부나 일부가 잠시 멈출 수 있습니다.</li>
        <li>서비스를 완전히 끝낼 때는 30일 전에 알리고, 회원이 기록을 확인할 수 있는 기간을 둡니다.</li>
        <li>서비스는 무료이므로 변경·중단에 따른 별도 보상은 하지 않습니다. 다만 운영자의 고의나 중대한 과실로 생긴 손해는 예외입니다.</li>
      </ul>
    ),
  },
  {
    id: 'limit',
    title: '이용 제한',
    body: (
      <ul>
        <li>AI 기능에는 비용 때문에 이용 횟수 제한이 있을 수 있고, 운영자는 필요하면 AI 기능을 잠시 끌 수 있습니다.</li>
        <li>회원이 이 약관을 어기면 운영자는 사유를 알리고 이용을 제한하거나 계정을 삭제할 수 있습니다. 회원은 {mail} 로 이의를 제기할 수 있습니다.</li>
      </ul>
    ),
  },
  {
    id: 'ip',
    title: '지식재산권',
    body: (
      <ul>
        <li>서비스의 화면 구성, 소프트웨어, 로고에 대한 권리는 운영자에게 있습니다.</li>
        <li>시세·재무·뉴스 등 외부 자료의 권리는 각 제공자에게 있습니다.</li>
        <li>회원이 입력한 거래 기록과 메모는 회원의 것입니다.</li>
        <li>회원은 서비스에서 만든 리포트를 개인적인 용도로 저장·인쇄할 수 있습니다. 상업적으로 재배포하려면 운영자의 허락이 필요합니다.</li>
      </ul>
    ),
  },
  {
    id: 'withdraw',
    title: '회원 탈퇴',
    body: (
      <ul>
        <li>회원은 언제든 화면 오른쪽 위 계정 메뉴 → <strong>회원 탈퇴</strong>로 탈퇴할 수 있습니다.</li>
        <li>탈퇴하면 계정과 개인정보, 보유 종목·거래 기록·리포트가 즉시 삭제되며 되돌릴 수 없습니다. 부정 이용 방지를 위해 잠시 보관하는 AI 기능 이용 기록과 장애 시 처리는 <Link to={PRIVACY_PATH}>개인정보 처리방침</Link>을 따릅니다.</li>
        <li>여러 회원이 함께 보는 종목·산업 리서치 리포트는 남고, 작성자 표시만 익명으로 바뀝니다.</li>
      </ul>
    ),
  },
  {
    id: 'liability',
    title: '책임의 제한',
    body: (
      <ul>
        <li>천재지변, 클라우드·외부 데이터·AI 업체의 장애처럼 운영자가 막을 수 없는 사유로 생긴 손해는 책임지지 않습니다.</li>
        <li>회원의 잘못(계정 관리 소홀, 잘못된 기록 입력 등)으로 생긴 손해는 책임지지 않습니다.</li>
        <li>위 내용은 운영자의 고의 또는 중대한 과실로 생긴 손해에는 적용되지 않습니다.</li>
      </ul>
    ),
  },
  {
    id: 'terms-change',
    title: '약관의 게시와 변경',
    body: (
      <ul>
        <li>이 약관은 서비스 하단의 ‘이용약관’ 링크로 언제든 볼 수 있습니다.</li>
        <li>
          약관을 바꿀 때는 시행 7일 전(회원에게 불리한 변경은 30일 전)부터 바뀌는 내용과 시행일을 알립니다.
          바뀐 약관에 동의하지 않으면 탈퇴할 수 있습니다.
        </li>
      </ul>
    ),
  },
  {
    id: 'law',
    title: '분쟁 해결과 준거법',
    body: (
      <ul>
        <li>서비스 이용에 관한 문의와 불만은 {mail} 로 보내 주세요. 운영자는 성실히 답합니다.</li>
        <li>이 약관과 서비스 이용에는 대한민국 법을 적용하며, 소송은 민사소송법에 따른 관할 법원에서 합니다.</li>
      </ul>
    ),
  },
  {
    id: 'contact',
    title: '운영자 정보와 연락처',
    body: (
      <ul>
        <li>운영자: {OPERATOR.name}</li>
        <li>이메일: {mail}</li>
        <li>전화: <a href={`tel:${OPERATOR.phone.replace(/-/g, '')}`}>{OPERATOR.phone}</a></li>
      </ul>
    ),
  },
  {
    id: 'appendix',
    title: '부칙',
    body: <p>이 약관은 <strong>{TERMS_EFFECTIVE}</strong>부터 시행합니다. (약관 버전 {TERMS_VERSION})</p>,
  },
]

export default function Terms() {
  return (
    <PolicyDoc
      title="이용약관"
      meta={`시행일 ${TERMS_EFFECTIVE} · 버전 ${TERMS_VERSION}`}
      sections={sections}
      foot={<>개인정보 처리에 관한 내용은 <Link to={PRIVACY_PATH}>개인정보 처리방침</Link>을 확인해 주세요.</>}
    />
  )
}
