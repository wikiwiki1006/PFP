"""
services/ksic_sector.py
───────────────────────
한국표준산업분류(KSIC 제10차) 코드 → 앱이 쓰는 GICS 11개 섹터 이름.

Open DART 기업개황의 `induty_code` 는 KSIC 코드이고 **자리수가 회사마다 다르다**(삼성전자 '264' —
3자리 소분류, 다른 회사는 4·5자리 세분류). 그래서 표는 접두사로 적고 **가장 긴 접두사**가 이긴다
(`sector_for`): '26' 전자부품·컴퓨터 → Technology 이지만 '265' 영상·음향기기 → Consumer Discretionary.

원칙 (§2.3):
  - 표에 없는 코드는 섹터를 **정하지 않는다**(None). 호출자는 로그를 남기고, 그 종목은 단건 조회(야후)
    또는 '섹터 미확인' 으로 간다. 비슷해 보인다고 짐작하지 않는다.
  - 값이 None 인 항목은 '일부러 정하지 않음' 이다 — 같은 KSIC 코드에 GICS 로는 다른 섹터의 회사가
    섞이는 곳 (지주회사 64992·회사본부 7151: 금융지주는 Financials, 사업지주는 Industrials;
    자연과학 연구개발 7011: 신약 개발·소재·농업이 섞인다). 더 긴 접두사가 없으면 None 이 이긴다.

GICS 와 KSIC 는 체계가 다르다 — KSIC 는 '무엇을 만드는가'(생산 활동), GICS 는 '어떤 시장에 파는가'.
경계 사례(배터리 → 산업재 전기장비, 가전 → 경기소비재, 반도체 장비 → IT, 화장품 → 필수소비재,
게임 소프트웨어·포털 → 커뮤니케이션)는 아래 표에 개별 접두사로 적었다. 알려진 약한 자리는 같은 파일
아래 `KNOWN_WEAK` 에 남긴다 — 라이브 대조(scratchpad probe)로 고친다.
"""
from __future__ import annotations

from typing import Optional

IT, HC, FIN = "Technology", "Healthcare", "Financials"
CD, CS, COM = "Consumer Discretionary", "Consumer Staples", "Communication Services"
IND, MAT, EN = "Industrials", "Materials", "Energy"
UT, RE = "Utilities", "Real Estate"

SECTORS = frozenset({IT, HC, FIN, CD, CS, COM, IND, MAT, EN, UT, RE})

# 접두사 → 섹터 (None = 일부러 정하지 않음). 2자리 = 중분류, 3 = 소분류, 4 = 세분류, 5 = 세세분류.
KSIC_SECTOR: dict[str, Optional[str]] = {
    # A 농업·임업·어업
    "01": CS, "02": MAT, "03": CS,
    # B 광업
    "05": EN, "06": MAT, "07": MAT, "08": EN,
    # C 제조업
    "10": CS, "11": CS, "12": CS,                 # 식료품·음료·담배
    "13": CD, "14": CD, "15": CD,                 # 섬유제품·의복·가죽/신발
    "16": MAT, "17": MAT,                         # 목재·펄프/종이
    "18": IND,                                    # 인쇄·기록매체 복제 (상업 인쇄)
    "19": EN,                                     # 코크스·석유정제품
    "20": MAT,                                    # 화학물질·화학제품 (의약품 제외)
    "20422": CS, "20423": CS,                     #   치약·비누·세제 / 화장품
    "21": HC,                                     # 의료용 물질·의약품
    "22": MAT,                                    # 고무·플라스틱
    "221": None,                                  #   고무제품 (3자리만 오면 타이어인지 모른다 — 아래 세분류로만)
    "2211": CD,                                   #   고무 타이어·튜브 (자동차 부품)
    "2219": MAT,                                  #   기타 고무제품
    "23": MAT, "24": MAT,                         # 비금속 광물제품 · 1차 금속
    "25": IND,                                    # 금속가공제품 (구조용 금속·무기 포함)
    "26": IT,                                     # 전자부품·컴퓨터·통신장비 (반도체 261, 통신 264)
    "265": CD,                                    #   영상·음향기기 (TV·오디오 — 가정용 전자제품)
    "27": IT,                                     # 의료·정밀·광학기기
    "271": HC,                                    #   의료용 기기
    "274": CD,                                    #   시계
    "28": IND,                                    # 전기장비 (전동기·축전지·전선·조명)
    "285": CD,                                    #   가정용 기기 (냉장고·세탁기 — 가전)
    "29": IND,                                    # 기타 기계·장비
    "292": None,                                  #   특수 목적용 기계 — 3자리만 오면 반도체 장비(2927)인지 모른다.
                                                  #   라이브 대조(2026-12-08): '292' 로만 등록된 6종목이 네이버 Technology.
    "2921": IND, "2922": IND, "2923": IND, "2924": IND, "2925": IND, "2926": IND, "2928": IND, "2929": IND,
    "2927": IT,                                   #   반도체·디스플레이 제조용 기계 (반도체 장비)
    "29229": None,                                #   기타 특수목적용 기계 — 반도체 장비사가 여기로도 등록한다
                                                  #   (라이브 2026-12-09: 주성엔지니어링). 야후 단건 조회가 채운다
    "30": CD,                                     # 자동차·트레일러 (완성차·부품)
    "31": IND,                                    # 기타 운송장비 (선박·철도·항공기)
    "3192": CD,                                   #   모터사이클
    "32": CD, "33": CD,                           # 가구 · 기타 제품 (귀금속·악기·운동용품·완구)
    "34": IND,                                    # 산업용 기계·장비 수리
    # D 전기·가스·증기 / E 수도·하수·폐기물
    "35": UT, "36": UT,
    "37": IND, "38": IND, "39": IND,              # 하수·폐기물·환경 정화 (환경 서비스)
    # F 건설
    "41": IND, "42": IND,
    # G 도매·소매
    "45": CD,                                     # 자동차·부품 판매
    "46": IND,                                    # 도매·상품 중개 (무역회사·판매업체)
    "463": CS,                                    #   음·식료품·담배 도매
    "465": None,                                  #   기계장비·관련 물품 도매 — 반도체 검사·부품사가 섞인다
                                                  #   (라이브 2026-12-09: ISC·에스에이엠티, 4659). 야후 단건 조회가 채운다
    "47": CD,                                     # 소매 (자동차 제외)
    "47112": CS,                                  #   대형마트 (생활필수품 종합소매)
    "4712": CS,                                   #   음·식료품 위주 종합소매 (슈퍼마켓·편의점)
    "472": CS,                                    #   음·식료품·담배 소매
    # H 운수·창고
    "49": IND, "50": IND, "51": IND, "52": IND,
    # I 숙박·음식점
    "55": CD, "56": CD,
    # J 정보통신
    "58": COM,                                    # 출판 (서적·잡지·신문)
    "582": None,                                  #   소프트웨어 개발·공급 — 3자리만 오면 게임(COM)인지 시스템(IT)인지 모른다
    "5821": COM,                                  #   게임 소프트웨어 (GICS 인터랙티브 엔터테인먼트)
    "5822": IT,                                   #   시스템·응용 소프트웨어
    "58222": None,                                #   응용 소프트웨어 — 의료 AI(루닛, 헬스케어)가 섞인다 (라이브 2026-12-09)
    "59": COM, "60": COM, "61": COM,              # 영상·음반 · 방송 · 통신
    "62": IT,                                     # 컴퓨터 프로그래밍·시스템 통합·관리 (IT 서비스)
    "63": COM,                                    # 정보서비스 (포털·인터넷 정보매개 63120 — 인터랙티브 미디어)
    "6311": IT,                                   #   자료처리·호스팅 (IT 서비스)
    # K 금융·보험
    "64": FIN, "65": FIN, "66": FIN,
    "649": None,                                  #   기타 금융업 — 3자리만 오면 지주회사(64992)가 섞인다 (라이브: 사업지주 3)
    "6491": FIN, "6492": FIN, "64991": FIN, "64999": FIN,
    "6499": None,
    "64992": None,                                #   지주회사 — 금융지주(Financials)와 사업지주(Industrials)가 섞인다
                                                  #   → 금융지주는 이름으로 가른다 (`holding_company_sector`)
    # L 부동산
    "68": RE,
    # M 전문·과학·기술 서비스
    "70": None,                                   # 연구개발 — 신약·소재·공학이 섞인다
    "70113": HC,                                  #   의학·약학 연구개발
    "71": IND,                                    # 전문 서비스 (법무·회계·시장조사·컨설팅)
    "713": COM,                                   #   광고
    "7151": None,                                 #   회사 본부 (지주회사가 여기로도 등록한다)
    "72": IND, "73": IND,                         # 건축기술·엔지니어링 · 기타 전문 서비스
    "72129": None,                                #   기타 엔지니어링 서비스 — IT 서비스(포스코DX)가 섞인다 (라이브 2026-12-09)
    "739": None,                                  #   기타 전문·과학·기술 서비스 — 반도체 테스트(두산테스나)가 섞인다 (라이브 2026-12-09)
    # N 사업시설 관리·사업 지원·임대
    "74": IND, "75": IND,
    "752": CD,                                    #   여행사·여행 보조
    "761": IND, "763": IND,                       # 운송장비 임대 · 산업용 기계 임대
    "762": CD,                                    # 개인·가정용품 임대 (렌탈)
    # P 교육 / Q 보건 / R 예술·스포츠·여가 / S 수리·개인 서비스
    "85": CD,
    "86": HC,
    "90": COM,                                    # 창작·예술·여가 (공연·엔터테인먼트)
    "91": CD,                                     # 스포츠·오락 (카지노·골프장·유원지)
    "95": CD, "96": CD,
}

# 라이브 대조 전까지 의심하는 자리 — 프로브(scratchpad krofficial/probe.py)가 섹터별 일치율로 본다.
KNOWN_WEAK = {
    "20": "2차전지 양극재(에코프로비엠·엘앤에프)가 화학(20)이면 Materials — 예전 네이버 접기도 갈렸다",
    "26": "가전 대기업이 264(통신장비)로 등록돼 있으면 Technology 로 간다 — LG전자는 개별 지정(경기소비재)",
    "46": "도매업 등록 회사 중 IT·의약품 유통(GICS IT·헬스케어)이 산업재로 간다",
    "58": "582 는 3자리만 오면 정하지 않는다(게임/시스템) — 야후 단건 조회가 채운다",
    "292": "3자리만 오면 정하지 않는다(반도체 장비 2927 이 섞인다) — 야후 단건 조회가 채운다",
    "63": "결제를 하는 인터넷 회사가 커뮤니케이션으로 간다 (2023 GICS 는 Financials) — 카카오페이는 개별 지정",
    "64992": "사업지주는 정하지 않는다(야후 단건 조회·개별 지정). 금융지주는 이름 규칙(holding_company_sector)",
}


def _digits(code) -> str:
    s = str(code or "").strip()
    return s if s.isdigit() else ""


def sector_for(induty_code) -> Optional[str]:
    """KSIC 코드 → GICS 섹터 이름. 모르는 코드·'일부러 정하지 않음' 이면 None.

    가장 긴 접두사가 이긴다. 코드가 표의 키보다 짧으면(예: '26') 그 길이까지만 본다."""
    s = _digits(induty_code)
    for n in range(min(len(s), 5), 1, -1):
        p = s[:n]
        if p in KSIC_SECTOR:
            return KSIC_SECTOR[p]
    return None


# 지주회사 코드(정하지 않음)로 등록된 회사 중 **금융지주** — 이름으로 가른다. 근거: 금융지주회사법상 금융지주는
# 상호에 '금융지주' 를 쓴다(제12조, 예외: 신한지주 · KB금융 은 영문 'Financial Group'). 사업지주(SK·LG·CJ)는
# 이 말을 쓰지 않는다. 표 밖(개별 지정)은 sector_lookup._KR_TICKER_OVERRIDE.
_HOLDING_PREFIXES = ("64992", "649", "6499", "7151")
_FIN_HOLDING_KO = ("금융지주", "금융그룹", "금융")
_FIN_HOLDING_EN = ("FINANCIAL GROUP", "FINANCIAL HOLDINGS", "FINANCE HOLDINGS")


def holding_company_sector(induty_code, corp_name: str = "", corp_name_eng: str = "") -> Optional[str]:
    """지주회사 업종코드(64992·649·6499·7151)인데 이름이 금융지주면 Financials. 그 밖은 None (사업지주는 섞인다)."""
    s = _digits(induty_code)
    if not s or not any(s == p or s.startswith(p) for p in _HOLDING_PREFIXES):
        return None
    if s.startswith(("6491", "6492", "64991", "64999")):
        return None
    ko = str(corp_name or "").replace(" ", "")
    en = str(corp_name_eng or "").upper()
    if any(w in ko for w in _FIN_HOLDING_KO) or any(w in en for w in _FIN_HOLDING_EN):
        return FIN
    return None


def is_known(induty_code) -> bool:
    """표가 이 코드를 다루는가 (None 으로 '정하지 않음' 이라도 다룬 것이다)."""
    s = _digits(induty_code)
    return any(s[:n] in KSIC_SECTOR for n in range(min(len(s), 5), 1, -1))
