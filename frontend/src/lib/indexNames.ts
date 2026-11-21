/**
 * lib/indexNames.ts
 * ─────────────────
 * 지수 심볼 → 표시 이름.
 *
 * `^KS11` 은 한국 사용자에게 아무 뜻이 없다. 시장 국면 패널이 야후 심볼을
 * 제목으로 그대로 보여 줬다 (ISSUES B-5). 목록은 backend/services/markets.py 의
 * `MarketSpec.indices` 와 같다 — 거기에 지수를 더하면 여기도 더한다.
 *
 * 모르는 심볼은 **그대로** 돌려준다. 빈 칸이나 '지수' 같은 뭉뚱그린 말로
 * 바꾸면 무슨 지수인지 알 수 없다 (§1.3a — 모름을 값으로 위장하지 않는다).
 */
export const INDEX_NAMES: Readonly<Record<string, string>> = {
  // US
  '^GSPC': 'S&P 500',
  '^IXIC': 'NASDAQ',
  '^DJI':  '다우존스',
  '^VIX':  'VIX',
  '^TNX':  '미 10년물',
  // KR
  '^KS11':    '코스피',
  '^KQ11':    '코스닥',
  'USDKRW=X': '원/달러',
  '^KS200':   '코스피200',
}

/** 지수 심볼의 표시 이름. 사전에 없으면 입력을 그대로 돌려준다. */
export function indexDisplayName(ticker: string): string {
  if (!ticker) return ticker
  return INDEX_NAMES[ticker] ?? INDEX_NAMES[ticker.toUpperCase()] ?? ticker
}
