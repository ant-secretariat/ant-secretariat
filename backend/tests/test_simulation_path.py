"""시뮬레이션 버튼 (orchestrator/simulation.py, 오케스트레이터 기획서 6.3·ADR 0013)."""
import asyncio
from types import SimpleNamespace

import pytest

from core.errors import InvalidJobStateError
from crawling.config.clock import today_kst
from orchestrator import simulation
from orchestrator.worker import JobFailed
from tools.registry import ToolResult

COMPANY = {"ticker": "005930", "company": "삼성전자", "sector": "IT"}


def debate_job(**over):
    return {"job_id": "debate_1", "user_id": "u1", "job_type": "debate", "mode": "single", "status": "completed",
            "data_as_of": today_kst().isoformat(), "companies": [COMPANY], "result": None, **over}


@pytest.fixture
def env(monkeypatch):
    state = {"debate": debate_job(), "latest": None, "ready": True, "created": []}

    async def fake_invoke(name, args, *, caller):
        assert (name, args["as_of"]) == ("get_available_data_status", state["debate"]["data_as_of"])
        return ToolResult({"simulation_ready": state["ready"]})

    async def alternatives(ticker):
        return [{"ticker": "000660"}]

    monkeypatch.setattr(simulation, "job_store", SimpleNamespace(
        get_job=lambda job_id: state["debate"],
        latest_simulation_of=lambda job_id: state["latest"],
        create_job=lambda **kw: state["created"].append(kw) or {"job_id": "simulation_new"}))
    monkeypatch.setattr(simulation, "invoke", fake_invoke)
    monkeypatch.setattr(simulation, "alternatives_for", alternatives)
    return state


def start():
    return asyncio.run(simulation.start_simulation("debate_1"))


def test_creates_simulation_job_with_debate_as_of(env):
    assert start()["job"] == {"job_id": "simulation_new", "reused": False}
    created = env["created"][0]
    assert created["job_type"] == "simulation" and created["debate_job_id"] == "debate_1"
    assert created["data_as_of"] == env["debate"]["data_as_of"] and created["user_id"] == "u1"


@pytest.mark.parametrize("over", [{"mode": "compare"}, {"status": "running"},
                                  {"data_as_of": "2000-01-01"}])
def test_wrong_state_or_expired_is_409(env, over):
    env["debate"] = debate_job(**over)
    with pytest.raises(InvalidJobStateError):
        start()


def test_not_ready_now_is_rejected_no_data(env):
    env["ready"] = False
    envelope = start()
    assert envelope["status"] == "rejected" and envelope["reason"]["code"] == "no_data"
    assert not env["created"]


def test_reuses_running_or_finished_but_retries_failed(env):
    env["latest"] = {"job_id": "simulation_old", "status": "completed"}
    assert start()["job"] == {"job_id": "simulation_old", "reused": True}
    env["latest"] = {"job_id": "simulation_old", "status": "failed"}
    assert start()["job"]["reused"] is False


def test_worker_passes_macro_agenda_and_as_of(monkeypatch):
    claims = lambda text: {"claims": [{"text": text}]}  # noqa: E731
    debate = {"result": {"agendas": [
        {"id": "valuation", "verdict": {"reason": "x"}, "bull": claims("a"), "bear": claims("b")},
        {"id": "macro", "verdict": {"reason": "환율"}, "bull": claims("수출 개선"), "bear": claims("금리 부담")}]}}
    seen, events = {}, []

    async def fake_run_simulation(**kw):
        seen.update(kw)
        return seen.get("return", {"ticker": kw["ticker"], "paths": []})

    async def emit(type_, payload):
        events.append(type_)

    monkeypatch.setattr(simulation, "job_store", SimpleNamespace(get_job=lambda job_id: debate))
    monkeypatch.setattr(simulation, "run_simulation", fake_run_simulation)
    job = {"job_id": "simulation_1", "user_id": "u1", "debate_job_id": "debate_1", "data_as_of": "2026-12-01",
           "companies": [COMPANY]}
    outcome = asyncio.run(simulation.run_simulation_job(job, emit))
    assert outcome.result["ticker"] == "005930" and events == ["simulation_started", "simulation_completed"]
    assert seen["as_of"] == "2026-12-01"
    assert seen["agenda_2"]["bull_arguments"] == "수출 개선" and seen["agenda_2"]["bear_arguments"] == "금리 부담"

    async def short_history(**kw):
        return {"ticker": kw["ticker"], "error_code": "insufficient_history", "message": "이력 부족"}

    monkeypatch.setattr(simulation, "run_simulation", short_history)
    with pytest.raises(JobFailed) as exc:
        asyncio.run(simulation.run_simulation_job(job, emit))
    assert exc.value.error_code == "insufficient_history"
