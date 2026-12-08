/**
 * pages/policies/Privacy.tsx — 개인정보 처리방침 (/privacy, 로그인 없이 열림)
 * ─────────────────────────────────────────────────────────────────────────
 * 근거: 개인정보 보호법 제30조①, 시행령 제31조①, 표준 개인정보 보호지침 제18~22조.
 *
 * **본문은 실제 코드 동작과 같아야 한다.** 아래가 바뀌면 이 파일도 고친다:
 *   · 저장 항목    backend/db/schema.py(users·holdings·trade_log·reports·
 *                  deep_analysis_usage·jobs·anon_rate_limit) · routers/auth.py(공급자별 프로필 항목)
 *   · 보관 기간    services/job_store._JOB_TTL_HOURS(24h) · db/rate_limit_repo._PURGE_OLDER_THAN_HOURS(24h)
 *                  · db/usage_repo.WINDOW_HOURS(탈퇴자 이용 기록 24h)
 *                  (AI 피드백 저장분 analysis_cache 는 2026-12-08 기능 삭제와 함께 schema.purge_analyst_feedback 가 지웠다)
 *                  · Cloud Logging _Default 버킷(30일)
 *   · 정리 주기    db/scheduler._update_daily_prices (Cloud Scheduler 20분) · routers/internal(고아 계정 행)
 *   · 탈퇴 삭제    routers/auth.delete_me → db/users_repo.delete_user (실패 시 503 + purge_orphan_user_rows)
 *   · IP 기록      services/anon_quota(비로그인 시세 경로) · routers/optimizer(비로그인 AI 최적화)
 *   · AI 전송      services/daily_report · ai_analysis(시나리오) · portfolio_optimizer(AI 뷰)
 *                  · report_writer
 *   · 국외 처리    firebase.json(Cloud Run asia-southeast1) · Neon aws-ap-southeast-1 · Firebase Auth(미국)
 *   · 브라우저 저장소 lib/firebase · authHint · AuthContext · market · ThemeContext · TourContext ·
 *                  signupWelcome · marketStorage · AlphaTerminal(pfp_right_panel_w)
 *   · 외부 리소스  index.css(Google Fonts) · landing.html(jsDelivr) · TradingViewChart
 *                  · UserMenu(소셜 프로필 사진 — 사업자 이미지 서버에서 직접)
 *   · 가입 화면 고지 components/auth/signupConsent.ts
 * 내용을 바꾸면 PRIVACY_EFFECTIVE 와 '변경 이력' 에 한 줄을 더한다 (표준지침 제21조).
 */
import { Link } from 'react-router-dom'
import PolicyDoc, { PolicyTable, type PolicySection } from './PolicyDoc'
import { OPERATOR, TERMS_PATH } from '@/lib/operator'

export const PRIVACY_EFFECTIVE = '2026년 12월 9일'

const mail = <a href={`mailto:${OPERATOR.email}`}>{OPERATOR.email}</a>

const sections: PolicySection[] = [
  {
    id: 'purpose',
    title: '개인정보의 처리 목적',
    body: (
      <>
        <p>운영자는 다음 목적으로만 개인정보를 처리합니다. 목적이 바뀌면 미리 알리고, 필요하면 동의를 받습니다.</p>
        <ul>
          <li><strong>회원 관리</strong>: 가입·로그인, 본인 식별, 중복 가입 방지, 비밀번호 재설정 메일 발송, 탈퇴 처리</li>
          <li><strong>포트폴리오 기능</strong>: 보유 종목·거래 기록 저장, 수익률·위험 지표 계산</li>
          <li><strong>AI 기능</strong>: 전날 브리핑, 시장 시나리오 분석, AI 포트폴리오 최적화, 종목·산업 리서치 리포트 생성</li>
          <li><strong>이용 한도 관리</strong>: AI 기능 이용 횟수 확인, 로그인하지 않은 이용자의 AI 최적화·시세 조회 남용 방지</li>
          <li><strong>서비스 운영</strong>: 장애 대응, 보안 점검, 문의·고충 처리</li>
        </ul>
        <p>광고·마케팅 목적으로는 처리하지 않습니다.</p>
      </>
    ),
  },
  {
    id: 'items',
    title: '처리하는 개인정보 항목과 법적 근거',
    body: (
      <>
        <p>
          운영자는 서비스에 꼭 필요한 최소한의 정보만 처리합니다. 회원 계정과 서비스 제공에 필요한 정보는
          이용 계약을 이행하기 위해 <strong>동의 없이</strong> 처리하고(개인정보 보호법 제15조제1항제4호),
          그 항목을 아래에 공개합니다(같은 법 제22조제3항).
        </p>
        <h3>가. 계약 이행을 위해 처리하는 정보 (법 제15조제1항제4호)</h3>
        <PolicyTable
          head={['구분', '항목']}
          rows={[
            ['이메일 가입', <>이메일, 비밀번호, 아이디·닉네임(이메일에서 자동으로 만들며 닉네임은 바꿀 수 있음)<br />
              <span className="policy-note">비밀번호는 가입·로그인 때 서버를 거쳐 Google Firebase 로 전달되며, 운영자의 데이터베이스에는 저장하지 않습니다.</span></>],
            ['구글 가입', 'Google 계정 고유 ID, 이메일, 이메일 인증 여부, 이름(기본 닉네임), 프로필 사진 주소'],
            ['네이버 가입', '네이버 회원 식별값, 이메일, 이름(제공된 경우 기본 닉네임) 또는 별명, 프로필 사진 주소'],
            ['계정 공통', '가입 방법, 가입 시각, 마지막 로그인 시각, 처음 열 시장 설정, 동의한 이용약관 버전과 동의 시각, 만 14세 이상 확인 시각'],
            ['서비스 이용 정보', '보유 종목·수량·평균단가·업종, 거래 기록(날짜·종목·수량·가격·메모), 만든 브리핑·시나리오 리포트, AI 기능 이용 기록(기능 종류·시각), 진행 중인 분석 작업의 상태와 결과'],
          ]}
        />
        <p className="policy-note">프로필 사진 주소는 화면 오른쪽 위 계정 메뉴의 아바타로만 씁니다. 사진은 브라우저가 그 사업자의 이미지 서버에서 직접 불러옵니다(13절).</p>

        <h3>나. 서비스 운영과 남용 방지를 위해 처리하는 정보 (법 제15조제1항제6호)</h3>
        <PolicyTable
          head={['구분', '항목']}
          rows={[
            ['로그인하지 않은 이용', <>접속 IP 주소, 이용 시각 (이용 횟수 제한에 사용)<br />
              <span className="policy-note">AI 포트폴리오 최적화, 그리고 시장 국면·기술적 차트·페어 분석·매매신호 점수·종목 상세·종목 코드 확인을 로그인하지 않고 쓸 때 기록합니다. 로그인하면 기록하지 않습니다.</span></>],
            ['서버 접속 기록', '접속 IP 주소, 요청 주소, 요청 시각, 응답 결과, 브라우저 정보(User-Agent)'],
          ]}
        />

        <h3>다. 동의를 받아 처리하는 정보</h3>
        <p>
          현재 없습니다. 예전에 가입 완료 창에서 선택 입력으로 받던 <strong>나이는 2026년 12월 2일부터 받지 않으며</strong>,
          이미 받은 값은 삭제했습니다. 주민등록번호·전화번호·생년월일과 민감정보는 받지 않습니다.
        </p>
      </>
    ),
  },
  {
    id: 'collect',
    title: '개인정보의 수집 방법',
    body: (
      <ul>
        <li>회원가입·계정 설정·포트폴리오 화면에서 이용자가 직접 입력</li>
        <li>구글·네이버 로그인을 쓰면, 이용자가 그 사업자 화면에서 제공에 동의한 항목을 그 사업자로부터 받음. 네이버로 가입하면 이용약관 동의와 만 14세 이상 확인을 네이버 로그인 화면에서 받고, 그 동의 여부를 네이버에서 확인함</li>
        <li>서비스를 이용하는 과정에서 자동으로 생성(접속 기록, AI 기능 이용 기록, 마지막 로그인 시각)</li>
      </ul>
    ),
  },
  {
    id: 'retention',
    title: '개인정보의 보유 및 이용 기간',
    body: (
      <>
        <p>개인정보는 아래 기간이 지나거나 회원이 탈퇴하면 지체 없이 파기합니다.</p>
        <PolicyTable
          head={['정보', '보유 기간']}
          rows={[
            ['회원 정보, 보유 종목·거래 기록, 만든 리포트', <strong>회원 탈퇴 시까지</strong>],
            ['AI 기능 이용 기록 (기능 종류·시각)', <><strong>회원 탈퇴 시까지</strong>. 다만 탈퇴 전 24시간 안의 기록은 탈퇴 후 다시 가입해 이용 한도를 다시 쓰는 부정 이용을 막기 위해 <strong>탈퇴 후 최대 24시간</strong> 보관한 뒤 삭제</>],
            ['분석 작업의 상태와 결과', <><strong>생성 후 24시간</strong> (지나면 정리 작업에서 삭제, 탈퇴하면 즉시 삭제)</>],
            ['로그인하지 않은 이용자의 IP 주소 (AI 최적화·시세 조회 횟수 제한)', <strong>24시간</strong>],
            ['서버 접속 기록 (Google Cloud Logging)', <strong>30일</strong>],
            ['웹 페이지 전송 기록 (Firebase Hosting)', 'Google 이 접속 IP 를 몇 개월 보관한다고 밝히고 있습니다 (Google 정책에 따름)'],
          ]}
        />
        <p className="policy-note">기간이 정해진 정보는 20분 간격으로 도는 서버 정리 작업이 지우므로, 기간이 지난 뒤 첫 정리 때 삭제됩니다.</p>
        <p>법령에 따라 따로 보존해야 하는 정보는 현재 없습니다. 현재 결제 기능이 없어 결제 정보를 받지 않습니다.</p>
      </>
    ),
  },
  {
    id: 'destroy',
    title: '개인정보의 파기 절차 및 방법',
    body: (
      <>
        <ul>
          <li>
            <strong>탈퇴하면 즉시 삭제합니다.</strong> 먼저 로그인 계정(Google Firebase)을 지우고, 이어서 데이터베이스의
            회원 정보·보유 종목·거래 기록·리포트·분석 작업 기록을 한 번에 지웁니다.
          </li>
          <li>
            <strong>AI 기능 이용 기록(기능 종류·시각)</strong>은 탈퇴 후 다시 가입해 하루 이용 한도를 다시 쓰는 부정 이용을 막기 위해,
            탈퇴 전 24시간 안의 기록만 <strong>탈퇴 후 최대 24시간</strong> 보관한 뒤 정리 작업에서 지웁니다. 그보다 오래된 기록은 탈퇴할 때 바로 지웁니다.
          </li>
          <li>
            일시적인 장애로 로그인 계정은 지웠지만 데이터베이스 삭제가 실패하면, 탈퇴 화면에 그 사실을 알리고 남은 데이터는
            서버 정리 작업이 자동으로 다시 지웁니다. 그래도 남으면 운영자가 확인해 지웁니다.
          </li>
          <li>
            종목·산업 리서치 리포트는 같은 종목을 요청한 모든 이용자가 함께 보는 공용 자료라 남겨 두되,
            <strong> 작성자 표시만 익명으로 바꿉니다.</strong> 이 리포트에는 요청한 사람의 개인정보가 들어 있지 않습니다.
          </li>
          <li>
            분석 작업 기록(브리핑·리포트·시나리오·최적화를 만드는 동안의 상태와 결과)은 탈퇴하지 않아도
            <strong> 생성 후 24시간</strong>이 지나면 정리 작업에서 지웁니다.
          </li>
          <li>보유 기간이 끝난 정보(분석 작업, IP 기록, 탈퇴한 회원의 AI 기능 이용 기록)는 20분 간격으로 도는 정리 작업이 지웁니다.</li>
          <li>
            전자 파일은 복구할 수 없도록 데이터베이스에서 삭제합니다. 데이터베이스 업체가 장애 복구용으로 남기는 이력은
            그 업체가 정한 보관 기간이 지나면 자동으로 사라집니다. 종이 문서로는 개인정보를 보관하지 않습니다.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'third-party',
    title: '개인정보의 제3자 제공',
    body: (
      <p>
        운영자는 개인정보를 제3자에게 제공하지 않습니다. 다만 법령에 특별한 규정이 있거나 수사기관이 법령에 정한 절차에 따라
        요구하는 경우는 예외입니다.
      </p>
    ),
  },
  {
    id: 'outsourcing',
    title: '개인정보 처리의 위탁',
    body: (
      <>
        <p>운영자는 서비스 제공을 위해 다음 업체에 개인정보 처리를 맡깁니다.</p>
        <PolicyTable
          head={['수탁자', '맡기는 업무']}
          rows={[
            ['Google LLC', 'Firebase Authentication(로그인·계정 인증, 비밀번호 보관, 비밀번호 재설정 메일 발송), Firebase Hosting(웹 페이지 전송), Google Cloud Run·Cloud Logging(서버 운영, 접속 기록 보관)'],
            ['Databricks, Inc. (Neon, LLC 의 모회사)', 'Neon 데이터베이스 보관·운영'],
            ['Anthropic, PBC', 'AI 브리핑·시장 시나리오 분석·리서치 리포트의 문장 생성'],
            ['Perplexity AI, Inc.', '뉴스·웹 검색, AI 포트폴리오 최적화의 종목별 전망 생성'],
          ]}
        />
        <p>
          위탁 내용은 각 업체의 이용약관과 데이터 처리 부속서(위탁 업무 외 처리 금지, 안전조치, 재위탁 제한 등)로 정합니다.
          수탁자나 업무가 바뀌면 이 처리방침으로 알립니다.
        </p>
      </>
    ),
  },
  {
    id: 'overseas',
    title: '개인정보의 국외 이전',
    body: (
      <>
        <p>
          서비스의 서버·데이터베이스·로그인과 AI 기능은 해외 업체가 운영하므로, 개인정보가 아래와 같이 국외로 이전됩니다.
          이는 이용 계약 이행에 필요한 처리 위탁·보관이며 이 처리방침에 공개하는 방식으로 진행합니다
          (개인정보 보호법 제28조의8제1항제3호 가목). 모든 전송은 암호화된 통신(HTTPS/TLS)으로 합니다.
        </p>
        <PolicyTable
          minWidth={900}
          head={['받는 자 (연락처)', '국가', '이전 항목', '시기·방법', '목적', '보유 기간']}
          rows={[
            [<>Google LLC — Firebase Authentication<br /><span className="policy-note">support.google.com/cloud/contact/dpo</span></>,
              '미국', '이메일, 비밀번호(일방향 암호화되어 보관), 계정 고유 ID, 이름·닉네임, 프로필 사진 주소',
              '가입·로그인할 때 네트워크 전송', '계정 인증', '회원 탈퇴 시까지'],
            [<>Google LLC — Cloud Run · Cloud Logging</>,
              '싱가포르(서버), 접속 기록은 Google 데이터센터',
              '서비스 이용 중 주고받는 정보 전체, 서버 접속 기록',
              '서비스를 이용할 때마다 네트워크 전송', '서버 운영, 장애 대응', '처리 즉시(서버는 저장하지 않음), 접속 기록 30일'],
            [<>Google LLC — Firebase Hosting</>,
              '전 세계(가장 가까운 전송 서버)', '접속 IP 주소, 브라우저 정보',
              '페이지를 열 때 네트워크 전송', '웹 페이지 전송', 'Google 정책에 따름(몇 개월)'],
            [<>Databricks, Inc. (Neon)<br /><span className="policy-note">privacy@databricks.com</span></>,
              '싱가포르 (AWS ap-southeast-1)', '2절의 회원 정보·서비스 이용 정보 전체, 로그인하지 않은 이용자의 IP 주소',
              '서비스 이용 중 상시 네트워크 전송', '데이터베이스 보관', '4절의 보유 기간과 같음'],
            [<>Anthropic, PBC<br /><span className="policy-note">privacy@anthropic.com</span></>,
              '미국', '9절에 적은 AI 기능 요청 내용 (이름·이메일·회원 ID 는 보내지 않음)',
              'AI 기능을 실행할 때 API 로 전송', 'AI 문장 생성', 'Anthropic 정책상 30일 이내 삭제 (이용 정책 위반으로 분류된 요청은 최대 2년)'],
            [<>Perplexity AI, Inc.<br /><span className="policy-note">support@perplexity.ai</span></>,
              '미국', '종목 코드·종목명, 시장 시나리오 문구 (이름·이메일·회원 ID 는 보내지 않음)',
              'AI 기능을 실행할 때 API 로 전송', '뉴스 검색, 종목 전망 생성', 'Perplexity API 정책에 따름 (공개된 보관 기간 없음)'],
          ]}
        />
        <h3>국외 이전을 원하지 않는 경우</h3>
        <ul>
          <li>
            로그인·서버·데이터베이스 이전은 서비스를 운영하는 데 꼭 필요해서 이것만 따로 거부할 수는 없습니다.
            원하지 않으면 가입하지 않거나, 계정 메뉴의 <strong>회원 탈퇴</strong>로 언제든 이전을 멈출 수 있습니다.
          </li>
          <li>
            AI 사업자(Anthropic·Perplexity)로의 전송은 <strong>AI 기능을 실행할 때만</strong> 일어납니다.
            AI 기능(전날·장중 브리핑, 시장 시나리오, AI 최적화, 리서치 리포트)을 쓰지 않으면 이용자에 관한 정보는 전송되지 않으며,
            다른 기능은 그대로 이용할 수 있습니다.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'ai',
    title: '생성형 AI 활용에 관한 사항',
    body: (
      <>
        <p>
          이 서비스는 생성형 AI 를 활용해 분석·리포트를 만들며, AI 가 만든 결과물에는 그 사실을 표시합니다.
          AI 기능을 실행하면 다음 정보가 AI 사업자에게 전송됩니다.
        </p>
        <PolicyTable
          head={['기능', '보내는 정보', '받는 곳']}
          rows={[
            ['전날 브리핑', '뉴스 요약을 실을 보유 종목의 코드·종목명, 그 종목의 그날 시장 등락률(공개 시세)과 관련 뉴스 제목만 보냅니다. 누구의 보유인지, 수량·평균단가·평가액·손익은 보내지 않습니다 (포트폴리오 수치는 서비스가 직접 계산). 만든 요약은 같은 종목을 가진 이용자에게 공용으로 다시 씁니다. ‘오늘 장 시작 전 빅 이벤트’는 개인 정보 없이 시장 단위로 만듭니다.', 'Anthropic (뉴스 요약·이벤트 정리), Perplexity (종목 이름·시장 이름으로 뉴스 검색)'],
            ['장중 브리핑', '뉴스 요약을 실을 보유 종목의 코드·종목명, 그 종목의 지금 시장 등락 방향(상승·하락, 공개 시세)과 관련 뉴스 제목만 보냅니다. 누구의 보유인지, 수량·평균단가·평가액·손익은 보내지 않습니다 (포트폴리오 수치는 서비스가 직접 계산). 요약은 30분 단위로 같은 종목을 가진 이용자에게 공용으로 다시 씁니다. ‘지금 화제인 사건’은 개인 정보 없이 시장 단위로 만듭니다.', 'Anthropic (뉴스 요약·사건 정리), Perplexity (종목 이름·시장 이름으로 뉴스 검색)'],
            ['시장 시나리오 분석', '입력하거나 고른 시나리오 문구, 직접 입력한 관심 종목 코드 (보유 수량·단가는 보내지 않음)', 'Anthropic, Perplexity'],
            ['AI 포트폴리오 최적화', '최적화할 종목 코드·종목명', 'Perplexity'],
            ['종목·산업 리서치 리포트', '종목 또는 산업 이름과 공개 재무·시세 자료', 'Anthropic, Perplexity'],
          ]}
        />
        <ul>
          <li><strong>이름·이메일·회원 ID 같은 식별 정보는 AI 사업자에게 보내지 않습니다.</strong></li>
          <li>
            <strong>미국 뉴스 제목 번역</strong>: 뉴스 목록과 브리핑의 미국 기사 제목은 공개된 기사 제목만 Anthropic 에 보내 한국어로 번역합니다.
            누가 보는지에 관한 정보는 보내지 않고, 같은 제목은 한 번만 번역해 모든 이용자에게 같이 보여 줍니다. 번역한 제목에는 ‘제목 번역: AI’ 를 표시하고 원문도 함께 보여 줍니다.
          </li>
          <li>
            <strong>학습 이용</strong>: Anthropic 은 상업용 API 로 받은 입력·출력을 기본적으로 모델 학습에 쓰지 않는다고 밝히고 있고,
            Perplexity 도 API 고객 콘텐츠를 생성형 AI 모델 학습에 쓰지 않는다고 밝히고 있습니다. 운영자도 이용자의 정보를 AI 학습에 쓰지 않습니다.
          </li>
          <li>
            <strong>서비스 안의 저장</strong>: 만든 브리핑·시나리오 리포트는 탈퇴할 때까지 보관합니다(4절).
          </li>
          <li>
            AI 결과물은 사실과 다르거나 부정확할 수 있습니다. 부적절한 답변을 발견하면 {mail} 로 알려 주세요.
          </li>
          <li>
            시세·뉴스를 조회할 때 외부 데이터 제공자(Financial Modeling Prep, Yahoo Finance, 금융감독원 전자공시(Open DART), 금융위원회(공공데이터포털), 네이버 뉴스 검색 등)에는 종목 코드·종목명만 보내며,
            누가 그 종목을 보유했는지는 보내지 않습니다.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'rights',
    title: '정보주체의 권리와 행사 방법',
    body: (
      <>
        <p>이용자는 언제든지 자기 개인정보의 열람, 정정·삭제, 처리정지, 동의 철회를 요구할 수 있습니다.</p>
        <ul>
          <li><strong>화면에서 바로</strong>: 계정 메뉴 → 계정 설정에서 닉네임·처음 열 시장을 바꾸고, 포트폴리오 화면에서 보유 종목과 거래 기록을 고치거나 지울 수 있습니다.</li>
          <li><strong>회원 탈퇴</strong>: 화면 오른쪽 위 계정 메뉴 → 회원 탈퇴. 확인하면 즉시 개인정보가 삭제됩니다(부정 이용 방지를 위한 AI 기능 이용 기록과 장애 시 처리는 5절).</li>
          <li><strong>이메일 요청</strong>: {mail} 로 요청하면 <strong>10일 이내</strong>에 처리하고 결과를 알려 드립니다. 본인 확인을 위해 가입한 이메일로 보내 주세요. 대리인이 요청할 때는 위임 사실을 확인할 수 있는 자료가 필요합니다.</li>
          <li>
            <strong>이의제기</strong>: 요구가 법령에 따라 거절되거나 일부만 처리되면 그 사유와 이의제기 방법을 함께 알려 드립니다.
            결과에 동의하지 않으면 같은 이메일로 이의를 제기할 수 있고, 운영자는 10일 이내에 다시 검토해 답합니다.
          </li>
        </ul>
      </>
    ),
  },
  {
    id: 'children',
    title: '만 14세 미만 아동의 개인정보',
    body: (
      <p>
        이 서비스는 <strong>만 14세 미만은 가입할 수 없습니다.</strong> 가입할 때 만 14세 이상임을 확인받으며,
        만 14세 미만이 가입한 사실을 알게 되면 해당 계정과 정보를 지체 없이 삭제합니다.
      </p>
    ),
  },
  {
    id: 'storage',
    title: '자동 수집 장치(쿠키·브라우저 저장소)의 설치·운영 및 거부',
    body: (
      <>
        <p>
          이 서비스는 <strong>쿠키를 쓰지 않습니다.</strong> 대신 화면 동작을 위해 이용자의 브라우저 저장소(localStorage·sessionStorage)에
          다음 정보를 저장합니다. 이 정보는 이용자의 기기에만 있고 운영자 서버로 따로 보내지 않습니다.
        </p>
        <PolicyTable
          head={['저장 내용', '저장소', '목적']}
          rows={[
            ['로그인 정보(Firebase 인증 토큰, 계정 ID·이메일·이름)', '로그인 상태 유지를 켜면 localStorage, 끄면 sessionStorage', '로그인 유지'],
            ['로그인 표식(pfp:signedIn), 마지막 로그인 계정 ID(pfp_last_uid)', 'localStorage', '첫 화면 로딩, 계정이 바뀌면 이전 계정의 화면 결과 지우기'],
            ['가입 완료 창 표시(계정 ID·이메일)', 'localStorage (창을 확인하면 삭제, 최대 7일)', '가입 직후 새로고침해도 가입 완료 창을 다시 띄우기'],
            ['선택한 시장·화면 테마·안내 투어 진행 단계·패널 폭', 'localStorage', '화면 설정 기억'],
            ['만든 브리핑·리포트·분석 결과와 진행 중인 작업 번호', 'sessionStorage (탭을 닫거나 로그아웃하면 삭제)', '새로고침해도 결과가 이어지게'],
          ]}
        />
        <p>
          <strong>거부 방법</strong>: 브라우저 설정에서 이 사이트의 데이터를 지우거나 저장을 막을 수 있습니다
          (예: Chrome 설정 → 개인정보 보호 및 보안 → 서드 파티 쿠키 및 사이트 데이터). 막으면 로그인 유지와 화면 설정 기억이 되지 않습니다.
        </p>
        <p>광고 목적의 행태정보는 수집하지 않으며, 맞춤형 광고를 하지 않습니다.</p>
      </>
    ),
  },
  {
    id: 'external',
    title: '외부 리소스와 위젯',
    body: (
      <>
        <p>
          일부 화면은 아래 외부 서버에서 글꼴·차트·로그인 도구·프로필 사진을 직접 불러옵니다. 이때 이용자의 브라우저가 그 서버에 접속하므로
          접속 IP 주소와 브라우저 정보가 해당 업체에 전달되며, 그 처리는 각 업체의 개인정보 처리방침을 따릅니다.
          운영자는 이 정보를 받지 않습니다.
        </p>
        <PolicyTable
          head={['업체 (국가)', '불러오는 것', '언제']}
          rows={[
            ['Google LLC (미국) — Google Fonts', '글꼴(JetBrains Mono). Google 은 이 서비스가 쿠키를 쓰지 않는다고 밝히고 있습니다', '앱 화면을 열 때'],
            ['Volentio JSD Limited (영국) — jsDelivr', '소개 페이지 글꼴(Pretendard)', '소개 페이지를 열 때'],
            ['TradingView, Inc. (미국)', '미국 종목 차트 위젯. TradingView 는 위젯 이용 시 분석 정보를 수집할 수 있다고 밝히고 있습니다', '종목 상세에서 미국 종목 차트를 볼 때'],
            ['Google LLC (미국) · 네이버 주식회사 (한국) — 가입한 소셜 로그인 사업자', '계정 메뉴 아바타의 프로필 사진 (그 사업자의 이미지 서버에서 직접 불러옴)', '소셜 로그인으로 가입한 이용자가 앱 화면을 열 때'],
          ]}
        />
      </>
    ),
  },
  {
    id: 'security',
    title: '개인정보의 안전성 확보조치',
    body: (
      <ul>
        <li><strong>관리적 조치</strong>: 개인정보는 운영자 1인만 다룹니다. 관리 화면은 관리자 권한이 있는 계정만 열 수 있습니다.</li>
        <li>
          <strong>기술적 조치</strong>: 모든 통신을 HTTPS 로 암호화합니다. 비밀번호는 운영자 데이터베이스에 저장하지 않고 Google Firebase 가
          일방향 암호화해 보관합니다. 서버는 모든 요청에서 로그인 토큰의 서명을 확인하고, 각 이용자는 자기 데이터만 조회할 수 있습니다.
          데이터베이스 연결은 암호화되며, 접속 정보는 클라우드 비밀 관리 서비스에 따로 보관합니다. 서버 기록에는 이메일을 그대로 남기지 않고
          회원 ID 나 일부를 가린 형태(예: k***@e***.com)로만 남깁니다.
        </li>
        <li><strong>물리적 조치</strong>: 서버와 데이터베이스는 Google·Amazon Web Services 의 데이터센터에 있으며, 출입 통제 등 물리적 보안은 각 업체가 맡습니다.</li>
      </ul>
    ),
  },
  {
    id: 'officer',
    title: '개인정보 보호책임자',
    body: (
      <>
        <p>개인정보 처리에 관한 문의, 불만, 피해 구제 요청은 아래 보호책임자에게 연락해 주세요. 지체 없이 답변하고 처리합니다.</p>
        <PolicyTable
          narrow
          head={['구분', '내용']}
          rows={[
            ['성명', `${OPERATOR.name} (운영자)`],
            ['이메일', mail],
            ['전화', <a href={`tel:${OPERATOR.phone.replace(/-/g, '')}`}>{OPERATOR.phone}</a>],
          ]}
        />
      </>
    ),
  },
  {
    id: 'remedy',
    title: '권익침해 구제 방법',
    body: (
      <>
        <p>개인정보 침해로 인한 구제를 받으려면 아래 기관에 분쟁 조정이나 상담을 신청할 수 있습니다.</p>
        <PolicyTable
          head={['기관', '연락처', '누리집']}
          rows={[
            ['개인정보분쟁조정위원회', '1833-6972', <a href="https://www.kopico.go.kr" target="_blank" rel="noopener noreferrer">www.kopico.go.kr</a>],
            ['개인정보침해신고센터 (한국인터넷진흥원)', '(국번 없이) 118', <a href="https://privacy.kisa.or.kr" target="_blank" rel="noopener noreferrer">privacy.kisa.or.kr</a>],
            ['경찰청 사이버범죄 신고시스템', '(국번 없이) 182', <a href="https://ecrm.police.go.kr" target="_blank" rel="noopener noreferrer">ecrm.police.go.kr</a>],
          ]}
        />
      </>
    ),
  },
  {
    id: 'changes',
    title: '처리방침의 변경',
    body: (
      <>
        <p>
          이 처리방침은 <strong>{PRIVACY_EFFECTIVE}</strong>부터 시행합니다. 내용을 바꾸면 시행 7일 전(이용자에게 불리하거나 중요한 변경은
          30일 전)부터 이 페이지와 서비스 화면에 알리고, 바뀌기 전과 후를 비교해 보여 드립니다. 다만 기능을 없애거나 처리하는
          항목을 줄이는 등 개인정보 처리가 줄어들기만 하는 변경은 알리는 날부터 바로 시행합니다.
        </p>
        <PolicyTable
          narrow
          head={['시행일', '내용']}
          rows={[
            ['2026년 12월 2일', '처리방침 제정'],
            ['2026년 12월 7일', '생성형 AI 활용 항목에 장중 브리핑 추가'],
            ['2026년 12월 8일', 'AI 애널리스트 피드백 기능 종료 — 처리 목적·항목·보유 기간·AI 전송 항목에서 삭제, 저장돼 있던 피드백 결과 파기 · 처리가 줄어들기만 하는 변경은 바로 시행한다는 단서 추가 · 전날·장중 브리핑이 AI 사업자에 보내는 정보 축소 (포트폴리오 수치·손익을 보내지 않음)'],
            ['2026년 12월 9일', '외부 데이터 제공자 이름 정정(국내 시세·재무는 금융위원회 공공데이터포털·금융감독원 Open DART) · 브리핑이 AI 사업자에 보내는 항목에 종목의 공개 시장 등락률(장중은 방향) 명시 · 미국 뉴스 제목 AI 번역 안내 추가 (이용자 정보는 보내지 않음)'],
          ]}
        />
      </>
    ),
  },
]

export default function Privacy() {
  return (
    <PolicyDoc
      title="개인정보 처리방침"
      meta={`시행일 ${PRIVACY_EFFECTIVE}`}
      intro={
        <p>
          줍줍(ZOOPZOOP, 이하 ‘서비스’)을 운영하는 {OPERATOR.name}(이하 ‘운영자’)은 「개인정보 보호법」에 따라 이용자의 개인정보를 보호하고
          관련 고충을 빠르게 처리하기 위해 이 처리방침을 둡니다. 서비스 이용 조건은 <Link to={TERMS_PATH}>이용약관</Link>에 있습니다.
        </p>
      }
      sections={sections}
      foot={<>문의: {mail}</>}
    />
  )
}
