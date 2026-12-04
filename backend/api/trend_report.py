"""트렌드 리포트 라우터.

- `POST /orchestrate/trend-report`: 계약 경로. 관문1 → run_trend_report → 봉투(ok·partial·rejected)
- `POST /agents/trend-report`: 기존 FE가 쓰는 경로(deprecated). FE 전환(PR-11) 뒤 PR-12에서 지운다
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel

from agents.trend_report.schemas import TrendReportRequest
from agents.trend_report.service import TrendReportAgent, to_envelope
from contracts.envelope import make_reason, rejected
from orchestrator.companies import resolve_company_context
from orchestrator.gate import MESSAGES, alternatives_for, resolve_and_check

router = APIRouter(prefix="/agents", tags=["trend-report"])
orchestrate_router = APIRouter(prefix="/orchestrate", tags=["trend-report"])


class TrendReportApiRequest(BaseModel):
    company: str
    query: Optional[str] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    # shortcut: 계약 바디에는 없다. 세션(#157) 전까지 미커버 로그의 사용자 해시용으로만 받는다
    user_id: Optional[str] = None


@orchestrate_router.post("/trend-report")
async def orchestrate_trend_report(payload: TrendReportApiRequest) -> dict:
    gate = await resolve_and_check([payload.company], route=("trend_report", None), max_companies=1,
                                   user_id=payload.user_id or "", query=payload.query)
    if gate.rejected:
        return gate.envelope
    company = gate.companies[0]
    request = TrendReportRequest(ticker=company["ticker"], company=company["company"], sector=company["sector"],
                                 query=payload.query, date_from=payload.date_from, date_to=payload.date_to)
    result = await TrendReportAgent().run_trend_report(request, data_status=gate.data_status[company["ticker"]])
    if result.status == "empty" and result.data_tier == "macro_only":
        reason = make_reason("no_data", MESSAGES["no_data"], alternatives=await alternatives_for(company["ticker"]))
        return rejected(reason, result.meta)
    return to_envelope(result)


@router.post("/trend-report", deprecated=True)
async def run_trend_report(payload: TrendReportApiRequest) -> dict:
    company = resolve_company_context(payload.company)
    request = TrendReportRequest(ticker=company.ticker, company=company.company, sector=company.sector,
                                 query=payload.query, date_from=payload.date_from, date_to=payload.date_to)
    # 조회·생성 실패는 503 upstream_unavailable, 그 밖의 실패는 main.py가 500 internal_error로 바꾼다
    result = await TrendReportAgent().run_trend_report(request)
    return {"report": {**result.to_dict(), "cards": legacy_cards(result.cards)}}


def legacy_cards(cards: dict) -> dict:
    """계약 Claim 카드를 기존 FE 모양(문장 끝 [S1] 표시, description·view 문자열)으로 바꾼다. PR-12에서 지운다."""
    def text(claim: dict) -> str:
        return f"{claim['text']} " + "".join(f"[{i}]" for i in claim["evidence_ids"])

    def item(claim: dict) -> dict:
        return {"description": text(claim), "evidence": claim["evidence_ids"]}

    return {
        "summary": [text(c) for c in cards["summary"]],
        "positive_factors": [item(c) for c in cards["positive_factors"]],
        "risk_factors": [item(c) for c in cards["risk_factors"]],
        "news_issue_cards": [item(c) for c in cards["news_issue_cards"]],
        "broker_differences": [{"broker": b["broker"], "view": text(b["view"])} for b in cards["broker_differences"]],
        "target_price_trend": cards["target_price_trend"],
        "macro_comment": text(cards["macro_comment"]) if cards["macro_comment"] else "",
    }
