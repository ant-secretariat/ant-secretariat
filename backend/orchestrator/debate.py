"""토론 경로 (오케스트레이터 기획서 3장 ③④, 6.2 생성 규칙, 6.5 run_debate 연결).

API 쪽 start_debate: 관문1 → precheck → 재사용 → 하루 한도 → job 생성(사용자 한도는 인덱스가 409).
워커 쪽 run_debate_job: job 행으로 run_debate를 부르고 결과만 돌려준다. 상태 전환·저장은 워커가 한다.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from agents.debate_renewal.contracts import AgendaId, DataTier, PrecheckResult
from agents.debate_renewal.precheck import DataStatusUnavailable, company_context, data_status_provider, precheck
from agents.debate_renewal.precheck.engine import AGENDA_TITLES
from agents.debate_renewal.schemas import CompanyMeta, UserProfile
from agents.debate_renewal.service import run_debate
from contracts.envelope import job_started, make_reason, rejected, response_meta
from core.errors import RateLimitedError, UpstreamUnavailableError
from core.logging_setup import trace_id_var
from crawling.config.clock import KST, today_kst
from functions import job_store
from observability.tracing import record_generation
from orchestrator.gate import MESSAGES, alternatives_for, resolve_and_check
from orchestrator.uncovered import log_uncovered_query
from orchestrator.worker import JobFailed, JobOutcome
from processing.enums import data_tier_for
from tools.registry import invoke

logger = logging.getLogger(__name__)

DAILY_DEBATE_LIMIT = 10  # Design Doc 4.5
PRECHECK_MESSAGES = {
    "out_of_scope_topic": "토론에서 다룰 수 있는 주제가 아니에요. 아래 주제로 물어봐 주세요.",
    "data_collecting": "이 종목은 데이터를 모으는 중이에요. 나중에 다시 확인해 주세요.",
    "no_data": MESSAGES["no_data"],
}


def _data_tier(status: dict) -> str:
    return data_tier_for(status.get("report_count") or 0, status.get("news_count") or 0,
                         status.get("disclosure_count") or 0, bool(status.get("derived_snapshot_available"))).value


async def _reject_precheck(result: PrecheckResult, *, ticker: str, user_id: str, query: Optional[str]) -> dict:
    code = result.reject_reason.value
    payload = {}
    if code == "out_of_scope_topic":
        payload["topics"] = [{"id": a.value, "title": t} for a, t in AGENDA_TITLES.items()]
    elif code == "no_data":
        payload["alternatives"] = await alternatives_for(ticker)
    gate = 2 if code == "out_of_scope_topic" else 3  # 관문2 주제 범위, 관문3 데이터
    await asyncio.to_thread(log_uncovered_query, user_id=user_id, query=query, gate=gate, reason_code=code,
                            entity=ticker)
    return rejected(make_reason(code, PRECHECK_MESSAGES[code], **payload), response_meta(None))


async def start_debate(*, companies: list[str], query: Optional[str], user_id: str) -> dict:
    gate = await resolve_and_check(companies, route=("debate", None), max_companies=2, user_id=user_id, query=query)
    if gate.rejected:
        return gate.envelope
    contexts = [company_context(gate.resolved[c["ticker"]]) for c in gate.companies]
    try:
        checked = precheck(query or "", contexts, data_status=data_status_provider(gate.resolved),
                           company_mentioned=gate.mentioned_in_query)
    except DataStatusUnavailable:  # 조회 실패 ≠ 데이터 없음
        raise UpstreamUnavailableError("데이터 상태를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.") from None
    if checked.verdict == "reject":
        return await _reject_precheck(checked, ticker=gate.companies[0]["ticker"], user_id=user_id, query=query)

    tickers = [c["ticker"] for c in gate.companies]
    reusable = await asyncio.to_thread(job_store.find_reusable_job, user_id=user_id, job_type="debate",
                                       tickers=tickers, query=query)
    data_as_of = today_kst().isoformat()  # 토론 기준일은 job을 만들 때 확정(#128)
    if reusable:
        return job_started(reusable["job_id"], True, response_meta(str(reusable["data_as_of"])))
    if await asyncio.to_thread(job_store.count_jobs_today, user_id, "debate") >= DAILY_DEBATE_LIMIT:
        tomorrow = datetime.combine(today_kst() + timedelta(days=1), datetime.min.time(), KST)
        raise RateLimitedError("오늘 토론 횟수를 다 썼어요. 내일 다시 시도해 주세요.",
                               retry_after_seconds=max(1, int((tomorrow - datetime.now(KST)).total_seconds())))
    stored = [{**c, "data_tier": _data_tier(gate.data_status[c["ticker"]]),
               "simulation_ready": bool(gate.data_status[c["ticker"]].get("simulation_ready")),
               "data_status": gate.data_status[c["ticker"]]} for c in gate.companies]
    job = await asyncio.to_thread(job_store.create_job, user_id=user_id, job_type="debate", companies=stored,
                                  data_as_of=data_as_of, trace_id=trace_id_var.get(), mode=gate.mode, query=query,
                                  precheck=checked.model_dump(mode="json"))
    return job_started(job["job_id"], False, response_meta(data_as_of))


# --- 워커 -------------------------------------------------------------------

def _profile(user_id: str) -> Optional[UserProfile]:
    from functions.get_user_context import get_user_context

    try:
        user = get_user_context(user_id)
    except Exception as exc:  # 온보딩 전 사용자도 토론은 한다(성향 없이)
        logger.info("성향 없음: %s", type(exc).__name__)
        return None
    try:
        return UserProfile(risk_profile=user.get("risk_profile"), investment_goal=user.get("investment_goal"))
    except ValueError:
        return None


async def run_debate_job(job: dict, emit) -> JobOutcome:
    stored = {c["ticker"]: c for c in job["companies"]}  # 사용자가 고른 순서 그대로(dict는 순서 유지)
    data_as_of = str(job["data_as_of"])
    query = job["query"] or ""

    async def fetch_evidence(company: CompanyMeta, agenda: AgendaId, query: str, as_of: Optional[str]):
        result = await invoke("get_agent_context", {
            "ticker": company.ticker, "agent_type": "debate", "query": query or None, "intent": agenda.value,
            "as_of": as_of, "data_status": stored[company.ticker].get("data_status")}, caller="debate")
        if result.data is None:
            raise JobFailed("evidence_unavailable", "data_collected")
        return result.data

    mentions = None
    if job["mode"] == "compare" and query:  # 대칭 검색 질문에서 상대 종목 표기를 지울 때 쓴다(#127 7번)
        mentions = (await invoke("extract_company_mentions", {"text": query}, caller="debate")).data

    run = await run_debate(
        query=query,
        companies=[CompanyMeta(ticker=c["ticker"], company=c["company"], sector=c.get("sector") or "",
                               data_tier=DataTier(c["data_tier"])) for c in stored.values()],
        precheck=PrecheckResult.model_validate(job["precheck"]),
        fetch_evidence=fetch_evidence, trace_id=job.get("trace_id") or job["job_id"], data_as_of=data_as_of,
        profile=await asyncio.to_thread(_profile, job["user_id"]), emit=emit, mentions=mentions,
    )
    for u in run.usage:  # 토론 1건 토큰 상한·워커 동시 수 실측용(Design Doc 4.5)
        record_generation(f"llm:{u['node']}", model=u.get("model"), input_tokens=u.get("prompt_tokens"),
                          output_tokens=u.get("completion_tokens"),
                          metadata={"agenda_id": u.get("agenda_id"), "latency_ms": u.get("latency_ms"),
                                    "attempts": u.get("attempts")})
    if run.removed_claim_ids:  # MVP는 결과에 고지 없이 로그만(#78)
        logger.info("검증 실패로 뺀 주장: %s %s", job["job_id"], run.removed_claim_ids)
    # 비교 모드는 시뮬레이션이 없다(ADR 0013, #127 1번)
    ready = job["mode"] == "single" and bool(job["companies"][0].get("simulation_ready"))
    return JobOutcome(run.result.model_dump(mode="json"), simulation_ready=ready,
                      completed_payload={"simulation_ready": ready})
