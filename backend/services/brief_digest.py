"""
backend/services/brief_digest.py
────────────────────────────────
브리핑의 **시장 공용** 섹션 — 모든 이용자에게 같은 글 (운영자 결정 2026-12-08).

  · 전날 브리핑 섹션 3 '오늘 장 시작 전 빅 이벤트' — 다음 정규장(그 시장의 '오늘 세션') 전에 예정된 발표
    (경제지표 발표 시각, 중앙은행·정부 발표, 주요 기업 실적 발표 예정)와 화제가 되는 사건(증권가 리포트로
    화제인 이슈 포함). 키 = 시장 + 그 세션 날짜.
  · 장중 브리핑 섹션 3 '지금 시장에서 화제인 사건' — 2~3개. 키 = 시장 + 오늘 + 시간 구간(`HOT_BUCKET_MIN`).

예전 섹션 3('모니터링 항목'·'남은 장 체크포인트')은 사용자 보유를 넣고 모델이 '검토해 볼 만한 점' 을 썼다 —
특정인의 재산 상황을 반영한 투자판단 조언으로 읽힐 수 있다 (자본시장법 제6조, 대법원 2018도4413). 이 섹션은
**개인 데이터를 보지 않는다**: 프롬프트·키·저장값 어디에도 보유·사용자가 없다 (§2.2).

만드는 법 (`scenario_presets` 와 같은 틀): Perplexity 로 근거 수집 → Anthropic 이 사실·일정만 정리 →
표현 검사(`daily_report.enforce_objective_tone` — 위반이면 한 번 다시, 그래도면 그 문장을 빼고 경고) →
근거 표식([W2])을 수집한 출처 주소로 링크. `shared_cache.get_or_fetch` 로 인스턴스 사이에서도 한 번만
만들고(lease), 실패는 값으로 저장하지 않고 `::neg` 로 짧게 기억한다. 근거 수집이 비면 만들지 않는다 —
근거 없이 만들면 '오늘의 사건' 이 아니라 모델의 사전지식이다.

관리자 스위치 `ai_enabled` 가 꺼져 있으면 **새로 만들지 않는다** (이미 저장된 글은 보여 준다 — 비용 없음).
그 사실을 섹션에 적는다.
"""
from __future__ import annotations

import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Optional

from backend.services import daily_report as dr

logger = logging.getLogger(__name__)

EVENTS_PREFIX = "brief_events"     # shared_cache.SHARED_PREFIXES 에 등록 (만료 행 정리)
HOT_PREFIX = "brief_hot"           # 〃
FORMAT = "v2"                      # 글 형식·규칙을 크게 바꾸면 올린다 (v2 = 2~3개만, 2026-12-09)
# 섹션 3 은 가장 중요한 2~3개만 (운영자 요청 2026-12-09). 프롬프트로 시키고, 코드로도 자른다(`_items`).
MAX_ITEMS = 3

# 빅 이벤트: 같은 세션 키라도 6시간이 지나면 새로 만든다 — 장 전 밤사이 사건이 바뀐다. 그 6시간 안의
# 이용자는 모두 같은 글을 본다.
EVENTS_TTL = 6 * 3600
HOT_BUCKET_MIN = 60                # 장중 화제: 이 구간마다 한 번
HOT_TTL = 2 * 3600                 # 키에 구간이 있어 다음 구간이면 새 키다 — 수명은 정리용
NEG_TTL = 600                      # 실패 표식 — 그동안은 다시 부르지 않는다 (사용자 수만큼 비용이 나가지 않게)
WAIT = 180.0                       # 다른 인스턴스가 만드는 글을 기다리는 상한

EVENTS_FAILED = "오늘의 빅 이벤트를 만들지 못했습니다 — 잠시 뒤 브리핑을 다시 만들면 새로 작성합니다."
HOT_FAILED = "지금 화제인 사건을 정리하지 못했습니다 — 잠시 뒤 다시 만들면 새로 작성합니다."
AI_OFF = "AI 기능이 관리자 설정으로 꺼져 있어 새로 만들지 않았습니다."

_ITEM_RE = re.compile(r"^\s*[*\-•]\s+(?P<body>\S.*)$")


# ── 키 ─────────────────────────────────────────────────────────────────────

def _local_now(market: str, now: Optional[datetime] = None) -> datetime:
    """그 시장 거래소 시각의 지금 (시험 이음매)."""
    from backend.services.intraday_report import local_now
    return local_now(market, now)


def _session_open(market: str, d: date) -> datetime:
    """그 날 정규장 시작 시각 (거래소 시간대) — 한국 09:00 KST · 미국 09:30 ET."""
    from backend.services.market_calendar import ET, KST
    if market == "KR":
        return datetime(d.year, d.month, d.day, 9, 0, tzinfo=KST)
    return datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET)


def _session_close(market: str, d: date) -> datetime:
    """그 날 정규장 마감 시각 — 한국 15:30 KST · 미국 16:00 ET(조기 폐장일 13:00)."""
    from backend.services.market_calendar import KST, us_close_datetime
    if market == "KR":
        return datetime(d.year, d.month, d.day, 15, 30, tzinfo=KST)
    return us_close_datetime(d)


def events_session_date(market: str, now: Optional[datetime] = None) -> date:
    """빅 이벤트가 다루는 세션 — 아직 끝나지 않은 첫 정규장.

    = max(전날 브리핑 기준 세션(`brief_session_date`)의 다음 거래일, 하한) 이상인 첫 거래일. 하한은 거래소 시각의
    오늘, 오늘 정규장 마감이 지났으면 내일이다.

    하한이 필요한 이유 (리뷰 2026-12-08): 한국 기준 세션은 **관측된** 거래일이라 평일 공휴일을 건너뛴다 — 월요일이
    공휴일이면 화요일 아침에도 기준 세션은 금요일이고, 그 다음 평일인 지난 월요일이 키가 돼 지난 날짜의 '장 시작 전'
    글이 모든 이용자에게 나갔다 (연휴 뒤 목요일까지도). 15:30~16:00 KST(종가 확정 전)에는 이미 끝난 오늘이 키였다.

    미국은 NYSE 규칙 캘린더(`is_us_trading_day`)로 휴장일을 건너뛴다. 한국은 캘린더가 관측 기반이라 **미래의**
    공휴일을 모른다 — 주말만 건너뛴다. 그래서 한국 평일 공휴일 **당일**(과 그 전날 마감 뒤)에는 그 공휴일 날짜가
    키가 된다 (그날 글의 머리 줄 날짜가 휴장일이다). 다음 날이 되면 하한이 그 날을 넘어가 새 키로 만들어진다.
    """
    from backend.services.market_calendar import is_us_trading_day
    n = _local_now(market, now)
    floor = n.date()
    if n >= _session_close(market, floor):
        floor += timedelta(days=1)
    d = dr.brief_session_date(market, now) + timedelta(days=1)
    if d < floor:
        d = floor
    for _ in range(15):
        if (d.weekday() < 5) if market == "KR" else is_us_trading_day(d):
            return d
        d += timedelta(days=1)
    raise RuntimeError(f"15일 안에 다음 {market} 거래일이 없다")


def events_key(market: str, session: date) -> str:
    """`brief_events:v2:{US|KR}:{세션}` — 시장·날짜뿐. 사용자·보유는 들어가지 않는다 (§2.1·§2.2)."""
    return f"{EVENTS_PREFIX}:{FORMAT}:{market}:{session.isoformat()}"


def hot_bucket(market: str, now: Optional[datetime] = None) -> str:
    """그 시장 거래소 시각의 시간 구간 — `2026-12-08T10:00` (구간 시작)."""
    from backend.services.intraday_report import local_now
    n = local_now(market, now)
    m = (n.hour * 60 + n.minute) // HOT_BUCKET_MIN * HOT_BUCKET_MIN
    return f"{n.date().isoformat()}T{m // 60:02d}:{m % 60:02d}"


def hot_key(market: str, bucket: str) -> str:
    return f"{HOT_PREFIX}:{FORMAT}:{market}:{bucket}"


# ── 스위치 ───────────────────────────────────────────────────────────────────

def ai_enabled() -> bool:
    """관리자 스위치 `ai_enabled` (관리자 예외 없음 — 공용 콘텐츠는 누가 불러도 같은 비용이다).

    스위치 값은 `settings_repo.get_flag` 가 준다 — DB 를 못 읽어도 예외 없이 마지막 성공값(없으면 기본값 켜짐)을
    준다 (앱의 다른 AI 경로와 같은 정책). 여기서 예외가 나는 것은 import·호출 자체가 깨졌을 때뿐이고, 그때는
    꺼진 것으로 본다 (닫힌 쪽, §2.3).

    섹션 2 의 종목 공용 블록(`daily_report._why_blocks`·`intraday_report` 의 종목 뉴스)은 이 스위치를 따로 보지
    않는다 — 브리핑 라우트의 `ai_feature_user` 가 이미 일반 사용자를 막고(503), 관리자는 스위치가 꺼져도 브리핑을
    만들 수 있어 그 블록은 만들어진다. 섹션 3(이 모듈)만 관리자도 새로 만들지 않는다: 한 번 만들면 모든 이용자에게
    가는 시장 공용 글이라, 스위치를 끈 동안에는 새 글을 내지 않는다."""
    try:
        from backend.services.auth import ai_enabled_for
        return bool(ai_enabled_for(None))
    except Exception:
        logger.warning("ai_enabled 스위치를 읽지 못했다 — 꺼진 것으로 보고 새로 만들지 않는다", exc_info=True)
        return False


# ── 수집·작성 ────────────────────────────────────────────────────────────────

def _search(query: str, market: str, label: str, registry: list) -> str:
    """Perplexity 한 번 → 본문 인용 번호를 [W] 로 바꾸고 출처 목록을 붙인 글. 실패·빈 결과는 ""."""
    from backend.services import perplexity
    got: list = []
    text = perplexity.search(query, market=market, max_tokens=1500, label=label, sources=got)
    if not (text or "").strip():
        return ""
    return dr._number_web_sources(text, got, registry)


def _market_name(market: str) -> str:
    return "한국" if market == "KR" else "미국"


def _events_query(market: str, session: date, today: date) -> str:
    if market == "KR":
        scope = ("the SOUTH KOREAN stock market (KOSPI/KOSDAQ) regular session on "
                 f"{session.isoformat()} (Korea time). Include: Korean economic data releases scheduled that "
                 "day (name, release time KST); Bank of Korea, Financial Services Commission, Ministry of "
                 "Economy and Finance or KRX announcements; notable Korean company earnings or disclosures "
                 "scheduled; brokerage research reports or rating changes widely discussed in Korean press; "
                 "and overnight US/global events Korean media say traders are watching.")
    else:
        scope = ("the US stock market regular session on "
                 f"{session.isoformat()} (New York time). Include: US economic data releases scheduled that "
                 "day (name, release time ET, prior and consensus if reported); Federal Reserve, Treasury or "
                 "White House announcements or speeches scheduled; notable company earnings scheduled (before "
                 "the open / after the close); analyst reports or rating changes widely discussed; and the "
                 "most talked-about market events of the last 24 hours.")
    return (f"Today is {today.isoformat()}. List 6-10 items scheduled for or ahead of {scope}\n"
            "For each item: date and time with time zone, one factual sentence, exact outlet. "
            "Facts and schedules only — no forecasts, no investment recommendations.\n" + dr._SOURCE_RULE_EN)


def _hot_query(market: str, as_of: str) -> str:
    who = "South Korean (KOSPI/KOSDAQ)" if market == "KR" else "US"
    return (f"Right now ({as_of}) the {who} stock market regular session is in progress. What are the 2-3 "
            "most talked-about events or news stories in that market today (since the previous close)? For each: "
            "what happened, when (time with time zone), exact outlet, one or two factual sentences. "
            "Facts only — no forecasts, no investment recommendations.\n" + dr._SOURCE_RULE_EN)


def _events_prompt(market: str, session: date, web: str) -> str:
    zone = "KST" if market == "KR" else "ET"
    label = dr.session_label(session)
    return f"""아래는 {_market_name(market)} 증시 {label} 정규장을 앞두고 웹에서 모은 일정·사건 자료입니다.

=== 수집 자료 ===
{web}

=== 지시사항 ===
아래 자료로만 작성하라. 검색하거나 기억에 의존하지 마라. 자료에 없는 일정·수치·날짜를 지어내지 마라.
{label} {_market_name(market)} 정규장 시작 전에 알려진 주요 발표 일정(경제지표 발표 시각, 중앙은행·정부 발표,
주요 기업 실적 발표 예정)과 시장에서 화제가 되는 사건(증권사 리포트로 화제가 된 이슈 포함) 가운데 가장 중요한
2~3개만 고른다 (중요한 순서로, 3개를 넘기지 마라).
항목마다 한 줄로 쓴다: `* **[분류] 제목:** 사실 설명 1~2문장 [W번호]` — 분류는 경제지표·중앙은행·정부·실적·
증권가·사건 중 하나. 시각은 자료의 표기를 시간대({zone})까지 옮기고, 모르면 날짜만 쓴다.
문장 끝에 근거의 출처 번호([W2])를 붙인다. 번호가 없는 내용은 쓰지 말고 번호를 지어 붙이지 마라.
URL·마크다운 링크는 쓰지 마라 — 링크는 시스템이 번호로 붙인다.
{'금액은 원화(조/억)로 쓰고 달러로 환산하지 마라.' + chr(10) if market == 'KR' else ''}{dr.OBJECTIVE_TONE_RULE}
=== 출력 형식 ===
머리말·맺음말·제목 없이 위 형식의 목록 줄만 쓴다."""


def _hot_prompt(market: str, as_of: str, web: str) -> str:
    zone = "KST" if market == "KR" else "ET"
    return f"""아래는 {as_of} 기준(오늘 {_market_name(market)} 정규장 진행 중) 시장에서 화제가 되는 사건을 웹에서 모은 자료입니다.

=== 수집 자료 ===
{web}

=== 지시사항 ===
아래 자료로만 작성하라. 검색하거나 기억에 의존하지 마라. 자료에 없는 사건·수치·시각을 지어내지 마라.
지금 {_market_name(market)} 증시에서 가장 화제가 되고 있는 사건·이벤트를 가장 중요한 순서로 2~3개만 고른다
(3개를 넘기지 마라).
항목마다 한 줄로 쓴다: `* **제목:** 무엇이 언제 있었는지 사실 설명 1~2문장 [W번호]`. 시각은 시간대({zone})까지.
오늘 지수·종목의 등락률·현재가는 쓰지 마라 (장중 값이라 바뀐다).
문장 끝에 근거의 출처 번호([W2])를 붙인다. 번호가 없는 내용은 쓰지 말고 번호를 지어 붙이지 마라.
URL·마크다운 링크는 쓰지 마라 — 링크는 시스템이 번호로 붙인다.
{'금액은 원화(조/억)로 쓰고 달러로 환산하지 마라.' + chr(10) if market == 'KR' else ''}{dr.OBJECTIVE_TONE_RULE}
=== 출력 형식 ===
머리말·맺음말·제목 없이 위 형식의 목록 줄만 쓴다."""


_SYSTEM = ("당신은 금융 뉴스 편집자입니다. 제공된 자료의 사실·일정만 한국어로 정리하고, 평가·권유·전망·"
           "원인 단정을 쓰지 않습니다. 지정된 목록 형식을 정확히 따릅니다.")


def _items(text: str, max_items: int) -> str:
    """모델 출력에서 목록 줄만 `* ` 꼴로 — 머리말·맺음말은 버린다. 없으면 ""."""
    out = []
    for line in (text or "").splitlines():
        m = _ITEM_RE.match(line)
        if m:
            out.append("* " + m.group("body").strip())
    return "\n".join(out[:max_items])


def _compose(prompt: str, *, api_key: str, max_items: int, what: str,
             registry: list) -> Optional[str]:
    """모델 → 목록 → 표현 검사(위반이면 한 번 다시) → 근거 링크. 목록이 비면 None (실패)."""
    text = _items(dr._call_brief_model(api_key, prompt, system=_SYSTEM, max_tokens=1800, cut="line"), max_items)
    if not text:
        logger.warning("%s: 모델 출력에 목록 줄이 없다 — 저장하지 않는다", what)
        return None

    def _again(hits: list[str]) -> Optional[str]:
        fb = (f"\n\n직전 답이 표현 규칙을 어겼다 — {'; '.join(hits[:8])}. 그런 표현 없이, 자료에 적힌 사실·일정만 "
              "다시 써라.")
        return _items(dr._call_brief_model(api_key, prompt + fb, system=_SYSTEM, max_tokens=1800, cut="line"),
                      max_items)

    text = dr.enforce_objective_tone(text, what, regenerate=_again)
    text = _items(text, max_items)
    if not text:
        logger.warning("%s: 표현 규칙에 걸린 문장을 빼니 남은 항목이 없다 — 저장하지 않는다", what)
        return None
    left = dr.check_objective_tone(text)
    if left:
        # `strip_tone_sentences` 의 불변식이 깨졌다 — 모든 이용자에게 가는 글이라 저장하지 않는다 (닫힌 쪽).
        logger.error("%s: 표현 검사 뒤에도 평가·권유 표현이 남았다 %s — 저장하지 않는다", what, left[:5])
        return None
    vague = dr._vague_sources(text)
    if vague:
        logger.warning("%s: 뭉뚱그린 출처가 남았다 — %s", what, vague)
    return dr._finish_links(text, dr._web_catalog(registry), what)


def _decode(d):
    if isinstance(d, dict) and isinstance(d.get("md"), str) and d["md"].strip():
        return d
    return None


def _shared(key: str, fetch: Callable[[], Optional[dict]], *, ttl: float, label: str) -> dict:
    """공용 캐시에서 읽고 없으면 (스위치가 켜져 있을 때만) 만든다 → {"status", "md", "created_at"}."""
    from backend.services import shared_cache
    if not ai_enabled():
        found, val = shared_cache.peek(key, mem_ttl=ttl, decode=_decode)
        if found and val:
            return {"status": "ok", **val}
        logger.info("%s: ai_enabled 꺼짐 — 새로 만들지 않는다 (%s)", label, key)
        return {"status": "disabled", "md": None}
    val = shared_cache.get_or_fetch(key, fetch, ttl=ttl, neg_ttl=NEG_TTL, decode=_decode,
                                    wait_seconds=WAIT, label=label)
    if val:
        return {"status": "ok", **val}
    return {"status": "failed", "md": None}


def big_events(market: str, *, now: Optional[datetime] = None, api_key: Optional[str] = None,
               log: Optional[Callable[[str], None]] = None) -> dict:
    """전날 브리핑 섹션 3 의 재료 — {"status": "ok"|"failed"|"disabled", "md", "session", "created_at"}."""
    session = events_session_date(market, now)
    key = events_key(market, session)
    key_ = api_key if api_key is not None else os.getenv("ANTHROPIC_API_KEY", "")
    what = f"빅 이벤트({market} {session})"

    def _fetch() -> Optional[dict]:
        if not key_:
            logger.warning("%s: ANTHROPIC_API_KEY 없음 — 만들지 않는다", what)
            return None
        if log:
            log(f"오늘 장 시작 전 빅 이벤트 수집 중 ({_market_name(market)} {session})")
        registry: list = []
        today = _local_now(market, now).date()       # 거래소 시각의 오늘 — UTC 날짜는 한국 아침에 하루 이르다
        web = _search(_events_query(market, session, today), market, f"brief-events-{market}", registry)
        if not web:
            logger.warning("%s: 근거 수집(Perplexity)이 비었다 — 근거 없이 만들지 않는다", what)
            return None
        md = _compose(_events_prompt(market, session, web), api_key=key_, max_items=MAX_ITEMS, what=what,
                      registry=registry)
        if not md:
            return None
        return {"md": md, "market": market, "session": session.isoformat(),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    out = _shared(key, _fetch, ttl=EVENTS_TTL, label=what)
    out["session"] = session.isoformat()
    return out


def hot_topics(market: str, *, now: Optional[datetime] = None, api_key: Optional[str] = None,
               log: Optional[Callable[[str], None]] = None) -> dict:
    """장중 브리핑 섹션 3 의 재료 — {"status", "md", "bucket", "created_at"}."""
    from backend.services.intraday_report import as_of_label, local_now
    bucket = hot_bucket(market, now)
    key = hot_key(market, bucket)
    key_ = api_key if api_key is not None else os.getenv("ANTHROPIC_API_KEY", "")
    what = f"장중 화제({market} {bucket})"

    def _fetch() -> Optional[dict]:
        if not key_:
            logger.warning("%s: ANTHROPIC_API_KEY 없음 — 만들지 않는다", what)
            return None
        if log:
            log(f"지금 화제인 사건 수집 중 ({_market_name(market)})")
        at = as_of_label(market, local_now(market, now))
        registry: list = []
        web = _search(_hot_query(market, at), market, f"brief-hot-{market}", registry)
        if not web:
            logger.warning("%s: 근거 수집(Perplexity)이 비었다 — 근거 없이 만들지 않는다", what)
            return None
        md = _compose(_hot_prompt(market, at, web), api_key=key_, max_items=MAX_ITEMS, what=what,
                      registry=registry)
        if not md:
            return None
        return {"md": md, "market": market, "bucket": bucket, "as_of": at,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    out = _shared(key, _fetch, ttl=HOT_TTL, label=what)
    out["bucket"] = bucket
    return out


# ── 섹션 마크다운 ────────────────────────────────────────────────────────────

EVENTS_TITLE = "## 3. 오늘 장 시작 전 빅 이벤트 (Today's Big Events)"
HOT_TITLE = "## 3. 지금 시장에서 화제인 사건 (Market Talk Now)"


def _created_at(iso: Optional[str]) -> Optional[datetime]:
    """저장값의 정리 시각. 못 읽으면 None + 경고 (§2.3 — 조용히 삼키지 않는다)."""
    try:
        ts = datetime.fromisoformat(str(iso))
        if ts.tzinfo is None:
            raise ValueError("시간대 없음")
        return ts
    except Exception:
        logger.warning("브리핑 공용 섹션: 정리 시각을 읽지 못했다 (%r) — '정리 시각 미상' 으로 적는다", iso,
                       exc_info=True)
        return None


def _created_label(iso: Optional[str], market: str) -> str:
    from backend.services.intraday_report import _tz, _tz_label
    ts = _created_at(iso)
    if ts is None:
        return "정리 시각 미상"
    ts = ts.astimezone(_tz(market))
    return f"{ts:%m/%d %H:%M} {_tz_label(market)} 정리"


def events_section(d: dict, market: str) -> str:
    """섹션 3 — 상태별 문장 (실패·꺼짐을 빈칸으로 숨기지 않는다, §2.3)."""
    session = dr._iso_date(d.get("session"))
    when = f"{dr.session_label(session)} {_market_name(market)} 정규장 기준" if session else "다음 정규장 기준"
    if d.get("status") == "ok" and d.get("md"):
        # 그 세션이 이미 시작된 뒤 정리한 글이면 그렇다고 적는다 — 제목의 '장 시작 전' 과 어긋나지 않게
        # (장중·마감 직후에 처음 만든 경우, 리뷰 2026-12-08).
        ts = _created_at(d.get("created_at"))
        late = (" · 정규장 시작 뒤 정리 — 이미 지난 일정이 섞여 있을 수 있음"
                if ts is not None and session is not None and ts >= _session_open(market, session) else "")
        return (f"{EVENTS_TITLE}\n> {when} · {_created_label(d.get('created_at'), market)}{late}\n"
                f"{_items(d['md'], MAX_ITEMS) or d['md'].strip()}\n")
    msg = AI_OFF if d.get("status") == "disabled" else EVENTS_FAILED
    return f"{EVENTS_TITLE}\n> {when}\n* {msg}\n"


def hot_section(d: dict, market: str) -> str:
    if d.get("status") == "ok" and d.get("md"):
        return (f"{HOT_TITLE}\n> {_created_label(d.get('created_at'), market)}\n"
                f"{_items(d['md'], MAX_ITEMS) or d['md'].strip()}\n")
    msg = AI_OFF if d.get("status") == "disabled" else HOT_FAILED
    return f"{HOT_TITLE}\n* {msg}\n"
