"""
services/live_prices.py
───────────────────────
장중 실시간 현재가 조회 + 가격 프레임에 주입.

routers/portfolio.py 에 섞여 있던 시세 수집 헬퍼를 분리했다.
라우터는 HTTP 처리만 담당하고, 수집 규칙은 이 모듈에서만 관리한다.
"""
from __future__ import annotations

import logging
import time as _time
from datetime import datetime

import pandas as pd

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo as _ZI
    _ET_TZ = _ZI("America/New_York")
except Exception:            # pragma: no cover
    try:
        import pytz as _pytz  # type: ignore
        _ET_TZ = _pytz.timezone("America/New_York")
    except Exception:
        _ET_TZ = None

# prices: {ticker: (price, fetched_at)} — 티커별 신선도를 개별 관리
_live_px: dict = {"prices": {}, "next_attempt": 0.0, "day": None}
_LIVE_TTL        = 60    # 이 시간이 지난 가격은 실시간으로 취급하지 않는다
_LIVE_RETRY_OK   = 5     # 정상 수집 후 최소 재시도 간격(초)
_LIVE_RETRY_FAIL = 300   # 실패 시 재시도 간격 — 장애 중 재시도 폭주 방지


def _get_live_prices(tickers: list[str]) -> dict[str, float]:
    """실시간 현재가 조회. 티커별 개별 타임스탬프로 신선도를 판정한다.

    값은 `live_quotes.get_quotes` 에서 온다 — market_snapshot(DB) 이 인스턴스와
    사용자 사이의 **공용 60초 캐시**다. 예전에는 프로세스마다 yfinance 2분봉을
    따로 받아서, 같은 종목을 보유한 사용자 N명·인스턴스 M개가 각자 출처를
    두드렸다. 이제 출처 호출 수는 서로 다른 심볼 수에 비례한다 (미국은 FMP quote,
    한국 등은 yfinance — 출처 선택은 price_source.route).

    신선도: 스냅샷의 나이(age_sec)를 그대로 쓴다. 60초가 지난 값은 실시간으로
    내보내지 않는다 — 출처가 실패해 get_quotes 가 묵은 스냅샷을 돌려줘도 여기서
    걸러진다 (묵은 가격이 is_live=true 로 나가던 사고).

    예전에는 dict 전체를 하나의 전역 ts 로 감쌌다. 그래서
      · 이번 다운로드에 포함되지 않은 티커도 '신선'으로 남아 계속 재발행됐고
      · 실패해도 ts 만 갱신돼 오래된 가격이 is_live=true 로 나갔다.
    또한 '데이터 신선도'와 '재시도 간격'을 분리한다 — 실패 시 재시도 간격을
    늘리지 않으면 출처 장애 중 모든 요청이 매번 재시도해 지연·차단이 심해진다.
    """
    from backend.services.live_quotes import get_quotes
    from backend.services.market_calendar import price_can_move

    # 가격이 변할 수 없는 종목은 여기서 뺀다. 게이트가 티커별이어야 하는
    # 이유는 보유 목록에 시장이 섞이기 때문이다 — 시장 하나로 뭉뚱그리면
    # 한국장 시간에 한국 종목이 막히고, 미국장 시간에 닫힌 KRX 종목을 조회한다.
    tickers = [t for t in tickers if price_can_move(t)]
    if not tickers:
        return {}

    now = _time.time()
    # ET 날짜가 바뀌면 전량 폐기 (어제 가격이 오늘 실시간으로 주입되는 것 방지)
    today_key = datetime.now(_ET_TZ).date().isoformat() if _ET_TZ else ""
    if _live_px.get("day") != today_key:
        _live_px["day"] = today_key
        _live_px["prices"] = {}
        _live_px["next_attempt"] = 0.0

    cached: dict[str, tuple[float, float]] = _live_px["prices"]

    # 만료됐거나 없는 티커만 다시 묻는다
    need = [t for t in tickers
            if t not in cached or now - cached[t][1] >= _LIVE_TTL]
    if not need or now < _live_px.get("next_attempt", 0.0):
        return {t: cached[t][0] for t in tickers
                if t in cached and now - cached[t][1] < _LIVE_TTL}

    try:
        # backfill=False: 여기서 필요한 건 현재가뿐이다 (확정 종가는 수집기가 채운다).
        # interval="2m": yfinance 경로(한국 등)의 봉 간격 — 예전 이 함수의 값과 같다.
        quotes = get_quotes(need, max_age=_LIVE_TTL, backfill=False, interval="2m")
        got = 0
        for t in need:
            q = quotes.get(str(t).upper().strip())
            if not q:
                continue
            px, age = q.get("price"), q.get("age_sec")
            try:
                px = float(px)
                age = float(age)
            except (TypeError, ValueError):
                continue
            if not (px > 0) or age != age or age >= _LIVE_TTL:
                continue          # 묵은 스냅샷 — 실시간으로 내보내지 않는다
            # 받은 시각은 '지금' 이 아니라 스냅샷이 쓰인 시각이다. 그래야 다른
            # 요청이 59초 전에 쓴 값을 여기서 60초 더 살려 두지 않는다.
            cached[t] = (px, now - age)
            got += 1
        if got == 0:
            # 하나도 못 받았다 — 출처 장애일 가능성이 크다. 요청마다 다시 두드리지
            # 않도록 재시도 간격을 늘리고, 그 사실을 남긴다 (§2.3).
            logger.warning("실시간 시세 0/%d종목 — %d초 동안 다시 묻지 않는다 (예: %s)",
                           len(need), _LIVE_RETRY_FAIL, ", ".join(map(str, need[:5])))
            _live_px["next_attempt"] = _time.time() + _LIVE_RETRY_FAIL
        else:
            if got < len(need):
                logger.info("실시간 시세 %d/%d종목 — 나머지는 확정 종가로 표시된다",
                            got, len(need))
            _live_px["next_attempt"] = _time.time() + _LIVE_RETRY_OK
    except Exception:
        # 침묵하지 않는다 — 이 상태가 안 보여서 오래된 가격이 실시간으로 표시됐다.
        # print 로는 운영 로그 파이프라인에서 사라져 결국 침묵과 같았다 (§1.3).
        logger.warning("실시간 시세 수집 실패 (%d개) — 직전 캐시 값으로 표시된다",
                       len(need), exc_info=True)
        _live_px["next_attempt"] = _time.time() + _LIVE_RETRY_FAIL

    now2 = _time.time()
    return {t: cached[t][0] for t in tickers
            if t in cached and now2 - cached[t][1] < _LIVE_TTL}



def _ensure_prev_close(df: pd.DataFrame, tickers: list[str]) -> pd.DataFrame:
    """DB에 전일 데이터가 없어 2행 미만인 종목의 최근 종가를 출처에서 보완한다.

    출처는 price_source.route() — FMP·국채 경로는 `price_source.download_close`
    (FMP 일봉), 나머지(한국 등, FMP 키가 없으면 전부)는 예전처럼 yfinance 5d.
    """
    thin = [t for t in tickers if t not in df.columns or df[t].dropna().shape[0] < 2]
    if not thin:
        return df
    from backend.services.price_source import route
    via_fmp = [t for t in thin if route(t)[0] in ("fmp", "treasury")]
    via_yf = [t for t in thin if t not in set(via_fmp)]
    try:
        parts = []
        if via_fmp:
            from backend.services.price_source import download_close
            # 1mo: 연휴가 겹쳐도 관측치가 둘 이상 남도록 (5d 는 달력일이라 모자랄 수 있다)
            fx = download_close(via_fmp, "1mo")
            if fx is not None and not fx.empty:
                parts.append(fx)
        if via_yf:
            import yfinance as yf
            extra = yf.download(via_yf, period="5d", progress=False, auto_adjust=True)
            if not extra.empty:
                close = extra["Close"] if isinstance(extra.columns, pd.MultiIndex) else extra
                if isinstance(close, pd.Series):
                    close = close.to_frame(name=via_yf[0])
                parts.append(close)
        if not parts:
            return df
        df = df.copy()
        for close in parts:
            for t in thin:
                if t in close.columns:
                    col = close[t].dropna()
                    if len(col) >= 2:
                        df = df.combine_first(col.rename(t).to_frame())
        df.sort_index(inplace=True)
    except Exception:
        # 보완에 실패하면 그 종목의 전일 종가가 없는 채로 돌아가고, 일변동이
        # 조용히 빠진다(변동액에서는 빠지고 분모에는 남는다). 돌려주는 값은
        # 그대로 두되 어느 종목이 얇은지 남긴다 (ISSUES C).
        logger.warning("전일 종가 보완 실패 (%d개: %s) — 해당 종목의 일변동이 빠진다",
                       len(thin), ", ".join(map(str, thin[:10])), exc_info=True)
    return df



def _session_today(ticker: str) -> pd.Timestamp:
    """이 티커의 '오늘' — 자기 거래소의 현지 날짜 (tz 없는 Timestamp).

    한국 종목은 KST, 그 밖(미국 주식·24시간 자산)은 ET. 서버 로컬 타임이 아니라
    거래소 시각으로 읽어야 KST 서버에서도 미국 거래일과 어긋나지 않는다.
    """
    from backend.services.market_calendar import uses_kr_session_calendar, now_et, now_kst
    n = now_kst() if uses_kr_session_calendar(ticker) else now_et()
    return pd.Timestamp(n.date())


def _inject_live(df: pd.DataFrame) -> pd.DataFrame:
    """가격이 변할 수 있는 종목의 **자기 세션 날짜** 행에 실시간 현재가를 주입한다.

    게이트는 **티커별**이다. 예전에는 `_is_market_open()`(미국 정규장 여부)으로
    프레임 전체를 막았다 — 그 함수의 docstring 이 "실시간 게이트로 쓰지 마라"
    고 경고하는데 바로 그렇게 쓰고 있었다 (ISSUES B-4). KRX 정규장(ET
    20:00~02:30)에는 미국장이 닫혀 있어 한국 보유의 오늘 행이 자산곡선에 안
    들어갔고, 반대로 미국 장중에는 닫힌 KRX 종목에도 조회가 나갔다.

    날짜도 티커별이다. 한국 종목의 오늘은 KST 날짜, 미국 주식과 24시간 자산의
    오늘은 ET 날짜다 — KST 오전은 ET 로 전날 밤이라 하나로 잡으면 한쪽은 늘
    틀린다.

    DB/스냅샷에 그날의 부분(intraday) 값이 이미 있으면 **그 종목의 그 칸만**
    실시간가로 덮는다. 행 전체를 지우면 같은 날짜에 확정 종가가 들어 있는 다른
    시장 종목까지 날아간다. 주입 뒤 ffill 은 유지한다 — 이 프레임은 자산곡선
    전용이라 밀도가 필요하다 (일변동은 price_series 가 희소 프레임으로 따로 잰다).
    """
    if df.empty:
        return df
    from backend.services.market_calendar import price_can_move

    live = _get_live_prices(list(df.columns))
    if not live:
        return df
    df = df.copy()

    injected = 0
    for t, p in live.items():
        # _get_live_prices 가 이미 price_can_move 로 거르지만 여기서도 묻는다 —
        # 이 함수의 계약("티커별 게이트")이 호출 순서에 기대지 않게.
        if t not in df.columns or not (p > 0) or not price_can_move(t):
            continue
        df.loc[_session_today(t), t] = p
        injected += 1
    if not injected:
        return df
    df.sort_index(inplace=True)
    df.ffill(inplace=True)
    return df


