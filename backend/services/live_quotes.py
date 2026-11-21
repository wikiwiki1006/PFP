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


def save_quotes(quotes: dict, source: str, session: "str | None") -> int:
    """{ticker: {price, change_1d, change_1d_pct, volume, ...}} → market_snapshot upsert.

    `session=None` 이면 티커마다 자기 거래소의 세션을 기록한다. 배치에 시장이
    섞이므로 그게 기본이어야 한다 — 전역 라벨은 한쪽에 대해 항상 틀린다
    (`market_calendar.market_session` 참고). 문자열을 직접 주는 것은 그 값이
    티커와 무관하게 참일 때뿐이다 (확정 종가 백필의 "closed" 등).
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
            session if session is not None else market_session(str(t)), source,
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
    out: dict[str, dict] = {}
    if f:
        out.update(_poll_fmp(f))
    if tr:
        out.update(_poll_treasury(tr))
    if y:
        out.update(_poll_yf(y, batch_size=batch_size, interval=interval))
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


def _poll_fmp(tickers: list[str]) -> dict:
    """FMP quote 를 종목마다 부른다. 실패는 로그를 남기고 그 종목만 건너뛴다.

    인증 실패·429 소진은 남은 종목도 똑같이 실패하므로 거기서 멈춘다 (분당 한도를
    더 깎지 않고, 429 백오프를 종목 수만큼 기다리지 않는다). 플랜 밖(402)·없는
    심볼은 그 종목만 빠진다.
    """
    from backend.services import fmp
    from backend.services.price_source import route
    out: dict[str, dict] = {}
    failed: dict[str, str] = {}
    for i, t in enumerate(tickers):
        r = route(t)
        if r[0] != "fmp":
            continue
        try:
            raw = fmp.quote(r[1])
        except (fmp.FMPAuthError, fmp.FMPRateLimited) as e:
            for x in tickers[i:]:
                failed[x] = type(e).__name__
            logger.warning("FMP 시세 중단 (%s) — 남은 %d종목은 이번에 못 받는다: %s",
                           type(e).__name__, len(tickers) - i, str(e)[:160])
            break
        except fmp.FMPError as e:
            failed[t] = str(e)[:160]
            continue
        q = _quote_from_fmp(raw, equity=bool(r[2])) if raw else None
        if q is None:
            failed[t] = "응답에 쓸 가격이 없다"
            continue
        out[t] = q
    if failed:
        logger.warning("FMP 시세 실패 %d/%d종목 (예: %s)", len(failed), len(tickers),
                       "; ".join(f"{k}: {v}" for k, v in list(failed.items())[:3]))
    return out


def _poll_treasury(tickers: list[str]) -> dict:
    """미 국채 금리 — FMP treasury-rates 의 마지막 두 관측일 (%, 일별 값).

    장중 틱이 아니라 일별 값이다. Starter 에서 ^TNX 시세가 402 라 이게 받을 수
    있는 가장 새 값이고, 값의 뜻(% 수익률, 4.92 = 4.92%)은 야후 ^TNX 와 같다.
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
        q = {"price": px, "prev_close": prev}
        if prev:
            q["change_1d"] = px - prev
            q["change_1d_pct"] = (px / prev - 1) * 100
        out[t] = q
    return out


def _poll_yf(tickers: list[str], batch_size: int = 200, interval: str = "1m") -> dict:
    """yfinance 일괄 다운로드로 현재가·거래량 수집 (예전 poll_quotes 본체)."""
    import yfinance as yf
    from backend.db.market_cache import _yf_sem

    out: dict[str, dict] = {}
    for i in range(0, len(tickers), batch_size):
        chunk = tickers[i:i + batch_size]
        try:
            with _yf_sem:
                data = yf.download(
                    chunk, period="2d", interval=interval,
                    progress=False, auto_adjust=True, threads=True,
                )
            if data is None or data.empty:
                continue
            multi = hasattr(data.columns, "levels")
            close = data["Close"] if multi else data[["Close"]].rename(columns={"Close": chunk[0]})
            vol   = data["Volume"] if (multi and "Volume" in data.columns.levels[0]) else None
            for t in chunk:
                if t not in close.columns:
                    continue
                s = close[t].dropna()
                if s.empty:
                    continue
                px = float(s.iloc[-1])
                # 전일 종가: 마지막 관측 '날짜' 이전의 마지막 값
                last_day = s.index[-1].date()
                is_last = [ts.date() == last_day for ts in s.index]
                prior = s[[not x for x in is_last]]
                prev = float(prior.iloc[-1]) if not prior.empty else None
                # 당일 고저는 **마지막 날 행만**으로 잰다. 2일치 프레임 전체의 max/min
                # 이라 전날 값이 섞였다 — JPYKRW=X 의 당일 고가가 8.508 인데 8.624
                # (전날 고가)로 저장됐다 (§1.3b: 그럴듯한 오답).
                today = s[is_last]
                q = {"price": px, "prev_close": prev,
                     "day_high": float(today.max()), "day_low": float(today.min())}
                if prev:
                    q["change_1d"] = px - prev
                    q["change_1d_pct"] = (px / prev - 1) * 100
                if vol is not None and t in vol.columns:
                    v = vol[t].dropna()
                    v = v[[ts.date() == last_day for ts in v.index]]   # 당일 거래량만
                    if not v.empty:
                        q["volume"] = float(v.sum())
                out[t] = q
        except Exception as e:
            logger.warning(f"poll_quotes 배치 실패 ({chunk[:3]}...): {e}")
    return out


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


def _read_snapshot(tickers: list[str]) -> dict[str, dict]:
    """market_snapshot 에서 티커별 시세 + 경과 시간(age_sec) 조회."""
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
            return {r[0]: dict(zip(cols, r[1:])) for r in cur.fetchall()}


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
    from backend.db import get_conn, is_available
    from backend.services.market_calendar import (
        last_completed_session, uses_us_session_calendar,
    )
    us = [t for t in tickers if uses_us_session_calendar(t)]
    if not us or not is_available():
        return []
    target = last_completed_session()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT ticker, MAX(price_date) FROM market_prices
                   WHERE ticker = ANY(%s) GROUP BY ticker""",
                (us,),
            )
            have = {r[0]: r[1] for r in cur.fetchall()}
    return [t for t in us if have.get(t) is None or have[t] < target]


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


# 종가가 확정됐다고 보는 시각 — 정규장 마감 뒤 여유를 둔다 (마감 직후 값은 수정될 수 있다).
_US_CLOSE_SETTLED = (16, 20)     # ET
_KR_CLOSE_SETTLED = (15, 45)     # KST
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
    from datetime import datetime, time as _t, timedelta, timezone
    from backend.services.market_calendar import (
        ET, KST, last_completed_session, last_completed_kr_session,
        uses_kr_session_calendar, uses_us_session_calendar,
    )
    age = snap.get("age_sec")
    if age is None:
        return True
    written = datetime.now(timezone.utc) - timedelta(seconds=float(age))
    try:
        if uses_kr_session_calendar(ticker) and KST is not None:
            settled = datetime.combine(last_completed_kr_session(), _t(*_KR_CLOSE_SETTLED), KST)
        elif uses_us_session_calendar(ticker) and ET is not None:
            settled = datetime.combine(last_completed_session(), _t(*_US_CLOSE_SETTLED), ET)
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

    backfill=False 를 주면 확정 종가 백필을 건너뛴다. 화면에 현재가 하나만
    띄우면 되는 경로(거래 입력 폼 등)에서 쓴다 — 백필은 yfinance 를 한 번 더
    부르므로 사용자를 그만큼 더 기다리게 한다. 일별 종가는 스케줄러가 채운다.
    """
    from backend.services.market_calendar import market_session, us_market_status
    syms = sorted({str(t).upper().strip() for t in tickers if t})
    if not syms:
        return {}

    cached = _read_snapshot(syms)
    status = us_market_status()

    stale: list[str] = []
    for t in syms:
        if force:
            stale.append(t)
            continue
        snap = cached.get(t)
        if snap is None:
            stale.append(t)          # 캐시에 아예 없으면 시간대 무관하게 수집
            continue
        if _is_fresh(snap, max_age):
            continue
        if _can_move(t) or _predates_last_close(t, snap):
            stale.append(t)

    if stale:
        fresh = poll_quotes(stale, interval=interval)
        if fresh:
            save_quotes(fresh, source="poll", session=None)
            for t, q in fresh.items():
                q = dict(q)
                q["age_sec"] = 0.0
                q["source"] = "poll"
                q["session"] = market_session(t)
                cached[t] = q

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
        last_completed_kr_session, last_completed_session,
        uses_kr_session_calendar, uses_session_calendar,
    )
    if not is_available():
        return 0
    d_us = last_completed_session()
    d_kr = last_completed_kr_session()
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
        # 티커가 속한 시장의 마지막 확정 세션을 넘는 행은 아직 종가가 아니다.
        if pdate > (d_kr if uses_kr_session_calendar(ticker) else d_us):
            continue
        q = {"price": close, "prev_close": prev}
        if prev:
            q["change_1d"] = close - prev
            q["change_1d_pct"] = (close / prev - 1) * 100
        quotes[ticker] = q
    return save_quotes(quotes, source="close", session="closed")
