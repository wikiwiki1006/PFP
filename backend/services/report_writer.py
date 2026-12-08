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
from typing import Callable, NamedTuple, Optional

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


# ── 공용 캐시의 데이터 버전 ───────────────────────────────────────────────────────
#
# 공용 리포트(routers/reports `_cached_shared_result`)는 다른 사용자에게 24~72시간 재사용된다.
# 데이터 블록·프롬프트 규칙을 고쳐 배포해도 옛 저장본이 그대로 나가면 고친 결함이 하루 더
# 보인다 (QA 2026-11-30: 배당수익률 10.28% 로 만든 한국 리포트가 배포 뒤에도 재사용될 뻔했다).
# 데이터·규칙을 바꾸면 그 종류의 버전을 올린다. 저장본 metadata 에 `data_version` 이 없으면 1.
#   equity_research 2 — 한국 배당수익률 출처(실지급 12개월 → 네이버), 실적 CAGR [A], NaN 금액
#   equity_research 3 — 한국 P/E·PBR·배당을 공시(Open DART)로, 한국 Forward P/E 없음 (2026-12-08)
#   equity_research 4 — 한국 재무제표(매출·이익·마진·성장·3개년)도 공시(Open DART), 시가총액은 공공데이터포털,
#                       P/E = 시가총액 ÷ TTM 지배주주 순이익 · 출처 줄 (2026-12-08)
#   (industry_research 는 올리지 않았다 — 커버리지 표의 한국 P/E 출처만 바뀌고 저장본은 72시간 안에 낡는다)
REPORT_DATA_VERSION: dict[str, int] = {"equity_research": 4, "industry_research": 1}


def report_data_version(report_type: str) -> int:
    return REPORT_DATA_VERSION.get(report_type, 1)


# ── 시스템 프롬프트 ──────────────────────────────────────────────────────────────

# 규칙 7~10 은 2026-11-23 첫 사용자 점검에서 나온 것이다 (ISSUES Q-21·Q-22·Q-23):
#   7  산업 리포트가 제목 줄(옛 가상 발행처 이름, "2026년 11월 22일 — 산업 보고서")을
#      먼저 쓰고, 심층 두 번째 묶음이 "# 회사명 / ## 기업분석 보고서 (섹션 VI–X)" 를 썼다.
#   8  HEADER 를 표(`| **의견** | OVERWEIGHT |`)나 굵게로 써서 '핵심 지표' 카드가 못 읽었다.
#   9  Bear 목표주가가 현재가보다 높았다 (AMD Bear $550 = +29.6%, SK하이닉스 Bear +62%).
#   10 원화에 bn 을 썼다 (₩130.5bn). 시장별 상세 규칙은 `_market_stance` 에 있다.
# 사후 검사(`check_report`)가 같은 규칙을 잰다 — 규칙을 바꾸면 둘을 같이 바꾼다.
_COMMON_RULES = """
7. Begin directly with the first `##` section heading. Do not write a document title, publisher name or date line, and never restate a part title such as "sections VI–X".
8. In `## HEADER`, write exactly one `label: value` line per field, in the template's order and wording — no table, no bold, no bullets, no code block.
9. Use the market currency's own units. For KRW: 조/억/만 only, never B/bn/billion/M/mn/million/K.
"""

# 규칙 11 — 일반 리서치 의견으로 (운영자 결정 2026-12-07). 투자의견 라벨(BUY/HOLD/SELL ·
# OVERWEIGHT …)과 목표주가는 일반 리서치 의견이라 그대로 둔다. 본문이 읽는 사람의 보유를 전제하거나
# ("현재 보유분 50% 매도") 매매를 지시하는("지금 매수하라" · "전량 매도") 문장만 막는다 — 시나리오
# AI PICK 에서 나온 꼴이 네이버 검수 반려 캡처에 그대로 보였다. 사후 점검은 `write_*_report` 의
# `opinion_tone_pass`(경고만).
_OPINION_RULE = """11. This is a general research opinion for an unspecified audience. Never assume the reader's holdings (e.g. "현재 보유분 50% 매도", "기존 포지션 유지") and never command a trade (e.g. "매수하라", "전량 매도", "사야 할 종목", "손절하세요"). State views as research opinions instead — e.g. "비중 확대 의견", "매도 관점", "비중 축소 관점". The investment-opinion labels and price targets in the template stay as they are.
"""

EQUITY_SYSTEM_PROMPT = """You write AI-generated equity research notes for ZOOPZOOP, published as reference material (not a licensed research firm or investment adviser).

**Write the entire report in Korean.** Only these instructions are in English.

Rules — follow strictly:
1. Write every specified section in order, none omitted.
2. Start each section with `## <section title>`. Never merge or skip sections.
3. Tables must be markdown (`| h | h |\n| --- | --- |\n| v | v |`).
4. Tag every figure with [A] (actual: reported/disclosed figures, and anything computed only from them — e.g. a growth rate or CAGR between two reported years) or [E] (estimated: forecasts, consensus targets, your own assumptions).
5. Quote the provided market-data figures verbatim, keeping the tag they carry; tag only your own estimates with [E]. Never put [E] on a past-period figure taken from the provided actuals.
6. Finish through the last section. If tokens run short, shorten the content but keep every section.""" + _COMMON_RULES + """10. Price targets must satisfy Bear target < current price < Bull target, and every section that states a target must use the same Bull/Bear values as `## HEADER`.
""" + _OPINION_RULE

INDUSTRY_SYSTEM_PROMPT = """You write AI-generated industry research notes for ZOOPZOOP, published as reference material (not a licensed research firm or investment adviser).

**Write the entire report in Korean.** Only these instructions are in English.

Rules — follow strictly:
1. Write every specified section in order, none omitted.
2. Start each section with `## <section title>`. Never merge or skip sections.
3. Tables must be markdown (`| h | h |\n| --- | --- |\n| v | v |`).
4. Tag every figure with [A] (actual: reported/disclosed figures, and anything computed only from them — e.g. a growth rate or CAGR between two reported years) or [E] (estimated: forecasts, consensus targets, your own assumptions).
5. Quote the provided market-data figures verbatim, keeping the tag they carry; tag only your own estimates with [E]. Never put [E] on a past-period figure taken from the provided actuals.
6. Finish through the last section. If tokens run short, shorten the content but keep every section.""" + _COMMON_RULES + """10. The Bull scenario return must be positive and the Bear scenario return negative, and later sections must use the same values as `## HEADER`.
""" + _OPINION_RULE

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

def cut_partial_word(text: str) -> str:
    """토큰 한도로 끊긴 본문 끝의 **반쪽 단어**를 떼어 낸다 (끝의 공백까지는 남긴다).

    한도는 토큰 경계에서 끊으므로 단어 한가운데서 멈출 수 있다 — 운영 한국 AI PICK
    리포트(2026-12-04)가 "유가(현재 $87.29/b" 에서 끊겼고, 마무리 호출이 그 뒤에 "아) 상승, …"
    를 붙여 "$87.29/b아)" 가 화면에 나갔다. 반쪽 단어를 떼고 그 앞에서부터 잇게 하면
    접합부가 언제나 단어 경계다. 이미 공백으로 끝났거나 가까이(40자 안)에 경계가 없으면
    그대로 둔다 — 문단 하나를 통째로 버리지는 않는다.
    """
    if not text or text[-1].isspace():
        return text
    i = max(text.rfind(" "), text.rfind("\n"), text.rfind("\t"))
    if i < 0 or len(text) - i > 40:
        return text
    return text[: i + 1]


def splice_tail(text: str, base: str, tail: str) -> str:
    """`base`(= cut_partial_word(text)) 뒤에 마무리 조각을 잇는다. 조각이 비면 원문 그대로."""
    if not tail.strip():
        return text
    return base + tail.lstrip() if base[-1:].isspace() else base + tail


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
            base = cut_partial_word(text)
            tail_ctx = base.rstrip()[-600:]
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
            text = splice_tail(text, base, tail)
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

# 뉴스 검색이 (재시도 뒤에도) **실패**했을 때 사용자에게 보이는 한 줄 (2026-12-08).
# 프롬프트의 NO_NEWS_NOTICE 만으로는 모델이 밝힐지 말지에 달려 있고, 밝혀도 접힌 섹션 안이다.
# 자동 검사 경고(`quality_warnings` + 본문 끝 경고 블록)로 낸다 — 화면이 섹션을 접어도 결과 머리에
# 그리는 자리이고, 공용 캐시·이력 저장본에도 같이 실린다. 빈 결과(뉴스 0건)는 실패가 아니라 붙이지 않는다.
NO_NEWS_WARNING = "최신 뉴스 검색에 실패해 이 리포트는 뉴스 근거 없이 작성되었습니다."


def _add_no_news_warning(raw: str, warnings: list[str]) -> tuple[str, list[str]]:
    """경고 목록 끝에 NO_NEWS_WARNING 을 더하고 본문 끝 경고 블록을 다시 붙인다."""
    warnings = [*warnings, NO_NEWS_WARNING]
    raw = _strip_quality_block(raw).rstrip() + "\n\n" + _quality_warning_block(warnings) + "\n"
    return raw, warnings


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
    if not math.isfinite(v):
        # NaN·inf 는 모름이다. 예전에는 원화 NaN 이 int 변환에서 터져 데이터 블록 전체가
        # '수집 오류' 가 됐고, 달러 NaN 은 '$NaN' 으로 프롬프트에 실렸다.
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
        # 조·억은 정수부에 자리구분을 넣는다 (`₩1192.33조` → `₩1,192.33조`).
        if a >= 1e12:
            return f"{sign}₩{_quantize(a / 1e12, 2):,f}조"
        if a >= 1e8:
            return f"{sign}₩{_quantize(a / 1e8, 2):,f}억"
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
    if not math.isfinite(v):
        return "—"                       # 모름 (`_fmt_amount` 와 같다)
    # 원화는 호가 단위가 1원이라 소수점이 없다. ₩71,900.00 은 없는 정밀도다.
    if currency == "KRW":
        return f"₩{v:,.0f}"
    # `_fmt_amount` 와 같은 이유로, USD 가 아닌 통화에 `$` 를 붙이지 않는다.
    if currency and currency != "USD":
        return f"{currency} {v:,.2f}"
    return f"${v:,.2f}"


# ── 원화 영문 단위 정리 (ISSUES Q-22) ─────────────────────────────────────────────
#
# SK하이닉스 리포트가 "₩130.5bn" 을 쓰고, 조선 산업 리포트는 KPI 표에 "₩437.7bn",
# 본문에 "437.7억 원" 을 썼다 — 같은 숫자가 **10배** 어긋났다 (437.7bn = 4,377억).
# 출처는 우리 데이터 블록이 아니라 **영문 뉴스**다. Perplexity 결과는 비용 때문에
# 영어로 받는데(gather_equity_perplexity), 영문 기사는 원화를 "KRW 437.7 billion"
# "W437.7bn" 으로 적는다. 모델은 그걸 그대로 옮기거나(bn) billion 을 억으로 잘못
# 옮긴다(10배 오차). 모델에게 넘기기 **전에** 조·억·만으로 바꿔 둔다 — 그러면 옮길
# 영문 단위도, 잘못 환산할 여지도 없다. 포맷은 `_fmt_amount` 하나만 쓴다 (§2.4).

_EN_UNIT_MULT = {
    "trillion": 1e12, "tn": 1e12, "t": 1e12,
    "billion": 1e9, "bn": 1e9, "b": 1e9,
    "million": 1e6, "mn": 1e6, "m": 1e6,
    "thousand": 1e3, "k": 1e3,
}

# (a) 원화 표지가 앞: ₩130.5bn · KRW 437.7 billion · W1.2 trillion
#     한 글자 단위(B·M·T·K)는 바로 붙었거나 공백 하나 뒤일 때만, 뒤에 글자·& 가 오지
#     않을 때만 — "₩71,900 M&A" 를 백만으로 읽지 않는다.
# (b) 원화 표지가 뒤: 437.7 billion won · 437.7bn 원
_KRW_EN_AMOUNT = re.compile(
    r"(?:₩|\bKRW\s?|(?<![A-Za-z])W(?=\d))\s?(?P<num>\d[\d,]*(?:\.\d+)?)"
    r"(?:\s?(?P<word>trillion|billion|million|thousand|tn|bn|mn)|\s?(?P<letter>[TBMK]))(?![A-Za-z&])"
    r"|(?P<num2>\d[\d,]*(?:\.\d+)?)\s?(?P<word2>trillion|billion|million|tn|bn|mn)"
    r"\s?(?:원|(?:Korean\s)?won\b|KRW\b)",
    re.IGNORECASE,
)


def normalize_krw_amounts(text: str) -> str:
    """영문 단위가 붙은 원화 금액을 `_fmt_amount` 의 조·억·만 표기로 바꾼다.

    `$3.2 billion` 같은 달러 금액과 단위 없는 `₩71,900` 은 건드리지 않는다.
    모델 입력(뉴스)에 쓴다 — `perplexity.search` 가 모든 결과에 적용한다.
    """
    if not text:
        return text

    def _sub(m: re.Match) -> str:
        num = m.group("num") or m.group("num2")
        unit = (m.group("word") or m.group("letter") or m.group("word2") or "").lower()
        try:
            v = float(num.replace(",", "")) * _EN_UNIT_MULT[unit]
        except (KeyError, ValueError):
            return m.group(0)
        return _fmt_amount(v, "KRW")

    return _KRW_EN_AMOUNT.sub(_sub, text)


# ── 재무 입력 정리 (ISSUES Q-23 — 운영자 결정: 규칙 검사기 + 입력 정리) ─────────────
#
# SK하이닉스 리포트의 핵심 논거가 "Forward P/E 2.1x … 역사적 저평가" 였다. yfinance 의
# 한국 종목 `forwardPE` 가 2.069 였고(EPS 약 ₩53만을 뜻한다), 우리가 그 값을 그대로
# 넘겼다. 2026-09~10 에 저장된 한국 리포트의 입력을 보면 같은 결함이 반복된다 —
# 삼성전자 3.67x · SK하이닉스 3.07x, 둘 다 trailingPE 는 None 이었다. 받은 값이
# 그럴듯하지 않으면 **넘기지 않고** '확인 불가' 라고 적는다. 모델에게 틀린 숫자를 주고
# 조심하라고 하는 것보다 숫자를 안 주는 쪽이 확실하다.
#
# 경계는 **이 표 한 곳**에만 둔다 (test_report_quality.py 가 표를 직접 잰다).
# 단위는 `gather_equity_yfinance` 의 raw_dict 와 같다 — 배당수익률은 퍼센트, 마진·
# 성장률은 분수 (위 FMP 표 참고).

class _Bound(NamedTuple):
    label: str
    lo: Optional[float]          # None = 하한 없음
    hi: Optional[float]          # None = 상한 없음
    lo_open: bool = True         # True: v > lo · False: v >= lo
    hi_open: bool = False        # True: v < hi · False: v <= hi


FUNDAMENTAL_BOUNDS: dict[str, _Bound] = {
    "currentPrice":      _Bound("현재주가", 0, None),
    "marketCap":         _Bound("시가총액", 0, None),
    # 음수 P/E 는 적자라는 뜻이라 배수로 읽을 수 없다. 1000배 이상은 이익이 0 에
    # 가까운 경우로, 배수가 아니라 잡음이다.
    "trailingPE":        _Bound("Trailing P/E", 0, 1000, hi_open=True),
    "forwardPE":         _Bound("Forward P/E", 0, 1000, hi_open=True),
    "dividendYield":     _Bound("배당수익률", 0, 25, lo_open=False),        # 퍼센트
    "beta":              _Bound("베타", -5, 5),
    "grossMargins":      _Bound("매출총이익률", -1, 1, lo_open=False),      # 분수
    "operatingMargins":  _Bound("영업이익률", -10, 1, lo_open=False),
    "profitMargins":     _Bound("순이익률", -10, 1, lo_open=False),
    "revenueGrowth":     _Bound("매출성장률", -1, 10, lo_open=False),       # 분수, +1000% 까지
    "fiftyTwoWeekHigh":  _Bound("52주 최고", 0, None),
    "fiftyTwoWeekLow":   _Bound("52주 최저", 0, None),
    "targetMeanPrice":   _Bound("애널리스트 평균목표주가", 0, None),
    "targetHighPrice":   _Bound("애널리스트 최고목표주가", 0, None),
    "targetLowPrice":    _Bound("애널리스트 최저목표주가", 0, None),
    "fullTimeEmployees": _Bound("직원수", 0, None),
}

# 교차 규칙 — 값 하나로는 판단할 수 없는 것.
#   Forward P/E 가 Trailing P/E 의 이 비율보다 작으면 버린다. 0.3 배면 이익이 1년 새
#   3.3배가 된다는 컨센서스다. Trailing 이 없으면(한국 종목은 yfinance 가 자주 비운다)
#   시가총액 ÷ 최근 연간 순이익으로 대신한다 — 삼성전자 3.67x·SK하이닉스 3.07x 가 여기서
#   걸린다 (둘 다 시총÷순이익 20배 이상).
FORWARD_PE_MIN_RATIO = 0.3
#   애널리스트 목표주가가 현재가의 이 배수를 넘거나 그 역수에 못 미치면 버린다.
TARGET_PRICE_MAX_RATIO = 5.0


def _in_bounds(field: str, value) -> bool:
    """FUNDAMENTAL_BOUNDS 의 경계 안인가. 표에 없는 필드·None 은 True (판단하지 않는다)."""
    b = FUNDAMENTAL_BOUNDS.get(field)
    if b is None or value is None:
        return True
    v = _num(value)
    if v is None:
        # 숫자로 읽히는데 유한하지 않다(NaN·inf) — 경계 안이라고 할 수 없다. 예전에는 _num 이
        # None 을 줘 '판단하지 않음(True)' 으로 통과했고 'nanx' 가 프롬프트에 실렸다.
        try:
            float(value)
        except (TypeError, ValueError):
            return True
        return False
    if b.lo is not None and (v <= b.lo if b.lo_open else v < b.lo):
        return False
    if b.hi is not None and (v >= b.hi if b.hi_open else v > b.hi):
        return False
    return True


def _bound_text(b: _Bound) -> str:
    lo = "" if b.lo is None else f"{b.lo:g}{'<' if b.lo_open else '≤'}"
    hi = "" if b.hi is None else f"{'<' if b.hi_open else '≤'}{b.hi:g}"
    return f"{lo}값{hi}"


def _sanitize_fundamentals(raw: dict, annual_data: Optional[dict] = None) -> list[dict]:
    """비현실적인 재무 값을 `None` 으로 바꾸고, 바꾼 것을 [{field,label,value,reason}] 로 돌려준다.

    `raw` 를 **제자리에서** 고친다 — 프롬프트 줄과 화면(`market_data`)이 같은 값을
    보게 하려는 것이다. 원래 값은 돌려주는 목록에만 남는다(로그·응답용, 프롬프트에는
    싣지 않는다 — 실으면 모델이 그 숫자를 인용한다).
    """
    dropped: list[dict] = []

    def _drop(field: str, reason: str) -> None:
        if raw.get(field) is None:
            return
        b = FUNDAMENTAL_BOUNDS.get(field)
        dropped.append({"field": field, "label": b.label if b else field,
                        "value": raw.get(field), "reason": reason})
        raw[field] = None

    for field, b in FUNDAMENTAL_BOUNDS.items():
        if field in raw and raw.get(field) is not None and not _in_bounds(field, raw[field]):
            _drop(field, "유한한 숫자가 아님 (NaN·inf)" if _num(raw[field]) is None
                  else f"허용 범위({_bound_text(b)}) 밖")

    # Forward P/E — Trailing(없으면 시총 ÷ 최근 연간 순이익)과 비교
    fwd = _num(raw.get("forwardPE"))
    if fwd is not None:
        ref = _num(raw.get("trailingPE"))
        ref_label = "Trailing P/E"
        if ref is None and annual_data and raw.get("currency") == raw.get("financialCurrency"):
            mcap = _num(raw.get("marketCap"))
            latest = max(annual_data) if annual_data else None
            ni = _num((annual_data.get(latest) or {}).get("net_income")) if latest else None
            if mcap and ni and ni > 0:
                ref, ref_label = mcap / ni, f"시가총액÷{latest}년 순이익"
        if ref is not None and ref > 0 and fwd < FORWARD_PE_MIN_RATIO * ref:
            _drop("forwardPE", f"{ref_label} 기준의 {FORWARD_PE_MIN_RATIO:g}배 미만 — "
                               "이익이 1년 새 3배 넘게 는다는 뜻이라 공급자 오류로 본다")

    lo52, hi52 = _num(raw.get("fiftyTwoWeekLow")), _num(raw.get("fiftyTwoWeekHigh"))
    if lo52 is not None and hi52 is not None and lo52 > hi52:
        _drop("fiftyTwoWeekLow", "52주 최저가 최고보다 높다")
        _drop("fiftyTwoWeekHigh", "52주 최저가 최고보다 높다")

    price = _num(raw.get("currentPrice"))
    if price:
        for f in ("targetMeanPrice", "targetHighPrice", "targetLowPrice"):
            t = _num(raw.get(f))
            if t is not None and not (price / TARGET_PRICE_MAX_RATIO <= t <= price * TARGET_PRICE_MAX_RATIO):
                _drop(f, f"현재가의 1/{TARGET_PRICE_MAX_RATIO:g}~{TARGET_PRICE_MAX_RATIO:g}배 밖")

    for d in dropped:
        logger.warning("재무 입력 제외 (%s %s=%r): %s", raw.get("ticker") or "?",
                       d["field"], d["value"], d["reason"])
    return dropped


def _dropped_block(dropped: list[dict]) -> list[str]:
    """프롬프트에 넣을 '확인 불가' 블록. 원래 값은 적지 않는다."""
    if not dropped:
        return []
    out = ["", "【확인 불가 항목 — 공급자 값이 비현실적이라 제외했습니다. 이 항목은 추정하거나 "
               "다른 값으로 대신하지 말고 '확인 불가' 로 적으세요】"]
    out += [f"  {d['label']}: 확인 불가 ({d['reason']})" for d in dropped]
    return out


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


def _kr_dividend_yield(ticker: str, t, price, disclosed_pct,
                       disclosed_ok: bool = False) -> "tuple[Optional[float], Optional[str]]":
    """한국 종목 리포트의 배당수익률(%)과 그 기준 — 종목 상세와 같은 출처·순서.

    최근 12개월 실지급 ÷ 현재가(`market_data.ttm_dividend_yield`, 종목 상세·실적/배당 탭과
    같은 함수) → 없으면 공시 배당수익률(Open DART 직전 사업보고서). 둘이 크게 어긋나면 None
    (`kr_valuation.reconcile_kr_dividend_yield`). 야후 `info.dividendYield` 는 쓰지 않는다 —
    특별배당을 ×4 로 연환산해 삼성전자가 10.28% 로 리포트에 실렸다 (QA 2026-11-30).

    배당 이력 조회가 **성공해서 비어 있고** 공시(`disclosed_ok`)도 배당 없음이면 무배당(0%)이다 —
    HLB·삼성바이오로직스·LG에너지솔루션이 '확인 불가' 로 나갔다. 조회 실패는 여전히 모름이다.
    """
    import pandas as pd
    from backend.services.kr_valuation import reconcile_kr_dividend_yield
    from backend.services.market_calendar import now_kst
    from backend.services.market_data import ttm_dividend_yield

    ttm, no_history = None, False
    divs = None
    if t is not None:
        try:
            divs = t.dividends
        except Exception as e:
            logger.warning("한국 배당 이력 조회 실패 (%s) — 공시 배당수익률로 대신한다: %s", ticker, e)
    if divs is not None:
        try:
            paid = pd.to_numeric(pd.Series(divs), errors="coerce").dropna()
            no_history = bool((paid <= 0).all())          # 빈 이력 포함 — 조회는 성공했다
            if not no_history:
                ttm = ttm_dividend_yield(divs, price, today=now_kst().date())
        except Exception as e:
            logger.warning("한국 배당수익률 계산 실패 (%s) — 공시 배당수익률로 대신한다: %s", ticker, e)
            no_history = False
    y = reconcile_kr_dividend_yield(ticker, ttm, disclosed_pct,
                                    no_payment_history=no_history, disclosed_ok=disclosed_ok)
    if y is None:
        return None, None
    if no_history and y == 0.0:
        return y, "무배당 — 배당 지급 이력 없음 · 전자공시 배당 없음"
    return y, ("최근 12개월 실지급 ÷ 현재가" if ttm is not None and y == ttm
               else "금융감독원 전자공시(Open DART), 직전 사업보고서 배당 기준")


def _annual_cagr_lines(annual_data: dict) -> list[str]:
    """연간 실적 표의 실제 수치로 계산한 연평균 성장률(CAGR) 줄. 표에 있는 실적에서 나온
    값이므로 [A] 다.

    모델에게 계산을 맡기면 [E] 를 붙이고(MSFT '2024~2026년 순이익 연복합 23.2% [E]'),
    기간 수도 틀렸다 (삼성 3개년 = 2구간인데 ^(1/3) 으로 76.1%, 실제 74.9%). 양 끝 값이
    둘 다 양수일 때만 계산한다 — 적자에서 흑자로 바뀐 CAGR 은 정의되지 않는다.
    """
    years = sorted(y for y in annual_data if str(y).isdigit())
    if len(years) < 2:
        return []
    first, last = years[0], years[-1]
    n = int(last) - int(first)
    if n <= 0:
        return []
    labels = (("total_revenue", "매출"), ("operating_income", "영업이익"), ("net_income", "순이익"))
    parts = []
    for key, label in labels:
        a = (annual_data.get(first) or {}).get(key)
        b = (annual_data.get(last) or {}).get(key)
        try:
            a, b = float(a), float(b)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(a) and math.isfinite(b) and a > 0 and b > 0):
            continue
        try:
            cagr = ((b / a) ** (1 / n) - 1) * 100
        except (OverflowError, ZeroDivisionError):
            continue
        if not math.isfinite(cagr):
            continue
        parts.append(f"{label} {cagr:+.1f}%")
    if not parts:
        return []
    return [f"  연평균 성장률 (CAGR, {first}→{last}년 {n}년간 · 위 실적에서 계산): "
            f"{' · '.join(parts)} [A] — 실적에서 나온 값이니 [A] 로 그대로 인용할 것"]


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
            # 한국 종목: 재무제표·P/E·PBR 은 공시(Open DART) + 공공데이터포털 시가총액, 야후 forwardPE·pegRatio 는
            # 버린다 (추정치 없음). 공시를 못 받으면 야후 값이 남고 출처는 yfinance 로 적힌다.
            from backend.services.kr_valuation import apply_kr_valuation
            info = apply_kr_valuation(ticker, info)
            if info.get("financialsSource") == "DART":
                src = "DART"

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
        dy_basis = None
        if ticker.upper().endswith((".KS", ".KQ")):
            # 종목 상세와 같은 출처 (12개월 실지급 → 공시). 야후 info.dividendYield 는
            # apply_kr_valuation 이 이미 버렸다 — 여기서도 읽지 않는다.
            raw_dict["dividendYield"], dy_basis = _kr_dividend_yield(
                ticker, t, raw_dict["currentPrice"], info.get("krDividendYield"),
                disclosed_ok=info.get("valuationSource") == "dart" and bool(info.get("valuationIsStock")))
            raw_dict["dividendYieldBasis"] = dy_basis
        if src == "DART":
            # 어느 재무제표·어느 기간인지 값과 함께 싣는다 — 연결/별도, TTM 이 실제로 TTM 인지.
            raw_dict.update({
                "fsDiv":           info.get("fsDiv"),
                "financialsAsOf":  info.get("valuationAsOf"),
                "growthQuarter":   info.get("growthQuarter"),
                "ttmBasis":        info.get("ttmBasis"),
                "fyYear":          info.get("fyYear"),
                "marketCapSource": info.get("marketCapSource"),
                "priceAsOf":       info.get("priceAsOf"),
            })
        if src == "FMP":
            raw_dict.update({
                "forwardEpsFiscalYear": info.get("forwardEpsFiscalYear"),
                "growthQuarter":        info.get("growthQuarter"),
                "gradeCounts":          info.get("gradeCounts"),
                "missing":              info.get("_missing") or [],
            })

        # 3개년 연간 실적 — FMP 는 위에서 같이 받았다 (income-statement annual 3),
        # 한국 공시는 최근 사업보고서의 당기·전기·전전기 (kr_valuation._annual, 순이익은 지배주주 귀속).
        annual_data: dict = dict(info.get("annual_data") or {}) if src in ("FMP", "DART") else {}
        try:
            fin = t.financials if t is not None and src != "DART" else None
            if fin is not None and not fin.empty:
                for col in list(fin.columns)[:3]:
                    year = str(col.year) if hasattr(col, "year") else str(col)[:4]
                    def _safe_get(row_name: str):
                        # 야후 재무제표의 빈 칸은 NaN 이다. NaN 은 참으로 읽혀 아래 포맷에서
                        # int 변환이 터지고, 데이터 블록 전체가 '수집 오류' 로 바뀐다 — 모름(None).
                        try:
                            v = float(fin.loc[row_name, col]) if row_name in fin.index else None
                        except Exception:
                            return None
                        return v if v is not None and v == v else None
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

        # 비현실적인 값은 여기서 걷어낸다 (Q-23). 아래 줄들은 None 이면 쓰지 않고,
        # 걷어낸 항목은 '확인 불가' 블록으로 이름과 이유만 남긴다.
        dropped = _sanitize_fundamentals(raw_dict, annual_data)
        if dropped:
            raw_dict["data_quality"] = dropped

        # 텍스트 포매팅
        lines = [f"【{company_name} ({ticker}) {src} 실제 데이터】  기준: {_as_of(market)}"]
        # 한국 공시: TTM 이 실제로 TTM 인지(직전 사업보고서가 없으면 직전 사업연도 값) 항목마다 적는다.
        ttm_lbl = "TTM"
        if src == "DART":
            if raw_dict.get("ttmBasis") == "FY" and raw_dict.get("fyYear"):
                ttm_lbl = f"FY{raw_dict['fyYear']} 사업보고서"
            fs_name = {"CFS": "연결재무제표", "OFS": "별도재무제표"}.get(raw_dict.get("fsDiv") or "", "재무제표")
            # 출처 이름은 화면(lib/dataSources.ts)·처리방침과 같은 문구다 (공공누리 4유형 출처 표시, 운영자 결정 2026-12-09).
            mc_src = {"datagokr": f"금융위원회(공공데이터포털), 전 영업일 기준 (기준일 {raw_dict.get('priceAsOf') or '?'}, "
                                  "실시간가가 있으면 보통주만 그 가격으로)",
                      "yfinance": "yfinance (금융위원회(공공데이터포털) 표를 받지 못함)"}.get(raw_dict.get("marketCapSource") or "", "확인 불가")
            lines.append(f"출처: 재무 = 금융감독원 전자공시(Open DART) {fs_name}, {raw_dict.get('financialsAsOf') or '?'} "
                         f"보고서까지 · 시가총액 = {mc_src} · 베타·52주·애널리스트 = yfinance")
        an = " (yfinance)" if src == "DART" else ""

        price = raw_dict["currentPrice"]
        if price:
            lines.append(f"현재주가: {_fmt_price(price, cur)} [A]")

        mktcap = raw_dict["marketCap"]
        if mktcap:
            lines.append(f"시가총액: {_fmt_amount(mktcap, cur)} [A]")

        if raw_dict["trailingPE"]:
            pe_basis = f" (시가총액 ÷ {ttm_lbl} 지배주주 순이익)" if src == "DART" else ""
            lines.append(f"Trailing P/E{pe_basis}: {float(raw_dict['trailingPE']):.1f}x [A]")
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
            elif src == "DART":
                lines.append(f"EPS ({ttm_lbl}, 보통주 기본주당이익): {_fmt_price(raw_dict['trailingEps'], cur)} [A]")
            else:
                lines.append(f"EPS (TTM): {_fmt_price(raw_dict['trailingEps'], cur)} [A]")
        if raw_dict["totalRevenue"]:
            # 매출은 재무제표 수치라 `financialCurrency` 다. `cur`(거래 통화)로
            # 적으면 TSMC 처럼 둘이 다른 종목에서 통화가 바뀐다 — 바로 아래
            # 연간 실적 블록은 이미 `fin_cur` 를 쓰고 통화까지 적어 둔다.
            # 같은 종목의 매출이 두 줄에서 다른 통화로 나가고 있었다.
            lines.append(f"연매출 ({ttm_lbl}): {_fmt_amount(raw_dict['totalRevenue'], fin_cur)} [A]")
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
            lines.append(f"매출총이익률 ({ttm_lbl}): {float(raw_dict['grossMargins'])*100:.1f}% [A]")
        if raw_dict["operatingMargins"] is not None:
            lines.append(f"영업이익률 ({ttm_lbl}): {float(raw_dict['operatingMargins'])*100:.1f}% [A]")
        if raw_dict["profitMargins"] is not None:
            lines.append(f"순이익률 ({ttm_lbl}): {float(raw_dict['profitMargins'])*100:.1f}% [A]")
        if raw_dict["beta"] is not None:
            lines.append(f"베타{an}: {float(raw_dict['beta']):.2f}")
        if raw_dict["fiftyTwoWeekHigh"]:
            lines.append(f"52주 최고{an}: {_fmt_price(raw_dict['fiftyTwoWeekHigh'], cur)}")
        if raw_dict["fiftyTwoWeekLow"]:
            lines.append(f"52주 최저{an}: {_fmt_price(raw_dict['fiftyTwoWeekLow'], cur)}")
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
            if dy_basis:
                # 한국: 종목 상세와 같은 출처. 기준을 적는다 — 실지급 12개월과 공시(직전
                # 사업보고서)는 뜻이 조금 다르다.
                lines.append(f"배당수익률 ({dy_basis}): {float(raw_dict['dividendYield']):.2f}% [A]")
            else:
                lines.append(f"배당수익률: {float(raw_dict['dividendYield']):.2f}%")
        elif ticker.upper().endswith((".KS", ".KQ")):
            # 줄을 빼기만 하면 모델이 기억이나 야후 기사로 채운다 (§2.3).
            lines.append("배당수익률: 확인 불가 (출처 없음 또는 출처 간 불일치) — 추정하지 말고 "
                         "확인 불가로 적을 것")
        if raw_dict["sector"]:
            lines.append(f"섹터: {raw_dict['sector']}")
        if raw_dict["industry"]:
            lines.append(f"산업: {raw_dict['industry']}")
        if raw_dict["exchange"]:
            lines.append(f"거래소: {raw_dict['exchange']}")
        if raw_dict["fullTimeEmployees"]:
            lines.append(f"직원수: {int(raw_dict['fullTimeEmployees']):,}명")
        if raw_dict["targetMeanPrice"]:
            lines.append(f"애널리스트 평균목표주가{an}: {_fmt_price(raw_dict['targetMeanPrice'], cur)} [E]")
        if raw_dict["targetHighPrice"]:
            lines.append(f"애널리스트 최고목표주가{an}: {_fmt_price(raw_dict['targetHighPrice'], cur)} [E]")
        if raw_dict["targetLowPrice"]:
            lines.append(f"애널리스트 최저목표주가{an}: {_fmt_price(raw_dict['targetLowPrice'], cur)} [E]")
        if raw_dict.get("gradeCounts"):
            # FMP 의 투자의견 **건수**다. 애널리스트 수로 적으면 AAPL 이 '112명' 이
            # 된다(yfinance 기준 40명 안팎). 세는 대상이 다르니 이름도 다르게 적는다.
            dist = " · ".join(f"{k} {v}" for k, v in raw_dict["gradeCounts"].items())
            lines.append(f"투자의견 분포 (FMP 집계 {raw_dict['numberOfAnalystOpinions']}건): {dist}")
        elif raw_dict["numberOfAnalystOpinions"]:
            lines.append(f"커버리지 애널리스트{an}: {raw_dict['numberOfAnalystOpinions']}명")
        if raw_dict["recommendationKey"]:
            lines.append(f"컨센서스 의견{an}: {str(raw_dict['recommendationKey']).upper()}")

        if annual_data:
            lines.append("")
            a_src = (f"{src} 사업보고서 · {'연결' if raw_dict.get('fsDiv') == 'CFS' else '별도'} · 순이익은 지배주주 귀속"
                     if src == "DART" else src)
            lines.append(f"【연간 실적 (최근 3개년, {a_src}) · 표기 통화 {fin_cur}】")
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
            lines += _annual_cagr_lines(annual_data)

        lines += _dropped_block(dropped)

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

    market_fallback = not etf_tickers
    if not etf_tickers:
        # 벤치마크가 없으면 그 시장의 대표 지수를 쓴다.
        # 한국 종목에 SPY 를 붙이면 통화·시장이 다른 것과 비교하게 된다.
        etf_tickers = ["SPY"] if market == "US" else ["^KS11"]

    lines.append("")
    if market_fallback:
        # 한국 산업의 벤치마크("KRX 조선")는 조회할 티커가 없어 시장 지수로 대신한다.
        # 그 사실을 적지 않으면 모델이 KOSPI 수익률을 그 산업의 벤치마크 성과로 쓴다 —
        # 조선 리포트가 KOSPI +40.7% 를 "조선 섹터" 벤치마크로 적었다 (Q-23).
        lines.append(f"【시장 전체 지수 1년 수익률 — '{benchmark_str}' 를 조회할 수 없어 대신 싣는다. "
                     "이 산업의 벤치마크 성과로 쓰지 말 것】")
    else:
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
                from backend.services.kr_valuation import apply_kr_valuation
                info = apply_kr_valuation(ct, yf.Ticker(ct).info)   # 한국 재무·P/E 는 공시(Open DART)
                sources.append("DART" if info.get("financialsSource") == "DART" else "yfinance")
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
                    # 예전에는 `pass` 였다 — 이름이 빠지면 모델이 코드로 회사를 지어낸다.
                    logger.warning("한국 커버리지 종목명 조회 실패 (%s) — 코드로 쓴다", ct, exc_info=True)

            # 종목 리포트와 같은 경계로 비현실적인 값을 거른다 (Q-23, FUNDAMENTAL_BOUNDS).
            unknown: list[str] = []
            for fld, val in (("currentPrice", price), ("marketCap", mktcap),
                             ("trailingPE", pe), ("revenueGrowth", rev_growth)):
                if val is not None and not _in_bounds(fld, val):
                    logger.warning("커버리지 입력 제외 (%s %s=%r)", ct, fld, val)
                    unknown.append(FUNDAMENTAL_BOUNDS[fld].label)
                    if fld == "currentPrice":
                        price = None
                    elif fld == "marketCap":
                        mktcap = None
                    elif fld == "trailingPE":
                        pe = None
                    else:
                        rev_growth = None

            parts = [f"  {ct} ({name})" if name and name != ct else f"  {ct}"]
            if price:
                parts.append(f"주가 {_fmt_price(price, cur)}")
            if mktcap:
                parts.append(f"시총 {_fmt_amount(mktcap, cur)}")
            if pe:
                parts.append(f"P/E {float(pe):.1f}x")
            if rev_growth is not None:
                parts.append(f"매출성장 {float(rev_growth)*100:.1f}%")
            if unknown:
                parts.append(f"확인 불가: {', '.join(unknown)} (공급자 값이 비현실적)")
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
{_HEADER_RULES_EQUITY}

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
| 시나리오 | 주당 적정가 |
| --- | --- |
| Bull | {price_ex} |
| Base | {price_ex} |
| Bear | {price_ex} |
[Bull·Bear 주당 적정가는 HEADER 의 Bull·Bear 목표주가와 같은 값, Base 는 그 사이 값]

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
{_HEADER_RULES_EQUITY}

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


def _decided_header_note(header: Optional[str]) -> str:
    """2단계 프롬프트에 붙이는 '1단계가 정한 HEADER'.

    두 단계는 같은 자료로 **따로** 쓴다. 예전에는 2단계가 1단계 결과를 못 봐서 X 의
    "최종 목표주가" 와 IX 의 적정가치가 HEADER 의 Bull/Bear 와 다른 값으로 나올 수
    있었다 (Q-23). HEADER 만 넘긴다 — 수백 토큰이고, 본문 전체를 넘길 이유는 없다.
    """
    if not header or not header.strip():
        return ""
    return ("\n앞 단계에서 확정한 HEADER 입니다. 투자의견·목표주가는 이 값을 그대로 따르고, "
            "이 블록은 다시 쓰지 마세요:\n```\n" + header.strip() + "\n```\n")


def _equity_prompt_part2(ticker: str, company_name: str, market: str = "US",
                         header: Optional[str] = None) -> str:
    """Haiku Phase-2: VI~X. `header` 는 1단계가 쓴 HEADER 본문 (있으면)."""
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
제목 줄 없이 `## VI.` 로 바로 시작하세요.
{_decided_header_note(header)}
## VI. 재무제표 & KPI 분석 (Financials)
[제공된 연간 실적 3개년 테이블 + 분기 실적 테이블 + 업종 KPI 6개]

## VII. 동종업체 비교 분석 (Peer Analysis)
[핵심 지표 비교 테이블 + 밸류에이션 멀티플 테이블]

## VIII. 리스크 요인 (Risk Factors)
[HIGH 2개 / MED 3개 / LOW 1개]

## IX. 적정주가 산출 (Valuation)
[DCF 가정 테이블 + 민감도 분석 5×5 테이블]
| 시나리오 | 주당 적정가 |
| --- | --- |
| Bull | {price_ex} |
| Base | {price_ex} |
| Bear | {price_ex} |
[Bull·Bear 주당 적정가는 HEADER 의 Bull·Bear 목표주가와 같은 값, Base 는 그 사이 값]

## X. 종합 결론 (Conclusion)
[결론 3~4문장]
**최종 투자의견: [BUY/HOLD/SELL] | 목표주가: {price_ex} (Bull) / {price_ex} (Bear)**
"""


# HEADER 작성 규칙 — 프롬프트 본문에 박는다 (시스템 프롬프트 규칙 8·10 과 같은 말).
# '핵심 지표' 카드(LensReport)와 사후 검사(`header_fields`)가 `라벨: 값` 줄을 읽는다.
# 산업 리포트가 HEADER 를 표로 써서 카드가 비었다 (Q-21, 2026-11-22 화면).
_HEADER_RULES_EQUITY = (
    "HEADER 규칙: 아래 형식 그대로 `라벨: 값` 한 줄씩 씁니다 (표·굵게·코드블록 없이). "
    "현재주가·시가총액은 위 시장 데이터의 값을 그대로 옮깁니다. "
    "**Bear 목표주가 < 현재주가 < Bull 목표주가** 여야 합니다 — 두 목표주가는 시나리오별 "
    "적정가치이고, 애널리스트 목표가를 그대로 옮긴 값이 아닙니다."
)
_HEADER_RULES_INDUSTRY = (
    "HEADER 규칙: 아래 형식 그대로 `라벨: 값` 한 줄씩 씁니다 (표·굵게·코드블록 없이). "
    "Bull 은 플러스(+), Bear 는 마이너스(−) 수익률입니다."
)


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
            # Q-22: 표·KPI 에서 bn 이 나왔고(₩437.7bn), 본문은 billion 을 억으로 옮겨
            # 10배 어긋났다(437.7억). 규칙을 표·HEADER 까지 명시하고 환산을 적어 둔다.
            "**원화 표기 (표·KPI·HEADER 포함 전부):** 큰 금액은 조·억·만 단위로만 씁니다 "
            "(예: ₩4,377억, ₩1.20조, ₩850만). B·bn·billion·M·mn·million·K 같은 영문 단위를 "
            "원화에 붙이지 마세요. 영문 자료의 '437.7 billion' 원은 ₩4,377억입니다 — "
            "billion 은 10억이지 억이 아닙니다. 주가는 원 단위 정수로 씁니다 (예: ₩71,900).\n"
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
{_HEADER_RULES_INDUSTRY}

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
{_HEADER_RULES_INDUSTRY}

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


def _industry_prompt_part2(meta: dict, market: str = "US",
                           header: Optional[str] = None) -> str:
    """Haiku Phase-2: VI~IX. `header` 는 1단계가 쓴 HEADER 본문 (있으면)."""
    from backend.services.markets import get_market
    spec = get_market(market)
    exchange_hint = "NYSE/NASDAQ" if market == "US" else "KOSPI/KOSDAQ"
    cur = spec.currency_symbol
    today = datetime.now().strftime("%Y년 %m월 %d일")
    return f"""{_market_stance(market)}
오늘은 {today}입니다. **{meta['name_kr']}** 산업 레포트의 **섹션 VI~IX만** 작성하세요.
아래 4개 블록을 모두 완성해야 합니다. 섹션 I~V는 이미 작성됐으므로 반복하지 마세요.
제목 줄 없이 `## VI.` 로 바로 시작하세요.
{_decided_header_note(header)}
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


# 2단계(VI~끝)는 재무표·동종비교·적정주가 민감도 표가 몰려 1단계보다 길다. 같은 한도를
# 쓰면 한국 기본 리포트의 X(결론)가 매번 잘려 수정 호출이 한 번씩 더 나갔다 (2026-11-23
# 실측, ISSUES Q-23). 잘린 뒤 다시 부르는 것(컨텍스트 재전송)보다 처음에 넉넉히 주는 쪽이 싸다.
_PHASE2_MULTIPLIER = 1.5


def _phase_tokens(model_tier: str, phase: int = 1) -> int:
    """단계당 최대 토큰. 모르는 등급은 기본값 — 조용히 더 큰 값으로 가지 않는다."""
    base = _PHASE_MAX_TOKENS.get(model_tier, _PHASE_MAX_TOKENS_BASIC)
    return round(base * _PHASE2_MULTIPLIER) if phase == 2 else base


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

    # 2) Perplexity 뉴스 — 실패(재시도 뒤에도)였는지 빈 결과였는지를 기록으로 가른다.
    _check()
    from backend.services import perplexity as _pplx
    with _pplx.tracking(should_cancel=should_cancel) as news_log:
        news_text = gather_equity_perplexity(ticker, company_name, market)
    news_unavailable = _pplx.evidence_missing(news_log)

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
    tokens = _phase_tokens(model_tier)
    p1 = _write(
        f"{context_deep}\n\n{_equity_prompt_part1(ticker, company_name, market)}",
        EQUITY_SYSTEM_PROMPT, max_tokens=tokens, should_cancel=should_cancel,
    )
    # 2단계에 1단계의 HEADER 를 넘긴다 — IX·X 의 목표주가가 HEADER 와 갈리지 않게 (Q-23).
    header1 = dict(section_list(p1 or "")).get("header")
    p2 = _write(
        f"{context_deep}\n\n{_equity_prompt_part2(ticker, company_name, market, header=header1)}",
        EQUITY_SYSTEM_PROMPT, max_tokens=_phase_tokens(model_tier, phase=2),
        should_cancel=should_cancel,
    )
    raw = p1.strip() + "\n\n" + p2.strip()

    # 규칙 검사 → 필요하면 한 번 고쳐 쓰기 → 남은 문제는 경고로 (Q-22·Q-23).
    _check()
    templates = _template_blocks(_equity_prompt_part1(ticker, company_name, market) + "\n"
                                 + _equity_prompt_part2(ticker, company_name, market))
    raw, warnings, repaired = _quality_pass(
        raw, kind="equity", market=market, facts=report_facts(raw_dict), templates=templates,
        repair=lambda prompt: _write(f"{context_deep}\n\n{prompt}", EQUITY_SYSTEM_PROMPT,
                                     max_tokens=tokens, should_cancel=should_cancel),
        label=f"equity {ticker} {market} {model_tier}",
    )
    if news_unavailable:
        logger.warning("종목 리포트 %s(%s, %s): 뉴스 검색 실패 %s — 근거 없음 경고를 붙여 낸다",
                       ticker, market, model_tier, news_log.failures)
        raw, warnings = _add_no_news_warning(raw, warnings)
    # 규칙 11 의 사후 점검 — 지시형·보유 전제 표현이 남았으면 경고만 (글은 그대로, 2026-12-07).
    from backend.services.ai_analysis import opinion_tone_pass
    opinion_tone_pass(raw, f"종목 리포트 {ticker}({market}, {model_tier})")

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
        # 규칙 검사 결과. 비어 있지 않으면 본문 끝에도 같은 문장이 경고 블록으로 있다.
        "quality_warnings": warnings,
        "quality_repaired": repaired,
        # 뉴스 검색이 재시도 뒤에도 실패해 뉴스 근거 없이 썼다 (빈 결과는 False).
        "news_unavailable": news_unavailable,
        # 공용 캐시 재사용 결과(`routers/reports._cached_shared_result`)와 같은 키를 둔다.
        "from_cache":   False,
        "cached_at":    None,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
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

    # 2) Perplexity 뉴스 — write_equity_report 와 같다.
    _check()
    from backend.services import perplexity as _pplx
    with _pplx.tracking(should_cancel=should_cancel) as news_log:
        news_text = gather_industry_perplexity(meta, market)
    news_unavailable = _pplx.evidence_missing(news_log)

    _check()

    from backend.services.perplexity import window_notice
    context = (
        f"【시장 실제 데이터 — {raw_dict.get('source') or 'yfinance'}】\n{yf_text}\n\n"
        f"【최신 뉴스·트렌드·규제 (Perplexity)】\n"
        # 요청 범위는 `gather_industry_perplexity` 의 "last 30 days".
        f"{window_notice('30일') + chr(10) + news_text if news_text else NO_NEWS_NOTICE}"
    )

    _write = _call_haiku if model_tier == "basic" else _call_sonnet
    tokens = _phase_tokens(model_tier)
    p1 = _write(
        f"{context}\n\n{_industry_prompt_part1(meta, market)}",
        INDUSTRY_SYSTEM_PROMPT, max_tokens=tokens, should_cancel=should_cancel,
    )
    header1 = dict(section_list(p1 or "")).get("header")
    p2 = _write(
        f"{context}\n\n{_industry_prompt_part2(meta, market, header=header1)}",
        INDUSTRY_SYSTEM_PROMPT, max_tokens=_phase_tokens(model_tier, phase=2),
        should_cancel=should_cancel,
    )
    raw = p1.strip() + "\n\n" + p2.strip()

    _check()
    templates = _template_blocks(_industry_prompt_part1(meta, market) + "\n"
                                 + _industry_prompt_part2(meta, market))
    raw, warnings, repaired = _quality_pass(
        raw, kind="industry", market=market, facts=None, templates=templates,
        repair=lambda prompt: _write(f"{context}\n\n{prompt}", INDUSTRY_SYSTEM_PROMPT,
                                     max_tokens=tokens, should_cancel=should_cancel),
        label=f"industry {industry_id} {market} {model_tier}",
    )
    if news_unavailable:
        logger.warning("산업 리포트 %s(%s, %s): 뉴스 검색 실패 %s — 근거 없음 경고를 붙여 낸다",
                       industry_id, market, model_tier, news_log.failures)
        raw, warnings = _add_no_news_warning(raw, warnings)
    # 규칙 11 의 사후 점검 — 지시형·보유 전제 표현이 남았으면 경고만 (글은 그대로, 2026-12-07).
    from backend.services.ai_analysis import opinion_tone_pass
    opinion_tone_pass(raw, f"산업 리포트 {industry_id}({market}, {model_tier})")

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
        "market":           market,
        "quality_warnings": warnings,
        "quality_repaired": repaired,
        "news_unavailable": news_unavailable,
        "from_cache":       False,
        "cached_at":        None,
        "generated_at":     datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# ── 공통 유틸 ────────────────────────────────────────────────────────────────────

_SECTION_HEAD_RE = re.compile(r"^(HEADER\b|[IVX]+\.\s)", re.IGNORECASE)
_HEADER_RE = re.compile(r"^HEADER\b", re.IGNORECASE)
_FRAGMENT_MAX = 40


def section_list(raw: str) -> list[tuple[str, str]]:
    """리포트 마크다운 → **순서 있는** [(키, 본문)].

    프론트 `lib/reportSections.ts::parseSectionList` 와 같은 규칙이다 (둘을 같이
    고친다 — tests/test_report_sections.py 가 같은 입력을 node 로 돌려 대조한다).

    예전 파서의 결함 (ISSUES Q-20·Q-21, 2026-11-22 화면):
    - 첫 `##` 앞의 제목 블록을 `header` 로 담았다. 그래서 모델이 쓴 진짜
      `## HEADER`(투자의견·목표가 표)가 "이미 내용이 있는 섹션" 으로 버려지고,
      '종목 핵심 지표' 카드에 `**기준일` 타일 하나만 나왔다.
    - 키를 소문자로 바꿨다 ("ii. executive summary", "재무제표 & kpi").
    - 순서를 dict 에만 담았다. jobs.result 가 JSONB 라 Postgres 가 키를 길이순으로
      다시 정렬해, 화면에 viii, vi, vii, ix … 순으로 나왔다.
    - 심층 등급은 두 번에 나눠 쓰는데, 두 번째 묶음 머리의 `# 회사명` ·
      `## 기업분석 보고서 (섹션 VI–X)` 가 섹션이 됐다.

    규칙: 첫 `##` 앞은 제목 블록이라 섹션이 아니다. 섹션 안의 `# ` 줄은 **제목
    블록의 `# ` 줄이 다시 나온 것만** 버린다 (본문의 `# 소제목` 은 남긴다).
    ``` 코드블록 안은 전부 본문이다. `## HEADER…` 는 키 `header`. 로마 숫자도
    HEADER 도 아닌 제목인데 본문이 짧으면(구분선 제외 40자 미만) 제목 조각으로
    보고 버린다. 같은 키가 또 나오면 본문을 잇는다.
    """
    out: dict[str, str] = {}
    titles: set[str] = set()
    cur: Optional[str] = None
    buf: list[str] = []
    fenced = False

    def _flush():
        if cur is None:
            return
        body = "\n".join(l for l in buf if l.strip() != "---").strip()
        if not _SECTION_HEAD_RE.match(cur) and len(body) < _FRAGMENT_MAX:
            return
        key = "header" if _HEADER_RE.match(cur) else cur.replace(" ", "_")
        out[key] = f"{out[key]}\n\n{body}".strip() if key in out else body

    for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            _flush()
            cur, buf = line[3:].strip(), []
        elif not fenced and line.startswith("# ") and (cur is None or line.strip() in titles):
            titles.add(line.strip())          # 제목 블록 · 두 번째 묶음의 같은 제목
        elif cur is not None:
            buf.append(line)
    _flush()
    return list(out.items())


def _parse_sections(raw: str) -> dict:
    """하위 호환용 dict (순서는 보장하지 않는다 — 화면은 `section_list` 를 쓴다)."""
    sections: dict = dict(section_list(raw))
    sections["_raw"] = raw
    return sections


# ── 리포트 규칙 검사 (ISSUES Q-22·Q-23 — 운영자 결정 2026-11-23) ─────────────────
#
# 운영자 결정: 사실 확인용 두 번째 LLM 패스는 하지 않는다. 대신 (1) 입력을 정리하고
# (`FUNDAMENTAL_BOUNDS`·`normalize_krw_amounts`) (2) 출력에 **기계적으로 잴 수 있는
# 규칙**만 건다. 첫 사용자 점검(2026-11-22)에서 실제로 나온 것들이다:
#
#   krw_unit          원화에 영문 단위 — SK하이닉스 "₩130.5bn", 조선 KPI 표 "₩437.7bn"
#                     (생성 직후 `_quality_pass` 가 그 자리에서 조·억·만으로 바꾼다 — 환산이
#                      정확하다. 검사는 그래도 남은 것과 옛 저장본을 잡는다.)
#   target_order      Bear 목표주가 ≥ 현재가 — AMD Bear $550(현재 $424), SK하이닉스 Bear +62%
#   missing_section   한국 종목 리포트에 "IX. 적정주가 산출" 이 없는데 목표주가를 제시
#   price/mcap        HEADER 의 현재주가·시가총액이 넘겨준 시세와 다름
#   valuation_mismatch IX 의 Bull/Bear 주당 적정가 ≠ HEADER 목표주가, Base 가 Bear~Bull 밖
#                     (삼성전자 HEADER Bull ₩520,000 vs IX ₩420,000 — `ix_fair_values` 머리말)
#
# 검사에 걸리면 **한 번만** 고쳐 쓰게 한다 — 문제가 된 섹션만, 최대
# `_REPAIR_MAX_SECTIONS` 개. 그보다 많이 깨졌으면 고쳐 쓰기가 아니라 재생성이라 비용
# 한도를 넘는다. 고친 뒤에도 남으면 결과의 `quality_warnings` 와 본문 끝 경고 블록으로
# **보이게** 내보낸다. 조용히 내보내지 않는다 (§2.3).
#
# 섹션 목록은 아래 표가 단일 출처다. 프롬프트 템플릿의 제목과 같은지는
# test_report_quality.py 가 잰다 — 템플릿 제목을 바꾸면 여기도 바꾼다.

EQUITY_SECTIONS: tuple[tuple[str, str], ...] = (
    ("HEADER", "HEADER"),
    ("II",   "II. 투자의견 요약 (Executive Summary)"),
    ("III",  "III. 기업 개요 (Company Overview)"),
    ("IV",   "IV. 시황·업종·산업 분석 (Top-down Analysis)"),
    ("V",    "V. 투자 근거 (Investment Points)"),
    ("VI",   "VI. 재무제표 & KPI 분석 (Financials)"),
    ("VII",  "VII. 동종업체 비교 분석 (Peer Analysis)"),
    ("VIII", "VIII. 리스크 요인 (Risk Factors)"),
    ("IX",   "IX. 적정주가 산출 (Valuation)"),
    ("X",    "X. 종합 결론 (Conclusion)"),
)
INDUSTRY_SECTIONS: tuple[tuple[str, str], ...] = (
    ("HEADER", "HEADER"),
    ("II",   "II. Executive Summary (투자요약)"),
    ("III",  "III. 현재 시황 & 산업 동향 (Market Context)"),
    ("IV",   "IV. 밸류체인 맵 & 수혜/소외 매트릭스"),
    ("V",    "V. 핵심 동인 분석 (Key Drivers)"),
    ("VI",   "VI. 산업 KPI 대시보드"),
    ("VII",  "VII. Bull/Bear 시나리오 & 종목 워치리스트"),
    ("VIII", "VIII. 리스크 요인 (Risk Factors)"),
    ("IX",   "IX. 투자 결론 (Conclusion)"),
)

# 본문 끝 경고 블록의 표지. 프론트가 이 문자열로 블록을 찾아 따로 그릴 수 있다.
QUALITY_WARNING_MARKER = "[자동 검사 경고]"

_REPAIR_MAX_SECTIONS = 4
_PRICE_TOLERANCE = 0.02      # HEADER 현재주가 ↔ 넘겨준 시세 (그대로 옮기라고 했으니 반올림만 허용)
_MCAP_TOLERANCE = 0.05       # 시가총액은 조·B 두 자리 반올림이 있다
_TARGET_TOLERANCE = 0.01     # 결론의 목표주가 ↔ HEADER
# IX 시나리오 주당 적정가 ↔ HEADER 목표주가. 결론(1%)보다 넓다 — IX 는 DCF 계산 결과라
# 끝자리를 안 다듬은 값($112.50)을 쓰고 HEADER 는 다듬은 값($112.00)을 쓴다 (KO 저장본).
_VALUATION_TOLERANCE = 0.02

_KR_UNIT_MULT = {"조": 1e12, "억": 1e8, "만": 1e4}
# 주가 자리에 오면 안 되는 단위 (1주 가격에 조·억·B 는 없다). 만은 드물지만 값으로는 읽힌다.
_BIG_UNITS = {"조", "억", "trillion", "billion", "million", "tn", "bn", "mn", "t", "b", "m"}


def _sections_for(kind: str) -> tuple[tuple[str, str], ...]:
    return EQUITY_SECTIONS if kind == "equity" else INDUSTRY_SECTIONS


def _roman(s: str) -> int:
    vals = {"I": 1, "V": 5, "X": 10}
    total, prev = 0, 0
    for ch in reversed(s.upper()):
        v = vals.get(ch, 0)
        total = total - v if v < prev else total + v
        prev = max(prev, v)
    return total


def _key_id(key_or_title: Optional[str]) -> Optional[str]:
    """섹션 키(`section_list`) 또는 제목 → 'HEADER' / 로마 숫자 / None."""
    if not key_or_title:
        return None
    t = key_or_title.strip()
    if re.match(r"^HEADER\b", t, re.IGNORECASE):
        return "HEADER"
    m = re.match(r"^([IVX]+)\.", t, re.IGNORECASE)
    return m.group(1).upper() if m else None


def _order_of(sid: str) -> int:
    return 0 if sid == "HEADER" else _roman(sid)


# ── HEADER 읽기 ─────────────────────────────────────────────────────────────────

def _header_key(label: str) -> Optional[str]:
    k = re.sub(r"\s+", "", label).lower()
    if "bull" in k:
        return "bull"
    if "bear" in k:
        return "bear"
    if k.startswith(("현재주가", "현재가")):
        return "price"
    if k.startswith(("시가총액", "시총")):
        return "mcap"
    if k in ("투자의견", "의견"):
        return "opinion"
    if k.startswith("12m") or "12개월" in k:
        return "ret12m"
    return None


def header_fields(header: str) -> dict[str, str]:
    """HEADER 본문 → {'opinion','price','mcap','bull','bear','ret12m': 값 문자열}.

    모델이 실제로 쓴 모양을 전부 받는다 — `라벨: 값` · `**라벨:** 값` · `**라벨**: 값` ·
    `- 라벨: 값` · 표 `| **라벨** | 값 |` · 코드펜스 안의 `라벨:     값`.
    (프론트 `headerMetrics` 는 콜론 줄만 읽는다. 프롬프트가 콜론 줄로 쓰게 한다.)
    같은 키가 두 번 나오면 첫 값을 쓴다.
    """
    out: dict[str, str] = {}
    for line in (header or "").replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if not s or s.startswith("```") or re.fullmatch(r"[|:\-\s]+", s):
            continue
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len(cells) < 2:
                continue
            label, value = cells[0], cells[1]
        else:
            m = re.match(r"^[-*•\s]*(.+?)\s*[:：]\s*(.*)$", s)
            if not m:
                continue
            label, value = m.group(1), m.group(2)
        label = label.replace("*", "").strip().strip("-•").strip()
        value = value.replace("*", "").strip()
        key = _header_key(label) if label else None
        if key and value and key not in out:
            out[key] = value
    return out


class _Money(NamedTuple):
    value: float
    currency: Optional[str]      # 'KRW' | 'USD' | None
    unit: Optional[str]          # '조' · 'B' · 'bn' … 붙은 단위 (없으면 None)


def parse_money(text: Optional[str]) -> Optional[_Money]:
    """'₩1,443,000 [A]' · '$4.20T' · '₩1,026.08조' · '₩1조 2,000억' · '1,443,000원' → _Money.

    통화 기호가 붙은 첫 숫자를 우선한다 ("2026-10-13 기준 ₩1,443,000" 의 2026 을
    주가로 읽지 않게). 없으면 첫 숫자.
    """
    if not text:
        return None
    s = text.replace("−", "-").replace("–", "-")
    m = (re.search(r"(?P<sign0>-)?\s?(?P<cur>₩|\$)\s?(?P<sign>-)?\s?(?P<num>\d[\d,]*(?:\.\d+)?)", s)
         or re.search(r"(?P<sign>-)?\s?(?P<num>\d[\d,]*(?:\.\d+)?)", s))
    if not m:
        return None
    try:
        v = float(m.group("num").replace(",", ""))
    except ValueError:
        return None
    rest = s[m.end():]
    unit: Optional[str] = None
    km = re.match(r"\s?(조|억|만)", rest)
    if km:
        unit = km.group(1)
        v *= _KR_UNIT_MULT[unit]
        rest = rest[km.end():]
        while True:                                   # 복합 표기: 1조 2,000억
            cm = re.match(r"\s?(\d[\d,]*(?:\.\d+)?)\s?(억|만)", rest)
            if not cm:
                break
            v += float(cm.group(1).replace(",", "")) * _KR_UNIT_MULT[cm.group(2)]
            rest = rest[cm.end():]
    else:
        em = re.match(r"\s?(trillion|billion|million|thousand|tn|bn|mn)(?![A-Za-z])|([TBMK])(?![A-Za-z])",
                      rest, re.IGNORECASE)
        if em:
            unit = em.group(1) or em.group(2)
            v *= _EN_UNIT_MULT[unit.lower()]
    if m.groupdict().get("sign") or m.groupdict().get("sign0"):
        v = -v
    cur_sym = m.groupdict().get("cur")
    if cur_sym == "₩" or (cur_sym is None and ("₩" in s or "원" in s or "KRW" in s)):
        currency = "KRW"
    elif cur_sym == "$" or (cur_sym is None and ("$" in s or "USD" in s)):
        currency = "USD"
    else:
        currency = None
    return _Money(v, currency, unit)


def parse_pct(text: Optional[str]) -> Optional[float]:
    """'+72%' · '−31% [E]' · '+20~30%' → 첫 퍼센트 값 (부호 포함)."""
    if not text:
        return None
    m = re.search(r"([+\-−–])?\s?(\d+(?:\.\d+)?)\s?%", text)
    if not m:
        return None
    v = float(m.group(2))
    return -v if m.group(1) in ("-", "−", "–") else v


# ── IX 주당 적정가 읽기 (Q-23 나머지) ────────────────────────────────────────────
#
# HEADER 는 Bull/Bear 목표주가 둘만 적는다 (Base 칸이 없다 — 템플릿 그대로). 그래서 IX 와는
#   IX Bull ↔ HEADER Bull · IX Bear ↔ HEADER Bear  같은 값 (±_VALUATION_TOLERANCE)
#   IX Base (시나리오가 없으면 하나만 낸 'DCF 적정주가')  HEADER Bear~Bull 사이
# 를 잰다. 읽는 모양은 dev DB 저장본(2026-08~11 종목 리포트 30여 건)에서 실제로 나온 것들이다:
#   표, 열이 시나리오   | 가정 항목 | 기본(Base) | 낙관(Bull) | 보수(Bear) | + '**DCF 적정주가**' 행 (KO)
#   표, 행이 시나리오   | 시나리오 | … | 주당 적정가 | · '목표주가 ($/주)' · 'DCF 가치' (삼성전자·CAT·COHR)
#   줄                  > **Bull 시나리오** (WACC 8.0%, g 3.5%): 적정주가 **$164 [E]** (GDDY)
#   하나만              DCF 기반 적정주가 = ₩627.26조 ÷ 706백만주 = ₩888,644원 (SK하이닉스)
# 저장본의 실제 불일치: 삼성전자 HEADER Bull ₩520,000 vs IX ₩420,000, SK하이닉스 HEADER
# Bear ₩1,200,000 vs IX 'DCF 목표주가' ₩582,700, ORCL Bull $260 vs IX $280.
# 못 읽는 모양(시나리오마다 따로 나눈 표 등)은 검사를 건너뛴다 — 틀렸다고 하지 않는다.

class _Price(NamedTuple):
    lo: float
    hi: float                    # 범위('₩180,000~200,000')가 아니면 lo 와 같다
    currency: Optional[str]      # 'KRW' | 'USD' | None


_SCENARIO_RES: tuple[tuple[str, "re.Pattern"], ...] = (
    ("bull", re.compile(r"bull|낙관|강세|upside|optimis", re.IGNORECASE)),
    ("bear", re.compile(r"bear|비관|약세|보수|downside|conservative|pessimis", re.IGNORECASE)),
    ("base", re.compile(r"base|베이스|기본|기준|중립|중앙|중심", re.IGNORECASE)),
)
_SCENARIO_NAMES = {"bull": "Bull", "bear": "Bear", "base": "기준(Base)"}
# 1주 적정가를 가리키는 말. 0순위(목표주가)가 있으면 그것을 쓴다 — 같은 표에 '주당 가치'
# 와 '목표주가' 열이 같이 있었다 (ANET: $210.2 vs $155.00, HEADER 와 비교할 값은 목표주가).
_FAIR_KEYS: tuple["re.Pattern", ...] = (
    re.compile(r"목표\s?주가|목표가", re.IGNORECASE),
    re.compile(r"적정\s?주가|적정가|적정\s?가치|주당|지분당|내재\s?가치|DCF\s?가치|산출\s?주가|[$₩원]\s?/\s?주",
               re.IGNORECASE),
)
# 1주 적정가가 아닌데 같은 말을 품는 것 — 애널리스트 목표가, 현재가, EPS 같은 주당 지표.
_FAIR_EXCLUDE = re.compile(r"애널리스트|컨센서스|consensus|analyst|현재|상승\s?여력|괴리|upside\s?%|"
                           r"EPS|BPS|DPS|주당\s?순이익|주당\s?배당|주당\s?순자산|발행\s?주식", re.IGNORECASE)
_BASE_QUALIFIER = re.compile(r"DCF|기준|기본|base|중앙|중심", re.IGNORECASE)
_PNUM = r"\d[\d,]*(?:\.\d+)?"
_PRICE_RE = re.compile(r"(?P<cur>[₩$])\s?(?P<num>" + _PNUM + r")|(?<![\d.,])(?P<num2>" + _PNUM + r")\s?원")
_UNIT_AT = re.compile(r"\s?(?:(?P<kr>조|억|만)|(?P<en>trillion|billion|million|tn|bn|mn|[TBM])(?![A-Za-z]))",
                      re.IGNORECASE)
_RANGE_AT = re.compile(r"\s?~\s?[₩$]?\s?(?P<num>" + _PNUM + r")")
# 대시 범위 '$438–$512' · '₩180,000—200,000' · '$438-512'. ASCII '-' 는 띄어 쓰지 않은 것만 —
# '$280 - $150 = $130' 은 뺄셈이다. 대시 범위는 오름차순이어야 범위로 친다 (내림차순이면 뺄셈).
# 뒤에 %·연도(2026E·2027년)·배수(22x)가 붙은 수는 범위의 끝이 아니다. B·조 같은 총액 단위는
# 범위로 읽은 뒤 `_unit_at` 이 총액으로 뺀다 ('$1.5–2.0B').
_DASH_RANGE_AT = re.compile(r"(?:\s?[–—]\s?|-)[₩$]?\s?(?P<num>" + _PNUM + r")"
                            r"(?![\d.,]|\s?(?:%|년|배|×|[xEAF](?![A-Za-z])))")
# 열 머리·행 라벨의 단위. 총액 단위(조원·억원·$B·백만)면 1주 가격 칸이 아니다 — 'DCF 가치 (조원)'
# 열의 350.2 를 ₩350 으로 읽었다. 만원·천원은 1주 가격의 배수다.
_HEAD_TOTAL = re.compile(
    r"(?:조|억|십억|백만|천만)\s?원"
    r"|(?:[$₩]|US\$|USD|KRW)\s?(?:tn|bn|mn|trillion|billion|million|[TBM])(?![A-Za-z])"
    r"|[(（\[]\s?(?:tn|bn|mn|trillion|billion|million|[TBM]|조|억|십억|백만)\s?[)）\]]"
    r"|(?<![A-Za-z])(?:trillions?|billions?|millions?)(?![A-Za-z])", re.IGNORECASE)


def _unit_at(s: str, pos: int) -> tuple[Optional[float], int]:
    """s[pos:] 이 단위로 시작하면 (배수 또는 총액이면 None, 끝 위치). 단위가 없으면 (1.0, pos).

    조·억·B 처럼 1주 가격에 오지 않는 단위가 붙으면 총액(지분가치·EV)이라 None.
    """
    um = _UNIT_AT.match(s, pos)
    if not um:
        return 1.0, pos
    if um.group("kr") == "만":
        return 1e4, um.end()
    return None, um.end()


_YEAR_NUM = re.compile(r"(?:19|20)\d{2}")


# 연도 뒤에 흔히 오는 말 — '2027 FCF 기준' · '2030 터미널 가정' · '2027 회계연도' · 'FY' · '2027e'.
_YEAR_CONTEXT = re.compile(r"\s*(?:FCF|FY|기준|회계|연도|터미널|terminal|fiscal|year|e(?![A-Za-z]))",
                           re.IGNORECASE)


def _looks_like_year_not_price(lo: float, hi_text: Optional[str], after: str = "") -> bool:
    """대시 뒤의 수(`hi_text`, 그 뒤 글자 `after`)가 가격이 아니라 연도로 보이면 True.

    '$164 — 2027 FCF 기준' · '$164-2027 회계연도' 를 $164~$2,027 로 읽으면 HEADER Bull $500 이
    그 안에 들어가 진짜 불일치가 숨는다. 연도로 보는 것은 통화 표지·천 단위 쉼표 없는 19xx·20xx
    이면서 ① 뒤에 연도 문맥(`_YEAR_CONTEXT`)이 오거나 ② 앞 가격의 3배를 넘을 때뿐이다 —
    '$1,200–2000' · '$1250–1950' · '₩1,330–2026' 은 범위다(1.5배 기준은 이것들을 한 값으로 읽었다).
    끝 값 뒤에 단위(B·억·만…)가 붙으면 금액이다 — 연도 판정보다 먼저 본다('$1200–2000B' 는 총액).
    """
    t = (hi_text or "").strip()
    if not _YEAR_NUM.fullmatch(t):
        return False
    if _unit_at(after, 0)[0] != 1.0:
        return False
    if _YEAR_CONTEXT.match(after):
        return True
    return float(t) > lo * 3


def _dash_range_ok(lo: float, dm: "re.Match") -> bool:
    """`_DASH_RANGE_AT` 이 잡은 끝 값을 범위의 끝으로 믿을 수 있는가 — 오름차순이고, 통화 표지
    없는 연도가 아니어야 한다 (`_looks_like_year_not_price`)."""
    num = dm.group("num")
    hi = float(num.replace(",", ""))
    if hi <= lo:
        return False                                          # 내림차순이면 뺄셈
    has_cur = bool(re.search(r"[₩$]", dm.group(0)[:dm.start("num") - dm.start()]))
    return has_cur or not _looks_like_year_not_price(lo, num, dm.string[dm.end():])


def _head_scale(cell: Optional[str]) -> Optional[float]:
    """열 머리·행 라벨의 단위 → 숫자만 적힌 칸에 곱할 배수. 총액 단위(조원·$B…)면 None."""
    t = (cell or "").replace("*", "")
    if _HEAD_TOTAL.search(t):
        return None
    if re.search(r"만\s?원", t):
        return 1e4
    if re.search(r"천\s?원", t):
        return 1e3
    return 1.0


def _prices_in(text: Optional[str], default_cur: Optional[str] = None,
               default_scale: float = 1.0) -> list[_Price]:
    """셀·줄 안의 1주 가격 (앞에서부터). 통화 표지(₩·$·원)가 있는 것만 읽는다 — 'WACC 7.5%'·
    '2026E' 를 가격으로 읽지 않게. 셀 전체가 숫자 하나뿐이면 열 머리의 통화(`default_cur`)와
    배수(`default_scale`, '(만원)' 이면 1만)를 쓴다.
    조·억·B 가 붙은 총액은 뺀다 ('₩627.26조 ÷ 706백만주 = ₩888,644원' → ₩888,644)."""
    s = (text or "").replace("*", "").replace("−", "-").replace("—", "–").replace("～", "~")
    out: list[_Price] = []
    for m in _PRICE_RE.finditer(s):
        num = m.group("num") or m.group("num2")
        try:
            lo = float(num.replace(",", ""))
        except ValueError:
            continue
        mult, end = _unit_at(s, m.end()) if m.group("num") else (1.0, m.end())
        hi = lo
        rm = _RANGE_AT.match(s, end) if mult is not None else None
        if rm is None and mult is not None:
            dm = _DASH_RANGE_AT.match(s, end)
            if dm and _dash_range_ok(lo, dm):
                rm = dm
        if rm:
            try:
                hi = float(rm.group("num").replace(",", ""))
            except ValueError:
                hi = lo
            hmult, _ = _unit_at(s, rm.end())
            if hmult is None:
                mult = None                                   # '₩55~65조' — 총액 범위
            elif mult == 1.0 and hmult != 1.0:
                mult = hmult                                  # '₩2,000~2,500만'
        if mult is None:
            continue
        cur = "USD" if m.group("cur") == "$" else "KRW"
        lo, hi = lo * mult, hi * mult
        out.append(_Price(min(lo, hi), max(lo, hi), cur))
    if not out and default_cur:
        bare = re.fullmatch(r"\s*(" + _PNUM + r")(?:\s?(~|[–-])\s?(" + _PNUM + r"))?\s*(?:\[[AE]\])?\s*", s)
        if bare:
            lo = float(bare.group(1).replace(",", ""))
            hi = float(bare.group(3).replace(",", "")) if bare.group(3) else lo
            if bare.group(2) in ("–", "-") and (hi <= lo or _looks_like_year_not_price(lo, bare.group(3),
                                                                                      s[bare.end(3):])):
                return out                                    # '520-140' · '164–2027' 은 범위가 아니다
            lo, hi = lo * default_scale, hi * default_scale
            out.append(_Price(min(lo, hi), max(lo, hi), default_cur))
    return out


def _scenario_of(cell: Optional[str]) -> Optional[str]:
    """'**Bull Case [E]**' · '보수적 (Bear)' · '기준 시나리오' → 'bull'|'bear'|'base'. 둘 이상이면 None."""
    t = re.sub(r"[*_`]", "", cell or "").strip()
    if not t or len(t) > 40:
        return None
    hits = {k for k, rx in _SCENARIO_RES if rx.search(t)}
    return hits.pop() if len(hits) == 1 else None


def _fair_rank(label: Optional[str]) -> Optional[int]:
    """1주 적정가를 가리키는 라벨이면 순위(0 이 우선), 아니면 None."""
    t = (label or "").replace("*", "")
    if not t or _FAIR_EXCLUDE.search(t):
        return None
    return next((i for i, rx in enumerate(_FAIR_KEYS) if rx.search(t)), None)


def _header_currency(cell: str) -> Optional[str]:
    if "$" in cell or "USD" in cell:
        return "USD"
    if "₩" in cell or "원" in cell or "KRW" in cell:
        return "KRW"
    return None


def _md_tables(body: str) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    cur: list[list[str]] = []
    for ln in (body or "").split("\n"):
        s = ln.strip()
        if s.startswith("|"):
            if not re.fullmatch(r"[\s:|\-]+", s):          # 구분선은 건너뛴다
                cur.append([c.strip() for c in s.strip("|").split("|")])
            continue
        if cur:
            tables.append(cur)
            cur = []
    if cur:
        tables.append(cur)
    return tables


def _table_scenarios(table: list[list[str]]) -> dict[str, _Price]:
    """시나리오 표 하나 → {시나리오: 주당 적정가}. 시나리오가 둘 이상 읽혀야 시나리오 표로 친다."""
    return _table_read(table)[0]


# 요약 표의 값 열 머리 — 템플릿의 '| 시나리오 | 주당 적정가 |' 와 그 변형 ('적정주가'·'목표주가').
# 'DCF 가치'·'주당 가치' 처럼 계산 중간값을 가리키는 말은 여기 없다.
# '최종 적정가' · '적정가' · '목표 주가' 도 요약 표다. '적정 가치' 는 계산 중간값이라 뺀다.
_SUMMARY_KEY = re.compile(r"주당\s?적정\s?가|적정\s?주가|적정\s?가(?!\s?치)|목표\s?주가|목표가", re.IGNORECASE)
# 시나리오별 '기여분' 열('확률가중 목표주가 기여')은 최종 적정가가 아니다 — 요약 표 뒤에 와도 이기지 않게.
_SUMMARY_KEY_NOT = re.compile(r"기여|contribution", re.IGNORECASE)
_SUMMARY_FINAL = re.compile(r"최종|종합|final|blended", re.IGNORECASE)
# 요약 표의 첫 열 머리. '| 방법 | … | 목표주가 |' 멀티플 표의 'Forward P/E (보수)' 행도 시나리오로
# 읽히므로(저장본 68) 첫 열이 시나리오라고 적힌 표만 요약 표로 친다.
_SUMMARY_HEAD = re.compile(r"시나리오|scenario|case|케이스", re.IGNORECASE)
# 첫 열 머리가 '구분'(HEADER 표의 하우스 스타일)이거나 비어 있으면 행 라벨과 다른 열 머리를 직접
# 본다 — 밸류에이션 방법 이름이 붙은 행('Forward P/E (보수)' · 'PEG (기준)')이나 열('적용 P/E' —
# 요약 표 뒤의 '| 구분 | 2027E EPS | 적용 P/E | 적정주가 |' 교차 검증 표)이 있으면 멀티플 표다.
# 약어는 대문자 그대로 · 낱말 경계로만 — 'Severe'·'Revenue'(EV) · 'Expected'(PE) · 'Upside'(PS) ·
# 'Super'(PER) · 'Prime'(RIM) 을 방법 이름으로 읽었다.
_METHOD_ROW = re.compile(
    r"(?<![A-Za-z])(?:P/?E|PER|PBR|P/?B|PSR|P/?S|EV|EBITDA|PEG|DCF|DDM|RIM|SOTP)(?![A-Za-z])"
    r"|멀티플|배수|(?i:(?<![A-Za-z])multiples?(?![A-Za-z]))")


def _summary_strength(head: list[str], idx: int, row_labels: list[str]) -> int:
    """요약 표로서의 확실성 — 2: 첫 머리가 '시나리오' 라고 적혀 있다, 1: '구분'·빈 머리이고
    방법 이름 행·열이 없다, 0: 요약 표가 아니다. `ix_fair_values` 는 높은 쪽을 먼저 쓴다."""
    h = re.sub(r"[*_`]", "", head[0] or "").strip()
    if _SUMMARY_HEAD.search(h):
        return 2
    if h in ("", "구분"):
        others = [c for i, c in enumerate(head) if i not in (0, idx)]
        if any(_METHOD_ROW.search(c or "") for c in others + list(row_labels)):
            return 0
        return 1
    return 0


def _table_read(table: list[list[str]]) -> tuple[dict[str, _Price], bool]:
    """(시나리오별 주당 적정가, 요약 표인가). 요약 표 = 행이 시나리오이고 첫 열 머리가
    `_SUMMARY_HEAD`, 값 열 머리가 `_SUMMARY_KEY` 인 표 — IX 템플릿이 끝에 두는
    '| 시나리오 | 주당 적정가 |' 모양."""
    vals, strength = _table_read_ex(table)
    return vals, strength > 0


def _table_read_ex(table: list[list[str]]) -> tuple[dict[str, _Price], int]:
    """`_table_read` 와 같되 요약 표의 확실성(`_summary_strength`, 0~2)을 준다."""
    if len(table) < 2:
        return {}, 0
    head = table[0]
    found: dict[str, _Price] = {}
    # (가) 열이 시나리오 — 적정가 라벨이 붙은 행을 읽는다. 총액 단위 행('DCF 가치 (조원)')은 뺀다.
    cols: dict[str, int] = {}
    for idx, cell in enumerate(head[1:], start=1):
        sc = _scenario_of(cell)
        if sc and sc not in cols:
            cols[sc] = idx
    if len(cols) >= 2:
        rows = [(r, row) for row in table[1:] if row and _head_scale(row[0]) is not None
                for r in [_fair_rank(row[0])] if r is not None]
        if rows:
            best = min(r for r, _ in rows)
            row = [row for r, row in rows if r == best][-1]       # 같은 순위면 마지막 행 (결과 행)
            for sc, idx in cols.items():
                col_scale = _head_scale(head[idx])
                if idx < len(row) and col_scale is not None:
                    ps = _prices_in(row[idx], _header_currency(head[idx]) or _header_currency(row[0]),
                                    col_scale * _head_scale(row[0]))
                    if ps:
                        found[sc] = ps[0]
            # '| 구분 | Bear | Base | Bull |' + '최종 목표주가' 행 — 열이 시나리오인 최종 요약 표.
            # '최종·종합' 이 붙은 행만 — DCF 가정 표의 'DCF 적정주가' 행은 계산 중간값이다.
            label = (row[0] or "").replace("*", "")
            final = bool(len(found) >= 2 and _SUMMARY_KEY.search(label) and _SUMMARY_FINAL.search(label)
                         and not _SUMMARY_KEY_NOT.search(label))
            return found, (2 if final else 0)                 # '최종 목표주가' 라고 적힌 행
        return found, 0
    # (나) 행이 시나리오 — 적정가 라벨이 붙은 열을 읽는다. 총액 단위 열('DCF 가치 (조원)')은 뺀다.
    vcols = [(r, idx) for idx, cell in enumerate(head[1:], start=1)
             if _head_scale(cell) is not None
             for r in [_fair_rank(cell)] if r is not None]
    srows = [(sc, row) for row in table[1:] if row for sc in [_scenario_of(row[0])] if sc]
    if not vcols or len({sc for sc, _ in srows}) < 2:
        return {}, 0
    best = min(r for r, _ in vcols)
    # 같은 순위면 마지막 열 — AAPB 표의 'AAPL 목표가' · 'AAPB 추정 목표가' 에서 이 종목 값은 뒤쪽이다.
    idx = [i for r, i in vcols if r == best][-1]
    for sc, row in srows:
        if sc in found or idx >= len(row):
            continue
        ps = _prices_in(row[idx], _header_currency(head[idx]), _head_scale(head[idx]))
        if ps:
            found[sc] = ps[0]
    if len(found) < 2:
        return {}, 0
    vhead = head[idx]
    if not (_SUMMARY_KEY.search(vhead) and not _SUMMARY_KEY_NOT.search(vhead)):
        return found, 0
    return found, _summary_strength(head, idx, [row[0] for _, row in srows])


def _strip_line_marks(ln: str) -> str:
    return re.sub(r"^[\s>#\-*•·]+", "", ln).replace("*", "").strip()


def _first_price_after_key(t: str) -> Optional[_Price]:
    """줄에서 적정가 라벨(애널리스트·현재가 따위가 앞에 붙지 않은 것) 다음의 첫 1주 가격."""
    for rx in _FAIR_KEYS:
        for km in rx.finditer(t):
            if _FAIR_EXCLUDE.search(t[max(0, km.start() - 12):km.end() + 4]):
                continue
            ps = _prices_in(t[km.end():])
            if ps:
                return ps[0]
    return None


def _line_scenario(ln: str) -> Optional[tuple[str, _Price]]:
    """'Bull 시나리오 (WACC 8.0%, g 3.5%): 적정주가 $164' · 'Bull 가정 (₩420,000):' ·
    'Bull Case ($468.50): …' · 'Bull 시나리오 (…): $1,078' → (시나리오, 가격). 줄이 시나리오
    이름으로 **시작**해야 한다 — 문장 중간의 'Bull' 은 읽지 않는다."""
    t = _strip_line_marks(ln)
    lm = re.match(r"([^:：(（]{1,30})", t)
    if not lm:
        return None
    sc = _scenario_of(lm.group(1))
    if not sc:
        return None
    rest = t[lm.end():]
    if re.search(r"EPS|주당\s?순이익|애널리스트|컨센서스", rest[:40], re.IGNORECASE):
        return None
    p = _first_price_after_key(rest)
    if p is None:
        pm = re.match(r"\s?[(（]([^)）]*)[)）]", rest)          # 'Bull 가정 (₩420,000)'
        if pm and re.match(r"\s?[₩$]", pm.group(1)):
            ps = _prices_in(pm.group(1))
            p = ps[0] if ps else None
    if p is None:
        # '…(WACC …): $1,078' · '…(WACC 6.5%, TGR 3.0%) → $125.0'
        cm = re.match(r"(?:\s?[(（][^)）]*[)）])?\s?[:：→]\s?([₩$].*)$", rest)
        if cm:
            ps = _prices_in(cm.group(1))
            p = ps[0] if ps else None
    return (sc, p) if p else None


def ix_fair_values(body: Optional[str]) -> dict[str, _Price]:
    """IX 본문 → {'bull'|'base'|'bear': 주당 적정가}. 읽은 것만 담는다 (못 읽으면 빈 dict).

    시나리오 표가 있으면 표 하나만 쓴다 — 요약 표('| 시나리오 | 주당 적정가 |', `_table_read`)가
    있으면 그 가운데 **마지막** 것, 없으면 처음 읽힌 표. 템플릿은 DCF 가정 표(열이 Bear/Base/Bull)
    를 앞에, 최종 요약 표를 끝에 둔다 — 앞의 DCF 값(가중 전)을 HEADER 와 비교하면 맞게 적은
    리포트를 틀렸다고 하고, 고쳐 쓰기가 DCF 표를 HEADER 값에 억지로 맞추게 된다.
    없으면 시나리오 이름으로 시작하는 줄을 읽는다. 그래도 Base 가 없으면
    'DCF/기준/Base … 적정주가' 하나만 낸 값을 Base 로 본다.
    """
    if not body:
        return {}
    found: dict[str, _Price] = {}
    first: dict[str, _Price] = {}
    best = 0
    for table in _md_tables(body):
        vals, strength = _table_read_ex(table)
        if strength and strength >= best:
            # 요약 표는 마지막 것 — 다만 '시나리오' 라고 적힌 표(2)가 '구분' 표(1)보다 먼저다.
            found, best = vals, strength
        elif vals and not first:
            first = vals
    found = found or first
    if not found:
        for ln in body.split("\n"):
            if ln.strip().startswith("|"):
                continue
            hit = _line_scenario(ln)
            if hit and hit[0] not in found:
                found[hit[0]] = hit[1]
    if "base" not in found:
        for ln in body.split("\n"):
            s = ln.strip()
            if s.startswith("|"):
                cells = [c.strip() for c in s.strip("|").split("|")]
                if len(cells) < 2 or not _BASE_QUALIFIER.search(cells[0]) \
                        or _fair_rank(cells[0]) is None or _scenario_of(cells[0]) in ("bull", "bear"):
                    continue
                ps = next((p for c in cells[1:] for p in _prices_in(c)[:1]), None)
            else:
                t = _strip_line_marks(s)
                if not _BASE_QUALIFIER.search(t) or re.search(r"\b(?:bull|bear)\b|낙관|비관", t, re.IGNORECASE):
                    continue
                ps = _first_price_after_key(t)
            if ps:
                found["base"] = ps
                break
    return found


def _show_price(p: _Price, fallback_cur: str) -> str:
    cur = p.currency or fallback_cur
    if p.hi != p.lo:
        return f"{_fmt_price(p.lo, cur)}~{_fmt_price(p.hi, cur)}"
    return _fmt_price(p.lo, cur)


def _check_valuation(ix_body: Optional[str], bull: Optional[_Money], bear: Optional[_Money],
                     cur_code: str, ix_title: str) -> list[tuple[str, str]]:
    """IX 주당 적정가 ↔ HEADER 목표주가 → [(code, message)]. HEADER 값이 없으면 그 비교는 건너뛴다."""
    vals = ix_fair_values(ix_body)
    if not vals:
        return []
    out: list[tuple[str, str]] = []
    tol = _VALUATION_TOLERANCE
    header = {"bull": bull, "bear": bear}
    for sc in ("bull", "bear"):
        p, hv = vals.get(sc), header[sc]
        if p is None or hv is None or not hv.value or hv.value <= 0:
            continue
        name = _SCENARIO_NAMES[sc]
        if p.currency and cur_code in ("KRW", "USD") and p.currency != cur_code:
            out.append(("valuation_mismatch",
                        f"'{ix_title}' 의 {name} 주당 적정가({_show_price(p, cur_code)})가 "
                        f"{cur_code} 종목인데 다른 통화로 적혔습니다."))
            continue
        if not (p.lo * (1 - tol) <= hv.value <= p.hi * (1 + tol)):
            out.append(("valuation_mismatch",
                        f"'{ix_title}' 의 {name} 주당 적정가({_show_price(p, cur_code)})가 HEADER 의 "
                        f"{name} 목표주가({_fmt_price(hv.value, cur_code)})와 다릅니다 — 같은 시나리오의 "
                        "같은 값이어야 합니다."))
    base = vals.get("base")
    if base is not None and bull and bear and bear.value > 0 and bull.value > bear.value:
        if base.currency and cur_code in ("KRW", "USD") and base.currency != cur_code:
            out.append(("valuation_mismatch",
                        f"'{ix_title}' 의 기준(Base) 주당 적정가({_show_price(base, cur_code)})가 "
                        f"{cur_code} 종목인데 다른 통화로 적혔습니다."))
        elif base.hi < bear.value * (1 - tol) or base.lo > bull.value * (1 + tol):
            out.append(("valuation_mismatch",
                        f"'{ix_title}' 의 기준(Base) 주당 적정가({_show_price(base, cur_code)})가 HEADER 의 "
                        f"Bear~Bull 목표주가 범위({_fmt_price(bear.value, cur_code)}~"
                        f"{_fmt_price(bull.value, cur_code)}) 밖입니다."))
    return out


# ── 검사 ────────────────────────────────────────────────────────────────────────

def _strip_quality_block(raw: str) -> str:
    """이전에 붙인 경고 블록을 걷는다 — 경고 문장 속 인용('₩130.5bn')을 다시 잡지 않게."""
    out, skipping = [], False
    for line in (raw or "").split("\n"):
        if line.startswith("> **" + QUALITY_WARNING_MARKER):
            skipping = True
            continue
        if skipping and line.startswith(">"):
            continue
        skipping = False
        out.append(line)
    return "\n".join(out)


def _issue(code: str, section: Optional[str], message: str) -> dict:
    return {"code": code, "section": section, "message": message}


def check_report(raw: str, *, kind: str, market: str = "US",
                 facts: Optional[dict] = None) -> list[dict]:
    """규칙 위반 목록 [{code, section, message}]. 순수 함수 — 바깥을 보지 않는다.

    `kind` 는 'equity' | 'industry'. `facts` 는 종목 리포트에 넘긴 시세
    `{price, market_cap, currency}` (값이 없으면 그 비교를 건너뛴다).
    `message` 는 사용자에게 그대로 보이는 문장이다.
    """
    from backend.services.markets import get_market
    facts = facts or {}
    text = _strip_quality_block(raw)
    secs = section_list(text)
    bodies: dict[str, str] = {}
    for key, body in secs:
        sid = _key_id(key)
        if sid and sid not in bodies:
            bodies[sid] = body

    issues: list[dict] = []
    seen: set = set()

    def add(code: str, section: Optional[str], message: str) -> None:
        if (code, section, message) not in seen:
            seen.add((code, section, message))
            issues.append(_issue(code, section, message))

    # (1) 원화 영문 단위 — 입력 정리(`normalize_krw_amounts`)와 같은 정규식이다.
    for key, body in secs:
        for m in _KRW_EN_AMOUNT.finditer(body):
            add("krw_unit", _key_id(key),
                f"원화 금액에 영문 단위가 쓰였습니다 ('{m.group(0).strip()}') — 조·억·만으로 적어야 "
                "하며, 그대로 읽으면 금액 크기가 틀릴 수 있습니다.")

    # (3) 필수 섹션
    for sid, title in _sections_for(kind):
        if sid in bodies:
            continue
        if kind == "equity" and sid == "IX":
            add("missing_section", sid, f"목표주가를 제시했지만 근거가 되는 '{title}' 섹션이 없습니다.")
        else:
            add("missing_section", sid, f"'{title}' 섹션이 없습니다.")

    header = bodies.get("HEADER")
    if header is None:
        return issues
    f = header_fields(header)

    if kind != "equity":
        for k, label in (("opinion", "의견"), ("bull", "Bull"), ("bear", "Bear")):
            if k not in f:
                add("header_missing_field", "HEADER", f"HEADER 에 '{label}' 값이 없습니다.")
        bull, bear = parse_pct(f.get("bull")), parse_pct(f.get("bear"))
        if bull is not None and bear is not None and not (bull > 0 > bear):
            add("bull_bear_sign", "HEADER",
                f"Bull 전망은 플러스, Bear 전망은 마이너스여야 하는데 Bull {bull:+g}% · Bear {bear:+g}% 입니다.")
        return issues

    # ── 종목 HEADER (2)·(4) ──
    cur_code = facts.get("currency") or get_market(market).currency
    labels = {"opinion": "투자의견", "price": "현재주가", "mcap": "시가총액",
              "bull": "Bull 목표주가", "bear": "Bear 목표주가"}
    for k, label in labels.items():
        if k not in f:
            add("header_missing_field", "HEADER", f"HEADER 에 '{label}' 값이 없습니다.")
    parsed = {k: parse_money(f.get(k)) for k in ("price", "mcap", "bull", "bear")}

    for k in ("price", "mcap", "bull", "bear"):
        pm = parsed[k]
        if pm is None:
            continue
        if pm.currency and cur_code in ("KRW", "USD") and pm.currency != cur_code:
            add("currency_mismatch", "HEADER",
                f"HEADER 의 {labels[k]}이(가) {cur_code} 종목인데 다른 통화로 적혔습니다 ('{f[k]}').")
        if k != "mcap" and pm.unit and pm.unit.lower() in _BIG_UNITS:
            add("price_unit", "HEADER",
                f"{labels[k]} 자리에 '{pm.unit}' 단위가 쓰였습니다 ('{f[k]}') — 주가는 1주 가격입니다.")

    def _show(v: float) -> str:
        return _fmt_price(v, cur_code)

    actual_price = _num(facts.get("price"))
    if parsed["price"] and actual_price and \
            abs(parsed["price"].value / actual_price - 1) > _PRICE_TOLERANCE:
        add("price_mismatch", "HEADER",
            f"HEADER 의 현재주가({f['price']})가 수집한 시세({_show(actual_price)})와 다릅니다.")
    actual_mcap = _num(facts.get("market_cap"))
    if parsed["mcap"] and actual_mcap and \
            abs(parsed["mcap"].value / actual_mcap - 1) > _MCAP_TOLERANCE:
        add("mcap_mismatch", "HEADER",
            f"HEADER 의 시가총액({f['mcap']})이 수집한 값({_fmt_amount(actual_mcap, cur_code)})과 다릅니다.")

    ref = actual_price or (parsed["price"].value if parsed["price"] else None)
    bull, bear = parsed["bull"], parsed["bear"]
    if ref and bull and bear and not (bull.value > ref > bear.value):
        add("target_order", "HEADER",
            f"목표주가 순서가 맞지 않습니다 (Bull {_show(bull.value)} · 현재 {_show(ref)} · "
            f"Bear {_show(bear.value)}) — Bear 목표주가는 현재주가보다 낮고 Bull 목표주가는 높아야 합니다.")

    # 결론의 목표주가가 HEADER 와 같은가 (두 단계가 따로 써서 갈릴 수 있다)
    concl = bodies.get("X")
    if concl and bull and bear:
        for tag, hv in (("Bull", bull.value), ("Bear", bear.value)):
            m = re.search(r"([₩$]\s?\d[\d,]*(?:\.\d+)?)\s*\(" + tag + r"\)", concl)
            cv = parse_money(m.group(1)) if m else None
            if cv and hv and abs(cv.value / hv - 1) > _TARGET_TOLERANCE:
                add("conclusion_mismatch", "X",
                    f"'X. 종합 결론' 의 {tag} 목표주가({m.group(1)})가 HEADER({_show(hv)})와 다릅니다.")

    # IX 의 주당 적정가가 HEADER 목표주가와 같은가 (Q-23 나머지). HEADER 값 자체가 통화·단위
    # 위반이면 그 값과는 비교하지 않는다 — 이미 위에서 걸렸고, 두 번 말하면 원인이 흐려진다.
    def _usable(pm: Optional[_Money]) -> Optional[_Money]:
        if pm is None or (pm.currency and cur_code in ("KRW", "USD") and pm.currency != cur_code) \
                or (pm.unit and pm.unit.lower() in _BIG_UNITS):
            return None
        return pm
    ix_title = dict(EQUITY_SECTIONS)["IX"]
    for code, message in _check_valuation(bodies.get("IX"), _usable(bull), _usable(bear),
                                          cur_code, ix_title):
        add(code, "IX", message)
    return issues


# ── 한 번 고쳐 쓰기 ──────────────────────────────────────────────────────────────

def _split_blocks(raw: str) -> tuple[list[str], list[list]]:
    """원문 → (첫 `##` 앞 줄들, [[id, [줄…]], …]). `# ` 제목 줄은 앞 블록에 붙는다."""
    pre: list[str] = []
    blocks: list[list] = []
    for ln in (raw or "").replace("\r\n", "\n").split("\n"):
        if ln.startswith("## "):
            blocks.append([_key_id(ln[3:]), [ln]])
        elif blocks:
            blocks[-1][1].append(ln)
        else:
            pre.append(ln)
    return pre, blocks


def _splice_sections(raw: str, fixed: str, targets: list[str]) -> str:
    """`fixed` 에 담긴 섹션(id 가 `targets` 안인 것)으로 원문의 같은 섹션을 바꾼다.

    원문에 없던 섹션은 순서 자리에 끼운다. 같은 id 가 원문에 둘 이상이면 첫 자리를
    바꾸고 나머지는 지운다. `fixed` 에서 쓸 섹션을 못 찾으면 원문 그대로.
    """
    _, new_blocks = _split_blocks(fixed)
    repl: dict[str, list[str]] = {}
    for sid, lines in new_blocks:
        if sid in targets and sid not in repl:
            while lines and not lines[-1].strip():
                lines = lines[:-1]
            repl[sid] = lines + [""]
    if not repl:
        return raw
    pre, blocks = _split_blocks(raw)
    out: list[list] = []
    done: set[str] = set()
    for sid, lines in blocks:
        if sid in repl:
            if sid not in done:
                out.append([sid, repl[sid]])
                done.add(sid)
            continue                                   # 같은 id 의 두 번째 블록은 버린다
        out.append([sid, lines])
    for sid in sorted(set(repl) - done, key=_order_of):
        pos = next((i for i, (bid, _) in enumerate(out)
                    if bid is not None and _order_of(bid) > _order_of(sid)), len(out))
        out.insert(pos, [sid, repl[sid]])
    lines = list(pre)
    for _, bl in out:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(bl)
    return "\n".join(lines).rstrip() + "\n"


def _template_blocks(prompt_text: str) -> dict[str, str]:
    """프롬프트 템플릿 → {섹션 id: '## 제목\\n[형식 안내]'} — 빠진 섹션을 새로 쓰게 할 때 쓴다."""
    _, blocks = _split_blocks(prompt_text)
    return {sid: "\n".join(lines).strip() for sid, lines in blocks if sid}


def _repair_targets(issues: list[dict], kind: str, present: set[str],
                    states_targets: frozenset = frozenset(),
                    limit: Optional[int] = None) -> list[str]:
    """`states_targets` 는 II·X 말고도 목표주가를 적은 섹션 — 종목 리포트의 IX 가 시나리오별
    주당 적정가를 적었으면 'IX' (`ix_fair_values` 로 읽힌 경우).

    우선순위가 있다. 종목 IX 를 HEADER 에 맞추는 일(valuation_mismatch · target_order 의 IX 동반
    수정)은 **한도(`_REPAIR_MAX_SECTIONS`) 안에 들 때만** 붙는다. IX 하나 때문에 섹션 수가
    한도를 넘어 HEADER 목표주가 순서 수정까지 통째로 건너뛰었다 — 그보다 HEADER·II·X 가 먼저다.
    IX 만 문제면 IX 만 고친다. 빠진 IX 의 경고는 재검사 뒤 경고로 남는다."""
    cap = _REPAIR_MAX_SECTIONS if limit is None else limit
    core: set[str] = set()
    optional: set[str] = set()
    for i in issues:
        if i["section"]:
            (optional if kind == "equity" and i["code"] == "valuation_mismatch" else core).add(i["section"])
        if i["code"] == "target_order":
            # 목표주가는 HEADER 말고도 요약 표(II)·결론(X)에 다시 나온다 — 같이 고쳐야
            # 고친 뒤에 서로 다른 값이 남지 않는다. IX 의 시나리오 적정가도 마찬가지다
            # (HEADER 만 고치면 재검사에서 valuation_mismatch 로 다시 걸린다).
            for extra in (("II", "X") if kind == "equity" else ("VII", "IX")):
                if extra in present:
                    core.add(extra)
            if kind == "equity":
                optional.update(s for s in states_targets if s in present)
    if not core:
        return sorted(optional, key=_order_of)
    t = core | optional
    if len(t) > cap and len(core) <= cap:
        logger.info("고쳐 쓰기 한도(%d) 때문에 %s 은(는) 빼고 %s 만 고친다", cap,
                    sorted(optional - core, key=_order_of), sorted(core, key=_order_of))
        t = core
    return sorted(t, key=_order_of)


def _repair_prompt(raw: str, issues: list[dict], targets: list[str], *, kind: str,
                   market: str, templates: dict[str, str]) -> str:
    """고쳐 쓰기 지시. 위반 목록 + 고칠 섹션의 현재 본문(없으면 템플릿 형식)."""
    _, blocks = _split_blocks(_strip_quality_block(raw))
    current: dict[str, str] = {}
    for sid, lines in blocks:
        if sid in targets and sid not in current:
            current[sid] = "\n".join(lines).strip()
    rules = [
        "각 섹션은 아래에 주어진 제목 줄(`## …`) 그대로 시작하고, 나열한 섹션 말고는 쓰지 마세요. "
        "앞뒤 설명이나 제목 줄도 쓰지 마세요.",
        "문제가 없는 문장·표는 그대로 두고, 문제가 된 값과 그 값에 기대는 서술만 고칩니다.",
    ]
    if kind == "equity":
        rules.append("HEADER 는 `라벨: 값` 한 줄씩 씁니다 (표·굵게·코드블록 없이). 현재주가·시가총액은 "
                     "위 시장 데이터의 값을 그대로 옮깁니다. Bear 목표주가 < 현재주가 < Bull 목표주가. "
                     "다른 섹션에 적는 목표주가도 HEADER 와 같은 값으로 맞춥니다.")
        if "IX" in targets:
            rules.append("IX 의 Bull/Bear 시나리오 주당 적정가는 HEADER 의 Bull/Bear 목표주가와 같은 값으로, "
                         "기준(Base) 적정가는 그 사이 값으로 씁니다. 그 값을 낸 계산 표(가정·결과)도 "
                         "같은 값이 나오도록 함께 고칩니다.")
    else:
        rules.append("HEADER 는 `라벨: 값` 한 줄씩 씁니다 (표·굵게·코드블록 없이). "
                     "Bull 은 플러스(+), Bear 는 마이너스(−) 수익률입니다.")
    parts = [
        _market_stance(market),
        "아래는 방금 작성한 리포트 가운데 **자동 검사를 통과하지 못한 섹션**입니다. "
        "나열한 섹션만 고쳐 다시 쓰세요.",
        "",
        "[검사에서 나온 문제]",
        *[f"- {i['message']}" for i in issues],
        "",
        f"[다시 쓸 섹션] {', '.join(targets)}",
        "[규칙]",
        *[f"- {r}" for r in rules],
        "",
        "[현재 내용]",
    ]
    # HEADER 를 고치지 않을 때도 **참고로** 싣는다. 빠진 결론(X)만 새로 쓰게 했더니 모델이
    # HEADER 를 못 보고 다른 목표주가(Bull ₩3,500,000 vs HEADER ₩2,800,000)를 썼다
    # (2026-11-23 실측, SK하이닉스 기본 리포트).
    if "HEADER" not in targets:
        header_block = next(("\n".join(lines).strip() for sid, lines in blocks if sid == "HEADER"), None)
        if header_block:
            parts += ["[참고 — 확정된 HEADER. 다시 쓰지 말고, 투자의견·목표주가는 이 값을 그대로 쓰세요]",
                      header_block, ""]
    missing = []
    for sid in targets:
        if sid in current:
            parts += [current[sid], ""]
        else:
            missing.append(sid)
    if missing:
        parts.append("[빠진 섹션 — 아래 제목과 형식으로 새로 쓰세요]")
        titles = dict(_sections_for(kind))
        for sid in missing:
            parts += [templates.get(sid) or f"## {titles.get(sid, sid)}", ""]
    return "\n".join(parts).rstrip() + "\n"


def _quality_warning_block(warnings: list[str]) -> str:
    return ("> **" + QUALITY_WARNING_MARKER + "** 자동 검사에서 아래 문제가 남았습니다. "
            "해당 수치·서술은 그대로 믿지 마세요.\n"
            + "\n".join(f"> - {w}" for w in warnings))


def _quality_pass(
    raw: str, *, kind: str, market: str, facts: Optional[dict],
    templates: dict[str, str], repair: Optional[Callable[[str], str]],
    label: str = "",
) -> tuple[str, list[str], bool]:
    """검사 → (필요하면) 한 번 고쳐 쓰기 → 재검사. → (본문, 남은 경고 문장, 고쳐 썼는가).

    남은 경고가 있으면 본문 끝(고지 앞)에 경고 블록을 붙인다. `repair` 는 프롬프트를
    받아 모델 출력을 돌려주는 함수다 — 취소(JobCancelled)는 그대로 올라간다.

    원화 영문 단위(₩130.5bn)는 모델에게 다시 묻지 않고 **그 자리에서** 조·억·만으로
    바꾼다. bn = 10억이라 환산이 정확하고 비용이 0 이다 — 고쳐 쓰기 한 번을 단위 표기에
    쓰면 정작 목표주가 같은 판단 오류를 고칠 몫이 줄어든다. 바꾼 사실은 로그에 남긴다.
    """
    def _fix_units(text: str) -> str:
        fixed = normalize_krw_amounts(text)
        if fixed != text:
            logger.info("리포트의 원화 영문 단위 %d건을 조·억·만으로 바꿨다 (%s)",
                        len(_KRW_EN_AMOUNT.findall(_strip_quality_block(text))), label)
        return fixed

    raw = _fix_units(raw)
    issues = check_report(raw, kind=kind, market=market, facts=facts)
    if not issues:
        return raw, [], False
    logger.warning("리포트 규칙 검사 위반 %d건 (%s): %s", len(issues), label,
                   [f"{i['code']}:{i['section']}" for i in issues])

    present = {sid for sid, _ in _split_blocks(raw)[1] if sid}
    states: frozenset = frozenset()
    if kind == "equity":
        ix_body = next((b for k, b in section_list(_strip_quality_block(raw)) if _key_id(k) == "IX"), None)
        states = frozenset({"IX"}) if ix_fair_values(ix_body) else frozenset()
    targets = _repair_targets(issues, kind, present, states)
    repaired = False
    if repair is not None and 0 < len(targets) <= _REPAIR_MAX_SECTIONS:
        try:
            # 한도 때문에 뺀 섹션(IX)의 문제는 지시에 싣지 않는다 — 고치지 말라는 섹션의 문제를
            # 같이 주면 모델이 HEADER 를 그 값에 맞춰 버릴 수 있다. 재검사 뒤 경고로 남는다.
            asked = [i for i in issues if not i["section"] or i["section"] in targets]
            fixed = repair(_repair_prompt(raw, asked, targets, kind=kind, market=market,
                                          templates=templates))
            new_raw = _fix_units(_splice_sections(raw, fixed or "", targets))
            if new_raw.strip() != raw.strip():
                raw, repaired = new_raw, True
            else:
                logger.warning("고쳐 쓰기 출력에서 쓸 섹션을 못 찾았다 (%s) — 원문 그대로", label)
        except JobCancelled:
            raise
        except Exception:
            # 고쳐 쓰기가 실패해도 리포트는 낸다 — 대신 아래에서 경고가 그대로 붙는다.
            logger.warning("리포트 고쳐 쓰기 실패 (%s) — 경고를 붙여 낸다", label, exc_info=True)
        issues = check_report(raw, kind=kind, market=market, facts=facts)
    elif targets:
        logger.warning("고칠 섹션이 %d개라 고쳐 쓰지 않는다 (한도 %d, %s)",
                       len(targets), _REPAIR_MAX_SECTIONS, label)

    warnings = [i["message"] for i in issues]
    if warnings:
        logger.warning("리포트 규칙 검사 경고를 붙여 낸다 (%s): %s", label, warnings)
        raw = raw.rstrip() + "\n\n" + _quality_warning_block(warnings) + "\n"
    return raw, warnings, repaired


def report_facts(market_data: Optional[dict]) -> dict:
    """종목 리포트 검사에 쓰는 사실 — `gather_equity_yfinance` 의 raw_dict 에서."""
    md = market_data or {}
    return {"price": md.get("currentPrice"), "market_cap": md.get("marketCap"),
            "currency": md.get("currency")}
