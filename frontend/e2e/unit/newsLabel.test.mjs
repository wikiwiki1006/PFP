/**
 * 뉴스 꼬리표 — `lib/newsLabel.ts` (운영자 요청 2026-11-27).
 *
 * 서버는 시장 전반 기사의 `ticker` 칸에 분류 키 `MACRO` 를 싣고, 화면은 그 키를 그대로
 * 꼬리표로 그렸다. 한국 화면에서는 `시장상황` 으로 읽혀야 한다. 미국 화면은 그대로 `MACRO`.
 */
import assert from 'node:assert/strict'
import test, { describe } from 'node:test'

import {
  MACRO_NEWS_TAG, isMacroNews, macroNewsLabel, newsTagLabel,
} from '../../src/lib/newsLabel.ts'

const NAMES = { '005930.KS': '삼성전자' }
const byName = t => NAMES[t] ?? t

describe('시장 전반 기사 꼬리표', () => {
  test('한국 화면은 시장상황, 미국은 MACRO', () => {
    assert.equal(newsTagLabel('MACRO', 'KR', byName), '시장상황')
    assert.equal(newsTagLabel('MACRO', 'US', byName), 'MACRO')
    assert.equal(macroNewsLabel('KR'), '시장상황')
    assert.equal(macroNewsLabel('US'), MACRO_NEWS_TAG)
  })

  test('대소문자·공백이 달라도 분류 키로 읽는다', () => {
    for (const t of ['macro', 'Macro', ' MACRO ']) {
      assert.equal(isMacroNews(t), true, t)
      assert.equal(newsTagLabel(t, 'KR', byName), '시장상황', t)
    }
    assert.equal(isMacroNews(null), false)
    assert.equal(isMacroNews(''), false)
  })

  test('종목 기사는 시장과 무관하게 종목 표시 이름', () => {
    assert.equal(newsTagLabel('005930.KS', 'KR', byName), '삼성전자')
    assert.equal(newsTagLabel('AAPL', 'US', byName), 'AAPL')
    assert.equal(newsTagLabel('AAPL', 'KR'), 'AAPL')   // 이름 함수가 없으면 티커 그대로
  })
})
