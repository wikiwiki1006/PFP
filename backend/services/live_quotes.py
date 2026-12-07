"""
services/live_quotes.py
───────────────────────
장중 실시간 시세 수집. 결과는 **market_snapshot** 에만 기록한다.

market_prices(일별 확정 종가)에는 절대 쓰지 않는다 — 장중 부분 가격을 종가로
저장하면 일변동률이 오염된다 (실제로 그 버그가 있었고 save_prices_to_db 에
캘린더 가드를 넣어 구조적으로 막아두었다).

수집 경로
  ① WebSocket 스트리밍 (기본) — Yahoo 실시간 푸시. 체결이 일어날 때만 메시지가
     오므로 폴링과 달리 요청 수가 티커 수에 비례하지 않는다. 이것이 전 종목
     실시간 수집을 가능하게 하는 유일한 경로다.
  ② 배치 폴링 (보조) — 스트리밍이 커버하지 못한 티커를 순환 갱신.

왜 "전 종목 1분 폴링"을 하지 않는가
  실측: yfinance 일괄 다운로드는 약 23 티커/초. 11,483 종목이면 1회에 약 8.3분.
  60초 주기로 강행하면 사이클이 겹치고 Yahoo 차단을 부른다. 그래서 스트리밍을
  1차 경로로 쓰고, 폴링은 순환 백필로만 사용한다.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

# 24시간 거래 자산 — 미국 장 마감 후에도 계속 움직이므로 별도 주기로 갱신
ROUND_THE_CLOCK = [
    "BTC-USD", "ETH-USD",
    "CL=F", "GC=F", "SI=F", "NG=F",       # 원유·금·은·천연가스
    "^TNX", "^IRX", "^FVX", "^TYX",       # 미 국채 금리
    "USDKRW=X", "JPYKRW=X", "EURUSD=X", "DX-Y.NYB",
]


def _finite(v) -> Optional[float]:
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


# 일별 관측값(국채 금리 — `_poll_treasury`)의 source 칸 머리. 뒤에 관측일이 붙는다
# (`eod:2026-11-25`). 스키마를 바꾸지 않고 관측일을 스냅샷에 남기는 자리다 — source 를
# 읽는 곳은 이 모듈뿐이다.
_DAILY_SOURCE = "eod"


def _source_for(q: dict, source: str) -> str:
    as_of = str(q.get("as_of") or "")[:10]
    return f"{_DAILY_SOURCE}:{as_of}" if as_of else source


def _daily_only(ticker: str) -> bool:
    """실시간 틱이 없고 일별 관측만 있는 계열인가 — 시세 경로가 `_poll_treasury` 인 티커.

    확정 종가 백필(`backfill_last_close`·`seed_closing_prices`)도 이 계열에는 관측일을 단다.
    날짜 없이 source='close' 로 덮으면 `_poll_treasury` 가 남긴 `eod:날짜` 가 지워지고, 다음
    읽기에서 일별 값이 방금 받은 실시간 값처럼 나간다.
    """
    try:
        from backend.services.price_source import route
        return route(ticker)[0] == "treasury"
    except Exception:
        logger.warning("시세 경로 판정 실패 (%s) — 일별 계열이 아닌 것으로 둔다", ticker, exc_info=True)
        return False


def _with_as_of(q: dict) -> dict:
    """스냅샷 행의 source 가 `eod:날짜` 면 `as_of`(관측일)와 `daily=True` 를 단다."""
    src = str(q.get("source") or "")
    if src.startswith(_DAILY_SOURCE + ":") and len(src) > len(_DAILY_SOURCE) + 1:
        q["as_of"] = src[len(_DAILY_SOURCE) + 1:][:10]
        q["daily"] = True
    return q


def save_quotes(quotes: dict, source: str, session: "str | None") -> int:
    """{ticker: {price, change_1d, change_1d_pct, volume, ...}} → market_snapshot upsert.

    `session=None` 이면 티커마다 자기 거래소의 세션을 기록한다. 배치에 시장이
    섞이므로 그게 기본이어야 한다 — 전역 라벨은 한쪽에 대해 항상 틀린다
    (`market_calendar.market_session` 참고). 문자열을 직접 주는 것은 그 값이
    티커와 무관하게 참일 때뿐이다 (확정 종가 백필의 "closed" 등).

    시세에 `as_of`(일별 관측일)가 있으면 source 칸에 `eod:YYYY-MM-DD` 로 남긴다
    (`_source_for` / `_read_snapshot`) — 일별 값을 실시간 틱으로 되읽지 않게.
    """
    from backend.db import get_conn, is_available
    from backend.services.market_calendar import market_session
    if not is_available() or not quotes:
        return 0
    from psycopg2.extras import execute_values

    rows = []
    for t, q in quotes.items():
        px = _finite(q.get("price"))
        if px is None or px <= 0:
            continue
        rows.append((
            str(t), px,
            _finite(q.get("change_1d")), _finite(q.get("change_1d_pct")),
            _finite(q.get("volume")), _finite(q.get("day_high")),
            _finite(q.get("day_low")), _finite(q.get("prev_close")),
            session if session is not None else market_session(str(t)), _source_for(q, source),
        ))
    if not rows:
        return 0

    with get_conn() as conn:
        with conn.cursor() as cur:
            execute_values(
                cur,
                """INSERT INTO market_snapshot
                     (ticker, price, change_1d, change_1d_pct, volume,
                      day_high, day_low, prev_close, session, source, updated_at)
                   VALUES %s
                   ON CONFLICT(ticker) DO UPDATE SET
                     price         = EXCLUDED.price,
                     change_1d     = COALESCE(EXCLUDED.change_1d,     market_snapshot.change_1d),
                     change_1d_pct = COALESCE(EXCLUDED.change_1d_pct, market_snapshot.change_1d_pct),
                     volume        = COALESCE(EXCLUDED.volume,        market_snapshot.volume),
                     day_high      = COALESCE(EXCLUDED.day_high,      market_snapshot.day_high),
                     day_low       = COALESCE(EXCLUDED.day_low,       market_snapshot.day_low),
                     prev_close    = COALESCE(EXCLUDED.prev_close,    market_snapshot.prev_close),
                     session       = EXCLUDED.session,
                     source        = EXCLUDED.source,
                     updated_at    = NOW()""",
                rows,
                template="(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())",
            )
        conn.commit()
    return len(rows)


# ─────────────────────────────────────────────────────────────────────────────
# ① WebSocket 스트리밍
# ─────────────────────────────────────────────────────────────────────────────

class QuoteStream:
    """yfinance WebSocket 래퍼. 수신 메시지를 모아 주기적으로 DB flush.

    체결이 있을 때만 메시지가 오므로, 거래가 없는 종목은 갱신되지 않는다
    (0% 로 덮어쓰지 않고 직전 값을 유지하는 것이 올바른 동작이다).
    """

    def __init__(self, flush_interval: int = 60):
        self.flush_interval = flush_interval
        self._buf: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._ws = None
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self.received = 0

    def _on_message(self, msg: dict) -> None:
        sym = msg.get("id") or msg.get("symbol")
        if not sym:
            return
        px = _finite(msg.get("price"))
        if px is None:
            return
        pct = _finite(msg.get("change_percent"))
        chg = _finite(msg.get("change"))
        prev = None
        if pct is not None and pct != -100:
            prev = px / (1 + pct / 100.0)
        with self._lock:
            self._buf[str(sym)] = {
                "price":         px,
                "change_1d":     chg,
                "change_1d_pct": pct,
                "volume":        _finite(msg.get("day_volume")),
                "day_high":      _finite(msg.get("day_high")),
                "day_low":       _finite(msg.get("day_low")),
                "prev_close":    prev,
            }
            self.received += 1

    def _flush_loop(self) -> None:
        from backend.services.market_calendar import us_market_status
        while not self._stop.wait(self.flush_interval):
            with self._lock:
                batch, self._buf = self._buf, {}
            if batch:
                try:
                    n = save_quotes(batch, source="ws", session=None)
                    logger.debug(f"QuoteStream flush: {n}개 티커")
                except Exception as e:
                    logger.warning(f"QuoteStream flush 실패: {e}")

    def start(self, tickers: Iterable[str]) -> None:
        import yfinance as yf
        syms = sorted({str(t).upper() for t in tickers if t})
        if not syms:
            return
        self._ws = yf.WebSocket()
        self._ws.subscribe(syms)
        t = threading.Thread(target=lambda: self._ws.listen(self._on_message), daemon=True)
        t.start()
        self._threads.append(t)
        f = threading.Thread(target=self._flush_loop, daemon=True)
        f.start()
        self._threads.append(f)
        logger.info(f"QuoteStream 시작: {len(syms)}개 구독, flush {self.flush_interval}s")

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._ws:
                self._ws.close()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# ② 배치 폴링 (스트리밍 보조 / 순환 백필)
# ─────────────────────────────────────────────────────────────────────────────

def poll_quotes(tickers: list[str], batch_size: int = 200, interval: str = "1m",
                bulk: bool = False) -> dict:
    """현재가·거래량 수집. 반환 {ticker: quote}.

    출처는 티커마다 `price_source.route()` 가 고른다.
      fmp       FMP `quote` — 종목당 1회 (Starter 에는 batch-quote 가 없다, 402).
                **정규장 기준 값이다.** 프리·애프터마켓 체결은 담지 않는다 — 예전
                yfinance 경로(`prepost` 없이 받은 분봉)와 같은 뜻이다.
      treasury  FMP `treasury-rates` 의 마지막 두 날 (^TNX 시세는 Starter 에서 402).
                한 번의 호출로 국채 티커 전부를 채운다.
      yf        yfinance 일괄 다운로드 (한국 종목·WTI 등, 그리고 FMP 키가 없을 때 전부).

    bulk=True 는 수백 종목을 한 번에 도는 예약 갱신(refresh_tier1)용이다 — 종목당
    1회인 FMP 로 530종목을 돌면 분당 한도를 혼자 다 쓴다. 그 경로는 예전처럼
    yfinance 일괄 다운로드로 받는다.

    interval 은 yfinance 경로에서 받아올 봉의 간격이다. 기본 1m 은 2일치가 780행이라
    단일 티커에도 1초 안팎이 걸린다. 화면에 값 하나만 채우면 되는 온디맨드 경로는
    "5m" 을 주면 156행으로 줄어 4배 빠르다 — 최신 봉의 시각이 최대 5분 늦을 뿐이다.
    """
    if bulk:
        return _poll_yf(list(tickers), batch_size=batch_size, interval=interval)
    from backend.services.price_source import route
    f, tr, y = [], [], []
    for t in dict.fromkeys(tickers):
        k = route(t)[0]
        (f if k == "fmp" else tr if k == "treasury" else y).append(t)
    # 출처가 다른 묶음은 서로 기다릴 이유가 없다 — 함께 돌린다 (2026-12-04). 상단 지수(FMP 6 ·
    # yfinance 3)는 예전에 FMP 를 다 받은 뒤에야 야후를 불렀다. 결과는 같은 순서로 합친다.
    # 이 경로는 DB 를 쓰지 않는다 (요청 트랜잭션이 스레드 로컬이라 다른 스레드는 합류하지 않는다).
    jobs = []
    if f:
        jobs.append(lambda: _poll_fmp(f))
    if tr:
        jobs.append(lambda: _poll_treasury(tr))
    if y:
        jobs.append(lambda: _poll_yf(y, batch_size=batch_size, interval=interval))
    if len(jobs) <= 1:
        parts = [j() for j in jobs]
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(jobs) - 1, thread_name_prefix="poll-quotes") as ex:
            futs = [ex.submit(j) for j in jobs[1:]]
            parts = [jobs[0]()] + [x.result() for x in futs]
    out: dict[str, dict] = {}
    for p in parts:
        out.update(p)
    return out


def _quote_from_fmp(q: dict, equity: bool) -> Optional[dict]:
    """FMP quote 한 건 → market_snapshot 모양. 쓸 가격이 없으면 None.

    지수·환율은 FMP 가 거래량을 `0` 으로 준다 (^VIX·JPYKRW 실측). 그건 "거래가
    없었다" 가 아니라 "보고하지 않는다" 이므로 None 으로 둔다 (§2.3). 주식·ETF 의
    0 은 그대로 둔다 (거래정지 등 실제로 0 일 수 있다). 고가·저가의 0 이하는 값이 아니다.
    """
    px = _finite(q.get("price"))
    if px is None or px <= 0:
        return None
    prev = _finite(q.get("previousClose"))
    if prev is not None and prev <= 0:
        prev = None
    chg = _finite(q.get("change"))
    pct = _finite(q.get("changePercentage"))      # 이미 퍼센트 (AAPL -1.9043 = -1.90%)
    if prev is not None:
        if chg is None:
            chg = px - prev
        if pct is None:
            pct = (px / prev - 1) * 100
    hi, lo = _finite(q.get("dayHigh")), _finite(q.get("dayLow"))
    vol = _finite(q.get("volume"))
    if vol is not None and vol <= 0 and not equity:
        vol = None
    return {
        "price": px, "prev_close": prev,
        "change_1d": chg, "change_1d_pct": pct,
        "day_high": hi if hi is not None and hi > 0 else None,
        "day_low": lo if lo is not None and lo > 0 else None,
        "volume": vol,
    }


# FMP quote 를 동시에 부르는 일꾼 (2026-12-04). 종목당 1회라 예전에는 상단 지수 6개가 6번
# 왕복을 **차례로** 기다렸다 (로컬 실측 0.38초 × 6 = 2.3초 — 운영 /api/market/snapshot p50 0.94초,
# p90 3.0초의 대부분). 호출 수·순서 규칙은 그대로다 — 속도는 여전히 `fmp._limiter`(초당 5·
# 분당 200)가 정하고, 여기서는 그 안에서 기다림만 겹친다. 일꾼은 프로세스에 하나로 둔다:
# `fmp._session` 이 스레드마다 연결을 들고 있어서, 호출마다 새 스레드를 만들면 매번 TLS 연결을
# 새로 맺는다. 이 일꾼에서는 fmp.quote 만 돈다 (안에서 다시 이 일꾼을 기다리지 않는다 — 교착 없음).
_fmp_pool = None
_fmp_pool_lock = threading.Lock()


def _fmp_executor():
    global _fmp_pool
    with _fmp_pool_lock:
        if _fmp_pool is None:
            from concurrent.futures import ThreadPoolExecutor
            from backend.services import fmp
            _fmp_pool = ThreadPoolExecutor(max_workers=max(1, int(fmp._PER_SECOND)),
                                           thread_name_prefix="fmp-quote")
        return _fmp_pool


def _poll_fmp(tickers: list[str]) -> dict:
    """FMP quote 를 종목마다 부른다. 실패는 로그를 남기고 그 종목만 건너뛴다.

    인증 실패·429 소진은 남은 종목도 똑같이 실패하므로 거기서 멈춘다 (분당 한도를
    더 깎지 않고, 429 백오프를 종목 수만큼 기다리지 않는다). 플랜 밖(402)·없는
    심볼은 그 종목만 빠진다.

    첫 종목은 혼자 묻고, 통과하면 나머지를 함께 묻는다 (`_fmp_executor`). 키가 틀렸으면
    첫 질문에서 멈춘다 — 예전처럼 한 번만 묻는다. 도중에 429 가 소진되면 아직 시작하지 않은
    종목은 묻지 않는다 (이미 나간 것은 끝까지 받는다).
    """
    from backend.services import fmp
    from backend.services.price_source import route
    targets = []
    for t in tickers:
        r = route(t)
        if r[0] == "fmp":
            targets.append((t, r))
    stop = threading.Event()

    def ask(r):
        if stop.is_set():
            return "skip", None
        try:
            return "ok", fmp.quote(r[1])
        except (fmp.FMPAuthError, fmp.FMPRateLimited) as e:
            stop.set()
            return "stop", e
        except fmp.FMPError as e:
            return "err", e

    got: list[tuple] = []
    if targets:
        got.append(ask(targets[0][1]))
        rest = targets[1:]
        if rest and not stop.is_set():
            pool = _fmp_executor()
            futs = [pool.submit(ask, r) for _, r in rest]
            got.extend(f.result() for f in futs)
        got.extend(("skip", None) for _ in range(len(targets) - len(got)))

    out: dict[str, dict] = {}
    failed: dict[str, str] = {}
    stopped: "Exception | None" = None
    halted = 0
    for (t, r), (kind, val) in zip(targets, got):
        if kind in ("stop", "skip"):
            halted += 1
            if kind == "stop" and stopped is None:
                stopped = val
            continue
        if kind == "err":
            failed[t] = str(val)[:160]
            continue
        q = _quote_from_fmp(val, equity=bool(r[2])) if val else None
        if q is None:
            failed[t] = "응답에 쓸 가격이 없다"
            continue
        out[t] = q
    if stopped is not None:
        for (t, _), (kind, _v) in zip(targets, got):
            if kind in ("stop", "skip"):
                failed[t] = type(stopped).__name__
        logger.warning("FMP 시세 중단 (%s) — 남은 %d종목은 이번에 못 받는다: %s",
                       type(stopped).__name__, halted, str(stopped)[:160])
    if failed:
        logger.warning("FMP 시세 실패 %d/%d종목 (예: %s)", len(failed), len(tickers),
                       "; ".join(f"{k}: {v}" for k, v in list(failed.items())[:3]))
    return out


def _poll_treasury(tickers: list[str]) -> dict:
    """미 국채 금리 — FMP treasury-rates 의 마지막 두 관측일 (%, 일별 값).

    장중 틱이 아니라 일별 값이다. Starter 에서 ^TNX 시세가 402 라 이게 받을 수
    있는 가장 새 값이고, 값의 뜻(% 수익률, 4.92 = 4.92%)은 야후 ^TNX 와 같다.

    그래서 시세마다 **관측일**(`as_of`, 'YYYY-MM-DD')을 단다. 받은 시각(age_sec 0)만
    보면 일별 값이 방금 체결된 틱처럼 읽힌다 — 매크로 시나리오의 실시간 블록에
    ^TNX·^IRX 가 오늘 HH:MM 기준 값으로 실렸다. `save_quotes` 가 그 날짜를 남기고
    `_read_snapshot` 이 되돌려 준다 (`_DAILY_SOURCE`).
    """
    from datetime import date, timedelta
    from backend.services import fmp
    from backend.services.price_source import TREASURY
    try:
        rates = fmp.treasury_rates(date.today() - timedelta(days=14))
    except fmp.FMPError as e:
        logger.warning("국채 금리 조회 실패 (%s) — 이번에는 비어 나간다: %s",
                       ", ".join(tickers), str(e)[:160])
        return {}
    out: dict[str, dict] = {}
    for t in tickers:
        col = TREASURY.get(str(t).upper())
        if not col or rates.empty or col not in rates.columns:
            logger.warning("국채 금리 %s(%s) 열이 응답에 없다", t, col)
            continue
        s = rates[col].dropna()
        if s.empty:
            logger.warning("국채 금리 %s(%s) 최근 14일 관측이 없다", t, col)
            continue
        px = float(s.iloc[-1])
        prev = float(s.iloc[-2]) if len(s) >= 2 else None
        q = {"price": px, "prev_close": prev, "as_of": str(s.index[-1])[:10]}
        if prev:
            q["change_1d"] = px - prev
            q["change_1d_pct"] = (px / prev - 1) * 100
        out[t] = q
    return out


# 선물(CME Globex)의 거래일은 전날 18:00 ET 에 시작한다 (17:00 CT 휴장 뒤 재개). 그 뒤의
# 체결은 다음 거래일 몫이다 — 자정으로 가르면 저녁 세션이 전날로 붙는다.
_FUTURES_DAY_SHIFT_H = 6
# 한 묶음에서 동시에 여는 차트 요청 수의 상한. yf.download(threads=True) 는
# min(종목 수, cpu×2) 개를 열었다 — 운영 Cloud Run 은 cpu=2 라 묶음당 4. 8 로 고정하면
# _yf_sem 슬롯마다 두 배로 터져 야후 IP 레이트리밋(CLAUDE §3)과 yfinance SQLite 잠금에
# 더 걸린다 (`_yf_poll_threads`).
_YF_POLL_THREADS = 4


def _yf_poll_threads(n: int) -> int:
    """묶음 하나의 동시 차트 요청 수 — min(종목 수, cpu×2, 상한 4)."""
    import os
    return max(1, min(int(n), (os.cpu_count() or 1) * 2, _YF_POLL_THREADS))


def _is_futures(ticker: str, meta: "dict | None") -> bool:
    return (str(ticker).upper().endswith("=F")
            or str((meta or {}).get("instrumentType") or "").upper() == "FUTURE")


def _trading_day_of(ticker: str, meta: "dict | None", tz):
    """타임스탬프 → 그 티커 **자기 거래소**의 거래일. `_poll_yf` 의 날짜 경계는 이것 하나다.

      선물        ET 18:00 에 다음 거래일이 시작한다 (CME). 야후 '전일' 도 직전 정산가다.
      암호화폐    UTC 자정 (야후 BTC-USD 의 exchangeTimezoneName 이 UTC, previousClose 도
                  UTC 00:00 값 — 2026-11-27 실측 60,495.95 ≈ 00:00 UTC 봉)
      환율        야후 CCY 의 시간대(Europe/London) 자정 — 야후 previousClose 의 기준
      그 밖       거래소 시간대의 날짜 (KRX 는 KST, NYSE 는 ET)
    """
    from datetime import timedelta
    from backend.services.market_calendar import ET
    fut = _is_futures(ticker, meta)

    def day(ts):
        if getattr(ts, "tzinfo", None) is None:
            return ts.date()               # 시간대 없는 프레임은 이미 거래소 현지 시각이다
        if fut and ET is not None:
            return (ts.astimezone(ET) + timedelta(hours=_FUTURES_DAY_SHIFT_H)).date()
        return ts.astimezone(tz).date() if tz is not None else ts.date()
    return day


def _quote_from_intraday(ticker: str, frame, meta: "dict | None"):
    """티커 하나의 분봉 + 차트 메타 → (시세, 그 가격의 거래일). 쓸 가격이 없으면 (None, None).

    가격·전일종가는 **야후 차트 메타가 먼저다** (`regularMarketPrice`, `previousClose`) —
    야후가 화면에 그리는 등락의 기준이 그것이다 (선물은 직전 정산가, BTC 는 UTC 00:00).
    메타가 없거나 분봉보다 오래됐으면 분봉에서 만들되, 날짜는 그 티커의 거래일
    (`_trading_day_of`)로 가른다.

    예전에는 여러 티커를 yf.download 한 번으로 받아 **묶음 전체의 시간대**(가장 흔한
    거래소 시간대)로 날짜를 갈랐다. 같은 CL=F 가 혼자이거나 ^GSPC 와 받으면 ET 자정,
    ^KS11·^KQ11 과 받으면 KST 자정 기준이 돼 2026-11-27 같은 시각에 +4.57% 와 +1.17%
    로 갈렸다 (어느 묶음으로 받느냐가 매번 달라 상단 띠가 흔들렸다). 그날 CL=F 분봉은
    11-25 23:55 ET 에서 끝나 있었고 메타는 11-27 08:02 ET 체결 84.93 (직전 정산 83.68,
    +1.49%) 이었다 — 분봉만 보면 이틀 묵은 가격이 현재가로 나간다.
    """
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pandas as pd
    meta = meta or {}
    tz = None
    try:
        tz = ZoneInfo(meta["exchangeTimezoneName"]) if meta.get("exchangeTimezoneName") else None
    except Exception:
        tz = None
    if frame is None or getattr(frame, "empty", True) or "Close" not in frame.columns:
        s = pd.Series(dtype=float)
    else:
        s = frame["Close"].dropna()
    if tz is None and len(s) and getattr(s.index, "tz", None) is not None:
        tz = s.index.tz
    day_of = _trading_day_of(ticker, meta, tz)

    m_px = _finite(meta.get("regularMarketPrice"))
    m_at = None
    if m_px is not None and m_px > 0 and meta.get("regularMarketTime") is not None:
        ts = meta["regularMarketTime"]
        try:
            # yfinance 가 메타를 '정리' 하면 Timestamp 가 되기도 한다 (session_close_from_meta 주석).
            m_at = (ts.to_pydatetime() if hasattr(ts, "to_pydatetime")
                    else ts if isinstance(ts, datetime)
                    else datetime.fromtimestamp(int(ts), tz or ZoneInfo("UTC")))
        except (TypeError, ValueError, OverflowError, OSError):
            m_at = None
        if m_at is not None and m_at.tzinfo is None:
            m_at = None                     # 시각을 비교할 수 없다
    last_ts = s.index[-1] if len(s) else None
    if last_ts is not None and getattr(last_ts, "tzinfo", None) is None:
        use_meta = False                    # 시간대 없는 분봉과는 시각을 비교할 수 없다 — 분봉 그대로
    else:
        use_meta = m_at is not None and (last_ts is None or m_at >= last_ts.to_pydatetime())

    if use_meta:
        px, day = float(m_px), day_of(m_at)
    elif last_ts is not None:
        px, day = float(s.iloc[-1]), day_of(last_ts)
    else:
        return None, None

    days = [day_of(ts) for ts in s.index]
    prior = [float(v) for v, d in zip(s.values, days) if d < day]
    prev = None
    if use_meta:
        prev = _finite(meta.get("previousClose"))
        prev = prev if prev is not None and prev > 0 else None
    if prev is None and prior:
        prev = prior[-1]

    q: dict = {"price": px, "prev_close": prev}
    today = [float(v) for v, d in zip(s.values, days) if d == day]
    if today:
        # 당일 고저는 **그 거래일 봉만**으로 잰다. 2일치 프레임 전체의 max/min 이라 전날
        # 값이 섞였다 — JPYKRW=X 의 당일 고가가 8.508 인데 8.624 (전날 고가)로 저장됐다.
        q["day_high"], q["day_low"] = max(today + [px]), min(today + [px])
    else:
        # 분봉에 그 거래일이 없다 (메타만 새 날) — 메타의 고저. 0 이하는 '모름'.
        hi, lo = _finite(meta.get("regularMarketDayHigh")), _finite(meta.get("regularMarketDayLow"))
        q["day_high"] = hi if hi is not None and hi > 0 else None
        q["day_low"] = lo if lo is not None and lo > 0 else None
    if prev:
        q["change_1d"] = px - prev
        q["change_1d_pct"] = (px / prev - 1) * 100
    if frame is not None and not getattr(frame, "empty", True) and "Volume" in frame.columns:
        v = frame["Volume"].dropna()
        v = v[[day_of(ts) == day for ts in v.index]]      # 그 거래일 거래량만
        # 합이 0 이면 '거래가 없었다' 가 아니라 '분봉이 거래량을 싣지 않았다' 다 —
        # 가격이 찍힌 날의 거래량 0 은 관측이 아니다 (지수·환율 분봉이 0 을 준다).
        # 0.0 으로 저장하면 화면·API 가 '거래 없음' 으로 읽는다 (§2.3). 모름은 None.
        if not v.empty and float(v.sum()) > 0:
            q["volume"] = float(v.sum())
    return q, day


def _yf_chart_one(ticker: str, interval: str):
    """야후 차트 요청 **한 번** — (분봉 프레임, 그 응답의 메타). 데이터 없는 심볼은 메타도 비어
    `_quote_from_intraday` 가 None 을 주고 `_poll_yf` 가 '데이터 없음' 으로 남긴다.

    `history_metadata` 속성은 쓰지 않는다. 그 속성은 받아 둔 메타에 tradingPeriods 가 없으면
    5d·1h 차트를 **한 번 더** 요청한다 — 데이터 없는 심볼(상장폐지·오타)은 메타가 비어 있어
    요청이 두 번 나가고, 두 번째가 KeyError('exchangeTimezoneName') 로 끝나 실패 사유가
    엉뚱하게 남았다 (2026-11-27 검토). 첫 요청이 받아 둔 메타를 그대로 읽는다 — 쓰는 칸
    (regularMarketPrice·regularMarketTime·previousClose·exchangeTimezoneName…)은 정리 전후가
    같다.
    """
    import yfinance as yf
    t = yf.Ticker(ticker)
    frame = t.history(period="2d", interval=interval, auto_adjust=True)
    ph = getattr(t, "_price_history", None)
    raw = getattr(ph, "_history_metadata", None) if ph is not None else None
    if isinstance(raw, dict):
        return frame, dict(raw)
    # yfinance 내부 모양이 바뀌었으면 공개 속성으로 (요청이 하나 더 나갈 수 있다)
    return frame, dict(t.history_metadata or {})


def _poll_yf(tickers: list[str], batch_size: int = 200, interval: str = "1m") -> dict:
    """yfinance 로 현재가·거래량 수집 — 티커마다 차트 요청 하나, 자기 거래소 기준.

    yf.download 도 안에서 티커마다 같은 요청을 보낸다. 다른 점은 응답을 **가장 흔한
    시간대 하나로 바꿔 합친다**는 것이다 — 그 프레임으로 날짜를 가르면 묶음 구성에 따라
    '전일' 이 바뀐다 (`_quote_from_intraday` 주석). 그래서 합치지 않고 티커마다 읽는다.
    """
    from concurrent.futures import ThreadPoolExecutor
    from backend.db.market_cache import _yf_sem
    out: dict[str, dict] = {}
    days: dict[str, object] = {}      # 티커 → 그 가격의 거래일 (한국 일봉 보정용)
    for i in range(0, len(tickers), batch_size):
        chunk = list(dict.fromkeys(tickers[i:i + batch_size]))
        failed: dict[str, str] = {}
        empty: list[str] = []

        def one(t):
            try:
                return t, _yf_chart_one(t, interval)
            except Exception as e:
                return t, e
        try:
            with _yf_sem:
                with ThreadPoolExecutor(max_workers=_yf_poll_threads(len(chunk))) as ex:
                    got = list(ex.map(one, chunk))
        except Exception as e:
            logger.warning(f"poll_quotes 배치 실패 ({chunk[:3]}...): {e}")
            continue
        for t, res in got:
            if isinstance(res, Exception):
                failed[t] = f"{type(res).__name__}: {str(res)[:120]}"
                continue
            try:
                q, day = _quote_from_intraday(t, *res)
            except Exception as e:
                failed[t] = f"{type(e).__name__}: {str(e)[:120]}"
                continue
            if q is None:
                empty.append(t)           # 빈 응답 — 없는 심볼·상장폐지
                continue
            out[t] = q
            days[t] = day
        if failed:
            logger.warning("poll_quotes 시세 실패 %d/%d종목 (예: %s)", len(failed), len(chunk),
                           "; ".join(f"{k}: {v}" for k, v in list(failed.items())[:3]))
        if empty:
            logger.warning("poll_quotes 데이터 없음 %d/%d종목 — 야후 차트 응답이 비었다 "
                           "(없는 심볼·상장폐지일 수 있다, 예: %s)",
                           len(empty), len(chunk), ", ".join(empty[:5]))
    _settle_kr_with_daily(out, days)
    return out


# 같은 날 일봉 종가를 공식 종가로 믿는 시각 (KST). 정규장은 15:30 동시호가로 끝나지만
# Yahoo 의 한국 시세는 약 20분 늦어, 그 전의 일봉은 동시호가 전 값일 수 있다.
# 규칙은 `market_calendar.KR_SETTLE_AT` 한 곳에 있다 — 이 튜플은 그 사본이다.
from backend.services.market_calendar import KR_SETTLE_AT as _KR_SETTLE_TIME  # noqa: E402
_KR_SETTLE_AT = (_KR_SETTLE_TIME.hour, _KR_SETTLE_TIME.minute)
# 같은 종목의 일봉을 다시 받는 최소 간격. 전일종가는 하루 내내 같고 확정 종가는 한 번
# 받으면 끝이다 — 매 조회마다 받으면 IP 단위로 막히는 yfinance 호출이 두 배가 된다.
# 메타데이터 재시도도 같은 간격이다 (`_kr_close_from_meta`).
_KR_DAILY_REFETCH_SEC = 300
_KR_DAILY_MAX_AGE_SEC = 12 * 3600
# 한 번의 정산에서 메타데이터를 새로 묻는 종목 수 상한. 메타는 종목당 요청 1회라,
# 일괄 갱신(refresh_tier1) 이 한국 종목 수백 개를 한꺼번에 넘기면 그만큼 두드린다.
# 넘친 종목은 이번에 1분봉 값으로 남고(pending) 다음 조회에서 이어 받는다.
_KR_META_MAX_PER_CALL = 20
# 티커 → {"at": 받은 시각, "rows": {날짜: (종가|None, 고가, 저가, 거래량)}} — 미조정 일봉.
# 종가가 None 인 행은 '그날 거래는 있었지만 공식 종가를 아직 모른다' 이다:
#   · 야후가 막 끝난 세션의 Close 를 NaN 으로 내려 준 행 (2026-11-24 실측 — 아래 메타 주석)
#   · 받은 시각에 아직 확정되지 않은 날(장중)의 행. 그 Close 는 그 순간의 현재가라
#     공식 종가로 남기면 마감 뒤에도 장중 값이 '종가' 로 나간다 (캐시가 12시간 산다).
#     고저·거래량도 장중 부분 값이라 함께 버린다.
_kr_daily: dict[str, dict] = {}
_kr_daily_lock = threading.Lock()
# (티커, 세션 날짜) → 메타데이터에서 읽은 공식 종가 기록 (`session_close_from_meta` 모양).
# 한 세션의 공식 종가는 바뀌지 않으므로 한 번 받으면 끝이다. 열흘 넘은 것은 지운다.
_kr_meta_close: dict[tuple, dict] = {}
# (티커, 세션 날짜) → 마지막 메타데이터 시도 시각. 실패해도 `_KR_DAILY_REFETCH_SEC` 안에는
# 다시 묻지 않는다.
_kr_meta_tried: dict[tuple, float] = {}


def _kr_day_is_settled(day) -> bool:
    """그 날의 일봉 종가를 공식 종가로 믿어도 되는가 (`market_calendar.is_kr_day_settled`)."""
    from backend.services.market_calendar import is_kr_day_settled
    return is_kr_day_settled(day)


def _kr_settle_epoch(day) -> float:
    """그 날의 확정 시각(16:00 KST) — epoch 초 (`market_calendar.kr_settle_datetime`)."""
    from backend.services.market_calendar import kr_settle_datetime
    return kr_settle_datetime(day).timestamp()


def _fv(v) -> Optional[float]:
    """유한한 0 이상 값만 값으로 친다 (NaN·음수는 '모름')."""
    f = _finite(v)
    return f if f is not None and f >= 0 else None


def _fetch_kr_daily(tickers: list[str]) -> None:
    """미조정 일봉 10일치를 받아 캐시에 넣는다. 실패는 로그만 — 호출자는 1분봉 값으로 남는다."""
    import time
    import pandas as pd
    import yfinance as yf
    from backend.db.market_cache import _yf_sem
    try:
        with _yf_sem:
            # threads=False — _yf_sem 아래에서는 스레드를 늘리지 않는다 (market_cache 주석).
            d = yf.download(tickers, period="10d", interval="1d", progress=False,
                            auto_adjust=False, threads=False)
    except Exception as e:
        logger.warning(f"한국 일봉 수집 실패 ({tickers[:3]}...): {e}")
        return
    if d is None or d.empty:
        logger.warning(f"한국 일봉 수집 실패 — 빈 응답 ({tickers[:3]}...)")
        return
    multi = hasattr(d.columns, "levels")
    now = time.time()
    with _kr_daily_lock:
        for t in tickers:
            try:
                bars = d.xs(t, axis=1, level=1) if multi else d
            except KeyError:
                continue
            rows = {}
            for ts, r in bars.iterrows():
                day = ts.date()
                close = r.get("Close")
                hi, lo, vol = r.get("High"), r.get("Low"), r.get("Volume")
                if not _kr_day_is_settled(day):
                    # 장중 행 — Close 는 그 순간의 현재가다. 날짜(거래가 있었다는 사실)만 남긴다.
                    rows[day] = (None, None, None, None)
                elif pd.notna(close):
                    rows[day] = (float(close), hi, lo, vol)
                elif any(pd.notna(x) for x in (hi, lo, vol)):
                    # 확정 뒤인데 Close 만 비었다 — 고저·거래량은 그날 값이다 (종가는 메타로 채운다).
                    rows[day] = (None, _fv(hi), _fv(lo), _fv(vol))
            _kr_daily[t] = {"at": now, "rows": rows}


def session_close_from_meta(meta: "dict | None") -> Optional[dict]:
    """야후 차트 메타데이터(`regularMarket*`) → 마지막 정규장 세션의 종가 기록. 못 만들면 None.

    돌려주는 모양: {"day": 거래소 현지 날짜, "at": 체결 시각, "close", "high", "low", "volume"}.
    고가·저가·거래량은 없으면 None 이다 (0 으로 채우지 않는다 — §2.3).

    **종가 메타데이터를 읽는 곳은 여기 하나다.** 종목 상세(`routers/ticker._bar_from_meta`)
    와 시세 정산(`_settle_kr_with_daily`)이 같은 규칙을 쓴다.

    왜 메타인가: 한국 종목은 막 끝난 세션의 일봉 Close 가 몇 시간씩 NaN 이다.
      · 2026-10-02 01:12 KST — 005930.KS 의 10-01 행이 OHLC 전부 NaN, Volume 만 있었다.
      · 2026-11-25 01:47 KST — 11-24 행이 Open·High·Low·Volume 은 있고 Close 만 NaN.
        같은 시각 메타는 코스피 5,006.03 · 코스닥 665.88 · 삼성전자 189,400 ·
        SK하이닉스 1,158,000 (네이버 공식 종가와 같다, 삼성전자 체결 시각 15:30:09)을 줬다.
    1분봉은 14:59 에서 끝나 동시호가가 빠진다 (그날 코스피 1분봉 마지막 값 5,038.81).
    """
    if not meta:
        return None
    from datetime import datetime
    from zoneinfo import ZoneInfo
    price = _finite(meta.get("regularMarketPrice"))
    ts = meta.get("regularMarketTime")
    if price is None or price <= 0 or ts is None:
        return None
    try:
        tz = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
    except Exception:
        tz = ZoneInfo("UTC")
    try:
        # yfinance 가 메타를 '정리' 하면 이 값이 Timestamp 가 되기도 한다 (format_history_metadata).
        at = ts.astimezone(tz) if hasattr(ts, "astimezone") else datetime.fromtimestamp(int(ts), tz)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    hi, lo = _finite(meta.get("regularMarketDayHigh")), _finite(meta.get("regularMarketDayLow"))
    # 거래량도 고저처럼 0 은 '모름' 이다. 2026-11-25 02:30 KST 부터 야후가 한국 일봉에서
    # 막 끝난 세션(11-24) 행을 통째로 빼면서 메타의 regularMarketDayHigh/Low/Volume 을
    # 전부 0 으로 줬다 — 같은 메타가 그 세션의 공식 종가(189,400)와 체결 시각은 줬다.
    # 체결이 있었던 세션의 거래량 0 은 관측이 아니다. 0.0 으로 넘기면 시세 정산이 그 값을
    # 스냅샷 거래량으로 써서 마감 뒤 한국 시세가 '거래량 0' 으로 나갔다 (§2.3).
    vol = _fv(meta.get("regularMarketVolume"))
    return {
        "day": at.date(), "at": at, "close": price,
        "high": hi if hi is not None and hi > 0 else None,
        "low": lo if lo is not None and lo > 0 else None,
        "volume": vol if vol is not None and vol > 0 else None,
    }


def fetch_session_close(ticker: str) -> Optional[dict]:
    """야후 차트 요청 **한 번**으로 메타데이터를 받아 `session_close_from_meta` 로 읽는다.

    `range=1d, interval=1h` 를 쓴다. 일봉 요청 뒤 `history_metadata` 를 읽으면 yfinance 가
    거래 시간표(tradingPeriods)를 채우려고 요청을 하나 더 보낸다 — 분봉 요청은 그것을
    같이 주므로 한 번에 끝난다 (2026-11-25 실측: 요청 1회). 예외는 호출자에게 올린다.
    """
    import yfinance as yf
    from backend.db.market_cache import _yf_sem
    with _yf_sem:
        t = yf.Ticker(ticker)
        t.history(period="1d", interval="1h", auto_adjust=False)
        meta = dict(t.history_metadata or {})
    return session_close_from_meta(meta)


def remember_official_close(ticker: str, rec: "dict | None") -> bool:
    """다른 경로(종목 상세)가 받은 메타 종가를 시세 정산과 나눠 쓴다. 저장했으면 True.

    한국 종목이고 그 날이 확정(16:00 KST 이후)된 기록만 받는다 — 장중 메타의
    regularMarketPrice 는 현재가라 종가가 아니다.
    """
    from backend.services.market_calendar import uses_kr_session_calendar
    if not rec or not uses_kr_session_calendar(ticker):
        return False
    day = rec.get("day")
    if day is None or rec.get("close") is None or not _kr_day_is_settled(day):
        return False
    with _kr_daily_lock:
        _kr_meta_close[(str(ticker).upper(), day)] = dict(rec)
    return True


def _kr_close_record(t: str, day) -> Optional[tuple]:
    """(종가, 고가, 저가, 거래량) — 그 날의 **공식** 종가를 알면. 모르면 None.

    일봉 종가가 먼저다. 없으면 메타 기록 — 고저·거래량은 일봉 행에 있으면 그 값을 쓴다
    (2026-11-24 삼성전자 거래량: 일봉 18,443,412 · 메타 17,079,045. 일봉이 하루 전체다).
    """
    c = _kr_daily.get(t)
    r = c["rows"].get(day) if c else None
    if r is not None and r[0] is not None:
        return r
    m = _kr_meta_close.get((t, day))
    if m is None:
        return None
    p = r if r is not None else (None, None, None, None)

    def pick(daily, meta):
        v = _fv(daily)
        return v if v is not None else meta
    return (m["close"], pick(p[1], m.get("high")), pick(p[2], m.get("low")),
            pick(p[3], m.get("volume")))


def _kr_close_from_meta(t: str, day, budget: list, failed: list) -> None:
    """일봉에 공식 종가가 없는 확정된 날 → 메타데이터로 받아 `_kr_meta_close` 에 넣는다.

    (티커, 날짜) 마다 `_KR_DAILY_REFETCH_SEC` 에 한 번만 묻는다. 메타의 체결 시각이 그
    세션 날짜가 아니면(다음 장이 이미 시작됐다 등) 쓰지 않는다. 실패하면 1분봉 값이
    남고 `kr_official_close_pending` 이 True 로 남는다 — 호출자가 모아서 로그를 남긴다.
    """
    import time
    key = (t, day)
    if key in _kr_meta_close:
        return
    now = time.time()
    with _kr_daily_lock:
        last = _kr_meta_tried.get(key)
        if last is not None and now - last < _KR_DAILY_REFETCH_SEC:
            return
        if budget[0] <= 0:
            failed.append((t, "이번 정산의 메타 조회 상한"))
            return
        budget[0] -= 1
        _kr_meta_tried[key] = now
    try:
        rec = fetch_session_close(t)
    except Exception as e:
        failed.append((t, f"{type(e).__name__}: {str(e)[:120]}"))
        return
    if rec is None:
        failed.append((t, "메타데이터에 regularMarketPrice/Time 이 없다"))
        return
    if rec["day"] != day:
        failed.append((t, f"메타 체결일 {rec['day']} ≠ 세션 {day}"))
        return
    with _kr_daily_lock:
        _kr_meta_close[key] = rec
        # 열흘 넘은 기록은 정리한다 (일봉 캐시 창과 같은 길이).
        cutoff = day.toordinal() - 10
        for k in [k for k in _kr_meta_close if k[1].toordinal() < cutoff]:
            _kr_meta_close.pop(k, None)
            _kr_meta_tried.pop(k, None)


def _kr_daily_needs_fetch(t: str, day) -> bool:
    import time
    c = _kr_daily.get(t)
    if c is None:
        return True
    age = time.time() - c["at"]
    if age >= _KR_DAILY_MAX_AGE_SEC:
        return True
    if age < _KR_DAILY_REFETCH_SEC or day is None:
        return False
    rows = c["rows"]
    missing_prev = not any(d < day and r[0] is not None for d, r in rows.items())
    # 메타로 공식 종가를 이미 알면 일봉을 다시 받을 이유가 없다.
    missing_close = _kr_day_is_settled(day) and _kr_close_record(t, day) is None
    return missing_prev or missing_close


def kr_latest_official_close(ticker: str) -> Optional[tuple]:
    """이 프로세스가 아는 가장 최근 **확정** 세션의 (날짜, 공식 종가). 모르면 None."""
    t = str(ticker).upper()
    c = _kr_daily.get(t)
    days = set(c["rows"]) if c else set()
    days |= {d for (k, d) in list(_kr_meta_close) if k == t}
    for d in sorted(days, reverse=True):
        if not _kr_day_is_settled(d):
            continue
        rec = _kr_close_record(t, d)
        if rec is not None:
            return d, float(rec[0])
    return None


def kr_session_record(ticker: str, day) -> Optional[dict]:
    """이 프로세스가 아는 그 날(확정 세션)의 공식 기록 {close, high, low, volume}. 모르면 None.

    종목 상세(`routers/ticker._bar_from_meta`)가 막 끝난 세션의 봉을 만들 때 쓴다. 시세 정산이
    이미 받은 값(일봉 행의 고저·거래량, 메타의 종가)을 다시 요청하지 않고 나눠 쓴다 —
    2026-11-25 02:30 KST 에 야후가 일봉에서 11-24 행을 빼고 메타의 고저를 0 으로 줬는데,
    이 프로세스는 01:47 에 받은 행(Close 만 빈 행)의 고저·거래량을 들고 있었다.

    네트워크를 쓰지 않는다. 값이 없는 칸(NaN·0 이하)은 None 이다 — 0 으로 채우지 않는다 (§2.3).
    """
    t = str(ticker).upper()
    try:
        if not _kr_day_is_settled(day):
            return None
    except Exception:
        logger.warning("한국 세션 확정 판정 실패 (%s, %s) — 공식 기록을 쓰지 않는다", t, day,
                       exc_info=True)
        return None
    rec = _kr_close_record(t, day)
    if rec is None:
        return None

    def _pos(v) -> Optional[float]:
        f = _finite(v)
        return f if f is not None and f > 0 else None
    close = _pos(rec[0])
    if close is None:
        return None
    return {"close": close, "high": _pos(rec[1]), "low": _pos(rec[2]), "volume": _pos(rec[3])}


def kr_official_close_pending(ticker: str) -> bool:
    """마지막 확정 세션의 공식 종가를 아직 받지 못했는가 (일봉에도 메타에도 없다).

    그 동안 스냅샷은 1분봉 값(동시호가 전)이다. 기록 시각만 보면 확정 이후 값으로
    보여 다음 장까지 그대로 나갈 수 있어, 받을 때까지 다시 조회하게 한다
    (`_predates_last_close`). 재수집 간격은 `_KR_DAILY_REFETCH_SEC` 가 막는다.

    캘린더(`last_completed_kr_session`)만 보지 않는다. KRX 캘린더는 시세의 Close 로
    개장일을 세는데, 막 끝난 세션의 Close 가 NaN 인 동안 다시 만들어지면 그날이 빠진다
    (2026-11-25 01:47 실측: 세 소스 모두 11-24 Close 가 NaN). 받은 일봉에 그 뒤의 거래
    흔적(종가 없는 행)이 있으면 그 날을 기준으로 본다.
    """
    from backend.services.market_calendar import last_completed_kr_session
    t = str(ticker).upper()
    try:
        day = last_completed_kr_session()
    except Exception:
        return False
    c = _kr_daily.get(t)
    if c:
        later = [d for d, r in c["rows"].items()
                 if d > day and r[0] is None and _kr_day_is_settled(d)]
        if later:
            day = max(later)
    if not _kr_day_is_settled(day):
        return False
    return _kr_close_record(t, day) is None


def _apply_change(q: dict) -> None:
    prev = q.get("prev_close")
    if prev:
        q["change_1d"] = q["price"] - prev
        q["change_1d_pct"] = (q["price"] / prev - 1) * 100


def _settle_kr_with_daily(out: dict, days: dict) -> None:
    """한국 티커의 전일종가·마감 후 가격을 **공식 종가**로 바로잡는다.

    Yahoo 의 한국 1분봉은 14:59 KST 에서 끝난다 — 15:20–15:30 동시호가가 빠진다.
    1분봉만으로 가격과 전일종가를 만들어서, 운영 상단 띠에 코스피가
    4,853.85 −4.55% 로 나갔다 (공식 종가 4,869.96 −5.21%, 전일종가도 5,084.99 ←
    실제 5,137.89). 같은 화면의 종목 상세는 일봉이라 −5.21% 였다 (ISSUES Q-1).

    - 전일종가: 그 세션 날짜보다 앞선 **일봉** 종가.
    - 가격·고저·거래량: 그 날이 확정됐으면(`_kr_day_is_settled`) 그날의 공식 종가.
      ① 미조정 일봉 종가. ② 확정 **뒤에** 받은 일봉인데도 Close 가 비었으면 차트
      메타데이터(`session_close_from_meta`). 2026-11-25 01:05~01:45 KST 에 11-24 일봉
      Close 가 NaN 이라 ①이 없었고, 상단 띠·현재가가 14:59 1분봉(코스피 5,038.81
      +7.01%, 공식 5,006.03 +6.32%)으로 나갔다. 장중에는 1분봉 그대로 둔다.
    일봉은 종목별로 캐시해 하루 몇 번만 받는다. 둘 다 못 받으면 1분봉 값이 남고
    `kr_official_close_pending` 이 다음 조회에서 다시 받게 한다.
    """
    from backend.services.market_calendar import uses_kr_session_calendar
    kr = [t for t in out if uses_kr_session_calendar(t)]
    if not kr:
        return
    need = [t for t in kr if _kr_daily_needs_fetch(t, days.get(t))]
    if need:
        _fetch_kr_daily(need)
    budget, failed = [_KR_META_MAX_PER_CALL], []
    for t in kr:
        c = _kr_daily.get(t)
        if not c or not c["rows"]:
            continue
        rows, q = c["rows"], out[t]
        day = days.get(t) or max(rows)
        prevs = [d for d, r in rows.items() if d < day and r[0] is not None]
        if prevs:
            q["prev_close"] = rows[max(prevs)][0]
        if _kr_day_is_settled(day):
            rec = _kr_close_record(t, day)
            # 확정 전에 받은 일봉에 종가가 없는 것은 당연하다 — 위에서 다시 받는다.
            # 확정 뒤에 받은 일봉에도 없을 때만 메타를 묻는다 (종목당 요청 1회).
            if rec is None and c["at"] >= _kr_settle_epoch(day):
                _kr_close_from_meta(t, day, budget, failed)
                rec = _kr_close_record(t, day)
            if rec is not None:
                close, hi, lo, vol = rec
                q["price"] = float(close)
                for k, v in (("day_high", hi), ("day_low", lo), ("volume", vol)):
                    # NaN·0 이하는 값이 아니다 — 공식 값을 모르면 덮지 않는다. 메타가 0 을 줄 때
                    # (session_close_from_meta 주석) 0.0 으로 덮어 '거래량 0' 이 나갔다.
                    if v is not None and v == v and float(v) > 0:
                        q[k] = float(v)               # 거래량은 동시호가 포함 일 거래량
        _apply_change(q)
    if failed:
        # 종목·날짜마다 `_KR_DAILY_REFETCH_SEC` 에 한 번만 시도하므로 이 로그도 그만큼만 난다.
        logger.warning(
            "한국 공식 종가를 못 받은 종목 %d개 — 1분봉 값(동시호가 전)으로 남고 %d초 뒤 다시 "
            "묻는다 (예: %s)", len(failed), _KR_DAILY_REFETCH_SEC,
            "; ".join(f"{t}: {why}" for t, why in failed[:3]))


def refresh_round_the_clock() -> int:
    """24시간 자산(원유·금·금리·환율·암호화폐) 갱신. 5분 주기로 호출."""
    from backend.services.market_calendar import us_market_status
    q = poll_quotes(ROUND_THE_CLOCK, batch_size=len(ROUND_THE_CLOCK))
    if not q:
        return 0
    status = us_market_status()
    return save_quotes(q, source="poll", session=status if status == "open" else "closed24h")


def refresh_tier1() -> int:
    """티어 1(S&P500 + 보유종목 + 지수·섹터ETF) 전량 갱신. 1분 주기로 호출.

    약 530종목 × 실측 23종목/초 ≈ 23초 → 60초 주기 안에 들어온다.
    (전 종목 11,483개는 1회 8.3분이라 불가능해 온디맨드 방식으로 분리했다.)
    """
    from backend.services.market_calendar import us_market_status
    from backend.services.ticker_universe import get_tier
    tickers = get_tier(1)
    if not tickers:
        return 0
    # bulk: 530종목을 종목당 1회인 FMP 로 돌면 분당 한도를 혼자 다 쓴다.
    q = poll_quotes(tickers, bulk=True)
    return save_quotes(q, source="poll", session=None)


# ─────────────────────────────────────────────────────────────────────────────
# ③ 온디맨드 조회 (검색·보유 종목) — DB 캐시 + 신선도 규칙
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_MAX_AGE = 60   # 초. 이보다 오래된 스냅샷은 출처(FMP·yfinance)에서 다시 받아온다.
# 한국 종목(.KS/.KQ·코스피/코스닥 지수)의 실시간가 수명 (2026-12-08, 운영자 승인 — 하루 1,000명 대비).
# 한국 실시간가는 yfinance 차트 요청뿐이고 yfinance 는 IP 단위로 막힌다 (CLAUDE §3). 60초면 장중
# 08:30–18:00 내내 고유 한국 종목마다 분당 한 건이 나갔다. 120초로 늘려 절반으로 줄인다.
# 미국은 그대로 60초다 (FMP 분당 한도 안이고, 화면의 미국 '실시간' 뜻을 바꾸지 않는다 — §2.7 티커별).
# 호출자가 기본(60초)보다 **엄격한** 값을 주면 그 값을 따른다 (`live_max_age`).
KR_LIVE_MAX_AGE = 120


def live_max_age(ticker: str, max_age: float = DEFAULT_MAX_AGE) -> float:
    """이 티커의 실시간 스냅샷을 '신선하다' 고 볼 상한(초).

    **지금 가격이 움직이는**(08:30–18:00 KST) 한국 종목만 `KR_LIVE_MAX_AGE` 까지 늘린다 — 단, 호출자가
    기본보다 엄격한 값(max_age < 60)을 줬으면 그 값을 따른다. 미국·그 밖은 max_age 그대로.
    장 밖의 한국 종목도 예전 60초 그대로다: 그때의 재수집은 '마지막 종가 이후 값'(`_predates_last_close`)
    으로 이 프로세스의 공식 종가 기록을 채우는 일이고, 장중에 표식을 못 잡아 정산 경로를 안 돈
    인스턴스는 18:00 직후 그 기록이 비어 있다 (`settled_closes`) — 늘리면 그 공백이 두 배가 된다.
    `get_quotes` 의 재수집 판정과, 받은 값을 실시간으로 내보낼지 거르는 쪽(`live_prices._get_live_prices`)이
    **같은 이 함수**를 써야 한다 — 둘이 어긋나면 get_quotes 는 다시 받지 않은 90초짜리 한국 값을
    호출자는 '묵었다' 로 버린다.
    """
    if max_age >= DEFAULT_MAX_AGE and _kr_shared_poll(ticker):
        return max(float(max_age), float(KR_LIVE_MAX_AGE))
    return max_age


def _read_snapshot(tickers: list[str]) -> dict[str, dict]:
    """market_snapshot 에서 티커별 시세 + 경과 시간(age_sec) 조회.

    일별 관측값 행(source `eod:날짜`)에는 `as_of`·`daily` 가 붙는다 (`_with_as_of`) —
    age_sec 는 '받은 지 몇 초' 지 '관측한 지 몇 초' 가 아니다."""
    from backend.db import get_conn, is_available
    if not is_available() or not tickers:
        return {}
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT ticker, price, change_1d, change_1d_pct, volume,
                          day_high, day_low, prev_close, session, source,
                          EXTRACT(EPOCH FROM (NOW() - updated_at))
                   FROM market_snapshot WHERE ticker = ANY(%s)""",
                (tickers,),
            )
            cols = ("price", "change_1d", "change_1d_pct", "volume",
                    "day_high", "day_low", "prev_close", "session", "source", "age_sec")
            return {r[0]: _with_as_of(dict(zip(cols, r[1:]))) for r in cur.fetchall()}


def _is_fresh(snap: dict, max_age: int) -> bool:
    age = snap.get("age_sec")
    return age is not None and age <= max_age


def _tickers_missing_last_close(tickers: list[str]) -> list[str]:
    """마지막 확정 거래일 종가가 DB(market_prices)에 없는 미국 종목 목록.

    장외 시간에는 가격이 움직이지 않으므로 _can_move() 가 재수집을 막는다.
    하지만 그 캐시가 **며칠 전 종가**일 수도 있다 (티어1 이 아닌 종목은 스케줄러가
    갱신하지 않으므로 흔한 상황). 이 경우 '변하지 않는다'와 '최신이다'는 다르다.
    → 확정 종가 보유 여부를 별도로 확인해 누락된 종목만 수집 대상으로 돌린다.
    """
    from backend.services.market_calendar import (
        last_completed_session, uses_us_session_calendar,
    )
    us = [t for t in tickers if uses_us_session_calendar(t)]
    if not us:
        return []
    have = last_stored_dates(us)
    if have is None:
        return []
    target = last_completed_session()
    return [t for t in us if have.get(t) is None or have[t] < target]


def last_stored_dates(tickers: list[str]) -> "dict | None":
    """market_prices 에 저장된 티커별 마지막 종가 날짜. DB 가 없으면 None (모름 ≠ 비어 있음)."""
    from backend.db import get_conn, is_available
    if not tickers:
        return {}
    if not is_available():
        return None
    # 종목마다 키 (ticker, price_date) 의 맨 끝 한 칸만 읽는다 (Index Only Scan). 예전의
    # `MAX(price_date) … GROUP BY ticker` 는 종목의 5년치 행을 전부 읽었다 — 개발 DB 실측
    # 8종목 7.0ms → 0.15ms, 120종목 66ms → 1.2ms, 결과 같음 (2026-12-04). 보유 평가·시세 백필이
    # 요청마다 부르는 질의다. 행이 없는 종목은 예전처럼 결과에 없다.
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT t.ticker, m.price_date
                   FROM (SELECT DISTINCT unnest(%s::text[]) AS ticker) t
                   CROSS JOIN LATERAL (
                       SELECT p.price_date FROM market_prices p
                       WHERE p.ticker = t.ticker
                       ORDER BY p.price_date DESC LIMIT 1) m""",
                (list(tickers),),
            )
            return {r[0]: r[1] for r in cur.fetchall()}


# (티커, 세션 날짜) → 확인된 확정 종가. 한 세션의 종가는 바뀌지 않으므로 한 번 확인하면
# 다음 세션까지 그대로 쓴다 — 스냅샷 조회가 한 번 실패했다고 평가 프레임에서 그 날이
# 빠졌다 들어왔다 하지 않게 (같은 요청 두 번에 1W 가 갈리던 것과 같은 모양이 된다).
_settled_seen: dict[tuple, float] = {}


def settled_closes(tickers: list[str]) -> dict[str, tuple]:
    """가격이 더는 움직이지 않는 종목의 **마지막 확정 세션** 종가. {티커: (날짜, 종가)}.

    보유 평가(`live_prices`)가 'DB 에 아직 그 세션 행이 없는' 동안 쓰는 값이다. 실시간
    주입은 `price_can_move` 로 막혀 있어서, 장이 닫힌 뒤 수집기가 그 날 종가를 DB 에
    넣기 전까지는 보유·1DAY 가 전 세션 종가에 머물렀다 — 같은 화면의 상단 띠·현재가는
    이미 그 세션 종가였다 (2026-11-25 01:05 KST, 한국 11-24 세션: 보유 표는 11-23).

    대상은 확정 종가가 있는 종목(`uses_session_calendar`) 중 지금 움직일 수 없는 것.
      · 한국 — 이 프로세스가 받은 공식 종가 기록(일봉 또는 메타)의 날짜와 값.
        캘린더가 아니라 기록의 날짜를 쓴다 (`kr_official_close_pending` 주석).
      · 미국 — 스냅샷이 그 세션 확정(마감 + 20분, 조기 폐장일 13:20 ET) **뒤에** 기록됐을 때만 그 값.
    스냅샷이 옛 값이면 `get_quotes` 가 그 규칙대로 한 번 다시 받는다 (세션마다 한 번).
    """
    from backend.services.market_calendar import (
        last_completed_kr_session, last_completed_session, price_can_move,
        uses_kr_session_calendar, uses_session_calendar,
    )
    syms = sorted({str(t).upper().strip() for t in tickers if t})
    syms = [t for t in syms if uses_session_calendar(t) and not price_can_move(t)]
    if not syms:
        return {}
    out: dict[str, tuple] = {}
    try:
        us_day = last_completed_session()
    except Exception:
        logger.warning("미국 마지막 확정 세션 판정 실패 — 미국 확정 종가를 쓰지 않는다", exc_info=True)
        us_day = None
    try:
        kr_day = last_completed_kr_session()
    except Exception:
        logger.warning("한국 마지막 확정 세션 판정 실패 — 기록 날짜만으로 본다", exc_info=True)
        kr_day = None
    # 이미 확인한 것은 다시 묻지 않는다.
    ask = []
    for t in syms:
        if uses_kr_session_calendar(t):
            ask.append(t)                         # 프로세스 기록을 읽으면 된다 (아래)
        elif us_day is not None and (t, us_day) in _settled_seen:
            out[t] = (us_day, _settled_seen[(t, us_day)])
        else:
            ask.append(t)
    quotes = get_quotes(ask, backfill=False, interval="5m") if ask else {}
    for t in ask:
        if uses_kr_session_calendar(t):
            rec = kr_latest_official_close(t)
            if rec is None:
                continue
            day, close = rec
            if kr_day is not None and day < kr_day:
                continue                          # 그 세션 공식 종가를 아직 모른다 (pending)
            out[t] = (day, close)
            continue
        q = quotes.get(t)
        if not q or us_day is None:
            continue
        px = _finite(q.get("price"))
        if px is None or px <= 0 or _predates_last_close(t, q):
            continue
        out[t] = (us_day, px)
        _settled_seen[(t, us_day)] = px
    if len(_settled_seen) > 5000:                 # 세션이 바뀐 옛 항목 정리
        for k in [k for k in _settled_seen if k[1] != us_day]:
            _settled_seen.pop(k, None)
    return out


def backfill_last_close(tickers: list[str]) -> int:
    """확정 종가가 누락된 종목을 받아 market_prices + snapshot 에 반영.

    출처는 price_source.route() — FMP·국채 경로는 FMP 일봉(최근 5주), 나머지는
    yfinance(1mo). market_prices 저장은 save_prices_to_db 의 캘린더 가드를
    통과하므로 비거래일·미확정 당일 행은 애초에 기록되지 않는다.
    """
    import pandas as pd
    from datetime import date, timedelta
    from backend.db.market_cache import save_prices_to_db
    from backend.services.market_calendar import last_completed_session
    from backend.services.price_source import route, fetch_frames

    if not tickers:
        return 0
    via_fmp = [t for t in tickers if route(t)[0] in ("fmp", "treasury")]
    via_yf = [t for t in tickers if t not in set(via_fmp)]

    parts: list = []
    if via_fmp:
        # fetch_frames 는 실패 종목을 스스로 로그로 남긴다.
        frames, _errors = fetch_frames(via_fmp, date.today() - timedelta(days=35))
        cols = {t: df["close"] for t, df in frames.items() if not df.empty}
        if cols:
            parts.append(pd.DataFrame(cols))
    if via_yf:
        yf_close = _backfill_download_yf(via_yf)
        if yf_close is not None:
            parts.append(yf_close)
    if not parts:
        return 0
    close = pd.concat(parts, axis=1)
    close = close.loc[:, ~close.columns.duplicated()].sort_index()
    close = close.dropna(how="all")
    if close.empty:
        return 0

    save_prices_to_db(close)          # 일별 확정 종가 반영

    # 스냅샷도 확정 종가 기준으로 맞춘다 (장외에 보이는 값이 최신 종가가 되도록)
    target = pd.Timestamp(last_completed_session())
    quotes: dict[str, dict] = {}
    for t in close.columns:
        s = close[t].dropna()
        s = s[s.index.normalize() <= target]
        if s.empty:
            continue
        px = float(s.iloc[-1])
        prev = float(s.iloc[-2]) if len(s) >= 2 else None
        q = {"price": px, "prev_close": prev}
        if _daily_only(str(t)):
            q["as_of"] = str(s.index[-1])[:10]     # 일별 관측일을 지킨다 (`_daily_only`)
        if prev:
            q["change_1d"] = px - prev
            q["change_1d_pct"] = (px / prev - 1) * 100
        quotes[str(t)] = q
    if quotes:
        save_quotes(quotes, source="close", session="closed")
    return len(quotes)


def _backfill_download_yf(tickers: list[str]):
    """backfill_last_close 의 yfinance 쪽. 종가 프레임, 실패·빈 결과면 None."""
    import yfinance as yf
    from backend.db.market_cache import _yf_sem
    try:
        with _yf_sem:
            data = yf.download(
                tickers, period="1mo", progress=False, auto_adjust=True, threads=False,
            )
    except Exception as e:
        logger.warning(f"backfill_last_close 다운로드 실패: {e}")
        return None
    if data is None or data.empty:
        return None
    multi = hasattr(data.columns, "levels")
    return data["Close"] if multi else data[["Close"]].rename(columns={"Close": tickers[0]})


# 미국 종가가 확정됐다고 보는 시각 — 그날 정규장 마감(`market_calendar.us_close_datetime`,
# 조기 폐장일 13:00 ET) 뒤 여유를 둔다 (마감 직후 값은 수정될 수 있다). 예전에는 16:20 ET
# 고정이라 조기 폐장일(13:00)의 13:20~16:20 값도 '확정 전' 으로 읽혀 한 번 더 받았다.
_US_SETTLE_MARGIN_MIN = 20
_OTHER_MAX_IDLE_SEC = 6 * 3600   # 시장 캘린더가 없는 심볼(해외 지수 등)이 닫혀 있을 때의 상한


def _predates_last_close(ticker: str, snap: dict) -> bool:
    """캐시 값이 그 시장의 **마지막 종가 확정 시각보다 먼저** 기록됐는가.

    가격이 움직일 수 없는 시간(주말·심야)에는 재수집하지 않는 것이 규칙인데,
    '변하지 않는다' 와 '최신이다' 는 다르다. 움직이는 시간 동안 아무도 화면을
    열지 않으면 캐시에는 그 전 값이 남고, 장이 닫힌 뒤에는 그 옛 값이 계속
    나갔다 — 2026-11-22(토) 운영에서 S&P 500 이 목요일 값 7,306 으로 보였다
    (금요일 종가 6,910, -3.7%). 상단 시세와 종목 추가 폼의 현재가가 같은 원인이었다.
    한 번 받아 오면 그 뒤 기록 시각이 확정 시각 이후가 되므로 다시 부르지 않는다.
    """
    from datetime import datetime, timedelta, timezone
    from backend.services.market_calendar import (
        ET, KST, fx_weekend_closed_since, is_fx_ticker, kr_settle_datetime,
        last_completed_session, last_settled_kr_session, us_close_datetime,
        uses_kr_session_calendar, uses_us_session_calendar,
    )
    age = snap.get("age_sec")
    if age is None:
        return True
    written = datetime.now(timezone.utc) - timedelta(seconds=float(age))
    try:
        if uses_kr_session_calendar(ticker) and KST is not None:
            if kr_official_close_pending(ticker):
                return True           # 공식 종가를 아직 못 받았다 — 1분봉 값은 확정값이 아니다
            # 15:30 캘린더가 아니라 16:00 확정 세션 — 15:30~16:00 에 물으면 오늘 16:00(미래)이
            # 기준이 돼 무엇이든 '확정 전' 으로 읽힌다.
            settled = kr_settle_datetime(last_settled_kr_session())
        elif is_fx_ticker(ticker):
            # 주말 휴장 중이면 휴장 시작(금 17:00 ET) 전에 기록된 값만 다시 받는다 (Q-4).
            closed_at = fx_weekend_closed_since()
            if closed_at is None:
                return float(age) > _OTHER_MAX_IDLE_SEC
            settled = closed_at
        elif uses_us_session_calendar(ticker) and ET is not None:
            settled = (us_close_datetime(last_completed_session())
                       + timedelta(minutes=_US_SETTLE_MARGIN_MIN))
        else:
            return float(age) > _OTHER_MAX_IDLE_SEC
    except Exception as e:
        # 판단을 못 하면 한 번 더 받는 쪽으로 간다 — 옛 값을 최신처럼 내보내는 것보다 낫다.
        logger.warning("마지막 종가 시각 판단 실패 (%s) — 재수집한다: %s", ticker, e)
        return True
    return written < settled


def _can_move(ticker: str) -> bool:
    """지금 이 티커의 가격이 변할 수 있는지.

    · 미국 주식 → 프리마켓 04:00 ~ 애프터마켓 20:00 ET
      (정규장 마감 후에도 시간외 거래로 가격이 실제로 움직이므로 16:00 이 아니라 20:00)
    · 한국 주식 → 시간외 포함 08:30 ~ 18:00 KST 평일
    · 그 외(암호화폐·환율·선물·해외지수) → 항상 True

    가격이 변할 수 없는 시간대에는 1분 규칙을 적용하지 않는다 — 값이 고정인데
    매 검색마다 yfinance 를 호출하면 요청만 늘고 차단 위험이 커진다.

    예전에는 '미국이냐 아니냐'로만 갈라, .KS/.KQ 가 24시간 자산과 같은 취급을
    받았다. 한국 주식은 09:00~15:30 에만 거래되는데도 밤이든 주말이든 60초마다
    다시 받아 오고 있었다 — 하루 스무 시간 넘게 의미 없는 호출이다.
    """
    from backend.services.market_calendar import price_can_move
    return price_can_move(ticker)


# ── 받는 중인 티커 (프로세스 안 단일 수집) ────────────────────────────────────
#
# market_snapshot 이 60초 공용 캐시라 사용자가 늘어도 출처 호출은 심볼 수에 비례한다.
# 다만 60초가 지나는 순간 같은 티커를 여는 요청 N 개는 모두 '오래됨' 을 보고 N 번 받았다
# (FMP quote 는 종목당 1회 호출이라 그대로 분당 한도를 깎는다). 같은 프로세스에서 이미
# 받는 중인 티커는 그 요청이 끝나기를 기다렸다가 스냅샷을 다시 읽는다.
# 인스턴스 사이 중복은 **한국 종목에서만** 막는다 (`_kr_lease_*`, 2026-12-08) — yfinance 는 IP
# 단위로 막혀 인스턴스 수만큼 곱해진 요청이 그대로 차단 위험이 된다. 미국(FMP)은 키 하나의 분당
# 한도 안이라 예전처럼 둔다 (표식 왕복만큼 시세 경로가 느려진다).
_POLL_WAIT_SEC = 15
_poll_inflight: dict[str, threading.Event] = {}
_poll_inflight_lock = threading.Lock()


def _poll_dedup_begin(stale: list[str]) -> tuple[list[str], dict[str, threading.Event]]:
    """(내가 받을 티커, 남이 받는 중인 티커 → 끝남 신호)."""
    ev = threading.Event()
    mine: list[str] = []
    waited: dict[str, threading.Event] = {}
    with _poll_inflight_lock:
        for t in stale:
            other = _poll_inflight.get(t)
            if other is not None:
                waited[t] = other
            else:
                _poll_inflight[t] = ev
                mine.append(t)
    return mine, waited


def _poll_dedup_end(mine: list[str]) -> None:
    evs = set()
    with _poll_inflight_lock:
        for t in mine:
            ev = _poll_inflight.pop(t, None)
            if ev is not None:
                evs.add(ev)
    for ev in evs:
        ev.set()


def _poll_dedup_wait(waited: dict[str, threading.Event]) -> list[str]:
    """남이 받는 티커를 기다린다. 제때 끝난 티커 목록 (그 스냅샷을 다시 읽는다)."""
    deadline = time.monotonic() + _POLL_WAIT_SEC
    done = []
    for t, ev in waited.items():
        if ev.wait(timeout=max(0.0, deadline - time.monotonic())):
            done.append(t)
        else:
            logger.warning("다른 요청의 시세 조회가 %ds 안에 안 끝났다 (%s) — 있는 스냅샷으로 응답한다",
                           _POLL_WAIT_SEC, t)
    return done


# ── 한국 실시간가: 인스턴스 사이 단일 수집 (2026-12-08) ───────────────────────────
#
# 장중(08:30–18:00 KST) 한국 종목은 스냅샷이 묵을 때마다 인스턴스마다 yfinance 차트 요청을 보냈다.
# market_snapshot 이 이미 인스턴스 사이 공용 캐시이므로, 출처를 부르기 **전에** 표식
# (common_cache 'lease:live_quote:KR:<티커>' — shared_cache 와 같은 `try_lease_many`, 키 정렬
# 잠금)을 잡은 인스턴스만 받는다. 못 잡은 쪽은 그 인스턴스가 스냅샷에 쓰기를 기다렸다가 DB 값을 쓴다.
#   · 받는 동안 표식은 shared_cache 의 심장박동이 민다 — 받던 인스턴스가 죽으면 LEASE_SECONDS 안에 풀린다.
#   · 실패는 '<키>::neg' 로 짧게(`_KR_LIVE_NEG_TTL`)만 기억한다 — 막힌 출처를 인스턴스 수만큼
#     두드리지 않는다. 그 동안 나가는 값은 **묵은 스냅샷 그대로**(진짜 age_sec)다 — 호출자
#     (`live_prices`)가 나이를 보고 실시간에서 뺀다 (§2.3: 실패를 새 값처럼 보이게 하지 않는다).
#   · DB 를 못 쓰면(로컬·테스트·장애) 예전처럼 이 프로세스가 직접 받는다 — 비용 절감 장치라 열린다.
#   · 열린 트랜잭션 안이면 표식이 커밋 전까지 남에게 안 보이므로 잡지 않고 직접 받는다.
# 대상은 **지금 가격이 움직이는** 한국 종목뿐이다. 장 밖의 '마지막 종가 이후 값' 재수집
# (`_predates_last_close`)은 이 프로세스의 공식 종가 기록(`_kr_daily`·`_kr_meta_close`)을 채우는
# 일이기도 해서 각자 받는다 — 남이 쓴 스냅샷만 읽으면 그 기록이 비어 `settled_closes` 가 빈다.
#
# **남의 실패·느림으로 묵은 값을 줄 때는 `retry_after_sec` 를 붙인다.** 호출자(`live_prices`)는 못 받은
# 종목을 300초(`_LIVE_RETRY_FAIL`) 동안 다시 묻지 않는데, 그건 '이 인스턴스가 받으려다 실패했다' 는
# 뜻이다. 남의 실패 표식(최대 60초)이나 기다림 시간 초과로 묵은 값을 받은 인스턴스까지 300초를 걸면
# 한 인스턴스의 차단·지연이 모든 인스턴스의 한국 보유를 5분 동안 종가로 만든다 — 그 값의 남은 대기만 알린다.
#
# shared_cache 와의 결합: 심장박동은 shared_cache 의 비공개 `_hold`/`_unhold`/`LEASE_SECONDS` 를 그대로
# 쓴다 (같은 스레드 하나로 표식을 민다). 그쪽의 표식 수명이나 심장박동 규칙이 바뀌면 여기 대기 상한
# (`_kr_lease_wait_sec` — 표식 수명보다 길어야 죽은 쪽을 넘겨받는다)도 같이 본다.
_KR_LIVE_KEY = "live_quote:KR:"
_KR_LIVE_NEG_TTL = 60
# 기다리는 상한 = 표식 수명 × 이 배수. 표식 수명(LEASE_SECONDS)과 같으면 받던 쪽이 죽었을 때 표식이
# 풀리기 전에(심장박동 직후 죽으면 남은 수명이 거의 LEASE_SECONDS) 기다림이 먼저 끝나 넘겨받지 못한다.
_KR_LEASE_WAIT_FACTOR = 1.5
_KR_LEASE_TICK = 0.25          # 첫 대기 간격 — 매번 1.5배, `_KR_LEASE_TICK_MAX` 까지
_KR_LEASE_TICK_MAX = 1.0
# 기다림이 시간 초과로 끝났을 때 호출자에게 알리는 재시도 대기(초) — 받던 쪽이 느렸을 뿐이다.
_KR_WAIT_TIMEOUT_RETRY = 15
_NEG_SUFFIX = "::neg"          # shared_cache.NEG_SUFFIX 와 같은 꼴


def _kr_lease_wait_sec() -> float:
    """다른 인스턴스가 받는 한국 시세를 기다리는 상한(초) — 표식 수명보다 길게."""
    return _KR_LEASE_WAIT_FACTOR * _lease_seconds()


def _with_retry_after(snap: dict, seconds: float) -> dict:
    """남의 실패·느림으로 묵은 값을 줄 때 — 호출자가 그 종목을 얼마 뒤 다시 물으면 되는지."""
    q = dict(snap)
    q["retry_after_sec"] = max(1.0, float(seconds))
    return q


def _kr_live_key(ticker: str) -> str:
    return _KR_LIVE_KEY + str(ticker).upper()


def _kr_shared_poll(ticker: str) -> bool:
    """인스턴스 사이 단일 수집 대상인가 — 한국 종목이고 지금 가격이 움직인다."""
    from backend.services.market_calendar import uses_kr_session_calendar
    return uses_kr_session_calendar(ticker) and _can_move(ticker)


class _KrLease:
    """한 번의 get_quotes 가 쥔 한국 표식들. token 이 None 이면 표식 없이 직접 받는다."""

    def __init__(self) -> None:
        import uuid
        self.token = uuid.uuid4().hex
        self.held: list[str] = []          # 표식을 쥔 티커 (끝나면 풀어야 한다)

    def hold(self, tickers: list[str]) -> None:
        from backend.services.shared_cache import LEASE_SECONDS, _hold
        if tickers:
            self.held += tickers
            _hold([_kr_live_key(t) for t in tickers], self.token, LEASE_SECONDS)

    def finish(self, tickers: list[str], got: dict) -> None:
        """받기를 끝낸 티커들의 표식을 푼다. 못 받은 티커는 실패 표식과 같은 문장에."""
        from backend.db.market_cache import save_and_release
        from backend.services.shared_cache import _unhold
        mine = [t for t in tickers if t in self.held]
        if not mine:
            return
        self.held = [t for t in self.held if t not in mine]
        keys = [_kr_live_key(t) for t in mine]
        _unhold(keys, self.token)
        failed = [t for t in mine if t not in got]
        rows = [(_kr_live_key(t) + _NEG_SUFFIX, True, _KR_LIVE_NEG_TTL) for t in failed]
        if failed:
            logger.warning("한국 실시간가를 못 받았다 %d종목 — %d초 동안 모든 인스턴스가 다시 부르지 않고 "
                           "묵은 스냅샷(실제 나이)으로 응답한다 (예: %s)",
                           len(failed), _KR_LIVE_NEG_TTL, ", ".join(failed[:5]))
        # 스냅샷은 이미 커밋됐다 (save_quotes) — 표식을 푸는 순간 기다리는 쪽이 새 값을 본다.
        save_and_release(rows, keys, self.token)      # 실패는 market_cache 가 로그로 남긴다


def _kr_lease_begin(tickers: list[str],
                    lease: _KrLease) -> tuple[list[str], list[str], dict[str, float]]:
    """(지금 받을 티커, 남이 받는 중이라 기다릴 티커, {최근 실패라 묵은 값으로 둘 티커: 실패 표식 남은 초}).

    받을 티커 중 표식을 잡은 것은 lease.held 에 들어간다 (끝나면 `_KrLease.finish`).
    """
    if not tickers:
        return [], [], {}
    from backend.db import ambient_connection
    from backend.db.market_cache import get_common_entries, try_lease_many
    if ambient_connection() is not None:
        return list(tickers), [], {}
    keys = {t: _kr_live_key(t) for t in tickers}
    rows = get_common_entries([k + _NEG_SUFFIX for k in keys.values()])
    if rows is None:
        return list(tickers), [], {}           # DB 를 못 읽는다 — 직접 받는다 (market_cache 가 로그)
    negs = {t: _neg_left(rows[keys[t] + _NEG_SUFFIX]) for t in tickers if keys[t] + _NEG_SUFFIX in rows}
    rest = [t for t in tickers if t not in negs]
    if negs:
        logger.info("한국 실시간가 최근 실패 %d종목 — 실패 표식이 풀릴 때까지 묵은 스냅샷으로 응답 (예: %s)",
                    len(negs), ", ".join(list(negs)[:5]))
    if not rest:
        return [], [], negs
    got = try_lease_many([keys[t] for t in rest], _lease_seconds(), lease.token)
    if got is None:
        return rest, [], negs                   # 표식을 못 쓴다 — 직접 받는다
    owned = [t for t in rest if keys[t] in got]
    contended = [t for t in rest if keys[t] not in got]
    lease.hold(owned)
    return owned, contended, negs


def _neg_left(entry) -> float:
    """get_common_entries 의 (값, 남은 초) 에서 실패 표식의 남은 수명. 모르면 표식 수명 전체."""
    left = entry[1] if entry else None
    return float(left) if left is not None and left > 0 else float(_KR_LIVE_NEG_TTL)


def _lease_seconds() -> float:
    from backend.services.shared_cache import LEASE_SECONDS
    return LEASE_SECONDS


def _poll_and_save(tickers: list[str], interval: str) -> dict[str, dict]:
    """출처에서 받아 market_snapshot 에 쓰고, 스냅샷에서 다시 읽은 것과 같은 모양으로 돌려준다."""
    from backend.services.market_calendar import market_session
    if not tickers:
        return {}
    fresh = poll_quotes(tickers, interval=interval)
    out: dict[str, dict] = {}
    if fresh:
        save_quotes(fresh, source="poll", session=None)
        for t, q in fresh.items():
            q = dict(q)
            q["age_sec"] = 0.0
            # 스냅샷에서 다시 읽은 것과 같은 모양 — 일별 관측값은 as_of·daily 가 남는다.
            q["source"] = _source_for(q, "poll")
            q["session"] = market_session(t)
            out[t] = _with_as_of(q)
    return out


def _kr_recheck_after_lease(mine: list[str], limits: dict[str, float],
                            lease: _KrLease) -> tuple[list[str], dict[str, dict]]:
    """표식을 막 잡은 티커의 스냅샷을 다시 읽는다 → (아직 받아야 할 티커, 그새 신선해진 스냅샷).

    스냅샷을 읽은 뒤·표식을 잡기 전에 받던 인스턴스가 쓰고 풀었을 수 있다 — 그러면 표식은 비어
    있고 값은 이미 새것이다. 다시 읽지 않으면 방금 받은 값을 또 받는다. 신선해진 티커는 표식만 푼다.
    다시 읽기가 실패하면 받는 쪽으로 간다 (중복 한 번이 묵은 값을 내보내는 것보다 낫다 — 로그는 남긴다).
    """
    if not mine:
        return [], {}
    try:
        again = _read_snapshot(mine)
    except Exception:
        logger.warning("한국 실시간가 표식을 잡은 뒤 스냅샷 재확인 실패 — %d종목을 그대로 받는다",
                       len(mine), exc_info=True)
        return list(mine), {}
    done = {t: s for t, s in again.items() if t in mine and _is_fresh(s, limits[t])}
    if done:
        lease.finish(list(done), done)
    return [t for t in mine if t not in done], done


def _kr_lease_wait(pending: list[str], limits: dict[str, float], lease: _KrLease,
                   interval: str, seen: dict[str, dict]) -> dict[str, dict]:
    """다른 인스턴스가 받는 한국 티커를 기다린다. {티커: 스냅샷} — 못 받은 것은 마지막으로 본 값.

    seen 은 이미 읽어 둔 스냅샷이다 (마지막으로 본 값의 출발점).
    틱마다 스냅샷을 읽어 신선해진 티커를 거두고, 남은 티커의 표식·실패 표식을 한 문장으로 본다.
      · 표식이 값 없이 사라졌다 — 실패 표식이 있으면 묵은 값 그대로(받던 쪽이 실패했다),
        없으면 표식을 잡고, 스냅샷을 **다시 읽은 뒤**(`_kr_recheck_after_lease`) 여전히 묵었으면 받는다
        (받던 쪽이 저장 없이 끝났거나 죽었다).
      · DB 를 못 읽는다 — 직접 받는다. 스냅샷 읽기가 예외면 마지막으로 본 값으로 끝낸다 (경고 로그).
      · `_kr_lease_wait_sec()`(표식 수명 × 1.5)가 지났다 — 마지막으로 본 스냅샷(실제 나이)으로 응답한다.
    남의 실패·느림으로 묵은 값을 주는 티커에는 `retry_after_sec` 가 붙는다 (위 주석).
    틱은 점점 늘리되(`_KR_LEASE_TICK` × 1.5, `_KR_LEASE_TICK_MAX` 까지) 남이 쥔 표식이 끝나는 시각을
    넘기지 않는다 — 죽은 쪽 표식이 풀리자마자 넘겨받는다.
    """
    from backend.db.market_cache import _LEASE_PREFIX, get_common_entries, try_lease_many
    out: dict[str, dict] = {}
    last = dict(seen)
    retry: dict[str, float] = {}          # 남의 실패·느림으로 묵은 값을 줄 티커 → 재시도 대기(초)
    wait = _kr_lease_wait_sec()
    deadline = time.monotonic() + wait
    tick = nap = _KR_LEASE_TICK
    while pending:
        left = deadline - time.monotonic()
        if left <= 0:
            logger.info("다른 인스턴스가 받는 한국 실시간가 %d종목이 %.0f초 안에 안 들어왔다 — 있는 "
                        "스냅샷(실제 나이)으로 응답하고 %d초 뒤 다시 물으라고 알린다 (예: %s)",
                        len(pending), wait, _KR_WAIT_TIMEOUT_RETRY, ", ".join(pending[:5]))
            retry.update({t: _KR_WAIT_TIMEOUT_RETRY for t in pending})
            break
        time.sleep(max(0.0, min(nap, left)))
        tick = min(tick * 1.5, _KR_LEASE_TICK_MAX)
        nap = tick
        try:
            snaps = _read_snapshot(pending)
        except Exception:
            logger.warning("다른 인스턴스가 받는 한국 실시간가를 기다리다 스냅샷을 못 읽었다 — %d종목은 "
                           "마지막으로 본 값(실제 나이)으로 응답한다", len(pending), exc_info=True)
            retry.update({t: _KR_WAIT_TIMEOUT_RETRY for t in pending})
            break
        last.update(snaps)
        out.update(snaps)
        pending = [t for t in pending if not (t in snaps and _is_fresh(snaps[t], limits[t]))]
        if not pending:
            break
        keys = {t: _kr_live_key(t) for t in pending}
        rows = get_common_entries([_LEASE_PREFIX + k for k in keys.values()]
                                  + [k + _NEG_SUFFIX for k in keys.values()])
        if rows is None:
            logger.info("한국 실시간가 표식을 기다리다 DB 를 못 읽었다 — %d종목을 직접 받는다", len(pending))
            out.update(_poll_and_save(pending, interval))
            break
        held = {t: rows[_LEASE_PREFIX + keys[t]][1] for t in pending if _LEASE_PREFIX + keys[t] in rows}
        failed = {t: _neg_left(rows[keys[t] + _NEG_SUFFIX]) for t in pending
                  if t not in held and keys[t] + _NEG_SUFFIX in rows}
        retry.update(failed)                                  # 받던 쪽이 실패 — 묵은 값 그대로
        pending = [t for t in pending if t not in failed]
        free = [t for t in pending if t not in held]
        ends = [r for r in held.values() if r is not None and r > 0]
        if ends:
            nap = min(nap, min(ends) + 0.05)                  # 남의 표식이 끝나는 시각 직후에 다시 본다
        if not free:
            continue
        got = try_lease_many([keys[t] for t in free], _lease_seconds(), lease.token)
        mine = free if got is None else [t for t in free if keys[t] in got]
        if got is not None:
            lease.hold(mine)
            mine, done = _kr_recheck_after_lease(mine, limits, lease)
            out.update(done)
            pending = [t for t in pending if t not in done]
        polled: dict[str, dict] = {}
        try:
            polled = _poll_and_save(mine, interval)
        finally:
            lease.finish(mine, polled)
        out.update(polled)
        pending = [t for t in pending if t not in mine]     # 그 사이 또 남이 잡은 것은 계속 기다린다
    for t, ra in retry.items():
        s = out.get(t) or last.get(t)
        if s is not None and not _is_fresh(s, limits[t]):
            out[t] = _with_retry_after(s, ra)
    return out


def get_quotes(
    tickers: list[str],
    max_age: int = DEFAULT_MAX_AGE,
    force: bool = False,
    backfill: bool = True,
    interval: str = "1m",
) -> dict[str, dict]:
    """티커 시세 조회 — DB 캐시 우선, 오래됐으면 출처(poll_quotes: 미국은 FMP, 나머지는
    yfinance)에서 재수집 후 DB 갱신. market_snapshot 이 인스턴스·사용자 사이 공용
    캐시라 출처 호출 수는 사용자 수가 아니라 서로 다른 심볼 수에 비례한다.

    규칙
      · DB 에 없으면            → yfinance 수집 → DB 저장
      · DB 에 있고 max_age 이내 → 그대로 반환 (yfinance 호출 없음)
      · DB 에 있고 오래됐으면   → yfinance 재수집 → DB 갱신
      · 단, 가격이 변할 수 없는 시간대(미국 주식의 심야·주말·공휴일)에는
        오래됐더라도 재수집하지 않는다 — _can_move() 참조.
      · 그 시간대라도 **마지막 확정 종가가 DB 에 없으면** 받아온다.
        '변하지 않는다'와 '최신이다'는 다르기 때문 — 티어1 이 아닌 종목은
        스케줄러가 갱신하지 않으므로 며칠 전 종가가 남아 있을 수 있다.
      · 신선도 상한은 티커마다 `live_max_age` — 장중 한국 종목은 KR_LIVE_MAX_AGE(120초).
      · 장중 한국 종목은 인스턴스 사이에서도 한 번만 받는다 — 표식을 못 잡으면 받는 쪽이
        스냅샷에 쓰기를 기다렸다가 그 값을 쓴다 (`_kr_lease_*`). 남의 실패 표식·기다림 시간 초과로
        묵은 값을 주면 그 시세에 `retry_after_sec`(다시 물어도 되는 시각까지 초)가 붙는다.

    backfill=False 를 주면 확정 종가 백필을 건너뛴다. 화면에 현재가 하나만
    띄우면 되는 경로(거래 입력 폼 등)에서 쓴다 — 백필은 yfinance 를 한 번 더
    부르므로 사용자를 그만큼 더 기다리게 한다. 일별 종가는 스케줄러가 채운다.
    """
    syms = sorted({str(t).upper().strip() for t in tickers if t})
    if not syms:
        return {}

    cached = _read_snapshot(syms)
    # 신선도 상한은 티커마다 — 한국 종목은 KR_LIVE_MAX_AGE 까지 (`live_max_age`).
    limits = {t: live_max_age(t, max_age) for t in syms}

    stale: list[str] = []
    for t in syms:
        if force:
            stale.append(t)
            continue
        snap = cached.get(t)
        if snap is None:
            stale.append(t)          # 캐시에 아예 없으면 시간대 무관하게 수집
            continue
        if _is_fresh(snap, limits[t]):
            continue
        if _can_move(t) or _predates_last_close(t, snap):
            stale.append(t)

    if stale:
        # 같은 프로세스의 다른 요청이 지금 받고 있는 티커는 다시 받지 않는다 — 그 요청이
        # market_snapshot 에 쓰기를 기다렸다가 읽는다 (_poll_dedup).
        mine, waited = _poll_dedup_begin(stale)
        lease = _KrLease()
        polled: dict[str, dict] = {}
        try:
            # 장중 한국 종목은 인스턴스 사이에서도 한 번만 받는다 (`_kr_lease_*`). force 는 예외 —
            # '언제나 받는다' 는 뜻이라 표식을 보지 않는다.
            shared = [] if force else [t for t in mine if _kr_shared_poll(t)]
            direct = [t for t in mine if t not in set(shared)]
            owned, contended, negs = _kr_lease_begin(shared, lease)
            # 남의 실패 표식으로 묵은 값을 준다 — 호출자가 그 표식이 풀린 뒤 다시 묻게 (300초 대기 아님).
            for t, left in negs.items():
                if t in cached:
                    cached[t] = _with_retry_after(cached[t], left)
            # 표식을 잡기 직전에 다른 인스턴스가 쓰고 풀었을 수 있다 — 다시 읽고, 그새 신선해진
            # 티커는 받지 않는다 (표식만 푼다).
            _, done = _kr_recheck_after_lease([t for t in owned if t in lease.held], limits, lease)
            cached.update(done)
            owned = [t for t in owned if t not in done]
            polled = _poll_and_save(direct + owned, interval)
            cached.update(polled)
            lease.finish(owned, polled)
            if contended:
                cached.update(_kr_lease_wait(contended, limits, lease, interval, seen=cached))
        finally:
            if lease.held:
                lease.finish(list(lease.held), polled)   # 예외로 끝났다 — 표식을 남기지 않는다
            _poll_dedup_end(mine)
        if waited:
            got = _poll_dedup_wait(waited)
            if got:
                cached.update(_read_snapshot(got))

    # 확정 종가 누락분 백필 (market_prices + snapshot 동시 갱신).
    # 위의 poll_quotes 는 분봉 기반이라 market_snapshot 만 채운다 — 일별 확정 종가
    # 테이블은 별도로 채워야 하므로 방금 폴링한 종목도 검사 대상에 포함한다.
    missing = _tickers_missing_last_close(syms) if backfill else []
    if missing:
        logger.info(f"확정 종가 누락 {len(missing)}종목 백필: {missing[:5]}")
        if backfill_last_close(missing):
            cached.update(_read_snapshot(missing))

    return {t: cached[t] for t in syms if t in cached}


def get_quote(ticker: str, max_age: int = DEFAULT_MAX_AGE, force: bool = False,
              backfill: bool = True, interval: str = "1m") -> Optional[dict]:
    """단일 티커 온디맨드 조회. 없으면 None."""
    return get_quotes([ticker], max_age=max_age, force=force, backfill=backfill,
                      interval=interval).get(str(ticker).upper().strip())


def seed_closing_prices() -> int:
    """장 마감 후: 확정 종가를 스냅샷에 반영해 장외에 종가가 보이도록 한다.

    24시간 자산(암호화폐·선물·환율)은 '마감'이 없으므로 제외한다 —
    포함하면 계속 움직이는 실시간 가격을 낡은 종가로 덮어쓰게 된다.

    **한국 주식은 24시간 자산이 아니다.** 예전에는 `uses_us_session_calendar`
    하나로 걸러서 `.KS`/`.KQ` 가 그 주석의 "24시간 자산" 과 같은 취급을
    받았고, 그래서 **한국 종목의 확정 종가가 스냅샷에 영원히 안 들어갔다.**
    기준일도 미국 것 하나였다 — 두 시장의 마지막 확정 세션은 날짜가 다를 수
    있다(오늘 US 09-10 / KR 09-11).
    """
    from backend.db import get_conn, is_available
    from backend.services.market_calendar import (
        last_completed_session, last_settled_kr_session, price_can_move,
        uses_kr_session_calendar, uses_session_calendar,
    )
    if not is_available():
        return 0
    d_us = last_completed_session()
    d_kr = last_settled_kr_session()      # 16:00 KST — 저장 가드와 같은 기준
    d = max(d_us, d_kr)          # 넓게 뽑고 티커별로 자른다
    with get_conn() as conn:
        with conn.cursor() as cur:
            # 마지막 확정 거래일 종가 + 그 직전 종가로 변동률까지 계산
            cur.execute(
                """WITH ranked AS (
                     SELECT ticker, price_date, close_price,
                            ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY price_date DESC) rn
                     FROM market_prices WHERE price_date <= %s
                   )
                   SELECT c.ticker, c.price_date, c.close_price, p.close_price
                   FROM ranked c LEFT JOIN ranked p
                     ON p.ticker = c.ticker AND p.rn = 2
                   WHERE c.rn = 1""",
                (d,),
            )
            rows = cur.fetchall()
    quotes = {}
    for ticker, pdate, close, prev in rows:
        if not uses_session_calendar(ticker):
            continue   # 24시간 자산은 실시간 값을 유지 (확정 종가가 없다)
        if price_can_move(ticker):
            # 그 종목의 장이 열려 있다 — 실시간 값을 어제 종가로 덮지 않는다. 호출 시각은 미국
            # 장외 기준이라, 티커별로 묻지 않으면 한국 장중에 한국 스냅샷이 전날 종가가 됐다.
            continue
        # 티커가 속한 시장의 마지막 확정 세션을 넘는 행은 아직 종가가 아니다.
        if pdate > (d_kr if uses_kr_session_calendar(ticker) else d_us):
            continue
        q = {"price": close, "prev_close": prev}
        if _daily_only(ticker):
            q["as_of"] = str(pdate)[:10]           # 일별 관측일을 지킨다 (`_daily_only`)
        if prev:
            q["change_1d"] = close - prev
            q["change_1d_pct"] = (close / prev - 1) * 100
        quotes[ticker] = q
    return save_quotes(quotes, source="close", session="closed")
