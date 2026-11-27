/**
 * 원화 입력칸 — 소수점 뒤에 친 숫자가 정수부에 붙지 않는다 (ISSUES P-15, `lib/portfolioInput.ts`).
 *
 * 사고(실측): 원화 칸에 "245000.5" 를 치면 ₩2,450,005, "500000.5" 는 ₩5,000,005 — 경고 없이
 * 열 배. 점 키를 막기만 해서, 막힌 점 뒤의 '5' 가 정수부 끝에 붙었다.
 *
 * 여기서는 React 제어 입력칸을 흉내 낸다: 키 → (막히지 않았으면) 커서 자리에 글자 삽입 →
 * onChange → 부모 상태 갱신 → 다시 그린 value 로 칸을 되돌림. React 는 onChange 뒤에 칸을
 * props 의 value 로 되돌린다(제어 입력) — 그래서 버린 입력은 칸에서도 사라진다.
 */
import assert from 'node:assert/strict'
import test, { before, describe } from 'node:test'

import { resolveExtensionlessTs } from '../lib/resolveTs.mjs'

let P
before(async () => {
  resolveExtensionlessTs()
  P = await import('../../src/lib/portfolioInput.ts')
})

/** 원화 칸 하나 + 그 부모 상태. 부모는 마법사처럼 `price || ''` 로 넘긴다. */
function wonField({ initial = 0, emptyAsBlank = true } = {}) {
  const f = { state: initial, calls: 0 }
  const el = { value: '', selectionStart: 0, selectionEnd: 0 }
  let props
  const render = (caret = 'end') => {
    props = P.amountInputProps(emptyAsBlank ? (f.state || '') : f.state, n => { f.state = n; f.calls++ }, 'KR')
    el.value = props.value
    if (caret === 'end') el.selectionStart = el.selectionEnd = el.value.length
  }
  render()
  const ev = (key, extra = {}) => {
    let prevented = false
    return {
      key, currentTarget: el, target: el,
      preventDefault: () => { prevented = true },
      nativeEvent: { isComposing: false },
      get prevented() { return prevented },
      ...extra,
    }
  }
  /** 브라우저가 커서 자리에 `text` 를 넣고 input 이벤트를 쏜다. */
  const insert = (text) => {
    const s = el.selectionStart, e = el.selectionEnd
    el.value = el.value.slice(0, s) + text + el.value.slice(e)
    el.selectionStart = el.selectionEnd = s + text.length
    props.onChange({ target: el })
    render()
  }
  /** 데스크톱 키보드로 한 글자 — keydown 이 막지 않으면 글자가 들어간다. */
  f.key = (ch) => {
    const e = ev(ch)
    props.onKeyDown(e)
    if (e.prevented) { render(); return }
    if (ch.length === 1) insert(ch)
  }
  f.type = (s) => { for (const ch of s) f.key(ch) }
  /** 모바일 가상 키보드 — keydown 의 key 가 'Unidentified' 라 키로는 아무것도 모른다. */
  f.mobile = (s) => {
    for (const ch of s) {
      const e = ev('Unidentified')
      props.onKeyDown(e)
      assert.equal(e.prevented, false)
      insert(ch)
    }
  }
  /** 한글 IME 조합 중 — keydown 은 isComposing / key 'Process'. 글자는 input 으로만 온다. */
  f.ime = (s) => {
    for (const ch of s) {
      const e = ev('Process', { nativeEvent: { isComposing: true } })
      props.onKeyDown(e)
      assert.equal(e.prevented, false)
      insert(ch)
    }
  }
  f.paste = (text) => insert(text)
  /** 부모가 값을 바꿔 다시 그린다 (거래 등록 뒤 칸 비우기 등) — onValue 를 거치지 않는다. */
  f.set = (v) => { f.state = v; render() }
  f.backspace = () => {
    props.onKeyDown(ev('Backspace'))
    const s = el.selectionStart, e = el.selectionEnd
    if (s === e && s === 0) return              // 빈 칸·맨 앞: input 이벤트 없음
    const from = s === e ? s - 1 : s
    el.value = el.value.slice(0, from) + el.value.slice(e)
    el.selectionStart = el.selectionEnd = from
    props.onChange({ target: el })
    render()
  }
  f.blur = () => { props.onBlur({ target: el, currentTarget: el }); render() }
  f.click = (pos) => { props.onPointerDown({ currentTarget: el, target: el }); el.selectionStart = el.selectionEnd = pos }
  f.select = (s, e) => { el.selectionStart = s; el.selectionEnd = e }
  f.shown = () => el.value
  f.el = el
  return f
}

describe('wonEdit — 순수 규칙', () => {
  test('점 앞까지만 받고 잠근다 · 안내를 띄운다', () => {
    assert.deepEqual(P.wonEdit('245,000', '245,000.', null), { value: 245000, lock: '245000', hint: true })
    assert.deepEqual(P.wonEdit('', '245000.5', null), { value: 245000, lock: '245000', hint: true })
  })
  test('잠금 중 끼워 넣은 숫자는 버린다 (값 null)', () => {
    assert.deepEqual(P.wonEdit('245,000', '245,0005', '245000'), { value: null, lock: '245000', hint: true })
    // 칸 중간에 끼워 넣어도 마찬가지 — 점 뒤에 친 글자다
    assert.deepEqual(P.wonEdit('245,000', '2455,000', '245000'), { value: null, lock: '245000', hint: true })
  })
  test('지우기는 잠금을 풀고 평소대로', () => {
    assert.deepEqual(P.wonEdit('245,000', '245,00', '245000'), { value: 24500, lock: null, hint: false })
  })
  test('칸이 잠근 값과 다른 값을 보이면(부모가 비움) 지난 잠금은 무시', () => {
    assert.deepEqual(P.wonEdit('', '3', '245000'), { value: 3, lock: null, hint: false })
  })
  test('0 과 빈 칸은 같은 잠금으로 본다 — 빈 칸에 "." 을 먼저 친 경우', () => {
    const r = P.wonEdit('', '.', null)
    assert.deepEqual(r, { value: 0, lock: '', hint: true })
    // 부모가 0 을 '' 로 그리든 '0' 으로 그리든 다음 숫자는 버린다
    assert.equal(P.wonEdit('', '5', r.lock).value, null)
    assert.equal(P.wonEdit('0', '05', r.lock).value, null)
  })
  test('중간에 찍은 점은 그 자리가 소수점이다 — "245.000" 은 245', () => {
    assert.deepEqual(P.wonEdit('245000', '245.000', null), { value: 245, lock: '245', hint: true })
  })
  test('전각 숫자·전각 점(IME 전각 모드)도 같은 규칙', () => {
    assert.deepEqual(P.wonEdit('', '２４５０００．５', null), { value: 245000, lock: '245000', hint: true })
    assert.deepEqual(P.wonEdit('', '245000。5', null), { value: 245000, lock: '245000', hint: true })
  })
  test('점 없는 평범한 입력은 잠그지 않는다', () => {
    assert.deepEqual(P.wonEdit('2,450', '2,4500', null), { value: 24500, lock: null, hint: false })
    assert.equal(P.WON_ONLY_HINT, '원화는 원 단위로만 입력합니다')
  })
})

describe('타자 순서 — 실측 사고를 그대로 재현', () => {
  test('"245000.5" 를 치면 ₩245,000 (예전 ₩2,450,005)', () => {
    const f = wonField()
    f.type('245000.5')
    assert.equal(f.state, 245000)
    assert.equal(f.shown(), '245,000')
  })
  test('"500000.5" 도 ₩500,000 (예전 ₩5,000,005)', () => {
    const f = wonField({ initial: '', emptyAsBlank: false })
    f.type('500000.5')
    assert.equal(f.state, 500000)
    assert.equal(f.shown(), '500,000')
  })
  test('점 뒤에 여러 자리를 쳐도 정수부는 그대로', () => {
    const f = wonField()
    f.type('71900.999')
    assert.equal(f.state, 71900)
    assert.equal(f.shown(), '71,900')
  })
  test('점을 먼저 치면 뒤 숫자는 전부 버린다 (".5" 는 0 원)', () => {
    const f = wonField()
    f.type('.5')
    assert.equal(f.state, 0)
    assert.equal(f.shown(), '')
  })
  test('점 → ⌫ → 숫자: 지운 뒤에는 다시 받는다', () => {
    const f = wonField()
    f.type('2450.')
    f.backspace()                       // 칸의 마지막 숫자를 지운다 — 사용자가 고치는 중
    f.type('0')
    assert.equal(f.state, 2450)
    assert.equal(f.shown(), '2,450')
  })
  test('빈 칸에서 점 → ⌫(input 이벤트 없음) → 숫자도 받는다', () => {
    const f = wonField()
    f.type('.')
    f.backspace()
    f.type('7')
    assert.equal(f.state, 7)
  })
  test('점 뒤에 칸을 떠났다 돌아와 치면 정상 입력', () => {
    const f = wonField()
    f.type('245000.5')
    f.blur()
    f.type('0')
    assert.equal(f.state, 2450000)
    assert.equal(f.shown(), '2,450,000')
  })
  test('클릭으로 커서를 옮기면 잠금이 풀린다', () => {
    const f = wonField()
    f.type('245000.')
    f.click(1)                          // "2|45,000"
    f.key('1')
    assert.equal(f.state, 2145000)
  })
  test('칸 중간에 점을 치면 그 자리에서 자른다 — 뒤 숫자로 정수부를 늘리지 않는다', () => {
    const f = wonField()
    f.type('245000')
    f.click(3)                          // "245|,000"
    f.key('.')
    assert.equal(f.state, 245)
    f.type('5')
    assert.equal(f.state, 245)
  })
  test('잠금은 칸마다 — 다른 칸의 점이 이 칸 입력을 버리지 않는다', () => {
    const a = wonField(), b = wonField()
    a.type('100.')
    b.type('300')
    assert.equal(b.state, 300)
    a.type('5')
    assert.equal(a.state, 100)
  })
  test('부모가 칸을 비우면(거래 등록 뒤) 잠금은 지난 것', () => {
    const f = wonField()
    f.type('245000.')
    f.set(0)                            // 부모 리셋 — onValue 를 거치지 않는다
    f.type('3')
    assert.equal(f.state, 3)
  })
})

describe('붙여넣기', () => {
  test('"245000.5" 붙여넣기 → 245000, 이어 친 숫자도 버린다', () => {
    const f = wonField()
    f.paste('245000.5')
    assert.equal(f.state, 245000)
    f.type('7')
    assert.equal(f.state, 245000)
  })
  test('쉼표 포함 "1,234,567.89" → 1234567', () => {
    const f = wonField()
    f.paste('1,234,567.89')
    assert.equal(f.state, 1234567)
    assert.equal(f.shown(), '1,234,567')
  })
  test('선택 영역을 덮어 붙여도 점 앞까지만', () => {
    const f = wonField()
    f.type('999')
    f.select(0, 3)
    f.paste('12.5')
    assert.equal(f.state, 12)
  })
})

describe('키 이름을 못 믿는 입력 — 모바일 · IME', () => {
  test('모바일 가상 키보드(key Unidentified): "245000.5" → 245000', () => {
    const f = wonField()
    f.mobile('245000.5')
    assert.equal(f.state, 245000)
    assert.equal(f.shown(), '245,000')
  })
  test('한글 IME 조합 중(isComposing · Process): 점은 글자로 잡는다', () => {
    const f = wonField()
    f.type('245000')
    f.ime('.5')
    assert.equal(f.state, 245000)
  })
  test('IME 전각 모드 "５００００．５" → 50000', () => {
    const f = wonField()
    f.ime('５００００．５')
    assert.equal(f.state, 50000)
  })
})

describe('기존 동작은 그대로', () => {
  test('보통 숫자 입력은 쉼표만 붙는다', () => {
    const f = wonField()
    f.type('1234567')
    assert.equal(f.state, 1234567)
    assert.equal(f.shown(), '1,234,567')
  })
  test('옛 소수 평단(71,916.67)은 반올림해 보이기만 — 손대지 않으면 onValue 가 없다', () => {
    const f = wonField({ initial: 71916.6667 })
    assert.equal(f.shown(), '71,917')
    f.blur()
    assert.equal(f.calls, 0)
    assert.equal(f.state, 71916.6667)
  })
  test('달러 칸은 소수를 그대로 받는다', () => {
    let got = null
    const us = P.amountInputProps(0, n => { got = n }, 'US')
    us.onChange({ target: { value: '245000.5' } })
    assert.equal(got, 245000.5)
  })
})
