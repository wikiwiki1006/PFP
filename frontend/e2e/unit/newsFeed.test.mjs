/**
 * 뉴스 탭 두 갈래의 화면 규칙 — `lib/newsFeed.ts` (운영자 요청 2026-12-04).
 *
 * 기본 갈래(저장값 → 보유 유무), 종목 칩 거르기(두 종목에 걸린 기사는 양쪽에), 사라진 종목 선택은
 * '전체' 로, 실패·빈 결과의 문장, 시각 표기, 비로그인 예시를 두 갈래로 나누기.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import {
  NEWS_KINDS, defaultNewsKind, isNewsKind, filterStockNews, validTickerFilter,
  stockEmptyMessage, stockFailNote, macroFailNote, newsTimeLabel, splitDemoNews, newsRowKey,
  hasTranslatedTitles, originalTitleTip, translationRetryMs, TRANSLATION_RETRY_MS, TRANSLATION_RETRY_MAX,
} from '../../src/lib/newsFeed.ts'
import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

const item = (ticker, tickers, headline, datetime = 1) => ({ ticker, tickers, headline, url: `https://x/${headline}`, source: '', datetime })

describe('기본 갈래', () => {
  test('칩 순서는 시장, 종목 (칩 글자는 운영자 결정 2026-12-07)', () => {
    assert.deepEqual(NEWS_KINDS.map(k => k.label), ['시장', '종목'])
  })
  test('저장된 선택이 먼저, 없으면 보유가 있을 때 종목', () => {
    assert.equal(defaultNewsKind('macro', true), 'macro')
    assert.equal(defaultNewsKind('stocks', false), 'stocks')
    assert.equal(defaultNewsKind(null, true), 'stocks')
    assert.equal(defaultNewsKind(null, false), 'macro')
    assert.equal(defaultNewsKind('garbage', true), 'stocks')       // 알 수 없는 저장값은 무시
    assert.equal(isNewsKind('stocks'), true)
    assert.equal(isNewsKind(''), false)
  })
})

describe('종목 거르기', () => {
  const items = [
    item('005930.KS', ['005930.KS', '000660.KS'], 'HBM 경쟁'),
    item('005930.KS', ['005930.KS'], '삼성 단독'),
    item('000660.KS', ['000660.KS'], '하이닉스 단독'),
    item('AAPL', undefined, '옛 모양 — tickers 없음'),
  ]
  test('전체(null)는 그대로', () => {
    assert.equal(filterStockNews(items, null).length, 4)
  })
  test('두 종목에 걸린 기사는 양쪽 모두에 나온다', () => {
    assert.deepEqual(filterStockNews(items, '000660.KS').map(i => i.headline), ['HBM 경쟁', '하이닉스 단독'])
    assert.deepEqual(filterStockNews(items, '005930.KS').map(i => i.headline), ['HBM 경쟁', '삼성 단독'])
  })
  test('tickers 가 없으면 ticker 로 거른다', () => {
    assert.deepEqual(filterStockNews(items, 'AAPL').map(i => i.headline), ['옛 모양 — tickers 없음'])
  })
  test('목록에서 사라진 종목 선택은 전체로', () => {
    const ts = [{ ticker: 'AAPL', status: 'ok', count: 2 }]
    assert.equal(validTickerFilter('AAPL', ts), 'AAPL')
    assert.equal(validTickerFilter('MSFT', ts), null)
    assert.equal(validTickerFilter(null, ts), null)
  })
})

describe('빈 결과 · 실패 문장', () => {
  test('실패와 빈 결과를 구별한다', () => {
    assert.match(stockEmptyMessage({ ticker: 'A', status: 'failed', count: 0 }), /불러오지 못했어요/)
    assert.equal(stockEmptyMessage({ ticker: 'A', status: 'empty', count: 0 }), '이 종목의 최근 뉴스가 없어요.')
  })
  test('일부 실패·빠진 종목 안내', () => {
    assert.equal(stockFailNote([], []), null)
    assert.equal(stockFailNote(['005930.KS'], [], t => (t === '005930.KS' ? '삼성전자' : t)),
      '삼성전자 뉴스를 불러오지 못했어요.')
    assert.equal(stockFailNote(['A', 'B', 'C', 'D', 'E'], []), 'A, B, C 외 2종목 뉴스를 불러오지 못했어요.')
    assert.equal(stockFailNote([], ['X', 'Y']), '종목이 많아 2종목은 빠졌어요.')
    assert.equal(macroFailNote({ failed_sources: [] }), null)
    assert.equal(macroFailNote(undefined), null)
    assert.match(macroFailNote({ failed_sources: ['rate'] }), /일부 출처/)
  })
})

describe('시각 표기', () => {
  const now = 1_796_000_000
  test('상대 시각', () => {
    assert.equal(newsTimeLabel(now - 10, now), '방금')
    assert.equal(newsTimeLabel(now - 5 * 60, now), '5분 전')
    assert.equal(newsTimeLabel(now - 3 * 3600 - 59, now), '3시간 전')
  })
  test('하루가 지나면 월.일 (시간대 지정)', () => {
    // 1_795_900_000 = 2026-11-28 20:26:40 UTC = 2026-11-29 05:26:40 KST
    assert.equal(newsTimeLabel(1_795_900_000, now, 'Asia/Seoul'), '11.29')
    assert.equal(newsTimeLabel(1_795_900_000, now, 'UTC'), '11.28')
  })
  test('모르는 시각은 빈 글자', () => {
    assert.equal(newsTimeLabel(0, now), '')
  })
})

describe('비로그인 예시', () => {
  test('MACRO 는 시장 갈래, 나머지는 종목 갈래', () => {
    const demo = [
      { ticker: 'NVDA', headline: 'n1', url: '#', datetime: 3 },
      { ticker: 'MACRO', headline: 'm1', url: '#', datetime: 2 },
      { ticker: 'NVDA', headline: 'n2', url: '#', datetime: 1 },
    ]
    const { macro, stocks } = splitDemoNews(demo)
    assert.deepEqual(macro.items.map(i => i.headline), ['m1'])
    assert.deepEqual(stocks.items.map(i => i.headline), ['n1', 'n2'])
    assert.deepEqual(stocks.tickers, [{ ticker: 'NVDA', status: 'ok', count: 2 }])
    assert.deepEqual(stocks.items[0].tickers, ['NVDA'])
  })
})

describe('뉴스 줄 key (점검 2026-12-04 — 비로그인 예시에서 React 같은 key 경고)', () => {
  test('예시 뉴스(주소가 전부 #)도 두 갈래 모두 key 가 겹치지 않는다', async () => {
    resolveExtensionlessTs()
    const { DEMO_NEWS } = await import('../../src/lib/demoData.ts')
    const { macro, stocks } = splitDemoNews(DEMO_NEWS)
    for (const list of [macro.items, stocks.items]) {
      const keys = list.map((n, i) => newsRowKey(n, i))
      assert.equal(new Set(keys).size, keys.length, keys.join(' | '))
    }
    // 예전 key(url || headline)는 겹쳤다 — 이 검사가 실제로 그 경우를 덮는지
    const old = stocks.items.map(n => n.url || n.headline)
    assert.ok(new Set(old).size < old.length)
  })
  test('같은 기사가 두 번 실려도 다르다 · 실제 주소는 key 에 남는다', () => {
    const a = { url: 'https://n/1', headline: 'h' }
    assert.notEqual(newsRowKey(a, 0), newsRowKey(a, 1))
    assert.match(newsRowKey(a, 0), /https:\/\/n\/1/)
    assert.equal(newsRowKey({ url: '#', headline: '제목' }, 2), '2:제목')
    assert.equal(newsRowKey({ url: null, headline: null }, 3), '3:')
  })
})

describe('미국 제목 번역 표지 (2026-12-09 — services/headline_ko)', () => {
  test('서버가 옮기는 중이면 잠시 뒤 다시 받고, 끝났거나 횟수를 넘으면 멈춘다', () => {
    assert.equal(translationRetryMs({ translation_pending: 3 }, 1), TRANSLATION_RETRY_MS)
    assert.equal(translationRetryMs({ translation_pending: 0 }, 1), false)
    assert.equal(translationRetryMs({}, 1), false)                         // 한국 응답 — 필드 없음
    assert.equal(translationRetryMs(undefined, 0), false)
    assert.equal(translationRetryMs({ translation_pending: 3 }, TRANSLATION_RETRY_MAX), false)
  })
  test('옮긴 제목이 하나라도 있으면 표지, 없거나 원문과 같으면 없음', () => {
    assert.equal(hasTranslatedTitles([{ headline: '애플 실적', title_original: 'Apple earnings' }]), true)
    assert.equal(hasTranslatedTitles([{ headline: 'Apple', title_original: null }]), false)
    assert.equal(hasTranslatedTitles([{ headline: '삼성전자 상승' }]), false)          // 한국 응답 — 필드 없음
    assert.equal(hasTranslatedTitles([{ headline: 'X', title_original: 'X' }]), false)
    assert.equal(hasTranslatedTitles([]), false)
    assert.equal(hasTranslatedTitles(undefined), false)
  })
  test('툴팁은 원문', () => {
    assert.equal(originalTitleTip({ headline: '애플 실적', title_original: 'Apple earnings' }), '원문: Apple earnings')
    assert.equal(originalTitleTip({ headline: 'Apple', title_original: null }), undefined)
  })
})
