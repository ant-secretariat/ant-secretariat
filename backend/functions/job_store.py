"""토론·시뮬레이션 job 저장소 (Supabase agent_jobs·job_events, 오케스트레이터 기획서 6.1·6.2).

job 큐의 SQL은 여기에만 둔다. 모두 동기 psycopg 함수이고, 워커·API는 asyncio.to_thread로 부른다.
연결은 data-pipeline의 connect()(프로세스 전체 연결 상한 포함)를 같이 쓴다.
SQLite agent_jobs(functions/agent_jobs.py)는 레거시 토론 경로가 바뀐 뒤 지운다(구현 계획 PR-12).
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from core.errors import ConcurrentJobLimitError, NotFoundError

ACTIVE = ("queued", "running")
LOST_AFTER = "2 minutes"      # 하트비트가 이만큼 멈추면 worker_lost
EVENT_RETENTION = "7 days"    # 끝난 job의 이벤트 보관 기간


def _connect():
    from crawling.db.postgres import connect

    return connect()


def _rows(sql: str, params: Any = ()) -> list[dict]:
    with _connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def create_job(*, user_id: str, job_type: str, companies: list[dict], data_as_of: Optional[str],
               trace_id: Optional[str], mode: Optional[str] = None, query: Optional[str] = None,
               precheck: Optional[dict] = None, debate_job_id: Optional[str] = None) -> dict:
    """queued job을 만든다. 사용자에게 진행 중 job이 있으면 409 concurrent_job_limit(부분 유니크 인덱스, ADR 0014)."""
    job_id = f"{job_type}_{uuid.uuid4().hex}"
    tickers = sorted(c["ticker"] for c in companies)
    try:
        return _rows(
            """insert into agent_jobs (job_id, user_id, job_type, debate_job_id, mode, tickers, companies, query,
                                       data_as_of, precheck, trace_id)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning *""",
            (job_id, user_id, job_type, debate_job_id, mode, tickers, Jsonb(companies), query, data_as_of,
             Jsonb(precheck) if precheck is not None else None, trace_id),
        )[0]
    except psycopg.errors.UniqueViolation:
        active = active_job_of(user_id)
        raise ConcurrentJobLimitError("진행 중인 분석이 끝난 뒤 다시 시도해 주세요.",
                                      job_id=active["job_id"] if active else job_id) from None


def active_job_of(user_id: str) -> Optional[dict]:
    rows = _rows("select * from agent_jobs where user_id = %s and status = any(%s) limit 1", (user_id, list(ACTIVE)))
    return rows[0] if rows else None


def find_reusable_job(*, user_id: str, job_type: str, tickers: list[str], query: Optional[str] = None,
                      debate_job_id: Optional[str] = None, include_finished: bool = False) -> Optional[dict]:
    """같은 요청의 job. 토론은 진행 중인 것만, 시뮬레이션은 끝난 것도(include_finished) 재사용한다(FN-DBT-01)."""
    statuses = list(ACTIVE) + (["completed"] if include_finished else [])
    rows = _rows(
        """select * from agent_jobs
            where user_id = %s and job_type = %s and tickers = %s and query is not distinct from %s
              and debate_job_id is not distinct from %s and status = any(%s)
            order by created_at desc limit 1""",
        (user_id, job_type, sorted(tickers), query, debate_job_id, statuses),
    )
    return rows[0] if rows else None


def latest_simulation_of(debate_job_id: str) -> Optional[dict]:
    """그 토론의 가장 최근 시뮬레이션 job(ADR 0013). 없으면 None."""
    rows = _rows("""select * from agent_jobs where job_type = 'simulation' and debate_job_id = %s
                     order by created_at desc limit 1""", (debate_job_id,))
    return rows[0] if rows else None


def count_jobs_today(user_id: str, job_type: str) -> int:
    """오늘(KST) 만든 job 수. 하루 토론 한도에 쓴다. 자정은 파이썬에서 KST로 구한다(DB 시간대 설정과 무관)."""
    from datetime import datetime

    from crawling.config.clock import KST, today_kst

    midnight = datetime.combine(today_kst(), datetime.min.time(), KST)
    return _rows("select count(*) as n from agent_jobs where user_id = %s and job_type = %s and created_at >= %s",
                 (user_id, job_type, midnight))[0]["n"]


def get_job(job_id: str) -> dict:
    rows = _rows("select * from agent_jobs where job_id = %s", (job_id,))
    if not rows:
        raise NotFoundError("분석 내역을 찾을 수 없어요.")
    return rows[0]


def list_user_jobs(user_id: str, limit: int = 50) -> list[dict]:
    return _rows("select * from agent_jobs where user_id = %s order by created_at desc limit %s", (user_id, limit))


# --- 워커 -------------------------------------------------------------------

def claim_one(worker: str) -> Optional[dict]:
    """queued 중 가장 먼저 들어온 job 하나를 running으로 바꿔 가져온다. 다른 쪽이 고른 행은 건너뛴다."""
    rows = _rows(
        """update agent_jobs
              set status = 'running', locked_by = %s, heartbeat_at = now(), attempts = attempts + 1, updated_at = now()
            where job_id = (select job_id from agent_jobs where status = 'queued'
                             order by created_at for update skip locked limit 1)
        returning *""",
        (worker,),
    )
    return rows[0] if rows else None


def heartbeat(job_ids: list[str]) -> None:
    if job_ids:
        _rows("update agent_jobs set heartbeat_at = now() where job_id = any(%s) and status = 'running'", (job_ids,))


def finish_job(job_id: str, *, status: str, result: Optional[dict] = None, simulation_ready: Optional[bool] = None,
               error_code: Optional[str] = None, failed_stage: Optional[str] = None) -> None:
    _rows(
        """update agent_jobs set status = %s, result = %s, simulation_ready = %s, error_code = %s, failed_stage = %s,
                                 locked_by = null, updated_at = now()
            where job_id = %s and status = 'running'""",
        (status, Jsonb(result) if result is not None else None, simulation_ready, error_code, failed_stage, job_id),
    )


def recover_lost_jobs() -> list[str]:
    """하트비트가 멈춘 running job을 failed(worker_lost)로 바꾼다. 자동 재실행은 하지 않는다(LLM 비용 중복 방지)."""
    rows = _rows(
        f"""update agent_jobs set status = 'failed', error_code = 'worker_lost', locked_by = null, updated_at = now()
             where status = 'running' and heartbeat_at < now() - interval '{LOST_AFTER}'
         returning job_id""",
    )
    for row in rows:
        append_event(row["job_id"], "failed", {"error_code": "worker_lost"})
    return [row["job_id"] for row in rows]


def purge_old_events() -> None:
    _rows(
        f"""delete from job_events e using agent_jobs j
             where e.job_id = j.job_id and j.status in ('completed', 'failed')
               and j.updated_at < now() - interval '{EVENT_RETENTION}'""",
    )


# --- 이벤트 -----------------------------------------------------------------

def append_event(job_id: str, type_: str, payload: Optional[dict] = None) -> int:
    """job별 advisory 잠금 안에서 max(seq)+1로 넣는다. 비교 모드의 병렬 이벤트가 PK 충돌하지 않게 한다."""
    with _connect() as conn, conn.transaction(), conn.cursor() as cur:
        cur.execute("select pg_advisory_xact_lock(hashtext(%s))", (job_id,))
        cur.execute(
            """insert into job_events (job_id, seq, type, payload)
               values (%s, (select coalesce(max(seq), 0) + 1 from job_events where job_id = %s), %s, %s)
               returning seq""",
            (job_id, job_id, type_, Jsonb(payload or {})),
        )
        return cur.fetchone()[0]


def list_events(job_id: str, after_seq: int = 0) -> list[dict]:
    return _rows("select seq, type, payload from job_events where job_id = %s and seq > %s order by seq",
                 (job_id, after_seq))
