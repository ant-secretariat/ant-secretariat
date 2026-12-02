"""오케스트레이터 진입 API 라우터.

회사 이름 해석(관문1)은 orchestrator.companies, 라우팅은 orchestrator.service가 맡고,
이 파일은 HTTP 입력을 OrchestratorRequest로 옮기는 일만 한다.
"""
from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from orchestrator.companies import resolve_company_context
from orchestrator.debate import start_debate
from orchestrator.simulation import start_simulation
from orchestrator.schemas import OrchestratorRequest
from orchestrator.service import run_orchestrator_request

router = APIRouter(prefix="/orchestrate", tags=["orchestrator"])


class InsightBoardOrchestrateRequest(BaseModel):
    user_id: str
    companies: List[str] = Field(min_length=1, max_length=3)
    feature: Literal["price", "macro", "disclosure"]
    date_from: Optional[str] = None
    date_to: Optional[str] = None


class DebateOrchestrateRequest(BaseModel):
    # 3개 이상도 받아서 관문1이 too_many_companies로 거절한다(계약). 5개는 입력 남용 방지 상한
    companies: List[str] = Field(min_length=1, max_length=5)
    query: Optional[str] = None
    user_id: str  # shortcut: 세션 쿠키(PR-6) 전까지 바디로 받음


@router.post("/insight-board")
async def orchestrate_insight_board(payload: InsightBoardOrchestrateRequest) -> dict:
    request = OrchestratorRequest(
        request_type="insight_board",
        user_id=payload.user_id,
        companies=tuple(resolve_company_context(name) for name in payload.companies),
        feature=payload.feature,
        date_from=payload.date_from,
        date_to=payload.date_to,
    )
    return await run_orchestrator_request(request)


@router.post("/debate")
async def orchestrate_debate(payload: DebateOrchestrateRequest) -> dict:
    return await start_debate(companies=payload.companies, query=payload.query, user_id=payload.user_id)


# shortcut: 본인 토론인지 확인은 세션(PR-6) 뒤에 붙인다
@router.post("/debate/{job_id}/simulate")
async def orchestrate_simulation(job_id: str) -> dict:
    return await start_simulation(job_id)
