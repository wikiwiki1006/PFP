// Portfolio Types
export interface PortfolioMetrics {
  /** 보유 평가액 — 지금 들고 있는 종목의 평가액 합 (시세가 없는 종목은 원가). 현금 개념은
   *  2026-12-03 에 없앴다 (운영자 결정 — 예전 `total_equity`·`cash_value`·`stock_value` 자리).
   *  빈 포트폴리오면 0 (아무것도 없는 사용자의 평가액은 실제로 0 이다). */
  holdings_value: number
  /** 보유 종목의 매입원가 합. `total_return_pct` 의 분모. */
  total_cost: number
  /** 보유 종목 수익률 = 지금 평가손익률 (`holdings_value / total_cost - 1`).
   *
   *  null = 취득원가가 0 이라 기준점이 없음. 0% 는 "본전" 이라는 단정이므로 그 자리에 쓰지 않는다.
   *  **매도로 실현한 손익은 들어오지 않는다** — 그건 realized_* 필드가 답할 문제다. */
  total_return_pct: number | null
  /** 매도로 **확정된** 손익 금액. `total_return_pct` 가 답하지 않는 쪽이다.
   *
   *      0     실현한 것이 없다 (매도 이력이 없다) — 참이다
   *      null  계산 불가 — 이유는 `realized_pnl_reason`
   *
   *  둘을 화면에서 같게 보이면 안 된다. 0 은 "안 팔았다", null 은 "팔았는데
   *  얼마인지 모른다" 이고 후자는 사용자가 조치할 수 있는 상태다 (§1.3). */
  realized_pnl: number | null
  /** 위 비율의 분모 — **매도된 주식의** 취득원가. `total_cost` 가 아니다.
   *  둘을 같은 기준으로 읽으면 비율이 다른 것을 말한다. */
  realized_cost: number | null
  /** `realized_pnl / realized_cost`. null = 매도가 없거나(분모 0) 계산 불가. */
  realized_pnl_pct: number | null
  /** 계산 불가 이유 코드. 문구가 아니라 코드다 — 표시 문안은 화면의 결정이다.
   *  `no_trade_log` · `no_cost_basis` · `missing_sale_price` · `missing_buy_price` */
  realized_pnl_reason: string | null
  /** 집계에 들어간 매도 건수. 0 이면 `realized_pnl` 0 이 "안 팔았다" 라는 뜻. */
  realized_sales: number
  /** null = 전일 종가를 못 구해 계산 불가. 0%(보합)와 구분해야 한다. */
  today_change_pct: number | null
  /** null = 베타를 계산하지 못함. 서버는 원래부터 null 을 줄 수 있었는데
   *  (portfolio_calculator:812 `_round_keep_none`) 선언만 `number` 였다. */
  portfolio_beta: number | null
  /** 보유도 거래 이력도 없는 사용자 (§1.3 "빈 값을 실패로 취급하지 마라").
   *
   *  예전에는 이 상태가 400 이었다. 화면은 **조회 실패**와 **빈 포트폴리오**를
   *  반드시 구별해야 하는데, 그 구별을 `isError` 에 걸어 두면 서버가 정상
   *  상태를 오류라고 부르는 동안만 동작한다. 이제 응답 안에 있다.
   *
   *  금액 필드는 이때 0 이다 — 아무것도 없는 사용자의 평가액은 실제로 0 이다.
   *  비율 필드는 분모가 없어 null 이다. */
  is_empty?: boolean
  /** 그 시장의 내재 변동성 지수(미국 VIX · 한국 VKOSPI). 포트폴리오 v2 부터 화면 칸은
   *  `volatility_pct`(보유 종목 변동성)이고 이 값은 AI 피드백 입력이 쓴다.
   *  null = 읽지 못함. 20 같은 기본값으로 메우면 '변동성 정상'이라는 실측 판단이 되어 버린다. */
  vix: number | null
  /** 보유 종목 변동성 — 보유 종목 일별 수익률의 연율 표준편차(%). 이력이 짧으면 null. */
  volatility_pct?: number | null
  /** 보유 종목 기준 시간가중 수익률 — 기간 중 매수·매도로 생긴 점프는 빼고 가격 움직임만.
   *  포트폴리오가 해당 기간보다 짧으면 null (계산 불가와 보합을 구분) */
  perf_1w: number | null
  perf_1m: number | null
  /** 베타·알파의 기준 지수 티커 (예: '^GSPC' · '^KS11'). */
  benchmark?: string
  /** 그 지수의 표시 이름 (예: 'S&P 500' · '코스피'). 라벨에 쓴다 — 무엇 대비
   *  인지 화면에 없으면 벤치마크를 시장별로 갈라도 사용자는 모른다. */
  benchmark_label?: string
  /** 벤치마크 대비 알파. 키 이름에 지수를 박지 않는다 — `alpha_vs_sp500` 은
   *  계산이 ^KS11 로 바뀐 뒤에도 이름이 거짓말을 계속했다. */
  alpha_vs_benchmark: number | null
  portfolio_beta_unavailable?: boolean
  /** 수익률 그래프가 첫 거래보다 늦게 시작하는가 — 그러면 곡선은 `history_start` 에서
   *  시작한다 (서버 `history_window`, 운영자 결정 O-1). 이유는 `history_reason`:
   *  'retention' 첫 거래가 일봉 보관 범위(최근 `history_years` 년)보다 이르다 ·
   *  'no_prices' 보관 범위 안인데 그 앞 일봉이 없다. */
  history_truncated?: boolean
  history_start?: string | null
  history_reason?: 'retention' | 'no_prices' | null
  history_years?: number
  first_trade_date?: string | null
  /** 일변동률의 기준 거래일 (YYYY-MM-DD). 장 외에는 마지막 확정 거래일. */
  as_of?: string | null
  /** 일변동 집계에 **실제로 반영된** 종목 수. 집계는 부분 정보로도 그럴듯한
   *  숫자를 낸다 — 10종목이 전부 +10% 오른 날 1종목만 계산되면 +0.92% 가
   *  나오고, 유한하고 범위도 그럴듯해 어떤 가드에도 걸리지 않는다. */
  change_counted?: number
  /** 보유 종목 수. counted 와 다르면 일부만 반영된 것이다. */
  change_holdings?: number
  /** 자기 시장의 마지막 확정 세션보다 뒤처진 **종목 티커 목록**.
   *
   *  개수가 아니라 목록이다 (portfolio_calculator:561 `list(pc.stale)`).
   *  처음에 `number` 로 선언했다가 실제 응답이 `[]` 인 것을 보고 고쳤다 —
   *  빈 배열이 오면 `0` 처럼 보여서 개수로 착각하기 쉽다. 어느 종목이
   *  뒤처졌는지가 화면에 필요한 정보이기도 하다. */
  change_stale?: string[]
  /** 미국 증시 개장 여부 — true면 today_change_*가 실시간 값이다. */
  market_open?: boolean
  /** 보유 종목이나 그 시장 기준 지수 중 **지금 가격이 움직일 수 있는** 것이 있는가 (서버의 티커별 게이트
   *  `price_can_move` — 미국 04:00–20:00 ET · 한국 08:30–18:00 KST 평일, CLAUDE.md §2.7). false 면 화면이
   *  주기 조회를 5분으로 늦춘다 (`lib/pollInterval.ts`). 없으면(예시 데이터·옛 서버) 모른다 → 60초. */
  prices_can_move?: boolean
}

/** `/api/portfolio/equity-curve` 의 한 점 — 그날의 **보유 종목 평가손익률** (포트폴리오 v2,
 *  운영자 결정 2026-12-03). 현금이 없다. 매수·매도한 날 선이 점프하는 것이 정상이다
 *  (많이 오른 종목을 팔면 내려간다).
 *
 *  선언은 서버 응답을 따른다 — 예전 선언이 서버와 다른 키를 들고 있었는데 `any` 캐스트가
 *  겹쳐 build 가 안 깨졌고, 데모 데이터가 그 틀린 선언을 따라 미리보기 곡선이 통째로 비었다. */
export interface EquityCurvePoint {
  date: string
  /** (그날 보유 평가액 − 그 종목들의 매입원가) ÷ 매입원가 × 100. **% 단위**(12.34 = +12.34%).
   *  null = 계산 불가 · 보유가 0 인 날 (선을 끊는다 — 0 으로 채우지 않는다). */
  return_pct: number | null
  /** 그날 보유 평가액 (포트폴리오 시장 통화). */
  market_value: number | null
  /** 그날 보유 종목의 매입원가. */
  cost_basis: number | null
  /** **마지막 점에만** 실린다 — 그 값이 어느 세션 시점의 것인가 (포트폴리오 시장의 시계).
   *  'pre'·'post' 는 그 칸에 시간외 **체결가**가 실제로 들어갔을 때만이다 — 장 마감 뒤라도
   *  정규장 종가면 'closed' (운영자 결정 O-3, 서버 `last_point_session`). */
  session?: 'pre' | 'regular' | 'post' | 'closed'
  /** 그날 마감 보유 종목 — `[k, 평가액, 원가, 평가손익률 %]` (툴팁, 2026-12-04). k 는 응답
   *  `holding_tickers` 의 순번. 평가손익률 = (그날 종가 × 보유수량 − 그 종목 원가) ÷ 원가 × 100,
   *  시세가 없는 종목은 원가로 평가하고(평가액 = 원가) 평가손익률 null. 보유 0 인 날은 빈 배열.
   *  종목 이름을 점마다 되풀이하지 않으려고 압축했다 — 펼치는 것은 `lib/portfolioCharts.pointHoldingLines`. */
  holdings?: HoldingTuple[]
}

/** 곡선 점의 종목 한 칸 — `[holding_tickers 순번, 평가액, 원가, 평가손익률 %]`. */
export type HoldingTuple = [number, number | null, number | null, number | null]

/** 종목 수익률 그래프의 거래 한 건 — 세로 점선과 그날 툴팁에 쓴다. */
export interface EquityCurveTrade {
  /** 거래를 적은 날 (주말·휴장일일 수 있다). */
  date: string
  /** 곡선에서 이 거래가 붙는 점의 날짜 — 주말·휴장일·장 전에 적은 거래는 다음 세션. 곡선이
   *  없으면 null. 점선·툴팁은 이 날짜로 묶는다 (없으면 `date`). */
  point_date?: string | null
  ticker: string
  /** 화면용 종목명 (서버가 채운다). 없으면 화면이 이름 사전·티커로 떨어진다. */
  name?: string | null
  side: 'BUY' | 'SELL'
  qty: number
  /** 체결 단가 — 통화는 티커가 정한다 (§2.4). 모르면 null. */
  price: number | null
  /** qty × price. 모르면 null. */
  amount: number | null
  /** 보유 등록 — 체결이 아니라 '이미 갖고 있다' 는 신고 (등록 마법사). 화면은 '보유 등록'. */
  registration?: boolean
  /** 거래 내역의 행 번호. */
  id?: number | null
  /** 매도만 — 평균단가 기준 실현 수익금. 매수 · 계산 불가는 null. */
  realized_pnl: number | null
  /** 매도만 — 실현 수익률(%). 매수 · 계산 불가는 null. */
  realized_pct: number | null
}

/** `GET /api/portfolio/equity-curve` 응답. 빈 포트폴리오는 200 + 빈 배열 + `is_empty`. */
export interface EquityCurve {
  points: EquityCurvePoint[]
  trades: EquityCurveTrade[]
  /** 점의 `holdings` 가 가리키는 종목 (순번 = 배열 위치). 옛 서버는 싣지 않는다. */
  holding_tickers?: { ticker: string; name?: string | null }[]
  is_empty: boolean
  as_of?: string | null
  /** 마지막 점의 가격 세션 — 'pre'·'post' 면 시간외 체결가 (운영자 결정 O-3, `last_point_session`).
   *  서버는 점 안이 아니라 여기 한 번 싣는다. */
  session?: EquityCurvePoint['session'] | null
}

/** 기간별 수익 막대의 간격 — 1w 달력 주(월~금) · 1m 달력 월 · 3m 분기 · 6m 반기. */
export type PeriodInterval = '1w' | '1m' | '3m' | '6m'

/** 기간 하나 — 내 보유 종목 수익률(시간가중)과 같은 기간 벤치마크 수익률. 값 없음은 null. */
export interface PeriodReturn {
  start: string
  end: string
  /** 서버가 정한 표시 이름 ('11/03 주' · '2026.10' · '2026 Q4' · '2026 H2'). */
  label: string
  /** 진행 중인 기간 (오늘까지). */
  partial: boolean
  portfolio_pct: number | null
  /** 벤치마크 심볼 → 수익률(%). 심볼·이름은 응답의 `benchmarks` (시장마다 다르다 — §2.1). */
  benchmarks: Record<string, number | null>
  /** 그 기간 종목별 몫 (툴팁, 2026-12-04). 서버가 수익률 큰 순으로 준다. 옛 서버는 싣지 않는다. */
  tickers?: PeriodTicker[]
}

/** 기간 하나의 종목 한 줄 — 서버 `holdings_returns.period_tickers`. */
export interface PeriodTicker {
  ticker: string
  name?: string | null
  /** 그 종목만 떼어 잰 시간가중 수익률(%) — 매매 없이 들고만 있었으면 가격 수익률. 모르면 null. */
  pct: number | null
  /** 막대 값 중 이 종목 몫(%p) — 종목들의 합이 막대 값이다. 모르면 null. */
  contribution_pct?: number | null
  /** 기간 일부만 보유 (기간 중에 샀거나 다 팔았다). */
  partial_hold: boolean
}

/** `GET /api/portfolio/period-returns?interval=…` 응답. */
export interface PeriodReturns {
  interval: PeriodInterval
  benchmarks: { symbol: string; label: string }[]
  periods: PeriodReturn[]
  is_empty: boolean
}

export interface Holding {
  q: number
  /** 화면용 종목명 (서버가 채운다). */
  name?: string
  avg: number
  sector: string
  div?: number
}

export interface HoldingsMap {
  [ticker: string]: Holding
}

export interface HoldingDetail {
  ticker: string
  /** 화면용 종목명. 한국 종목은 코드만으로 회사를 알 수 없어 서버가 채워 준다. */
  name?: string
  qty: number
  avg_cost: number
  current_price: number
  market_value: number
  /** null = 시세가 없어 손익을 계산할 수 없음 (price_source 'cost'). */
  pnl: number | null
  /** null = 취득단가가 없거나 시세가 없어 수익률 계산 불가 (0%와 구분해야 함). */
  pnl_pct: number | null
  sector: string
  /** 보유 평가액 대비 비중 (종목만으로 100% — 현금 칸이 없다).
   *  null = 보유 평가액이 0이라 비중 계산 불가 (0%와 구분해야 함). */
  weight: number | null
  /** 일변동률(%). null = 관측치 부족으로 계산 불가 (0%와 구분해야 함). */
  chg_pct: number | null
  /** 이 값의 기준 거래일 (YYYY-MM-DD). */
  as_of?: string | null
  /** 장중 실시간 가격으로 계산됐는지. */
  is_live?: boolean
  /** 현재가의 출처. 'live' 실시간 · 'close' 확정 종가 · 'last_close' 최근 시세를 못 받아
   *  마지막 DB 종가 · 'cost' 시세가 아예 없어 **원가로 평가** (이때 수익률·손익은 null).
   *  예전에는 가격이 없으면 0 으로 쳐서 −100% 로 보였다 (ISSUES P-7). */
  price_source?: 'live' | 'close' | 'last_close' | 'cost'
  /** 이 종목 거래소의 지금 세션 (market_calendar.market_session). 모르면 null.
   *  시계일 뿐이다 — 값이 시간외 체결인지는 `extended_hours` 가 말한다. */
  session?: 'pre' | 'open' | 'post' | 'closed' | null
  /** 실시간가가 시간외 **체결**인가 (서버 `live_prices._is_extended_trade`, ISSUES O-3).
   *  장 마감 뒤의 실시간가는 대개 그날 정규장 종가라 false 다. */
  extended_hours?: boolean
  /** `as_of` 세션(그 종목 거래소의 날짜)이 배당락일인가 (서버 `services/ex_dividend`).
   *  일변동은 수정 종가(배당 포함)라 그날은 종목 상세의 체결가 등락과 배당만큼 다르다.
   *  null = 모름 — 표시하지 않는다. */
  ex_dividend?: boolean | null
  /** 그 배당락의 주당 배당 (그 종목 통화). 모르면 null. */
  ex_dividend_amount?: number | null
  /** 원가 배분을 받은 스핀오프 (서버 `services/splits` '스핀오프') — 그날 원가 × factor. 없으면 필드가 없다. */
  spinoffs?: { date: string; factor: number }[]
}

/** `GET /api/portfolio/holdings/{ticker}/delete-preview` — 보유를 '기록에서 지우기' 전에
 *  무엇이 바뀌는지 (ISSUES P-16). */
export interface HoldingDeletePreview {
  ticker: string
  /** 같이 사라지는 실현손익. null = 계산 불가. */
  realized_pnl_removed: number | null
  trades_removed: number
  /** 지우면 원장이 깨져 서버가 거부할 경우 그 문장. 아니면 null. */
  blocked_reason?: string | null
}

export interface SectorWeights {
  [sector: string]: number
}

export interface Trade {
  id?: number
  date: string
  ticker: string
  /** ADJUST = ✎ 보유 정정 (q 수량 변화 ±, price 총원가 변화 ±). 입금·출금(DEPOSIT·WITHDRAW)은
   *  현금 개념과 함께 없앴다 (2026-12-03 — 서버가 400 으로 거절한다). */
  type: 'ADD' | 'SOLD' | 'UPDATE' | 'BUY' | 'SELL' | 'ADJUST'
  q: number
  price: number | null
  memo?: string | null
}

export interface TradeForm {
  ticker: string
  type: 'BUY' | 'SELL'
  q: number
  price: number
  memo?: string
  date?: string   // YYYY-MM-DD, 없으면 서버가 오늘로 처리
}

// Market Types
interface TickerSnapshot {
  price: number
  change_1d: number
  change_1d_pct: number
}

export interface MarketSnapshot {
  prices: { [ticker: string]: TickerSnapshot }
  timestamp: string
}

export interface SectorData {
  sector: string
  etf: string
  price: number
  change_1d_pct: number
  change_1w_pct: number
  change_1m_pct: number | null
  change_3m_pct?: number | null
  change_6m_pct?: number
}

/** `/api/market/macro` — **시장마다 키가 다르다** (US: FRED, KR: 한국은행 ECOS — 실업률은 실패 시 FRED 대체).
 *  화면은 `lib/macroRows.ts` 가 시장별 행으로 바꿔 그린다. 한국 화면이 미국 키를 읽어
 *  전부 '—' 였다 (QA 2026-11-30). */
export interface MacroData {
  /** null = 읽지 못함. 하드코딩 상수로 메우지 않는다 (미국은 어느 것이
   *  없었는지가 `missing` 에 있다). */
  // 미국 (FRED)
  fed_rate?: number | null
  cpi?: number | null
  gdp?: number | null
  y2?: number | null
  t10y2y?: number | null
  bamlh0a0hym2?: number | null
  // 한국 (ECOS · 실업률 FRED · 환율 Yahoo)
  base_rate?: number | null
  cpi_yoy?: number | null
  cpi_index?: number | null
  y3?: number | null
  spread_10y3y?: number | null
  usdkrw?: number | null
  // 공통
  unemployment?: number | null
  y10?: number | null
  /** 지표별 기준 시점 — '2026-11-27'(일) · '2026-10'(월) · '2026-Q3'(분기). 모르면 null.
   *  옛 응답(캐시 v1)에는 없다. */
  as_of?: Record<string, string | null>
  /** 읽지 못한 지표의 키 (미국만). 비어 있으면 전부 실측이다. */
  missing?: string[]
  /** 'FRED' · 'fallback'(미국 전부 실패) · 'ECOS' · 'ECOS+FRED'(한국 실업률만 FRED 대체) · 'unavailable'(한국 전부 실패) */
  source?: string
  /** 이 응답의 시장 (routers/market.py). 화면 시장과 다르면 그리지 않는다. */
  market?: 'US' | 'KR'
}

export interface NewsItem {
  ticker: string
  headline: string
  url: string
  datetime: number
}


export interface EarningsEvent {
  ticker: string
  /** 옛 모양 ("Jan 27" — 연도 없음 · 'N/A'). 화면은 `*_iso` 가 있으면 그것을 쓴다. */
  earn_date: string
  div_date: string
  /** '2027-01-27'. 날짜를 아는 행에만 있다 (lib/eventDate.ts 가 시장 표기로 바꾼다). */
  earn_date_iso?: string | null
  div_date_iso?: string | null
  /** null = 모름 또는 배당 없음. 서버가 None 을 준다 (market_data.get_earnings_dividends). */
  div_yield: string | null
  /** true = 배당을 주지 않는 것이 확인됐다(이력 없음·최근 1년여 배당 없음). 화면 '배당 없음'. */
  no_dividend?: boolean
}

// Signals Types

/** 일봉으로 그린 응답의 기준일 표지 (`market_data.data_freshness`, ISSUES R-5).
 *  한국은 장 마감 뒤 몇 시간 동안 막 끝난 세션의 일봉이 없다 — 그동안 화면이 조용히
 *  전 세션에서 끝나지 않도록 서버가 '며칠 종가까지인가' 와 '뒤처졌는가' 를 준다. */
export interface DataFreshness {
  /** 데이터의 마지막 날짜 (YYYY-MM-DD). 없으면 null. */
  as_of?: string | null
  /** 그 종목 시장의 마지막 확정 세션. 판정 대상이 아니거나(암호화폐 등) 모르면 null. */
  expected_as_of?: string | null
  /** as_of 가 마지막 확정 세션보다 앞서면 true. **null 은 '모름'** 이다 (false 가 아니다). */
  behind?: boolean | null
}

interface RegimeChartPoint {
  date: string
  price: number
  regime: string
}

/** 카우프만 ER 기반 3국면. */
type RegimeLabel = 'Bull' | 'Sideways' | 'Bear' | 'Unknown'

export interface MarketRegime extends DataFreshness {
  ticker: string
  current_regime: RegimeLabel
  regime_pct: Partial<Record<RegimeLabel, number>>
  n_regimes: number
  chart_data: RegimeChartPoint[]
  /** 'efficiency_ratio' */
  method?: string
  /** 현재 효율성 비율 (0~1). 1에 가까울수록 한 방향으로 직진. */
  current_er?: number | null
  /** ER 계산 기간(거래일) */
  window?: number
  /** 추세 판정 임계값 */
  threshold?: number
  /** 비율·차트가 실제로 시작하는 날 (YYYY-MM-DD). 데이터가 없으면 null. */
  period_start?: string | null
  /** 실제 구간이 요청한 기간(years)보다 짧은가 — 예: 5년을 골랐는데 데이터가 2년치. 모르면 null. */
  period_short?: boolean | null
}

/** SMA 1차 필터 + MACD/RSI 스코어링 매매신호 스캔 결과 종목. */
export interface SignalScanPick {
  ticker: string
  price: number
  /** 통합 점수 0~100 */
  score: number
  /** 당일 거래량 / 20일 평균 거래량 */
  volume_ratio: number
  /** RSI(14) */
  rsi: number
  /** 당일 MACD 히스토그램 */
  macd_hist: number
  macd_hist_prev: number
  /** 항목별 배점 (수급 /40, 모멘텀 /30, RSI /30).
   *
   *  세 번째는 **RSI 점수**다. 예전 키가 `trend` 여서 화면에 "추세" 로
   *  그려졌는데, 점수 공식에 추세 항목은 아예 없다 — s_vol·s_mom·s_rsi 셋이다.
   *  `trend` 는 서버가 호환을 위해 같은 값으로 당분간 함께 보낸다. */
  components: { volume: number; momentum: number; rsi: number; trend?: number }
  reason: string
  /** 종목명. 한국 시장에서만 채워진다 — 코드만으로는 회사를 알 수 없어서다. */
  name?: string
}

export interface SignalScanResult extends DataFreshness {
  /** 점수 상위 N개 (섹터 무관). */
  long_picks: SignalScanPick[]
  short_picks: SignalScanPick[]
  universe_label?: string | null
  scanned: number
  as_of?: string | null
  /** 완화 사다리 적용 단계. 0 = 원래 기준 그대로 통과. */
  long_filter_level?: number
  long_filter_note?: string
  short_filter_level?: number
  short_filter_note?: string
}

/** 검색된 임의 종목의 매수/매도 참고 점수 — Signal Scan 상위 N개에 없어도 조회 가능. */
export interface SignalScoreResult extends DataFreshness {
  ticker: string
  price: number | null
  insufficient_history: boolean
  long: SignalScanPick | null
  long_filter_pass: boolean
  short: SignalScanPick | null
  short_filter_pass: boolean
  /** 점수의 기준일 (YYYY-MM-DD). */
  as_of?: string | null
  /** scan = 스캔 스냅샷(목록 점수와 같은 값) · on_demand = 유니버스 밖 종목 즉석 계산 ·
   *  scan_unavailable = 스캔을 아직 만들 수 없어 즉석 계산 (스캔 대상인지 모른다) */
  basis?: 'scan' | 'on_demand' | 'scan_unavailable'
  /** basis=scan 일 때 그 점수가 나온 스캔의 날짜 (목록 `/signal-scan` 의 as_of 와 같은 값).
   *  `as_of` 는 이 종목의 마지막 관측일이라 이보다 앞설 수 있다 — 목록과 같은 스캔인지는 이 값으로 본다. */
  scan_as_of?: string | null
}

export interface TechnicalChartPoint {
  date: string
  // OHLC (open/high/low null이면 price를 close로만 사용)
  open: number | null
  high: number | null
  low: number | null
  price: number        // close
  mid: number | null
  upper: number | null
  lower: number | null
  zscore: number | null
  ma5: number | null
  ma30: number | null
  ma60: number | null
  ma120: number | null
  resistance: number | null
}

interface TechnicalChartKeyPoint {
  date: string
  price: number
  type: 'BAND_BREAK_UP' | 'BAND_BREAK_DOWN' | 'RESISTANCE_BREAK'
}

export interface TechnicalChartResult extends DataFreshness {
  ticker: string
  series: TechnicalChartPoint[]
  key_points: TechnicalChartKeyPoint[]
  current_z: number
  current_signal: string | null
  bias: 'LONG' | 'SHORT' | 'NEUTRAL'
}

interface PairsAutoMatch {
  ticker: string
  correlation: number
  sector?: string
  /** 기준 종목과 같은 섹터인가 (ISSUES Q-13). false = '다른 섹터' — 같은 섹터 후보가 모자라 채운 것
   *  (섹터를 모르는 후보 포함). 옛 응답에는 없다. */
  same_sector?: boolean
}

/** 같은 섹터 우선으로 고른 근거. base = 기준 종목 섹터(모르면 null — 섹터 구분 없이 골랐다). */
export interface PairsSectorBasis {
  base: string | null
  /** 조건을 통과한 같은 섹터 후보 수 */
  same_available: number
  /** 다른 섹터(섹터 미상 포함)로 채운 수 */
  other_filled: number
  /** 조건을 통과했는데 섹터를 모르는 후보 수 — 있으면 '같은 섹터 종목이 없다' 고 단정하지 않는다 */
  unknown_available?: number
  /** 고른 것 중 섹터를 모르는 수 */
  unknown_filled?: number
}

interface PairsAutoChartPoint {
  date: string
  a: number
  b: number
  spread: number
}

interface PairsAutoBreach {
  date: string
  spread: number
}

export interface PairsAutoResult extends DataFreshness {
  ticker: string
  base_sector?: string
  matches: PairsAutoMatch[]
  best: { ticker: string; correlation: number } | null
  chart: PairsAutoChartPoint[]
  breaches: PairsAutoBreach[]
  charts: Record<string, PairsAutoChartPoint[]>
  all_breaches: Record<string, PairsAutoBreach[]>
  threshold_pct: number
  sector_basis?: PairsSectorBasis
}

// Optimizer Types
//
// `OptimizationResult` 와 그것만 쓰던 `FrontierPoint` 가 여기 있었다.
// `/api/optimizer/max-sharpe` · `/black-litterman` 응답의 선언인데 그 둘을
// 부르는 화면이 없다 — 최적화 화면은 `AIOptimizationResult`(아래)를 쓰는
// `/ai-optimize-job` 으로만 돈다.
//
// 그 두 엔드포인트도 2026-11 에 백엔드에서 지웠다(호출부 0곳). 쓰이지 않는
// 선언을 두면 아무도 검증하지 않는 선언이 되고, 검증되지 않는 선언은 조용히 낡는다 —
// 실제로 `equal_weight_*` 셋이 서버는 null 을 낼 수 있게 바뀐 뒤에도
// `number` 로 남아 있었고, 쓰는 곳이 없어서 아무도 몰랐다.

// AI Portfolio Optimization Types
interface AIView {
  expected_return: number
  confidence: number
  sentiment: 'Bullish' | 'Neutral' | 'Bearish'
  key_driver?: string
  /** 공용 캐시에서 꺼낸(재사용된) 뷰에만 온다 — 그 뷰를 저장한 UTC ISO 시각. */
  cached_at?: string
}

/** 종목별 AI 뷰의 출처 (backend portfolio_optimizer 의 ai_view_source).
 *  fresh    — 이번 요청에서 AI 가 분석했다
 *  reused   — 같은 주기에 앞선 요청이 분석해 둔 뷰를 꺼냈다
 *  fallback — AI 뷰를 받지 못해 **과거 수익률로 만든 대체 뷰**다 (AI 판단이 아니다) */
type AIViewSource = 'fresh' | 'reused' | 'fallback'

interface PriceStats {
  current_price: number
  // multi-period returns (%)
  ret_1m: number | null
  ret_3m: number | null
  ret_6m: number | null
  ret_1y: number | null
  annual_vol_1y: number
  vs_52w_high_pct: number | null
  vs_52w_low_pct: number | null
  // legacy compat
  annual_return_1y?: number
  ytd_return?: number
}

export interface OptimizationMode {
  weights: { [ticker: string]: number }
  expected_return: number
  volatility: number
  /** null = 변동성이 0 이라 **정의되지 않음**. 0 이 아니다 — 0 은 "위험조정
   *  수익이 없다" 는 판정이고 화면에서 최악으로 칠해진다.
   *  sortino_ratio·max_drawdown 과 같은 규약이다. */
  sharpe_ratio: number | null
  /** '위험대비 수익 최대' 카드만 — 과거 평균 수익률로 잰 기대수익·샤프. 카드의
   *  `expected_return` 은 다른 카드와 같은 BL 사후 기준이다 (2026-12-02). */
  expected_return_hist?: number | null
  sharpe_ratio_hist?: number | null
  /** 최대 샤프 솔버가 실패했을 때 어떻게 구했는지. 'no_excess_return' = 무위험이자율을
   *  넘는 조합이 없어 최소 위험 비중으로 대신했다 (화면이 말한다). */
  solver_note?: 'frontier_scan' | 'no_excess_return' | null
  // 확장 리스크 지표 (역사 데이터 기반)
  sortino_ratio?: number
  max_drawdown?: number
  calmar_ratio?: number
  beta?: number | null
  /** 1일 기준 95% CVaR (최악 5% 일간 수익률의 평균, 소수). 연환산하지 않는다 —
   *  √252 를 곱하면 롱 온리에서 −100% 아래가 나왔다. */
  cvar_95?: number
}

export interface AIOptimizationResult {
  tickers: string[]
  ai_views: { [ticker: string]: AIView }
  /** 없을 수 있다 — 이 필드 전에 세션에 저장된 결과. 그때는 출처를 모른다고 본다. */
  ai_view_source?: Record<string, AIViewSource>
  price_stats: { [ticker: string]: PriceStats }
  optimizations: {
    black_litterman: OptimizationMode | null
    max_sharpe_hist: OptimizationMode | null
    hrp: OptimizationMode | null
    target_return: OptimizationMode | null
  }
  effective_target_return: number
  posterior_returns: { [ticker: string]: number }
  frontier: Array<{ return: number; volatility: number }>
  correlation: {
    tickers: string[]
    matrix: number[][]
  }
  data_period?: string
}

// Macro AI Types
export interface MacroModes {
  modes: {
    fast: number[]
    standard: number[]
    full: number[]
  }
  models: string[]
}

export interface MacroAgent {
  id: string | number
  name: string
  text: string
  elapsed: number
  ok?: boolean
}

export interface VerdictCard {
  // 백엔드 실제 필드
  title?: string
  icon?: string
  color?: string       // "danger" | "warning" | "success" | "info"
  headline?: string
  summary?: string
  details?: string
  // 구버전 호환
  category?: string
  rating?: string
  rationale?: string
}

export interface MacroAnalysisResult {
  event: string
  agents: MacroAgent[]
  /** 최종 판정 카드 — AI PICK 리포트에만 있다 (직접 시나리오는 2026-12-08 부터 산업·요인 설명만). */
  verdict_cards?: VerdictCard[] | null
  /** 종목별 이벤트 영향 — AI PICK 리포트에만 있다. */
  ticker_impacts?: Array<{
    impact: string
    ticker?: string
    reason?: string
    horizon?: string
    [key: string]: unknown
  }> | null
  /** 직접 시나리오 지금 형식의 표지 ('direct'). 서버 routers/macro.DIRECT_KIND. */
  scenario_kind?: string
  /** 옛 형식 직접 시나리오 기록 — 서버가 종목 판정·비중 항목을 걷어 냈다. */
  legacy_trimmed?: boolean
  /** 뉴스 검색이 (재시도 뒤에도) 실패해 뉴스 근거 없이 만들었다 — 옛 저장본에는 없다. */
  news_unavailable?: boolean
  /** 그때 사용자에게 보일 한 줄 (서버 문장 — perplexity.NO_EVIDENCE_NOTICE). */
  news_notice?: string | null
}

export interface AnalystFeedback {
  feedback: string
  metrics_snapshot: Partial<PortfolioMetrics>
  /** 저장본이면 true — 한 장에 한 번 만들고 다음 장 전까지 재사용한다 (routers/macro.py). */
  from_cache?: boolean
  /** 만든 시각 (ISO) · 기준 장 날짜 (YYYY-MM-DD) */
  generated_at?: string
  session?: string
}

// Reports Types
// 전날 브리핑 결과는 잡 결과(getReportJob 의 result: {report, file_path, logs})로 온다.

export interface ReportFile {
  name: string
  type: 'daily' | 'equity' | 'industry'
  size_kb: number
  mtime: number
  model_tier?: string
  /** 서버가 붙이는 사람이 읽는 제목. 없으면(옛 행·옛 서버) 파일명에서 만든다
   *  (lib/reportHistory.ts `historyRowTitle`, ISSUES Q-26). */
  title?: string | null
  /** 종목 리포트의 티커 (저장 때 metadata). */
  ticker?: string | null
}

export interface Industry {
  id: string
  name_kr: string
  name_en: string
  tagline: string
  benchmark: string
  coverage: string
  icon: string
}

// Ticker Detail Types
export interface OHLCVPoint {
  date: string
  open: number
  high: number
  low: number
  close: number
  /** null = 거래량을 모른다 (막 끝난 한국 세션을 메타·5분봉으로 만든 봉 — 0 은 '거래 없음' 이라 쓰지 않는다). */
  volume: number | null
  ma20: number | null
  ma50: number | null
  ma200: number | null
  bb_upper: number | null
  bb_mid: number | null
  bb_lower: number | null
  stoch_k: number | null
  stoch_d: number | null
}

interface TickerDetailInfo {
  name: string
  sector: string
  industry: string
  market_cap: string
  pe: number | null
  /** null = 배당 정보 없음. 0 (무배당)과 구분해야 한다. */
  div_yield: number | null
}

interface TickerDetailPerformance {
  '1w': number | null
  '1m': number | null
  '6m': number | null
  ytd: number | null
  '1y': number | null
  '5y': number | null
  s52w_high: number | null
  s52w_low: number | null
  /** 52주 고저를 무엇으로 쟀나. 'traded_high_low' = 체결가 일봉의 고가·저가(캔들과 같은 값),
   *  'adjusted_close' = 체결가 봉을 못 받아 배당 반영 종가로 잰 값. 옛 응답에는 없다. */
  s52w_basis?: 'traded_high_low' | 'adjusted_close' | null
}

interface TickerDetailRisk {
  /** 없으면 null — 예전에는 서버가 1.0 으로 채웠다 (시장과 같이 움직인다는 거짓 주장). */
  beta: number | null
  volatility: number | null
  avg_volume: number | null
  rsi14: number | null
  current_price: number
  /** null = 전일 종가를 모른다 (공식 종가로 헤더를 채웠는데 그 앞 세션 봉도 비었을 때, 또는
   *  바로 앞 세션 봉이 빠졌는데 그 세션의 공식 종가를 모를 때 — 두 세션 변동을 하루 등락으로 내지 않는다). */
  change_pct: number | null
}

interface TickerDetailVar {
  var95: number | null
  return_dist: { x: number; count: number }[]
}

export interface TickerDetailQuant {
  /** 4팩터 합성 점수 (0~100). 계산 불가 시 null. */
  score: number | null
  score_label: string
  /** 팩터별 원점수 — 합성 점수의 근거. **null 은 "재지 못했다"** 이고
   *  0 과 다르다. ETF 는 펀더멘털이 없어 quality·value 가 통째로 null 이다. */
  factors?: {
    momentum?: number | null; trend?: number | null
    quality?: number | null;  value?: number | null
  }
  /** 점수를 **실제로** 만든 가중치. 못 구한 팩터를 빼고 재정규화한 결과라,
   *  키 개수가 곧 "몇 개로 잰 점수인가" 다. 실측: AAPL 4개 · SPY 2개. */
  weights_used?: Record<string, number>
  /** 모멘텀이 실제로 본 창 (예: ['21d','63d','126d']). 이력이 짧으면 줄어든다. */
  momentum_windows?: string[]
  /** 한국어 국면 라벨 */
  regime: string
  /** 'Bull' | 'Sideways' | 'Bear'. null = 국면 계산 실패 (f13dec1 이후) —
   *  regime 은 그때 '계산 불가' 문자열이 된다. */
  regime_code?: string | null
  /** 효율성 비율 (0~1) */
  regime_er?: number | null
  optimizer: {
    risk_contribution: number | null
    current_weight: number | null
    correlation: number | null
    correlation_label: string | null
    /** 이 종목의 1년 일간 베타 (기준 지수 대비) — 포트폴리오 가중값이 아니다 (lib/tickerDetailLabels `betaLabels`) */
    beta_exposure: number | null
    /** 베타의 비교 지수 ('^GSPC' · '^KS11') */
    beta_benchmark?: string | null
    in_portfolio?: boolean
    note?: string | null
    /** note 의 종류 — 'info' 는 안내(비로그인·보유 없음·이력 없음), 'error' 는
     *  진짜 실패. 화면은 이 값으로 색을 고르고 문장을 대조하지 않는다. */
    note_level?: 'info' | 'error' | null
  }
  panic_score: number | null
  panic_status: string
  /** 패닉 점수 구성 요소 */
  panic_components?: {
    rsi?: number; drawdown?: number; vs_52w_high?: number
    volume?: number; volatility?: number
  }
}

export interface TickerDetail {
  ticker: string
  period: string
  ohlcv: OHLCVPoint[]
  info: TickerDetailInfo
  performance: TickerDetailPerformance
  risk: TickerDetailRisk
  var: TickerDetailVar
  quant: TickerDetailQuant
  /** 캐시된 본문에 최근 일봉을 덧씌운 결과 (routers/ticker.py `_overlay_recent_bars`).
   *  ok=false 면 최신 시세를 받지 못해 last_date 까지만 있다.
   *  live=true 면 마지막 봉이 정규장 진행 중인 부분 봉이다. */
  bars_refresh?: {
    ok: boolean
    last_date: string | null
    live: boolean
    /** 확정 세션의 봉이 빠졌다 — 마지막 봉이 그 시장의 마지막 확정 세션(expected_date)보다 앞서거나,
     *  그 뒤 봉은 있는데 그 세션만 비었다(missing_date). ok 도 false (ISSUES R-1).
     *  null 은 '모름'. 옛 응답에는 없다. */
    behind?: boolean | null
    expected_date?: string | null
    /** 확정 세션의 봉이 빠졌으면 그 날짜 — 그 뒤 봉은 있는데 그 세션만 없을 때도 있다 (야후 구멍).
     *  그때도 behind=true · ok=false 다. */
    missing_date?: string | null
    /** 위험 지표(RSI·변동성·VaR)를 며칠 종가까지로 쟀는가 */
    stats_as_of?: string | null
    /** 퀀트·국면·패닉 점수가 며칠 종가 기준인가 */
    quant_as_of?: string | null
    /** 성과표(1W~5Y·52주 고저)가 며칠 종가 기준인가 */
    perf_as_of?: string | null
    /** 헤더 현재가·등락률이 며칠 종가인가. 뒤처졌어도 공식 종가를 알면 expected_date 다. */
    price_as_of?: string | null
  }
  /** ohlcv 가 배당·분할 반영 수정주가인가 (ISSUES D-2). true 면 차트에 '수정주가' 표지.
   *  없으면(옛 응답) 모른다 — 표지를 붙이지 않는다. */
  ohlc_adjusted?: boolean | null
}
