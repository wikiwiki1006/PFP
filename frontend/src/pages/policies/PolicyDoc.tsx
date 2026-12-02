/**
 * pages/policies/PolicyDoc.tsx
 * ────────────────────────────
 * 정책 문서(개인정보 처리방침·이용약관)의 틀 — 제목·시행일·목차(앵커)·절.
 *
 * 로그인 없이 열리는 공개 페이지다. 앱 레이아웃 안에 두어 상단 바(테마·로그인)와
 * 하단 고지·링크가 그대로 보인다.
 */
import { useEffect, useRef, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'
import './policy.css'

export interface PolicySection {
  /** 앵커 id (주소의 #뒤) */
  id: string
  title: string
  body: ReactNode
}

interface Props {
  title: string
  /** 제목 아래 한 줄 (시행일·버전) */
  meta: string
  intro?: ReactNode
  sections: PolicySection[]
  foot?: ReactNode
}

export default function PolicyDoc({ title, meta, intro, sections, foot }: Props) {
  const { hash } = useLocation()
  const ref = useRef<HTMLElement>(null)
  // 주소에 #절 이 붙은 채로 처음 열면, 브라우저가 스크롤하려는 시점에는 아직 본문이 없다.
  // 그려진 뒤 한 번 맞춰 준다. #절 이 없으면 맨 위에서 시작한다 — 본문 스크롤은 레이아웃의
  // <main> 하나라, 다른 화면 맨 아래 링크로 들어오면 그 스크롤 위치가 그대로 남는다.
  useEffect(() => {
    if (!hash) {
      ref.current?.closest('main')?.scrollTo({ top: 0 })
      return
    }
    const el = document.getElementById(decodeURIComponent(hash.slice(1)))
    el?.scrollIntoView({ block: 'start' })
  }, [hash])

  return (
    <article className="policy" ref={ref}>
      <h1>{title}</h1>
      <p className="policy-meta">{meta}</p>
      {intro && <div className="policy-intro">{intro}</div>}

      <nav className="policy-toc" aria-label="목차">
        <p>목차</p>
        <ol>
          {sections.map((s, i) => (
            <li key={s.id}>
              <a href={`#${s.id}`}>{i + 1}. {s.title}</a>
            </li>
          ))}
        </ol>
      </nav>

      {sections.map((s, i) => (
        <section key={s.id} id={s.id} aria-labelledby={`${s.id}-h`}>
          <h2 id={`${s.id}-h`}>{i + 1}. {s.title}</h2>
          {s.body}
        </section>
      ))}

      {foot && <div className="policy-foot">{foot}</div>}
    </article>
  )
}

/** 표 — 휴대폰에서는 표만 가로로 밀린다. `narrow` 면 최소 폭을 두지 않는다 (열이 둘뿐인 표).
 *  `minWidth` 는 열이 많은 표의 최소 폭(px) — 좁은 화면에서 칸이 한 글자씩 꺾이지 않게. */
export function PolicyTable({ head, rows, narrow, minWidth }: {
  head: string[]
  rows: ReactNode[][]
  narrow?: boolean
  minWidth?: number
}) {
  return (
    <div className={'policy-table' + (narrow ? ' is-narrow' : '')} role="region" tabIndex={0}
         aria-label="표 (가로로 밀어 더 볼 수 있음)">
      <table style={minWidth ? { minWidth } : undefined}>
        <thead>
          <tr>{head.map((h) => <th key={h} scope="col">{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
