import { useQuery } from '@tanstack/react-query'
import { Zap } from 'lucide-react'
import { getHoldings } from '@/api'
import { useAuth } from '@/lib/AuthContext'
import { useMarket } from '@/lib/useMarket'
import TimingEngineTabs from '@/components/timing/TimingEngine'
import { useShortWideTouch } from '@/components/timing/compactLayout'

export default function TimingEngine() {
  const { isAuthed } = useAuth()

  // 이 화면 자체는 공개 시장 데이터라 로그인 없이 볼 수 있다.
  // 보유 종목은 페어 트레이딩 프리셋에만 쓰이므로, 비로그인이면 조회하지 않는다
  // (요청해봐야 401 이고, 프리셋만 비는 것으로 충분하다).
  // 키에 시장 (§2.1) — 포트폴리오 화면의 같은 조회(useDemoQuery)와 같은 모양이다.
  const market = useMarket()
  // 가로로 눕힌 휴대폰(폭 768 이상·키 500 이하·터치)도 휴대폰처럼 페이지 전체를 스크롤한다.
  // `md:` 의 높이 고정을 그대로 두면 키 390px 화면에서 탭 아래 칸이 230px 남짓이었다 (compactLayout.ts).
  const shortWide = useShortWideTouch()
  const holdQ = useQuery({
    queryKey: ['holdings-raw', market],
    queryFn: getHoldings,
    enabled: isAuthed,
  })

  return (
    // 휴대폰에서는 페이지 전체가 한 번에 스크롤된다 (높이 고정·안쪽 스크롤은 md: 이상만).
    // 예전에는 제목·탭 줄이 고정된 채 그 아래 좁은 칸(아이폰 13 에서 화면의 55%)만 스크롤됐다.
    <div className={shortWide ? 'flex flex-col' : 'md:h-full flex flex-col'}>
      <div className="flex-shrink-0 flex items-center gap-2 p-5 pb-3">
        <Zap className="w-4 h-4 text-[#ef4444]" />
        <div>
          <h1 className="text-base font-bold text-[#e2e8f0]">트레이딩 신호</h1>
          <p className="hidden md:block text-[11px] text-[#4a5568]">종목의 추세·과열·침체 구간과 유사 종목 쌍을 기술적 지표로 계산해 보여 줍니다. 매매 권유가 아닙니다.</p>
          {/* 휴대폰은 한 줄로 — 두 줄 설명이 첫 화면의 세로 공간을 먹는다. '매매 권유 아님' 은 남긴다. */}
          <p className="md:hidden text-[11px] text-[#4a5568]">기술적 지표 참고 정보 · 매매 권유 아님</p>
        </div>
      </div>
      {/* 이 박스(테두리+좌우 여백)가 안의 차트들 최대 폭을 깎아먹는다 — 모바일에서는
          없애 화면을 꽉 채우고, 데스크탑은 여유가 있으니 그대로 둔다. */}
      {/* overflow-hidden 은 md: 이상만 — 휴대폰에서 걸면 안쪽 탭 줄의 sticky 가 이 상자에 붙어 움직이지 않는다. */}
      <div className={shortWide
        ? 'mb-5 mx-5 border border-[#1e2d40] rounded-lg bg-[#0b0f1a]'
        : 'md:flex-1 md:min-h-0 mb-5 md:mx-5 border-0 md:border md:border-[#1e2d40] rounded-none md:rounded-lg md:overflow-hidden bg-[#0b0f1a]'}>
        <TimingEngineTabs holdings={holdQ.data ?? {}} />
      </div>
    </div>
  )
}
