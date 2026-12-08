"""
services/kr_valuation.py
────────────────────────
한국 종목(.KS/.KQ) **재무제표와 밸류에이션** — 공식 공시로 만든다 (2026-12-08, 운영자 결정).
종목 상세 · 퀀트 · 최적화 · 종목 리포트(본문·동종업체)가 전부 `apply_kr_valuation` 하나를 거친다.

출처
  · 재무: 금융감독원 전자공시 Open DART `fnlttSinglAcntAll`(단일회사 전체 재무제표, `services/opendart`).
    연결(CFS) 우선, 연결이 없는 회사(자회사 없음)는 별도(OFS) — 어느 쪽인지 `fsDiv` 로 값과 같이 싣는다.
  · 배당: Open DART `alotMatter`(직전 사업보고서의 보통주 주당 현금배당금)
  · 시가총액·가격·주식 수: 공공데이터포털 금융위원회_주식시세정보(`services/datagokr.stock_table`,
    전 영업일 종가 · 종목별 시가총액 mrktTotAmt · 상장주식수). 화면이 실시간가를 가지고 있으면
    `apply_kr_valuation` 이 보통주 시가총액을 그 가격으로 다시 잰다.
  · 야후에 남는 것: 베타 · 52주 최고·최저 · 애널리스트 목표가·의견 수 · 회사 설명(DART 에 없다).
    리포트는 그 줄에 '(yfinance)' 를 붙인다.
예전(~2026-12-08)에는 PER·PBR 을 네이버 금융 비공식 JSON 에서, 재무제표는 야후 `Ticker.info`·`Ticker.financials` 에서 읽었다.

DART 응답 모양 (문서 DS003/2019020 · 실데이터 2026-12-08 삼성전자 확인)
  · 손익(IS/CIS): 분·반기 보고서의 `thstrm_amount` 는 **그 분기 3개월**, `thstrm_add_amount` 는 **연초부터 누적**,
    `frmtrm_q_amount` 는 전년 같은 분기 3개월, `frmtrm_add_amount` 는 전년 같은 기간 누적.
    1분기 보고서는 3개월 = 누적이라 add 칸이 비어 오는 회사가 있다 → thstrm_amount 로 읽는다.
    사업보고서는 `thstrm_amount` = 그 해, `frmtrm_amount` = 전년, `bfefrmtrm_amount` = 전전년 (3개년 표가 한 번에).
  · 현금흐름(CF): 분·반기도 **누적**만 있다 (`thstrm_amount` = 누적, `frmtrm_amount` = 전년 같은 기간 누적).
  · 재무상태(BS): `thstrm_amount` = 기간 말 잔액.
  · 계정은 `account_id`(표준계정: ifrs-full_Revenue · dart_OperatingIncomeLoss · ifrs-full_ProfitLoss ·
    ifrs-full_ProfitLossAttributableToOwnersOfParent · ifrs-full_EquityAttributableToOwnersOfParent …)로 먼저 찾고,
    회사가 표준계정을 안 쓰면(`-표준계정코드 미사용-`) `account_nm` 의 정해진 이름(공백 제거)으로 찾는다 (`_ACCT`).
    못 찾은 계정은 None — 다른 계정으로 짐작하지 않는다.

정의 (종목 상세·리포트·최적화가 같은 값을 쓴다)
  TTM (최근 4분기)  최근 보고서가 분·반기면  누적(올해) + 직전 사업연도 − 전년 같은 기간 누적.
                    최근 보고서가 사업보고서면 그 해. 직전 사업보고서가 없으면 TTM 이라 부르지 않고
                    직전 사업연도 값(`ttmBasis`='FY')만 쓰거나 None.
  분기 값           분·반기 보고서: thstrm_amount(3개월). 사업보고서(4분기): 연간 − 같은 해 3분기 누적
                    (그 해 3분기보고서를 한 번 더 받는다). 전년 같은 분기도 같은 방식.
  revenueGrowth · earningsGrowth   최근 분기 3개월 ÷ 전년 같은 분기 − 1 (분수). 분모 ≤ 0 이면 None.
  totalRevenue · grossProfits · netIncomeToCommon · operatingCashflow   TTM (순이익은 지배주주 귀속).
  grossMargins · operatingMargins · profitMargins   TTM 이익 ÷ TTM 매출 (분수).
  returnOnEquity    TTM 지배주주 순이익 ÷ 최근 지배주주 자본.   returnOnAssets  TTM 당기순이익(전체) ÷ 최근 자산총계.
  currentRatio      유동자산 ÷ 유동부채.   quickRatio  (유동자산 − 재고자산) ÷ 유동부채 (재고 행이 없으면 None).
  freeCashflow      TTM 영업활동현금흐름 − |TTM 유형자산 취득| (야후의 levered FCF 와 정의가 다르다).
  marketCap         보통주 + 우선주 시가총액 (공공데이터포털, 전 영업일 — 실시간가가 있으면 보통주만 다시 잰다).
  trailingPE        marketCap ÷ TTM 지배주주 순이익 (순이익 ≤ 0 이면 None — 적자는 배수로 읽지 않는다).
  priceToBook       marketCap ÷ 최근 지배주주 자본 (자본잠식이면 None).
  trailingEps       공시 기본주당이익(보통주)의 TTM — 표시용. bookValue = 지배주주 자본 ÷ (보통+우선 상장주식수).
  priceToSalesTrailing12Months = marketCap ÷ TTM 매출.  revenuePerShare = TTM 매출 ÷ 상장주식수.
  dividendYieldPct  직전 사업보고서 보통주 주당 현금배당금 ÷ 가격 × 100. '-' 이고 총액도 '-'/0 이면 0.0.
  **None** 으로 두는 것: forwardPE·forwardEps·pegRatio(컨센서스는 공시가 아니다) · debtToEquity·totalDebt
  (차입금 계정이 회사마다 갈려 이자부부채를 안정적으로 못 모은다) · ebitda·ebitdaMargins·EV 배수(감가상각 계정이 갈린다).
  asOf              재무 기준 기간 'YYYY.MM.' (12월 결산 가정의 보고서 기간 말).

공시를 못 받으면(키 없음·한도·장애) 야후 info 를 그대로 두고 `financialsSource='yfinance'` 로 표시한다.
Trailing P/E 가 없으면 시가총액 ÷ netIncomeToCommon(TTM)으로만 잰다(`valuationSource='yahoo_derived'`).

캐시: 공시에서 읽은 값(가격 없는 부분)은 shared_cache `kr_official:valuation:v3:KR:<코드>`.
가장 최근에 끝난 기간의 보고서까지 들어 있으면 7일, 아직 제출 기한 안이라 새 보고서가 올 수 있으면 24시간.
실패는 30분 기억. 배수는 부를 때마다 그날 시가총액으로 다시 잰다.
호출 수: 종목당 처음 한 번 4~8회(보고서 후보 × 연결/별도 · 직전 사업보고서 · 4분기용 3분기보고서 · 배당).
"""
from __future__ import annotations

import logging
import math
import re
from datetime import date
from typing import Optional

logger = logging.getLogger(__name__)

_CACHE_VERSION = "v3"
_TTL = 24 * 3600              # 새 보고서가 올 수 있는 동안
_TTL_SETTLED = 7 * 86400      # 가장 최근에 끝난 기간의 보고서까지 받았다
_NEG_TTL = 30 * 60

# 밸류에이션 필드 (예전 이름) — 빈 결과에도 키가 언제나 다 있다.
_FIELDS = ("trailingPE", "forwardPE", "priceToBook", "trailingEps", "bookValue", "forwardEps")

# 한국 종목에서 공시로 **덮어쓰는** 야후 info 키 — 재무제표에서 나오는 값 전부. 공시가 성공하면 야후 값을
# 하나도 남기지 않는다 (모르면 None). 단위는 야후와 같다: 마진·성장률·ROE 는 분수, 배수는 배, 금액은 원.
FIN_KEYS = (
    "marketCap", "trailingPE", "forwardPE", "priceToBook", "trailingEps", "bookValue", "forwardEps",
    "pegRatio", "trailingPegRatio",
    "totalRevenue", "grossProfits", "netIncomeToCommon", "operatingCashflow", "freeCashflow",
    "ebitda", "totalDebt", "totalCash", "totalCashPerShare", "revenuePerShare",
    "grossMargins", "operatingMargins", "profitMargins", "ebitdaMargins",
    "revenueGrowth", "earningsGrowth", "earningsQuarterlyGrowth",
    "returnOnEquity", "returnOnAssets", "debtToEquity", "currentRatio", "quickRatio",
    "priceToSalesTrailing12Months", "enterpriseValue", "enterpriseToRevenue", "enterpriseToEbitda",
    "dividendRate", "payoutRatio",
)

_NUM = re.compile(r"^[+-]?\d+(?:\.\d+)?$")

_NI_OWNERS = "ifrs-full_ProfitLossAttributableToOwnersOfParent"
_EQ_OWNERS = "ifrs-full_EquityAttributableToOwnersOfParent"
_EQ_TOTAL = "ifrs-full_Equity"
_EPS_BASIC = "ifrs-full_BasicEarningsLossPerShare"
# 기본주당이익을 다른 표준계정으로 내는 회사 — 계속영업 EPS, 기본·희석 한 줄.
_EPS_IDS = (_EPS_BASIC, "ifrs-full_BasicAndDilutedEarningsLossPerShare",
            "ifrs-full_BasicEarningsLossPerShareFromContinuingOperations",
            "ifrs-full_BasicAndDilutedEarningsLossPerShareFromContinuingOperations")
_PERIOD_END = {"11013": "03", "11012": "06", "11014": "09", "11011": "12"}
_QUARTER = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
_FLOW = ("IS", "CIS")

# 계정 찾기: (표준계정 id 들, 계정명(공백 제거) 들, 재무제표 구분). id 가 먼저, 이름은 회사가 표준계정을 안 쓸 때.
_ACCT: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    # '영업수익'·'보험수익' 은 넣지 않는다 — 은행·보험·지주의 영업수익(이자·보험·배당 수익)은 매출과 뜻이 달라
    # 매출총이익률·P/S 가 엉뚱해진다 (통합 결정 2026-12-08: 금융업은 매출 None).
    "revenue": (("ifrs-full_Revenue", "ifrs-full_RevenueFromContractsWithCustomers"),
                ("매출액", "매출", "수익(매출액)", "매출및지분법손익"), _FLOW),
    "gross_profit": (("ifrs-full_GrossProfit",), ("매출총이익", "매출총이익(손실)"), _FLOW),
    "operating_income": (("dart_OperatingIncomeLoss",),
                         ("영업이익", "영업이익(손실)", "영업손익", "영업손실"), _FLOW),
    "ni_total": (("ifrs-full_ProfitLoss",),
                 ("당기순이익", "당기순이익(손실)", "분기순이익", "분기순이익(손실)", "반기순이익",
                  "반기순이익(손실)", "연결당기순이익", "연결분기순이익", "연결반기순이익"), _FLOW),
    "assets": (("ifrs-full_Assets",), ("자산총계",), ("BS",)),
    "current_assets": (("ifrs-full_CurrentAssets",), ("유동자산",), ("BS",)),
    "current_liabilities": (("ifrs-full_CurrentLiabilities",), ("유동부채",), ("BS",)),
    "inventories": (("ifrs-full_Inventories",), ("재고자산",), ("BS",)),
    "ocf": (("ifrs-full_CashFlowsFromUsedInOperatingActivities",),
            ("영업활동현금흐름", "영업활동으로인한현금흐름", "영업활동으로인한순현금흐름"), ("CF",)),
    "capex": (("ifrs-full_PurchaseOfPropertyPlantAndEquipment",), ("유형자산의취득",), ("CF",)),
}


def is_kr(sym: str) -> bool:
    return str(sym or "").upper().strip().endswith((".KS", ".KQ"))


def parse_number(text) -> Optional[float]:
    """'5.64배' · '31,809원' · '-66.99배' · '3.45%' → float. 'N/A'·'-'·'' → None."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    s = str(text).strip().replace(",", "")
    for suffix in ("배", "원", "%"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
            break
    if not _NUM.match(s):
        return None
    return float(s)


# ── 공시 재무 읽기 ───────────────────────────────────────────────────────────

def report_candidates(today: date, n: int = 4) -> list[tuple[int, str]]:
    """기간이 끝난 보고서 (사업연도, 보고서 코드) — 최근 기간부터 n 개. 12월 결산 기준.

    제출 기한(분·반기 45일, 사업 90일) 전이라 아직 없는 보고서는 013 으로 돌아오고 다음 후보로 넘어간다."""
    out: list[tuple[int, str]] = []
    y = today.year
    # (기간 말 월, 보고서) — 늦은 것부터
    order = ((12, "11011"), (9, "11014"), (6, "11012"), (3, "11013"))
    while len(out) < n:
        for month, code in order:
            end = date(y, month, 31 if month in (3, 12) else 30)
            if end < today:
                out.append((y, code))
                if len(out) >= n:
                    break
        y -= 1
    return out


def _norm(s) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def _rows_by(rows: list[dict], ids: tuple[str, ...], sj: tuple[str, ...]) -> list[dict]:
    return [r for r in rows if r.get("account_id") in ids and str(r.get("sj_div") or "") in sj]


def _pick(rows: list[dict], key: str) -> Optional[dict]:
    """`_ACCT[key]` 의 계정 행 하나. 표준계정 id 가 먼저, 없으면 정해진 계정명. 못 찾으면 None."""
    if not rows:
        return None
    ids, names, sj = _ACCT[key]
    cand = sorted((r for r in rows if str(r.get("sj_div") or "") in sj),
                  key=lambda r: sj.index(str(r.get("sj_div"))))        # IS 가 CIS 보다 먼저
    for r in cand:
        if r.get("account_id") in ids:
            return r
    for r in cand:
        if _norm(r.get("account_nm")) in names:
            return r
    return None


def _pick_eps(rows: list[dict]) -> Optional[dict]:
    """기본주당이익 행. '보통주'/'우선주' 로 갈리면 보통주, 우선주 행은 고르지 않는다.

    표준계정 id 순서(`_EPS_IDS`, 기본 EPS 가 먼저)로 찾고, 없으면(표준계정 미사용) 계정명에 '기본' 과 '주당'
    이 있는 행 — '희석' 만 있는 행은 쓰지 않는다. 계속영업 EPS 는 중단영업이 있으면 전체 EPS 와 다르므로
    기본 EPS 가 없을 때만 쓴다."""
    def _ok(r):
        return "우선주" not in str(r.get("account_nm") or "")

    def _best(cand):
        cand = [r for r in cand if _ok(r)]
        common = [r for r in cand if "보통주" in str(r.get("account_nm") or "")]
        return (common or cand or [None])[0]

    for aid in _EPS_IDS:
        r = _best(_rows_by(rows, (aid,), _FLOW))
        if r is not None:
            return r
    named = [r for r in rows if str(r.get("sj_div") or "") in _FLOW
             and "기본" in _norm(r.get("account_nm")) and "주당" in _norm(r.get("account_nm"))
             and "중단" not in _norm(r.get("account_nm"))]
    named.sort(key=lambda r: "계속" in _norm(r.get("account_nm")))      # 전체 EPS 가 계속영업 EPS 보다 먼저
    return _best(named)


def _pick_ni(rows: list[dict]) -> "tuple[Optional[dict], str]":
    """지배기업 소유주 귀속 순이익 행 (없으면 — 별도재무제표 등 — 당기순이익 전체)."""
    r = _rows_by(rows, (_NI_OWNERS,), _FLOW)
    if r:
        return r[0], "owners"
    named = [x for x in rows if str(x.get("sj_div") or "") in _FLOW
             and "지배기업" in str(x.get("account_nm") or "") and "비지배" not in str(x.get("account_nm") or "")
             and "소유주" in str(x.get("account_nm") or "")]
    if named:
        return named[0], "owners"
    r = _pick(rows, "ni_total")
    return (r, "total") if r is not None else (None, "")


def _pick_equity(rows: list[dict]) -> Optional[dict]:
    r = _rows_by(rows, (_EQ_OWNERS,), ("BS",))
    if r:
        return r[0]
    named = [x for x in rows if str(x.get("sj_div") or "") == "BS"
             and "지배기업" in str(x.get("account_nm") or "") and "비지배" not in str(x.get("account_nm") or "")]
    if named:
        return named[0]
    r = _rows_by(rows, (_EQ_TOTAL,), ("BS",))
    if r:
        return r[0]
    named = [x for x in rows if str(x.get("sj_div") or "") == "BS" and _norm(x.get("account_nm")) == "자본총계"]
    return named[0] if named else None


def _amt(row: Optional[dict], *fields: str) -> Optional[float]:
    from backend.services.opendart import to_amount
    if row is None:
        return None
    for f in fields:
        v = to_amount(row.get(f))
        if v is not None:
            return v
    return None


def _ytd(row: Optional[dict], reprt: str, *, cf: bool = False) -> Optional[float]:
    """보고서 기간의 누적(YTD) 금액. 1분기는 3개월 = 누적. 현금흐름표는 분·반기도 thstrm_amount 가 누적이다."""
    if reprt == "11011":
        return _amt(row, "thstrm_amount")
    if cf or reprt == "11013":
        return _amt(row, "thstrm_add_amount", "thstrm_amount")
    return _amt(row, "thstrm_add_amount")


def _prior_ytd(row: Optional[dict], reprt: str, *, cf: bool = False) -> Optional[float]:
    """전년 같은 기간 누적. 1분기는 전년 1분기 3개월(frmtrm_q_amount)도 같은 값. 현금흐름표는 frmtrm_amount."""
    if cf:
        return _amt(row, "frmtrm_add_amount", "frmtrm_amount")
    if reprt == "11013":
        return _amt(row, "frmtrm_add_amount", "frmtrm_q_amount")
    return _amt(row, "frmtrm_add_amount")


def _ttm(latest: Optional[dict], reprt: str, prior_fy: Optional[dict], *,
         cf: bool = False) -> "tuple[Optional[float], str]":
    """(TTM 값, 기준 'TTM'|'FY'|''). 사업보고서면 그 해, 분·반기면 누적 + 직전 연도 − 전년 같은 기간.
    직전 사업보고서·전년 누적이 빠지면 TTM 이라 부르지 않고 직전 사업연도 값('FY')으로만."""
    if latest is None and prior_fy is None:
        return None, ""
    if reprt == "11011":
        v = _amt(latest, "thstrm_amount")
        return v, "TTM" if v is not None else ""
    ytd, prior = _ytd(latest, reprt, cf=cf), _prior_ytd(latest, reprt, cf=cf)
    fy = _amt(prior_fy, "thstrm_amount")
    if ytd is not None and prior is not None and fy is not None:
        return ytd + fy - prior, "TTM"
    if fy is not None:
        return fy, "FY"
    return None, ""


def _quarter(latest: Optional[dict], reprt: str, q3: Optional[dict]) -> "tuple[Optional[float], Optional[float]]":
    """(최근 분기 3개월, 전년 같은 분기 3개월) — 손익 계정만.

    4분기(사업보고서)는 따로 공시되지 않는다: 연간 − 같은 해 3분기 누적, 전년도 전년 연간 − 전년 3분기 누적."""
    if latest is None:
        return None, None
    if reprt == "11011":
        fy, pfy = _amt(latest, "thstrm_amount"), _amt(latest, "frmtrm_amount")
        q3c, pq3c = _amt(q3, "thstrm_add_amount"), _amt(q3, "frmtrm_add_amount")
        cur = fy - q3c if fy is not None and q3c is not None else None
        prev = pfy - pq3c if pfy is not None and pq3c is not None else None
        return cur, prev
    prev_fields = ("frmtrm_q_amount", "frmtrm_add_amount") if reprt == "11013" else ("frmtrm_q_amount",)
    return _amt(latest, "thstrm_amount"), _amt(latest, *prev_fields)


def _growth(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev <= 0:
        return None
    return round(cur / prev - 1.0, 6)


def _annual(rows: list[dict], year: int) -> dict:
    """사업보고서 한 건 → {연도: {total_revenue, gross_profit, operating_income, net_income}} (최근 3개년).
    순이익은 지배주주 귀속(없으면 전체). 값이 하나도 없는 해는 넣지 않는다."""
    out: dict = {}
    if not rows:
        return out
    rev, gp, oi = _pick(rows, "revenue"), _pick(rows, "gross_profit"), _pick(rows, "operating_income")
    ni = _pick_ni(rows)[0]
    for off, field in ((0, "thstrm_amount"), (1, "frmtrm_amount"), (2, "bfefrmtrm_amount")):
        d = {"total_revenue": _amt(rev, field), "gross_profit": _amt(gp, field),
             "operating_income": _amt(oi, field), "net_income": _amt(ni, field)}
        if any(v is not None for v in d.values()):
            out[str(year - off)] = d
    return out


_FIN_MARKERS_ID = ("InterestIncome", "RevenueFromInterest", "InsuranceRevenue", "InsuranceServiceResult",
                   "FeeAndCommissionIncome")
_FIN_MARKERS_NM = ("이자수익", "보험수익", "보험서비스결과", "수수료수익", "순이자이익")


def _is_financial_statement(rows: list[dict]) -> bool:
    """손익계산서가 금융업 모양인가 (이자수익·보험수익·수수료수익 행이 있고 매출액 행이 없다)."""
    flow = [r for r in rows if str(r.get("sj_div") or "") in _FLOW]
    if any(r.get("account_id") in _ACCT["revenue"][0] for r in flow):
        return False
    return any(any(m in str(r.get("account_id") or "") for m in _FIN_MARKERS_ID)
               or any(m in _norm(r.get("account_nm")) for m in _FIN_MARKERS_NM) for r in flow)


def _currency_ok(rows: list[dict]) -> bool:
    curs = {str(r.get("currency") or "").upper() for r in rows if r.get("currency")}
    return not curs or curs == {"KRW"}


def _statements(corp: str, year: int, reprt: str, fs_divs=("CFS", "OFS")) -> "tuple[list[dict], str] | None":
    """(행들, fs_div) — 연결 우선, 없으면 별도. 둘 다 013 이면 None."""
    from backend.services import opendart
    for fs in fs_divs:
        try:
            return opendart.financial_all(corp, year, reprt, fs), fs
        except opendart.DartNoData:
            continue
    return None


def _same_fs(corp: str, year: int, reprt: str, fs: str) -> list[dict]:
    """같은 재무제표 구분(fs)의 다른 보고서. 없으면 [] (013 은 관측이다 — 신규 상장·연결 시작 첫해)."""
    from backend.services import opendart
    try:
        return opendart.financial_all(corp, year, reprt, fs)
    except opendart.DartNoData:
        logger.info("공시 재무: %s %d %s %s 이 없다 — 그 값 없이", corp, year, reprt, fs)
        return []


def _dividend_per_share(corp: str, years: list[int]) -> "tuple[Optional[float], Optional[int]]":
    """직전 사업보고서의 보통주 주당 현금배당금(원). 무배당이 공시됐으면 0.0. 못 읽으면 (None, None)."""
    from backend.services import opendart
    for y in years:
        try:
            rows = opendart.dividend(corp, y)
        except opendart.DartNoData:
            continue

        def _se(r):
            return re.sub(r"\s+", "", str(r.get("se") or ""))

        def _knd(r):
            return str(r.get("stock_knd") or "").strip()

        dps_rows = [r for r in rows if _se(r).startswith("주당현금배당금") and "우선주" not in _knd(r)]
        dps_rows.sort(key=lambda r: 0 if "보통주" in _knd(r) else 1)
        if not dps_rows:
            logger.warning("배당 공시에 주당 현금배당금 행이 없다 (%s %d) — 배당수익률 모름", corp, y)
            return None, y
        raw = str(dps_rows[0].get("thstrm") or "").strip()
        dps = opendart.to_amount(raw)
        if dps is not None:
            return (dps if dps >= 0 else None), y
        total = [r for r in rows if _se(r).startswith("현금배당금총액")]
        total_v = opendart.to_amount((total[0].get("thstrm") if total else None))
        total_raw = str((total[0].get("thstrm") if total else "") or "").strip()
        if raw in ("-", "") and total and (total_raw in ("-", "") or total_v == 0):
            return 0.0, y            # 무배당이 공시됐다
        return None, y
    return None, None


def fetch_official_fundamentals(code: str, today: Optional[date] = None) -> Optional[dict]:
    """공시에서 읽은 **가격 없는** 재무 — 위 머리말의 정의. 고유번호가 없거나 보고서를 하나도 못 찾으면 None
    (로그). 키 없음·한도는 예외(DartError). 계정을 못 찾은 값은 None.

    돌려주는 키: eps_ttm · eps_basis · ni_ttm(지배주주) · ni_basis · ni_total_ttm · revenue_ttm ·
    gross_profit_ttm · operating_income_ttm · ocf_ttm · capex_ttm · ttm_basis · fy_year · equity(지배주주) ·
    assets · current_assets · current_liabilities · inventories · quarter('2026Q3') · revenue_q · revenue_q_prev ·
    operating_income_q · operating_income_q_prev · ni_q · ni_q_prev · annual · fs_div · report · asOf · settled ·
    dps · dps_year · is_stock."""
    from backend.services import opendart
    from backend.services.market_calendar import now_kst

    today = today or now_kst().date()
    corp = opendart.corp_code_for(code)
    if corp is None:
        codes = opendart.corp_codes()
        if codes is None:
            raise opendart.DartUnavailable("Open DART 고유번호 목록을 받지 못했다")
        return None
    cands = report_candidates(today)
    latest = None
    for year, reprt in cands:
        got = _statements(corp, year, reprt)
        if got is not None:
            latest = (year, reprt, got[0], got[1])
            break
    if latest is None:
        logger.warning("공시 재무: 최근 보고서 4개가 모두 없다 (%s, %s)", code, corp)
        return None
    year, reprt, rows, fs = latest
    if not _currency_ok(rows):
        logger.warning("공시 재무: 원화가 아닌 재무제표 (%s %s) — 쓰지 않는다", code,
                       sorted({r.get('currency') for r in rows}))
        return None
    # 직전 사업보고서 (TTM · 3개년 표) / 4분기 계산용 같은 해 3분기보고서
    prior_rows = _same_fs(corp, year - 1, "11011", fs) if reprt != "11011" else []
    q3_rows = _same_fs(corp, year, "11014", fs) if reprt == "11011" else []
    fy_rows, fy_year = (rows, year) if reprt == "11011" else (prior_rows, year - 1)

    def flow(key: str, *, cf: bool = False):
        return _ttm(_pick(rows, key), reprt, _pick(prior_rows, key) if prior_rows else None, cf=cf)

    eps_ttm, eps_basis = _ttm(_pick_eps(rows), reprt, _pick_eps(prior_rows) if prior_rows else None)
    ni_row, ni_kind = _pick_ni(rows)
    ni_ttm, ni_basis = _ttm(ni_row, reprt, _pick_ni(prior_rows)[0] if prior_rows else None)
    ni_total_ttm, _ = flow("ni_total")
    revenue_ttm, rev_basis = flow("revenue")
    gp_ttm, _ = flow("gross_profit")
    oi_ttm, _ = flow("operating_income")
    ocf_ttm, _ = flow("ocf", cf=True)
    capex_ttm, _ = flow("capex", cf=True)

    rq = _quarter(_pick(rows, "revenue"), reprt, _pick(q3_rows, "revenue"))
    oq = _quarter(_pick(rows, "operating_income"), reprt, _pick(q3_rows, "operating_income"))
    nq = _quarter(ni_row, reprt, _pick_ni(q3_rows)[0] if q3_rows else None)

    eq = _amt(_pick_equity(rows), "thstrm_amount")
    dps, dps_year = _dividend_per_share(corp, [today.year - 1, today.year - 2])
    fin_co = _is_financial_statement(rows)
    missing = [k for k, v in (("매출", revenue_ttm), ("영업이익", oi_ttm), ("순이익", ni_ttm),
                              ("자본", eq), ("EPS", eps_ttm)) if v is None
               and not (fin_co and k in ("매출", "영업이익"))]
    if fin_co and (revenue_ttm is None or oi_ttm is None):
        # 은행·보험·금융지주에는 '매출'·'영업이익(매출 − 원가 − 판관비)' 개념이 없다 — 정상. 매출 None.
        logger.info("공시 재무: 금융업 손익 구조 — 매출·영업이익은 None (%s %d %s %s)", code, year, reprt, fs)
    if missing:
        logger.warning("공시 재무: %s 를 못 읽었다 (%s %d %s %s) — 그 값은 None. 계정 모양을 확인하라",
                       "·".join(missing), code, year, reprt, fs)
    return {
        "eps_ttm": eps_ttm, "eps_basis": eps_basis or None,
        "ni_ttm": ni_ttm, "ni_basis": (ni_basis + ("" if ni_kind == "owners" else "_total")) if ni_basis else None,
        "ni_total_ttm": ni_total_ttm,
        "revenue_ttm": revenue_ttm, "gross_profit_ttm": gp_ttm, "operating_income_ttm": oi_ttm,
        "ocf_ttm": ocf_ttm, "capex_ttm": capex_ttm,
        "ttm_basis": rev_basis or eps_basis or ni_basis or None, "fy_year": fy_year,
        "equity": eq,
        "assets": _amt(_pick(rows, "assets"), "thstrm_amount"),
        "current_assets": _amt(_pick(rows, "current_assets"), "thstrm_amount"),
        "current_liabilities": _amt(_pick(rows, "current_liabilities"), "thstrm_amount"),
        "inventories": _amt(_pick(rows, "inventories"), "thstrm_amount"),
        "quarter": f"{year}Q{_QUARTER[reprt]}",
        "revenue_q": rq[0], "revenue_q_prev": rq[1],
        "operating_income_q": oq[0], "operating_income_q_prev": oq[1],
        "ni_q": nq[0], "ni_q_prev": nq[1],
        "annual": _annual(fy_rows, fy_year),
        "fs_div": fs, "report": f"{year}:{reprt}",
        "asOf": f"{year}.{_PERIOD_END[reprt]}.",
        "settled": (year, reprt) == cands[0],
        "dps": dps, "dps_year": dps_year, "is_stock": True,
    }


# ── 시가총액과 합치기 ─────────────────────────────────────────────────────────

def _issues(code: str, rows: dict) -> "tuple[Optional[dict], list[dict]]":
    """(보통주 행, 같은 회사의 우선주 행들). 우선주 코드는 보통주 코드의 앞 5자리를 같이 쓴다 (005930 · 005935)."""
    head = code[:5]
    common, others = None, []
    for t, r in rows.items():
        c = str(t).split(".")[0]
        if c[:5] != head or not isinstance(r, dict):
            continue
        if c == code:
            common = r
        else:
            others.append(r)
    return common, others


def _f(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _share_count(code: str, rows: dict) -> Optional[float]:
    """보통주 + 우선주 상장주식수."""
    common, others = _issues(code, rows)
    n = [v for v in (_f(r.get("shares")) for r in ([common] if common else []) + others) if v and v > 0]
    return sum(n) if n else None


def _market_caps(code: str, rows: dict) -> "tuple[Optional[float], float]":
    """(보통주 시가총액, 우선주 시가총액 합). 시가총액이 비면 종가 × 상장주식수."""
    def cap(r):
        m = _f(r.get("mcap"))
        if m and m > 0:
            return m
        px, n = _f(r.get("close")), _f(r.get("shares"))
        return px * n if px and n and px > 0 and n > 0 else None
    common, others = _issues(code, rows)
    return (cap(common) if common else None), sum(c for c in (cap(r) for r in others) if c)


def _div(a: Optional[float], b: Optional[float], *, pos: bool = True, nd: int = 6) -> Optional[float]:
    """a ÷ b. b 가 0 이하(pos)거나 어느 쪽이든 모르면 None."""
    if a is None or b is None or (b <= 0 if pos else b == 0):
        return None
    return round(a / b, nd)


def ratios(fund: dict, price: Optional[float], shares: Optional[float], mcap: Optional[float] = None) -> dict:
    """공시 값 + 가격·시가총액 → 야후 info 와 같은 키·단위의 사전 (`FIN_KEYS` + 표시용 키).
    계산 불가는 None (0 으로 위장하지 않는다). `mcap` 을 모르면 가격 × 주식 수로 근사."""
    out: dict = {k: None for k in FIN_KEYS}
    out.update({"dividendYieldPct": None, "asOf": fund.get("asOf"), "isStock": bool(fund.get("is_stock")),
                "epsBasis": fund.get("eps_basis"), "annual_data": {}, "fsDiv": fund.get("fs_div"),
                "growthQuarter": fund.get("quarter"), "ttmBasis": fund.get("ttm_basis"),
                "fyYear": fund.get("fy_year")})
    if not fund.get("is_stock"):
        return out
    px = _f(price) if _f(price) and _f(price) > 0 else None
    if mcap is None and px is not None and shares:
        mcap = px * shares
    g = fund.get
    eps, ni, eq, dps, rev = g("eps_ttm"), g("ni_ttm"), g("equity"), g("dps"), g("revenue_ttm")
    out["annual_data"] = dict(g("annual") or {})
    out["marketCap"] = round(mcap) if mcap else None
    out["trailingEps"] = eps
    out["trailingPE"] = _div(mcap, ni) if ni is not None and ni > 0 else None
    if out["trailingPE"] is None and ni is None and eps is not None and eps > 0 and px is not None:
        out["trailingPE"] = round(px / eps, 4)            # 순이익 행이 없을 때만 — 가격 ÷ EPS
    if eq is not None and shares:
        out["bookValue"] = round(eq / shares, 2)
    out["priceToBook"] = _div(mcap, eq) if eq is not None and eq > 0 else None
    if dps is not None and px is not None:
        out["dividendYieldPct"] = round(dps / px * 100.0, 4)
    out["dividendRate"] = dps
    out["payoutRatio"] = _div(dps, eps) if dps is not None and eps is not None and eps > 0 else None
    out["totalRevenue"] = rev
    out["grossProfits"] = g("gross_profit_ttm")
    out["netIncomeToCommon"] = ni
    out["operatingCashflow"] = g("ocf_ttm")
    ocf, capex = g("ocf_ttm"), g("capex_ttm")
    out["freeCashflow"] = ocf - abs(capex) if ocf is not None and capex is not None else None
    out["revenuePerShare"] = _div(rev, shares, nd=2)
    out["grossMargins"] = _div(g("gross_profit_ttm"), rev)
    out["operatingMargins"] = _div(g("operating_income_ttm"), rev)
    out["profitMargins"] = _div(ni, rev)
    out["revenueGrowth"] = _growth(g("revenue_q"), g("revenue_q_prev"))
    out["earningsGrowth"] = out["earningsQuarterlyGrowth"] = _growth(g("ni_q"), g("ni_q_prev"))
    out["returnOnEquity"] = _div(ni, eq)
    out["returnOnAssets"] = _div(g("ni_total_ttm") if g("ni_total_ttm") is not None else ni, g("assets"))
    ca, cl, inv = g("current_assets"), g("current_liabilities"), g("inventories")
    out["currentRatio"] = _div(ca, cl, nd=4)
    out["quickRatio"] = _div(ca - inv, cl, nd=4) if ca is not None and inv is not None else None
    out["priceToSalesTrailing12Months"] = _div(mcap, rev, nd=4)
    return out


def _cache_key(code: str) -> str:
    # 시장을 키에 넣는다 (§2.1) — 종목코드 6자리는 시장을 말해 주지 않는다.
    return f"kr_official:valuation:{_CACHE_VERSION}:KR:{code}"


def _not_a_stock() -> dict:
    return {"is_stock": False, "asOf": None}


def _fund_ttl(fund) -> float:
    """가장 최근에 끝난 기간의 보고서까지 들어 있으면 7일 — 다음 보고서는 다음 분기 말 뒤에야 나온다.
    아니면(제출 기한 안 · 늦게 내는 회사) 24시간마다 다시 본다."""
    if isinstance(fund, dict) and (fund.get("settled") or not fund.get("is_stock")):
        return _TTL_SETTLED
    return _TTL


def fetch_kr_valuation(sym: str, live_price: Optional[float] = None) -> Optional[dict]:
    """한국 종목 재무·밸류에이션 (`ratios` 의 모양 + price · priceAsOf · shares · mcapCommon · mcapOther).
    실패하면 None + 경고 로그.

    시가총액·가격은 공공데이터포털 주식시세(전 영업일). `live_price` 를 주면 보통주 시가총액을
    그 가격으로 다시 재고(우선주는 전 영업일 그대로) 배수·배당수익률도 그 값으로 잰다.
    ETF·ETN 처럼 공시 재무가 없는 상품은 '해당 없음'(전부 None, isStock False) 으로 성공한다."""
    from backend.services import datagokr, opendart, shared_cache

    code = str(sym).upper().strip().split(".")[0]
    if not (len(code) == 6 and code.isalnum()):
        logger.warning("한국 밸류에이션: 한국 종목코드가 아니다 (%s)", sym)
        return None

    def _fetch():
        try:
            fund = fetch_official_fundamentals(code)
        except opendart.DartError as e:
            logger.warning("한국 밸류에이션: Open DART 를 쓸 수 없다 (%s): %s", sym, e)
            return None
        if fund is None:
            from backend.services.korea_universe import is_fund
            if is_fund(f"{code}.KS") or is_fund(f"{code}.KQ"):
                return _not_a_stock()
            return None
        return fund

    fund = shared_cache.get_or_fetch(_cache_key(code), _fetch, ttl=_TTL_SETTLED, ttl_of=_fund_ttl,
                                     neg_ttl=_NEG_TTL, label=f"한국 공시 재무({code})")
    if not isinstance(fund, dict):
        return None
    table = datagokr.stock_table()
    rows = (table or {}).get("rows") or {}
    common, _ = _issues(code, rows)
    close = _f((common or {}).get("close"))
    mcap_c, mcap_o = _market_caps(code, rows) if rows else (None, 0.0)
    shares = _share_count(code, rows) if rows else None
    if table is None and fund.get("is_stock"):
        logger.warning("한국 밸류에이션: 주식시세(시가총액·주식수)를 못 받아 배수를 만들지 않는다 (%s)", sym)
    price, mcap = close, (mcap_c + mcap_o if mcap_c else None)
    live = _f(live_price)
    if live and live > 0 and close and close > 0 and mcap_c:
        price, mcap = live, mcap_c * live / close + mcap_o
    out = ratios(fund, price, shares, mcap)
    out.update({"price": price, "priceAsOf": (table or {}).get("basDt"), "shares": shares,
                "mcapCommon": mcap_c, "mcapOther": mcap_o})
    return out


def _derived_trailing_pe(info: dict) -> Optional[float]:
    """야후 info 안의 값으로 Trailing P/E = 시가총액 ÷ 최근 4분기 순이익.

    netIncomeToCommon 은 TTM 이다 (삼성전자 212.87조 = 최근 네 분기 순이익의 합, 실측).
    """
    def _f(x):
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        return v if v == v else None

    mcap, ni = _f(info.get("marketCap")), _f(info.get("netIncomeToCommon"))
    cur, fin = info.get("currency"), info.get("financialCurrency")
    if mcap is None or mcap <= 0 or ni is None or ni <= 0:
        return None
    if not cur or cur != fin:
        return None
    return round(mcap / ni, 4)


def _is_zero(x) -> bool:
    try:
        return float(x) == 0.0
    except (TypeError, ValueError):
        return False


def _live_price(info: dict) -> Optional[float]:
    for k in ("currentPrice", "regularMarketPrice"):
        try:
            v = float(info.get(k))
        except (TypeError, ValueError):
            continue
        if math.isfinite(v) and v > 0 and str(info.get("currency") or "KRW").upper() == "KRW":
            return v
    return None


def apply_kr_valuation(sym: str, info: Optional[dict]) -> dict:
    """한국 종목이면 info 의 **재무제표·밸류에이션 키(`FIN_KEYS`)를 공시 값으로 바꾼 새 사전**을 돌려준다.

    - 야후 `pegRatio`·`trailingPegRatio`·`forwardPE`·`forwardEps` 는 언제나 버린다 (컨센서스·엉터리 값).
    - 야후 `dividendYield` 도 언제나 버린다 — 마지막 배당을 연 횟수만큼 곱해 연환산해서
      특별배당이 마지막이면 ×4 가 된다 (삼성전자 10.05·10.28%, 실지급 기준 약 3.1%, ISSUES D-1).
      대신 공시 배당수익률(퍼센트)을 `dividendYield`·`krDividendYield` 에 싣는다.
      최근 12개월 실지급 계산이 있으면 그쪽이 먼저다 (`reconcile_kr_dividend_yield`).
    - 공시 성공(주식): `FIN_KEYS` 전부를 공시 값으로 덮는다 — 공시로 못 만드는 값은 None 이지 야후 값이 아니다.
      시가총액만은 공공데이터포털 표를 못 받았을 때 야후 값을 둔다(`marketCapSource`). info 에 실시간가가
      있으면 그 가격으로 보통주 시가총액·배수·배당수익률을 다시 잰다. 3개년 연간 실적(`annual_data`),
      연결/별도(`fsDiv`), 기준 기간(`valuationAsOf`), 성장률 기준 분기(`growthQuarter`), `financialsSource='DART'`.
      야후에 남는 키: beta · fiftyTwoWeekHigh/Low · target*Price · numberOfAnalystOpinions · recommendation* · 회사 정보.
    - 공시 실패: 야후 info 를 그대로 두고 `financialsSource='yfinance'`. trailingPE 가 없으면 시총 ÷ TTM 순이익.
      배당수익률은 None (모름) — 야후 값으로 메우지 않는다.
    미국·그 밖 종목은 그대로 돌려준다.
    """
    info = dict(info or {})
    if not is_kr(sym):
        return info
    yahoo_dy = info.get("dividendYield")
    for k in ("pegRatio", "trailingPegRatio", "forwardPE", "forwardEps", "dividendYield"):
        info[k] = None

    val = fetch_kr_valuation(sym, live_price=_live_price(info))
    if val is not None:
        is_stock = bool(val.get("isStock"))
        if is_stock:
            yahoo_mcap = info.get("marketCap")
            for k in FIN_KEYS:
                info[k] = val.get(k)
            info["marketCapSource"] = "datagokr" if val.get("marketCap") is not None else None
            if info["marketCap"] is None and yahoo_mcap is not None:
                info["marketCap"], info["marketCapSource"] = yahoo_mcap, "yfinance"
            info["annual_data"] = val.get("annual_data") or {}
            info["financialsSource"] = "DART"
            info["fsDiv"] = val.get("fsDiv")
            info["growthQuarter"] = val.get("growthQuarter")
            info["ttmBasis"] = val.get("ttmBasis")
            info["fyYear"] = val.get("fyYear")
            info["epsBasis"] = val.get("epsBasis")
            info["priceAsOf"] = val.get("priceAsOf")
        else:
            for field in _FIELDS:
                info[field] = None
        info["krDividendYield"] = val.get("dividendYieldPct")
        info["dividendYield"] = val.get("dividendYieldPct")
        # 무배당 공시가 없는데(None) 야후가 0.0 이고 주식이면 0% — 야후가 버려지는 이유(특별배당 ×4)는 0 에는
        # 해당하지 않는다. ETF 는 isStock 이 False 라 여기 들지 않는다.
        if val.get("dividendYieldPct") is None and is_stock and _is_zero(yahoo_dy):
            info["dividendYield"] = 0.0
        info["valuationSource"] = "dart"
        info["valuationAsOf"] = val.get("asOf")
        info["valuationIsStock"] = is_stock
        return info

    info["financialsSource"] = "yfinance"
    if info.get("trailingPE") is None:
        info["trailingPE"] = _derived_trailing_pe(info)
    info["valuationSource"] = "yahoo_derived" if info.get("trailingPE") is not None else None
    if info["valuationSource"] is None:
        logger.warning("한국 종목 P/E 를 구하지 못했다 (%s) — 공시 실패 · 야후 순이익 없음/적자. "
                       "N/A 로 나간다", sym)
    return info


# ── 배당수익률 (종목 상세와 같은 출처) ─────────────────────────────────────────
#
# 종목 상세(routers/ticker `_kr_dividend_yield`)는 최근 12개월 실지급 ÷ 현재가를 먼저 쓰고,
# 배당 이력을 못 받았을 때만 공시 배당수익률(직전 사업보고서 주당 배당금 ÷ 가격)로 채운다. 종목 리포트도 같은 순서를 따른다 —
# 같은 날 같은 종목이 리포트 10.28% · 상세 3.14% 로 나갔다 (QA 2026-11-30, 리포트가 야후
# `dividendYield` 를 썼다).
#
# 두 출처는 기준이 조금 다르다 (실지급 12개월 vs 공시 직전 결산 DPS) — 3.14 vs 3.45 정도는
# 정상이다. 그러나 둘이 몇 배씩 벌어지면 어느 쪽이 맞는지 여기서 알 수 없다. 그 숫자를
# 리포트에 실으면 모델이 근거로 삼아 논조를 세우므로, 모름(None)으로 내리고 경고를 남긴다.
_DY_MAX_RATIO = 2.0        # 큰 쪽 ÷ 작은 쪽
_DY_MIN_GAP_PP = 1.5       # 그리고 차이가 이 %p 이상


def reconcile_kr_dividend_yield(sym: str, ttm_pct: Optional[float],
                                disclosed_pct: Optional[float], *,
                                no_payment_history: bool = False,
                                disclosed_ok: bool = False) -> Optional[float]:
    """한국 종목 배당수익률(%). 실지급 12개월(`ttm_pct`) → 공시(`disclosed_pct`, 직전 사업보고서 주당 배당금 ÷ 가격) 순.

    - 둘 다 있는데 크게 어긋나면(_DY_MAX_RATIO 배 이상 · _DY_MIN_GAP_PP %p 이상) None + 경고.
    - 실지급이 0 인데 공시가 양수면 차이가 작아도 어긋남이다 — 측정된 0 을 싣지 않고
      공시 값을 쓴다 (배당락일이 밀린 연 1회 배당주가 0.00% [A] 로 나갔다, QA 2026-11-30).
    - `no_payment_history`: 배당 이력 조회는 **성공했고** 지급이 한 번도 없다. 공시도
      조회에 성공해(`disclosed_ok` — 주식으로 확인됨) 배당 없음·0 이면 '무배당' 이 확인된 것이다 → 0.0.
      이력 조회가 실패했거나(None) 공시 조회가 실패했으면 모름(None) — §2.3: 실패와 빈 값은 다르다.
      (야후가 배당주의 이력을 비워 주는 일이 있어, 빈 이력 하나만으로는 0 으로 읽지 않는다.)
    """
    def _f(x):
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) and v >= 0 else None

    ttm, nav = _f(ttm_pct), _f(disclosed_pct)
    if ttm is not None and nav is not None:
        if ttm == 0 and nav > 0:
            logger.warning("한국 배당수익률: 12개월 실지급 0%% 인데 공시 %.2f%% (%s) — 배당락일이 "
                           "밀렸거나 이력이 빠졌다. 공시 값을 쓴다", nav, sym)
            return nav
        hi, lo = max(ttm, nav), min(ttm, nav)
        if hi - lo >= _DY_MIN_GAP_PP and (lo <= 0 or hi / lo >= _DY_MAX_RATIO):
            logger.warning("한국 배당수익률 출처가 크게 어긋난다 (%s: 12개월 실지급 %.2f%% · 공시 "
                           "%.2f%%) — 어느 쪽도 싣지 않고 N/A 로 둔다", sym, ttm, nav)
            return None
        return ttm
    if ttm is not None:
        return ttm
    if no_payment_history and disclosed_ok and (nav is None or nav == 0):
        return 0.0
    return nav
