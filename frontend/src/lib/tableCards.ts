/**
 * 리포트 마크다운 표 → 휴대폰용 카드 행.
 *
 * AI 리포트·매크로 시나리오의 표는 열이 많다 (산업 관심 종목 7열, 피어 비교 6열,
 * 재무 연도별 5열). 390px 화면에서 그대로 그리면 표가 660px 로 칸 안에서 옆으로 밀리고
 * 오른쪽 열(목표가·투자 이유)은 있는지도 모른다. 열 폭을 화면에 맞춰 누르면 첫 열이
 * 31px 로 쪼그라들어 '매출총이익' 이 '매출/총이/익' 으로 세로로 쌓였다 (모바일 감사 LM-2·3).
 *
 * 그래서 좁은 화면에서는 열이 많은 표의 행 하나를 카드 하나로 그린다:
 * 첫 칸 = 카드 제목, 나머지 칸 = '머리글: 값' 줄. 값은 칸의 원래 내용(굵게·링크 포함)을
 * 그대로 쓰므로 이 파일은 값의 모양을 모른다 — 제네릭 `T` 다.
 *
 * 빈 칸은 `null` 로 돌려준다. 화면이 '—' 를 그린다 (CLAUDE.md §2.3: 모름을 값으로
 * 위장하지 않는다 — 빈 칸을 지우면 '그 항목이 없다' 로 읽힌다).
 */

/** 이 열 수 이상이면 휴대폰에서 카드로 그린다. 2열 표는 이미 '항목: 값' 모양이라 표로 둔다.
 *  3열도 카드다 — 390px 에서 '수익성 ↑/물량 ↑ | 수혜 그룹 | 중립 그룹' 표가 낱말 단위로만
 *  접어도 355px 로 칸(323px)을 넘었다. */
export const CARD_MIN_COLUMNS = 3

export function tableAsCards(columns: number): boolean {
  return Number.isFinite(columns) && columns >= CARD_MIN_COLUMNS
}

export interface CardField<T> {
  /** 열 머리글. 머리글이 비었으면 '' — 화면은 라벨 없이 값만 그린다. */
  label: string
  value: T | null
}

export interface CardRow<T> {
  title: T | null
  fields: CardField<T>[]
}

/**
 * 머리글과 본문 행 → 카드.
 *
 * - 행의 칸 수가 머리글보다 적으면 모자란 칸은 `null` (표에서도 빈 칸이다).
 * - 머리글보다 많으면 남는 칸도 버리지 않는다 (라벨 '').
 * - `isEmpty` 가 참인 칸은 `null`.
 */
export function tableCardRows<T>(
  headers: readonly string[],
  rows: readonly (readonly T[])[],
  isEmpty: (v: T) => boolean,
): CardRow<T>[] {
  const heads = headers.map(h => (h ?? '').replace(/\s+/g, ' ').trim())
  return rows.map(cells => {
    const width = Math.max(heads.length, cells.length)
    const val = (i: number): T | null => {
      if (i >= cells.length) return null
      const v = cells[i]
      return v == null || isEmpty(v) ? null : v
    }
    const fields: CardField<T>[] = []
    for (let i = 1; i < width; i++) fields.push({ label: heads[i] ?? '', value: val(i) })
    return { title: val(0), fields }
  })
}
