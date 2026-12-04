/**
 * 포트폴리오 두 그래프의 순수 규칙 — `lib/portfolioCharts.ts` (포트폴리오 v2, 2026-12-03).
 *
 *   종목 수익률   기간 칩 자르기(시장 현지 날짜 · 달력 · 말일) · 거래일 묶기 · 점선 '근처' 판정 ·
 *                 툴팁 거래 줄(이름 규칙 · 통화는 티커 · 매도만 실현 손익, 모르면 '—')
 *   기간별 수익   응답 → 막대 행(벤치마크는 응답의 순서·이름 · null 은 null) · 쪽 넘김 · 세로축 범위
 *
 * 입력은 계약서(portfolio_v2_contract.md)의 응답 예시 모양이다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let C
before(async () => {
  resolveExtensionlessTs()
  C = await import('../../src/lib/portfolioCharts.ts')
})

// 계약서 예시 그대로
const TRADES = [
  { date: '2026-11-03', ticker: 'AAPL', name: 'Apple', side: 'BUY', qty: 3, price: 231.4,
    amount: 694.2, realized_pnl: null, realized_pct: null },
  { date: '2026-11-10', ticker: 'MSFT', name: 'Microsoft', side: 'SELL', qty: 2, price: 480.0,
    amount: 960.0, realized_pnl: 160.0, realized_pct: 20.0 },
]
const PERIODS = {
  interval: '1m',
  benchmarks: [{ symbol: '^GSPC', label: 'S&P 500' }, { symbol: '^IXIC', label: 'NASDAQ' }],
  periods: [
    { start: '2026-10-01', end: '2026-10-31', label: '2026.10', partial: false,
      portfolio_pct: 3.21, benchmarks: { '^GSPC': 2.10, '^IXIC': 2.85 } },
    { start: '2026-11-01', end: '2026-11-30', label: '2026.11', partial: false,
      portfolio_pct: null, benchmarks: { '^GSPC': -1.5, '^IXIC': null } },
    { start: '2026-12-01', end: '2026-12-02', label: '2026.12', partial: true,
      portfolio_pct: -0.4, benchmarks: { '^GSPC': 0.2 } },
  ],
  is_empty: false,
}

describe('부호·퍼센트·색', () => {
  test('모름은 na, 0 은 flat — 0% 를 모름으로도, 모름을 0% 로도 그리지 않는다', () => {
    assert.equal(C.toneOf(null), 'na')
    assert.equal(C.toneOf(Number.NaN), 'na')
    assert.equal(C.toneOf(0), 'flat')
    assert.equal(C.toneOf(0.01), 'up')
    assert.equal(C.toneOf(-0.01), 'down')
    assert.equal(C.pctText(null), '—')
    assert.equal(C.pctText(0), '0.00%')
    assert.equal(C.pctText(12.345), '+12.35%')
    assert.equal(C.pctText(-3), '-3.00%')
  })
  test('상승 초록 · 하락 빨강, 라이트는 한 단계 진하게 (light-theme.css 치환과 같은 값)', () => {
    assert.equal(C.toneColor('up', 'dark'), '#10b981')
    assert.equal(C.toneColor('down', 'dark'), '#ef4444')
    assert.equal(C.toneColor('up', 'light'), '#059669')
    assert.equal(C.toneColor('down', 'light'), '#dc2626')
    assert.equal(C.toneColor('na', 'dark'), C.toneColor('flat', 'dark'))
  })
  test('부호는 통화기호 앞', () => {
    assert.equal(C.signedPrice(160, 'US'), '+$160.00')
    assert.equal(C.signedPrice(-3000, 'KR'), '-₩3,000')
    assert.equal(C.signedPrice(0, 'US'), '$0.00')
    assert.equal(C.signedPrice(null, 'US'), '—')
  })
})

describe('종목 수익률 — 기간 칩', () => {
  test('달력 기준, 말일 넘침은 그 달 말일', () => {
    assert.equal(C.shiftDate('2026-03-31', 1), '2026-02-28')
    assert.equal(C.shiftDate('2024-03-31', 1), '2024-02-29')
    assert.equal(C.shiftDate('2026-01-15', 1), '2025-12-15')
    assert.equal(C.shiftDate('2026-12-03', 12), '2025-12-03')
    assert.equal(C.rangeStart('3M', '2026-12-03'), '2026-09-03')
    assert.equal(C.rangeStart('ALL', '2026-12-03'), null)
  })
  test('자르기는 그 날 포함, 전체는 그대로(새 배열)', () => {
    const pts = ['2026-10-31', '2026-11-03', '2026-12-02'].map(date => ({ date, return_pct: 1 }))
    assert.deepEqual(C.sliceByRange(pts, '1M', '2026-12-03').map(p => p.date), ['2026-11-03', '2026-12-02'])
    const all = C.sliceByRange(pts, 'ALL', '2026-12-03')
    assert.deepEqual(all, pts)
    assert.notEqual(all, pts)
  })
  // 점검 2026-12-04: 예전(lastValuePoint)에는 끝이 null(전량 매도)이면 그 앞 점으로 거슬러 올라가, 머리가
  // 며칠 전 '+3.00%' 를 지금 값처럼 보였다. 이제 머리는 마지막 점 그대로 — 값이 없으면 값이 없다.
  test('머리는 마지막 점 — 전량 매도 뒤(보유 0)는 옛 값이 아니라 보유 없음', () => {
    const sold = [
      { date: '2026-11-27', return_pct: 3, market_value: 1030, cost_basis: 1000, holdings: [[0, 1030, 1000, 3]] },
      { date: '2026-11-28', return_pct: null, market_value: 0, cost_basis: 0, holdings: [] },
    ]
    assert.deepEqual(C.curveHead(sold), { date: '2026-11-28', pct: null, noHoldings: true })
    // holdings 가 없는 옛 응답 모양 — 금액 0 으로 판정
    assert.deepEqual(C.curveHead([{ date: 'b', return_pct: null, market_value: 0, cost_basis: 0 }]),
      { date: 'b', pct: null, noHoldings: true })
  })
  test('머리 — 보유는 있는데 계산 불가(시세 없음)면 — (0 으로 채우지 않는다)', () => {
    const unpriced = [{ date: 'a', return_pct: 2 },
      { date: 'b', return_pct: null, market_value: 500, cost_basis: 500, holdings: [[0, 500, 500, null]] }]
    assert.deepEqual(C.curveHead(unpriced), { date: 'b', pct: null, noHoldings: false })
  })
  test('머리 — 값이 있으면 그 값, 점이 없으면 null', () => {
    assert.deepEqual(C.curveHead([{ date: 'a', return_pct: null, market_value: 0, cost_basis: 0 }, { date: 'b', return_pct: 1.5 }]),
      { date: 'b', pct: 1.5, noHoldings: false })
    assert.equal(C.curveHead([]), null)
    assert.equal(C.hasCurveValue([{ date: 'x', return_pct: null }]), false)
    assert.equal(C.hasCurveValue([{ date: 'a', return_pct: 3 }, { date: 'b', return_pct: null }]), true)
  })
  test('툴팁 자리 — 그림 영역(가로축 글자 위) 안에만', () => {
    // 그림 영역 500×260 (차트 300 − 가로축 40). 아래쪽에서 올리면 가로축 위에 붙는다.
    assert.deepEqual(C.placeTooltip(100, 250, 200, 120, 500, 260), { left: 114, top: 140 })
    // 오른쪽이 모자라면 커서 왼쪽으로
    assert.deepEqual(C.placeTooltip(450, 20, 200, 100, 500, 260), { left: 236, top: 34 })
    // 툴팁이 그림 영역보다 크면 위 · 왼쪽 끝
    assert.deepEqual(C.placeTooltip(100, 100, 200, 300, 500, 260), { left: 114, top: 0 })
    assert.deepEqual(C.placeTooltip(5, 5, 600, 50, 500, 260), { left: 0, top: 19 })
    for (const [x, y] of [[0, 0], [250, 259], [499, 130], [10, 200]]) {
      const r = C.placeTooltip(x, y, 220, 150, 500, 260)
      assert.ok(r.top >= 0 && r.top + 150 <= 260, `y=${y} top=${r.top}`)
      assert.ok(r.left >= 0 && r.left + 220 <= 500, `x=${x} left=${r.left}`)
    }
  })
})

describe('종목 수익률 — 거래한 날', () => {
  test('날짜로 묶고 표식 종류를 가른다', () => {
    const m = C.tradesByDate([...TRADES, { ...TRADES[0], ticker: 'NVDA', side: 'SELL' }])
    assert.deepEqual([...m.keys()], ['2026-11-03', '2026-11-10'])
    assert.equal(C.tradeDayKind(m.get('2026-11-03')), 'both')
    assert.equal(C.tradeDayKind(m.get('2026-11-10')), 'sell')
    assert.equal(C.tradeDayKind([TRADES[0]]), 'buy')
  })
  test('점선 근처 — 허용 픽셀 안의 가장 가까운 날, 밖이면 없음, 좌표 모르는 날은 건너뜀', () => {
    const days = [{ date: 'd1', x: 100 }, { date: 'd2', x: 110 }, { date: 'd3', x: null }]
    assert.equal(C.nearestTradeDay(104, days, 6), 'd1')
    assert.equal(C.nearestTradeDay(108, days, 6), 'd2')
    assert.equal(C.nearestTradeDay(105, days, 6), 'd1')   // 같은 거리면 앞(이른) 날
    assert.equal(C.nearestTradeDay(130, days, 6), null)
    assert.equal(C.nearestTradeDay(130, days, 20), 'd2')
  })
  test('점 색과 범례 — tradeDayKind 가 낼 수 있는 종류마다 색과 범례 항목이 하나씩 (US3-4: 주황 설명이 없었다)', () => {
    const kinds = ['buy', 'sell', 'both']
    assert.deepEqual(Object.keys(C.TRADE_DAY_COLOR).sort(), [...kinds].sort())
    assert.deepEqual(C.TRADE_DAY_LEGEND.map(it => it.kind), kinds)
    assert.deepEqual(C.TRADE_DAY_LEGEND.map(it => it.label), ['매수', '매도', '매수·매도'])
    // 색은 사이트 규칙 — 매수 초록 · 매도 빨강 · 둘 다 주황
    assert.deepEqual(C.TRADE_DAY_COLOR, { buy: '#10b981', sell: '#ef4444', both: '#f59e0b' })
  })
  test('흡착 허용치 — 마우스는 봉 간격의 절반, 톡은 1.5칸, 최대 6·16px (US3-5)', () => {
    // 1440 전체 기간: 봉 4.31px → 마우스 2.155px. 예전 고정 6px 은 한 봉을 넘어 06-18 을 가리켜도 06-22 툴팁.
    assert.equal(C.snapTolerance(4.31, false), 2.155)
    // 휴대폰 전체 기간: 봉 1.8px → 2.7px (예전 16px 은 약 9봉 — 거래 없는 날을 톡으로 볼 수 없었다)
    assert.ok(Math.abs(C.snapTolerance(1.8, true) - 2.7) < 1e-9)
    // 확대해 봉이 넓으면 예전 상한 그대로
    assert.equal(C.snapTolerance(40, false), 6)
    assert.equal(C.snapTolerance(40, true), 16)
    // 봉 간격을 모르면 예전 고정값
    assert.equal(C.snapTolerance(null, false), 6)
    assert.equal(C.snapTolerance(Number.NaN, true), 16)
    assert.equal(C.snapTolerance(0, false), 6)
  })
  test('흡착은 자기 칸 안에서만 — 반 칸 허용치면 이웃 날을 가리킨 커서가 거래일로 끌려가지 않는다', () => {
    const bar = 4.31
    const days = [{ date: '2026-06-22', x: 100 }]
    const tol = C.snapTolerance(bar, false)
    assert.equal(C.nearestTradeDay(100 - bar, days, tol), null)          // 바로 앞 봉(06-18) 자리
    assert.equal(C.nearestTradeDay(100 - bar * 0.4, days, tol), '2026-06-22')
  })
  test('가로축 첫 눈금 — 그래프 첫 날이면 달을 붙인다, 아니면 라이브러리 기본 (US3-6 · KR F6)', () => {
    assert.equal(C.firstDayTickLabel('2026-04-06', '2026-04-06'), '4월 6일')
    assert.equal(C.firstDayTickLabel({ year: 2026, month: 4, day: 7 }, '2026-04-07'), '4월 7일')
    assert.equal(C.firstDayTickLabel('2026-04-13', '2026-04-06'), null)
    assert.equal(C.firstDayTickLabel(1775433600, '2026-04-06'), null)    // 모르는 모양은 기본 글자
    assert.equal(C.firstDayTickLabel('2026-11-04', '2026-11-04'), '11월 4일')
  })
  test('툴팁 줄 — 수량·단가·금액, 매도만 실현 수익률·수익금(색은 부호)', () => {
    const [buy, sell] = C.tradeLines(TRADES, 'US', t => `name:${t}`)
    assert.deepEqual(buy, {
      side: 'BUY', sideLabel: '매수', name: 'AAPL', qtyPrice: '3주 × $231.40', amount: '$694.20', realized: null,
      when: null,
    })
    assert.equal(sell.sideLabel, '매도')
    assert.equal(sell.amount, '$960.00')
    assert.deepEqual(sell.realized, { text: '+20.00% · +$160.00', tone: 'up' })
  })
  test('손실 매도는 빨강, 실현 손익을 모르면 "—" (0 으로 위장하지 않는다)', () => {
    const loss = C.tradeLines([{ ...TRADES[1], realized_pnl: -50, realized_pct: -5 }], 'US', t => t)[0]
    assert.deepEqual(loss.realized, { text: '-5.00% · -$50.00', tone: 'down' })
    const unknown = C.tradeLines([{ ...TRADES[1], realized_pnl: null, realized_pct: null }], 'US', t => t)[0]
    assert.deepEqual(unknown.realized, { text: '실현 손익 —', tone: 'na' })
  })
  test('한국은 이름(서버 이름 → 이름 사전 순), 통화는 티커가 정한다', () => {
    const kr = { date: '2026-11-03', ticker: '005930.KS', name: '삼성전자', side: 'SELL', qty: 10, price: 71900,
                 amount: 719000, realized_pnl: 120000, realized_pct: 20.04 }
    const [l] = C.tradeLines([kr], 'KR', () => '사전')
    assert.equal(l.name, '삼성전자')
    assert.equal(l.qtyPrice, '10주 × ₩71,900')
    assert.equal(l.realized.text, '+20.04% · +₩120,000')
    assert.equal(C.tradeLines([{ ...kr, name: null }], 'KR', () => '사전')[0].name, '사전')
    // 한국 화면에서 미국 종목도 달러
    assert.equal(C.tradeLines([TRADES[0]], 'KR', t => t)[0].qtyPrice, '3주 × $231.40')
  })
  test('툴팁 머리 — 수익률과 평가액·원가 (포트폴리오 시장 통화), 보유 0 인 날은 금액 대신 보유 없음', () => {
    const s = C.curvePointSummary({ date: '2026-11-03', return_pct: 12.34, market_value: 15234.5, cost_basis: 13560 }, 'US')
    assert.deepEqual(s, { date: '2026-11-03', pct: '+12.34%', tone: 'up', value: '$15,234.50', cost: '$13,560.00', held: true })
    // 서버는 보유 0 인 날 수익률 null · 금액 0 을 준다 — '$0.00' 을 적지 않는다
    const e = C.curvePointSummary({ date: 'x', return_pct: null, market_value: 0, cost_basis: 0 }, 'KR')
    assert.deepEqual(e, { date: 'x', pct: '—', tone: 'na', value: null, cost: null, held: false })
  })
  test('곡선에 붙는 날은 point_date (주말·휴장일 거래는 다음 세션), 적은 날이 다르면 그 날을 밝힌다', () => {
    const sat = { ...TRADES[0], date: '2026-11-01', point_date: '2026-11-03' }
    assert.equal(C.tradeDay(sat), '2026-11-03')
    assert.equal(C.tradeDay({ ...TRADES[0], point_date: null }), '2026-11-03')
    const m = C.tradesByDate([sat, TRADES[0]])
    assert.deepEqual([...m.keys()], ['2026-11-03'])
    assert.equal(m.get('2026-11-03').length, 2)
    const [l1, l2] = C.tradeLines([sat, TRADES[0]], 'US', t => t)
    assert.equal(l1.when, '11/01 거래')
    assert.equal(l2.when, null)
  })
  test('보유 등록(등록 마법사로 넣은 보유)은 매수가 아니라 "보유 등록"', () => {
    const [l] = C.tradeLines([{ ...TRADES[0], registration: true }], 'US', t => t)
    assert.equal(l.sideLabel, '보유 등록')
    assert.equal(l.side, 'BUY')
  })
  test('단가·금액을 모르면 — (0 으로 위장하지 않는다)', () => {
    const [l] = C.tradeLines([{ ...TRADES[0], price: null, amount: null }], 'US', t => t)
    assert.equal(l.qtyPrice, '3주 × —')
    assert.equal(l.amount, '—')
  })
})

describe('기간별 수익', () => {
  test('막대 행 — 벤치마크는 응답 순서, 값 없음은 null 그대로', () => {
    const rows = C.periodBarRows(PERIODS)
    assert.deepEqual(rows.map(r => [r.label, r.mine, r.b0, r.b1, r.partial]), [
      ['2026.10', 3.21, 2.1, 2.85, false],
      ['2026.11', null, -1.5, null, false],
      ['2026.12', -0.4, 0.2, null, true],
    ])
    assert.equal(new Set(rows.map(r => r.key)).size, rows.length, 'keys are unique')
    assert.deepEqual(C.periodBarRows(null), [])
  })
  test('벤치마크가 하나뿐이면 b1 은 null (지어내지 않는다)', () => {
    const one = { ...PERIODS, benchmarks: [{ symbol: '^KS11', label: '코스피' }],
                  periods: [{ ...PERIODS.periods[0], benchmarks: { '^KS11': 1 } }] }
    const [r] = C.periodBarRows(one)
    assert.equal(r.b0, 1)
    assert.equal(r.b1, null)
  })
  test('툴팁 세 줄 — 이름은 응답, 값 없음은 —', () => {
    const rows = C.periodBarRows(PERIODS)
    assert.deepEqual(C.periodTooltipLines(rows[1], PERIODS.benchmarks).map(l => [l.name, l.text, l.tone]), [
      ['내 보유 종목', '—', 'na'], ['S&P 500', '-1.50%', 'down'], ['NASDAQ', '—', 'na'],
    ])
    assert.equal(C.periodRangeText(rows[0]), '2026-10-01 ~ 2026-10-31')
    assert.equal(C.periodRangeText(rows[2]), '2026-12-01 ~ 오늘 (진행 중)')
  })
  test('쪽 넘김 — 0 쪽이 최근, 마지막 쪽은 덜 차도 겹치지 않는다', () => {
    assert.deepEqual(C.periodPage(30, 12, 0), { from: 18, to: 30, pages: 3, page: 0 })
    assert.deepEqual(C.periodPage(30, 12, 1), { from: 6, to: 18, pages: 3, page: 1 })
    assert.deepEqual(C.periodPage(30, 12, 2), { from: 0, to: 6, pages: 3, page: 2 })
    assert.deepEqual(C.periodPage(30, 12, 9), { from: 0, to: 6, pages: 3, page: 2 })   // 넘치면 끝 쪽
    assert.deepEqual(C.periodPage(5, 12, 0), { from: 0, to: 5, pages: 1, page: 0 })
    assert.deepEqual(C.periodPage(0, 12, 0), { from: 0, to: 0, pages: 1, page: 0 })
  })
  test('세로축 — 0 을 늘 넣고 여유, 값이 없으면 ±1', () => {
    const rows = C.periodBarRows(PERIODS)
    const [lo, hi] = C.barDomain(rows)
    assert.ok(lo < -1.5 && lo <= 0, `lo ${lo}`)
    assert.ok(hi > 3.21, `hi ${hi}`)
    const up = C.barDomain([{ mine: 2, b0: 1, b1: null }])
    assert.equal(up[0], 0)
    const down = C.barDomain([{ mine: -2, b0: -1, b1: null }])
    assert.equal(down[1], 0)
    assert.deepEqual(C.barDomain([{ mine: null, b0: null, b1: null }]), [-1, 1])
  })
  test('눈금 — 0 을 지나는 고른 간격, 범위 양 끝이 눈금', () => {
    for (const rows of [C.periodBarRows(PERIODS), [{ mine: 12.3, b0: -0.4, b1: 30 }], [{ mine: -0.07, b0: 0.02, b1: null }]]) {
      const { domain, ticks } = C.barScale(rows)
      assert.ok(ticks.includes(0), `0 not a tick: ${ticks}`)
      assert.equal(ticks[0], domain[0])
      assert.equal(ticks[ticks.length - 1], domain[1])
      const gaps = new Set(ticks.slice(1).map((t, i) => +(t - ticks[i]).toFixed(6)))
      assert.equal(gaps.size, 1, `uneven ticks ${ticks}`)
      assert.ok(ticks.length >= 3 && ticks.length <= 9, `${ticks.length} ticks`)
    }
  })
  test('간격 칩 — 1주·1달·3달·6달, 서버 interval 값', () => {
    assert.deepEqual(C.PERIOD_INTERVALS.map(i => [i.key, i.label]),
      [['1w', '1주'], ['1m', '1달'], ['3m', '3달'], ['6m', '6달']])
  })
})

// ── 종목별 툴팁 (2026-12-04) ─────────────────────────────────────────────────
describe('종목별 툴팁', () => {
  const HT = [{ ticker: 'AAPL', name: 'Apple' }, { ticker: 'MSFT', name: 'Microsoft' },
              { ticker: '005930.KS', name: '삼성전자' }, { ticker: 'ZZZZ', name: null }]
  const nameOf = t => `이름:${t}`

  test('곡선 점의 압축 칸을 펼친다 — 평가액 큰 순 · 비중 · 통화는 티커 · 원가 평가는 —', () => {
    const p = { holdings: [[0, 1030, 1000, 3], [1, 1500, 1495, 0.3344], [3, 100, 100, null]] }
    const out = C.pointHoldingLines(p, HT, 'US', nameOf)
    assert.equal(out.total, 3)
    assert.equal(out.more, 0)
    assert.deepEqual(out.lines.map(l => [l.name, l.pct, l.tone, l.value, l.weight, l.atCost]), [
      // 비중 분모 = 그날 평가액 합 2,630 (원가 평가 ZZZZ 포함)
      ['MSFT', '+0.33%', 'up', '$1,500.00', '57.0%', false],
      ['AAPL', '+3.00%', 'up', '$1,030.00', '39.2%', false],
      ['ZZZZ', '—', 'na', '$100.00', '3.8%', true],
    ])
  })
  test('한국 화면은 종목명, 원화는 소수 없이 · 짧은 표기', () => {
    const p = { holdings: [[2, 71900000, 70000000, 2.7143]] }
    const [l] = C.pointHoldingLines(p, HT, 'KR', nameOf).lines
    assert.equal(l.name, '삼성전자')
    assert.equal(l.value, '₩71,900,000')
    assert.equal(l.weight, '100.0%')
    assert.equal(C.pointHoldingLines(p, HT, 'KR', nameOf, { compactMoney: true }).lines[0].value, '₩7,190만')
  })
  test('길면 상위 N 줄 + 나머지 개수 · 모르는 순번과 옛 응답은 버린다', () => {
    const p = { holdings: [[0, 5, 5, 0], [1, 4, 4, 0], [2, 3, 3, 0], [3, 2, 2, 0], [9, 1, 1, 0]] }
    const out = C.pointHoldingLines(p, HT, 'US', nameOf, { limit: 2 })
    assert.deepEqual(out.lines.map(l => l.ticker), ['AAPL', 'MSFT'])
    assert.equal(out.more, 2)
    assert.equal(out.total, 4)
    assert.deepEqual(C.pointHoldingLines({}, HT, 'US', nameOf), { lines: [], more: 0, total: 0 })
    assert.deepEqual(C.pointHoldingLines(p, undefined, 'US', nameOf).lines, [])
  })
  test('기간 막대 행이 종목 몫을 싣고, 줄은 서버 순서 · 기여 %p · 일부 기간', () => {
    const resp = { ...PERIODS, periods: [{ ...PERIODS.periods[0], tickers: [
      { ticker: 'AAPL', name: 'Apple', pct: 6, contribution_pct: 2.95, partial_hold: true },
      { ticker: 'MSFT', name: 'Microsoft', pct: -1.2, contribution_pct: -0.6, partial_hold: false },
      { ticker: 'ZZZZ', name: 'Z', pct: null, contribution_pct: null, partial_hold: false },
    ] }, PERIODS.periods[1]] }
    const rows = C.periodBarRows(resp)
    assert.equal(rows[0].tickers.length, 3)
    assert.deepEqual(rows[1].tickers, [], '옛 응답은 빈 배열')
    const out = C.periodTickerLines(rows[0].tickers, 'US', nameOf, 2)
    assert.deepEqual(out.lines.map(l => [l.name, l.text, l.tone, l.contrib, l.partial]), [
      ['AAPL', '+6.00%', 'up', '+2.95%p', true],
      ['MSFT', '-1.20%', 'down', '-0.60%p', false],
    ])
    assert.equal(out.more, 1)
    const z = C.periodTickerLines(rows[0].tickers, 'KR', nameOf).lines[2]
    assert.deepEqual([z.name, z.text, z.tone, z.contrib], ['Z', '—', 'na', null])
  })
})

describe('currentPeriodLabel — 진행 중 기간 이름 (운영자 지시 2026-12-04)', () => {
  test('간격마다 이번 주·달·분기·반기, 모르는 간격은 진행 중', async () => {
    const C = await import('../../src/lib/portfolioCharts.ts')
    assert.equal(C.currentPeriodLabel('1w'), '이번 주')
    assert.equal(C.currentPeriodLabel('1m'), '이번 달')
    assert.equal(C.currentPeriodLabel('3m'), '이번 분기')
    assert.equal(C.currentPeriodLabel('6m'), '이번 반기')
    assert.equal(C.currentPeriodLabel(undefined), '진행 중')
  })
})
