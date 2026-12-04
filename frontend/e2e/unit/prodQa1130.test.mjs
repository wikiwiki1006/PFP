/**
 * 운영 QA 2026-11-30 — 시장지표 탭·마퀴·보유 헤더·실적 날짜·브리핑 복원·종목 상세 문구.
 *
 * 전부 **진짜 소스**를 부른다 (CLAUDE.md §2.4 — 옮겨 적은 사본과 비교하면 내 읽기만 검증된다).
 * `lib/macroRows.ts` 는 `./market` 을 확장자 없이 값으로 import 하므로 resolve 훅을 건 뒤
 * 동적으로 불러온다 (e2e/lib/resolveTs.mjs).
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'
import { dailyChangeHeader } from '../../src/components/portfolio/dailyChangeHeader.ts'
import { formatEventDate } from '../../src/lib/eventDate.ts'
import { briefToRestore, createLoadGuard } from '../../src/lib/briefRestore.ts'
import { varWarning, betaLabels } from '../../src/lib/tickerDetailLabels.ts'
import { toKoIndustry } from '../../src/lib/sectors.ts'

let macro, market
before(async () => {
  resolveExtensionlessTs()
  macro = await import('../../src/lib/macroRows.ts')
  market = await import('../../src/lib/market.ts')
})

// ── 1·2. 시장지표 탭 ──────────────────────────────────────────────────────────

const KR = {
  base_rate: 3, cpi_yoy: 2.82, cpi_index: 120.73, y3: 3.685, y10: 3.832,
  spread_10y3y: 0.147, unemployment: 2.6, usdkrw: 1327.58, source: 'ECOS+FRED',
  as_of: { base_rate: '2026-11', cpi_yoy: '2026-10', y3: '2026-11-27', y10: '2026-11-27',
           spread_10y3y: '2026-11-27', unemployment: '2026-10', usdkrw: '2026-11-28' },
}
const US = {
  fed_rate: 3.88, unemployment: 4.1, cpi: 4.08, gdp: 4.3, y10: 4.85, y2: 4.61,
  t10y2y: 0.24, bamlh0a0hym2: 377, source: 'FRED', missing: [],
  as_of: { fed_rate: '2026-10', unemployment: '2026-10', cpi: '2026-10', gdp: '2026-Q3',
           t10y2y: '2026-11-26', bamlh0a0hym2: '2026-11-27' },
}

describe('시장지표 탭은 시장의 키를 읽는다', () => {
  test('한국 응답이면 한국 행 — 이게 틀렸던 자리 (전부 —)', () => {
    const rows = macro.macroRows(KR, 'KR')
    const by = Object.fromEntries(rows.map(r => [r.label, r.value]))
    assert.deepEqual(rows.map(r => r.label),
      ['기준금리', 'CPI (전년비)', '국고채 3Y', '국고채 10Y', '10Y-3Y 스프레드', '실업률', '원/달러'])
    assert.equal(by['기준금리'], '3.00%')
    assert.equal(by['CPI (전년비)'], '2.82%')
    assert.equal(by['국고채 3Y'], '3.685%')
    assert.equal(by['10Y-3Y 스프레드'], '+0.147%p')
    assert.equal(by['원/달러'], market.formatPrice(1327.58, 'KR'))
    assert.ok(rows.every(r => !r.missing), '한국 응답인데 빠진 지표가 있다고 한다')
    assert.equal(macro.macroMissingNote(KR, 'KR'), null)
  })

  test('미국 응답은 미국 행', () => {
    const by = Object.fromEntries(macro.macroRows(US, 'US').map(r => [r.label, r.value]))
    assert.equal(by['기준금리'], '3.88%')
    assert.equal(by['10Y-2Y 스프레드'], '+0.24%p')
    assert.equal(by['HY 스프레드'], '377 bps')
  })

  test('모르는 값은 단위 없이 — 예전에는 "—p" · "— bps" 가 찍혔다', () => {
    for (const [data, m] of [[{}, 'US'], [{}, 'KR'], [{ ...US, t10y2y: null, bamlh0a0hym2: null }, 'US']]) {
      for (const r of macro.macroRows(data, m)) {
        if (r.missing) assert.equal(r.value, '—', `${m} ${r.label}: ${r.value}`)
      }
    }
  })

  test('모르는 스프레드를 초록(정상)으로 칠하지 않는다', () => {
    const r = macro.macroRows({ ...KR, spread_10y3y: null }, 'KR').find(x => x.key === 'spread_10y3y')
    assert.equal(r.color, '#64748b')
    const neg = macro.macroRows({ ...KR, spread_10y3y: -0.1 }, 'KR').find(x => x.key === 'spread_10y3y')
    assert.equal(neg.color, '#ef4444')
  })

  test('빠진 지표 안내의 출처가 시장마다 — 한국에 FRED 라고 하지 않는다', () => {
    const note = macro.macroMissingNote({ ...KR, usdkrw: null }, 'KR')
    assert.match(note, /ECOS/)
    assert.match(note, /원\/달러/)
    assert.doesNotMatch(note, /^일부 지표를 FRED /)
    assert.match(macro.macroMissingNote({ ...US, gdp: null }, 'US'), /FRED.*GDP 성장률/)
  })

  test('기준 시점이 행마다 붙는다 (일·월·분기)', () => {
    const us = Object.fromEntries(macro.macroRows(US, 'US').map(r => [r.key, r.asOf]))
    assert.equal(us.fed_rate, '2026.10')
    assert.equal(us.gdp, '2026 3분기')
    assert.equal(us.bamlh0a0hym2, '2026.11.27')
    const kr = Object.fromEntries(macro.macroRows(KR, 'KR').map(r => [r.key, r.asOf]))
    assert.equal(kr.base_rate, '2026.11')
    assert.equal(kr.usdkrw, '2026.11.28')
  })

  test('값이 없으면 기준 시점도 없다 · 모르는 모양은 지어내지 않는다', () => {
    const r = macro.macroRows({ ...KR, y3: null }, 'KR').find(x => x.key === 'y3')
    assert.equal(r.asOf, null)
    assert.equal(macro.formatMacroAsOf('Nov 2026'), null)
    assert.equal(macro.formatMacroAsOf(undefined), null)
    // 옛 응답(as_of 없음)도 그대로 그린다
    assert.ok(macro.macroRows({ ...KR, as_of: undefined }, 'KR').every(x => x.asOf === null))
  })
})

// ── 3. 마퀴 숫자 ──────────────────────────────────────────────────────────────

describe('지수 값은 소수 둘째 자리 고정', () => {
  test('끝자리 0 을 지우지 않는다 — 24,129.5 와 24,129.50 이 섞였다', () => {
    assert.equal(market.formatIndex(24129.5), '24,129.50')
    assert.equal(market.formatIndex(7297.49), '7,297.49')
    assert.equal(market.formatIndex(3000), '3,000.00')
  })
  test('반올림은 화면 규칙 그대로 (toLocaleString)', () => {
    assert.equal(market.formatIndex(1.005),
      (1.005).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }))
  })
  test('없으면 —', () => {
    assert.equal(market.formatIndex(null), '—')
    assert.equal(market.formatIndex(NaN), '—')
  })
})

// ── 6. 보유 표 일변동률 헤더 — 장 마감 뒤 ─────────────────────────────────────

// 2026-11-30 15:33 KST = 06:33 UTC
const KST_1533 = new Date(Date.UTC(2026, 10, 30, 6, 33))
const KST_1610 = new Date(Date.UTC(2026, 10, 30, 7, 10))
const krPost = (ticker, extra = {}) =>
  ({ ticker, as_of: '2026-11-30', is_live: true, session: 'post', extended_hours: false, ...extra })

describe('장 마감 뒤의 실시간가는 LIVE 가 아니다', () => {
  test('15:33 KST — 카드는 장 마감인데 헤더는 LIVE 였다 (이게 틀렸던 자리)', () => {
    const h = dailyChangeHeader([krPost('005930.KS'), krPost('000660.KS')], KST_1533)
    assert.equal(h, '일변동률 (11/30 장 마감 · 종가 확정 전)')
  })
  test('16:00 KST 이후에는 그날 종가', () => {
    assert.equal(dailyChangeHeader([krPost('005930.KS')], KST_1610), '일변동률 (11/30 종가)')
  })
  test('실제 시간외 체결이면 움직이는 가격이다', () => {
    assert.equal(
      dailyChangeHeader([krPost('005930.KS', { extended_hours: true })], KST_1533),
      '일변동률 · LIVE')
  })
  test('정규장 중이면 LIVE', () => {
    assert.equal(
      dailyChangeHeader([krPost('005930.KS', { session: 'open' })], KST_1533),
      '일변동률 · LIVE')
  })
  test('세션을 모르는 옛 응답은 예전 규칙 (is_live)', () => {
    assert.equal(dailyChangeHeader([{ ticker: 'AAPL', is_live: true }]), '일변동률 · LIVE')
  })
  test('미국 장 마감 뒤(post)는 그날 종가 — 확정 지연 표시는 한국만', () => {
    const us = { ticker: 'AAPL', as_of: '2026-11-27', is_live: true, session: 'post', extended_hours: false }
    assert.equal(dailyChangeHeader([us], KST_1533), '일변동률 (11/27 종가)')
  })
})

// ── 11. 실적·배당 날짜 ───────────────────────────────────────────────────────

describe('실적·배당 날짜는 연도까지, 시장 표기로', () => {
  test('한국 화면 — YYYY.MM.DD (영어 월·연도 없음이 틀렸던 자리)', () => {
    assert.equal(formatEventDate('2027-01-27', 'Jan 27', 'KR'), '2027.01.27')
  })
  // 2026-12-04: 미국 표도 사이트 날짜 표기 — 'Feb 4, 2027' 영어 월이 한국 표('2027.01.28')와 달랐다.
  test('미국 화면 — 한국과 같은 YYYY.MM.DD, 시간대에 흔들리지 않는다', () => {
    assert.equal(formatEventDate('2027-01-27', 'Jan 27', 'US'), '2027.01.27')
    assert.equal(formatEventDate('2026-11-01', null, 'US'), '2026.11.01')
  })
  test('ISO 가 없는 옛 응답 — 모름 표식은 —, 나머지는 그대로', () => {
    assert.equal(formatEventDate(undefined, 'N/A', 'KR'), '—')
    assert.equal(formatEventDate(null, '-', 'US'), '—')
    assert.equal(formatEventDate(undefined, 'Jan 27', 'US'), 'Jan 27')
  })
  test('옛 문자열이 ISO 모양이면(예시 데이터) 시장 표기로', () => {
    assert.equal(formatEventDate(undefined, '2026-10-29', 'KR'), '2026.10.29')
  })
})

// ── 10. 브리핑 복원 ───────────────────────────────────────────────────────────

describe('본문이 없으면 이 시장의 최신 브리핑을 불러온다', () => {
  const base = { isAuthed: true, hasContent: false, busy: false, hasNotice: false, attempted: false,
                 history: [{ name: 'daily_brief_20261130_1500.md' }, { name: 'daily_brief_20261129_1500.md' }] }
  test('새로고침 뒤 빈 패널 — 이게 틀렸던 자리', () => {
    assert.equal(briefToRestore(base), 'daily_brief_20261130_1500.md')
  })
  for (const [why, patch] of [
    ['로그인 전', { isAuthed: false }],
    ['이미 본문이 있다 (고른 과거 브리핑을 덮지 않는다)', { hasContent: true }],
    ['생성 중', { busy: true }],
    ['실패·빈 포트폴리오 안내가 떠 있다', { hasNotice: true }],
    ['이미 한 번 시도했다', { attempted: true }],
    ['이력 로딩 중', { history: undefined }],
    ['이력 없음', { history: [] }],
  ]) {
    test(`불러오지 않는다 — ${why}`, () => assert.equal(briefToRestore({ ...base, ...patch }), null))
  }
})

// ── 11·12. 종목 상세 문구 ─────────────────────────────────────────────────────

describe('종목 상세 문구', () => {
  test('VaR 경고 — 한국 화면은 한국어', () => {
    assert.equal(varWarning(-8.54, 'KR'), '주의: 95% VaR = 하루 -8.54%')
    assert.doesNotMatch(varWarning(-8.54, 'KR'), /Warning|daily/)
    assert.equal(varWarning(-2.1, 'US'), 'Warning: 95% VaR = -2.10% daily')
    assert.equal(varWarning(null, 'KR'), null)
  })
  test('베타 두 줄은 기준을 이름에 밝힌다 — Beta 익스포저(포트폴리오 가중처럼 읽힘)가 아니다', () => {
    const b = betaLabels('코스피')
    assert.notEqual(b.quoted.label, b.own.label)
    assert.doesNotMatch(b.own.label, /익스포저/)
    assert.match(b.own.title, /코스피 대비/)
    assert.match(b.own.title, /포트폴리오 전체.*아니라/)
    assert.match(b.quoted.title, /공시/)
  })
  test('산업명 — 한글이 있으면 한글, 없으면 받은 그대로', () => {
    assert.equal(toKoIndustry('Consumer Electronics'), '가전·전자제품')
    assert.equal(toKoIndustry('Semiconductors'), '반도체')
    assert.equal(toKoIndustry('Some New Industry'), 'Some New Industry')
    assert.equal(toKoIndustry(null), '')
  })
})

// ── 검증 2026-11-30 후속 ───────────────────────────────────────────────────────

describe('다른 시장의 거시지표 응답은 그리지 않는다', () => {
  test('미국 응답을 한국 라벨로 — 이게 틀렸던 자리 (국고채 10Y 4.850%, 거짓 ECOS 실패 안내)', () => {
    assert.equal(macro.macroMatchesMarket(US, 'KR'), false)
    const rows = macro.macroRows(US, 'KR')
    const y10 = rows.find(r => r.key === 'y10')
    assert.equal(y10.value, '—', `미국 10년물이 국고채 칸에: ${y10.value}`)
    assert.equal(rows.find(r => r.key === 'unemployment').value, '—')
    assert.equal(macro.macroMissingNote(US, 'KR'), null, '받지도 않은 한국 지표를 실패라고 한다')
  })
  test('서버가 싣는 market 이 source 보다 먼저다', () => {
    assert.equal(macro.macroMatchesMarket({ ...KR, market: 'KR' }, 'KR'), true)
    assert.equal(macro.macroMatchesMarket({ ...KR, market: 'US' }, 'KR'), false)
    assert.equal(macro.macroMatchesMarket({ source: 'unavailable' }, 'US'), false)
    assert.equal(macro.macroMatchesMarket({ source: 'fallback' }, 'US'), true)
  })
  test('시장을 알 수 없는 응답은 막지 않는다', () => {
    assert.equal(macro.macroMatchesMarket({}, 'KR'), true)
    assert.equal(macro.macroMatchesMarket(undefined, 'US'), true)
  })
})

describe('브리핑 불러오기는 가장 나중 것만 쓴다', () => {
  test('생성을 시작하면 그 전에 나간 복원 응답은 버린다 — 실패 안내를 덮던 자리', () => {
    const g = createLoadGuard()
    const restore = g.begin()
    g.invalidate()                      // '브리핑 생성'
    assert.equal(g.isCurrent(restore), false)
  })
  test('기록에서 다시 고르면 앞의 불러오기는 낡는다', () => {
    const g = createLoadGuard()
    const a = g.begin(), b = g.begin()
    assert.equal(g.isCurrent(a), false)
    assert.equal(g.isCurrent(b), true)
  })
})
