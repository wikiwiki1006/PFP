/**
 * 리포트 마크다운 → 순서 있는 섹션 목록.
 *
 * 백엔드 `report_writer.section_list` 와 **같은 규칙**이다 (둘을 같이 고친다).
 *
 * 화면은 서버가 준 `sections` 객체를 쓰지 않는다. 그 객체는 jobs.result(JSONB)에
 * 저장되면서 Postgres 가 키를 길이순으로 다시 정렬해, 리포트가 viii, vi, vii …
 * 순으로 그려졌다 (ISSUES Q-20). 원문(`raw`)에서 순서대로 다시 읽으면 예전에
 * 저장된 리포트도 바로잡힌다.
 *
 * 규칙: 첫 `##` 앞은 제목 블록이라 섹션이 아니다. 섹션 안의 `# ` 줄은 **제목 블록의
 * `# ` 줄이 다시 나온 것만** 버린다 (본문의 `# 소제목` 은 남긴다). ``` 코드블록 안은 전부
 * 본문이다. `## HEADER…` 는 키 `header`. 로마 숫자도 HEADER 도 아닌 제목인데 본문이
 * 짧으면(구분선 제외 40자 미만, **코드 포인트**로 센다 — 파이썬 len 과 같게) 제목 조각으로
 * 보고 버린다 — 심층 리포트 두 번째 묶음의 `## 기업분석 보고서 (섹션 VI–X)`, 산업 리포트의
 * 제목 줄이 섹션이 됐었다. 같은 키가 또 나오면 본문을 잇는다.
 */
export type Section = [key: string, body: string]

const HEAD_RE = /^(HEADER\b|[IVX]+\.\s)/i
const HEADER_RE = /^HEADER\b/i
const FRAGMENT_MAX = 40

export function parseSectionList(raw: string | null | undefined): Section[] {
  const out = new Map<string, string>()
  const titles = new Set<string>()
  let cur: string | null = null
  let buf: string[] = []
  let fenced = false

  const flush = () => {
    if (cur == null) return
    const body = buf.filter(l => l.trim() !== '---').join('\n').trim()
    if (!HEAD_RE.test(cur) && Array.from(body).length < FRAGMENT_MAX) return
    const key = HEADER_RE.test(cur) ? 'header' : cur.replace(/ /g, '_')
    const prev = out.get(key)
    out.set(key, prev != null ? `${prev}\n\n${body}`.trim() : body)
  }

  for (const line of (raw ?? '').replace(/\r\n?/g, '\n').split('\n')) {
    if (line.trimStart().startsWith('```')) fenced = !fenced
    if (!fenced && line.startsWith('## ')) {
      flush()
      cur = line.slice(3).trim()
      buf = []
    } else if (!fenced && line.startsWith('# ') && (cur == null || titles.has(line.trim()))) {
      titles.add(line.trim())          // 제목 블록 · 두 번째 묶음의 같은 제목
    } else if (cur != null) {
      buf.push(line)
    }
  }
  flush()
  return [...out]
}

/** 화면용 섹션 제목: 키의 `_` 를 공백으로. */
export function sectionTitle(key: string): string {
  return key.replace(/_/g, ' ')
}

/** 표의 머리 행 첫 칸 — 지표가 아니다. */
const TABLE_HEAD_RE = /^(항목|구분|지표|라벨|metric|key|label|item)$/i
/** 라벨이 이보다 길면 지표가 아니라 문장이다 ("참고: 본 리포트는 …"). */
const LABEL_MAX = 24

/**
 * HEADER 본문 → 지표 [라벨, 값]. 코드펜스 줄은 건너뛰고, 값 끝의 근거 표시
 * (`[A]` 실측 · `[E]` 추정)는 카드에서 뗀다.
 *
 * 프롬프트는 `라벨: 값` 줄을 요구하지만(종목: 투자의견·현재주가·… / 산업: 의견·12M수익률·
 * Bull·Bear), 모델이 목록(`- **의견**: OVERWEIGHT`)이나 표(`| 의견 | OVERWEIGHT |`)로
 * 쓰는 일이 있다 — 그러면 카드가 통째로 비었다 (ISSUES Q-21). 세 모양을 다 읽는다.
 * 이 함수는 화면 카드 전용이라 백엔드 짝이 없다 (section_list 와 무관).
 */
export function headerMetrics(header: string): Array<[string, string]> {
  const out: Array<[string, string]> = []
  const clean = (s: string) => s.replace(/\*/g, '').trim()
  const push = (label: string, value: string) => {
    const l = clean(label)
    const v = clean(value).replace(/\s*\[(A|E|A\/E)\]\s*$/g, '').trim()
    if (l && v && l.length <= LABEL_MAX) out.push([l, v])
  }
  for (const raw of header.split('\n')) {
    const line = raw.trim()
    if (line.startsWith('```')) continue
    if (line.startsWith('|')) {
      const cells = line.replace(/^\|/, '').replace(/\|$/, '').split('|').map(clean)
      if (cells.length < 2) continue
      if (cells.every(c => c === '' || /^:?-{2,}:?$/.test(c))) continue   // 구분선
      if (TABLE_HEAD_RE.test(cells[0])) continue                         // 머리 행
      push(cells[0], cells[1])
      continue
    }
    const body = line.replace(/^[-*•·]\s+/, '')
    const i = body.indexOf(':')
    if (i < 0) continue
    push(body.slice(0, i), body.slice(i + 1))
  }
  return out
}
