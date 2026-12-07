"""
services/live_prices.py
───────────────────────
장중 실시간 현재가 조회 + 가격 프레임에 주입.

routers/portfolio.py 에 섞여 있던 시세 수집 헬퍼를 분리했다.
라우터는 HTTP 처리만 담당하고, 수집 규칙은 이 모듈에서만 관리한다.

가격 프레임에 들어가는 값은 둘이다.
  · 실시간가 — 가격이 움직일 수 있는 종목(`price_can_move`)의 **자기 세션 오늘** 칸.
    단 장전에 받은 직전 종가(오늘 체결이 아님)는 실시간가가 아니다 (`_is_pre_open_carry`) —
    오늘 칸은 정규장이 열리거나 실제 시간외 체결이 있을 때 생긴다.
  · 확정 종가 — 장이 닫혔는데 DB(market_prices)에 아직 그 세션 행이 없는 종목의
    **그 세션 날짜** 칸 (`_get_settled_closes`). 수집기가 그 날 종가를 넣기 전까지
    보유·1DAY 가 전 세션에 머물고, 같은 화면의 상단 띠·현재가만 새 종가였다.
"""
from __future__ import annotations

import logging
import threading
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

# prices:   {ticker: (price, fetched_at)} — fetched_at 은 **이 프로세스가 받은 시각**
# retry_at: {ticker: 다시 물어도 되는 시각} — 못 받은 종목만 들어간다 (티커별 대기)
_live_px: dict = {"prices": {}, "retry_at": {}, "day": None}
_live_lock = threading.Lock()
_LIVE_TTL        = 60    # 이 시간이 지난 가격은 실시간으로 취급하지 않는다
_LIVE_RETRY_FAIL = 300   # 값을 못 받은 종목의 재시도 간격 — 죽은 심볼·출처 장애에 요청이 몰리지 않게
_LIVE_RETRY_ERR  = 30    # 조회 자체가 예외로 끝났을 때 (DB 순간 끊김 등) 그 묶음의 재시도 간격


def _is_extended_trade(q: dict) -> bool:
    """이 시세가 **정규장 밖의 체결**(프리·애프터마켓 / 시간외)인가.

    시계만으로는 모른다. 시세 경로 둘은 정규장 값만 준다 — FMP `quote` 는 정규장 기준이고
    (`live_quotes.poll_quotes` docstring), yfinance 폴링은 `prepost` 없이 받은 분봉 + 차트 메타
    (`regularMarketPrice`)다. 그래서 미국 16:00–20:00 ET · 한국 16:00–18:00 KST 에 받은 값은
    보통 **그날 정규장 종가**다. 시간외 체결을 실어 오는 것은 스트림(`QuoteStream`,
    source='ws')뿐이고, 그 행의 세션(`market_session` — 기록 시각 기준)이 'pre'/'post' 일 때만
    시간외 체결이다 (운영자 결정 O-3 — 2026-11 검토: 시계로만 붙여 확정 종가에 '시간외' 가 떴다).
    """
    return str(q.get("source") or "") == "ws" and q.get("session") in ("pre", "post")


def _is_pre_open_carry(q: dict) -> bool:
    """이 시세가 **오늘 정규장이 열리기 전**에 받은, 오늘 체결이 아닌 값인가 (장전 이월가).

    장전(미국 04:00–09:30 ET · 한국 08:30–09:00 KST)에도 `price_can_move` 는 참이라 시세를
    받는다. 그런데 두 폴링 경로는 정규장 값만 준다 (`_is_extended_trade` docstring) — 장전에 받은
    값은 **직전 세션 종가 그대로**다. 그걸 오늘(ET·KST) 칸에 넣으면 오늘 세션이 생긴 것처럼
    보이고 1DAY·일변동률이 '오늘 +0.00%' 가 된다. 직전 세션의 실제 등락(테스트 계정 12/03
    −1.38%)이 사라지고, 같은 화면의 곡선은 '12/03 기준' 이었다 (운영 2026-12-04 미국 장전).

    판정은 시계가 아니라 **그 값이 받힌 세션**(`session` — 스냅샷 기록 시각의 `market_session`)과
    출처로 한다 (O-3 와 같은 원칙). 장전이라도 스트림의 시간외 체결(`_is_extended_trade`)은 오늘의
    실제 거래라 그대로 쓴다. 세션을 모르는 값(옛 스냅샷)은 예전처럼 쓴다.
    """
    return q.get("session") == "pre" and not _is_extended_trade(q)


def _retry_after(q) -> "float | None":
    """get_quotes 가 '남의 실패·느림으로 묵은 값' 에 붙인 재시도 대기(초), `_LIVE_RETRY_FAIL` 이하로.

    없거나 읽을 수 없으면 None — 그러면 이 인스턴스의 실패로 보고 예전처럼 `_LIVE_RETRY_FAIL` 을 건다.
    """
    if not q:
        return None
    try:
        ra = float(q.get("retry_after_sec"))
    except (TypeError, ValueError):
        return None
    if ra != ra or ra <= 0:
        return None
    return min(ra, float(_LIVE_RETRY_FAIL))


def _live_extended(tickers) -> set[str]:
    """지금 캐시된 실시간가 중 시간외 체결인 종목 (`_is_extended_trade`). 받을 때 판정해 둔 값."""
    ext = _live_px.get("ext") or {}
    return {t for t in tickers if ext.get(t)}


def _get_live_prices(tickers: list[str]) -> dict[str, float]:
    """실시간 현재가 조회. 신선도와 재시도 대기는 **티커마다** 따로 판정한다.

    값은 `live_quotes.get_quotes` 에서 온다 — market_snapshot(DB) 이 인스턴스와
    사용자 사이의 **공용 60초 캐시**다. 출처 호출 수는 서로 다른 심볼 수에 비례한다
    (미국은 FMP quote, 한국 등은 yfinance — 출처 선택은 price_source.route).

    신선도: 60초가 지난 스냅샷은 실시간으로 내보내지 않는다 — 출처가 실패해 get_quotes
    가 묵은 스냅샷을 돌려줘도 여기서 걸러진다 (묵은 가격이 is_live=true 로 나가던 사고).
    받은 값은 **받은 시각**부터 60초 동안 쓴다.

    예전 구조가 낸 사고 (2026-11-25 검증):
      · 재시도 대기가 프로세스 전체에 하나였다. 시세가 없는 종목(NE-A) 하나가 0건을
        돌려주자 300초 대기가 걸려, 그 뒤 모든 사용자의 모든 종목이 장중에 '종가' 로
        나갔다. → 대기는 못 받은 종목에만 건다.
      · 성공해도 5초 동안 전체를 막았다. 그 사이 만료된 종목은 다시 묻지 못하고
        종가로 떨어졌다.
      · 캐시 시각을 '스냅샷이 쓰인 시각' 으로 적어서, 55초 된 스냅샷은 받은 지 5초 만에
        만료됐다. 둘이 겹쳐 NVDA 가 25초 안에 실시간 151.33 → 종가 165.05 → 실시간
        151.78 로 오갔고 1DAY 가 −1.85% ↔ +6.6% 로 뒤집혔다.
      · 신선도를 **두 번** 판정했다 (ISSUES R-3). 다시 물을 목록은 시작 시각으로, 돌려줄
        값은 느린 `get_quotes` 가 끝난 뒤의 시각으로 걸러서, 시작할 때 나이가
        [60 − 조회 시간, 60)초인 종목은 다시 묻지도 돌려주지도 않았다 — 그 응답 한 번만
        `price_source:'close'`(전 세션 종가·등락)로 나갔다 (48회 중 2회, 부하 중 더 잦다).
        → 판정은 시작 시각에 한 번. 그때 신선했던 값과 이번에 받은 값을 그대로 돌려준다.
    """
    from backend.services.live_quotes import get_quotes, live_max_age
    from backend.services.market_calendar import price_can_move

    # 가격이 변할 수 없는 종목은 여기서 뺀다. 게이트가 티커별이어야 하는
    # 이유는 보유 목록에 시장이 섞이기 때문이다 — 시장 하나로 뭉뚱그리면
    # 한국장 시간에 한국 종목이 막히고, 미국장 시간에 닫힌 KRX 종목을 조회한다.
    tickers = list(dict.fromkeys(t for t in tickers if price_can_move(t)))
    if not tickers:
        return {}

    now = _time.time()
    with _live_lock:
        # ET 날짜가 바뀌면 전량 폐기 (어제 가격이 오늘 실시간으로 주입되는 것 방지)
        today_key = datetime.now(_ET_TZ).date().isoformat() if _ET_TZ else ""
        if _live_px.get("day") != today_key:
            _live_px["day"] = today_key
            _live_px["prices"] = {}
            _live_px["retry_at"] = {}
            _live_px["ext"] = {}
            _live_px["carry"] = {}
        cached: dict[str, tuple[float, float]] = _live_px["prices"]
        retry_at: dict[str, float] = _live_px.setdefault("retry_at", {})
        # 신선도는 **이 시각(now)에 한 번만** 판정한다. 여기서 신선한 값은 돌려줄 값으로
        # 바로 떼어 둔다 — 아래 조회가 느려 그 사이 60초를 넘겨도 이번 응답에서는 뺄 수
        # 없다 (빼면 다시 묻지도 않은 채 종가로 떨어진다, R-3).
        fresh = {t: cached[t][0] for t in tickers
                 if t in cached and now - cached[t][1] < _LIVE_TTL}
        # 만료됐거나 없는 티커 중 대기 중이 아닌 것만 다시 묻는다
        need = [t for t in tickers if t not in fresh and retry_at.get(t, 0.0) <= now]
    got: dict[str, float] = {}

    if need:
        try:
            # backfill=False: 여기서 필요한 건 현재가뿐이다 (확정 종가는 수집기가 채운다).
            # interval="2m": yfinance 경로(한국 등)의 봉 간격 — 예전 이 함수의 값과 같다.
            quotes = get_quotes(need, max_age=_LIVE_TTL, backfill=False, interval="2m")
        except Exception:
            # 침묵하지 않는다 — 이 상태가 안 보여서 오래된 가격이 실시간으로 표시됐다.
            # 그 묶음만 짧게 쉰다. 다른 요청의 다른 종목은 막지 않는다.
            logger.warning("실시간 시세 수집 실패 (%d개) — %d초 동안 이 종목들은 확정 종가로 표시된다",
                           len(need), _LIVE_RETRY_ERR, exc_info=True)
            until = _time.time() + _LIVE_RETRY_ERR
            with _live_lock:
                for t in need:
                    _live_px["retry_at"][t] = until
            quotes = None
        if quotes is not None:
            got_at = _time.time()
            dead: list[str] = []
            # 남의 실패·느림으로 묵은 값을 받은 종목 → 그쪽이 알려 준 재시도 대기(초). 장중 한국 종목은
            # 인스턴스 하나만 출처를 부르므로(`live_quotes._kr_lease_*`), 그 인스턴스의 실패나 지연에
            # 여기서까지 300초를 걸면 모든 인스턴스의 한국 보유가 5분 동안 종가로 그려진다.
            soon: dict[str, float] = {}
            with _live_lock:
                for t in need:
                    q = quotes.get(str(t).upper().strip())
                    px = age = None
                    if q:
                        try:
                            px, age = float(q.get("price")), float(q.get("age_sec"))
                        except (TypeError, ValueError):
                            px = None
                    # 장중 한국 종목은 get_quotes 가 KR_LIVE_MAX_AGE(120초)까지 다시 받지 않는다 — 같은
                    # 상한으로 거른다 (`live_max_age`). 60초로 거르면 61~120초 값이 '묵음' 으로 버려져
                    # 장중 한국 보유가 300초 동안 종가로 떨어진다.
                    if px is None or not (px > 0) or age != age or age >= live_max_age(t, _LIVE_TTL):
                        dead.append(t)    # 없거나 묵은 스냅샷 — 실시간으로 내보내지 않는다
                        ra = _retry_after(q)
                        if ra is not None:
                            soon[t] = ra
                        continue
                    cached[t] = (px, got_at)
                    got[t] = px
                    _live_px["retry_at"].pop(t, None)
                    _live_px.setdefault("ext", {})[t] = _is_extended_trade(q)
                    _live_px.setdefault("carry", {})[t] = _is_pre_open_carry(q)
                for t in dead:
                    _live_px["retry_at"][t] = got_at + soon.get(t, _LIVE_RETRY_FAIL)
            failed = [t for t in dead if t not in soon]
            if failed:
                # 못 받은 종목만 기다린다 (§2.3 — 그 사실은 남긴다).
                logger.warning("실시간 시세 %d/%d종목 — 못 받은 %d종목은 %d초 동안 다시 묻지 않는다 (예: %s)",
                               len(need) - len(dead), len(need), len(failed), _LIVE_RETRY_FAIL,
                               ", ".join(map(str, failed[:5])))
            if soon:
                # 실시간이 아닌 것은 같다 — 확정 종가로 그린다. 대기만 짧다 (그 사실도 남긴다).
                logger.warning("실시간 시세 %d종목은 다른 인스턴스의 실패·지연으로 묵은 값이라 종가로 그리고 "
                               "최대 %.0f초 뒤 다시 묻는다 (예: %s)", len(soon), max(soon.values()),
                               ", ".join(map(str, list(soon)[:5])))

    # 다시 거르지 않는다 — 시작 시각에 신선했던 값 + 이번에 받은 값. 못 받은 종목(만료·
    # 대기·실패)만 빠지고, 그 사실은 위 경고가 남긴다.
    # 장전 이월가(`_is_pre_open_carry`)는 실시간가가 아니다 — 받은 값이지만 오늘 체결이 아니므로
    # 내보내지 않는다. 그러면 호출자는 마지막 확정 세션(종가·등락·날짜)으로 그린다. 받기 실패가
    # 아니라 대기·경고를 걸지 않는다 (캐시에는 남겨 60초 안에 다시 묻지 않는다).
    carry = _live_px.get("carry") or {}
    return {t: got[t] if t in got else fresh[t] for t in tickers
            if (t in got or t in fresh) and not carry.get(t)}


# ── 확정 종가 (장 마감 뒤 · DB 반영 전) ─────────────────────────────────────────

_SETTLED_MEMO_TTL = 60
_settled_memo: dict = {}          # 티커 묶음 → (계산 시각, 결과)


def _get_settled_closes(tickers: list[str]) -> dict[str, tuple]:
    """장이 닫힌 종목의 마지막 확정 세션 종가. {티커: (세션 날짜 Timestamp, 종가, DB 에 이미 있나)}.

    값은 `live_quotes.settled_closes` (한국은 공식 종가 기록, 미국은 확정 뒤 스냅샷).
    `/metrics`·`/equity-curve`·`/holdings-detail` 이 거의 동시에 같은 묶음을 묻기 때문에
    60초 동안 결과를 나눠 쓴다. DB 가 없으면 비교할 저장본도 스냅샷도 없으므로 빈 결과다.
    실패하면 빈 결과 + 경고 — 평가가 전 세션 종가로 남을 뿐 틀린 값을 만들지는 않는다.
    """
    from backend.db import is_available
    from backend.services.market_calendar import price_can_move, uses_session_calendar
    frozen = sorted({str(t).upper().strip() for t in tickers
                     if t and uses_session_calendar(t) and not price_can_move(t)})
    if not frozen or not is_available():
        return {}
    key = ",".join(frozen)
    now = _time.time()
    hit = _settled_memo.get(key)
    if hit is not None and now - hit[0] < _SETTLED_MEMO_TTL:
        return hit[1]
    try:
        from backend.services.live_quotes import last_stored_dates, settled_closes
        got = settled_closes(frozen)
        have = last_stored_dates(list(got)) if got else {}
        have = have or {}
        out = {t: (pd.Timestamp(day), float(px),
                   have.get(t) is not None and have[t] >= day)
               for t, (day, px) in got.items()}
    except Exception:
        logger.warning("확정 종가 조회 실패 (%d개) — 장 마감 뒤 DB 반영 전 종목은 전 세션 종가로 "
                       "평가된다", len(frozen), exc_info=True)
        out = {}
    if len(_settled_memo) > 500:
        _settled_memo.clear()
    _settled_memo[key] = (now, out)
    return out


def _ensure_prev_close(df: pd.DataFrame, tickers: list[str]) -> pd.DataFrame:
    """보유 평가용 **희소** 프레임을 보완한다 (`/metrics` 1DAY · `/holdings-detail`).

    ① DB에 전일 데이터가 없어 2행 미만인 종목의 최근 종가를 출처에서 보완한다.
       출처는 price_source.route() — FMP·국채 경로는 `price_source.download_close`
       (FMP 일봉), 나머지(한국 등, FMP 키가 없으면 전부)는 예전처럼 yfinance 5d.
    ② 장이 닫혔는데 그 세션 종가가 프레임에 없는 종목에 확정 종가 관측치를 넣는다
       (`_get_settled_closes`). 희소 프레임이라 '없다' 를 정확히 알 수 있다 — 관측치가
       이미 있으면(DB 에 들어왔으면) 건드리지 않는다. 그러면 일변동은 그 세션 대
       전 세션의 '마지막 두 실제 관측치' 가 된다 (price_series.daily_change).
    """
    df = _fill_thin_prev_close(df, tickers)
    return _fill_settled_sparse(df, tickers)


_THIN_FAIL_TTL = 300      # 받아도 관측치가 둘 미만인 종목(신규·상장폐지) — 5분 동안 다시 받지 않는다


def _thin_key(t: str) -> str:
    from backend.services.shared_cache import ticker_market
    return f"thin_prev_close:v1:{ticker_market(t)}:{t}"


def _thin_ttl(t: str) -> int:
    from backend.services.market_calendar import price_can_move
    return 300 if price_can_move(t) else 1800


def _fetch_thin(thin: list[str]) -> dict[str, pd.Series]:
    """얇은 종목들의 최근 종가 (관측치 둘 이상인 것만). 출처 실패는 예외."""
    from backend.services.price_source import route
    via_fmp = [t for t in thin if route(t)[0] in ("fmp", "treasury")]
    via_yf = [t for t in thin if t not in set(via_fmp)]
    parts = []
    if via_fmp:
        from backend.services.price_source import download_close
        # 1mo: 연휴가 겹쳐도 관측치가 둘 이상 남도록 (5d 는 달력일이라 모자랄 수 있다)
        fx = download_close(via_fmp, "1mo")
        if fx is not None and not fx.empty:
            parts.append(fx)
    if via_yf:
        import yfinance as yf
        from backend.db.market_cache import _yf_sem
        with _yf_sem:
            extra = yf.download(via_yf, period="5d", progress=False, auto_adjust=True)
        if not extra.empty:
            close = extra["Close"] if isinstance(extra.columns, pd.MultiIndex) else extra
            if isinstance(close, pd.Series):
                close = close.to_frame(name=via_yf[0])
            parts.append(close)
    out: dict[str, pd.Series] = {}
    for close in parts:
        for t in thin:
            if t in close.columns and t not in out:
                col = close[t].dropna()
                if len(col) >= 2:
                    out[t] = col
    return out


def _fill_thin_prev_close(df: pd.DataFrame, tickers: list[str]) -> pd.DataFrame:
    """관측치가 둘 미만인 종목의 최근 종가를 출처에서 받아 채운다 (전일 종가가 있어야 일변동이 난다).

    받은 종가는 종목 단위 공용 캐시(DB)에 둔다 (services/shared_cache) — 모든 사용자에게 같은
    값이다. 예전에는 캐시가 없어서 보유 상세·지표를 열 때마다, 사용자마다 같은 종목을 다시
    받았고, 받아도 없는 종목(신규·상장폐지)은 매 요청 출처를 불렀다. 그런 종목은 5분 동안
    다시 받지 않는다 (실패 표식만 남기고 값으로 저장하지 않는다 — §2.3).
    """
    from backend.services import shared_cache as sc
    thin = [t for t in tickers if t not in df.columns or df[t].dropna().shape[0] < 2]
    if not thin:
        return df
    got: dict[str, pd.Series] = {}
    need: list[str] = []
    for t in thin:
        found, v = sc.peek(_thin_key(t), mem_ttl=_thin_ttl(t), decode=sc.decode_series)
        if not found:
            need.append(t)
        elif v is not None:
            got[t] = v
    if need:
        try:
            fetched = _fetch_thin(need)
        except Exception:
            # 보완에 실패하면 그 종목의 전일 종가가 없는 채로 돌아가고, 일변동이
            # 조용히 빠진다(변동액에서는 빠지고 분모에는 남는다). 돌려주는 값은
            # 그대로 두되 어느 종목이 얇은지 남긴다 (ISSUES C). 1분 뒤 다시 받는다.
            logger.warning("전일 종가 보완 실패 (%d개: %s) — 해당 종목의 일변동이 빠진다",
                           len(need), ", ".join(map(str, need[:10])), exc_info=True)
            fetched = None
            for t in need:
                sc.store_failure(_thin_key(t), neg_ttl=60)
        if fetched is not None:
            for t in need:
                col = fetched.get(t)
                if col is not None:
                    sc.store(_thin_key(t), col, ttl=_thin_ttl(t), encode=sc.encode_series)
                    got[t] = col
                else:
                    sc.store_failure(_thin_key(t), neg_ttl=_THIN_FAIL_TTL)
    if not got:
        return df
    df = df.copy()
    for t, col in got.items():
        df = df.combine_first(col.rename(t).to_frame())
    df.sort_index(inplace=True)
    return df


def _has_value(df: pd.DataFrame, day, t: str) -> bool:
    """그 날짜·종목 칸에 값이 있는가 (같은 날짜 행이 둘이어도 하나라도 있으면)."""
    if t not in df.columns or day not in df.index:
        return False
    v = df.loc[day, t]
    if isinstance(v, (pd.Series, pd.DataFrame)):
        return bool(pd.notna(v.to_numpy()).any())
    return bool(pd.notna(v))


def _fill_settled_sparse(df: pd.DataFrame, tickers: list[str]) -> pd.DataFrame:
    settled = _get_settled_closes(tickers)
    if not settled:
        return df
    out = None
    for t, (day, px, _in_db) in settled.items():
        if t not in tickers:
            continue
        if _has_value(df, day, t):
            continue                                  # 이미 실제 관측치가 있다
        if out is None:
            out = df.copy()                           # 메모리 캐시 객체를 고치지 않는다
        out.loc[day, t] = px
    if out is None:
        return df
    out.sort_index(inplace=True)
    return out


def _session_today(ticker: str) -> pd.Timestamp:
    """이 티커의 '오늘' — 자기 거래소의 현지 날짜 (tz 없는 Timestamp).

    한국 종목은 KST, 그 밖(미국 주식·24시간 자산)은 ET. 서버 로컬 타임이 아니라
    거래소 시각으로 읽어야 KST 서버에서도 미국 거래일과 어긋나지 않는다.
    """
    from backend.services.market_calendar import uses_kr_session_calendar, now_et, now_kst
    n = now_kst() if uses_kr_session_calendar(ticker) else now_et()
    return pd.Timestamp(n.date())


def _may_add_row(ticker: str, market: "str | None") -> bool:
    """이 종목 때문에 프레임에 **새 날짜 행**을 만들어도 되는가.

    프레임의 시장(`market`)에 속한 종목만 된다. 한국 프레임에 미국 세션 날짜의 행이
    생기면 그 행은 한국 종목이 ffill 로 채운 가짜 거래일이고, 행의 유무가 그 미국 종목의
    실시간가가 있느냐에 따라 오갔다 — 같은 요청 두 번에 한국 1W 가 −9.57% ↔ −4.22%
    (곡선 끝 11-24 ↔ 11-23). 마지막 가격 행 뒤의 거래는 마지막 행에 얹히므로, 행이
    생겼다 사라지면 매도가 그날 성과로 셌다 빠졌다 한다 (portfolio_calculator 재생).
    `market=None` 이면 예전처럼 제한하지 않는다 (시장을 모르는 호출자).
    """
    if not market:
        return True
    from backend.services.markets import belongs_to
    return belongs_to(ticker, market)


def _inject_live(df: pd.DataFrame, market: "str | None" = None,
                 extended_out: "dict | None" = None) -> pd.DataFrame:
    """가격이 변할 수 있는 종목의 **자기 세션 날짜** 행에 실시간 현재가를,
    장이 닫혔고 DB 에 아직 그 세션이 없는 종목의 **그 세션 날짜** 행에 확정 종가를 넣는다.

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

    확정 종가: 이 프레임은 ffill 돼 있어 '그 칸이 진짜 관측치인가' 를 값으로 알 수
    없다. 그래서 DB 의 마지막 저장일로 판단한다 — DB 에 그 세션이 있으면 건드리지
    않고, 없으면(또는 칸이 비었으면) 넣는다.

    `market` — 이 프레임의 시장. 주면 그 시장 종목만 새 날짜 행을 만들 수 있다
    (`_may_add_row`). 다른 시장 종목은 이미 있는 행의 자기 칸만 채운다.

    `extended_out` — 주면 **시간외 체결**(`_is_extended_trade`)을 넣은 칸을 {종목: 'YYYY-MM-DD'}
    로 적어 준다. 자산곡선 마지막 점의 '시간외 가격' 표시가 시계가 아니라 이 출처로 정한다 (O-3).
    """
    if df.empty:
        return df
    from backend.services.market_calendar import price_can_move

    cols = list(df.columns)
    live = _get_live_prices(cols)
    settled = _get_settled_closes(cols)
    if not live and not settled:
        return df
    df = df.copy()
    ext = _live_extended(live) if extended_out is not None else set()

    injected = 0
    for t, p in live.items():
        # _get_live_prices 가 이미 price_can_move 로 거르지만 여기서도 묻는다 —
        # 이 함수의 계약("티커별 게이트")이 호출 순서에 기대지 않게.
        if t not in df.columns or not (p > 0) or not price_can_move(t):
            continue
        day = _session_today(t)
        if day not in df.index and not _may_add_row(t, market):
            continue
        df.loc[day, t] = p
        injected += 1
        if t in ext:
            extended_out[t] = day.strftime("%Y-%m-%d")
    for t, (day, p, in_db) in settled.items():
        if t not in df.columns or not (p > 0) or price_can_move(t):
            continue
        if in_db and _has_value(df, day, t):
            continue                                  # DB 의 확정 종가가 이미 들어 있다
        if day not in df.index and not _may_add_row(t, market):
            continue
        df.loc[day, t] = p
        injected += 1
    if not injected:
        return df
    df.sort_index(inplace=True)
    df.ffill(inplace=True)
    return df
