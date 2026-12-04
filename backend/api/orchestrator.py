"""오케스트레이터 진입 API 라우터.

탭별 엔드포인트가 관문1(orchestrator.gate)과 에이전트를 직접 부른다(ADR 0015, 오케스트레이터 기획서 3장).
"""
from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from agents.insight_board.service import run_insight_board
from orchestrator.debate import start_debate
from orchestrator.gate import resolve_and_check
from orchestrator.simulation import start_simulation

router = APIRouter(prefix="/orchestrate", tags=["orchestrator"])


class InsightBoardOrchestrateRequest(BaseModel):
    companies: List[str] = Field(min_length=1, max_length=3)
    feature: Literal["price", "macro", "disclosure"]
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    # shortcut: 계약은 바디 user_id를 뺐다. 세션(#157) 전까지 미커버 로그의 사용자 해시용으로만 받는다
    user_id: Optional[str] = None


class DebateOrchestrateRequest(BaseModel):
    # 3개 이상도 받아서 관문1이 too_many_companies로 거절한다(계약). 5개는 입력 남용 방지 상한
    companies: List[str] = Field(min_length=1, max_length=5)
    query: Optional[str] = None
    user_id: str  # shortcut: 세션 쿠키(PR-6) 전까지 바디로 받음


@router.post("/insight-board")
async def orchestrate_insight_board(payload: InsightBoardOrchestrateRequest) -> dict:
    gate = await resolve_and_check(payload.companies, route=("insight_board", payload.feature), max_companies=3,
                                   user_id=payload.user_id or "")
    if gate.rejected:
        return gate.envelope
    return await run_insight_board(gate.companies, payload.feature, payload.date_from, payload.date_to)


@router.post("/debate")
async def orchestrate_debate(payload: DebateOrchestrateRequest) -> dict:
    return await start_debate(companies=payload.companies, query=payload.query, user_id=payload.user_id)


# shortcut: 본인 토론인지 확인은 세션(PR-6) 뒤에 붙인다
@router.post("/debate/{job_id}/simulate")
async def orchestrate_simulation(job_id: str) -> dict:
    return await start_simulation(job_id)
