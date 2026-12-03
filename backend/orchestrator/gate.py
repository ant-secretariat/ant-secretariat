"""관문1: 종목 확정 + 경로별 실행 조건 (오케스트레이터 기획서 5장). 세 탭이 같이 쓴다.

판정 순서(5.2): 조회 실패 503 → 개수 초과(토론) → not_found·ambiguous → 미커버 → 실행 조건(no_data) → 통과.
거절은 rejected 봉투 + 미커버 로그(gate=1), 조회 실패는 UpstreamUnavailableError(503)다. "데이터 없음"으로 읽지 않는다.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Optional

from contracts.envelope import make_reason, rejected, response_meta
from core.errors import UpstreamUnavailableError
from orchestrator.requirements import ROUTE_REQUIREMENTS, check_coverage
from orchestrator.uncovered import log_uncovered_query
from tools.registry import invoke

CALLER = "orchestrator"
LOOKUP_FAILED = "종목 정보를 불러오지 못했어요. 잠시 후 다시 시도해 주세요."
MESSAGES = {
    "company_not_found": "회사 이름을 찾지 못했어요. 목록에서 종목을 골라 주세요.",
    "too_many_companies": "한 번에 비교할 수 있는 종목은 2개까지예요. 2개를 골라 주세요.",
    "uncovered_company": "아직 분석을 지원하지 않는 종목이에요. 비슷한 종목을 골라 보세요.",
    "partial_coverage": "한 종목은 아직 분석을 지원하지 않아요. 지원하는 종목만 분석해 볼까요?",
    "no_data": "이 분석에 쓸 데이터가 아직 없어요. 비슷한 종목을 골라 보세요.",
}


@dataclass
class GateResult:
    companies: list[dict] = field(default_factory=list)       # 계약 CompanyContext (ticker, company, sector, tier)
    data_status: dict[str, dict] = field(default_factory=dict)  # ticker → DataStatus
    resolved: dict[str, dict] = field(default_factory=dict)     # ticker → resolve_company 결과 (is_preferred 등)
    mentioned_in_query: Optional[bool] = None                   # precheck에 그대로. 판정 불가면 None(R13)
    envelope: Optional[dict] = None                             # 거절이면 rejected 봉투

    @property
    def rejected(self) -> bool:
        return self.envelope is not None

    @property
    def mode(self) -> str:
        return "compare" if len(self.companies) == 2 else "single"


def _context(r: dict) -> dict:
    return {"ticker": r["ticker"], "company": r["company"], "sector": r.get("sector") or "", "tier": r.get("tier") or "T0"}


def _candidate(r: dict) -> dict:
    return {"ticker": r["ticker"], "company": r["company"]}  # sector·market_cap은 비워 둔다(4.1)


async def alternatives_for(ticker: str) -> list[dict]:
    result = await invoke("suggest_alternatives", {"ticker": ticker, "n": 3}, caller=CALLER)
    alternatives = (result.data or {}).get("alternatives")
    if result.error or not alternatives:  # 대안을 못 고르면 공통 오류 화면(503)으로(4.1)
        raise UpstreamUnavailableError(LOOKUP_FAILED)
    return [_candidate(a) for a in alternatives]


async def _mentioned(query: Optional[str], tickers: set[str]) -> Optional[bool]:
    if not query:
        return False
    result = await invoke("extract_company_mentions", {"text": query}, caller=CALLER)
    found = {m.get("ticker") for m in (result.data or {}).get("mentions") or [] if m.get("ticker")}
    if result.error or not found:
        return None  # 실패와 "언급 없음"을 구분할 수 없으면 precheck가 공식명으로 직접 확인한다
    return bool(found & tickers)


async def resolve_and_check(inputs: list[str], *, route: tuple[str, Optional[str]], max_companies: int,
                            user_id: str, query: Optional[str] = None) -> GateResult:
    results = await asyncio.gather(*(invoke("resolve_company", {"company_input": i}, caller=CALLER) for i in inputs))
    resolved = []
    for result in results:
        r = result.data or {}
        if result.error or (r.get("status") == "exact" and (not r.get("data_status") or r["data_status"].get("error"))):
            raise UpstreamUnavailableError(LOOKUP_FAILED)
        resolved.append(r)

    async def reject(code: str, entity: Optional[dict] = None, **payload) -> GateResult:
        await asyncio.to_thread(log_uncovered_query, user_id=user_id, query=query, gate=1, reason_code=code,
                                entity=(entity or {}).get("ticker"), sector=(entity or {}).get("sector"))
        return GateResult(envelope=rejected(make_reason(code, MESSAGES[code], **payload), response_meta(None)))

    exact = [r for r in resolved if r.get("status") == "exact"]
    # 후보는 계약상 3개 이상이어야 해서, 확정 못 한 입력이 섞여 3개가 안 되면 아래 company_not_found로 간다
    if len(inputs) > max_companies and route[0] == "debate" and len(exact) >= 3:
        return await reject("too_many_companies", candidates=[_candidate(r) for r in exact], max_select=2)
    if len(exact) < len(resolved):  # 버튼 경로라 ambiguous도 company_not_found(5.2 순서 4)
        return await reject("company_not_found")

    requirement = ROUTE_REQUIREMENTS[route]
    coverage = {r["ticker"]: check_coverage(r["data_status"], requirement, is_preferred=bool(r.get("is_preferred")))
                for r in exact}
    uncovered = [r for r in exact if coverage[r["ticker"]] == "uncovered"]
    if uncovered and len(exact) == 2 and route[0] == "debate" and len(uncovered) == 1:
        covered = next(r for r in exact if r is not uncovered[0])
        return await reject("partial_coverage", uncovered[0], company=_context(covered))
    for code, failing in (("uncovered_company", uncovered),
                          ("no_data", [r for r in exact if coverage[r["ticker"]] == "no_data"])):
        if failing:
            return await reject(code, failing[0], alternatives=await alternatives_for(failing[0]["ticker"]))

    tickers = {r["ticker"] for r in exact}
    return GateResult(companies=[_context(r) for r in exact],
                      data_status={r["ticker"]: r["data_status"] for r in exact},
                      resolved={r["ticker"]: r for r in exact},
                      mentioned_in_query=await _mentioned(query, tickers))
