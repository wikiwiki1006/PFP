"""
services/fmp.py
───────────────
Financial Modeling Prep(FMP) stable API 클라이언트 — 미국 시장 데이터의 1차 출처.

    https://financialmodelingprep.com/stable/<path>?...&apikey=<FMP_API_KEY>

**플랜은 Starter 다** (분당 300회, 미국 종목, 2026-11-22 실측). Starter 에서
되는 것과 안 되는 것은 `price_source.fmp_symbol()` 의 매핑이 갖고 있다 — 이
모듈은 "보낸 요청이 어떻게 끝났는가" 만 책임진다.

응답 해석 (실측):
  200 + list   정상. 빈 리스트는 "그 구간에 데이터 없음" 이다 (실패가 아니다).
  402          플랜 밖 — 엔드포인트("Restricted Endpoint") 또는 심볼("Premium
               Query Parameter … 'symbol' is not available"). **재시도하지 않는다.**
               다시 보내도 같은 답이고, 분당 한도만 깎는다 → FMPPlanError.
  401/403      키가 없거나 틀림 → FMPAuthError. 설정 문제라 재시도해도 소용없다.
  429          한도 초과 ("Limit Reach"). 분당 한도와 별개로 짧은 순간 몰려도 난다
               (사용자 보고: 연속 24회 정도에서). 지수 백오프로 몇 번 다시 시도한다.

**호출 속도는 이 모듈이 조절한다.** 프로세스 안의 모든 호출이 하나의 토큰
버킷을 지난다(초당·분당). Cloud Run 인스턴스가 여럿이면 키 하나를 나눠 쓰므로
분당 한도를 Starter 의 300 보다 낮게 잡는다 — 넘으면 429 백오프가 받친다.

**키가 없으면 비활성이다** (`enabled()` 가 False). 이때 호출자는 yfinance 로
돌아간다 — 테스트(conftest 가 키를 지운다)와 키를 아직 넣지 않은 로컬이 그
경우다. 운영에서 키가 빠지면 미국 시세가 조용히 yfinance 로 돌아가므로, 기동
시 한 번 경고를 남긴다 (main.py 가 `log_status()` 를 부른다).
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import deque
from datetime import date
from typing import Any, Optional

import pandas as pd

logger = logging.getLogger(__name__)

BASE_URL = "https://financialmodelingprep.com/stable/"

# 인스턴스당 한도. Starter 는 분당 300회지만 인스턴스 여럿이 키를 나눠 쓰고,
# 짧은 버스트에도 429 가 나므로 여유를 둔다. 환경변수로 조절한다.
#
# 환경변수 값(기본 분당 200 · 초당 5)은 **인스턴스 합계**다 (2026-12-08). 토큰 버킷은 프로세스 안에만
# 있으므로 uvicorn 워커가 여럿이면(`WEB_CONCURRENCY`) 워커 수로 나눈다. 워커 1개면 예전과 같다.
#   · 분당은 **내림** — 계정 한도(분당 300)를 지키는 값이다. 안 나누면 워커 2개인 인스턴스 하나가 분당
#     400 을 보내 계정 한도를 혼자 넘는다. 내림이라 인스턴스 합계가 늘지 않는다 (워커 2개: 100 씩).
#   · 초당은 **올림** — 계정 한도가 아니라 짧은 몰림(429)을 누그러뜨리는 값이다. 요청 하나는 한 워커에서
#     돌므로 내림(5→2)이면 큰 요청 하나(캐시가 빈 종목 상세, live_quotes 의 FMP 일꾼 수 = 이 값)의 처리량이
#     반 아래로 떨어진다 (리뷰 2026-12-08). 올림이면 워커 2개: 3 씩, 인스턴스 합계 6 — 설정값보다 최대
#     (워커 수 − 1) 만큼 크다. 분당 합계는 그대로라 계정 한도 쪽은 바뀌지 않는다.
#   · 분당 설정이 워커 수보다 작으면 하한 1 때문에 합계가 설정을 넘는다 — 경고를 남긴다.
# 인스턴스가 여럿이면(maxScale) 합계는 어차피 계정 한도를 넘을 수 있다 — 거기는 429 백오프가 받친다.
_warned_bad_workers: set = set()


def _workers(env: Any = None) -> int:
    """uvicorn 워커 수 (`WEB_CONCURRENCY`, 없거나 잘못되면 1). `backend.db.web_workers` 와 같은 규칙."""
    raw = ((env if env is not None else os.environ).get("WEB_CONCURRENCY") or "").strip()
    try:
        return max(1, int(raw)) if raw else 1
    except ValueError:
        if raw not in _warned_bad_workers:
            _warned_bad_workers.add(raw)
            logger.warning("WEB_CONCURRENCY=%r 는 정수가 아니다 — 워커 1개로 보고 FMP 한도를 나누지 않는다", raw)
        return 1


def _rate_limits(env: Any = None) -> "tuple[int, int]":
    """(초당, 분당) — 이 프로세스의 몫. `FMP_MAX_PER_SECOND`·`FMP_MAX_PER_MINUTE` 는 인스턴스 합계.

    분당은 내림, 초당은 올림으로 나눈다 (위 주석)."""
    e = env if env is not None else os.environ
    w = _workers(e)
    total_min = max(1, int(e.get("FMP_MAX_PER_MINUTE") or "200"))
    total_sec = max(1, int(e.get("FMP_MAX_PER_SECOND") or "5"))
    per_minute = max(1, total_min // w)
    per_second = -(-total_sec // w)
    if per_minute * w > total_min:
        logger.warning("FMP_MAX_PER_MINUTE=%d 가 워커 수(%d)보다 작다 — 워커마다 분당 1 이라 인스턴스 "
                       "합계가 %d 로 설정을 넘는다", total_min, w, per_minute * w)
    return per_second, per_minute


_PER_SECOND, _PER_MINUTE = _rate_limits()
_TIMEOUT = float(os.getenv("FMP_TIMEOUT_SECONDS", "20"))
_MAX_RETRIES_429 = 4


# ── 키 가리기 ─────────────────────────────────────────────────────────────────
#
# 키는 요청 URL 의 쿼리(`apikey=`)로 간다. requests/urllib3 의 연결 예외 문구에는 그 URL 이
# 통째로 들어 있다 ("Max retries exceeded with url: /stable/quote?symbol=AAPL&apikey=…").
# 예전에는 그 문구를 FMPError 에 그대로 넣었고, 호출부 십여 곳이 `logger.warning(f"…{e}")` 로
# 찍어 **키가 로그에 남을 수 있었다** (2026-11-22 이 모듈이 생길 때부터, 2026-11-30 검토).
# 그래서 FMPError 의 문구는 만들 때 한 번 가린다 — 쿼리 문자열을 통째로 떼고, `apikey=` 류
# 값과 지금 키 문자열 자체를 지운다. 원래 예외는 사슬(__cause__/__context__)에도 남기지 않는다.

_QUERY_RE = re.compile(r"(?P<path>(?:https?://|/)[^\s?'\"<>]*)\?[^\s'\"<>)]*")
_SECRET_PARAM_RE = re.compile(r"(?i)\b(api[_-]?key|apikey|key|token|access_token|secret)=([^&\s'\"<>)]+)")


def redact(text: Any) -> str:
    """로그·예외에 실어도 되는 문구 — 쿼리 문자열 · 키 값 · 지금 키를 지운다."""
    s = str(text)
    s = _QUERY_RE.sub(lambda m: m.group("path") + "?…", s)
    s = _SECRET_PARAM_RE.sub(lambda m: m.group(1) + "=***", s)
    k = api_key()
    if k and len(k) >= 4:
        s = s.replace(k, "***")
    return s


class FMPError(RuntimeError):
    """FMP 호출 실패의 공통 부모. 문구는 만들 때 가린다 (`redact`) — 어느 호출부가 어떻게 찍어도
    키가 나가지 않게."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*(redact(a) if isinstance(a, str) else a for a in args))


class FMPPlanError(FMPError):
    """402 — 지금 플랜에서 막힌 엔드포인트나 심볼. 재시도하지 않는다."""


class FMPAuthError(FMPError):
    """401/403 — 키가 없거나 틀렸다."""


class FMPRateLimited(FMPError):
    """429 가 재시도 후에도 계속됐다."""


def api_key() -> str:
    return (os.getenv("FMP_API_KEY") or "").strip()


def enabled() -> bool:
    """FMP 를 쓸 수 있는가 (키가 설정돼 있는가)."""
    return bool(api_key())


def log_status() -> None:
    """기동 시 한 번 — 키가 없으면 미국 시세가 yfinance 로 돈다는 사실을 남긴다."""
    if enabled():
        logger.info("FMP 사용 (이 워커 분당 %d · 초당 %d 로 조절, 워커 %d개가 인스턴스 한도를 나눔)",
                    _PER_MINUTE, _PER_SECOND, _workers())
    else:
        logger.warning("FMP_API_KEY 없음 — 미국 시세·재무도 yfinance 로 받는다 "
                       "(운영이라면 Secret Manager 의 FMP_API_KEY 를 확인하라)")


# ── 속도 조절 ─────────────────────────────────────────────────────────────────

class _RateLimiter:
    """초당·분당 두 창을 동시에 지키는 슬라이딩 윈도. 스레드 안전."""

    def __init__(self, per_second: int, per_minute: int):
        self.per_second = per_second
        self.per_minute = per_minute
        self._sec: deque[float] = deque()
        self._min: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                while self._sec and now - self._sec[0] >= 1.0:
                    self._sec.popleft()
                while self._min and now - self._min[0] >= 60.0:
                    self._min.popleft()
                if len(self._sec) < self.per_second and len(self._min) < self.per_minute:
                    self._sec.append(now)
                    self._min.append(now)
                    return
                wait = 0.05
                if len(self._sec) >= self.per_second:
                    wait = max(wait, 1.0 - (now - self._sec[0]))
                if len(self._min) >= self.per_minute:
                    wait = max(wait, 60.0 - (now - self._min[0]))
            time.sleep(min(wait, 5.0))


_limiter = _RateLimiter(_PER_SECOND, _PER_MINUTE)
_session_local = threading.local()


def _session():
    import requests
    s = getattr(_session_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"Accept-Encoding": "gzip"})
        _session_local.s = s
    return s


def get(path: str, **params: Any) -> Any:
    """GET /stable/<path>. 성공하면 파싱한 JSON, 실패는 FMPError 계열을 올린다.

    키는 로그에 남기지 않는다 (요청 URL 을 찍지 않는다).
    """
    key = api_key()
    if not key:
        raise FMPAuthError("FMP_API_KEY 가 설정돼 있지 않다")
    clean = {k: v for k, v in params.items() if v is not None}
    clean["apikey"] = key
    shown = {k: v for k, v in clean.items() if k != "apikey"}

    delay = 1.0
    for attempt in range(_MAX_RETRIES_429 + 1):
        _limiter.acquire()
        failed = None
        try:
            r = _session().get(BASE_URL + path, params=clean, timeout=_TIMEOUT)
        except Exception as e:
            # 예외 문구에 키가 든 URL 이 있다 — 가린 문구만 남기고, 원래 예외는 사슬로도 잇지
            # 않는다 (except 밖에서 올려 __context__ 도 비운다 — 트레이스백에 URL 이 안 찍히게).
            failed = f"FMP {path} 요청 실패: {type(e).__name__}: {redact(e)}"
        if failed is not None:
            raise FMPError(failed)
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                raise FMPError(f"FMP {path} 응답이 JSON 이 아니다: {r.text[:120]!r}") from None
        body = (r.text or "")[:200]
        if r.status_code == 402:
            raise FMPPlanError(f"FMP {path} {shown} — 플랜 밖: {body}")
        if r.status_code in (401, 403):
            raise FMPAuthError(f"FMP {path} — 인증 실패 ({r.status_code}): {body}")
        if r.status_code == 429 and attempt < _MAX_RETRIES_429:
            logger.warning("FMP 429 (%s, %d번째) — %.1fs 뒤 재시도", path, attempt + 1, delay)
            time.sleep(delay)
            delay *= 2
            continue
        if r.status_code == 429:
            raise FMPRateLimited(f"FMP {path} — 429 가 재시도 후에도 계속됐다: {body}")
        raise FMPError(f"FMP {path} {shown} — HTTP {r.status_code}: {body}")
    raise FMPRateLimited(f"FMP {path} — 재시도 소진")


def _as_list(js: Any) -> list[dict]:
    if isinstance(js, list):
        return [x for x in js if isinstance(x, dict)]
    if isinstance(js, dict):
        # 일부 엔드포인트는 {"symbol":..., "historical":[...]} 모양을 줄 수 있다
        hist = js.get("historical")
        if isinstance(hist, list):
            return [x for x in hist if isinstance(x, dict)]
        return [js]
    return []


def _first(js: Any) -> Optional[dict]:
    rows = _as_list(js)
    return rows[0] if rows else None


# ── 가격 ─────────────────────────────────────────────────────────────────────

def eod(symbol: str, start: date, end: Optional[date] = None, *, adjusted: bool) -> pd.DataFrame:
    """일봉. index=날짜(Timestamp, tz 없음), columns=[open, high, low, close, volume].

    adjusted=True  → /historical-price-eod/dividend-adjusted (배당·분할 반영. 주식·ETF)
    adjusted=False → /historical-price-eod/full (지수·암호화폐·환율·원자재 — 배당이 없다.
                     지수는 dividend-adjusted 가 402 다.)
    yfinance 의 auto_adjust=True 와 같은 뜻이 되려면 주식·ETF 는 adjusted 여야 한다.
    """
    params = {"symbol": symbol, "from": start.isoformat(),
              "to": end.isoformat() if end else None}
    if adjusted:
        rows = _as_list(get("historical-price-eod/dividend-adjusted", **params))
        cols = {"adjOpen": "open", "adjHigh": "high", "adjLow": "low",
                "adjClose": "close", "volume": "volume"}
    else:
        rows = _as_list(get("historical-price-eod/full", **params))
        cols = {"open": "open", "high": "high", "low": "low",
                "close": "close", "volume": "volume"}
    if not rows:
        return pd.DataFrame(columns=list(dict.fromkeys(cols.values())))
    df = pd.DataFrame(rows)
    if "date" not in df.columns:
        raise FMPError(f"FMP eod({symbol}) 응답에 date 가 없다: {list(df.columns)[:8]}")
    out = pd.DataFrame(index=pd.to_datetime(df["date"]).dt.normalize())
    for src, dst in cols.items():
        out[dst] = pd.to_numeric(df[src], errors="coerce").values if src in df.columns else float("nan")
    out = out[~out.index.duplicated(keep="first")].sort_index()
    out.index.name = None
    return out


def quote(symbol: str) -> Optional[dict]:
    """실시간 시세 한 건 (정규장 기준). 없으면 None.

    필드: price, previousClose, change, changePercentage, dayHigh, dayLow, open,
    volume, yearHigh, yearLow, marketCap, priceAvg50, priceAvg200, timestamp(초).
    Starter 에는 여러 종목을 한 번에 받는 batch-quote 가 없다(402) — 종목당 1회다.
    """
    return _first(get("quote", symbol=symbol))


def aftermarket_trade(symbol: str) -> Optional[dict]:
    """장외(프리·애프터마켓) 마지막 체결. 필드: price, tradeSize, timestamp(ms)."""
    return _first(get("aftermarket-trade", symbol=symbol))


def intraday(symbol: str, interval: str, start: date, end: Optional[date] = None) -> pd.DataFrame:
    """분봉. interval 은 5min·15min·30min·1hour·4hour (1min 은 Starter 에서 402).
    index=시각(미 동부, tz 없음), columns=[open, high, low, close, volume]."""
    rows = _as_list(get(f"historical-chart/{interval}", symbol=symbol,
                        **{"from": start.isoformat(), "to": end.isoformat() if end else None}))
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows)
    out = pd.DataFrame(index=pd.to_datetime(df["date"]))
    for c in ("open", "high", "low", "close", "volume"):
        out[c] = pd.to_numeric(df[c], errors="coerce").values if c in df.columns else float("nan")
    out = out[~out.index.duplicated(keep="first")].sort_index()
    out.index.name = None
    return out


_TREASURY_WINDOW_DAYS = 85


def treasury_rates(start: date, end: Optional[date] = None) -> pd.DataFrame:
    """미 국채 수익률(%, 일별). columns=month1..year30, index=날짜.

    **한 요청에 약 90일치만 온다** (2026-11-22 실측: from=5년 전 → 그 뒤 61행만).
    from 을 아무리 앞으로 줘도 조용히 잘리므로 85일 구간으로 나눠 받는다. 이걸
    몰라 운영 백필에서 ^TNX 5년치가 62행으로 줄었다.
    """
    from datetime import timedelta
    stop = end or date.today()
    rows: list[dict] = []
    s = start
    while s <= stop:
        e = min(stop, s + timedelta(days=_TREASURY_WINDOW_DAYS))
        rows.extend(_as_list(get("treasury-rates", **{"from": s.isoformat(), "to": e.isoformat()})))
        s = e + timedelta(days=1)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows).drop_duplicates(subset=["date"])
    df.index = pd.to_datetime(df.pop("date")).dt.normalize()
    df.index.name = None
    return df.apply(pd.to_numeric, errors="coerce").sort_index()


# ── 기업 정보·재무 (얇은 래퍼 — 필드 해석은 호출자 몫) ─────────────────────────

def profile(symbol: str) -> Optional[dict]:
    """회사 프로필: companyName, sector, industry, marketCap, beta, lastDividend,
    currency, exchange, country, fullTimeEmployees, range("lo-hi") 등."""
    return _first(get("profile", symbol=symbol))


def key_metrics_ttm(symbol: str) -> Optional[dict]:
    return _first(get("key-metrics-ttm", symbol=symbol))


def ratios_ttm(symbol: str) -> Optional[dict]:
    return _first(get("ratios-ttm", symbol=symbol))


def income_statement(symbol: str, period: str = "annual", limit: int = 3) -> list[dict]:
    return _as_list(get("income-statement", symbol=symbol, period=period, limit=limit))


def analyst_estimates(symbol: str, period: str = "annual", limit: int = 3) -> list[dict]:
    """Starter: 연간만, 응답 최대 10건."""
    return _as_list(get("analyst-estimates", symbol=symbol, period=period, limit=limit))


def price_target_consensus(symbol: str) -> Optional[dict]:
    """targetHigh, targetLow, targetConsensus, targetMedian."""
    return _first(get("price-target-consensus", symbol=symbol))


def grades_consensus(symbol: str) -> Optional[dict]:
    """strongBuy, buy, hold, sell, strongSell, consensus."""
    return _first(get("grades-consensus", symbol=symbol))


def earnings(symbol: str, limit: int = 8) -> list[dict]:
    """실적 발표(과거·예정): date, epsActual, epsEstimated, revenueActual, revenueEstimated."""
    return _as_list(get("earnings", symbol=symbol, limit=limit))


def dividends(symbol: str, limit: int = 8) -> list[dict]:
    """배당 이력: date(배당락일), dividend, adjDividend, yield, frequency, paymentDate."""
    return _as_list(get("dividends", symbol=symbol, limit=limit))


def splits(symbol: str) -> list[dict]:
    """분할 이력 (전부, 최근 것부터): date(분할일 = 새 단위로 거래가 시작된 날, NVDA 2024-06-10 실측),
    numerator, denominator(10:1 → 10, 1 · 역분할 1:8 → 1, 8), splitType('stock-split' · 'spin-off' ·
    'stock-dividend'). Starter 에서 된다 (2026-12-04 실측). 해석은 `services/splits.py`."""
    return _as_list(get("splits", symbol=symbol))


def stock_news(symbols: list[str], limit: int = 20) -> list[dict]:
    """종목 뉴스: symbol, publishedDate, publisher, title, site, text, url."""
    return _as_list(get("news/stock", symbols=",".join(symbols), limit=limit))


def general_news(limit: int = 20) -> list[dict]:
    return _as_list(get("news/general-latest", limit=limit))


def search_symbol(query: str, limit: int = 10) -> list[dict]:
    return _as_list(get("search-symbol", query=query, limit=limit))
