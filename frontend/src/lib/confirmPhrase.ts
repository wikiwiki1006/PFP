/**
 * lib/confirmPhrase.ts
 * ────────────────────
 * 되돌릴 수 없는 동작(회원 탈퇴)의 '글자 입력 확인' 판정. ConfirmDialog 의 requireText 가 쓴다.
 *
 * 탈퇴는 버튼 한 번으로 계정·보유·거래·리포트를 지웠다 — 메뉴를 잘못 누른 뒤 Enter 한 번이면 끝이었다.
 * 이제 정해진 글자를 그대로 쳐야 확인 버튼이 열린다 (운영자 결정 2026-12-04).
 */

/** 입력이 요구 글자와 같은가. 요구 글자가 없으면 늘 참(일반 확인창).
 *
 *  · 앞뒤 공백만 무시한다 — 휴대폰 키보드가 단어 뒤에 붙이는 공백 때문에 막히지 않게. 가운데 공백·다른 글자는 안 된다.
 *  · 유니코드 NFC 로 맞춰 비교한다 — 한글이 자모로 풀린 채(NFD) 들어오는 입력기에서도 같은 글자로 본다.
 */
export function confirmPhraseMatches(input: string, required: string | undefined | null): boolean {
  if (!required) return true
  return (input ?? '').trim().normalize('NFC') === required.normalize('NFC')
}

/** Enter 로 확인해도 되는가 — 글자가 맞고, 한글 조합 중이 아닐 때만.
 *  조합 중 Enter 는 입력기가 글자를 확정하는 키다. 그걸 확인으로 읽으면 마지막 글자가 덜 쳐진 채 넘어간다. */
export function enterMayConfirm(input: string, required: string | undefined | null, isComposing: boolean): boolean {
  if (isComposing) return false
  return confirmPhraseMatches(input, required)
}

/** 목적격 조사 — 받침이 있으면 '을', 없으면 '를'. 한글이 아닌 끝 글자는 '를'. */
export function objectParticle(word: string): '을' | '를' {
  const last = (word ?? '').trim().normalize('NFC').slice(-1)
  const code = last.charCodeAt(0)
  if (code >= 0xac00 && code <= 0xd7a3) return (code - 0xac00) % 28 === 0 ? '를' : '을'
  return '를'
}
