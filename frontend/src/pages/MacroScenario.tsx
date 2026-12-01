import { useState, useEffect, useRef, useMemo, type KeyboardEvent } from 'react'
import { useQuery, useMutation } from '@tanstack/react-query'
import { Play, ChevronDown, ChevronRight, Download, History, X, Square, Lock } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import { MARKDOWN_PLUGINS } from '@/lib/markdown'
import { REPORT_MD_COMPONENTS } from '@/lib/MarkdownTable'
import LoadingSpinner, { ErrorMessage } from '@/components/LoadingSpinner'
import SuggestionList from '@/components/SuggestionList'
import { FinancialTips } from '@/components/FinancialTips'
import { api, getMacroModes, startMacroAnalysis, getMacroJob, cancelMacroJob, getMacroReportHistory, getMacroReportFile, getHoldings, searchTickers } from '@/api'
import { useFeatures } from '@/lib/useFeatures'
import type { MacroAnalysisResult, MacroAgent } from '@/types'
import { cn } from '@/lib/utils'
import { useLoginPrompt } from '@/components/auth/LockedPreview'
import { marketSession } from '@/lib/marketStorage'
import { useMarket } from '@/lib/useMarket'
import { useTickerNames, displayTicker } from '@/lib/useTickerNames'
import { stringDetail } from '@/components/serverError'
import { DISCLAIMER_TEXT, AI_LABEL_SCENARIO, AiGeneratedNote } from '@/components/Disclaimer'
import { MARKETS, type Market } from '@/lib/market'
import {
  parseScenarioTickers, resolvePresets, currentToken, replaceCurrentToken, holdingsToInput,
  type WeeklyPresetsResponse,
} from '@/lib/macroScenario'
import { moveHighlight, pickOnEnter, selectionLabel, type Suggestion } from '@/lib/suggestions'
import { MACRO_MODE_LABELS, macroModeLabel, prettyReportName, pdfFileName, localDateStamp } from '@/lib/reportHistory'
import { cancelOutcome, cancelErrorOutcome, cancelNote, type CancelOutcome } from '@/lib/jobCancel'

// ── sessionStorage 키 ──────────────────────────────────────────────────────────
const SK_PENDING   = 'macro_pending'
const SK_START     = 'macro_start'
const SK_RESULT    = 'macro_result'
const SK_EVENT     = 'macro_event'
const SK_MODEL     = 'macro_model'
const SK_MODE      = 'macro_mode'
const SK_JOB_ID    = 'macro_job_id'
const SK_TICKERS   = 'macro_tickers'

// 모드별 예상 소요 시간 (ms)
const MODE_MAX_MS: Record<string, number> = {
  fast: 30_000, standard: 65_000, full: 130_000,
}

// 경과 시간별 진행 단계 메시지
function stageLabel(elapsedMs: number, mode: string): string {
  if (mode === 'fast') {
    return elapsedMs < 8_000  ? '이벤트 데이터 수집 중...'
         : elapsedMs < 20_000 ? '에이전트 분석 중...'
         : '최종 판정 생성 중...'
  }
  return elapsedMs < 10_000 ? '이벤트·시장 데이터 수집 중...'
       : elapsedMs < 40_000 ? '에이전트 병렬 분석 중...'
       : '결과 종합 및 최종 판정 생성 중...'
}

// ── 상수 ──────────────────────────────────────────────────────────────────────
// 모드 라벨은 과거 목록과 같이 쓴다 (lib/reportHistory.ts) — 목록만 'fast'/'standard'
// 원문으로 보였다 (ISSUES Q-26).
const MODE_LABELS = MACRO_MODE_LABELS

// 설명에도 모드 코드('fast +')를 쓰지 않는다 — 버튼 이름과 같은 한글로 (ISSUES Q-26).
const MODE_DESCRIPTIONS: Record<string, string> = {
  fast:     '이벤트분석·투자전략·최종판정',
  standard: '빠름 + 시장반응·종목별 영향',
  full:     '표준 + 과거 유사사례 분석·리스크 분석',
}

// 프리셋은 시장마다 다르다. 매주 월요일 00:00 KST 에 서버가 그 주 사건으로 8개씩 만들고
// (backend/services/scenario_presets.py), 화면은 GET /api/macro/presets 로 읽는다. 만든 세트가
// 없으면 lib/macroScenario.ts 의 기본 8개다. 한국 화면에 "Fed 긴축 충격" "부채 한도 위기" 가
// 그대로 나왔던 적이 있다 (ISSUES Q-26, CLAUDE.md §2.1) — 조회 키에 시장을 넣는다.
const getScenarioPresets = async (): Promise<WeeklyPresetsResponse> =>
  (await api.get('/api/macro/presets')).data

// Agent 8 은 JSON 원문 대신 ImpactTable 표로 렌더링
const IMPACT_AGENT_ID  = 8
const VERDICT_AGENT_ID = 9

// ── 판정 카드 렌더러 (Agent 9 전용) ──────────────────────────────────────────

const VERDICT_COLOR_MAP: Record<string, { border: string; badge: string; text: string }> = {
  danger:  { border: '#ef4444', badge: 'bg-[#ef4444]/20 text-[#f87171]',  text: 'text-[#f87171]'  },
  warning: { border: '#f59e0b', badge: 'bg-[#f59e0b]/20 text-[#fbbf24]',  text: 'text-[#fbbf24]'  },
  success: { border: '#10b981', badge: 'bg-[#10b981]/20 text-[#34d399]',  text: 'text-[#34d399]'  },
  info:    { border: '#3b82f6', badge: 'bg-[#3b82f6]/20 text-[#60a5fa]',  text: 'text-[#60a5fa]'  },
}

function VerdictCardsDisplay({ cards }: { cards: import('@/types').VerdictCard[] }) {
  if (!cards || cards.length === 0) return null
  return (
    <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-1">
      {cards.map((card, i) => {
        const colors = VERDICT_COLOR_MAP[card.color ?? 'info'] ?? VERDICT_COLOR_MAP.info
        return (
          <div
            key={i}
            className="rounded-lg p-4 bg-[#060b14]"
            style={{ border: `1px solid ${colors.border}40` }}
          >
            <div className="flex items-center gap-2 mb-2">
              <span className="text-lg">{card.icon}</span>
              <span className={`text-xs font-bold px-2 py-0.5 rounded-full ${colors.badge}`}>
                {card.title}
              </span>
            </div>
            <p className={`text-sm font-bold mb-1 ${colors.text}`}>{card.headline}</p>
            <p className="text-xs text-[#94a3b8] mb-2">{card.summary}</p>
            {card.details && (
              <p className="text-xs text-[#64748b] leading-relaxed border-t border-[#1e2d40] pt-2 mt-2">
                {card.details}
              </p>
            )}
          </div>
        )
      })}
    </div>
  )
}

// ── 진행 바 ──────────────────────────────────────────────────────────────────

function ProgressBar({ progress, elapsedMs, mode }: { progress: number; elapsedMs: number; mode: string }) {
  const elapsed = elapsedMs < 1000
    ? `${elapsedMs}ms`
    : `${(elapsedMs / 1000).toFixed(0)}초`

  return (
    <div className="bg-[#060b14] border border-[#1e2d40] rounded-lg px-4 py-3 space-y-2">
      <div className="flex items-center justify-between text-[11px]">
        <span className="text-[#10b981] font-mono flex items-center gap-1.5">
          <span className="w-1.5 h-1.5 rounded-full bg-[#10b981] animate-pulse inline-block" />
          {stageLabel(elapsedMs, mode)}
        </span>
        <span className="text-[#475569] font-mono">{elapsed} 경과</span>
      </div>
      <div className="w-full bg-[#0f172a] rounded-full h-2 overflow-hidden">
        <div
          className="h-full rounded-full transition-all duration-500"
          style={{
            width: `${progress}%`,
            background: 'linear-gradient(90deg, #10b981, #059669)',
          }}
        />
      </div>
      <div className="text-right text-[10px] text-[#475569] font-mono">{Math.round(progress)}%</div>
    </div>
  )
}

// ── AgentCard ─────────────────────────────────────────────────────────────────

// 옛 기록(키 `portfolio_actions`)의 종목 영향 에이전트 원문은 보유 종목별 매수·매도
// 지시 JSON 이다. 지금 화면은 그 표(ImpactTable 의 옛 모습)를 없앴으므로, 원문을 그대로
// 마크다운으로 흘리면 날것의 JSON 이 — 그리고 없앤 매매 지시가 — 그대로 보인다.
const LEGACY_IMPACT_NOTICE =
  '이 기록은 예전 형식(보유 종목별 대응 표)으로 만들어져 이 항목을 표시하지 않습니다. ' +
  '같은 이벤트를 다시 분석하면 지금 형식(입력 종목별 이벤트 영향)으로 볼 수 있습니다.'

function isLegacyScenario(result: unknown): boolean {
  return !!result && typeof result === 'object' && 'portfolio_actions' in (result as object)
}

function AgentCard({
  agent, index, tickerImpacts, verdictCards, legacyImpact,
}: {
  agent: MacroAgent
  index: number
  tickerImpacts?: Array<Record<string, unknown>>
  verdictCards?: import('@/types').VerdictCard[]
  /** 옛 형식 기록이면 true — 종목 영향 에이전트 원문을 그리지 않는다. */
  legacyImpact?: boolean
}) {
  const [expanded, setExpanded] = useState(false)
  const isImpactAgent  = Number(agent.id) === IMPACT_AGENT_ID
  const isVerdictAgent = Number(agent.id) === VERDICT_AGENT_ID

  return (
    <div className="border border-[#1e2d40] rounded overflow-hidden">
      <button
        onClick={() => setExpanded(e => !e)}
        className="w-full flex items-center justify-between px-4 py-3 hover:bg-[#0a1628] transition-colors"
      >
        <div className="flex items-center gap-2.5">
          <div className="w-5 h-5 rounded-full bg-[#10b981]/20 border border-[#10b981]/30 flex items-center justify-center text-[10px] font-mono text-[#10b981]">
            {index + 1}
          </div>
          <span className="text-sm font-semibold text-[#f1f5f9]">{agent.name}</span>
        </div>
        <div className="flex items-center gap-2">
          {agent.elapsed != null && (
            <span className="text-[11px] text-[#475569] font-mono">{agent.elapsed.toFixed(1)}s</span>
          )}
          {expanded
            ? <ChevronDown className="w-4 h-4 text-[#64748b]" />
            : <ChevronRight className="w-4 h-4 text-[#64748b]" />
          }
        </div>
      </button>

      {expanded && (
        <div className="px-4 pb-5 border-t border-[#1e2d40] pt-3">
          {isVerdictAgent && verdictCards && verdictCards.length > 0 ? (
            <VerdictCardsDisplay cards={verdictCards} />
          ) : isImpactAgent && tickerImpacts && tickerImpacts.length > 0 ? (
            <ImpactTable impacts={tickerImpacts} />
          ) : isImpactAgent && legacyImpact ? (
            <div className="text-xs text-[#94a3b8] leading-relaxed">{LEGACY_IMPACT_NOTICE}</div>
          ) : (
            <div className="macro-md">
              <ReactMarkdown remarkPlugins={MARKDOWN_PLUGINS} components={REPORT_MD_COMPONENTS}>{agent.text}</ReactMarkdown>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ── 종목별 영향 테이블 ────────────────────────────────────────────────────────
//
// 예전에는 '포트폴리오 액션 플랜' 이었다 — 보유 종목마다 매수/매도/유지와
// 시급도(즉시·1개월 내)를 찍어 주는 표였고, 입력이 그 사람의 holdings 였다.
// 특정인의 보유 상태를 전제한 매매 지시라 투자자문업 쪽으로 넘어간다.
// 지금은 '입력한 종목에 이벤트가 어떤 영향을 주는가' 만 서술한다.

const HORIZON_COLOR: Record<string, string> = {
  '단기(1개월)': '#f59e0b', '중기(3개월)': '#60a5fa', '장기(1년)': '#10b981',
}

function ImpactTable({ impacts }: { impacts: Array<Record<string, unknown>> }) {
  const names = useTickerNames()
  const market = useMarket()
  if (!impacts.length) return null
  // 행 하나의 표시값 — 표(md 이상)와 카드(휴대폰)가 같은 값을 쓴다.
  const rowView = (a: Record<string, unknown>) => {
    const imp     = String(a.impact ?? '')
    const horizon = String(a.horizon ?? '—')
    return {
      // 한국은 종목명으로 (사전에 없는 값 — AI 가 지어낸 심볼 등 — 은 받은 그대로).
      label:   a.ticker == null ? '—' : displayTicker(String(a.ticker), names),
      impact:  String(a.impact ?? '—'),
      pill:    /긍정|POSITIVE/i.test(imp) ? 'bg-[#10b981]/20 text-[#10b981]'
             : /부정|NEGATIVE/i.test(imp) ? 'bg-[#ef4444]/20 text-[#ef4444]'
             : 'bg-[#64748b]/20 text-[#94a3b8]',
      horizon,
      horColor: HORIZON_COLOR[horizon] ?? '#94a3b8',
      reason:  String(a.reason ?? '—'),
    }
  }
  return (
    <div className="bg-[#060b14] border border-[#1e2d40] rounded-lg overflow-hidden">
      <div className="px-4 py-2.5 border-b border-[#1e2d40]">
        <span className="text-[11px] text-[#64748b] font-bold tracking-wider">종목별 이벤트 영향</span>
      </div>
      {/* 휴대폰: 종목마다 카드 한 장. 4열 표를 360px 에 넣으면 종목명·'단기(1개월)' 이
          한 글자씩 세로로 쌓이고 근거 열은 오른쪽 밖으로 밀렸다 (모바일 감사 LM-1). */}
      <div className="md:hidden divide-y divide-[#1e2d40]" data-testid="impact-cards">
        {impacts.map((a, i) => {
          const v = rowView(a)
          return (
            <div key={i} className="px-3 py-3 space-y-1.5">
              <div className="flex flex-nowrap items-start justify-between gap-2">
                <span className={cn('min-w-0 text-sm font-bold text-[#f1f5f9] break-keep', market !== 'KR' && 'font-mono')}>
                  {v.label}
                </span>
                <span className={cn('flex-shrink-0 whitespace-nowrap text-xs px-2.5 py-1 rounded-full font-bold', v.pill)}>
                  {v.impact}
                </span>
              </div>
              <div className="text-xs font-semibold whitespace-nowrap" style={{ color: v.horColor }}>{v.horizon}</div>
              <p className="text-sm text-[#cbd5e1] leading-relaxed break-keep">{v.reason}</p>
            </div>
          )
        })}
      </div>
      <div className="hidden md:block overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-[#1e2d40]">
              {[market === 'KR' ? '종목' : '티커', '영향', '시계', '근거'].map(h => (
                <th key={h} className="py-2.5 px-4 text-left text-[11px] font-bold text-[#64748b] tracking-wider">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {impacts.map((a, i) => {
              const v = rowView(a)
              return (
                <tr key={i} className="border-b border-[#0f172a] hover:bg-[#0a1628]">
                  {/* 이름에는 고정폭을 쓰지 않는다. */}
                  <td className={cn('py-3 px-4 font-bold text-[#f1f5f9]', market !== 'KR' && 'font-mono')}>
                    {v.label}
                  </td>
                  <td className="py-3 px-4">
                    <span className={cn('text-xs px-2.5 py-1 rounded-full font-bold', v.pill)}>
                      {v.impact}
                    </span>
                  </td>
                  <td className="py-3 px-4 text-xs font-semibold" style={{ color: v.horColor }}>{v.horizon}</td>
                  <td className="py-3 px-4 text-sm text-[#cbd5e1] leading-relaxed">{v.reason}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

// ── PDF 빌더 ─────────────────────────────────────────────────────────────────

function mdToHtml(raw: string): string {
  if (!raw) return ''
  let s = raw
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  // Tables
  s = s.replace(/(\|[^\n]+\|\r?\n\|[-:| ]+\|\r?\n(?:\|[^\n]+\|\r?\n)*)/g, (block) => {
    const lines = block.trim().split(/\r?\n/)
    if (lines.length < 3) return block
    const heads = lines[0].split('|').filter(c => c.trim()).map(h => `<th>${h.trim()}</th>`).join('')
    const rows = lines.slice(2).map(row =>
      `<tr>${row.split('|').filter(c => c.trim()).map(c => `<td>${c.trim()}</td>`).join('')}</tr>`
    ).join('')
    return `<table><thead><tr>${heads}</tr></thead><tbody>${rows}</tbody></table>`
  })
  s = s.replace(/^## (.+)$/gm, '<h2>$1</h2>')
  s = s.replace(/^### (.+)$/gm, '<h3>$1</h3>')
  s = s.replace(/^# (.+)$/gm, '<h1>$1</h1>')
  s = s.replace(/^---+$/gm, '<hr>')
  s = s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
  s = s.replace(/^[-*] (.+)$/gm, '<li>$1</li>')
  s = s.replace(/^\d+\. (.+)$/gm, '<li>$1</li>')
  s = s.replace(/((?:<li>[^\n]*\n?)+)/g, '<ul>$1</ul>')
  s = s.replace(/\n{2,}/g, '</p><p class="p">')
  return `<p class="p">${s}</p>`
}

/**
 * PDF 용 HTML. `nameOf` 는 화면의 액션 표와 같은 종목 표기 규칙(한국은 이름)이다 —
 * 화면은 이름인데 내려받은 PDF 만 '005930.KS' 로 남으면 같은 결과가 두 표기로 나간다.
 */
function buildPdfHtml(
  result: MacroAnalysisResult, dateStr: string,
  nameOf: (ticker: string) => string = t => t, tickerHeader = '티커',
  market?: Market,
): string {
  // AI 가 쓴 값을 innerHTML 로 넣는다 — 종목명 'KT&G' 의 & 같은 글자가 태그·엔티티로
  // 읽히지 않게 칸마다 이스케이프한다.
  const escCell = (v: unknown) => String(v ?? '—')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
  function impactTableHtml(impacts: Array<Record<string, unknown>>): string {
    if (!impacts?.length) return ''
    const rows = impacts.map(a => {
      const imp = String(a.impact ?? '')
      const isPos = /긍정|POSITIVE/i.test(imp)
      const isNeg = /부정|NEGATIVE/i.test(imp)
      const color = isPos ? '#16a34a' : isNeg ? '#dc2626' : '#4b5563'
      const hor = String(a.horizon ?? '—')
      const horColor = hor === '단기(1개월)' ? '#d97706' : hor === '중기(3개월)' ? '#2563eb' : '#16a34a'
      const raw = a.ticker == null ? null : String(a.ticker)
      const label = raw == null ? '—' : nameOf(raw)
      // 이름(한글)에는 고정폭을 쓰지 않는다. 티커가 그대로 나가는 경우(미국·사전에 없음)만.
      const mono = raw != null && label === raw ? 'font-family:monospace;' : ''
      return `<tr>
        <td style="${mono}font-weight:700;white-space:nowrap;width:90px">${escCell(label)}</td>
        <td style="width:80px;white-space:nowrap"><span style="color:${color};font-weight:700;border:1px solid ${color};padding:2px 6px;border-radius:4px;font-size:11px;display:inline-block">${escCell(a.impact)}</span></td>
        <td style="color:${horColor};font-weight:600;white-space:nowrap;width:80px">${escCell(hor)}</td>
        <td style="word-break:break-word;line-height:1.5">${escCell(a.reason)}</td>
      </tr>`
    }).join('')
    return `<h3>종목별 이벤트 영향</h3>
      <table style="table-layout:fixed"><thead><tr>
        <th style="width:90px">${escCell(tickerHeader)}</th>
        <th style="width:80px">영향</th>
        <th style="width:80px">시계</th>
        <th>근거</th>
      </tr></thead>
      <tbody>${rows}</tbody></table>`
  }

  function verdictCardsHtml(cards: import('@/types').VerdictCard[]): string {
    if (!cards?.length) return ''
    const colorMap: Record<string, { border: string; bg: string; label: string }> = {
      danger:  { border: '#ef4444', bg: '#fff5f5', label: '#dc2626' },
      warning: { border: '#f59e0b', bg: '#fffbeb', label: '#d97706' },
      success: { border: '#10b981', bg: '#f0fdf4', label: '#16a34a' },
      info:    { border: '#3b82f6', bg: '#eff6ff', label: '#2563eb' },
    }
    const cardItems = cards.map(card => {
      const c = colorMap[card.color ?? 'info'] ?? colorMap.info
      const esc = (s?: string) => (s ?? '').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      return `<div style="border:2px solid ${c.border};background:${c.bg};border-radius:8px;padding:14px;break-inside:avoid">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
          <span style="font-size:18px">${esc(card.icon)}</span>
          <span style="color:${c.label};font-weight:700;font-size:11px;background:${c.border}30;padding:3px 10px;border-radius:12px">${esc(card.title)}</span>
        </div>
        <p style="color:${c.label};font-weight:700;font-size:13px;margin:0 0 4px 0">${esc(card.headline)}</p>
        <p style="color:#374151;font-size:12px;margin:0 0 6px 0">${esc(card.summary)}</p>
        ${card.details ? `<p style="color:#6b7280;font-size:11px;border-top:1px solid ${c.border}50;padding-top:8px;margin:0;line-height:1.6">${esc(card.details)}</p>` : ''}
      </div>`
    }).join('')
    return `<h3>최종 판정 시나리오</h3>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px">${cardItems}</div>`
  }

  const agentSections = result.agents?.map((agent, i) => {
    const isVerdict = Number(agent.id) === 9
    const isImpact  = Number(agent.id) === 8
    const body = isVerdict && result.verdict_cards?.length
      ? verdictCardsHtml(result.verdict_cards)
      : isImpact && result.ticker_impacts?.length
      ? impactTableHtml(result.ticker_impacts)
      : isImpact && isLegacyScenario(result)
      ? `<p class="p">${LEGACY_IMPACT_NOTICE}</p>`
      : mdToHtml(agent.text ?? '')
    return `<div class="agent-card">
      <div class="agent-header">
        <span class="agent-badge">${i + 1}</span>
        <span class="agent-name">${agent.name}</span>
        ${agent.elapsed != null ? `<span class="agent-elapsed">${agent.elapsed.toFixed(1)}s</span>` : ''}
      </div>
      <div class="agent-body">${body}</div>
    </div>`
  }).join('') ?? ''

  return `<!DOCTYPE html><html><head><meta charset="UTF-8"><style>
    *{box-sizing:border-box;margin:0;padding:0}
    body{font-family:-apple-system,'Segoe UI',sans-serif;font-size:13px;color:#1f2937;background:#fff;line-height:1.7}
    .hdr{background:linear-gradient(135deg,#1e1b4b,#312e81);padding:24px 40px 20px;color:#fff}
    .hdr .brand{font-size:9px;letter-spacing:4px;color:#c4b5fd;font-weight:700;margin-bottom:6px}
    .hdr .title{font-size:20px;font-weight:900;line-height:1.3}
    .hdr .ev{font-size:11px;color:#a5b4fc;margin-top:6px;line-height:1.5}
    .body{padding:24px 40px}
    .ev-box{background:#f9fafb;border:1px solid #e5e7eb;border-left:4px solid #7c3aed;padding:12px 16px;margin-bottom:20px;border-radius:4px}
    .ev-box .lbl{font-size:10px;font-weight:700;color:#6b7280;letter-spacing:.1em;margin-bottom:4px}
    .ev-box .txt{color:#374151;font-size:13px;line-height:1.6}
    .sec-title{font-size:10px;font-weight:700;color:#6b7280;letter-spacing:.1em;margin-bottom:12px}
    .agent-card{border:1px solid #e5e7eb;border-radius:8px;margin-bottom:14px;overflow:hidden;page-break-inside:avoid}
    .agent-header{display:flex;align-items:center;gap:10px;padding:9px 16px;background:#f3f4f6;border-bottom:1px solid #e5e7eb}
    .agent-badge{width:22px;height:22px;border-radius:50%;background:#7c3aed;color:#fff;font-size:11px;font-weight:700;display:flex;align-items:center;justify-content:center;flex-shrink:0}
    .agent-name{font-weight:700;font-size:13px;color:#1f2937;flex:1}
    .agent-elapsed{font-size:11px;color:#9ca3af;font-family:monospace}
    .agent-body{padding:14px 18px;color:#374151}
    h1{font-size:15px;font-weight:700;color:#1e1b4b;margin:14px 0 5px;border-bottom:1px solid #e5e7eb;padding-bottom:3px}
    h2{font-size:14px;font-weight:700;color:#1e40af;margin:12px 0 5px;border-bottom:1px solid #f3f4f6;padding-bottom:2px}
    h3{font-size:13px;font-weight:700;color:#374151;margin:10px 0 4px}
    p.p{margin:5px 0;color:#374151}
    strong{color:#111827;font-weight:700}
    ul{padding-left:18px;margin:5px 0}
    li{margin:2px 0;color:#4b5563}
    hr{border:none;border-top:1px solid #e5e7eb;margin:10px 0}
    table{width:100%;border-collapse:collapse;font-size:12px;margin:10px 0;table-layout:fixed}
    th{background:#f3f4f6;color:#374151;border:1px solid #e5e7eb;padding:7px 10px;font-weight:600;text-align:left;word-break:keep-all}
    td{color:#4b5563;border:1px solid #e5e7eb;padding:6px 10px;word-break:break-word;line-height:1.5}
    tr:nth-child(even) td{background:#f9fafb}
    .footer{margin-top:20px;padding-top:10px;border-top:1px solid #e5e7eb;font-size:10px;color:#9ca3af;text-align:center}
  </style></head><body>
  <div class="hdr">
    <div class="brand">ZOOPZOOP</div>
    <div class="title">매크로 시나리오 분석${market ? ` · ${MARKETS[market].label}` : ''} · ${dateStr}</div>
    <div class="ev">${(result.event ?? '').replace(/</g, '&lt;').replace(/>/g, '&gt;').slice(0, 200)}</div>
  </div>
  <div class="body">
    <div class="ev-box">
      <div class="lbl">분석 이벤트</div>
      <div class="txt">${(result.event ?? '').replace(/</g, '&lt;').replace(/>/g, '&gt;')}</div>
    </div>
    <div class="sec-title">에이전트 분석 (${result.agents?.length ?? 0}개)</div>
    ${agentSections}
    <div class="footer">${DISCLAIMER_TEXT}<br/><br/>${AI_LABEL_SCENARIO}</div>
  </div>
  </body></html>`
}

// ── 메인 페이지 ───────────────────────────────────────────────────────────────

export default function MacroScenario() {
  const features = useFeatures()
  // 잠긴 뒤에도 이전에 고른 'sonnet' 이 저장돼 있을 수 있다.
  useEffect(() => {
    if (!features.deep_analysis_enabled) setModel(m => (m === 'sonnet' ? 'haiku' : m))
  }, [features.deep_analysis_enabled])
  // 시나리오 분석·과거 이력은 로그인이 필요하다. 예시 분석 결과는 만들지 않는다.
  const { isAuthed, requireLogin, modalEl } = useLoginPrompt()
  // PDF 의 액션 표도 화면 표와 같은 종목 표기(한국은 이름)를 쓴다.
  const pageMarket = useMarket()
  const pageNames = useTickerNames()
  // sessionStorage 에서 이전 상태 복원
  const [event,    setEvent]    = useState(() => marketSession.get(SK_EVENT)    || '')
  // 분석 대상 종목 — 쉼표로 구분해 직접 적는다. 비워 두면 종목별 영향
  // 섹션 없이 거시 분석만 나온다 (서버가 '지정된 종목 없음' 으로 받는다).
  const [tickersRaw, setTickersRaw] = useState(() => marketSession.get(SK_TICKERS) || '')
  // 기본은 '기본 분석'(haiku). 심층 분석은 토큰을 훨씬 많이 쓰므로 사용자가
  // 필요할 때 직접 고르게 한다.
  const [model,    setModel]    = useState(() => marketSession.get(SK_MODEL)    || 'haiku')
  const [mode,     setMode]     = useState(() => marketSession.get(SK_MODE)     || 'standard')

  const [result, setResult] = useState<MacroAnalysisResult | null>(() => {
    try {
      const s = marketSession.get(SK_RESULT)
      return s ? JSON.parse(s) : null
    } catch { return null }
  })

  // 새로고침 후 재개할 잡 ID (sessionStorage에서 복원)
  const [jobId, setJobId] = useState<string | null>(
    () => marketSession.get(SK_JOB_ID)
  )

  // 진행 바 상태
  const [progress,  setProgress]  = useState(0)
  const [elapsedMs, setElapsedMs] = useState(0)

  // PDF / 히스토리 상태
  const [pdfBusy,  setPdfBusy]  = useState(false)
  const [showHist, setShowHist] = useState(false)
  // 중단 결과 (lib/jobCancel.ts) — 조용히 처음 화면으로 돌아가면 멈췄는지 알 수 없다.
  const [cancelState, setCancelState] = useState<CancelOutcome | null>(null)

  const modesQ    = useQuery({ queryKey: ['macro-modes', pageMarket], queryFn: getMacroModes })
  // 이번 주 프리셋. 못 받으면(오류·로딩 중) 기본 8개를 그린다 — 프리셋은 입력 도우미라
  // 화면을 막지 않는다. 오류는 작은 문구로 알린다 (조용히 기본값으로 바꾸지 않는다, §2.3).
  const presetsQ  = useQuery({
    queryKey: ['macro-presets', pageMarket],
    queryFn:  getScenarioPresets,
    staleTime: 10 * 60_000,
    retry: 1,
  })
  // 분석 대상은 아래 `tickersRaw` 에 적은 종목이다. '포트폴리오에서 불러오기' 로 보유 종목을
  // 채울 수 있다 (운영자 결정 2026-11-30 — 보유 종목을 입력으로 쓰는 분석 허용).
  const histQ     = useQuery({
    queryKey: ['macro-report-history', pageMarket],
    queryFn:  getMacroReportHistory,
    staleTime: 60_000,
    enabled:  showHist && isAuthed,
  })

  const loadHistMut = useMutation({
    mutationFn: getMacroReportFile,
    onSuccess: (data) => {
      marketSession.set(SK_RESULT, JSON.stringify(data))
      setResult(data)
      setShowHist(false)
    },
  })

  // 입력 → 티커 목록 (lib/macroScenario.ts). 미국은 쉼표·공백·줄바꿈 구분 그대로.
  // 한국은 예시가 이름(`삼성전자, SK하이닉스`)이라 이름·6자리 코드를 여기서 티커로
  // 바꾼다 — 서버는 받은 문자열을 그대로 티커로 쓴다. 못 찾은 이름은 그대로 보내고
  // 입력칸 아래에 알린다 (ISSUES Q-15·Q-26: 예시가 코드 `005930.KS` 였다).
  // 목록에서 고르거나 보유 종목에서 불러온 이름 → 티커. 종목명 사전(pageNames)에 아직 없는
  // 이름도 고른 그대로 티커로 풀리게 사전에 덧붙인다. 시장마다 따로 (§2.1).
  const [extraNames, setExtraNames] = useState<Record<string, string>>({})
  useEffect(() => { setExtraNames({}) }, [pageMarket])
  const parseNames = useMemo(
    () => (Object.keys(extraNames).length ? { ...pageNames, ...extraNames } : pageNames),
    [pageNames, extraNames],
  )
  const parsedTickers = useMemo(
    () => parseScenarioTickers(tickersRaw, pageMarket, parseNames),
    [tickersRaw, pageMarket, parseNames],
  )
  const tickerList = parsedTickers.tickers
  const presetView = resolvePresets(presetsQ.data, pageMarket)
  const presets = presetView.presets
  const chosenPreset = presets.find(p => p.event === event) ?? null
  // 고른 프리셋의 자세한 문장·근거는 칸 아래에 펼친다 — 같은 프리셋을 다시 누르면 접는다.
  // 펼침 여부는 '고른 프리셋' 에서 파생한다: 입력란을 고쳐 프리셋과 달라지면 저절로 닫힌다.
  const [presetCollapsed, setPresetCollapsed] = useState(false)
  const presetDetail = chosenPreset && !presetCollapsed ? chosenPreset : null
  const onPresetClick = (p: { event: string }) => {
    if (p.event === event) { setPresetCollapsed(c => !c); return }
    setEvent(p.event)
    setPresetCollapsed(false)
  }

  // ── 분석 대상 칸의 자동완성 ──
  // 칸은 쉼표 목록 한 줄이고, 목록은 **마지막 조각**만 찾는다 (lib/macroScenario.currentToken).
  // 요청·판정은 다른 종목 칸과 같다 — `/api/portfolio/ticker-search`(시장별), 위아래·Enter 는
  // lib/suggestions.ts, 그리기는 SuggestionList (useTickerSearch 는 칸 하나에 종목 하나라
  // 목록 칸에는 그대로 못 쓴다).
  const tickerInputRef = useRef<HTMLInputElement>(null)
  const [sugItems, setSugItems] = useState<Suggestion[]>([])
  const [sugOpen, setSugOpen] = useState(false)
  const [sugHi, setSugHi] = useState(-1)
  const sugTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const sugSeq = useRef(0)
  useEffect(() => () => { if (sugTimer.current) clearTimeout(sugTimer.current) }, [])
  useEffect(() => {
    sugSeq.current++
    setSugItems([]); setSugOpen(false); setSugHi(-1)
  }, [pageMarket])

  // ── 포트폴리오에서 불러오기 (최적화 화면과 같은 동작) ──
  // 로그인하지 않았으면 로그인 창을 띄운다. 보유가 없으면 적어 둔 종목을 지우지 않고 알린다.
  const [loadingPortfolio, setLoadingPortfolio] = useState(false)
  const [portfolioNote, setPortfolioNote] = useState<{ kind: 'info' | 'error'; text: string } | null>(null)

  const onTickersChange = (v: string) => {
    setTickersRaw(v)
    setPortfolioNote(null)
    setSugOpen(true); setSugHi(-1)
    if (sugTimer.current) clearTimeout(sugTimer.current)
    const my = ++sugSeq.current
    const q = currentToken(v, pageMarket)
    if (!q) { setSugItems([]); return }
    sugTimer.current = setTimeout(() => {
      searchTickers(q)
        .then(r => { if (my === sugSeq.current) setSugItems(r) })
        .catch(() => { if (my === sugSeq.current) setSugItems([]) })
    }, 250)
  }
  const pickSuggestion = (s: Suggestion) => {
    sugSeq.current++
    if (sugTimer.current) clearTimeout(sugTimer.current)
    const label = selectionLabel(pageMarket, s.ticker, s.name)
    if (label !== s.ticker) setExtraNames(m => ({ ...m, [s.ticker]: label }))
    setTickersRaw(raw => replaceCurrentToken(raw, label, pageMarket))
    setSugItems([]); setSugOpen(false); setSugHi(-1)
    tickerInputRef.current?.focus()
  }
  const onTickersKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    // 한글 조합 중의 키는 IME 몫이다.
    if (e.nativeEvent.isComposing) return
    const listOpen = sugOpen && sugItems.length > 0
    if (listOpen && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      e.preventDefault()
      setSugHi(i => moveHighlight(i, e.key === 'ArrowDown' ? 1 : -1, sugItems.length))
    } else if (listOpen && e.key === 'Escape') {
      setSugOpen(false); setSugHi(-1)
    } else if (listOpen && e.key === 'Enter') {
      const pick = pickOnEnter(currentToken(tickersRaw, pageMarket), sugItems, sugHi)
      if (pick) { e.preventDefault(); pickSuggestion(pick) }
    }
  }

  const loadFromPortfolio = () => {
    if (!requireLogin()) return
    void (async () => {
      setLoadingPortfolio(true)
      setPortfolioNote(null)
      try {
        const holdings = await getHoldings()
        const r = holdingsToInput(holdings, pageMarket, pageNames)
        if (r.count > 0) {
          setExtraNames(m => ({ ...m, ...r.names }))
          setTickersRaw(r.text)
          setSugItems([]); setSugOpen(false)
          setPortfolioNote({ kind: 'info', text: `보유 종목 ${r.count}개를 불러왔습니다.` })
        } else {
          setPortfolioNote({ kind: 'info', text: '불러올 보유 종목이 없습니다.' })
        }
      } catch (e) {
        // 실패를 삼키면 '보유 없음' 과 구별되지 않는다 (§2.3).
        setPortfolioNote({ kind: 'error', text: stringDetail(e) || '보유 종목을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.' })
      } finally {
        setLoadingPortfolio(false)
      }
    })()
  }

  // POST가 응답 오기 전에 사용자가 중단을 눌렀는지 추적
  const wantCancelRef = useRef(false)

  // 잡 시작 뮤테이션 — 즉시 job_id 반환, 분석은 서버에서 계속 실행
  const startMut = useMutation({
    mutationFn: () => startMacroAnalysis({
      event,
      model,
      mode,
      // 보유 종목을 보내지 않는다. 예전에는 holdings 를 통째로 실어
      // 수량·평균단가까지 서버 프롬프트로 갔다 — 재산상황이 담긴
      // 개별 자문이 되는 경로였다. 지금은 입력한 티커만 보낸다.
      tickers: tickerList,
    }),
    onSuccess: ({ job_id }) => {
      if (wantCancelRef.current) {
        wantCancelRef.current = false
        // 시작 응답 전에 누른 중단. 실패를 삼키지 않는다 — 취소가 안 닿으면 분석이
        // 끝까지 돌아 과거 레포트에 남는데, 화면이 '중단됨' 이라 하면 거짓이다.
        cancelMacroJob(job_id).then(
          () => setCancelState('cancelled'),
          err => setCancelState(cancelErrorOutcome(err)),
        )
        marketSession.remove(SK_PENDING)
        marketSession.remove(SK_JOB_ID)
        return
      }
      marketSession.set(SK_JOB_ID,  job_id)
      marketSession.set(SK_PENDING, '1')
      setJobId(job_id)
    },
    onError: () => {
      wantCancelRef.current = false
      marketSession.remove(SK_PENDING)
      setProgress(0)
    },
  })

  // 잡 상태 폴링 — jobId 있는 동안 3초마다 서버에 질의
  const pollQ = useQuery({
    queryKey: ['macro-job', jobId],
    queryFn:  () => getMacroJob(jobId!),
    enabled:  !!jobId,
    refetchInterval: 3_000,
    refetchIntervalInBackground: true,
    staleTime: 0,
    retry: false,
  })

  // 잡 취소 뮤테이션 — 응답으로 상태를 정한다 (lib/jobCancel.ts).
  // 'cancelled'(예전 서버는 'pending') → 멈춤. 'done' → 취소가 닿기 전에 끝났으니
  // 결과를 받으러 한 번 더 조회한다. 요청 실패 → '확인 못 함' (계속 돌았을 수 있다).
  const clearJob = () => {
    marketSession.remove(SK_PENDING)
    marketSession.remove(SK_JOB_ID)
    setJobId(null)
    setProgress(0)
  }
  const cancelMut = useMutation({
    mutationFn: (id: string) => cancelMacroJob(id),
    onSuccess: (res) => {
      const o = cancelOutcome(res)
      if (o === 'finished') { pollQ.refetch(); return }
      clearJob()
      setCancelState(o)
    },
    onError: (err) => {
      clearJob()
      setCancelState(cancelErrorOutcome(err))
    },
  })

  // 분석 중단 핸들러
  const cancelAnalysis = () => {
    if (jobId) {
      cancelMut.mutate(jobId)
    } else if (startMut.isPending) {
      // POST 응답 오기 전: onSuccess에서 처리하도록 플래그 세팅
      wantCancelRef.current = true
      marketSession.remove(SK_PENDING)
      marketSession.remove(SK_JOB_ID)
      setProgress(0)
    }
  }

  // 폴링 결과 처리
  useEffect(() => {
    if (!pollQ.data) return
    if (pollQ.data.status === 'done' && pollQ.data.result) {
      const r = pollQ.data.result as MacroAnalysisResult
      marketSession.set(SK_RESULT, JSON.stringify(r))
      marketSession.remove(SK_PENDING)
      marketSession.remove(SK_JOB_ID)
      setResult(r)
      setProgress(100)
      setJobId(null)
      histQ.refetch()
    } else if (pollQ.data.status === 'error' || pollQ.data.status === 'cancelled') {
      if (pollQ.data.status === 'cancelled') setCancelState('cancelled')
      marketSession.remove(SK_PENDING)
      marketSession.remove(SK_JOB_ID)
      setProgress(0)
      setJobId(null)
    }
  }, [pollQ.data]) // eslint-disable-line react-hooks/exhaustive-deps

  // 폴링 중 서버 재시작 등으로 404 → 잡 소실 처리
  useEffect(() => {
    if (!pollQ.isError) return
    marketSession.remove(SK_PENDING)
    marketSession.remove(SK_JOB_ID)
    setJobId(null)
    setProgress(0)
  }, [pollQ.isError])

  const displayResult: MacroAnalysisResult | null = result
  const isRunning = startMut.isPending || (!!jobId && !result)

  // 새로고침 후 복원: SK_PENDING=1이지만 SK_JOB_ID가 없으면 POST가 응답 전에 새로고침된 것
  // → 잡을 다시 시작해 폴링이 재개되도록 한다 (빠름 모드 새로고침 버그 수정)
  const autoStartedRef = useRef(false)
  useEffect(() => {
    if (autoStartedRef.current) return
    const hasPending = marketSession.get(SK_PENDING) === '1'
    const hasJobId   = !!marketSession.get(SK_JOB_ID)
    if (hasPending && !hasJobId && event.trim()) {
      autoStartedRef.current = true
      startMut.mutate()
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // 진행 바 타이머
  useEffect(() => {
    if (!isRunning) return
    const startMs = parseInt(marketSession.get(SK_START) || String(Date.now()), 10)
    const maxMs   = MODE_MAX_MS[mode] ?? 65_000
    const tick = () => {
      const ms = Date.now() - startMs
      setElapsedMs(ms)
      setProgress(Math.min(95, (ms / maxMs) * 100))
    }
    tick()
    const id = setInterval(tick, 400)
    return () => clearInterval(id)
  }, [isRunning, mode])

  // 분석 시작 핸들러
  const startAnalysis = () => {
    marketSession.set(SK_EVENT,    event)
    marketSession.set(SK_TICKERS,  tickersRaw)
    marketSession.set(SK_MODEL,    model)
    marketSession.set(SK_MODE,     mode)
    marketSession.set(SK_START,   String(Date.now()))
    marketSession.set(SK_PENDING, '1')   // POST 응답 전 새로고침 대비 — 즉시 세팅
    marketSession.remove(SK_RESULT)
    marketSession.remove(SK_JOB_ID)
    wantCancelRef.current = false
    setCancelState(null)
    setResult(null)
    setJobId(null)
    setProgress(0)
    setElapsedMs(0)
    startMut.mutate()
  }

  // PDF 다운로드 — 결과 데이터로 라이트모드 HTML을 직접 빌드 후 캡처
  const downloadPDF = async () => {
    if (!displayResult) return
    setPdfBusy(true)
    try {
      const [jspdfMod, h2cMod] = await Promise.all([import('jspdf'), import('html2canvas')])
      const JsPDF       = (jspdfMod as any).jsPDF ?? (jspdfMod as any).default
      const html2canvas = (h2cMod as any).default ?? h2cMod

      const dateStr = new Date().toLocaleDateString('ko-KR', { year: 'numeric', month: 'long', day: 'numeric' })
      const htmlContent = buildPdfHtml(
        displayResult, dateStr,
        t => displayTicker(t, pageNames),
        pageMarket === 'KR' ? '종목' : '티커',
        pageMarket,
      )

      const container = document.createElement('div')
      container.style.cssText = 'position:fixed;top:0;left:-9999px;width:900px;background:#fff;z-index:-9999;pointer-events:none'
      container.innerHTML = htmlContent
      document.body.appendChild(container)

      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))

      const canvas = await html2canvas(container, {
        scale: 2, backgroundColor: '#ffffff', useCORS: true, logging: false, windowWidth: 900,
      })
      document.body.removeChild(container)

      const pdf     = new JsPDF('p', 'mm', 'a4')
      const pageW   = pdf.internal.pageSize.getWidth()
      const pageH   = pdf.internal.pageSize.getHeight()
      const pxPerMm = canvas.width / pageW
      const slicePx = pageH * pxPerMm

      let srcY = 0, page = 0
      while (srcY < canvas.height) {
        const rowH  = Math.min(slicePx, canvas.height - srcY)
        const slice = document.createElement('canvas')
        slice.width  = canvas.width
        slice.height = rowH
        slice.getContext('2d')!.drawImage(canvas, 0, srcY, canvas.width, rowH, 0, 0, canvas.width, rowH)
        if (page > 0) pdf.addPage()
        pdf.addImage(slice.toDataURL('image/jpeg', 0.92), 'JPEG', 0, 0, pageW, rowH / pxPerMm)
        srcY += rowH
        page++
      }
      // 파일 이름에 시장을 넣는다 — 미·한 시나리오가 같은 `macro_scenario_<날짜>.pdf` 였다
      // (ISSUES Q-26). 날짜는 로컬 (toISOString 은 UTC 라 한국 오전에는 어제가 된다).
      pdf.save(pdfFileName('macro_scenario', pageMarket, localDateStamp()))
    } catch (e) {
      console.error('PDF 생성 실패:', e)
    } finally {
      setPdfBusy(false)
    }
  }

  const modes  = Object.keys(modesQ.data?.modes ?? { fast: [], standard: [], full: [] })

  return (
    // max-md:break-keep — 휴대폰에서 한국어가 낱말 중간('분석합니/다')에서 끊겼다.
    // word-break 는 상속되므로 이 화면 전체(설명·본문 마크다운·모달)에 걸린다 (모바일 감사 LM-5).
    <div className="p-5 space-y-4 max-w-full max-md:break-keep">
      {modalEl}

      {/* 히스토리 모달 */}
      {showHist && (
        // p-4: 휴대폰에서 패널이 화면 가장자리에 붙지 않게 (데스크탑은 max-w-lg 라 차이 없음).
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4" onClick={() => setShowHist(false)}>
          <div className="bg-[#0a1628] border border-[#1e2d40] rounded-xl w-full max-w-lg max-h-[70vh] flex flex-col" onClick={e => e.stopPropagation()}>
            <div className="flex items-center justify-between px-4 py-3 border-b border-[#1e2d40]">
              <span className="text-sm font-bold text-[#e2e8f0]">저장된 레포트</span>
              <button onClick={() => setShowHist(false)} aria-label="닫기"
                className="text-[#64748b] hover:text-[#e2e8f0] max-md:w-10 max-md:h-10 max-md:-my-2 max-md:-mr-2">
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="overflow-y-auto flex-1 divide-y divide-[#1e2d40]">
              {histQ.isLoading && <p className="text-center text-[#64748b] py-8 text-sm">로딩 중...</p>}
              {/* 조회 실패와 "저장된 게 없음" 을 구분한다 (AI 리서치 이력과 같은 규칙) —
                  예전에는 실패하면 목록 자리가 그냥 비었다. */}
              {histQ.isError && (
                <p className="text-center text-[#ef4444] py-8 text-sm">
                  {stringDetail(histQ.error) || '레포트 목록을 불러오지 못했습니다.'}
                </p>
              )}
              {histQ.data?.length === 0 && <p className="text-center text-[#64748b] py-8 text-sm">저장된 레포트 없음</p>}
              {histQ.data?.map(r => {
                // 제목: 서버 title → 이벤트 → 파일명 풀이. 모드는 한글 (예전엔 'fast'/'standard').
                const row = r as typeof r & { title?: string | null }
                const title = row.title?.trim() || r.event || prettyReportName(r.name)
                const modeText = macroModeLabel(r.mode)
                const when = r.created_at ? new Date(r.created_at).toLocaleString('ko-KR') : ''
                return (
                <button
                  key={r.name}
                  onClick={() => loadHistMut.mutate(r.name)}
                  disabled={loadHistMut.isPending}
                  className="w-full text-left px-4 py-3 hover:bg-[#0f172a] transition-colors"
                >
                  {/* 휴대폰은 두 줄까지 — 한 줄로 자르면 비슷한 시나리오를 구별할 수 없다. */}
                  <div className="text-xs font-medium text-[#e2e8f0] truncate max-md:whitespace-normal max-md:line-clamp-2">{title}</div>
                  <div className="text-[10px] text-[#475569] mt-0.5">
                    {[when, modeText && `${modeText} 모드`].filter(Boolean).join(' · ')}
                  </div>
                </button>
              )})}
            </div>
          </div>
        </div>
      )}

      {/* 헤더 */}
      <div className="flex items-center justify-between gap-2">
        <div>
          <h1 className="text-base font-bold text-[#e2e8f0]">매크로 시나리오 분석</h1>
          <p className="text-[11px] text-[#4a5568]">발생하지 않았거나 발생할 시나리오를 입력하면 시뮬레이션 결과를 제공합니다.</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => requireLogin(() => setShowHist(true))}
            disabled={isRunning}
            title={isAuthed ? '저장된 분석 보기' : '로그인 후 사용 가능합니다'}
            className="flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] border border-[#1e2d40] text-[#64748b] hover:text-[#e2e8f0] hover:border-[#10b981]/40 rounded transition-colors disabled:opacity-40 disabled:cursor-not-allowed max-md:!items-center max-md:!min-h-[40px]"
          >
            {isAuthed ? <History className="w-3.5 h-3.5" /> : <Lock className="w-3.5 h-3.5" />}
            과거 레포트
          </button>
          {displayResult && !isRunning && (
            <button
              onClick={downloadPDF}
              disabled={pdfBusy}
              className={cn(
                'flex items-center gap-1.5 px-2.5 py-1.5 text-[11px] rounded font-bold transition-colors max-md:!items-center max-md:!min-h-[40px]',
                pdfBusy
                  ? 'border border-[#1e2d40] text-[#64748b] opacity-50 cursor-not-allowed'
                  : 'border border-[#059669]/50 bg-[#059669]/10 text-[#34d399] hover:bg-[#059669]/20'
              )}
            >
              {pdfBusy
                ? <span className="w-3.5 h-3.5 border-2 border-[#059669] border-t-transparent rounded-full animate-spin" />
                : <Download className="w-3.5 h-3.5" />
              }
              PDF
            </button>
          )}
        </div>
      </div>

      {/* 프리셋 시나리오 */}
      <div className="bg-[#060b14] border border-[#1e2d40] rounded-lg p-3" data-testid="scenario-presets"
        data-preset-source={presetView.source}>
        <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-0.5 mb-2">
          <div className="text-[10px] text-[#4a5568] font-bold tracking-wider">프리셋 시나리오</div>
          {/* 매주 만든 세트면 '12월 1주차 주요 예상 시나리오', 기본 8개면 주차 없이. */}
          <div data-testid="preset-week" className="text-[10px] text-[#64748b]"
            title={presetView.weekNote && presetsQ.data?.generated_at ? `생성 ${presetsQ.data.generated_at}` : undefined}>
            {presetView.weekNote ?? '주요 예상 시나리오'}
          </div>
          {presetsQ.isError && (
            <div className="text-[10px] text-[#64748b]">이번 주 프리셋을 불러오지 못해 기본 프리셋을 보여 줍니다.</div>
          )}
        </div>
        {/* 칸에는 제목만. 고르면 자세한 문장·근거를 아래에 펼친다 (운영자 요청 2026-12-02).
            고른 칸은 채움색 없이 실선 테두리·굵은 글씨로만 표시한다. */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
          {presets.map(p => {
            const selected = event === p.event
            return (
              <button key={p.label} type="button" onClick={() => onPresetClick(p)} disabled={isRunning}
                title={p.description}
                aria-pressed={selected}
                aria-expanded={selected && !presetCollapsed}
                aria-controls="preset-detail"
                data-testid="preset-chip"
                className={cn(
                  'min-w-0 text-left px-2.5 py-2 rounded-md border transition-colors text-xs leading-snug break-keep [overflow-wrap:anywhere] disabled:opacity-40 disabled:cursor-not-allowed',
                  selected
                    ? 'border-[#10b981] text-[#e2e8f0] font-semibold'
                    : 'border-[#1e2d40] text-[#94a3b8] font-medium hover:border-[#10b981]/40 hover:text-[#cbd5e1]'
                )}>
                {p.label}
              </button>
            )
          })}
        </div>
        <div id="preset-detail" data-testid="preset-detail" aria-live="polite">
          {presetDetail && (
            <div className="mt-2.5 pt-2.5 border-t border-[#1e2d40] space-y-1.5">
              <div className="text-xs font-semibold text-[#e2e8f0]">{presetDetail.label}</div>
              {presetDetail.description && (
                <p className="text-[11px] text-[#94a3b8] leading-relaxed">{presetDetail.description}</p>
              )}
              <p data-testid="preset-prompt" className="text-xs text-[#cbd5e1] leading-relaxed">{presetDetail.event}</p>
              {/* 매주 만든 프리셋이면 그 근거 사건을 적는다 — 무엇에 기대 만든 가정인지. */}
              {presetDetail.basis && (
                <div data-testid="preset-basis" className="text-[10px] text-[#64748b] leading-relaxed">
                  근거: {presetDetail.basis}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* 이벤트 입력 */}
      <div className="bg-[#060b14] border border-[#1e2d40] rounded-lg p-3 space-y-3">
        <textarea
          value={event} onChange={e => setEvent(e.target.value)} rows={3}
          readOnly={isRunning}
          placeholder="매크로 이벤트를 직접 입력하거나 위 프리셋을 선택하세요..."
          className={cn(
            'w-full bg-[#0b0f1a] border border-[#1e2d40] rounded px-3 py-2 text-sm text-[#e2e8f0] focus:outline-none focus:border-[#10b981] resize-none placeholder-[#374151]',
            isRunning && 'opacity-50 cursor-not-allowed',
          )}
        />
        {/* 분석 대상 종목 — 직접 입력(자동완성) 또는 '포트폴리오에서 불러오기'. */}
        <div>
          <div className="flex items-center justify-between gap-2 mb-1.5">
            <div className="text-[10px] text-[#4a5568] font-bold tracking-wider">
              분석 대상 종목 <span className="font-normal text-[#374151]">(선택 · 쉼표로 구분)</span>
            </div>
            <button onClick={loadFromPortfolio} disabled={loadingPortfolio || isRunning}
              data-testid="load-portfolio"
              title={isAuthed ? '내 보유 종목을 불러옵니다' : '로그인 후 사용 가능합니다'}
              className="text-[11px] text-[#10b981] hover:text-[#34d399] flex flex-nowrap items-center gap-1 whitespace-nowrap disabled:opacity-50 min-h-[40px] -my-2 px-2 -mr-2 md:min-h-0 md:my-0 md:px-0 md:mr-0">
              {loadingPortfolio
                ? <LoadingSpinner size="sm" />
                : isAuthed ? <Download className="w-3 h-3" /> : <Lock className="w-3 h-3" />}
              포트폴리오에서 불러오기
              {!isAuthed && <span className="text-[10px] text-[#4a5568]">· 로그인 필요</span>}
            </button>
          </div>
          <input
            ref={tickerInputRef}
            value={tickersRaw}
            onChange={e => onTickersChange(e.target.value)}
            onKeyDown={onTickersKeyDown}
            onFocus={() => setSugOpen(true)}
            // 목록 클릭(mouseup)이 먼저 처리되도록 닫기를 조금 늦춘다 (SuggestionList 주석).
            onBlur={() => setTimeout(() => { setSugOpen(false); setSugHi(-1) }, 150)}
            readOnly={isRunning}
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            autoCapitalize={pageMarket === 'US' ? 'characters' : 'off'}
            data-testid="scenario-tickers"
            placeholder={pageMarket === 'KR' ? '예: 삼성전자, SK하이닉스' : '예: AAPL, MSFT, NVDA'}
            className={cn(
              'w-full bg-[#0b0f1a] border border-[#1e2d40] rounded px-3 py-2 text-sm text-[#e2e8f0] focus:outline-none focus:border-[#10b981] placeholder-[#374151]',
              isRunning && 'opacity-50 cursor-not-allowed',
            )}
          />
          <SuggestionList
            anchorRef={tickerInputRef}
            open={sugOpen && !isRunning}
            items={sugItems}
            highlighted={sugHi}
            onPick={pickSuggestion}
          />
          {portfolioNote && (
            <div data-testid="portfolio-note"
              className={cn('text-[10px] mt-1', portfolioNote.kind === 'error' ? 'text-[#ef4444]' : 'text-[#94a3b8]')}>
              {portfolioNote.text}
            </div>
          )}
          {parsedTickers.unresolved.length > 0 && (
            <div data-testid="unresolved-tickers" className="text-[10px] text-[#fbbf24] mt-1">
              {Object.keys(pageNames).length === 0
                ? '종목 이름 목록을 불러오는 중입니다…'
                : `종목을 찾지 못했습니다: ${parsedTickers.unresolved.join(', ')} — 정확한 종목명이나 6자리 코드를 입력하세요. 찾지 못한 이름은 입력한 그대로 분석에 보냅니다.`}
            </div>
          )}
          <div className="text-[10px] text-[#374151] mt-1">
            입력한 종목에 이 이벤트가 어떤 영향을 주는지 분석합니다. 입력한 종목만 분석에 보냅니다.
          </div>
        </div>

        {/* 휴대폰: 모드 3칸 한 줄 + 고른 모드의 설명은 그 아래 한 줄, 등급 2칸 한 줄,
            실행 버튼은 자기 줄 전체. 예전에는 모드가 2+1 로 접히고(전체만 한 줄 통째) 설명이
            낱말 중간에서 끊겼으며, 등급 버튼은 내용 폭이라 위아래 줄이 어긋났다 (모바일 감사 LM-8).
            md 이상은 예전 그대로 (option-row flex). grid-cols-3 대신 임의값을 쓰는 이유:
            mobile.css 가 ~380px 에서 .grid-cols-3 을 1열로 내린다. */}
        <div className="flex flex-wrap gap-4 items-end">
          <div className="w-full md:w-auto">
            <div className="text-[10px] text-[#4a5568] font-bold tracking-wider mb-1.5">분석 모드</div>
            <div className="option-row grid grid-cols-[repeat(3,minmax(0,1fr))] gap-2 md:flex">
              {modes.map(m => (
                <button key={m} onClick={() => setMode(m)} disabled={isRunning}
                  className={cn(
                    'px-3 py-1.5 text-left rounded font-medium transition-colors min-w-[90px] disabled:opacity-40 disabled:cursor-not-allowed max-md:text-center max-md:!min-h-[40px]',
                    mode === m ? 'bg-[#10b981] text-white' : 'bg-[#0b0f1a] border border-[#1e2d40] text-[#64748b] hover:text-[#e2e8f0]'
                  )}>
                  <div className="text-[11px] font-bold">{MODE_LABELS[m] ?? m}</div>
                  <div className={cn('hidden md:block text-[9px] mt-0.5 leading-tight', mode === m ? 'text-emerald-200' : 'text-[#475569]')}>
                    {MODE_DESCRIPTIONS[m]}
                  </div>
                </button>
              ))}
            </div>
            <div data-testid="mode-description" className="md:hidden mt-1.5 text-xs text-[#64748b] leading-snug">
              {MODE_LABELS[mode] ?? mode} — {MODE_DESCRIPTIONS[mode] ?? ''}
            </div>
          </div>
          {/* 분석 등급 */}
          <div className="w-full md:w-auto">
            <div className="text-[10px] text-[#4a5568] font-bold tracking-wider mb-1.5">분석 등급</div>
            <div className="option-row grid grid-cols-2 gap-2 md:flex">
              {([['haiku', '기본 분석', '빠른 분석'], ['sonnet', '심층 분석', '정밀 분석']] as const).map(([m, label, desc]) => {
                // 관리자가 심층 분석을 잠그면 고를 수 없다 (서버도 동일하게 막는다).
                const locked = m === 'sonnet' && !features.deep_analysis_enabled
                const limited = m === 'sonnet' && !locked && features.deep_analysis_daily_limit
                return (
                <button key={m} onClick={() => setModel(m)} disabled={isRunning || locked}
                  title={locked ? '심층 분석은 현재 사용할 수 없습니다' : undefined}
                  className={cn(
                    'px-3 py-1.5 text-left rounded font-medium transition-colors min-w-[90px] disabled:opacity-40 disabled:cursor-not-allowed max-md:!min-h-[40px]',
                    model === m ? 'bg-[#10b981] text-white' : 'bg-[#0b0f1a] border border-[#1e2d40] text-[#64748b] hover:text-[#e2e8f0]'
                  )}>
                  <div className="text-[11px] font-bold whitespace-nowrap">{label}</div>
                  <div className={cn('text-xs md:text-[9px] mt-0.5 leading-tight', model === m ? 'text-emerald-200' : 'text-[#475569]')}>
                    {locked ? '사용 불가' : limited ? '하루 1회 · ' + desc : desc}
                  </div>
                </button>
              )})}
            </div>
          </div>
          <div className="flex items-center gap-2 ml-auto w-full md:w-auto">
            {isRunning && (
              <button
                onClick={cancelAnalysis}
                disabled={cancelMut.isPending}
                className="flex items-center justify-center gap-1.5 px-3 py-2 bg-[#ef4444]/10 hover:bg-[#ef4444]/20 border border-[#ef4444]/40 text-[#f87171] text-sm font-bold rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed max-md:flex-1 max-md:!items-center max-md:!min-h-[44px]"
              >
                <Square className="w-3 h-3 fill-current" />
                중단
              </button>
            )}
            <button
              onClick={() => requireLogin(startAnalysis)}
              disabled={isRunning || !event.trim()}
              className="flex items-center justify-center gap-1.5 px-4 py-2 bg-[#10b981] hover:bg-[#059669] disabled:opacity-50 text-white text-sm font-bold rounded transition-colors max-md:flex-1 max-md:!items-center max-md:!min-h-[44px]"
            >
              {isAuthed ? <Play className="w-3.5 h-3.5" /> : <Lock className="w-3.5 h-3.5" />}
              {isRunning ? '분석 중...' : '분석 실행'}
            </button>
          </div>
        </div>
        {/* 시작 요청의 거절 사유는 서버가 사용자용 문장으로 싣는다(400 이벤트 없음 ·
            429 심층 분석 하루 1회 · AI 기능 중지). "다시 시도해주세요" 만 보여 주면
            다시 해도 안 되는 상황을 설명하지 못한다 — AI 리서치 화면과 같은 규칙이다.
            잡 실행 중 실패(pollQ 의 error)는 서버가 내부 예외 문자열(str(exc))을 싣으므로
            그대로 보여 주지 않고 기존 문구를 쓴다. */}
        {(startMut.isError || pollQ.data?.status === 'error') && (
          <ErrorMessage
            message={(startMut.isError && stringDetail(startMut.error)) || '분석 실패. 다시 시도해주세요.'}
            retry={startAnalysis} />
        )}
        {!isRunning && !displayResult && cancelNote(cancelState, '분석') && (
          <div data-testid="cancel-note" className={cn('text-[10px]', cancelState === 'unconfirmed' ? 'text-[#fbbf24]' : 'text-[#94a3b8]')}>
            {cancelNote(cancelState, '분석')}
          </div>
        )}
      </div>

      {/* 진행 바 + 금융 용어 캐러셀 (분석 중이고 아직 결과 없을 때만) */}
      {isRunning && !displayResult && (
        <div className="space-y-2">
          <ProgressBar progress={progress} elapsedMs={elapsedMs} mode={mode} />
          <FinancialTips />
        </div>
      )}

      {/* 결과 — displayResult가 세팅되는 즉시 표시 */}
      {displayResult && (
        <div className="space-y-4">

          <div className="bg-[#060b14] border border-[#1e2d40] rounded-lg p-3">
            <div className="text-[10px] text-[#4a5568] font-bold tracking-wider mb-1.5">분석 이벤트</div>
            <p className="text-sm text-[#cbd5e1] leading-relaxed">{displayResult.event}</p>
          </div>

          {displayResult.agents && displayResult.agents.length > 0 && (
            <div>
              <div className="text-[10px] text-[#4a5568] font-bold tracking-wider mb-2">
                에이전트 분석 ({displayResult.agents.length}개)
              </div>
              <div className="space-y-1.5">
                {displayResult.agents.map((agent, i) => (
                  <AgentCard
                    key={agent.id ?? i}
                    agent={agent}
                    index={i}
                    tickerImpacts={displayResult.ticker_impacts}
                    verdictCards={displayResult.verdict_cards}
                    legacyImpact={isLegacyScenario(displayResult)}
                  />
                ))}
              </div>
            </div>
          )}

          {/* 결과의 맨 끝 — 에이전트 분석은 전부 LLM 이 쓴다. */}
          <AiGeneratedNote text={AI_LABEL_SCENARIO} className="pt-2 border-t border-[#1e2d40]" />
        </div>
      )}

      <style>{`
        .macro-md { color: #cbd5e1; font-size: 14px; line-height: 1.75; }
        .macro-md h1, .macro-md h2 {
          color: #f1f5f9; font-size: 15px; font-weight: 700;
          margin: 14px 0 6px; border-bottom: 1px solid #1e2d40; padding-bottom: 4px;
        }
        .macro-md h3 { color: #e2e8f0; font-size: 14px; font-weight: 600; margin: 10px 0 4px; }
        .macro-md strong, .macro-md b { color: #f1f5f9; font-weight: 700; }
        .macro-md p { margin: 6px 0; }
        .macro-md ul, .macro-md ol { padding-left: 20px; margin: 6px 0; }
        .macro-md li { margin: 3px 0; color: #cbd5e1; }
        .macro-md table {
          width: 100%; border-collapse: collapse; font-size: 13px; margin: 10px 0;
          display: block; overflow-x: auto;
        }
        .macro-md thead { background: #0a1628; }
        .macro-md th {
          color: #94a3b8; border-bottom: 1px solid #1e2d40; padding: 8px 10px;
          text-align: left; font-weight: 700; white-space: nowrap;
        }
        .macro-md td { color: #e2e8f0; padding: 7px 10px; border-bottom: 1px solid #0f172a; font-size: 13px; }
        .macro-md tr:hover td { background: #0a1628; }
        .macro-md code { background: #0f172a; color: #10b981; padding: 2px 5px; border-radius: 3px; font-size: 12px; }
        .macro-md blockquote { border-left: 3px solid #10b981; padding-left: 10px; color: #94a3b8; margin: 6px 0; }
        .macro-md hr { border-color: #1e2d40; margin: 12px 0; }
        /* 휴대폰: 3열 이상 표는 카드로 바뀐다 (lib/MarkdownTable.tsx). 남은 2열 표는
           머리글이 nowrap 으로 폭을 다 가져가 첫 열이 31px 로 눌리고 '기준금리' 가 한 글자씩
           쌓였다 (모바일 감사 LM-3). 낱말 단위로만 접고, 첫 열에 최소 폭을 준다.
           overflow-wrap 은 break-word — anywhere 는 최소 폭 계산까지 줄여 같은 일이 난다. */
        @media (max-width: 767px) {
          .macro-md th, .macro-md td { word-break: keep-all; overflow-wrap: break-word; }
          .macro-md th { white-space: normal; }
          .macro-md td:first-child { min-width: 5.5em; }
        }
      `}</style>
    </div>
  )
}
