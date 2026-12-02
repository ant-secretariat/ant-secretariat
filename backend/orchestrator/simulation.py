"""시뮬레이션 버튼 (오케스트레이터 기획서 6.3, ADR 0013).

API 쪽 start_simulation: 토론 job 상태·기간 → 버튼 시 재판정 → 재사용 → job 생성(사용자 한도는 인덱스가 409).
워커 쪽 run_simulation_job: 토론 결과의 매크로 아젠다와 토론 기준일로 run_simulation을 부른다.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Optional

from agents.simulation.service import run_simulation
from contracts.envelope import job_started, make_reason, rejected, response_meta
from core.errors import InvalidJobStateError, UpstreamUnavailableError
from crawling.config.clock import today_kst
from functions import job_store
from orchestrator.gate import LOOKUP_FAILED, MESSAGES, alternatives_for
from orchestrator.worker import JobFailed, JobOutcome
from tools.registry import invoke

logger = logging.getLogger(__name__)

# shortcut: 기획서 초기값 3~4일 중 짧은 쪽. sim_params 과거값 보관 실측(#92) 뒤 확정
SIMULATION_WINDOW_DAYS = 3


async def start_simulation(debate_job_id: str) -> dict:
    debate = await asyncio.to_thread(job_store.get_job, debate_job_id)  # 없으면 404
    if debate["job_type"] != "debate" or debate["mode"] != "single" or debate["status"] != "completed":
        raise InvalidJobStateError("완료된 단일 종목 토론에서만 시뮬레이션할 수 있어요.", job_id=debate_job_id)
    as_of = str(debate["data_as_of"])
    if (today_kst() - date.fromisoformat(as_of)).days > SIMULATION_WINDOW_DAYS:
        raise InvalidJobStateError("시뮬레이션 가능 기간이 지났어요. 새로 토론해 주세요.", job_id=debate_job_id)
    meta = response_meta(as_of)

    ticker = debate["companies"][0]["ticker"]
    status = await invoke("get_available_data_status", {"ticker": ticker, "as_of": as_of}, caller="orchestrator")
    if status.error:  # 조회 실패 ≠ 시뮬레이션 불가
        raise UpstreamUnavailableError(LOOKUP_FAILED)
    if not status.data.get("simulation_ready"):  # sim_params가 매달 다시 계산돼 버튼 시 다시 판정한다
        return rejected(make_reason("no_data", MESSAGES["no_data"], alternatives=await alternatives_for(ticker)), meta)

    latest = await asyncio.to_thread(job_store.latest_simulation_of, debate_job_id)
    if latest and latest["status"] != "failed":  # 진행 중이거나 끝난 것은 재사용, 실패면 다시 만든다
        return job_started(latest["job_id"], True, meta)
    job = await asyncio.to_thread(job_store.create_job, user_id=debate["user_id"], job_type="simulation",
                                  companies=debate["companies"], data_as_of=as_of, trace_id=meta["trace_id"],
                                  mode="single", debate_job_id=debate_job_id)
    return job_started(job["job_id"], False, meta)


# --- 워커 -------------------------------------------------------------------

def _macro_agenda(debate_result: Optional[dict]) -> dict:
    """토론 결과의 매크로 아젠다 → run_simulation의 agenda_2 모양. 매크로를 안 다뤘으면 빈 dict(충격 없이 실행)."""
    for agenda in (debate_result or {}).get("agendas") or []:
        if agenda["id"] == "macro":
            return {"bull_summary": agenda["verdict"]["reason"],
                    "bull_arguments": " ".join(c["text"] for c in agenda["bull"]["claims"]),
                    "bear_arguments": " ".join(c["text"] for c in agenda["bear"]["claims"])}
    return {}


async def run_simulation_job(job: dict, emit) -> JobOutcome:
    debate = await asyncio.to_thread(job_store.get_job, job["debate_job_id"])
    await emit("simulation_started", {})
    # run_simulation은 async지만 계산이 동기라 다른 job을 막지 않게 스레드에서 돌린다
    result = await asyncio.to_thread(asyncio.run, run_simulation(
        ticker=job["companies"][0]["ticker"], user_id=job["user_id"], agenda_2=_macro_agenda(debate["result"]),
        as_of=str(job["data_as_of"])))  # 토론 기준일로 실행(#128). as_of 인자는 #146
    if result.get("error"):
        code = "insufficient_history" if result["error"] == "데이터 부족" else "internal_error"
        logger.info("시뮬레이션 실패: %s %s", job["job_id"], result.get("message"))
        raise JobFailed(code, "simulation_started")
    await emit("simulation_completed", {})
    return JobOutcome(result)
