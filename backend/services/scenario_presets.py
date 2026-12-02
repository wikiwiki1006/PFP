"""
services/scenario_presets.py
────────────────────────────
시장 시나리오(/macro) 화면의 **프리셋 8개를 매주 새로** 만든다 (운영자 요청 2026-12-01).

예전 프리셋은 화면 코드(lib/macroScenario.ts)에 박힌 8개였다 — "Fed 긴축 충격" 처럼 일반적인
사건이라 그 주에 시장이 실제로 보고 있는 일과 이어지지 않았다. 지금은:

  매주 월요일 00:00 KST  Cloud Scheduler → POST /api/internal/refresh-scenario-presets
    ① 그 주의 사건 수집 — Perplexity (세계 시장 + 그 시장), 한국은 네이버 뉴스 머리기사도
    ② Anthropic 이 시장마다 8개를 JSON 으로 — 제목 · 한 줄 설명 · 입력칸에 채울 시나리오 문장
       · 근거 사건 · 기준일
    ③ 엄격 검증 (`validate_presets`) — 정확히 8개, 빈 칸 없음, 한국어, 길이 상한, 과장어·이모지 없음.
       통과 못 하면 한 번만 다시 묻고, 그래도 안 되면 **저장하지 않는다** (옛 세트가 그대로 남는다)
    ④ common_cache `scenario_presets:v1:{US|KR}` 에 저장, 바로 전 세트는 `…:prev` 로 밀어 둔다

화면은 GET /api/macro/presets 로 읽는다. 만든 세트가 없거나(첫 주·생성 실패가 길어짐) 너무 오래됐으면
`source: "default"` 와 `presets: null` 을 준다 — 기본 8개는 **화면 쪽 한 벌**
(lib/macroScenario.ts 의 US_PRESETS/KR_PRESETS)이고, 여기에 사본을 두지 않는다 (사본은 갈린다).

규칙:
  · 시장은 키에 들어간다 (§2.1) — 한국 화면이 미국 세트를 받지 않는다.
  · 이 값은 사용자와 무관한 공용 데이터다 (§2.2 — 개인 데이터 없음).
  · 비용이 나가는 경로라 관리자 스위치 `ai_enabled` 를 지난다 (§2.2) — 호출자(routers/internal)가 본다.
  · 실패는 값으로 저장하지 않는다 (§2.3). 실패 이유는 로그로, 화면은 옛 세트 또는 기본 8개.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

PRESET_COUNT = 8
_VERSION = "v1"
# 저장 수명. 매주 덮어쓰므로 길게 둔다 — 생성이 몇 주 실패해도 마지막 세트가 남는다.
_STORE_TTL = 70 * 24 * 3600
# 이보다 오래된 세트는 화면에 내지 않는다 (사건 근거가 한 달 넘게 묵으면 '이번 주' 가 아니다).
MAX_AGE_DAYS = 28
# 생성 중 표식 — 같은 시장을 두 인스턴스(스케줄러 재시도 등)가 동시에 만들지 않게.
_LEASE_SECONDS = 600
# 응답 캐시 (프로세스). 다른 인스턴스는 이 시간 안에 새 세트를 본다.
_READ_CACHE_SECONDS = 300

# 길이 상한 (글자 수). 기존 프리셋: 제목 최장 10자, 시나리오 110~150자.
TITLE_MAX = 20
DESCRIPTION_MAX = 70
PROMPT_MIN, PROMPT_MAX = 60, 360
BASIS_MAX = 200
# 모델이 근거 사건을 '기준일' 로 적는 날짜가 이 범위 밖이면 지어낸 날짜로 본다.
AS_OF_PAST_DAYS = 21

# 과장·선정 표현. 시나리오는 담담한 사실체여야 한다 (운영자 요청).
_HYPE_WORDS = (
    "대박", "폭등", "폭락", "역대급", "떡상", "떡락", "초대박", "광풍", "대참사", "미친",
    "충격적", "경악", "초비상", "패닉", "불기둥", "줍줍", "몰빵", "필승", "확실한 수익",
    "쇼크", "서프라이즈", "공포", "폭탄", "대폭발",
)
# 제목에서만 막는 말 — 본문에서는 사실 서술('유가가 급등했습니다')일 수 있지만, 버튼 이름에
# 붙으면 헤드라인 낚시가 된다 (첫 실생성 2026-12-01: 'Fed 금리 동결 충격' '11월 고용 쇼크').
_TITLE_HYPE_WORDS = ("충격", "급등", "급락", "폭증", "붕괴", "대란")
# 이모지·그림 기호. 한글·CJK 는 건드리지 않는다.
_EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF"
    "\U00002300-\U000023FF\U0000FE0F\U0000200D]"
)
_HANGUL = re.compile(r"[가-힣]")
_LETTER = re.compile(r"[A-Za-z가-힣]")


class PresetValidationError(ValueError):
    """모델 응답이 프리셋 계약을 어겼다. 메시지는 다시 물을 때 모델에게 그대로 준다."""


# ── 주(週) ───────────────────────────────────────────────────────────────────

def _now_kst() -> datetime:
    from backend.services.market_calendar import now_kst
    return now_kst()


def week_start(now: Optional[datetime] = None) -> date:
    """이번 주 월요일 (한국 날짜). 스케줄러가 월요일 00:00 KST 에 부르므로 그날이 된다."""
    d = (now or _now_kst()).date()
    return d - timedelta(days=d.weekday())


def week_label(monday: date) -> str:
    """'12월 1주차' — 그 주의 목요일이 속한 달·주차 (국내에서 흔히 쓰는 주차 셈법).

    월요일 날짜로 세면 11/30(월)이 '11월 5주차' 가 되는데, 그 주 대부분은 12월이다.
    """
    thu = monday + timedelta(days=3)
    return f"{thu.month}월 {(thu.day - 1) // 7 + 1}주차"


# ── 검증 ─────────────────────────────────────────────────────────────────────

def _hangul_ratio(s: str) -> float:
    letters = _LETTER.findall(s)
    if not letters:
        return 0.0
    return len(_HANGUL.findall(s)) / len(letters)


def _check_text(field: str, i: int, s: str, *, max_len: int, min_len: int = 1,
                min_hangul: float = 0.5) -> None:
    where = f"{i + 1}번째 항목의 {field}"
    if len(s) < min_len:
        raise PresetValidationError(f"{where} 가 너무 짧다 ({len(s)}자, 최소 {min_len}자)")
    if len(s) > max_len:
        raise PresetValidationError(f"{where} 가 너무 길다 ({len(s)}자, 최대 {max_len}자)")
    if _EMOJI.search(s):
        raise PresetValidationError(f"{where} 에 이모지·그림 기호가 있다")
    if "!" in s or "！" in s:
        raise PresetValidationError(f"{where} 에 느낌표가 있다")
    for w in _HYPE_WORDS:
        if w in s:
            raise PresetValidationError(f"{where} 에 과장 표현 '{w}' 이 있다")
    if not _HANGUL.search(s) or _hangul_ratio(s) < min_hangul:
        raise PresetValidationError(f"{where} 가 한국어가 아니다")


def validate_presets(raw: Any, *, today: date) -> list[dict]:
    """모델 응답(파싱한 JSON) → 정리된 프리셋 8개. 어기면 PresetValidationError.

    받는 모양: `{"presets": [ {title, description, prompt, basis, as_of}, … ]}` 또는 그 목록.
    하나라도 어기면 세트 전체를 거절한다 — 7개만 쓰거나 고쳐 쓰지 않는다.
    """
    items = raw.get("presets") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise PresetValidationError("presets 목록이 없다")
    if len(items) != PRESET_COUNT:
        raise PresetValidationError(f"프리셋이 정확히 {PRESET_COUNT}개가 아니다 ({len(items)}개)")

    out: list[dict] = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise PresetValidationError(f"{i + 1}번째 항목이 객체가 아니다")
        vals = {}
        for f in ("title", "description", "prompt", "basis", "as_of"):
            v = it.get(f)
            if not isinstance(v, str) or not v.strip():
                raise PresetValidationError(f"{i + 1}번째 항목의 {f} 가 비었다")
            vals[f] = re.sub(r"\s+", " ", v).strip()
        # 제목은 'FOMC 동결' 처럼 약어가 반을 넘을 수 있다 — 한글이 들어 있기만 하면 된다.
        _check_text("title", i, vals["title"], max_len=TITLE_MAX, min_len=2, min_hangul=0.0)
        for w in _TITLE_HYPE_WORDS:
            if w in vals["title"]:
                raise PresetValidationError(f"{i + 1}번째 항목의 title 에 과장 표현 '{w}' 이 있다")
        _check_text("description", i, vals["description"], max_len=DESCRIPTION_MAX, min_len=8)
        _check_text("prompt", i, vals["prompt"], max_len=PROMPT_MAX, min_len=PROMPT_MIN)
        _check_text("basis", i, vals["basis"], max_len=BASIS_MAX, min_len=8)
        try:
            as_of = date.fromisoformat(vals["as_of"])
        except ValueError:
            raise PresetValidationError(f"{i + 1}번째 항목의 as_of 가 YYYY-MM-DD 가 아니다")
        if as_of > today or as_of < today - timedelta(days=AS_OF_PAST_DAYS):
            raise PresetValidationError(
                f"{i + 1}번째 항목의 as_of({as_of}) 가 오늘({today}) 기준 최근 {AS_OF_PAST_DAYS}일 밖이다")
        vals["as_of"] = as_of.isoformat()
        out.append(vals)

    for f in ("title", "prompt"):
        if len({o[f] for o in out}) != len(out):
            raise PresetValidationError(f"{f} 가 겹치는 항목이 있다")
    return out


# ── 저장 ─────────────────────────────────────────────────────────────────────

def _key(market: str) -> str:
    return f"scenario_presets:{_VERSION}:{market}"


def _prev_key(market: str) -> str:
    return _key(market) + ":prev"


def _lease_name(market: str) -> str:
    return f"scenario_presets:{_VERSION}:{market}"


_read_cache: dict[str, tuple[float, Optional[dict]]] = {}
_read_lock = threading.Lock()


def _valid_stored(v: Any, market: str) -> Optional[dict]:
    """DB 에서 읽은 세트가 지금 계약에 맞으면 그대로, 아니면 None (모양이 바뀐 옛 값)."""
    if not isinstance(v, dict) or v.get("market") != market:
        return None
    ps = v.get("presets")
    if not isinstance(ps, list) or len(ps) != PRESET_COUNT:
        return None
    if not all(isinstance(p, dict) and p.get("title") and p.get("prompt") for p in ps):
        return None
    try:
        date.fromisoformat(str(v.get("week_of")))
    except ValueError:
        return None
    return v


def load_stored(market: str) -> tuple[Optional[dict], Optional[dict]]:
    """(최신 세트, 바로 전 세트). DB 를 못 읽으면 (None, None) + 경고."""
    from backend.db.market_cache import get_common_entries
    rows = get_common_entries([_key(market), _prev_key(market)])
    if rows is None:
        logger.warning("[%s] 시나리오 프리셋을 DB 에서 읽지 못했다 — 기본 프리셋으로 응답", market)
        return None, None
    latest = rows.get(_key(market), (None, None))[0]
    prev = rows.get(_prev_key(market), (None, None))[0]
    return _valid_stored(latest, market), _valid_stored(prev, market)


def _save(market: str, new_set: dict, old_latest: Optional[dict]) -> bool:
    """새 세트를 최신으로, 주가 다른 옛 최신은 prev 로. 한 문장(save_common_many). 썼으면 True."""
    from backend.db.market_cache import save_common_many
    rows: list[tuple[str, Any, float]] = [(_key(market), new_set, _STORE_TTL)]
    # 같은 주를 다시 만든 것(force)이면 prev 를 덮지 않는다 — prev 는 '지난주' 로 남는다.
    if old_latest is not None and old_latest.get("week_of") != new_set["week_of"]:
        rows.append((_prev_key(market), old_latest, _STORE_TTL))
    ok = save_common_many(rows)
    with _read_lock:
        _read_cache.pop(market, None)
    return ok


def served_set(market: str, *, now: Optional[datetime] = None, fresh: bool = False) -> Optional[dict]:
    """화면에 보이는 세트 (최신, 깨졌으면 prev, `MAX_AGE_DAYS` 넘게 묵었으면 None).

    `fresh=True` 는 프로세스 응답 캐시를 건너뛰고 DB 를 읽는다 — 사전 생성(services/scenario_picks)이
    다른 인스턴스가 방금 저장한 새 세트를 5분 늦게 보고 지난 세트의 리포트를 만들지 않게.
    """
    hit = None
    if not fresh:
        with _read_lock:
            c = _read_cache.get(market)
            if c is not None and time.monotonic() - c[0] < _READ_CACHE_SECONDS:
                hit = c
    if hit is not None:
        chosen = hit[1]
    else:
        latest, prev = load_stored(market)
        chosen = latest or prev
        with _read_lock:
            _read_cache[market] = (time.monotonic(), chosen)

    if chosen is not None:
        wk = date.fromisoformat(chosen["week_of"])
        if (week_start(now) - wk).days > MAX_AGE_DAYS:
            chosen = None
    return chosen


def current_presets(market: str, *, now: Optional[datetime] = None) -> dict:
    """화면용 응답. 만든 세트가 있으면 그것, 없으면 `source: "default"` (프리셋은 화면 기본값).

    최신 세트가 깨졌으면 prev 를 쓴다. 둘 다 `MAX_AGE_DAYS` 보다 오래됐으면 기본값.
    `current` 는 이번 주에 만든 세트인가 — 이번 주 생성이 실패해 지난주 것을 보이는 중이면 False.
    """
    chosen = served_set(market, now=now)
    this_week = week_start(now)
    if chosen is None:
        return {"market": market, "source": "default", "presets": None,
                "week_of": None, "week_label": None, "generated_at": None, "current": False}
    wk = date.fromisoformat(chosen["week_of"])
    return {
        "market": market,
        "source": "generated",
        "presets": chosen["presets"],
        "week_of": chosen["week_of"],
        "week_label": week_label(wk),
        "generated_at": chosen.get("generated_at"),
        "current": wk == this_week,
    }


# ── 수집 ─────────────────────────────────────────────────────────────────────

# Perplexity 는 같은 키로 동시에 두드리면 429 를 준다 (첫 실생성 2026-12-01: 두 시장을 병렬로
# 돌리자 한국 쪽 두 검색이 모두 429, 근거 없이 끝났다). 검색은 한 번에 하나씩, 실패하면 한 번만
# 잠깐 쉬고 다시 묻는다.
_search_lock = threading.Lock()
_SEARCH_RETRY_WAIT = 8.0


def _search(prompt: str, *, market: str, scoped: bool, label: str) -> str:
    from backend.services import perplexity
    with _search_lock:
        for attempt in (1, 2):
            text = perplexity.search(prompt, market=market, max_tokens=1500, label=label,
                                     scope_by_market=scoped, timeout=40)
            if text.strip() or attempt == 2:
                return text
            logger.info("[%s] %s 검색이 비었다 — %.0f초 뒤 한 번 더", market, label, _SEARCH_RETRY_WAIT)
            time.sleep(_SEARCH_RETRY_WAIT)
    return ""


def _naver_headlines(today: date) -> str:
    """한국 증시 머리기사 (네이버). 못 받으면 빈 문자열 + 경고 — 퍼플렉시티 근거로 계속한다."""
    from backend.services import naver_news
    lines: list[str] = []
    try:
        for q in ("코스피 전망", "증시 이번주 일정"):
            for n in naver_news.search_news(q, display=15, market="KR")[:10]:
                d = datetime.fromtimestamp(n["datetime"]).date()
                if (today - d).days <= 10:
                    lines.append(f"- {d.isoformat()} {n['title']}")
    except Exception as e:      # NaverNewsUnavailable 포함 — 키 없음·401·네트워크
        logger.warning("[KR] 시나리오 프리셋: 네이버 머리기사를 받지 못했다 — 퍼플렉시티만으로 진행 (%s)", e)
        return ""
    seen, out = set(), []
    for ln in lines:
        if ln not in seen:
            seen.add(ln)
            out.append(ln)
    return "\n".join(out[:20])


def gather_events(market: str, today: date) -> dict[str, str]:
    """그 주의 사건 재료. {"global": …, "market": …, "headlines": …} — 실패한 칸은 빈 문자열."""
    common = (f"Today is {today.isoformat()} (Korea time). Answer in English, concise bullet points. "
              "For each item give the date (YYYY-MM-DD), one factual sentence, and why markets care. "
              "Only items you can source; no forecasts of your own.")
    global_q = (
        f"{common}\n\nList the 8-12 most important developments for GLOBAL financial markets "
        "from the past 7 days AND events scheduled for the next 14 days: central bank meetings and "
        "decisions (Fed, ECB, BOJ, PBOC), major economic data releases, trade and tariff policy, "
        "geopolitics, energy and commodities, currency moves, big-tech and semiconductor news."
    )
    if market == "KR":
        market_q = (
            f"{common}\n\nList the 8-12 most important developments for the SOUTH KOREAN stock market "
            "(KOSPI/KOSDAQ) from the past 7 days AND scheduled for the next 14 days: Bank of Korea "
            "rate decisions and minutes, export data (semiconductors, autos), KRW/USD, foreign investor "
            "flows, government capital-market policy (value-up, short selling, taxes), earnings or "
            "major news of large Korean companies (Samsung Electronics, SK Hynix, Hyundai Motor, "
            "batteries, shipbuilding, defense, bio), and US/China items that transmit into Korea."
        )
    else:
        market_q = (
            f"{common}\n\nList the 8-12 most important developments for the US stock market from the "
            "past 7 days AND scheduled for the next 14 days: FOMC and Fed speakers, CPI/PCE/jobs data, "
            "Treasury yields, fiscal and tariff policy, mega-cap and AI/semiconductor earnings or news, "
            "sector rotations, credit markets."
        )
    out = {
        "global": _search(global_q, market=market, scoped=False, label=f"scenario-presets-global-{market}"),
        "market": _search(market_q, market=market, scoped=True, label=f"scenario-presets-{market}"),
        "headlines": _naver_headlines(today) if market == "KR" else "",
    }
    return out


# ── 생성 ─────────────────────────────────────────────────────────────────────

def _prompt(market: str, today: date, events: dict[str, str], feedback: str = "") -> str:
    focus = ("the SOUTH KOREAN stock market (KOSPI/KOSDAQ) and global markets as they transmit into Korea"
             if market == "KR" else "the US stock market and global markets")
    blocks = [f"[Global markets — this week]\n{events.get('global') or '(not available)'}",
              f"[{'Korean' if market == 'KR' else 'US'} market — this week]\n"
              f"{events.get('market') or '(not available)'}"]
    if events.get("headlines"):
        blocks.append(f"[Korean press headlines]\n{events['headlines']}")
    retry = (f"\n\nYour previous answer was rejected: {feedback}\nFix that and answer again."
             if feedback else "")
    if market == "KR":
        perspective = ("At least 6 of the 8 must name a direct channel into Korean stocks, the KRW or "
                       "Korean rates; the rest may be global events with an obvious Korean transmission. "
                       "Write from a Korean investor's viewpoint.")
    else:
        perspective = ("At least 6 of the 8 must be about the US economy, US policy or US-listed "
                       "companies; the rest may be global events that clearly move US stocks. "
                       "Refer to the US explicitly (미국 증시, 미국 기업) and never write 국내 — "
                       "the reader is looking at the US market.")
    return f"""Today is {today.isoformat()} (Korea time).

You write the 8 preset scenarios for a macro scenario simulator focused on {focus}.
A user clicks a preset; its "prompt" fills the scenario input box, and a separate analysis
pipeline then simulates the market impact of that HYPOTHETICAL scenario.

Ground every preset in the most important CURRENT or UPCOMING events below (the past week and
the next two weeks). Each preset is one plausible way such an event could develop — a mix of
downside, upside and two-sided outcomes, covering different themes (rates, FX, trade, sectors,
geopolitics, earnings, policy). Do not repeat the same event twice.
{perspective}

{chr(10).join(blocks)}

Return ONLY a JSON object, no code fences, no commentary:
{{"presets": [{{"title": "...", "description": "...", "prompt": "...", "basis": "...", "as_of": "YYYY-MM-DD"}}, ... 8 items]}}

Field rules (all text in Korean; tickers/acronyms like FOMC, AI, CPI may stay in English):
- title: {TITLE_MAX} characters max, a short noun phrase naming the scenario (e.g. "한국은행 금리 인하").
- description: {DESCRIPTION_MAX} characters max, one sentence saying what is assumed.
- prompt: {PROMPT_MIN}-{PROMPT_MAX} characters, 2-3 sentences describing the hypothetical development
  and its first-order effects, written in plain declarative Korean ending in "-습니다", like:
  "수출과 내수가 함께 부진해지자 한국은행이 기준금리를 연속으로 내리고 추가 인하를 시사했습니다. ..."
  Do not present it as confirmed news; it is a scenario.
- basis: {BASIS_MAX} characters max, the real event it is grounded in, with its date, taken from the
  material above only. Never invent an event or a date.
- as_of: the date (YYYY-MM-DD, not after {today.isoformat()}) of the latest fact used in basis.
- Plain, factual wording. No hype or sensational words (titles must not use 충격, 쇼크, 급등,
  급락, 서프라이즈, 붕괴), no exclamation marks, no emojis, no investment advice,
  no specific price targets.{retry}"""


def _ask_model(prompt: str) -> str:
    """Anthropic 한 번 (ai_analysis 의 키·모델). 실패는 예외 그대로 — 호출자가 로그를 남긴다."""
    import anthropic
    from backend.services import ai_analysis
    if not ai_analysis.ANTHROPIC_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY 미설정")
    client = anthropic.Anthropic(api_key=ai_analysis.ANTHROPIC_API_KEY, timeout=150.0, max_retries=1)
    msg = client.messages.create(
        model=ai_analysis.MODEL_OPTIONS["sonnet"],
        max_tokens=4000,
        system=("You output strict JSON only. All user-facing text values are in Korean. "
                "You never invent events, dates or figures that are not in the provided material."),
        messages=[{"role": "user", "content": prompt}],
    )
    if getattr(msg, "stop_reason", None) == "max_tokens":
        raise PresetValidationError("응답이 토큰 한도에서 잘렸다 — 더 짧게")
    return "".join(getattr(b, "text", "") for b in msg.content)


def _parse_json(text: str) -> Any:
    s = (text or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a:
        raise PresetValidationError("JSON 객체가 없다")
    try:
        return json.loads(s[a:b + 1])
    except json.JSONDecodeError as e:
        raise PresetValidationError(f"JSON 을 읽을 수 없다 ({e.msg})")


def generate(market: str, *, today: date,
             should_stop: Optional[Callable[[], bool]] = None) -> list[dict]:
    """수집 → 생성 → 검증. 성공하면 프리셋 8개, 실패하면 예외 (저장은 호출자)."""
    events = gather_events(market, today)
    if not (events.get("global", "").strip() or events.get("market", "").strip()):
        # 근거 없이 만들면 '이번 주 사건' 이 아니라 모델의 사전지식이다 — 만들지 않는다.
        raise RuntimeError("사건 수집이 전부 실패했다 (Perplexity)")
    feedback = ""
    for attempt in (1, 2):
        if should_stop is not None and should_stop():
            raise RuntimeError("시간 한도를 넘어 중단")
        text = _ask_model(_prompt(market, today, events, feedback))
        try:
            return validate_presets(_parse_json(text), today=today)
        except PresetValidationError as e:
            logger.warning("[%s] 시나리오 프리셋 응답 검증 실패 (%d/2): %s", market, attempt, e)
            feedback = str(e)
    raise PresetValidationError(f"두 번 모두 검증 실패: {feedback}")


def refresh(market: str, *, force: bool = False, now: Optional[datetime] = None,
            should_stop: Optional[Callable[[], bool]] = None) -> dict:
    """한 시장의 이번 주 세트를 만든다. 결과 {"market", "status", …}.

    status: "skipped"(이번 주 세트가 이미 있다) · "busy"(다른 쪽이 만드는 중) ·
            "generated" · "failed"(옛 세트는 그대로) · "db_unavailable".
    주 단위로 멱등이다 — force 가 아니면 이번 주 세트가 있을 때 아무것도 부르지 않는다.
    """
    from backend.db.market_cache import release_lease, try_lease
    n = now or _now_kst()
    wk = week_start(n)
    latest, _prev = load_stored(market)
    if latest is not None and latest.get("week_of") == wk.isoformat() and not force:
        return {"market": market, "status": "skipped", "week_of": wk.isoformat()}

    token = uuid.uuid4().hex
    got = try_lease(_lease_name(market), _LEASE_SECONDS, token)
    if got is None:
        # 저장할 수 없는데 만들면 비용만 나간다 — 닫는다.
        logger.error("[%s] 시나리오 프리셋: DB 를 쓸 수 없어 생성하지 않는다", market)
        return {"market": market, "status": "db_unavailable", "week_of": wk.isoformat()}
    if not got:
        logger.info("[%s] 시나리오 프리셋: 다른 인스턴스가 만드는 중 — 건너뜀", market)
        return {"market": market, "status": "busy", "week_of": wk.isoformat()}
    try:
        try:
            presets = generate(market, today=n.date(), should_stop=should_stop)
        except Exception as e:
            logger.error("[%s] 시나리오 프리셋 생성 실패 — 옛 세트를 유지한다: %s", market, e,
                         exc_info=not isinstance(e, PresetValidationError))
            return {"market": market, "status": "failed", "week_of": wk.isoformat()}
        new_set = {
            "market": market,
            "week_of": wk.isoformat(),
            "generated_at": n.isoformat(timespec="minutes"),
            "presets": presets,
        }
        if not _save(market, new_set, latest):
            logger.error("[%s] 시나리오 프리셋을 만들었지만 저장하지 못했다", market)
            return {"market": market, "status": "failed", "week_of": wk.isoformat()}
        logger.info("[%s] 시나리오 프리셋 %s 주 세트 저장: %s", market, wk.isoformat(),
                    " / ".join(p["title"] for p in presets))
        return {"market": market, "status": "generated", "week_of": wk.isoformat(),
                "titles": [p["title"] for p in presets]}
    finally:
        release_lease(_lease_name(market), token)
