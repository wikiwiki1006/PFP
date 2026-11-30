/**
 * lib/briefRestore.ts
 * ───────────────────
 * 전날 브리핑 패널을 열었을 때 **이력의 최신 브리핑을 자동으로 불러올지** 정한다.
 *
 * 브리핑 본문은 탭의 sessionStorage(시장별)에만 있어서, 새 탭·다시 로그인·저장소가 비면
 * 패널이 '브리핑 생성 버튼을 눌러…' 로 돌아갔다 — 같은 시장의 브리핑이 이력(문서 아이콘)에
 * 있는데도 (QA 2026-11-30). 사용자는 생성이 사라졌다고 읽는다.
 *
 * 불러오지 **않는** 경우가 더 중요하다:
 *   · 로그인 전 — 이력은 개인 데이터다
 *   · 이미 본문이 있다 — 사용자가 고른 과거 브리핑을 덮지 않는다
 *   · 생성 중(잡 폴링·백그라운드 대기) — 끝나면 새 본문이 온다
 *   · 방금 실패/빈 포트폴리오 안내를 띄웠다 — 그 안내를 옛 브리핑으로 덮으면 실패가 사라진다
 *   · 한 번 시도했다 — 불러오기가 실패해도 무한히 다시 묻지 않는다
 *
 * React 를 import 하지 않는다 — node 가 그대로 읽는다 (e2e/unit/briefRestore).
 */
export interface BriefRestoreState {
  isAuthed: boolean
  hasContent: boolean
  /** 진행 중인 잡이 있거나 생성 중·백그라운드 대기 중 */
  busy: boolean
  /** 실패 문구 또는 빈 포트폴리오 안내가 떠 있다 */
  hasNotice: boolean
  /** 이번 마운트에서 이미 한 번 시도했다 */
  attempted: boolean
  /** 서버 이력 — 최신이 앞 (`ORDER BY created_at DESC`). 로딩 중이면 undefined */
  history: readonly { name: string }[] | null | undefined
}

/** 불러올 파일 이름, 또는 null(아무것도 하지 않는다). */
export function briefToRestore(s: BriefRestoreState): string | null {
  if (!s.isAuthed || s.hasContent || s.busy || s.hasNotice || s.attempted) return null
  const first = s.history?.[0]?.name
  return first ? first : null
}

/**
 * "가장 나중에 시작한 불러오기만 결과를 쓴다" 표식 (검증 2026-11-30).
 *
 * 자동 복원 응답이 오는 사이 사용자가 '브리핑 생성' 을 눌렀고 생성이 실패(503)하거나 빈
 * 포트폴리오 안내로 끝나면, **뒤늦게 온 옛 브리핑이 그 안내를 덮고** sessionStorage 에도
 * 저장됐다 — 실패가 사라졌다 (§2.3). 불러오기마다 `begin()` 으로 번호를 받고, 응답이 왔을 때
 * `isCurrent()` 가 아니면 버린다. 생성을 시작하면 `invalidate()` — 그 전 불러오기는 전부 낡는다.
 */
export interface LoadGuard {
  begin(): number
  isCurrent(token: number): boolean
  invalidate(): void
}

export function createLoadGuard(): LoadGuard {
  let current = 0
  return {
    begin: () => ++current,
    isCurrent: (token: number) => token === current,
    invalidate: () => { current += 1 },
  }
}
