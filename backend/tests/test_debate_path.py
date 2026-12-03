"""토론 경로 (orchestrator/debate.py, 오케스트레이터 기획서 3장 ③④·6.2·6.5)."""
import asyncio
from types import SimpleNamespace

import pytest

from agents.debate_renewal.contracts import PrecheckResult, ReasonCode
from agents.debate_renewal.precheck import DataStatusUnavailable
from core.errors import RateLimitedError, UpstreamUnavailableError
from orchestrator import debate
from orchestrator.gate import GateResult
from tools.registry import ToolResult

STATUS = {"report_count": 5, "news_count": 1, "disclosure_count": 0, "derived_snapshot_available": True,
          "simulation_ready": True, "sources": {}}
RESOLVED = {"status": "exact", "ticker": "005930", "company": "삼성전자", "sector": "IT", "tier": "T1",
            "data_status": STATUS}
PASS = PrecheckResult(verdict="full", mode="single", allowed_agendas=["valuation", "risk", "growth"],
                      dictionary_version="t")


@pytest.fixture
def env(monkeypatch):
    state = {"created": [], "reusable": None, "today": 0, "log": [], "precheck": PASS}

    async def gate(companies, **kw):
        return GateResult(companies=[{"ticker": "005930", "company": "삼성전자", "sector": "IT", "tier": "T1"}],
                          data_status={"005930": STATUS}, resolved={"005930": RESOLVED}, mentioned_in_query=True)

    def precheck(query, contexts, **kw):
        if isinstance(state["precheck"], Exception):
            raise state["precheck"]
        assert kw["company_mentioned"] is True
        return state["precheck"]

    store = SimpleNamespace(
        find_reusable_job=lambda **kw: state["reusable"],
        count_jobs_today=lambda user, job_type: state["today"],
        create_job=lambda **kw: state["created"].append(kw) or {"job_id": "debate_new"},
    )
    monkeypatch.setattr(debate, "resolve_and_check", gate)
    monkeypatch.setattr(debate, "precheck", precheck)
    monkeypatch.setattr(debate, "job_store", store)
    monkeypatch.setattr(debate, "log_uncovered_query", lambda **kw: state["log"].append(kw))
    return state


def start(query="삼성전자 지금 어때?"):
    return asyncio.run(debate.start_debate(companies=["삼성전자"], query=query, user_id="u1"))


def test_creates_job_with_data_as_of_tier_and_precheck(env):
    envelope = start()
    assert envelope["status"] == "job_started" and envelope["job"] == {"job_id": "debate_new", "reused": False}
    created = env["created"][0]
    assert created["mode"] == "single" and created["precheck"]["allowed_agendas"] == ["valuation", "risk", "growth"]
    assert created["data_as_of"] == envelope["meta"]["data_as_of"]
    stored = created["companies"][0]
    assert stored["data_tier"] == "report" and stored["simulation_ready"] is True


def test_reuses_running_job_before_limits(env):
    env["reusable"] = {"job_id": "debate_old", "data_as_of": "2026-12-01"}
    env["today"] = 99
    assert start()["job"] == {"job_id": "debate_old", "reused": True}
    assert not env["created"]


def test_daily_limit_is_429_with_retry_after(env):
    env["today"] = debate.DAILY_DEBATE_LIMIT
    with pytest.raises(RateLimitedError) as exc:
        start()
    assert 1 <= exc.value.payload["retry_after_seconds"] <= 86400


def test_precheck_reject_fills_payload_and_logs_gate(env):
    env["precheck"] = PrecheckResult(verdict="reject", reject_reason=ReasonCode.OUT_OF_SCOPE_TOPIC, mode="single",
                                     dictionary_version="t")
    envelope = start("오늘 날씨 어때?")
    assert envelope["reason"]["code"] == "out_of_scope_topic"
    assert {"id": "valuation", "title": "실적 및 밸류에이션"} in envelope["reason"]["next_action"]["payload"]["topics"]
    assert env["log"][0]["gate"] == 2 and env["log"][0]["entity"] == "005930"


def test_data_status_unavailable_is_503(env):
    env["precheck"] = DataStatusUnavailable("005930")
    with pytest.raises(UpstreamUnavailableError):
        start()


def test_worker_handler_passes_job_values_to_run_debate(monkeypatch):
    seen = {}

    async def fake_invoke(name, args, *, caller):
        seen["invoke"] = (name, args, caller)
        return ToolResult({"metrics": []})

    async def fake_run_debate(**kw):
        seen.update(kw)
        await kw["fetch_evidence"](kw["companies"][0], PASS.allowed_agendas[0], kw["query"], kw["data_as_of"])
        return SimpleNamespace(result=SimpleNamespace(model_dump=lambda mode: {"ok": True}), removed_claim_ids=[], usage=[])

    monkeypatch.setattr(debate, "invoke", fake_invoke)
    monkeypatch.setattr(debate, "run_debate", fake_run_debate)
    monkeypatch.setattr(debate, "_profile", lambda user_id: None)
    job = {"job_id": "debate_1", "user_id": "u1", "mode": "single", "query": None, "data_as_of": "2026-12-02",
           "trace_id": "t1", "precheck": PASS.model_dump(mode="json"),
           "companies": [{"ticker": "005930", "company": "삼성전자", "sector": "IT", "data_tier": "report",
                          "simulation_ready": True, "data_status": STATUS}]}
    outcome = asyncio.run(debate.run_debate_job(job, emit=None))
    assert outcome.result == {"ok": True} and outcome.completed_payload == {"simulation_ready": True}
    assert seen["data_as_of"] == "2026-12-02" and seen["trace_id"] == "t1"
    name, args, caller = seen["invoke"]
    assert (name, caller) == ("get_agent_context", "debate")
    assert args["query"] is None and args["as_of"] == "2026-12-02" and args["data_status"] == STATUS  # 버튼 경로
    assert [c.ticker for c in seen["companies"]] == ["005930"] and seen["mentions"] is None


def test_worker_compare_passes_both_companies_and_never_simulates(monkeypatch):
    seen = {"invoke": []}

    async def fake_invoke(name, args, *, caller):
        seen["invoke"].append((name, args))
        return ToolResult({"mentions": [{"mention": "하이닉스", "ticker": "000660"}]} if name == "extract_company_mentions"
                          else {"metrics": []})

    async def fake_run_debate(**kw):
        seen.update(kw)
        await kw["fetch_evidence"](kw["companies"][1], PASS.allowed_agendas[0], "q", kw["data_as_of"])
        return SimpleNamespace(result=SimpleNamespace(model_dump=lambda mode: {"ok": True}), removed_claim_ids=[], usage=[])

    monkeypatch.setattr(debate, "invoke", fake_invoke)
    monkeypatch.setattr(debate, "run_debate", fake_run_debate)
    monkeypatch.setattr(debate, "_profile", lambda user_id: None)
    hynix = {"ticker": "000660", "company": "SK하이닉스", "sector": "IT", "data_tier": "news_only",
             "simulation_ready": True, "data_status": {"x": 1}}
    job = {"job_id": "debate_2", "user_id": "u1", "mode": "compare", "query": "삼성전자랑 하이닉스 비교",
           "data_as_of": "2026-12-02", "trace_id": "t2", "precheck": {**PASS.model_dump(mode="json"), "mode": "compare"},
           "companies": [{"ticker": "005930", "company": "삼성전자", "sector": "IT", "data_tier": "report",
                          "simulation_ready": True, "data_status": STATUS}, hynix]}
    outcome = asyncio.run(debate.run_debate_job(job, emit=None))
    assert outcome.simulation_ready is False and outcome.completed_payload == {"simulation_ready": False}
    assert [c.ticker for c in seen["companies"]] == ["005930", "000660"]  # 사용자가 고른 순서
    assert seen["mentions"]["mentions"][0]["ticker"] == "000660"
    (n1, a1), (n2, a2) = seen["invoke"]
    assert n1 == "extract_company_mentions" and a1 == {"text": "삼성전자랑 하이닉스 비교"}
    assert n2 == "get_agent_context" and a2["ticker"] == "000660" and a2["data_status"] == {"x": 1}  # 종목별 상태
