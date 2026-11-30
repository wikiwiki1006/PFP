/**
 * 리포트 마크다운의 표 — 데스크탑은 표 그대로, 휴대폰(md 미만)은 3열 이상 표를 카드로.
 *
 * ReactMarkdown 의 `components.table` 로 끼운다 (AI 리서치 `.lens-md`, 매크로 시나리오
 * `.macro-md`). 표를 카드로 바꾸는 규칙은 lib/tableCards.ts — 이유도 거기 있다.
 *
 * 카드의 값은 칸의 원래 내용(굵게·링크)을 그대로 옮긴다. 데스크탑 표는 손대지 않고
 * 그대로 그린다 (`hidden md:block` 으로 감쌀 뿐).
 */
import { Children, isValidElement, type ComponentProps, type ReactElement, type ReactNode } from 'react'
import type { Components } from 'react-markdown'
import { tableAsCards, tableCardRows } from '@/lib/tableCards'

type WithChildren = ReactElement<{ children?: ReactNode }>

/** 직계 자식 중 태그가 `tag` 인 요소. react-markdown 은 이 태그들을 문자열 타입으로 만든다. */
function childrenOf(node: ReactNode, tag: string): WithChildren[] {
  return Children.toArray(node).filter(
    (c): c is WithChildren => isValidElement(c) && c.type === tag,
  )
}

function textOf(node: ReactNode): string {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  if (isValidElement(node)) return textOf((node.props as { children?: ReactNode }).children)
  return ''
}

function cellsOf(row: WithChildren, tag: 'th' | 'td'): ReactNode[] {
  return childrenOf(row.props.children, tag).map(c => c.props.children)
}

type TableProps = ComponentProps<'table'> & { node?: unknown }

export function MarkdownTable({ children, node: _node, ...rest }: TableProps) {
  const table = <table {...rest}>{children}</table>

  const head = childrenOf(children, 'thead').flatMap(h => childrenOf(h.props.children, 'tr'))[0]
  const bodyRows = childrenOf(children, 'tbody').flatMap(b => childrenOf(b.props.children, 'tr'))
  const headers = head ? cellsOf(head, 'th').map(textOf) : []
  const rows = bodyRows.map(r => cellsOf(r, 'td'))
  const columns = Math.max(headers.length, ...rows.map(r => r.length), 0)
  if (!tableAsCards(columns) || rows.length === 0) return table

  const cards = tableCardRows(headers, rows, v => textOf(v).trim() === '')
  return (
    <>
      <div className="hidden md:block">{table}</div>
      <div className="md:hidden my-2.5 space-y-2" data-testid="md-table-cards">
        {cards.map((c, i) => (
          <div key={i} className="rounded border border-[#1e2d40] bg-[#0a1628] px-3 py-2">
            <div className="text-[13px] font-bold text-[#f1f5f9] leading-snug break-keep">
              {c.title ?? '—'}
            </div>
            <dl className="mt-1.5 space-y-1">
              {c.fields.map((f, j) => (
                <div key={j} className="flex flex-nowrap items-baseline gap-2.5">
                  {f.label && (
                    <dt className="w-[36%] flex-shrink-0 text-xs text-[#64748b] leading-snug break-keep">
                      {f.label}
                    </dt>
                  )}
                  <dd className="min-w-0 flex-1 text-[13px] text-[#e2e8f0] leading-snug break-keep [overflow-wrap:anywhere]">
                    {f.value ?? '—'}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        ))}
      </div>
    </>
  )
}

/** ReactMarkdown `components` — 두 화면이 같은 것을 쓴다. */
export const REPORT_MD_COMPONENTS: Components = { table: MarkdownTable }
