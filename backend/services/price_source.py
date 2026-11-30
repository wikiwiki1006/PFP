"""
services/price_source.py
────────────────────────
일봉의 **출처를 고르고**, DB(market_prices)를 **증분으로** 채운다.

화면과 계산은 DB 에서 읽는다 (market_data.get_close_df). 이 모듈은 그 DB 를
채우는 쪽이다. 출처는 티커마다 다르다 — `route()`:

  fmp       미국 주식·ETF(배당 반영 수정주가), FMP Starter 가 허용하는 지수
            (^GSPC ^IXIC ^DJI ^VIX ^RUT ^N225), 암호화폐(BTC-USD→BTCUSD),
            환율(USDKRW=X→USDKRW), 금·은·브렌트·S&P 선물(GC=F→GCUSD …)
  treasury  미 국채 금리 ^IRX ^FVX ^TNX ^TYX — Starter 에서 ^TNX 시세는 402 라
            FMP treasury-rates 의 일별 값으로 대신한다 (값의 뜻이 같다: % 수익률)
  yf        나머지 — 한국 종목·지수, WTI(CL=F)·천연가스(NG=F)·달러인덱스 등
            Starter 가 막은 심볼. FMP 키가 없을 때(테스트·키 미설정 로컬)는 전부.

2026-11-22 Starter 키로 실측한 결과가 이 매핑이다. 플랜을 바꾸면 여기만 고친다.

## 증분 수집과 수정주가

FMP 는 종목당 1회 호출이고 분당 한도가 있다. 매번 몇 년치를 다시 받지 않고
DB 의 마지막 날짜 며칠 전부터만 받는다 (`_OVERLAP_DAYS`). 겹치는 날짜는 두 번
쓰이는데, 그게 수정주가 변경을 잡는 장치다:

  배당락·분할이 나면 FMP 는 그날 **이전 전체**를 다시 계산해 준다. 겹친 날짜의
  새 값이 DB 값과 다르면 → 그 종목은 5년치를 다시 받아 **통째로 교체**한다.
  upsert 만 하면 겹치지 않는 옛 날짜가 옛 기준으로 남아 한 계열에 두 기준이
  섞인다 (수익률·변동성이 그 경계에서 튄다).

같은 장치가 yfinance → FMP 전환도 처리한다. yfinance 로 쌓인 값은 FMP 값과
조금씩 달라 첫 수집에서 교체되고, 2년만 있던 종목은 보관 기간 전체(5년)를
채우도록 다시 받는다.

## 보관 기간

DB 는 최근 5년만 둔다 (`RETENTION_YEARS`). 받을 때도 그보다 앞은 요청하지
않고, 수집기가 하루 한 번 넘친 행을 지운다 (`purge_expired_once_a_day`).
"""
from __future__ import annotations

import logging
import threading
from datetime import date, timedelta
from typing import Optional

import numpy as np
import pandas as pd

from backend.services import fmp

logger = logging.getLogger(__name__)

RETENTION_YEARS = 5

# 마지막 저장일보다 며칠 앞부터 받는다. 장 마감 직후 값이 나중에 수정되는 경우와
# 수정주가 변경 감지에 쓴다. 연휴가 겹쳐도 겹치는 거래일이 남도록 넉넉히 둔다.
_OVERLAP_DAYS = 7

# 겹친 날짜의 값이 이만큼 다르면 수정주가가 바뀐 것으로 본다. FMP 끼리는
# 같은 날짜에 같은 값을 주므로 0 이고, 배당 한 번의 조정은 보통 0.1% 이상이다.
_REL_TOL = 5e-4
_ABS_TOL = 0.006           # 1센트 반올림 차이는 무시

# 보관 범위 첫날이 이보다 늦으면(얕게 쌓인 종목) 전체를 다시 받는다.
_SHALLOW_SLACK_DAYS = 45

_INDEX_OK = {"^GSPC", "^IXIC", "^DJI", "^VIX", "^RUT", "^N225"}
_COMMODITY = {"GC=F": "GCUSD", "SI=F": "SIUSD", "BZ=F": "BZUSD", "ES=F": "ESUSD"}
TREASURY = {"^IRX": "month3", "^FVX": "year5", "^TNX": "year10", "^TYX": "year30"}
_KR_INDEX = {"^KS11", "^KQ11", "^KS200"}


def retention_cutoff(today: Optional[date] = None) -> date:
    """보관 범위의 첫날 — 오늘로부터 5년 전 같은 날 (2/29 는 2/28)."""
    t = today or date.today()
    try:
        return t.replace(year=t.year - RETENTION_YEARS)
    except ValueError:
        return t.replace(year=t.year - RETENTION_YEARS, day=28)


def route(ticker: str) -> tuple:
    """('fmp', fmp_symbol, adjusted) | ('treasury', column) | ('yf',)."""
    t = str(ticker).upper().strip()
    if not fmp.enabled():
        return ("yf",)
    if t in TREASURY:
        return ("treasury", TREASURY[t])
    if t.endswith((".KS", ".KQ")) or t in _KR_INDEX:
        return ("yf",)
    if t.startswith("^"):
        return ("fmp", t, False) if t in _INDEX_OK else ("yf",)
    if t.endswith("-USD"):
        return ("fmp", t[:-4] + "USD", False)
    if t.endswith("=X"):
        return ("fmp", t[:-2], False)
    if t.endswith("=F"):
        sym = _COMMODITY.get(t)
        return ("fmp", sym, False) if sym else ("yf",)
    if "." in t:                      # 다른 나라 상장(접미사) — Starter 는 미국만
        return ("yf",)
    return ("fmp", t, True)           # 미국 주식·ETF (BRK-B 형태 그대로 통한다)


def fmp_symbol(ticker: str) -> Optional[str]:
    """FMP 로 받을 수 있으면 그 심볼, 아니면 None. 시세(quote) 경로가 쓴다."""
    r = route(ticker)
    return r[1] if r[0] == "fmp" else None


def _split(tickers: list[str]) -> tuple[list[str], list[str], list[str]]:
    f, tr, y = [], [], []
    for t in dict.fromkeys(tickers):
        k = route(t)[0]
        (f if k == "fmp" else tr if k == "treasury" else y).append(t)
    return f, tr, y


# ── 받아 오기 (DB 와 무관) ────────────────────────────────────────────────────

def _fmp_frame(ticker: str, start: date, end: Optional[date] = None) -> pd.DataFrame:
    _, sym, adjusted = route(ticker)
    return fmp.eod(sym, start, end, adjusted=adjusted)


def _treasury_frames(tickers: list[str], start: date) -> dict[str, pd.DataFrame]:
    if not tickers:
        return {}
    rates = fmp.treasury_rates(start)
    out: dict[str, pd.DataFrame] = {}
    for t in tickers:
        col = TREASURY[t.upper()]
        if col in rates.columns:
            s = rates[col].dropna()
            out[t] = pd.DataFrame({"open": s, "high": s, "low": s, "close": s,
                                   "volume": float("nan")})
    return out


def fetch_frames(tickers: list[str], start: date,
                 end: Optional[date] = None) -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
    """FMP·국채 경로 티커의 일봉 OHLCV. ({ticker: frame}, {ticker: 실패 사유}).

    yfinance 경로 티커는 받지 않는다 (호출자가 기존 경로로 받는다).
    """
    f, tr, _ = _split(tickers)
    frames: dict[str, pd.DataFrame] = {}
    errors: dict[str, str] = {}
    for t in f:
        try:
            frames[t] = _fmp_frame(t, start, end)
        except fmp.FMPError as e:
            errors[t] = str(e)
    if tr:
        try:
            frames.update(_treasury_frames(tr, start))
        except fmp.FMPError as e:
            for t in tr:
                errors[t] = str(e)
    if errors:
        logger.warning("FMP 일봉 수집 실패 %d종목 (예: %s)", len(errors),
                       "; ".join(f"{k}: {v[:120]}" for k, v in list(errors.items())[:3]))
    return frames, errors


def ohlcv(ticker: str, start: date, end: Optional[date] = None) -> pd.DataFrame:
    """한 종목의 일봉 OHLCV. yfinance 의 `Ticker.history()` 자리에 쓴다.

    columns = Open, High, Low, Close, Volume (yfinance 와 같은 이름), index = 날짜.
    FMP 경로면 FMP, 아니면 yfinance(auto_adjust). 실패는 예외로 올린다.
    """
    kind = route(ticker)[0]
    if kind == "yf":
        import yfinance as yf
        from backend.db.market_cache import _yf_sem
        with _yf_sem:
            h = yf.Ticker(ticker).history(start=start, end=(end + timedelta(days=1)) if end else None,
                                          auto_adjust=True)
        if h is None or h.empty:
            return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume"])
        if getattr(h.index, "tz", None) is not None:
            h.index = h.index.tz_localize(None)
        h.index = h.index.normalize()
        return h[[c for c in ("Open", "High", "Low", "Close", "Volume") if c in h.columns]]
    frames, errors = fetch_frames([ticker], start, end)
    if ticker in errors:
        raise fmp.FMPError(errors[ticker])
    df = frames.get(ticker, pd.DataFrame())
    return df.rename(columns={"open": "Open", "high": "High", "low": "Low",
                              "close": "Close", "volume": "Volume"})


def _period_start(period: str, today: Optional[date] = None) -> date:
    from backend.db.market_cache import period_to_days
    t = today or date.today()
    return max(retention_cutoff(t), t - timedelta(days=period_to_days(period)))


def download_close(tickers: list[str], period: str) -> pd.DataFrame:
    """DB 를 거치지 않고 종가 프레임만 받는다 (DB 미연결 폴백 등).

    columns = 요청 티커, index = 날짜. 받지 못한 티커는 열이 빠진다.
    """
    from backend.db import market_cache as mc
    f, tr, y = _split(tickers)
    parts: list[pd.DataFrame] = []
    if f or tr:
        frames, _ = fetch_frames(f + tr, _period_start(period))
        if frames:
            parts.append(pd.DataFrame({t: df["close"] for t, df in frames.items() if not df.empty}))
    if y:
        yf_df = mc._yf_download_batched(y, period=period)
        if yf_df is not None and not yf_df.empty:
            parts.append(yf_df)
    parts = [p for p in parts if not p.empty]
    if not parts:
        return pd.DataFrame()
    out = pd.concat(parts, axis=1)
    out = out.loc[:, ~out.columns.duplicated()]
    return out.sort_index()


# ── DB 채우기 ────────────────────────────────────────────────────────────────

def _needs_full(bounds: Optional[dict], cutoff: date, *, has_volume: bool = True) -> bool:
    """전체(보관 기간 5년)를 다시 받아야 하는가.

    - DB 에 없다 / 얕게 쌓였다 (yfinance 시절 2년만 있는 종목)
    - 거래량이 듬성하다 — yfinance 로 쌓인 옛 행은 거래량이 비어 있는 경우가 많다.
      증분은 최근 며칠만 채우므로 이 상태로는 영원히 안 메워지고, 수집기의
      '거래량 부족' 판정이 매번 같은 종목을 다시 부른다. 보관 기간 전체를 본다 —
      한 계열 안에서 거래량이 있는 구간과 없는 구간이 섞이지 않게 한다. 국채
      금리처럼 원래 거래량이 없는 계열은 제외한다.
    """
    if not bounds:
        return True
    first = bounds.get("first")
    if first is None or first > cutoff + timedelta(days=_SHALLOW_SLACK_DAYS):
        return True
    rows = bounds.get("rows") or 0
    last = bounds.get("last")
    if rows and last is not None:
        # 중간이 비었다 — 첫·마지막 날짜는 멀쩡해도 사이 행이 듬성하면 전체를 받는다.
        # (운영 실측: FMP treasury-rates 가 한 요청에 90일만 줘서 ^TNX 5년이 62행이 됐다.)
        # 영업일 기준이라 주말에도 거래하는 암호화폐는 비율이 1 을 넘어 걸리지 않는다.
        expected = int(np.busday_count(first, last + timedelta(days=1)))
        if expected > 20 and rows < 0.8 * expected:
            return True
    if has_volume:
        vol_rows = bounds.get("vol_rows") or 0
        if rows and vol_rows < 0.9 * rows:
            return True
    return False


def _adjusted_since_stored(fresh: pd.DataFrame, recent: dict) -> bool:
    """겹친 날짜의 새 종가가 DB 값과 다른가 → 수정주가가 다시 계산됐다."""
    if fresh.empty or not recent:
        return False
    for ts, v in fresh["close"].dropna().items():
        old = recent.get(ts.date())
        if old is None:
            continue
        if abs(float(v) - old) > max(_ABS_TOL, _REL_TOL * abs(old)):
            return True
    return False


def refresh_prices(tickers: list[str], period: str = "2y", *, with_volume: bool = True,
                   inter_batch_sleep: float = 0.0) -> dict:
    """티커들의 일봉을 받아 DB 에 넣는다. 결과 요약을 돌려준다.

    {"written": 저장한 셀 수, "fetched": 받은 티커 수, "replaced": [통째로 교체한 티커],
     "failed": {티커: 사유}}

    FMP·국채 경로는 증분 + 수정주가 교체(모듈 docstring). yfinance 경로는 예전과
    같다 — period(최소 2년)를 통째로 받아 upsert 한다.
    """
    from backend.db import market_cache as mc
    f, tr, y = _split(tickers)
    result = {"written": 0, "fetched": 0, "replaced": [], "failed": {}}

    if f or tr:
        _refresh_via_fmp(f + tr, result)

    if y:
        from backend.services.market_data import canonical_period
        for per, group in _yf_periods(y, canonical_period(period)).items():
            if with_volume:
                close_df, vol_df = mc._yf_download_ohlcv_batched(group, period=per,
                                                                 inter_batch_sleep=inter_batch_sleep)
            else:
                close_df = mc._yf_download_batched(group, period=per, inter_batch_sleep=inter_batch_sleep)
                vol_df = None
            if close_df is not None and not close_df.empty:
                close_df = close_df.dropna(axis=1, how="all")
                result["fetched"] += close_df.shape[1]
                result["written"] += mc.save_prices_to_db(close_df, vol_df)
    return result


# yfinance 로 보관 기간 전체를 받을 때의 기간 문자열 (`RETENTION_YEARS`).
_YF_FULL_PERIOD = f"{RETENTION_YEARS}y"


def _yf_periods(tickers: list[str], per: str) -> "dict[str, list[str]]":
    """yfinance 티커를 받을 기간별로 나눈다 — 보관 범위가 얕은(또는 없는) 티커는 5년 전체.

    yfinance 경로는 증분이 아니라 매번 `per`(최소 2년)를 통째로 받아 upsert 한다. 그래서 한 번도 5년을
    요청받지 않은 종목은 DB 에 2년 남짓만 남았다 — 한국 종목 국면의 '3Y/5Y' 가 실제로는 2024-10 부터였다
    (QA 2026-11-30, dev DB 005930.KS 첫 행 2024-09-03 · ^KS11 은 2021-11). FMP 경로가 쓰는 같은 기준
    (`_needs_full` 의 얕음 — 보관 범위 첫날이 보관 시작보다 `_SHALLOW_SLACK_DAYS` 넘게 늦다)으로 그 종목만
    5년을 받는다. 요청 수는 같다 (배치당 한 번 — 응답만 길다). 한 번 채우면 upsert 라 그 뒤로는 다시
    얕아지지 않는다 (상장 5년이 안 된 종목은 계속 5년을 요청한다 — 받는 양은 상장 이후뿐이다).

    보관 범위를 못 읽으면 예전처럼 `per` 하나로 받는다 (깊이는 다음 기회에 — 받기 자체를 막지 않는다).
    """
    from backend.db import market_cache as mc
    if mc.period_to_days(per) >= mc.period_to_days(_YF_FULL_PERIOD):
        return {per: list(tickers)}
    bounds = mc.get_price_bounds(list(tickers), recent_days=1)
    if bounds is None:
        logger.warning("일봉 보관 범위 조회 실패 — yfinance %d종목을 %s 로 받는다 (5년 채우기는 다음에)",
                       len(tickers), per)
        return {per: list(tickers)}
    limit = retention_cutoff() + timedelta(days=_SHALLOW_SLACK_DAYS)
    deep = [t for t in tickers
            if (bounds.get(t) or {}).get("first") is None or bounds[t]["first"] > limit]
    rest = [t for t in tickers if t not in set(deep)]
    out: dict[str, list[str]] = {}
    if deep:
        logger.info("yfinance 보관 범위가 얕은 %d종목은 %s 를 받는다: %s", len(deep), _YF_FULL_PERIOD, deep[:10])
        out[_YF_FULL_PERIOD] = deep
    if rest:
        out[per] = rest
    return out


def _refresh_via_fmp(tickers: list[str], result: dict) -> None:
    from backend.db import market_cache as mc
    today = date.today()
    cutoff = retention_cutoff(today)
    bounds = mc.get_price_bounds(tickers) if tickers else {}
    if bounds is None:
        # DB 를 못 읽었다. 증분 기준을 모르니 전체를 받는다 — 비싸지만 틀리지 않는다.
        logger.warning("일봉 보관 범위 조회 실패 — %d종목을 5년치로 받는다", len(tickers))
        bounds = {}

    full = [t for t in tickers
            if _needs_full(bounds.get(t), cutoff, has_volume=route(t)[0] == "fmp")]
    incr = [t for t in tickers if t not in set(full)]

    frames: dict[str, pd.DataFrame] = {}
    if incr:
        # 종목마다 자기 마지막 저장일 며칠 전부터 받는다 (종목당 1회 호출).
        starts ={t: bounds[t]["last"] - timedelta(days=_OVERLAP_DAYS) for t in incr}
        for t in incr:
            fr, err = fetch_frames([t], starts[t])
            result["failed"].update(err)
            if t in fr:
                frames[t] = fr[t]
        readjusted = [t for t in incr
                      if t in frames and _adjusted_since_stored(frames[t], bounds[t]["recent"])]
        if readjusted:
            logger.info("수정주가 변경 감지 %d종목 — 5년치 교체: %s",
                        len(readjusted), readjusted[:10])
            full.extend(readjusted)
            for t in readjusted:
                frames.pop(t, None)

    replace: list[str] = []
    if full:
        fr, err = fetch_frames(full, cutoff)
        result["failed"].update(err)
        for t, df in fr.items():
            frames[t] = df
            if not df.empty:
                replace.append(t)

    frames = {t: df for t, df in frames.items() if not df.empty}
    if not frames:
        return
    close = pd.DataFrame({t: df["close"] for t, df in frames.items()})
    vol = pd.DataFrame({t: df["volume"] for t, df in frames.items()})
    close = close[close.index.date >= cutoff] if len(close) else close
    vol = vol.reindex(close.index)
    result["fetched"] += close.shape[1]
    result["written"] += mc.save_prices_to_db(close, vol, replace_tickers=replace)
    result["replaced"].extend(replace)


# ── 보관 기간 정리 ────────────────────────────────────────────────────────────

_purge_lock = threading.Lock()
_PURGE_STAMP = "market_prices_purge_day"


def purge_expired_once_a_day() -> Optional[int]:
    """5년이 지난 일봉을 지운다 — 하루 한 번만 (인스턴스가 여럿이어도 DB 표식으로).

    지운 행 수, 오늘 이미 했으면 0, 실패면 None.
    """
    from backend.db import market_cache as mc
    today = date.today().isoformat()
    with _purge_lock:
        if mc.get_common(_PURGE_STAMP) == today:
            return 0
        n = mc.purge_old_prices(retention_cutoff())
        if n is not None:
            mc.save_common(_PURGE_STAMP, today, ttl_seconds=2 * 86400)
        return n
