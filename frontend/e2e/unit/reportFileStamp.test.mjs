/**
 * 과거 리포트 PDF 파일 이름의 시각 — `lib/reportHistory.ts` 의 `marketLocalStamp` (QA 2026-11-30).
 *
 * 서버 파일명의 `YYYYMMDD_HHMM` 은 서버 시계(Cloud Run = UTC)다. 목록이 `오후 2:37` 인
 * 리포트가 `…_20261130_0537.pdf` 로 내려왔고, 한국 오전 9시 전에 만든 리포트는 날짜가 전날이었다.
 * 이제 이력 행의 `created_at` 을 그 시장 현지 시각(한국 KST · 미국 ET)으로 쓴다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'

import { marketLocalStamp, marketLocalTime, pdfFileName } from '../../src/lib/reportHistory.ts'

test('목록의 시각과 PDF 이름의 시각이 같은 시간대다 (미국 = ET, 브라우저 시간이 아니다)', () => {
  const iso = '2026-11-30T05:37:12.123456+00:00'
  assert.equal(marketLocalTime(iso, 'KR'), '2026.11.30 14:37 KST')
  assert.equal(marketLocalTime(iso, 'US'), '2026.11.30 00:37 ET')
  for (const m of ['KR', 'US']) {
    const [d, hm] = marketLocalTime(iso, m).split(' ')
    assert.equal(marketLocalStamp(iso, m), `${d.replace(/\./g, '')}_${hm.replace(':', '')}`)
  }
  assert.equal(marketLocalTime(null, 'KR'), '')
})

test('시간대 표기 없는 서버 시각은 UTC 로 읽는다 (브라우저 시간으로 읽으면 시차만큼 어긋난다)', () => {
  assert.equal(marketLocalStamp('2026-11-30T05:37:12', 'KR'), '20261130_1437')
  assert.equal(marketLocalStamp('2026-11-30T05:37:12.5+09:00', 'KR'), '20261130_0537')
})

test('한국: created_at(UTC) → KST — 목록의 오후 2:37 과 같다', () => {
  assert.equal(marketLocalStamp('2026-11-30T05:37:12+00:00', 'KR'), '20261130_1437')
})

test('한국 오전 9시 전 — 날짜가 전날이 되지 않는다', () => {
  assert.equal(marketLocalStamp('2026-11-29T23:10:00+00:00', 'KR'), '20261130_0810')
})

test('미국: ET (11월은 EST, UTC−5)', () => {
  assert.equal(marketLocalStamp('2026-11-30T05:37:12+00:00', 'US'), '20261130_0037')
  // 여름(EDT, UTC−4)
  assert.equal(marketLocalStamp('2026-07-01T03:05:00Z', 'US'), '20260630_2305')
})

test('자정 표기는 24 가 아니라 00', () => {
  assert.equal(marketLocalStamp('2026-11-30T15:00:00Z', 'KR'), '20261201_0000')
})

test('읽을 수 없으면 null — 호출자가 파일명 시각으로 물러선다', () => {
  assert.equal(marketLocalStamp(undefined, 'KR'), null)
  assert.equal(marketLocalStamp('', 'KR'), null)
  assert.equal(marketLocalStamp('not a date', 'KR'), null)
  assert.equal(marketLocalStamp('2026-11-30T05:37:12Z', 'JP'), null)
})

test('PDF 이름에 그대로 들어간다', () => {
  assert.equal(
    pdfFileName('lens', 'KR', '삼성전자 종목 리포트', marketLocalStamp('2026-11-30T05:42:45+00:00', 'KR')),
    'lens_KR_삼성전자_종목_리포트_20261130_1442.pdf',
  )
})
