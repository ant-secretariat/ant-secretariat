"""job 워커: dispatcher 하나 + Semaphore(3) (오케스트레이터 기획서 6.2, ADR 0012).

    python -m orchestrator.worker

- 꺼내기는 dispatcher 한 곳에서만 한다. 슬롯이 비면 claim_one으로 하나 꺼내 create_task로 실행한다.
- 15초마다 실행 중 job의 하트비트를 한 번에 갱신하고, 1분마다 하트비트가 멈춘 job을 worker_lost로 정리한다.
- job_type별 실행 함수는 HANDLERS에 등록한다(토론·시뮬레이션은 토론 경로 PR에서 연결).
  실행 함수는 job 행과 emit(type, payload)을 받아 JobOutcome을 돌려준다. 상태 전환·결과 저장은 워커만 한다.
- 큐 SQL(동기 psycopg)과 계산이 많은 작업은 asyncio.to_thread로 보낸다. 스레드 하나를 job 여러 개가 나눠 쓴다.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from core.logging_setup import trace_id_var
from functions import job_store
from observability.tracing import observe
import tools.specs  # noqa: F401  도구 레지스트리 등록

logger = logging.getLogger(__name__)

SLOTS = int(os.getenv("WORKER_SLOTS", "3"))
IDLE_POLL_SECONDS = 1.5
HEARTBEAT_SECONDS = 15
RECOVER_SECONDS = 60
PURGE_EVERY = 60          # 복구 루틴 60번(약 1시간)마다 이벤트 정리
JOB_TIMEOUT_SECONDS = {"debate": 300, "simulation": 300}


@dataclass
class JobOutcome:
    result: dict
    simulation_ready: Optional[bool] = None
    completed_payload: Optional[dict] = None  # completed 이벤트 payload (토론: simulation_ready)


Emit = Callable[[str, dict], Awaitable[None]]
Handler = Callable[[dict, Emit], Awaitable[JobOutcome]]
HANDLERS: dict[str, Handler] = {}


class JobFailed(Exception):
    """실행 함수가 실패 단계와 코드를 알리고 싶을 때 던진다. 그 밖의 예외는 agent_error로 기록한다."""

    def __init__(self, error_code: str, failed_stage: Optional[str] = None):
        super().__init__(error_code)
        self.error_code = error_code
        self.failed_stage = failed_stage


def _emitter(job_id: str) -> Emit:
    async def emit(type_: str, payload: dict) -> None:
        # 진행 이벤트는 표시용이라 저장에 실패해도 job은 계속한다(기획서 6.5)
        try:
            await asyncio.to_thread(job_store.append_event, job_id, type_, payload)
        except Exception as exc:
            logger.error("이벤트 저장 실패: %s %s(%s)", job_id, type_, type(exc).__name__)
    return emit


async def run_job(job: dict) -> None:
    job_id, job_type = job["job_id"], job["job_type"]
    token = trace_id_var.set(job.get("trace_id") or job_id)  # 생성 요청의 trace_id를 이어 쓴다(9장)
    emit = _emitter(job_id)
    try:
        handler = HANDLERS.get(job_type)
        if handler is None:
            raise JobFailed("no_handler")
        await emit("job_started", {})
        with observe(f"job:{job_type}", as_type="agent", metadata={"job_id": job_id}):
            outcome = await asyncio.wait_for(handler(job, emit), JOB_TIMEOUT_SECONDS[job_type])
        await asyncio.to_thread(job_store.finish_job, job_id, status="completed", result=outcome.result,
                                simulation_ready=outcome.simulation_ready)
        await emit("completed", outcome.completed_payload or {})
        logger.info("job 완료: %s", job_id)
    except Exception as exc:
        error_code, stage = ("timeout", None) if isinstance(exc, asyncio.TimeoutError) else (
            (exc.error_code, exc.failed_stage) if isinstance(exc, JobFailed) else ("agent_error", None))
        logger.error("job 실패: %s %s(%s)", job_id, error_code, type(exc).__name__)
        try:  # 결과 저장 실패도 여기로 온다. 상태를 failed로 남기지 못하면 복구 루틴이 worker_lost로 정리한다
            await asyncio.to_thread(job_store.finish_job, job_id, status="failed", error_code=error_code,
                                    failed_stage=stage)
            await emit("failed", {"error_code": error_code, "failed_stage": stage})
        except Exception as save_exc:
            logger.error("job 실패 기록 실패: %s(%s)", job_id, type(save_exc).__name__)
    finally:
        trace_id_var.reset(token)


class Worker:
    def __init__(self, name: Optional[str] = None, slots: int = SLOTS):
        self.name = name or f"{socket.gethostname()}-{os.getpid()}"
        self.slots = asyncio.Semaphore(slots)
        self.running: dict[str, asyncio.Task] = {}
        self.shutting_down = False

    async def dispatcher(self) -> None:
        while not self.shutting_down:
            try:
                await self.slots.acquire()
                if self.shutting_down:
                    self.slots.release()
                    break
                job = await asyncio.to_thread(job_store.claim_one, self.name)
                if job is None:
                    self.slots.release()
                    await asyncio.sleep(IDLE_POLL_SECONDS)
                    continue
                self.running[job["job_id"]] = asyncio.create_task(self._run_in_slot(job))
            except Exception:
                logger.exception("dispatcher")  # 반복문이 죽으면 아무도 못 꺼내므로 반복마다 잡는다
                await asyncio.sleep(IDLE_POLL_SECONDS)

    async def _run_in_slot(self, job: dict) -> None:
        try:
            await run_job(job)
        finally:
            self.running.pop(job["job_id"], None)
            self.slots.release()  # 성공·실패와 상관없이 자리 반납

    async def _every(self, seconds: float, work: Callable[[], Any]) -> None:
        while not self.shutting_down:
            try:
                await work()
            except Exception:
                logger.exception("주기 작업 실패")
            await asyncio.sleep(seconds)

    async def _heartbeat(self) -> None:
        await asyncio.to_thread(job_store.heartbeat, list(self.running))

    async def _recover(self) -> None:
        lost = await asyncio.to_thread(job_store.recover_lost_jobs)
        if lost:
            logger.warning("worker_lost로 정리한 job: %s", lost)
        self._recover_count = getattr(self, "_recover_count", 0) + 1
        if self._recover_count % PURGE_EVERY == 1:
            await asyncio.to_thread(job_store.purge_old_events)

    def stop(self) -> None:
        logger.info("종료 신호: 새 job을 꺼내지 않고 실행 중 %d개를 기다림", len(self.running))
        self.shutting_down = True

    async def run(self) -> None:
        loops = [asyncio.create_task(self._every(HEARTBEAT_SECONDS, self._heartbeat)),
                 asyncio.create_task(self._every(RECOVER_SECONDS, self._recover))]
        await self.dispatcher()
        # 실행 중 job이 끝나길 기다린다(최대 토론 타임아웃). 플랫폼 유예가 더 짧으면 복구 루틴이 worker_lost로 정리
        if self.running:
            await asyncio.wait(list(self.running.values()), timeout=max(JOB_TIMEOUT_SECONDS.values()))
        for loop in loops:
            loop.cancel()


async def main() -> None:
    from orchestrator.debate import run_debate_job
    from orchestrator.simulation import run_simulation_job

    HANDLERS["debate"] = run_debate_job
    HANDLERS["simulation"] = run_simulation_job
    worker = Worker()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, worker.stop)
        except (NotImplementedError, AttributeError):  # 윈도우 개발 환경: Ctrl+C로 바로 끝남
            pass
    logger.info("워커 시작: %s (슬롯 %d)", worker.name, SLOTS)
    await worker.run()


if __name__ == "__main__":
    from core.config import check_required_env, log_level
    from core.logging_setup import configure_logging

    configure_logging(log_level())
    check_required_env()
    asyncio.run(main())
