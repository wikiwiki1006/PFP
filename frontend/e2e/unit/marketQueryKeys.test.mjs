/**
 * react-query 키에 **시장**이 들어가는가 — 소스 전체를 읽어 잰다 (§2.1, 검증 2026-11-30).
 *
 * axios 인터셉터가 모든 요청에 지금 시장을 싣는다. 그래서 키에 시장이 없으면 시장이 바뀌어도
 * react-query 는 같은 키를 보고 다른 시장의 응답을 돌려준다. 시장 전환 버튼은 전체 새로고침이라
 * 안 드러났지만, 로그인 응답이 기본 시장을 **메모리에서만** 바꾸는 경로(AuthContext)에서 한국
 * 시장지표 탭에 미국 10년물이 '국고채 10Y 4.850%' 로 그려졌다. 같은 모양이 섹터 표·스냅샷에도
 * 있었다.
 *
 * 규칙: `queryKey: [ … ]` 리터럴은 시장 값(market · tradeMarket · pageMarket · getMarket())을
 * 담는다. 예외는 아래 ALLOW 뿐이고 이유를 적는다. `useDemoQuery` 는 키를 받아 끝에 시장을
 * 붙인다 — 그 자리도 따로 잰다.
 */
import assert from 'node:assert/strict'
import test from 'node:test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../src')

// 시장과 무관하거나 이미 시장에 묶인 것만.
const ALLOW = [
  /^\['features'\]$/,                    // 관리자 스위치·권한 — 계정 단위, 시장 무관
  /\bjobId\b/,                           // 잡 폴링 — 잡 번호가 이미 한 시장의 잡 하나다
]
const MARKET = /\b(market|tradeMarket|pageMarket)\b|getMarket\(\)/

function files(dir) {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap(d =>
    d.isDirectory() ? files(path.join(dir, d.name))
      : /\.(ts|tsx)$/.test(d.name) ? [path.join(dir, d.name)] : [])
}

/** `queryKey: [` 에서 짝이 맞는 `]` 까지. invalidate·cancel 같은 **조회가 아닌** 호출은 뺀다
 *  (접두사로 두 시장을 함께 무효화하는 것이 맞다). */
function literalKeys(src) {
  const out = []
  const re = /queryKey:\s*\[/g
  let m
  while ((m = re.exec(src))) {
    const before = src.slice(Math.max(0, m.index - 40), m.index)
    if (/(invalidate|cancel|refetch|remove|reset)Queries\(\{\s*$/.test(before)) continue
    let depth = 0, i = m.index + m[0].length - 1
    for (; i < src.length; i++) {
      if (src[i] === '[') depth++
      else if (src[i] === ']' && --depth === 0) break
    }
    out.push({ key: src.slice(m.index + m[0].length - 1, i + 1).replace(/\s+/g, ' '),
               line: src.slice(0, m.index).split('\n').length })
  }
  return out
}

test('조회 키는 전부 시장을 담는다 (예외는 이유가 적힌 것만)', () => {
  const bad = []
  for (const f of files(SRC)) {
    const src = fs.readFileSync(f, 'utf8')
    for (const { key, line } of literalKeys(src)) {
      // 문자열 안의 글자는 시장 값이 아니다 — 'market-snapshot' 이 market 에 걸린다.
      const code = key.replace(/'[^']*'|"[^"]*"|`[^`]*`/g, "''")
      if (MARKET.test(code) || ALLOW.some(a => a.test(key))) continue
      bad.push(`${path.relative(SRC, f)}:${line} ${key}`)
    }
  }
  assert.deepEqual(bad, [], `시장이 없는 조회 키:\n  ${bad.join('\n  ')}`)
})

test('useDemoQuery 는 받은 키 끝에 시장을 붙인다', () => {
  const src = fs.readFileSync(path.join(SRC, 'lib/useDemoQuery.ts'), 'utf8')
  assert.match(src, /queryKey:\s*\[\s*\.\.\.key\s*,\s*market\s*\]/,
    'usePortfolioQuery 의 개인 조회(지표·보유·섹터·뉴스·실적…)가 시장 없이 캐시된다')
})
