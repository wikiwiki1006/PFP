/**
 * 기준일 표지의 문구 — 순수 함수 (화면: `AsOfBadge.tsx` · `TradeSignalsPanel.tsx` ·
 * `TickerDetailModal.tsx`, 단위 검사: `e2e/unit/asOfLabel.test.mjs`).
 *
 * 한국은 장 마감 뒤 몇 시간 동안 막 끝난 세션의 일봉이 없다. 그동안 국면·기술 차트·페어·
 * 신호 점수·종목 상세가 아무 표시 없이 전 세션에서 끝났고, 같은 화면의 상단 띠는 그 세션의
 * 공식 종가를 보였다 (ISSUES R-1·R-5, 2026-11-25: 코스피 국면이 11-23 4,708 에서 끝남 ·
 * 띠는 11-24 5,006 +6.32%). 서버가 주는 `as_of`·`behind`·`expected_as_of`
 * (`market_data.data_freshness`) 와 종목 상세의 `bars_refresh` 를 그대로 읽는다.
 *
 * **behind 가 null 이면 '모름'** 이다 — 최신이라고 말하지 않는다 (CLAUDE.md §2.3).
 */
import type { DataFreshness } from '@/types'

/** 'YYYY-MM-DD' → 'MM/DD'. 모양이 다르면 그대로, 없으면 빈 문자열. */
export function shortDay(d: string | null | undefined): string {
  if (!d) return ''
  const m = /^\d{4}-(\d{2})-(\d{2})/.exec(d)
  return m ? `${m[1]}/${m[2]}` : d
}

/** 패널 표지 문구와 설명(마우스 오버). as_of 가 없으면 null.
 *    behind=true   "11/23 종가 기준 · 11/24 세션 미반영" (behind: true — 화면이 주황으로)
 *    behind=false  "11/24 종가 기준"
 *    behind=null   "11/24 종가 기준" — 설명에 최신이라는 말을 넣지 않는다 */
export function asOfLabel(f: DataFreshness | null | undefined):
    { text: string; title: string; behind: boolean } | null {
  if (!f?.as_of) return null
  const base = `${shortDay(f.as_of)} 종가 기준`
  if (f.behind === true) {
    const exp = f.expected_as_of ? shortDay(f.expected_as_of) : null
    return {
      text: exp ? `${base} · ${exp} 세션 미반영` : base,
      title: `${f.as_of} 종가까지의 데이터입니다. 마지막으로 끝난 세션`
        + `${f.expected_as_of ? `(${f.expected_as_of})` : ''}의 일봉을 아직 받지 못했습니다 — 받는 대로 반영됩니다.`,
      behind: true,
    }
  }
  return {
    text: base,
    // '마지막으로 끝난 세션' 은 서버가 그 세션을 알고(expected_as_of) 비교했을 때만 쓴다.
    // 암호화폐·환율처럼 확정 세션이 없는 자산은 behind=false 지만 expected_as_of 가 없다 —
    // 그때 '끝난 세션' 이라고 하면 진행 중인 날의 봉을 종가처럼 말하게 된다.
    title: f.behind === false && f.expected_as_of
      ? `${f.as_of} 종가까지의 데이터입니다 (마지막으로 끝난 세션).`
      : `${f.as_of} 종가까지의 데이터입니다.`,
    behind: false,
  }
}

/** 종목 상세 응답의 `bars_refresh` 중 이 파일이 읽는 칸 (types `TickerDetail['bars_refresh']`). */
export interface BarsFreshness {
  behind?: boolean | null
  expected_date?: string | null
  price_as_of?: string | null
  stats_as_of?: string | null
  /** 퀀트·국면·패닉 점수의 기준일 */
  quant_as_of?: string | null
  /** 성과표(1W~5Y·52주 고저)의 기준일 */
  perf_as_of?: string | null
  /** 봉에서 빠진 확정 세션 — 그 뒤 봉은 있는데 그 세션만 없을 때도 있다 (야후 구멍) */
  missing_date?: string | null
  last_date?: string | null
}

/** 종목 상세의 계산값 하나가 화면의 최신과 다른 기준이면 무엇이 다른가.
 *    lag   그 값이 더 앞선 날(day) 종가까지로 계산됐다 — 막 끝난 세션의 봉이 없거나(behind),
 *          캐시된 본문의 값을 다시 계산하지 못했다 (예: 옛 본문의 퀀트 점수)
 *    hole  그 값은 최신 봉까지 계산됐지만 확정 세션 하나(day)가 빠진 채다 */
export interface DetailLag { kind: 'lag' | 'hole'; day: string; title: string }

/** `bars_refresh` 의 `key` 기준일이 최신과 다르면 {kind, day, title}. 같거나 모르면 null.
 *
 *  2026-11-25 (적대적 검토 rules-ui:5): 11-24 봉이 없는 동안 헤더는 11-24 공식 종가였고 위험 지표
 *  칸만 '11/23 종가 기준' 이라고 적었다. 같은 11-23 종가로 잰 성과표(1W·1M·YTD·52주)와 하단 바
 *  (퀀트·국면·패닉·VaR)는 아무 표시 없이 최신처럼 보였다. 그래서 칸마다 이 함수로 기준일을 적는다.
 *  `hole: false` — 구멍이 결과를 바꾸지 않는 값(성과표: 양 끝 종가만 쓴다)은 구멍 표지를 달지 않는다. */
export function detailLag(br: BarsFreshness | null | undefined,
                          key: 'stats_as_of' | 'quant_as_of' | 'perf_as_of',
                          opts: { hole?: boolean } = {}): DetailLag | null {
  if (!br) return null
  const day = br[key]
  if (!day) return null
  const exp = br.expected_date ?? null
  const behind = br.behind === true && exp != null
  const ref = behind ? exp : (br.last_date ?? null)
  if (ref && day < ref) {
    return {
      kind: 'lag', day,
      title: behind
        ? `마지막으로 끝난 세션(${exp})의 일봉을 아직 받지 못해 ${day} 종가까지로 계산했습니다.`
        : `${day} 종가까지로 계산한 값입니다 (차트의 마지막 봉은 ${br.last_date}).`,
    }
  }
  if ((opts.hole ?? true) && br.behind === true && br.missing_date && day > br.missing_date) {
    return {
      kind: 'hole', day: br.missing_date,
      title: `${br.missing_date} 세션의 일봉을 받지 못해 그 날을 빼고 ${day} 까지로 계산했습니다.`,
    }
  }
  return null
}

/** detailLag 를 한 줄로 — "변동성·RSI 는 11/23 종가 기준" / "… 11/24 세션을 빼고 계산". */
export function lagText(subject: string, l: DetailLag): string {
  return l.kind === 'lag'
    ? `${subject} ${shortDay(l.day)} 종가 기준`
    : `${subject} ${shortDay(l.day)} 세션을 빼고 계산`
}

/** 종목 상세 헤더의 현재가가 마지막 확정 세션의 값이 아니면 {text, title}. 최신이거나 모르면 null.
 *  서버가 그 세션의 공식 종가를 알면 헤더는 그 값이라(price_as_of = expected_date) 표지가 없다. */
export function headerStaleness(br: BarsFreshness | null | undefined): { text: string; title: string } | null {
  if (!br || br.behind !== true || !br.price_as_of) return null
  if (br.expected_date && br.price_as_of >= br.expected_date) return null
  return {
    text: `${shortDay(br.price_as_of)} 종가`,
    title: `${br.price_as_of} 종가입니다. 마지막으로 끝난 세션`
      + `${br.expected_date ? `(${br.expected_date})` : ''}의 시세를 아직 받지 못했습니다.`,
  }
}

/** 위험 지표(RSI·변동성·평균 거래량)가 마지막 확정 세션 앞의 날 기준이면 그 날짜. 아니면 null. */
export function statsLagDay(br: BarsFreshness | null | undefined): string | null {
  if (!br || br.behind !== true || !br.stats_as_of) return null
  if (br.expected_date && br.stats_as_of >= br.expected_date) return null
  return br.stats_as_of
}

/** 신호 점수 카드(`TradeSignalsPanel` TickerScoreCard)가 왼쪽 목록과 **다른 스캔**에서 왔는가.
 *    'list'  점수 쪽 스캔이 더 새롭다 — 목록을 다시 받는다
 *    'score' 목록 쪽 스캔이 더 새롭다 — 점수를 다시 받는다
 *    null    같은 스캔이거나 알 수 없다 — 아무것도 하지 않는다
 *
 *  점수의 `as_of` 는 **그 종목의 마지막 관측일**이다 (서버 `_scan_score_as_of`, 2026-11-25). 그 날은
 *  스캔 날짜보다 앞설 수 있다 — 막 끝난 세션의 일봉이 그 종목만 아직 없을 때. 예전에는 이 값을 목록의
 *  스캔 날짜와 비교해, 뒤처진 종목을 열 때마다 점수를 한 번 더 받았고, 정작 목록을 받은 뒤 스캔이
 *  새로 돈 것(그 종목은 여전히 뒤처짐)은 놓쳤다 (검토 2026-11-27). 그래서 스캔끼리 비교한다:
 *  서버가 주는 `scan_as_of`(그 점수가 나온 스캔의 날짜)를 쓴다. 그 칸이 없는 옛 응답은 종목이 자기
 *  마지막 확정 세션까지 와 있을 때(`behind === false`)만 그 날을 스캔 날짜로 본다 — 뒤처졌거나
 *  모르면(null) 날짜 차이가 종목 자신의 지연일 수 있어 판단하지 않는다. */
export function scoreStaleness(
  score: { basis?: string | null; as_of?: string | null; scan_as_of?: string | null; behind?: boolean | null }
    | null | undefined,
  listAsOf: string | null | undefined,
): 'list' | 'score' | null {
  if (!score || score.basis !== 'scan' || !listAsOf) return null
  const ref = score.scan_as_of ?? (score.behind === false ? (score.as_of ?? null) : null)
  if (!ref || ref === listAsOf) return null
  // YYYY-MM-DD 라 문자열 비교가 곧 날짜 비교다.
  return ref > listAsOf ? 'list' : 'score'
}
