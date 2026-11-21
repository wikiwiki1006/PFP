"""
backend/services/report_writer.py
────────────────────────────────────
LENS 종목·산업 리서치 레포트 AI 집필 서비스
yfinance 실제 데이터 + Perplexity 뉴스 + Haiku 구조화 + Sonnet 분석
"""
from __future__ import annotations

import logging
import math
import os
import re
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

import anthropic
import yfinance as yf
from dotenv import load_dotenv

from backend.services.job_store import JobCancelled

load_dotenv(Path(__file__).parent.parent / ".env")

logger = logging.getLogger(__name__)

ANTHROPIC_API_KEY  = os.getenv("ANTHROPIC_API_KEY", "")

def _today() -> str:
    """오늘 날짜. **호출할 때마다** 계산한다.

    예전에는 모듈 상수였다. 서버가 뜬 시각에 한 번 정해지므로, Cloud Run
    인스턴스가 자정을 넘겨 살아 있으면 그 뒤로 만드는 모든 리포트가 **기동일**
    로 날짜를 박는다. 브리프 제목이 어제 날짜로 나가고, 같은 값이 Perplexity
    검색 프롬프트의 "Today:" 로도 들어가 엉뚱한 날의 뉴스를 모은다.
    """
    return datetime.now().strftime("%Y년 %m월 %d일")


def _as_of(market: str) -> str:
    """이 리포트의 수치가 **언제 것인지**. 장중이면 시각과 '장중' 을 함께 적는다.

    `yf.Ticker(...).info` 는 장중 실시간 값을 준다 — 같은 시각에 005930.KS 가
    여기서는 257,750, 확정 종가로는 269,000 이었다. 둘 다 각자 맞지만, 헤더에
    **날짜만** 있으면 읽는 사람은 종가로 읽는다. 리포트는 파일로 남아서 며칠
    뒤에 열리고, 그때는 그날 장중이었다는 사실이 어디에도 없다.

    값은 맞는데 '언제 것인지' 가 값과 함께 이동하지 않는 형태다.
    """
    from backend.services.markets import normalize
    is_kr = normalize(market) == "KR"
    try:
        from backend.services.market_calendar import is_kr_market_open, is_us_market_open
        open_now = is_kr_market_open() if is_kr else is_us_market_open()
    except Exception:
        logger.warning("장중 여부를 판정하지 못했다 (market=%s)", market, exc_info=True)
        return f"{_today()} (장중 여부 확인 불가 — 확정 종가가 아닐 수 있음)"

    if not open_now:
        return _today()
    if is_kr:
        now = datetime.now(timezone(timedelta(hours=9))).strftime("%H:%M KST")
    else:
        now = datetime.now(timezone.utc).strftime("%H:%M UTC")
    return f"{_today()} {now} — **장중 시세이며 확정 종가가 아닙니다**"


# ── 시스템 프롬프트 ──────────────────────────────────────────────────────────────

EQUITY_SYSTEM_PROMPT = """You are the lead analyst at LENS CAPITAL RESEARCH.

**Write the entire report in Korean.** Only these instructions are in English.

Rules — follow strictly:
1. Write every specified section in order, none omitted.
2. Start each section with `## <section title>`. Never merge or skip sections.
3. Tables must be markdown (`| h | h |\n| --- | --- |\n| v | v |`).
4. Tag every figure with [A] (disclosed) or [E] (estimated).
5. Quote the provided market-data figures verbatim; tag only your own estimates with [E].
6. Finish through the last section. If tokens run short, shorten the content but keep every section.
"""

INDUSTRY_SYSTEM_PROMPT = """You are the lead industry analyst at LENS CAPITAL RESEARCH.

**Write the entire report in Korean.** Only these instructions are in English.

Rules — follow strictly:
1. Write every specified section in order, none omitted.
2. Start each section with `## <section title>`. Never merge or skip sections.
3. Tables must be markdown (`| h | h |\n| --- | --- |\n| v | v |`).
4. Tag every figure with [A] (disclosed) or [E] (estimated).
5. Quote the provided market-data figures verbatim; tag only your own estimates with [E].
6. Finish through the last section. If tokens run short, shorten the content but keep every section.
"""

# ── 산업 목록 ────────────────────────────────────────────────────────────────────

INDUSTRIES: dict[str, dict] = {
    "ai_infra":            {"name_kr": "AI 데이터센터 연결 인프라", "name_en": "AI Connectivity Infrastructure", "tagline": "GPU 클러스터가 커질수록, 병목은 '연결'에서 터진다", "benchmark": "SOX / NASDAQ100", "coverage": "ALAB, CRDO, NVDA, AVGO, MRVL", "icon": "🔗"},
    "space":               {"name_kr": "상업 우주 인프라", "name_en": "Commercial Space Infrastructure", "tagline": "지구 저궤도가 새로운 통신 고속도로가 된다", "benchmark": "UFO ETF", "coverage": "ASTS, RKLB, LUNR, IRDM, PL", "icon": "🚀"},
    "semiconductor_memory":{"name_kr": "메모리 반도체 & HBM", "name_en": "Memory Semiconductor & HBM", "tagline": "AI HBM 수요가 DRAM 업사이클의 새 법칙을 쓴다", "benchmark": "SOX ETF", "coverage": "MU, SMCI, LRCX, KLAC, AMAT", "icon": "💾"},
    "semiconductor_logic": {"name_kr": "파운드리 & 로직 반도체", "name_en": "Foundry & Logic Semiconductor", "tagline": "첨단 공정 독점이 미래 AI 인프라의 열쇠다", "benchmark": "SOX ETF", "coverage": "TSM, INTC, ASML, AMAT, KLAC", "icon": "⚙️"},
    "defense":             {"name_kr": "방산 & 항공우주", "name_en": "Defense & Aerospace", "tagline": "지정학 리스크가 방산 Capex 확장의 구조적 동력이 된다", "benchmark": "ITA ETF", "coverage": "LMT, NOC, RTX, HII, KTOS", "icon": "🛡️"},
    "ev_battery":          {"name_kr": "전기차 & 배터리", "name_en": "EV & Battery", "tagline": "배터리 밀도 경쟁이 EV 보급 속도를 결정한다", "benchmark": "LIT ETF", "coverage": "TSLA, RIVN, NIO, QS, CHPT", "icon": "⚡"},
    "clean_energy":        {"name_kr": "클린 에너지 & 태양광", "name_en": "Clean Energy & Solar", "tagline": "AI 전력 수요가 재생에너지 Capex의 새 엔진이 된다", "benchmark": "ICLN ETF", "coverage": "FSLR, ENPH, NEE, SEDG, ARRY", "icon": "☀️"},
    "cloud_saas":          {"name_kr": "클라우드 & SaaS", "name_en": "Cloud & Enterprise SaaS", "tagline": "AI 인프라 위에서 소프트웨어 마진이 다시 확장된다", "benchmark": "BVP Nasdaq Emerging Cloud", "coverage": "MSFT, AMZN, GOOGL, NOW, SNOW", "icon": "☁️"},
    "cybersecurity":       {"name_kr": "사이버보안", "name_en": "Cybersecurity", "tagline": "AI 시대의 공격 고도화가 보안 예산 확대를 강제한다", "benchmark": "HACK ETF", "coverage": "CRWD, ZS, PANW, FTNT, S", "icon": "🔐"},
    "biotech":             {"name_kr": "바이오텍 & 유전자 치료", "name_en": "Biotech & Gene Therapy", "tagline": "GLP-1·유전자 편집이 의료 패러다임의 전환점을 열다", "benchmark": "XBI ETF", "coverage": "MRNA, REGN, VRTX, BEAM, CRSP", "icon": "🧬"},
    "nuclear":             {"name_kr": "원자력 에너지 & SMR", "name_en": "Nuclear Energy & SMR", "tagline": "SMR과 AI 전력 수요가 원전 르네상스의 방아쇠를 당긴다", "benchmark": "URA ETF", "coverage": "CCJ, NNE, LEU, OKLO, SMR", "icon": "⚛️"},
    "robotics":            {"name_kr": "로보틱스 & 산업 자동화", "name_en": "Robotics & Industrial Automation", "tagline": "휴머노이드 로봇이 제조업 노동 방정식을 바꾼다", "benchmark": "ROBO ETF", "coverage": "ABB, FANUC, IRBT, BRZE, NVDA", "icon": "🤖"},
    "fintech":             {"name_kr": "핀테크 & 디지털 결제", "name_en": "Fintech & Digital Payments", "tagline": "글로벌 결제 인프라의 디지털 전환이 새 수익 엔진이 된다", "benchmark": "FINX ETF", "coverage": "V, MA, SQ, PYPL, SOFI", "icon": "💳"},
    "datacenter_reit":     {"name_kr": "데이터센터 REIT", "name_en": "Data Center REIT", "tagline": "AI 데이터센터 임대 수요가 REIT 배당 성장을 뒷받침한다", "benchmark": "XLRE / VNQ ETF", "coverage": "EQIX, DLR, AMT, CCI, CONE", "icon": "🏢"},
    "healthcare_tech":     {"name_kr": "헬스케어 테크 & AI 진단", "name_en": "Healthcare Technology & AI Diagnostics", "tagline": "AI 진단과 디지털 치료가 의료 효율성 혁명을 주도한다", "benchmark": "IHF ETF", "coverage": "UNH, HCA, ISRG, VEEV, DOCS", "icon": "🏥"},
}

# ── 한국 산업 목록 ───────────────────────────────────────────────────────────────
#
# 미국 산업군을 그대로 쓰면 한국 시장 리포트인데 대표 종목이 NVDA·TSLA 가 된다.
# 산업 구성도 시장마다 다르다 — 조선·엔터처럼 한국 증시의 큰 축이 미국 목록에는
# 아예 없고, 반대로 데이터센터 REIT 은 한국에 사실상 없다.
#
# coverage 의 티커는 실제 상장 목록에서 존재를 확인한 것만 넣었다.
KR_INDUSTRIES: dict[str, dict] = {
    "kr_semiconductor":  {"name_kr": "반도체 & HBM", "name_en": "Semiconductor & HBM", "tagline": "HBM 공급이 AI 서버 증설 속도를 좌우한다", "benchmark": "KOSPI 반도체", "coverage": "005930.KS, 000660.KS, 042700.KS, 039030.KQ, 036930.KQ", "icon": "💾"},
    "kr_battery":        {"name_kr": "2차전지 & 소재", "name_en": "Secondary Battery & Materials", "tagline": "북미 증설과 캐즘 사이에서 갈리는 수익성", "benchmark": "KRX 2차전지", "coverage": "373220.KS, 006400.KS, 247540.KQ, 066970.KS, 005490.KS", "icon": "🔋"},
    "kr_defense":        {"name_kr": "방산 & 항공우주", "name_en": "Defense & Aerospace", "tagline": "수출 수주가 실적의 기울기를 바꾼다", "benchmark": "KRX 방산", "coverage": "012450.KS, 064350.KS, 047810.KS, 272210.KS", "icon": "🛡️"},
    "kr_shipbuilding":   {"name_kr": "조선 & 기계", "name_en": "Shipbuilding & Machinery", "tagline": "고선가 수주잔고가 몇 년치 실적을 미리 정한다", "benchmark": "KRX 조선", "coverage": "009540.KS, 042660.KS, 010140.KS, 267260.KS, 034020.KS", "icon": "🚢"},
    "kr_auto":           {"name_kr": "자동차 & 부품", "name_en": "Auto & Components", "tagline": "환율과 믹스가 마진을 가른다", "benchmark": "KRX 자동차", "coverage": "000270.KS, 012330.KS, 018880.KS, 204320.KS", "icon": "🚗"},
    "kr_bio":            {"name_kr": "바이오 & 제약", "name_en": "Biotech & Pharma", "tagline": "위탁생산 증설과 신약 파이프라인의 두 축", "benchmark": "KRX 헬스케어", "coverage": "207940.KS, 068270.KS, 000100.KS, 128940.KS", "icon": "🧬"},
    "kr_internet":       {"name_kr": "인터넷 & 게임", "name_en": "Internet & Gaming", "tagline": "광고 회복과 신작 성과가 실적을 좌우한다", "benchmark": "KRX 미디어", "coverage": "035420.KS, 035720.KS, 259960.KS, 251270.KS", "icon": "🌐"},
    "kr_finance":        {"name_kr": "은행 & 금융지주", "name_en": "Banks & Financial Holdings", "tagline": "금리 방향과 주주환원 정책이 밸류를 정한다", "benchmark": "KRX 은행", "coverage": "105560.KS, 055550.KS, 086790.KS, 138040.KS", "icon": "🏦"},
    "kr_chemical":       {"name_kr": "화학 & 소재", "name_en": "Chemicals & Materials", "tagline": "중국 증설과 스프레드 회복 시점이 관건", "benchmark": "KRX 화학", "coverage": "051910.KS, 011170.KS, 014680.KS, 010060.KS", "icon": "⚗️"},
    "kr_steel":          {"name_kr": "철강 & 비철금속", "name_en": "Steel & Non-ferrous Metals", "tagline": "중국 감산과 전방 수요가 가격을 결정한다", "benchmark": "KRX 철강", "coverage": "005490.KS, 004020.KS, 010130.KS, 103140.KS", "icon": "🏗️"},
    "kr_power":          {"name_kr": "전력기기 & 원자력", "name_en": "Power Equipment & Nuclear", "tagline": "글로벌 전력망 교체 수요가 구조적 성장을 만든다", "benchmark": "KRX 유틸리티", "coverage": "267260.KS, 034020.KS, 052690.KS, 032820.KQ", "icon": "⚡"},
    "kr_consumer":       {"name_kr": "유통 & 소비재", "name_en": "Retail & Consumer", "tagline": "내수 소비와 해외 진출 성과가 갈린다", "benchmark": "KRX 필수소비재", "coverage": "097950.KS, 271560.KS, 090430.KS, 051900.KS, 282330.KS", "icon": "🛒"},
    "kr_entertainment":  {"name_kr": "엔터테인먼트 & K-콘텐츠", "name_en": "Entertainment & K-Content", "tagline": "아티스트 활동 주기가 실적 변동을 만든다", "benchmark": "KRX 미디어", "coverage": "352820.KS, 035900.KQ, 041510.KQ, 037270.KS", "icon": "🎤"},
    "kr_construction":   {"name_kr": "건설 & 부동산", "name_en": "Construction & Real Estate", "tagline": "분양 경기와 해외 수주가 실적을 나눈다", "benchmark": "KRX 건설", "coverage": "000720.KS, 006360.KS, 047040.KS, 375500.KS", "icon": "🏢"},
    "kr_telecom":        {"name_kr": "통신 & 인프라", "name_en": "Telecom & Infrastructure", "tagline": "배당 매력과 신사업 전환의 균형", "benchmark": "KRX 통신", "coverage": "017670.KS, 032640.KS", "icon": "📡"},
}


def industries_for(market: str = "US") -> dict[str, dict]:
    """시장에 맞는 산업 목록.

    산업 구성은 시장마다 다르다. 조선·엔터는 한국 증시의 큰 축이지만 미국
    목록에는 없고, 데이터센터 REIT 은 한국에 사실상 없다. 목록을 공유하면
    한국 리포트인데 대표 종목이 미국 기업이 된다.
    """
    from backend.services.markets import normalize
    return KR_INDUSTRIES if normalize(market) == "KR" else INDUSTRIES


def industry_meta(industry_id: str) -> Optional[dict]:
    """산업 id 로 정의를 찾는다 (시장 구분 없이)."""
    return INDUSTRIES.get(industry_id) or KR_INDUSTRIES.get(industry_id)


# ── ETF 벤치마크 매핑 ─────────────────────────────────────────────────────────────

_BENCHMARK_ETF_MAP: dict[str, str] = {
    "SOX": "SOXX",
    "NASDAQ100": "QQQ",
    "UFO": "UFO",
    "ITA": "ITA",
    "LIT": "LIT",
    "ICLN": "ICLN",
    "XBI": "XBI",
    "URA": "URA",
    "HACK": "HACK",
    "ROBO": "ROBO",
    "FINX": "FINX",
    "XLRE": "XLRE",
    "VNQ": "VNQ",
    "IHF": "IHF",
    "BVP": "WCLD",
}


# ── Claude 호출 ───────────────────────────────────────────────────────────────────

def _call_claude(
    model: str, prompt: str, system: str, max_tokens: int,
    should_cancel: Optional[Callable[[], bool]] = None,
) -> str:
    """Claude 호출. 토큰 한도로 잘린 경우 후속 호출로 마무리 문장 복구.

    스트리밍으로 받는다. 응답을 한 번에 기다리면 사용자가 중단을 눌러도
    그 호출이 끝날 때까지(수십 초) 아무것도 멈출 수 없기 때문이다.
    조각을 받을 때마다 취소를 확인하고, 취소면 JobCancelled 를 올려
    with 블록을 빠져나가며 연결을 끊는다.
    """
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    def _check() -> None:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()

    def _stream(**kw) -> tuple[str, Optional[str]]:
        parts: list[str] = []
        _check()
        with client.messages.stream(**kw) as st:
            for piece in st.text_stream:
                _check()
                parts.append(piece)
            stop_reason = st.get_final_message().stop_reason
        return "".join(parts), stop_reason

    text, stop_reason = _stream(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": prompt}],
    )

    if stop_reason == "max_tokens" and text.strip():
        # 끊긴 마지막 문장만 이어붙이는 호출이다.
        # 예전에는 원본 프롬프트(수천 토큰) + 잘린 응답(4096 토큰)을 통째로 재전송해,
        # 출력 200 토큰을 얻는 데 입력 9,000 토큰을 썼다 (전체 입력의 63%).
        # 문장을 잇는 데 필요한 것은 **끝부분 몇 줄뿐**이므로 꼬리만 보낸다.
        try:
            tail_ctx = text[-600:]
            tail, _ = _stream(
                model=model,
                max_tokens=200,
                messages=[
                    {"role": "user", "content": (
                        "Below is the tail of a Korean report that was cut off mid-sentence "
                        "by a token limit. Write ONLY the few words or one sentence needed to "
                        "finish that last incomplete sentence naturally, in Korean. "
                        "Do not repeat the text, do not add new sections or headings.\n\n"
                        f"---\n{tail_ctx}"
                    )},
                ],
            )
            if tail.strip():
                text += tail
        except JobCancelled:
            raise
        except Exception:
            # 꼬리를 못 이으면 리포트가 문장 중간에서 끝난다. 본문은 그대로
            # 돌려주되 왜 끊겼는지 남긴다 (ISSUES C).
            logger.warning("리포트 꼬리 이어붙이기 실패 (model=%s) — 끊긴 문장으로 남는다",
                           model, exc_info=True)

    return text


def _call_haiku(prompt: str, system: str = "", max_tokens: int = 2000,
                should_cancel: Optional[Callable[[], bool]] = None) -> str:
    return _call_claude("claude-haiku-4-5-20251001", prompt, system, max_tokens, should_cancel)


def _call_sonnet(prompt: str, system: str = "", max_tokens: int = 4096,
                 should_cancel: Optional[Callable[[], bool]] = None) -> str:
    return _call_claude("claude-sonnet-4-6", prompt, system, max_tokens, should_cancel)




# ── 시장 데이터 수집 (FMP · yfinance) ──────────────────────────────────────────────────────────

# 뉴스 수집이 실패했을 때 프롬프트에 넣는 문구.
#
# 예전에는 "(뉴스 데이터 없음 — 학습 지식 활용)" 이었다. 없다는 사실을 적는
# 데까지는 맞았는데 마지막에 반대로 갔다 — 학습 지식으로 채우라는 지시다.
# 뉴스는 본질적으로 시점 정보라 기억으로 대체하면 그건 뉴스가 아니고, 리포트는
# 그 구분을 독자에게 알려주지 않는다. 오늘 날짜가 박힌 리서치 리포트에 낡은
# 사실이 최신 동향으로 실린다.
NO_NEWS_NOTICE = (
    "(뉴스를 수집하지 못했습니다. 뉴스·최근 동향에 근거한 서술을 하지 말고, "
    "기억으로 채우지 마세요. 해당 섹션에는 뉴스를 확보하지 못했다고 밝히세요.)"
)


def _fmt_amount(value, currency: str) -> str:
    """금액을 그 통화의 단위 체계로 적는다.

    LLM 에게 넘기는 텍스트라 **단위를 틀리면 그대로 리포트에 실린다.** 실제로
    한국 종목의 연간 실적을 '$333605.94B' 로 적어 보내고 있었다 — 삼성전자
    매출 333조원(KRW)을 10억으로 나눈 뒤 달러를 붙인 값이다. 받아 본 모델은
    이걸 달러로 해석해 기업 규모를 1,300배 부풀려 서술한다.

    원화는 조·억·만으로 끊는다. 'B'(십억)는 원화에 쓰지 않는 단위라, 숫자가
    맞더라도 모델이 달러로 오해하기 쉽다.

    구간과 자릿수는 프론트의 `frontend/src/lib/market.ts::formatCompact` 와
    **같아야 한다.** 같은 금액이 화면과 리포트에서 다르게 적히면 어느 쪽이
    맞는지 사용자가 알 수 없다. CLAUDE.md §1.4 의 표가 그 함수에서 나왔다.

    여기가 갈라져 있었다. 억을 소수점 없이 적어서 1.49억이 `₩1억` 으로
    나갔다 — **33% 어긋난 금액이 리포트에 실린다.** 0 을 적는 것과 달리
    그럴듯해서 아무도 의심하지 않는다 (§1.3b).
    """
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    sign = "-" if v < 0 else ""
    a = abs(v)

    def _round_half_up(x: float) -> int:
        # JS 의 Math.round 는 .5 를 올린다. 파이썬 round()·format 은 짝수로
        # 내린다(bankers rounding). 프론트와 같은 값을 적으려면 여기서 맞춘다.
        return int(math.floor(x + 0.5))

    def _quantize(x: float, digits: int) -> Decimal:
        """소수 `digits` 자리로 반올림한다. 동점은 올린다.

        `Decimal(x)` 는 그 float 의 **정확한** 2진 값을 준다. JS 의 `toFixed`
        와 `toLocaleString` 이 둘 다 그 정확한 값을 기준으로 판정하므로
        여기서도 그래야 한다.

        `math.floor(x * 10**digits + 0.5)` 로 하면 안 된다 — 곱셈이 오차를
        만들어 없던 동점을 만든다. 1,045,000 은 `/1e6` 하면 정확히 1.045 가
        아니라 그보다 조금 작은 값이라 JS 는 `$1.04M` 을 준다. 그런데
        `1.045 * 100` 이 부동소수에서 104.5 로 떨어지면서 올려 `$1.05M` 이
        됐다. 실제로 그렇게 246건이 어긋났다.
        """
        return Decimal(x).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)

    def _to_fixed(x: float, digits: int) -> str:
        """JS `Number.prototype.toFixed` 와 같은 문자열.

        파이썬 `f"{x:,.2f}"` 로 대신하면 두 가지가 어긋난다.

        1. **자리구분이 붙는다.** `toFixed` 는 안 붙인다 —
           `(999999/1e3).toFixed(1)` 은 `"1000.0"` 이지 `"1,000.0"` 이 아니다.
        2. **반올림 방향이 다르다.** `(1.125).toFixed(2)` 는 `"1.13"`(올림),
           파이썬 `format` 은 `"1.12"`(짝수로 내림)다.
        """
        return f"{_quantize(x, digits):f}"

    def _max_frac(x: float, digits: int) -> str:
        """JS `toLocaleString(_, {maximumFractionDigits: digits})` 와 같은 문자열.

        `toFixed` 와 달리 **필요할 때만** 소수를 붙이고, 자리구분은 붙인다 —
        850 은 `850`, 1.234 는 `1.2`, 9999.5 는 `9,999.5`.
        """
        s = f"{_quantize(x, digits):,f}"
        return s.rstrip("0").rstrip(".") if "." in s else s

    # 어느 구간이 자리구분을 쓰는지가 프론트에서 갈린다 — 조·억·T·B·M·K 는
    # `toFixed` 라 안 쓰고, 만·원 단위는 `toLocaleString` 이라 쓴다.
    if currency == "KRW":
        if a >= 1e12:
            return f"{sign}₩{_to_fixed(a / 1e12, 2)}조"
        if a >= 1e8:
            return f"{sign}₩{_to_fixed(a / 1e8, 2)}억"
        if a >= 1e4:
            # 만 구간만 자릿수 규칙이 다르다. 정수로 반올림하면 12,340 이
            # ₩1만(19% 오차), 14,999 가 ₩1만(33% 오차)이 된다. 소수 1자리를
            # 필요할 때만 붙여서 ₩850만 은 그대로 두고 ₩1.2만 을 얻는다.
            return f"{sign}₩{_max_frac(a / 1e4, 1)}만"
        return f"{sign}₩{_round_half_up(a):,}"

    # USD 가 아닌 통화에 `$` 를 붙이지 않는다. 모르는 통화는 ISO 코드로 적는다.
    #
    # 이 함수는 `info["currency"]` / `info["financialCurrency"]` 를 그대로 받는데
    # 그 값은 USD·KRW 만이 아니다 — TSMC 는 거래는 USD, 재무제표는 TWD 다.
    # 예전에는 KRW 가 아니면 전부 달러로 적어서 TSMC 연매출 4.44조 TWD(약
    # $137B)가 `$4.44T` 로 프롬프트에 실렸다. §1.4 의 '$333605.94B' 와 같은
    # 형태다 — 숫자는 맞고 통화만 틀렸는데 규모가 32배로 읽힌다.
    unit = "$" if currency in ("USD", "") or not currency else f"{currency} "
    if a >= 1e12:
        return f"{sign}{unit}{_to_fixed(a / 1e12, 2)}T"
    if a >= 1e9:
        return f"{sign}{unit}{_to_fixed(a / 1e9, 2)}B"
    if a >= 1e6:
        return f"{sign}{unit}{_to_fixed(a / 1e6, 2)}M"
    if a >= 1e3:
        return f"{sign}{unit}{_to_fixed(a / 1e3, 1)}K"
    return f"{sign}{unit}{_to_fixed(a, 2)}"


def _fmt_price(value, currency: str) -> str:
    """주가·EPS 처럼 단위를 줄이지 않고 그대로 적는 금액."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    # 원화는 호가 단위가 1원이라 소수점이 없다. ₩71,900.00 은 없는 정밀도다.
    if currency == "KRW":
        return f"₩{v:,.0f}"
    # `_fmt_amount` 와 같은 이유로, USD 가 아닌 통화에 `$` 를 붙이지 않는다.
    if currency and currency != "USD":
        return f"{currency} {v:,.2f}"
    return f"${v:,.2f}"


# ── FMP 재무 (미국 종목) ─────────────────────────────────────────────────────────
#
# 미국 종목(`price_source.route()` 가 'fmp' 를 주는 티커)의 재무·컨센서스는 FMP 에서
# 받는다. 이 함수가 FMP 응답을 **yfinance `info` 와 같은 이름·같은 단위**로 옮기는
# 유일한 자리다 — 리포트(`gather_equity_yfinance`·`gather_industry_yfinance`)와
# 최적화(`portfolio_optimizer._gather_fundamentals`)가 같이 쓴다. 단위 변환이
# 두 곳에 있으면 한 곳만 고쳐진다 (§2.4 의 `$333605.94B` 가 그렇게 살아남았다).
#
# 단위 (2026-11-22 실측, 같은 날 같은 종목을 yfinance 와 대조):
#
#   필드                     FMP               yfinance        변환
#   dividendYieldTTM         0.02165 (KO)      2.19 (KO)       ×100 — yfinance 는 퍼센트
#                            0.00312 (AAPL)    0.34 (AAPL)
#   debtToEquityRatioTTM     1.1136 (KO)       107.449 (KO)    ×100 — yfinance 는 퍼센트
#   grossProfitMarginTTM     0.6232 (KO)       0.6232 (KO)     그대로 (둘 다 분수)
#   netProfitMarginTTM       0.2865 (KO)       0.2865 (KO)     그대로
#   returnOnEquityTTM        0.4200 (KO)       0.4059 (KO)     그대로 (분수)
#   priceToEarningsRatioTTM  28.53 (KO)        28.61 (KO)      그대로 (배수)
#   estimates epsAvg FY2027  3.529 (KO)        forwardEps 3.534 → forwardPE = 가격 ÷ 그 값
#   분기 매출 YoY            13.380B÷12.455B   revenueGrowth 0.074 → 분기 재무제표로 계산
#
# **통화가 둘이다.** TSM(ADR)은 profile.currency 가 USD, 재무제표 reportedCurrency 가
# TWD 이고, 주당 값(netIncomePerShareTTM 491.33 · epsAvg 733)은 **보통주 1주 · TWD** 다.
# 배수(P/E 20.35 ≈ yfinance 20.66)·비율(배당 1.2%)은 FMP 가 맞춰 준다. 그래서
#   - 주가·시가총액·목표주가·52주   → profile.currency
#   - 매출·이익·EPS                 → reportedCurrency (yfinance `financialCurrency` 자리)
#   - Forward P/E                   → 두 통화가 같을 때만 계산한다. 다르면 환율과
#                                      ADR 비율을 모르는 채로 나누게 되므로 비운다.
#
# 엔드포인트 하나가 실패해도 나머지는 쓴다. 실패한 엔드포인트는 `_missing` 에 남고
# 그 필드는 None 이다 (0 으로 채우지 않는다 — §2.3). profile 이 실패하면 예외를
# 올린다 — 이름·가격·통화가 없으면 나머지를 해석할 기준이 없다.

_FMP_FORWARD_MIN_DAYS = 182


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _times100(v) -> Optional[float]:
    f = _num(v)
    return f * 100 if f is not None else None


def _parse_range(rng) -> tuple[Optional[float], Optional[float]]:
    """profile.range "67.27-100.56" → (저, 고)."""
    m = re.match(r"^\s*([0-9]*\.?[0-9]+)\s*-\s*([0-9]*\.?[0-9]+)\s*$", str(rng or ""))
    if not m:
        return None, None
    return _num(m.group(1)), _num(m.group(2))


def _yoy_from_quarters(quarters: list[dict], field: str) -> tuple[Optional[float], Optional[str]]:
    """가장 최근 분기와 **1년 전 같은 분기**의 증가율(분수)과 그 분기 라벨.

    yfinance `revenueGrowth`/`earningsGrowth` 와 같은 정의다 (KO 2026 Q3 13.380B ÷
    2025 Q3 12.455B − 1 = 0.0743, yfinance 0.074). 같은 분기를 못 찾거나 1년 전 값이
    0 이하이면 None — 적자에서 흑자로 간 증가율은 숫자로 말이 안 된다.
    """
    if not quarters:
        return None, None
    q0 = quarters[0]
    try:
        fy0 = int(q0.get("fiscalYear"))
    except (TypeError, ValueError):
        return None, None
    period = q0.get("period")
    prev = next((q for q in quarters[1:]
                 if q.get("period") == period and str(q.get("fiscalYear")) == str(fy0 - 1)), None)
    label = f"FY{fy0} {period}" if period else None
    if prev is None:
        return None, label
    cur_v, prev_v = _num(q0.get(field)), _num(prev.get(field))
    if cur_v is None or prev_v is None or prev_v <= 0:
        return None, label
    return cur_v / prev_v - 1, label


def _ttm_sum(quarters: list[dict], field: str) -> Optional[float]:
    """최근 4개 분기 합. 4개가 연속(첫 분기와 넷째 분기 사이 300일 이내)이 아니면 None."""
    if len(quarters) < 4:
        return None
    four = quarters[:4]
    try:
        d0 = datetime.strptime(str(four[0].get("date"))[:10], "%Y-%m-%d")
        d3 = datetime.strptime(str(four[3].get("date"))[:10], "%Y-%m-%d")
    except ValueError:
        return None
    if (d0 - d3).days > 300:
        return None
    vals = [_num(q.get(field)) for q in four]
    return sum(vals) if all(v is not None for v in vals) else None


def _forward_estimate(estimates: list[dict], today: Optional[datetime] = None) -> Optional[dict]:
    """Forward EPS 로 쓸 연간 추정치 — 회계연도 말이 오늘부터 6개월 넘게 남은 첫 해.

    yfinance `forwardEps` 와 맞춘 기준이다. 2026-11-22 에 KO(12월 결산)는 FY2027
    (epsAvg 3.529, yfinance 3.534), AAPL(9월 결산)은 FY2027(2027-09) 이다. '오늘 이후
    첫 해' 로 고르면 KO 는 한 달 남은 FY2026 이 되어 사실상 trailing 이다.
    """
    now = today or datetime.now()
    rows = []
    for e in estimates or []:
        try:
            d = datetime.strptime(str(e.get("date"))[:10], "%Y-%m-%d")
        except ValueError:
            continue
        if _num(e.get("epsAvg")) is not None:
            rows.append((d, e))
    rows.sort(key=lambda x: x[0])
    for d, e in rows:
        if (d - now).days > _FMP_FORWARD_MIN_DAYS:
            return {"eps": _num(e["epsAvg"]), "fiscal_year": d.year,
                    "analysts": e.get("numAnalystsEps")}
    return None


_FMP_GRADE_KEYS = (("strongBuy", "Strong Buy"), ("buy", "Buy"), ("hold", "Hold"),
                   ("sell", "Sell"), ("strongSell", "Strong Sell"))


def fmp_fundamentals(ticker: str, *, annual: bool = False, analysts: bool = True,
                     metrics: bool = True) -> dict:
    """FMP → yfinance `info` 와 같은 키·같은 단위의 사전 (위 주석의 표).

    호출 수: profile · ratios-ttm · income-statement(분기) 3회가 기본이고
    `metrics`(key-metrics-ttm) 1회, `analysts`(목표가·투자의견·추정치) 3회,
    `annual`(연간 재무제표) 1회가 더해진다.

    yfinance 에 없는 키:
      _source              "FMP"
      _missing             실패한 엔드포인트 이름 목록 (전부 성공이면 [])
      growthQuarter        매출·이익 성장률이 비교한 분기 ("FY2026 Q3")
      forwardEpsFiscalYear Forward EPS 의 회계연도
      gradeCounts          {"Strong Buy": n, ...}. numberOfAnalystOpinions 는 그 합이다 —
                           FMP 투자의견 **건수**이지 애널리스트 수가 아니다
                           (AAPL 112건, yfinance 애널리스트 수는 40명 안팎).
      annual_data          annual=True 일 때 {연도: {total_revenue, …}}
    """
    from backend.services import fmp
    from backend.services.price_source import route

    r = route(ticker)
    if r[0] != "fmp":
        raise ValueError(f"{ticker} 는 FMP 경로가 아니다 ({r[0]})")
    sym = r[1]

    missing: list[str] = []

    def _try(name: str, fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except fmp.FMPError as e:
            missing.append(name)
            logger.warning("FMP %s 조회 실패 (%s) — 그 항목 없이 진행: %s", name, ticker, e)
            return None

    prof = fmp.profile(sym)          # 실패는 호출자에게 — 해석할 기준이 없다
    if not prof:
        raise fmp.FMPError(f"FMP profile({sym}) 이 비어 있다")
    ratios   = _try("ratios-ttm", fmp.ratios_ttm, sym) or {}
    quarters = _try("income-statement(quarter)", fmp.income_statement, sym, "quarter", 5) or []
    km       = (_try("key-metrics-ttm", fmp.key_metrics_ttm, sym) or {}) if metrics else {}
    ptc: dict = {}
    grades: dict = {}
    estimates: list[dict] = []
    if analysts:
        ptc       = _try("price-target-consensus", fmp.price_target_consensus, sym) or {}
        grades    = _try("grades-consensus", fmp.grades_consensus, sym) or {}
        estimates = _try("analyst-estimates", fmp.analyst_estimates, sym, "annual", 10) or []
    annual_rows = (_try("income-statement(annual)", fmp.income_statement, sym, "annual", 3) or []) \
        if annual else []

    cur = prof.get("currency") or None
    fin_cur = next((q.get("reportedCurrency") for q in list(quarters) + list(annual_rows)
                    if q.get("reportedCurrency")), None) or cur
    price = _num(prof.get("price"))
    mcap = _num(prof.get("marketCap"))
    lo52, hi52 = _parse_range(prof.get("range"))

    rev_g, g_label = _yoy_from_quarters(quarters, "revenue")
    earn_g, _ = _yoy_from_quarters(quarters, "netIncome")

    fwd = _forward_estimate(estimates) if analysts else None
    forward_eps = fwd["eps"] if fwd else None
    forward_pe = None
    if forward_eps and price and forward_eps > 0:
        if cur and fin_cur and cur != fin_cur:
            logger.info("Forward P/E 생략 (%s) — 주가 통화 %s 와 추정 EPS 통화 %s 가 다르다",
                        ticker, cur, fin_cur)
        else:
            forward_pe = price / forward_eps

    # P/FCF 는 통화가 맞춰진 배수라, profile 시가총액(거래 통화)을 나누면 FCF 가
    # 거래 통화로 나온다. key-metrics 의 FCF 수익률 × 시가총액과 같은 값이다
    # (KO 417.24B ÷ 29.21 = 14.28B = 0.03423 × 417.24B).
    p_fcf = _num(ratios.get("priceToFreeCashFlowRatioTTM"))
    fcf = mcap / p_fcf if (mcap and p_fcf) else None

    grade_counts: Optional[dict] = None
    n_ops = None
    rec_key = None
    rec_mean = None
    if grades:
        counts = {label: int(_num(grades.get(k)) or 0) for k, label in _FMP_GRADE_KEYS}
        n_ops = sum(counts.values()) or None
        if n_ops:
            grade_counts = counts
            # yfinance recommendationMean 과 같은 척도(1=Strong Buy … 5=Strong Sell)
            rec_mean = sum((i + 1) * counts[label]
                           for i, (_, label) in enumerate(_FMP_GRADE_KEYS)) / n_ops
        if grades.get("consensus"):
            # yfinance recommendationKey 와 같은 모양 — "Strong Buy" → "strong_buy"
            rec_key = str(grades["consensus"]).strip().lower().replace(" ", "_")

    emp = _num(prof.get("fullTimeEmployees"))
    # FMP 는 ETF 에도 섹터·산업을 붙인다 (SPY → "Financial Services",
    # 2026-11-22 실측). 운용사의 업종이라 프롬프트에 실으면 S&P500 ETF 가 금융주로
    # 읽힌다. yfinance 는 ETF 에 섹터를 주지 않았다 — 같게 비운다.
    is_fund = bool(prof.get("isEtf") or prof.get("isFund"))

    annual_data: dict = {}
    for row in annual_rows:
        year = str(row.get("fiscalYear") or str(row.get("date") or "")[:4])
        if not year:
            continue
        annual_data[year] = {
            "total_revenue":    _num(row.get("revenue")),
            "gross_profit":     _num(row.get("grossProfit")),
            "operating_income": _num(row.get("operatingIncome")),
            "net_income":       _num(row.get("netIncome")),
        }

    return {
        "_source":                      "FMP",
        "_missing":                     missing,
        "longName":                     prof.get("companyName"),
        "shortName":                    prof.get("companyName"),
        "currency":                     cur,
        "financialCurrency":            fin_cur,
        "currentPrice":                 price,
        "marketCap":                    mcap,
        "trailingPE":                   _num(ratios.get("priceToEarningsRatioTTM")),
        "forwardPE":                    forward_pe,
        "forwardEps":                   forward_eps,
        "forwardEpsFiscalYear":         fwd["fiscal_year"] if fwd else None,
        # 보통주 1주 · 재무제표 통화 (TSM 491.33 TWD — 분기 EPS 4개 합과 같다)
        "trailingEps":                  _num(ratios.get("netIncomePerShareTTM")),
        "totalRevenue":                 _ttm_sum(quarters, "revenue"),
        "revenueGrowth":                rev_g,
        "earningsGrowth":               earn_g,
        "growthQuarter":                g_label,
        "grossMargins":                 _num(ratios.get("grossProfitMarginTTM")),
        "operatingMargins":             _num(ratios.get("operatingProfitMarginTTM")),
        "profitMargins":                _num(ratios.get("netProfitMarginTTM")),
        "ebitdaMargins":                _num(ratios.get("ebitdaMarginTTM")),
        "returnOnEquity":               _num(km.get("returnOnEquityTTM")),
        "returnOnAssets":               _num(km.get("returnOnAssetsTTM")),
        "enterpriseToEbitda":           _num(km.get("evToEBITDATTM")),
        "beta":                         _num(prof.get("beta")),
        "fiftyTwoWeekHigh":             hi52,
        "fiftyTwoWeekLow":              lo52,
        "dividendYield":                _times100(ratios.get("dividendYieldTTM")),     # → 퍼센트
        "debtToEquity":                 _times100(ratios.get("debtToEquityRatioTTM")),  # → 퍼센트
        "currentRatio":                 _num(ratios.get("currentRatioTTM")),
        "quickRatio":                   _num(ratios.get("quickRatioTTM")),
        "priceToBook":                  _num(ratios.get("priceToBookRatioTTM")),
        "pegRatio":                     _num(ratios.get("priceToEarningsGrowthRatioTTM")),
        "priceToSalesTrailing12Months": _num(ratios.get("priceToSalesRatioTTM")),
        "revenuePerShare":              _num(ratios.get("revenuePerShareTTM")),
        "freeCashflow":                 fcf,
        "sector":                       None if is_fund else (prof.get("sector") or None),
        "industry":                     None if is_fund else (prof.get("industry") or None),
        "exchange":                     prof.get("exchange") or None,
        "country":                      prof.get("country") or None,
        "fullTimeEmployees":            int(emp) if emp else None,
        "targetMeanPrice":              _num(ptc.get("targetConsensus")),
        "targetMedianPrice":            _num(ptc.get("targetMedian")),
        "targetHighPrice":              _num(ptc.get("targetHigh")),
        "targetLowPrice":               _num(ptc.get("targetLow")),
        "numberOfAnalystOpinions":      n_ops,
        "gradeCounts":                  grade_counts,
        "recommendationKey":            rec_key,
        "recommendationMean":           rec_mean,
        "annual_data":                  annual_data,
    }


def gather_equity_yfinance(ticker: str, market: str = "US") -> tuple[str, str, dict]:
    """종목 데이터 수집 — 미국(FMP 경로)은 `fmp_fundamentals`, 그 밖은 yfinance.
    Returns (company_name, formatted_text, raw_dict).

    이름은 호출부(테스트 포함)가 쓰고 있어 그대로 둔다. 두 경로는 같은 키·같은
    단위의 사전을 만들고, 아래 포매팅은 그 사전만 본다.
    """
    from backend.services.markets import get_market as _get_market
    # 통화는 시장이 정한다. 한국 종목에 $ 를 붙이면 25만원짜리 주식이
    # 25만 달러로 읽히고, LLM 도 그 숫자를 달러로 해석해 리포트를 쓴다.
    spec = _get_market(market)
    cur = spec.currency

    # 미국 종목은 FMP, 나머지(한국·키 없음)는 예전처럼 yfinance. FMP 가 실패하면
    # yfinance 로 한 번 더 받는다 — 리포트는 유료 생성물이라 데이터 없는 리포트보다
    # 낫다. 어느 쪽으로 받았는지는 데이터 블록 머리에 적힌다.
    from backend.services.price_source import route as _route
    src = "FMP" if _route(ticker)[0] == "fmp" else "yfinance"

    try:
        t = None
        info: dict = {}
        if src == "FMP":
            from backend.services import fmp as _fmp
            try:
                # key-metrics(ROE·EV/EBITDA)는 이 블록에 안 쓴다 — 7회 호출
                info = fmp_fundamentals(ticker, annual=True, metrics=False)
            except _fmp.FMPError as e:
                logger.warning("FMP 종목 데이터 수집 실패 (%s) — yfinance 로 받는다: %s", ticker, e)
                src = "yfinance"
        if src == "yfinance":
            t = yf.Ticker(ticker)
            info = t.info

        # 시세와 재무제표의 통화는 다를 수 있다(해외 상장·ADR). yfinance 가
        # 알려 주면 그 값을 쓰고, 없을 때만 시장 기본 통화로 돌아간다.
        cur = info.get("currency") or cur
        fin_cur = info.get("financialCurrency") or cur

        company_name = info.get("longName") or info.get("shortName") or ticker
        # 한국 종목은 yfinance 가 영문명을 준다("Samsung Electronics Co., Ltd.").
        # 한국어 리포트에 영문 상호가 섞이면 읽기 불편하고, LLM 도 그 이름으로
        # 해외 기사를 찾아 국내 맥락을 놓친다.
        if ticker.upper().endswith((".KS", ".KQ")):
            try:
                from backend.services.korea_universe import lookup as _kr
                kr_row = _kr(ticker)
                if kr_row and kr_row.get("name"):
                    company_name = kr_row["name"]
            except Exception as e:
                logger.warning("한국 회사명 조회 실패 (%s) — 영문명 '%s' 으로 리포트를 쓴다: %s",
                               ticker, company_name, e)

        raw_dict: dict = {
            "company_name":             company_name,
            "ticker":                   ticker,
            "currentPrice":             info.get("currentPrice") or info.get("regularMarketPrice"),
            "marketCap":                info.get("marketCap"),
            "trailingPE":               info.get("trailingPE"),
            "forwardPE":                info.get("forwardPE"),
            "trailingEps":              info.get("trailingEps"),
            "totalRevenue":             info.get("totalRevenue"),
            "revenueGrowth":            info.get("revenueGrowth"),
            "grossMargins":             info.get("grossMargins"),
            "operatingMargins":         info.get("operatingMargins"),
            "profitMargins":            info.get("profitMargins"),
            "beta":                     info.get("beta"),
            "fiftyTwoWeekHigh":         info.get("fiftyTwoWeekHigh"),
            "fiftyTwoWeekLow":          info.get("fiftyTwoWeekLow"),
            "dividendYield":            info.get("dividendYield"),
            "sector":                   info.get("sector"),
            "industry":                 info.get("industry"),
            "exchange":                 info.get("exchange"),
            "fullTimeEmployees":        info.get("fullTimeEmployees"),
            "targetMeanPrice":          info.get("targetMeanPrice"),
            "targetHighPrice":          info.get("targetHighPrice"),
            "targetLowPrice":           info.get("targetLowPrice"),
            "numberOfAnalystOpinions":  info.get("numberOfAnalystOpinions"),
            "recommendationKey":        info.get("recommendationKey"),
            # 출처와 통화를 값과 함께 싣는다 — 응답(`market_data`)만 보고도 이
            # 숫자가 어디서 왔고 무슨 통화인지 알 수 있어야 한다.
            "source":                   src,
            "currency":                 cur,
            "financialCurrency":        fin_cur,
        }
        if src == "FMP":
            raw_dict.update({
                "forwardEpsFiscalYear": info.get("forwardEpsFiscalYear"),
                "growthQuarter":        info.get("growthQuarter"),
                "gradeCounts":          info.get("gradeCounts"),
                "missing":              info.get("_missing") or [],
            })

        # 3개년 연간 실적 — FMP 는 위에서 같이 받았다 (income-statement annual 3)
        annual_data: dict = dict(info.get("annual_data") or {}) if src == "FMP" else {}
        try:
            fin = t.financials if t is not None else None
            if fin is not None and not fin.empty:
                for col in list(fin.columns)[:3]:
                    year = str(col.year) if hasattr(col, "year") else str(col)[:4]
                    def _safe_get(row_name: str):
                        try:
                            return float(fin.loc[row_name, col]) if row_name in fin.index else None
                        except Exception:
                            return None
                    annual_data[year] = {
                        "total_revenue":   _safe_get("Total Revenue"),
                        "gross_profit":    _safe_get("Gross Profit"),
                        "operating_income":_safe_get("Operating Income"),
                        "net_income":      _safe_get("Net Income"),
                    }
        except Exception as e:
            # 재무제표가 빠지면 리포트가 얇아지는데 어디서 빠졌는지 알 길이
            # 없었다 (ISSUES C). 리포트는 계속 쓰되 남긴다.
            logger.warning("연간 재무제표 조회 실패 (%s) — 실적 표 없이 리포트를 쓴다: %s", ticker, e)

        # 텍스트 포매팅
        lines = [f"【{company_name} ({ticker}) {src} 실제 데이터】  기준: {_as_of(market)}"]

        price = raw_dict["currentPrice"]
        if price:
            lines.append(f"현재주가: {_fmt_price(price, cur)} [A]")

        mktcap = raw_dict["marketCap"]
        if mktcap:
            lines.append(f"시가총액: {_fmt_amount(mktcap, cur)} [A]")

        if raw_dict["trailingPE"]:
            lines.append(f"Trailing P/E: {float(raw_dict['trailingPE']):.1f}x [A]")
        if raw_dict["forwardPE"]:
            # FMP 는 연간 추정치에서 직접 계산한다 — 어느 회계연도의 EPS 인지 적는다.
            fy = raw_dict.get("forwardEpsFiscalYear")
            basis = f" (FY{fy} 컨센서스 EPS 기준)" if fy else ""
            lines.append(f"Forward P/E{basis}: {float(raw_dict['forwardPE']):.1f}x [E]")
        if raw_dict["trailingEps"]:
            if src == "FMP":
                # FMP 의 주당 값은 **재무제표 통화 · 보통주 1주** 기준이다 (TSM: TWD,
                # ADR 1주가 아니다). 거래 통화로 적으면 491 TWD 가 $491 로 읽힌다.
                eps_label = "EPS (TTM)" if fin_cur == cur else "EPS (TTM, 보통주 1주 · 재무제표 통화)"
                lines.append(f"{eps_label}: {_fmt_price(raw_dict['trailingEps'], fin_cur)} [A]")
            else:
                lines.append(f"EPS (TTM): {_fmt_price(raw_dict['trailingEps'], cur)} [A]")
        if raw_dict["totalRevenue"]:
            # 매출은 재무제표 수치라 `financialCurrency` 다. `cur`(거래 통화)로
            # 적으면 TSMC 처럼 둘이 다른 종목에서 통화가 바뀐다 — 바로 아래
            # 연간 실적 블록은 이미 `fin_cur` 를 쓰고 통화까지 적어 둔다.
            # 같은 종목의 매출이 두 줄에서 다른 통화로 나가고 있었다.
            lines.append(f"연매출 (TTM): {_fmt_amount(raw_dict['totalRevenue'], fin_cur)} [A]")
        # 기간을 항목마다 적는다. 아래 연간 실적에는 연도가 붙어 있는데 이쪽에는
        # 아무 표시가 없으면, 한 블록에 나란히 있는 이상 모델은 같은 기간으로
        # 읽는다. 다르다는 표시가 없는 쪽이 같다고 읽히는 것이다.
        if raw_dict["revenueGrowth"] is not None:
            # FMP 경로는 분기 재무제표에서 직접 계산한다 (최근 분기 ÷ 1년 전 같은
            # 분기). 어느 분기인지 같이 적는다.
            gq = raw_dict.get("growthQuarter")
            g_label = f"최근 분기 YoY, {gq}" if gq else "최근 분기 YoY"
            lines.append(f"매출성장률 ({g_label}): {float(raw_dict['revenueGrowth'])*100:.1f}% [A]")
        if raw_dict["grossMargins"] is not None:
            lines.append(f"매출총이익률 (TTM): {float(raw_dict['grossMargins'])*100:.1f}% [A]")
        if raw_dict["operatingMargins"] is not None:
            lines.append(f"영업이익률 (TTM): {float(raw_dict['operatingMargins'])*100:.1f}% [A]")
        if raw_dict["profitMargins"] is not None:
            lines.append(f"순이익률 (TTM): {float(raw_dict['profitMargins'])*100:.1f}% [A]")
        if raw_dict["beta"] is not None:
            lines.append(f"베타: {float(raw_dict['beta']):.2f}")
        if raw_dict["fiftyTwoWeekHigh"]:
            lines.append(f"52주 최고: {_fmt_price(raw_dict['fiftyTwoWeekHigh'], cur)}")
        if raw_dict["fiftyTwoWeekLow"]:
            lines.append(f"52주 최저: {_fmt_price(raw_dict['fiftyTwoWeekLow'], cur)}")
        if raw_dict["dividendYield"] is not None:
            # yfinance 의 `dividendYield` 는 **이미 퍼센트**다. 실측:
            #   AAPL 0.34 · MSFT 0.74 · KO 2.42 · 005930.KS 0.56
            # `*100` 을 하면 코카콜라 배당수익률이 242% 로 프롬프트에 실린다.
            # 어떤 종목이든 '이례적 고배당' 이 되고 리포트 논조가 뒤집힌다.
            #
            # 위의 마진·성장률 필드에는 이 수정을 적용하지 않는다. **같은 info
            # dict 안에서 필드마다 단위가 다르다** — grossMargins 0.48653,
            # profitMargins 0.27619, revenueGrowth 0.164 는 전부 분수라
            # `*100` 이 맞다. 크기로 추측하지 말고 필드마다 실측해야 한다.
            lines.append(f"배당수익률: {float(raw_dict['dividendYield']):.2f}%")
        if raw_dict["sector"]:
            lines.append(f"섹터: {raw_dict['sector']}")
        if raw_dict["industry"]:
            lines.append(f"산업: {raw_dict['industry']}")
        if raw_dict["exchange"]:
            lines.append(f"거래소: {raw_dict['exchange']}")
        if raw_dict["fullTimeEmployees"]:
            lines.append(f"직원수: {int(raw_dict['fullTimeEmployees']):,}명")
        if raw_dict["targetMeanPrice"]:
            lines.append(f"애널리스트 평균목표주가: {_fmt_price(raw_dict['targetMeanPrice'], cur)} [E]")
        if raw_dict["targetHighPrice"]:
            lines.append(f"애널리스트 최고목표주가: {_fmt_price(raw_dict['targetHighPrice'], cur)} [E]")
        if raw_dict["targetLowPrice"]:
            lines.append(f"애널리스트 최저목표주가: {_fmt_price(raw_dict['targetLowPrice'], cur)} [E]")
        if raw_dict.get("gradeCounts"):
            # FMP 의 투자의견 **건수**다. 애널리스트 수로 적으면 AAPL 이 '112명' 이
            # 된다(yfinance 기준 40명 안팎). 세는 대상이 다르니 이름도 다르게 적는다.
            dist = " · ".join(f"{k} {v}" for k, v in raw_dict["gradeCounts"].items())
            lines.append(f"투자의견 분포 (FMP 집계 {raw_dict['numberOfAnalystOpinions']}건): {dist}")
        elif raw_dict["numberOfAnalystOpinions"]:
            lines.append(f"커버리지 애널리스트: {raw_dict['numberOfAnalystOpinions']}명")
        if raw_dict["recommendationKey"]:
            lines.append(f"컨센서스 의견: {str(raw_dict['recommendationKey']).upper()}")

        if annual_data:
            lines.append("")
            lines.append(f"【연간 실적 (최근 3개년, {src}) · 표기 통화 {fin_cur}】")
            for year, data in sorted(annual_data.items(), reverse=True):
                parts = [f"  {year}년:"]
                if data.get("total_revenue"):
                    parts.append(f"매출 {_fmt_amount(data['total_revenue'], fin_cur)}")
                if data.get("gross_profit"):
                    parts.append(f"매출총이익 {_fmt_amount(data['gross_profit'], fin_cur)}")
                if data.get("operating_income"):
                    parts.append(f"영업이익 {_fmt_amount(data['operating_income'], fin_cur)}")
                if data.get("net_income"):
                    parts.append(f"순이익 {_fmt_amount(data['net_income'], fin_cur)}")
                lines.append(" | ".join(parts))

        if raw_dict.get("missing"):
            # 받지 못한 항목을 적는다. 줄이 빠지기만 하면 모델은 '해당 없음' 으로
            # 읽거나 기억으로 채운다 (§2.3).
            lines.append("")
            lines.append(f"(수집 실패 항목: {', '.join(raw_dict['missing'])} — 해당 수치는 "
                         "제공되지 않았으니 추정하지 말고 미확보라고 밝히세요)")

        raw_dict["annual_data"] = annual_data
        return company_name, "\n".join(lines), raw_dict

    except Exception as exc:
        # 프롬프트에는 이미 실패가 적혀 나간다(아래 반환값). 로그가 없으면
        # 그 리포트가 왜 얇은지 나중에 알 수 없다.
        logger.warning("%s 종목 데이터 수집 실패 (%s, market=%s)",
                       src, ticker, market, exc_info=True)
        return ticker, f"({src} 데이터 수집 오류: {exc})", {}


def gather_industry_yfinance(meta: dict, market: str = "US") -> tuple[str, dict]:
    """산업 ETF + 커버리지 종목 데이터 수집.
    Returns (formatted_text, raw_dict).

    벤치마크 1년 수익률은 시세 DB(`market_data.get_close_df`)에서, 커버리지 종목은
    미국이면 FMP(`fmp_fundamentals`), 그 밖은 yfinance 에서 받는다. 실제로 쓴 출처를
    블록 머리에 적는다.
    """
    from backend.services.price_source import route as _route
    sources: list[str] = []
    lines = [""]          # 머리줄은 출처가 정해진 뒤 맨 끝에 채운다
    raw: dict = {}

    # 벤치마크 ETF 1년 수익률
    benchmark_str = meta.get("benchmark", "")
    words = re.findall(r"\b[A-Z]{2,6}\b", benchmark_str.upper())
    etf_tickers: list[str] = []
    # KRX·KOSPI 는 거래소 이름이지 조회 가능한 티커가 아니다. 한국 벤치마크는
    # "KRX 조선"처럼 한글이 섞여 있어 여기서 'KRX' 만 뽑히는데, 그걸 그대로
    # 조회하면 상장폐지 경고만 남고 벤치마크가 빈칸이 된다.
    skip_words = {"ETF", "AND", "THE", "BVP", "KRX", "KOSPI", "KOSDAQ"}
    for w in words:
        if w in skip_words:
            continue
        mapped = _BENCHMARK_ETF_MAP.get(w)
        if mapped and mapped not in etf_tickers:
            etf_tickers.append(mapped)
        elif len(w) <= 5 and w not in etf_tickers:
            etf_tickers.append(w)

    if not etf_tickers:
        # 벤치마크가 없으면 그 시장의 대표 지수를 쓴다.
        # 한국 종목에 SPY 를 붙이면 통화·시장이 다른 것과 비교하게 된다.
        etf_tickers = ["SPY"] if market == "US" else ["^KS11"]

    lines.append("")
    lines.append("【벤치마크 ETF 1년 수익률】")
    bench = etf_tickers[:2]
    closes = None
    try:
        # 시세는 DB 가 단일 출처다 (미국은 FMP 수정주가, 한국은 yfinance 로 채워진다).
        from backend.services.market_data import get_close_df
        closes = get_close_df(bench, period="1y", include_market=False)
    except Exception:
        logger.warning("벤치마크 시세 조회 실패 (%s, market=%s) — 1년 수익률 없이 쓴다",
                       bench, market, exc_info=True)
    for etf in bench:
        s = closes[etf].dropna() if closes is not None and etf in closes.columns else None
        if s is None or len(s) < 2:
            # 예전에는 빈 응답이면 줄 자체가 빠졌다 — 모델은 그 ETF 를 '없는 것' 으로
            # 읽는다. 못 받았다고 적는다.
            if closes is not None:
                logger.warning("벤치마크 %s 시세가 비어 있다 (market=%s)", etf, market)
            lines.append(f"  {etf}: 데이터 없음")
            continue
        ret_1y = (float(s.iloc[-1]) / float(s.iloc[0]) - 1) * 100
        raw[f"{etf}_1y_return"] = ret_1y
        lines.append(f"  {etf}: {ret_1y:+.1f}% (최근 1년) [A]")

    # 커버리지 종목
    coverage_str = meta.get("coverage", "")
    coverage_tickers = [t.strip() for t in coverage_str.split(",") if t.strip()]
    # 시장 기본 통화는 폴백일 뿐이다. 실제 통화는 종목마다 yfinance 응답에서
    # 읽는다 (§1.4) — 커버리지는 ADR·해외 상장이 섞이는 자리라 시장으로
    # 일괄 판단하면 달러 값에 ₩ 가, 원화 값에 $ 가 붙는다.
    from backend.services.markets import get_market as _get_market
    market_cur = _get_market(market).currency

    lines.append("")
    lines.append("【커버리지 종목 핵심 지표】")
    coverage_data: dict = {}
    for ct in coverage_tickers:
        try:
            info = None
            if _route(ct)[0] == "fmp":
                # 커버리지 표에는 이름·주가·시총·P/E·매출성장만 쓴다 — profile·ratios·
                # 분기 재무제표 3회로 충분하다.
                from backend.services import fmp as _fmp
                try:
                    info = fmp_fundamentals(ct, analysts=False, metrics=False)
                    sources.append("FMP")
                except _fmp.FMPError as e:
                    logger.warning("FMP 커버리지 종목 조회 실패 (%s) — yfinance 로 받는다: %s", ct, e)
            if info is None:
                info = yf.Ticker(ct).info
                sources.append("yfinance")
            # 주가·시가총액은 거래 통화(`currency`) 기준이다. 재무제표 통화
            # (`financialCurrency`)와 다를 수 있으나 여기서는 쓰지 않는다.
            cur        = info.get("currency") or market_cur
            price      = info.get("currentPrice") or info.get("regularMarketPrice")
            mktcap     = info.get("marketCap")
            pe         = info.get("trailingPE")
            rev_growth = info.get("revenueGrowth")
            name       = info.get("shortName") or ct
            # 한국 종목은 코드만 보면 어느 회사인지 알 수 없다. yfinance 가
            # 한글 이름을 주지 않는 경우가 많아 상장 목록에서 보완한다 —
            # 이름이 없으면 LLM 도 '009540' 을 그대로 쓴 리포트를 낸다.
            if ct.endswith((".KS", ".KQ")):
                try:
                    from backend.services.korea_universe import lookup as _kr
                    kr_row = _kr(ct)
                    if kr_row and kr_row.get("name"):
                        name = kr_row["name"]
                except Exception:
                    pass

            parts = [f"  {ct} ({name})" if name and name != ct else f"  {ct}"]
            if price:
                parts.append(f"주가 {_fmt_price(price, cur)}")
            if mktcap:
                parts.append(f"시총 {_fmt_amount(mktcap, cur)}")
            if pe:
                parts.append(f"P/E {float(pe):.1f}x")
            if rev_growth is not None:
                parts.append(f"매출성장 {float(rev_growth)*100:.1f}%")
            lines.append(" | ".join(parts))

            coverage_data[ct] = {
                "name": name,
                "price": price,
                "marketCap": mktcap,
                "trailingPE": pe,
                "revenueGrowth": rev_growth,
            }
        except Exception:
            logger.warning("커버리지 종목 데이터 수집 실패 (%s, market=%s)",
                           ct, market, exc_info=True)
            lines.append(f"  {ct}: 데이터 없음")

    raw["coverage_data"] = coverage_data
    src = "·".join(dict.fromkeys(sources)) or "시세 DB"
    lines[0] = f"【{meta['name_kr']} 산업 {src} 실제 데이터】  기준: {_as_of(market)}"
    raw["source"] = src
    return "\n".join(lines), raw


# ── Perplexity 뉴스 수집 ──────────────────────────────────────────────────────────

def gather_equity_perplexity(ticker: str, company_name: str, market: str = "US") -> str:
    """Perplexity sonar로 종목 최신 뉴스·애널리스트 동향 수집.

    한국 종목이면 국내 경제지에서, 한국 투자자 관점으로 모은다. 예전에는
    시장 구분이 없어 삼성전자 리포트도 미국 매체 기사로 썼다.
    """
    from backend.services.news_sources import focus_block
    from backend.services import perplexity

    # 응답을 **영어로** 받는다. 이 결과는 그대로 Claude 입력이 되는데,
    # 같은 내용이라도 한국어는 글자당 약 1토큰, 영어는 약 0.23토큰이라
    # 실측상 Claude 입력이 66% 줄어든다 (2,308 → 791 토큰).
    # 최종 리포트는 Claude 가 한국어로 쓰므로 사용자 화면은 영향받지 않는다.
    prompt = f"""Today: {_today()}
Stock: {company_name} ({ticker})

Collect the following **in English**, concise bullet points. Favor news and narrative over raw figures.

[Key news & events, last 30 days]
- 3-5 major press items (title, source, date, one-sentence summary each)

[Analyst actions, last 30 days]
- Price-target raises/cuts, rating changes

[Competitor moves]
- 1-2 recent issues at key competitors

[Industry trends]
- 1-2 current trends relevant to {company_name}
{focus_block(market, company_name)}"""

    return perplexity.search(prompt, market=market, max_tokens=1500,
                             label=f"equity:{ticker}")


def gather_industry_perplexity(meta: dict, market: str = "US") -> str:
    """Perplexity sonar로 산업 최신 뉴스·트렌드·규제 동향 수집."""
    from backend.services.news_sources import focus_block
    from backend.services import perplexity

    # 영어로 수집 — Claude 입력 토큰을 크게 줄인다 (한국어 대비 약 1/3)
    prompt = f"""Today: {_today()}
Industry: {meta['name_en']}
Key names: {meta['coverage']}

Collect the following **in English**, concise bullet points.

[Industry news, last 30 days]
- 3-5 major press items (title, source, date, one-sentence summary each)

[Trends & regulation]
- Recent policy shifts, regulatory issues, technology moves

[KPI updates]
- Recently reported market size, growth rate, demand indicators
{focus_block(market, meta['name_en'])}"""

    return perplexity.search(prompt, market=market, max_tokens=1500,
                             label=f"industry:{meta.get('name_en', '?')}")


# ── 프롬프트 빌더 ─────────────────────────────────────────────────────────────────

def _equity_prompt(ticker: str, company_name: str, market: str = "US") -> str:
    """Sonnet 단일 호출용 (8000 토큰)."""
    from backend.services.markets import get_market
    spec = get_market(market)
    exchange_hint = "NYSE/NASDAQ" if market == "US" else "KOSPI/KOSDAQ"
    cur = spec.currency_symbol
    # 금액 예시도 시장의 표기 관습을 따라야 한다. '₩XXXB' 라고 적어 두면
    # 모델이 원화를 10억 단위로 쓰거나 아예 달러로 바꿔 적는다. 주가도
    # 원화는 소수점이 없다(호가 단위 1원).
    cap_ex   = "₩XXX조" if cur == "₩" else "$XXXB"
    price_ex = "₩XXX,XXX" if cur == "₩" else "$XXX.XX"
    today = datetime.now().strftime("%Y년 %m월 %d일")
    return f"""{_market_stance(market)}
오늘은 {today}입니다. {company_name} ({ticker}) 종목 리서치 레포트를 아래 10개 섹션 순서대로 빠짐없이 작성하세요.
제공된 시장 데이터 수치는 그대로 인용[A], 추정치는 [E] 표시. 마지막 섹션(X)까지 반드시 완성하세요.

## HEADER
투자의견: [BUY/HOLD/SELL]
현재주가: {price_ex} [A]
시가총액: {cap_ex} [A]
Bull 목표주가: {price_ex}
Bear 목표주가: {price_ex}
슬로건: [핵심 투자포인트 한 줄 — 수치 포함]
KEY_HIGHLIGHT_1: [수치 포함 핵심 지표 1]
KEY_HIGHLIGHT_2: [수치 포함 핵심 지표 2]
KEY_HIGHLIGHT_3: [수치 포함 핵심 지표 3]
KEY_HIGHLIGHT_4: [수치 포함 핵심 지표 4]
KEY_HIGHLIGHT_5: [수치 포함 핵심 지표 5]
거래소: [{exchange_hint}]
업종: [업종명]

## II. 투자의견 요약 (Executive Summary)
| 구분 | 🐂 Bull Case | 🐻 Bear Case |
| --- | --- | --- |
| 투자의견 | BUY | HOLD |
| 목표주가 | {price_ex} | {price_ex} |
| 현재주가 | {price_ex} [A] | {price_ex} [A] |

**핵심 요약**
• [핵심 지표 1]
• [핵심 지표 2]
• [핵심 지표 3]

## III. 기업 개요 (Company Overview)
[설립연도·본사·사업모델·매출 규모 — 3~4문장]

| 사업부 | 매출비중 | 핵심 제품/서비스 | 주요 고객 |
| --- | --- | --- | --- |
| [사업부 1] | XX% [E] | [제품] | [고객] |

## IV. 시황·업종·산업 분석 (Top-down Analysis)
[산업 트렌드 5개 항목 — 각 2~3문장]

## V. 투자 근거 (Investment Points)
[투자 포인트 6개 항목 — 각 3~4문장]

## VI. 재무제표 & KPI 분석 (Financials)
[연간 실적 3개년 테이블 + 분기 실적 테이블 + KPI 6개]

## VII. 동종업체 비교 분석 (Peer Analysis)
[핵심 지표 비교 테이블 + 밸류에이션 멀티플 테이블]

## VIII. 리스크 요인 (Risk Factors)
[HIGH 2개 / MED 3개 / LOW 1개]

## IX. 적정주가 산출 (Valuation)
[DCF 가정 테이블 + 민감도 분석 5×5 테이블]

## X. 종합 결론 (Conclusion)
[결론 3~4문장]
**최종 투자의견: [BUY/HOLD/SELL] | 목표주가: {price_ex} (Bull) / {price_ex} (Bear)**
"""


def _equity_prompt_part1(ticker: str, company_name: str, market: str = "US") -> str:
    """Haiku Phase-1: HEADER + II~V."""
    from backend.services.markets import get_market
    spec = get_market(market)
    exchange_hint = "NYSE/NASDAQ" if market == "US" else "KOSPI/KOSDAQ"
    cur = spec.currency_symbol
    # 금액 예시도 시장의 표기 관습을 따라야 한다. '₩XXXB' 라고 적어 두면
    # 모델이 원화를 10억 단위로 쓰거나 아예 달러로 바꿔 적는다. 주가도
    # 원화는 소수점이 없다(호가 단위 1원).
    cap_ex   = "₩XXX조" if cur == "₩" else "$XXXB"
    price_ex = "₩XXX,XXX" if cur == "₩" else "$XXX.XX"
    today = datetime.now().strftime("%Y년 %m월 %d일")
    return f"""{_market_stance(market)}
오늘은 {today}입니다. {company_name} ({ticker}) 레포트의 **HEADER와 섹션 II~V만** 작성하세요.
아래 5개 블록을 모두 완성해야 합니다. 섹션 VI 이후는 쓰지 마세요.

## HEADER
투자의견: [BUY/HOLD/SELL]
현재주가: {price_ex} [A]
시가총액: {cap_ex} [A]
Bull 목표주가: {price_ex}
Bear 목표주가: {price_ex}
슬로건: [핵심 투자포인트 한 줄 — 수치 포함]
KEY_HIGHLIGHT_1: [수치 포함 핵심 지표 1]
KEY_HIGHLIGHT_2: [수치 포함 핵심 지표 2]
KEY_HIGHLIGHT_3: [수치 포함 핵심 지표 3]
KEY_HIGHLIGHT_4: [수치 포함 핵심 지표 4]
KEY_HIGHLIGHT_5: [수치 포함 핵심 지표 5]
거래소: [{exchange_hint}]
업종: [업종명]

## II. 투자의견 요약 (Executive Summary)
| 구분 | 🐂 Bull Case | 🐻 Bear Case |
| --- | --- | --- |
| 투자의견 | BUY | HOLD |
| 목표주가 | {price_ex} | {price_ex} |
| 현재주가 | {price_ex} [A] | {price_ex} [A] |

**핵심 요약**
• [핵심 지표 1]
• [핵심 지표 2]
• [핵심 지표 3]

## III. 기업 개요 (Company Overview)
[설립연도·본사·사업모델·매출 규모 — 3~4문장]

| 사업부 | 매출비중 | 핵심 제품/서비스 | 주요 고객 |
| --- | --- | --- | --- |
| [사업부 1] | XX% [E] | [제품] | [고객] |

## IV. 시황·업종·산업 분석 (Top-down Analysis)
[산업 트렌드 5개 항목 — 각 2~3문장]

## V. 투자 근거 (Investment Points)
[투자 포인트 6개 항목 — 각 2~3문장]
"""


def _equity_prompt_part2(ticker: str, company_name: str, market: str = "US") -> str:
    """Haiku Phase-2: VI~X."""
    from backend.services.markets import get_market
    spec = get_market(market)
    exchange_hint = "NYSE/NASDAQ" if market == "US" else "KOSPI/KOSDAQ"
    cur = spec.currency_symbol
    # 금액 예시도 시장의 표기 관습을 따라야 한다. '₩XXXB' 라고 적어 두면
    # 모델이 원화를 10억 단위로 쓰거나 아예 달러로 바꿔 적는다. 주가도
    # 원화는 소수점이 없다(호가 단위 1원).
    cap_ex   = "₩XXX조" if cur == "₩" else "$XXXB"
    price_ex = "₩XXX,XXX" if cur == "₩" else "$XXX.XX"
    today = datetime.now().strftime("%Y년 %m월 %d일")
    return f"""{_market_stance(market)}
오늘은 {today}입니다. {company_name} ({ticker}) 레포트의 **섹션 VI~X만** 작성하세요.
아래 5개 블록을 모두 완성해야 합니다. 섹션 I~V는 이미 작성됐으므로 반복하지 마세요.

## VI. 재무제표 & KPI 분석 (Financials)
[제공된 연간 실적 3개년 테이블 + 분기 실적 테이블 + 업종 KPI 6개]

## VII. 동종업체 비교 분석 (Peer Analysis)
[핵심 지표 비교 테이블 + 밸류에이션 멀티플 테이블]

## VIII. 리스크 요인 (Risk Factors)
[HIGH 2개 / MED 3개 / LOW 1개]

## IX. 적정주가 산출 (Valuation)
[DCF 가정 테이블 + 민감도 분석 5×5 테이블]

## X. 종합 결론 (Conclusion)
[결론 3~4문장]
**최종 투자의견: [BUY/HOLD/SELL] | 목표주가: {price_ex} (Bull) / {price_ex} (Bear)**
"""


def _market_stance(market: str) -> str:
    """리포트 프롬프트 앞머리에 붙일 시장 관점.

    이걸 붙이지 않으면 모델이 기본값처럼 미국 시장을 전제로 쓴다 — 한국 산업
    리포트인데 비교 대상이 미국 기업이 되고, 금액도 달러로 나온다.
    """
    from backend.services.markets import normalize
    if normalize(market) == "KR":
        return (
            "**분석 관점: 한국 주식시장.** 상장 시장은 KOSPI/KOSDAQ 기준이고 금액은 원화(₩)로 씁니다.\n"
            "비교 대상·경쟁사·예시는 **국내 상장 종목만** 사용하세요. 미국 기업을 예로 들지 마세요.\n"
            "환율(원/달러), 수출 실적, 외국인·기관 수급처럼 한국 시장에서 실제로 작동하는 변수를 우선 다루세요.\n"
        )
    return (
        "**분석 관점: 미국 주식시장.** 상장 시장은 NYSE/NASDAQ 기준이고 금액은 달러($)로 씁니다.\n"
        "비교 대상·경쟁사·예시는 미국 상장 종목을 사용하세요.\n"
    )


def _industry_prompt(meta: dict, market: str = "US") -> str:
    """Sonnet 단일 호출용 (8000 토큰)."""
    from backend.services.markets import get_market
    spec = get_market(market)
    exchange_hint = "NYSE/NASDAQ" if market == "US" else "KOSPI/KOSDAQ"
    cur = spec.currency_symbol
    today = datetime.now().strftime("%Y년 %m월 %d일")
    return f"""{_market_stance(market)}
오늘은 {today}입니다. **{meta['name_kr']} ({meta['name_en']})** 산업 레포트를 아래 9개 섹션 순서대로 빠짐없이 작성하세요.
제공된 시장 데이터 수치는 그대로 인용[A], 추정치는 [E] 표시. 마지막 섹션(IX)까지 반드시 완성하세요.

## HEADER
의견: [OVERWEIGHT/NEUTRAL/UNDERWEIGHT]
12M수익률: [+XX.X% or −XX.X%] [E]
Bull: [+XX%]
Bear: [−XX%]
슬로건: {meta['tagline']}
벤치마크: {meta['benchmark']}
커버리지: {meta['coverage']}
KEY_HIGHLIGHT_1: [최신 수치 포함 핵심 지표 1]
KEY_HIGHLIGHT_2: [최신 수치 포함 핵심 지표 2]
KEY_HIGHLIGHT_3: [최신 수치 포함 핵심 지표 3]
KEY_HIGHLIGHT_4: [최신 수치 포함 핵심 지표 4]
KEY_HIGHLIGHT_5: [최신 수치 포함 핵심 지표 5]

## II. Executive Summary (투자요약)
[산업 현황 2~3문장]

| 구분 | 수혜 | 중립 | 소외 |
| --- | --- | --- | --- |
| 기업 | [수혜 기업] | [중립 기업] | [소외 기업] |

## III. 현재 시황 & 산업 동향 (Market Context)
[산업 지수 흐름 및 최근 주요 이벤트 — 2~3문단]

## IV. 밸류체인 맵 & 수혜/소외 매트릭스
[업스트림/미드스트림/다운스트림 테이블 + 수혜/소외 매트릭스 테이블]

## V. 핵심 동인 분석 (Key Drivers)
[수요/공급/정책 3가지 동인 — 각 2~3문단]

## VI. 산업 KPI 대시보드
[KPI 5개 항목 테이블 — 현재값/추세/해석]

## VII. Bull/Bear 시나리오 & 종목 워치리스트
[Bull/Bear 비교 테이블 + 종목 워치리스트 테이블]

## VIII. 리스크 요인 (Risk Factors)
[HIGH/MED/LOW 리스크 — 각 2~3문장]

## IX. 투자 결론 (Conclusion)
[종합 결론 3~4문장 + 최종 의견]
"""


def _industry_prompt_part1(meta: dict, market: str = "US") -> str:
    """Haiku Phase-1: HEADER + II~V."""
    from backend.services.markets import get_market
    spec = get_market(market)
    exchange_hint = "NYSE/NASDAQ" if market == "US" else "KOSPI/KOSDAQ"
    cur = spec.currency_symbol
    today = datetime.now().strftime("%Y년 %m월 %d일")
    return f"""{_market_stance(market)}
오늘은 {today}입니다. **{meta['name_kr']}** 산업 레포트의 **HEADER와 섹션 II~V만** 작성하세요.
아래 5개 블록을 모두 완성해야 합니다. 섹션 VI 이후는 쓰지 마세요.

## HEADER
의견: [OVERWEIGHT/NEUTRAL/UNDERWEIGHT]
12M수익률: [+XX.X% or −XX.X%] [E]
Bull: [+XX%]
Bear: [−XX%]
슬로건: {meta['tagline']}
벤치마크: {meta['benchmark']}
커버리지: {meta['coverage']}
KEY_HIGHLIGHT_1: [최신 수치 포함 핵심 지표 1]
KEY_HIGHLIGHT_2: [최신 수치 포함 핵심 지표 2]
KEY_HIGHLIGHT_3: [최신 수치 포함 핵심 지표 3]
KEY_HIGHLIGHT_4: [최신 수치 포함 핵심 지표 4]
KEY_HIGHLIGHT_5: [최신 수치 포함 핵심 지표 5]

## II. Executive Summary (투자요약)
[산업 현황 2~3문장]

| 구분 | 수혜 | 중립 | 소외 |
| --- | --- | --- | --- |
| 기업 | [수혜 기업] | [중립 기업] | [소외 기업] |

## III. 현재 시황 & 산업 동향 (Market Context)
[산업 지수 흐름 및 최근 주요 이벤트 — 2~3문단]

## IV. 밸류체인 맵 & 수혜/소외 매트릭스
[업스트림/미드스트림/다운스트림 테이블 + 수혜/소외 매트릭스 테이블]

## V. 핵심 동인 분석 (Key Drivers)
[수요/공급/정책 3가지 동인 — 각 2~3문단]
"""


def _industry_prompt_part2(meta: dict, market: str = "US") -> str:
    """Haiku Phase-2: VI~IX."""
    from backend.services.markets import get_market
    spec = get_market(market)
    exchange_hint = "NYSE/NASDAQ" if market == "US" else "KOSPI/KOSDAQ"
    cur = spec.currency_symbol
    today = datetime.now().strftime("%Y년 %m월 %d일")
    return f"""{_market_stance(market)}
오늘은 {today}입니다. **{meta['name_kr']}** 산업 레포트의 **섹션 VI~IX만** 작성하세요.
아래 4개 블록을 모두 완성해야 합니다. 섹션 I~V는 이미 작성됐으므로 반복하지 마세요.

## VI. 산업 KPI 대시보드
[KPI 5개 항목 테이블 — 현재값/추세/해석]

## VII. Bull/Bear 시나리오 & 종목 워치리스트
[Bull/Bear 비교 테이블 + 종목 워치리스트 테이블]

## VIII. 리스크 요인 (Risk Factors)
[HIGH/MED/LOW 리스크 — 각 2~3문장]

## IX. 투자 결론 (Conclusion)
[종합 결론 3~4문장 + 최종 의견]
"""


# ── 레포트 파이프라인 ─────────────────────────────────────────────────────────────

# 분석 등급별 **단계당** 최대 출력 토큰. 리포트는 두 단계(HEADER~V, VI~끝)로 쓴다.
# 심층은 기본의 1.2배다 (2026-10, 사용자 요청). 기본값을 바꾸면 심층도 같은 비율로
# 따라가게 곱으로 적는다 — 숫자 두 개를 따로 적으면 한쪽만 고쳐진다.
_PHASE_MAX_TOKENS_BASIC = 4096
_DEEP_TOKEN_MULTIPLIER = 1.2
_PHASE_MAX_TOKENS = {
    "basic": _PHASE_MAX_TOKENS_BASIC,
    "deep":  round(_PHASE_MAX_TOKENS_BASIC * _DEEP_TOKEN_MULTIPLIER),   # 4915
}


def _phase_tokens(model_tier: str) -> int:
    """단계당 최대 토큰. 모르는 등급은 기본값 — 조용히 더 큰 값으로 가지 않는다."""
    return _PHASE_MAX_TOKENS.get(model_tier, _PHASE_MAX_TOKENS_BASIC)


def write_equity_report(
    ticker: str, model_tier: str = "basic",
    should_cancel: Optional[Callable[[], bool]] = None,
    market: str = "US",
) -> dict:
    """종목 리서치 레포트 생성.
    model_tier: "basic" → Claude Haiku 2-phase (단계당 4096 토큰)
                "deep"  → Claude Sonnet 2-phase (단계당 4915 토큰 — 기본의 1.2배)

    should_cancel 이 주어지면 각 단계 사이와 LLM 스트리밍 도중에 확인해,
    사용자가 중단하면 JobCancelled 를 올리고 즉시 빠져나온다.
    """
    ticker = ticker.upper()

    def _check() -> None:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()

    # 1) yfinance 데이터
    _check()
    company_name, yf_text, raw_dict = gather_equity_yfinance(ticker, market)

    # 2) Perplexity 뉴스
    _check()
    news_text = gather_equity_perplexity(ticker, company_name, market)

    _check()

    # 예전에는 Haiku 로 yf_text 를 한 번 더 요약한 뒤, 원본과 요약본을 **둘 다**
    # 컨텍스트에 넣었다. 같은 숫자가 두 형태로 중복되는 데다 요약 호출 자체가
    # 추가 비용이었다. yf_text 는 이미 정형화된 지표 목록이라 요약이 정보를 늘리지
    # 않으므로 원본만 전달한다.
    from backend.services.perplexity import window_notice
    context_deep = (
        f"[Market data — {raw_dict.get('source') or 'yfinance'}]\n{yf_text}\n\n"
        f"[Recent news & analyst view — Perplexity]\n"
        # 요청 범위는 `gather_equity_perplexity` 의 "last 30 days".
        f"{window_notice('30일') + chr(10) + news_text if news_text else NO_NEWS_NOTICE}"
    )

    _write = _call_haiku if model_tier == "basic" else _call_sonnet
    p1 = _write(
        f"{context_deep}\n\n{_equity_prompt_part1(ticker, company_name, market)}",
        EQUITY_SYSTEM_PROMPT, max_tokens=_phase_tokens(model_tier), should_cancel=should_cancel,
    )
    p2 = _write(
        f"{context_deep}\n\n{_equity_prompt_part2(ticker, company_name, market)}",
        EQUITY_SYSTEM_PROMPT, max_tokens=_phase_tokens(model_tier), should_cancel=should_cancel,
    )
    raw = p1.strip() + "\n\n" + p2.strip()

    sections = _parse_sections(raw)

    # 저장·다운로드되는 본문 자체에는 고지와 AI 생성물 표기를 붙인다. 화면에만
    # 붙이면 내려받은 마크다운에는 아무 말이 없는 채로 밖으로 나간다.
    # 섹션은 **붙이기 전에** 나눴다 — 화면은 고지를 자기 자리(항상 보이는 하단)에
    # 그리고, 섹션 안에 들어가면 펼쳤을 때 두 번 나온다.
    from backend.services.disclaimer import append_disclaimer, AI_LABEL_REPORT
    raw = append_disclaimer(raw, ai_label=AI_LABEL_REPORT)
    return {
        "ticker":       ticker,
        "company_name": company_name,
        "raw":          raw,
        "sections":     {k: v for k, v in sections.items() if not k.startswith("_")},
        "market_data":  raw_dict,
        "model_tier":   model_tier,
        "market":       market,
    }


def write_industry_report(
    industry_id: str, model_tier: str = "basic",
    should_cancel: Optional[Callable[[], bool]] = None,
    market: str = "US",
) -> dict:
    """산업 리서치 레포트 생성.
    model_tier: "basic" → Claude Haiku 2-phase (단계당 4096 토큰)
                "deep"  → Claude Sonnet 2-phase (단계당 4915 토큰 — 기본의 1.2배)

    should_cancel 은 write_equity_report 와 같은 역할이다.
    """
    if industry_meta(industry_id) is None:
        raise ValueError(f"지원하지 않는 산업: {industry_id}")
    meta = industry_meta(industry_id)

    def _check() -> None:
        if should_cancel is not None and should_cancel():
            raise JobCancelled()

    # 1) yfinance 데이터
    _check()
    yf_text, raw_dict = gather_industry_yfinance(meta, market)

    # 2) Perplexity 뉴스
    _check()
    news_text = gather_industry_perplexity(meta, market)

    _check()

    from backend.services.perplexity import window_notice
    context = (
        f"【시장 실제 데이터 — {raw_dict.get('source') or 'yfinance'}】\n{yf_text}\n\n"
        f"【최신 뉴스·트렌드·규제 (Perplexity)】\n"
        # 요청 범위는 `gather_industry_perplexity` 의 "last 30 days".
        f"{window_notice('30일') + chr(10) + news_text if news_text else NO_NEWS_NOTICE}"
    )

    _write = _call_haiku if model_tier == "basic" else _call_sonnet
    p1 = _write(
        f"{context}\n\n{_industry_prompt_part1(meta, market)}",
        INDUSTRY_SYSTEM_PROMPT, max_tokens=_phase_tokens(model_tier), should_cancel=should_cancel,
    )
    p2 = _write(
        f"{context}\n\n{_industry_prompt_part2(meta, market)}",
        INDUSTRY_SYSTEM_PROMPT, max_tokens=_phase_tokens(model_tier), should_cancel=should_cancel,
    )
    raw = p1.strip() + "\n\n" + p2.strip()

    sections = _parse_sections(raw)

    # 저장·다운로드되는 본문 자체에는 고지와 AI 생성물 표기를 붙인다. 화면에만
    # 붙이면 내려받은 마크다운에는 아무 말이 없는 채로 밖으로 나간다.
    # 섹션은 **붙이기 전에** 나눴다 — 화면은 고지를 자기 자리(항상 보이는 하단)에
    # 그리고, 섹션 안에 들어가면 펼쳤을 때 두 번 나온다.
    from backend.services.disclaimer import append_disclaimer, AI_LABEL_REPORT
    raw = append_disclaimer(raw, ai_label=AI_LABEL_REPORT)
    return {
        "industry_id":      industry_id,
        "industry_name_kr": meta["name_kr"],
        "industry_name_en": meta["name_en"],
        "raw":              raw,
        "sections":         {k: v for k, v in sections.items() if not k.startswith("_")},
        "market_data":      raw_dict,
        "model_tier":       model_tier,
    }


# ── 공통 유틸 ────────────────────────────────────────────────────────────────────

def _parse_sections(raw: str) -> dict:
    sections: dict = {}
    cur = "header"
    buf: list[str] = []
    for line in raw.split("\n"):
        if line.startswith("## "):
            if buf:
                content = "\n".join(buf).strip()
                # 이미 내용이 있는 섹션은 빈 내용으로 덮어쓰지 않음
                if cur not in sections or (content and not sections[cur]):
                    sections[cur] = content
            cur = line[3:].strip().lower().replace(" ", "_")
            buf = []
        else:
            buf.append(line)
    if buf:
        content = "\n".join(buf).strip()
        if cur not in sections or (content and not sections[cur]):
            sections[cur] = content
    sections["_raw"] = raw
    return sections
