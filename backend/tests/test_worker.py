"""job 워커 (orchestrator/worker.py). 저장소는 메모리 가짜로 바꾼다."""
import asyncio

import pytest

from orchestrator import worker
from orchestrator.worker import JobFailed, JobOutcome, Worker, run_job


class FakeStore:
    def __init__(self, jobs=()):
        self.queue = list(jobs)
        self.finished, self.events = {}, []
        self.max_running = self.now_running = 0

    def claim_one(self, _name):
        return self.queue.pop(0) if self.queue else None

    def finish_job(self, job_id, **fields):
        self.finished[job_id] = fields

    def append_event(self, job_id, type_, payload=None):
        self.events.append((job_id, type_, payload))

    def heartbeat(self, _ids):
        pass

    def recover_lost_jobs(self):
        return []

    def purge_old_events(self):
        pass


@pytest.fixture
def store(monkeypatch):
    fake = FakeStore()
    for name in ("claim_one", "finish_job", "append_event", "heartbeat", "recover_lost_jobs", "purge_old_events"):
        monkeypatch.setattr(worker.job_store, name, getattr(fake, name))
    monkeypatch.setattr(worker, "HANDLERS", {})
    return fake


def job(n=1, job_type="debate"):
    return {"job_id": f"{job_type}_{n}", "job_type": job_type, "trace_id": f"t{n}"}


def test_success_saves_result_then_completed_event(store):
    async def handler(row, emit):
        await emit("data_collected", {"report": 3})
        return JobOutcome({"verdict": "bull"}, simulation_ready=True, completed_payload={"simulation_ready": True})

    worker.HANDLERS["debate"] = handler
    asyncio.run(run_job(job()))
    assert store.finished["debate_1"] == {"status": "completed", "result": {"verdict": "bull"}, "simulation_ready": True}
    assert [e[1] for e in store.events] == ["job_started", "data_collected", "completed"]
    assert store.events[-1][2] == {"simulation_ready": True}


@pytest.mark.parametrize("raise_, code, stage", [
    (JobFailed("llm_invalid", "judge"), "llm_invalid", "judge"),
    (RuntimeError("secret"), "agent_error", None),
])
def test_failures_are_recorded_with_code(store, raise_, code, stage):
    async def handler(row, emit):
        raise raise_

    worker.HANDLERS["debate"] = handler
    asyncio.run(run_job(job()))
    assert store.finished["debate_1"] == {"status": "failed", "error_code": code, "failed_stage": stage}
    assert store.events[-1][1:] == ("failed", {"error_code": code, "failed_stage": stage})


def test_timeout_and_missing_handler(store, monkeypatch):
    async def slow(row, emit):
        await asyncio.sleep(1)

    worker.HANDLERS["debate"] = slow
    monkeypatch.setitem(worker.JOB_TIMEOUT_SECONDS, "debate", 0.01)
    asyncio.run(run_job(job()))
    asyncio.run(run_job(job(2, "simulation")))
    assert store.finished["debate_1"]["error_code"] == "timeout"
    assert store.finished["simulation_2"]["error_code"] == "no_handler"


def test_event_save_failure_does_not_fail_job(store, monkeypatch):
    def broken(*_):
        raise OSError("db down")

    async def handler(row, emit):
        await emit("data_collected", {})
        return JobOutcome({})

    monkeypatch.setattr(worker.job_store, "append_event", broken)
    worker.HANDLERS["debate"] = handler
    asyncio.run(run_job(job()))
    assert store.finished["debate_1"]["status"] == "completed"


def test_dispatcher_keeps_at_most_slots_running_and_drains(store, monkeypatch):
    monkeypatch.setattr(worker, "IDLE_POLL_SECONDS", 0.01)
    store.queue = [job(n) for n in range(5)]
    w = Worker("w", slots=2)

    async def handler(row, emit):
        store.now_running += 1
        store.max_running = max(store.max_running, store.now_running)
        await asyncio.sleep(0.02)
        store.now_running -= 1
        if not store.queue and store.now_running == 0:
            w.stop()
        return JobOutcome({})

    worker.HANDLERS["debate"] = handler
    asyncio.run(asyncio.wait_for(w.run(), 5))
    assert len(store.finished) == 5 and store.max_running == 2 and not w.running
