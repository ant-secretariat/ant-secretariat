"""Debate/Simulation 작업 상태 및 결과 조회 API. 없는 job은 job_store.get_job이 NotFoundError(404)로 알린다."""
from __future__ import annotations

from fastapi import APIRouter, Query

from functions import job_store

router = APIRouter(tags=["debate-jobs"])


def job_view(row: dict) -> dict:
    """agent_jobs 행 → 계약 Job. 비교 모드는 첫 종목을 대표로 둔다(계약 Job은 종목 하나)."""
    first = row["companies"][0]
    return {
        "job_id": row["job_id"], "user_id": row["user_id"], "job_type": row["job_type"],
        "ticker": first["ticker"], "company": first["company"], "sector": first.get("sector") or "",
        "status": row["status"], "debate_job_id": row["debate_job_id"],
        "data_as_of": str(row["data_as_of"]) if row["data_as_of"] else None,
        "simulation_ready": row["simulation_ready"], "error_code": row["error_code"],
        "failed_stage": row["failed_stage"], "partial_result": None,
        "created_at": row["created_at"].isoformat(), "updated_at": row["updated_at"].isoformat(),
    }


# shortcut: 본인 job 확인은 세션(PR-6) 뒤에 붙인다
@router.get("/debate/jobs/{job_id}")
def read_debate_job(job_id: str) -> dict:
    return {"job": job_view(job_store.get_job(job_id))}


@router.get("/debate/jobs/{job_id}/result")
def read_debate_result(job_id: str) -> dict:
    row = job_store.get_job(job_id)
    return {"job_id": row["job_id"], "status": row["status"],
            "debate_result": row["result"] if row["job_type"] == "debate" else None}


SIMULATION_ERROR_CODES = {"insufficient_history", "timeout", "worker_lost"}  # 계약 SimulationFailure.error_code


@router.get("/debate/jobs/{job_id}/simulation")
def read_simulation_result(job_id: str) -> dict:
    """경로는 토론 job. 그 토론의 가장 최근 시뮬레이션 job을 돌려준다(ADR 0013)."""
    job_store.get_job(job_id)  # 없는 토론은 404
    sim = job_store.latest_simulation_of(job_id)
    if sim is None:
        return {"job_id": job_id, "simulation_job_id": None, "status": None, "simulation_result": None}
    result = sim["result"]
    if sim["status"] == "failed":
        code = sim["error_code"] if sim["error_code"] in SIMULATION_ERROR_CODES else "internal_error"
        result = {"ticker": sim["companies"][0]["ticker"], "error_code": code,
                  "message": "시뮬레이션을 끝내지 못했어요."}
    return {"job_id": job_id, "simulation_job_id": sim["job_id"], "status": sim["status"],
            "simulation_result": result}


@router.get("/users/{user_id}/jobs")
def read_user_jobs(user_id: str, limit: int = Query(default=50, ge=1, le=100)) -> dict:
    return {"jobs": [job_view(row) for row in job_store.list_user_jobs(user_id, limit)]}
