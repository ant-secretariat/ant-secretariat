"""2종목 비교 모드 토론 실행 (기획서 v3.0 D3, #127 확정).

흐름: 축(아젠다)마다 두 종목을 같은 질문으로 검색 → 두 종목 모두 근거가 있는 축만 비교 →
(종목·축끼리 병렬) Bull → Bear → 비교 Judge(제시 순서 무작위) → Comparison 조립 → L1.

- 대칭 검색: 질문에서 상대 종목 표기를 지운 질문을 종목마다 넣는다(`comparison.query_for`, #127 7번).
- 한쪽 근거가 없는 축은 `comparable=false`, 토론·판정하지 않는다.
- 제시 순서는 `random.Random(trace_id)`. 같은 job을 다시 돌려도 순서가 같다(#127 9번, 파이썬 hash()는 프로세스마다 다름).
- claim_id는 `{종목코드}-{아젠다}-B1`(#127 10번), 지표 자리표시자는 `{{종목코드.metric_id}}`.
- 진행 이벤트: 종목별 이벤트(`data_collected`·`claim_completed`·`bull_completed`·`bear_completed`)에 `payload.ticker`(ADR 0009).
- `data_richness`는 두 종목 모두 `report`일 때만 `rich`(#127 11번).

이 PR(비교 모드 PR 1)에서 아직 하지 않는 것:
- 한 종목 실패 → 성공한 종목의 단일 분석으로 전환, 비교할 축이 없을 때 전환(#127 2–4번), `as_of_dates`·격차 경고·
  재무 기준 불일치 한 줄(#127 5–8번)은 PR 2. 지금은 종목 하나라도 실패하면 단일 모드처럼 토론 전체가 실패한다.
- 근거 부족 루프·1회 수정은 PR 3. 지금은 L1에 걸린 Claim을 바로 뺀다.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from agents.debate_renewal.comparison import query_for
from agents.debate_renewal.contracts import AgendaId, DataTier, PrecheckResult
from agents.debate_renewal.evidence import EvidencePool
from agents.debate_renewal.llm import LLMOutputInvalidError, complete_structured
from agents.debate_renewal.prompts.templates import AGENDA_GUIDE
from agents.debate_renewal.prompts import (
    PROMPT_VERSION, JudgeCompareOutput, bear_messages, bull_messages, judge_compare_messages, to_compare,
)
from agents.debate_renewal.schemas import (
    BearOutput, BullOutput, CompanyDebate, CompanyMeta, Comparison, ComparisonAxis, DebateMeta, DebateResult,
    Evidence, Scope, UserProfile,
)
from agents.debate_renewal.structured import from_bundle
from agents.debate_renewal.validation.l1 import check_l1
from agents.debate_renewal.validation.repair import drop_failed_claims

logger = logging.getLogger(__name__)
KST = ZoneInfo("Asia/Seoul")


class NoComparableAxisError(RuntimeError):
    """두 종목 모두 근거가 있는 축이 하나도 없음. PR 2에서 근거가 있는 종목의 단일 분석으로 바꾼다(#127 4번)."""


def presentation_order(companies: list[CompanyMeta], trace_id: str) -> list[CompanyMeta]:
    order = list(companies)
    random.Random(trace_id).shuffle(order)
    return order


def not_comparable_reason(missing: list[CompanyMeta]) -> str:
    names = "·".join(c.company for c in missing)
    return f"{names}의 이 축 근거가 없어 비교하지 않는다"


async def run_compare(*, query: str, companies: list[CompanyMeta], precheck: PrecheckResult, fetch_evidence,
                      trace_id: str, data_as_of: Optional[str], profile: UserProfile, emit, llm_client: Any,
                      mentions: Any = None):
    # 순환 import를 피하려고 함수 안에서 가져온다(service가 이 모듈을 부른다)
    from agents.debate_renewal.service import DebateRun, _all, _call, _filled, _send, _usage

    agendas = list(precheck.allowed_agendas)
    tickers = [c.ticker for c in companies]
    usage: list[dict] = []

    # 1. 대칭 검색: 축마다 같은 질문(상대 표기만 지움)으로 두 종목을 검색한다
    queries = {c.ticker: query_for(query, c.ticker, mentions or []) for c in companies}
    keys = [(c, a) for c in companies for a in agendas]
    fetched = await _all([fetch_evidence(c, a, queries[c.ticker], data_as_of) for c, a in keys])
    pool = EvidencePool()
    contexts = {(c.ticker, a): from_bundle(f) for (c, a), f in zip(keys, fetched)}
    ev_by: dict[tuple[str, AgendaId], list[Evidence]] = {k: pool.add(ctx.rows) for k, ctx in contexts.items()}
    values = {f"{t}.{m}": v for (t, _), ctx in contexts.items() for m, v in ctx.metrics.items()}
    for (t, a), ctx in contexts.items():
        if ctx.failures or ctx.widened:
            logger.warning("debate evidence trace_id=%s ticker=%s agenda=%s failures=%s widened=%s",
                           trace_id, t, a.value, ctx.failures, ctx.widened)
    for c in companies:
        mine = {e.evidence_id: e for a in agendas for e in ev_by[(c.ticker, a)]}.values()
        kinds = [e.document_type for e in mine]
        await _send(emit, "data_collected", {"ticker": c.ticker, "report_count": kinds.count("report"),
                                             "news_count": kinds.count("news"),
                                             "disclosure_count": kinds.count("disclosure")})

    missing = {a: [c for c in companies if not ev_by[(c.ticker, a)]] for a in agendas}
    comparable = [a for a in agendas if not missing[a]]
    if not comparable:
        logger.warning("debate compare no comparable axis trace_id=%s tickers=%s", trace_id, tickers)
        raise NoComparableAxisError()

    # 2. 종목·축끼리 병렬로 Bull → Bear
    async def debate(c: CompanyMeta, a: AgendaId) -> CompanyDebate:
        ev, metric_ids = ev_by[(c.ticker, a)], [f"{c.ticker}.{m}" for m in contexts[(c.ticker, a)].metrics]
        own = {k: v for k, v in values.items() if k.startswith(f"{c.ticker}.")}  # 상대 종목 지표로 채우지 않는다
        raw_bull = _filled(await _call("bull", a, bull_messages(c, a, ev, metric_ids), BullOutput, usage, llm_client),
                           own)
        bull = _prefixed(raw_bull, c.ticker, a)
        await _role_completed(_send, emit, c.ticker, "bull", a, bull.claims)
        raw_bear = await _call("bear", a, bear_messages(c, a, ev, raw_bull, metric_ids), BearOutput, usage, llm_client)
        bear = _prefixed(_filled(raw_bear, own), c.ticker, a)
        await _role_completed(_send, emit, c.ticker, "bear", a, bear.claims)
        return CompanyDebate(bull=bull, bear=bear)

    pairs = [(c, a) for a in comparable for c in companies]
    debated = dict(zip([(c.ticker, a) for c, a in pairs], await _all([debate(c, a) for c, a in pairs])))

    # 3. 비교 Judge: 제시 순서 무작위
    axes_in = [(a, {t: debated[(t, a)] for t in tickers}) for a in comparable]
    judged = await complete_structured(
        judge_compare_messages(presentation_order(companies, trace_id), axes_in, pool.all(), profile),
        JudgeCompareOutput, client=llm_client)
    usage.append(_usage("judge", None, judged))
    verdicts, judge = to_compare(judged.output, profile)
    verdicts, judge = {a: _filled(v, values) for a, v in verdicts.items()}, _filled(judge, values)  # Judge 문장
    bad = [a.value for a in comparable if a not in verdicts or verdicts[a].stronger not in {*tickers, "tie"}]
    if bad or set(judge.per_company_verdict) != set(tickers):  # 판정 없는 축·종목을 임의로 채우지 않는다
        logger.warning("debate judge invalid compare trace_id=%s axes=%s companies=%s",
                       trace_id, bad, sorted(judge.per_company_verdict))
        raise LLMOutputInvalidError()
    await _send(emit, "judge_completed", {})

    axes = [ComparisonAxis(agenda_id=a, comparable=True, per_company={t: debated[(t, a)] for t in tickers},
                           axis_verdict=verdicts[a]) if a in comparable else
            ComparisonAxis(agenda_id=a, comparable=False, not_comparable_reason=not_comparable_reason(missing[a]))
            for a in agendas]
    result = DebateResult(
        meta=DebateMeta(
            trace_id=trace_id, data_as_of=data_as_of,
            generated_at=datetime.now(KST).isoformat(timespec="seconds"), prompt_version=PROMPT_VERSION,
            model=judged.model, mode="compare", companies=companies,
            data_richness="rich" if all(c.data_tier == DataTier.REPORT for c in companies) else "limited"),
        scope=Scope(verdict=precheck.verdict, excluded=precheck.excluded, selection_reason=precheck.selection_reason),
        flags=precheck.flags, selected_agendas=agendas, comparison=Comparison(axes=axes), evidence=pool.all(),
        judge=judge)

    # 4. L1. 근거 부족 루프·1회 수정은 PR 3. 지금은 걸린 Claim을 빼고 로그로 남긴다
    await _send(emit, "verifying", {})
    report = check_l1(result)
    result, removed = drop_failed_claims(result, report)
    if removed:
        report = check_l1(result)
        logger.info("debate partial trace_id=%s removed=%s", trace_id, removed)
    return DebateRun(result=result, l1=report, usage=usage, removed_claim_ids=removed)


def _rename(ticker: str, agenda: AgendaId, cid: str) -> str:
    return f"{ticker}-{agenda.value}-{cid}"


def _prefixed(out, ticker: str, agenda: AgendaId):
    """프롬프트는 B1·R1부터 매긴다. 결과 전체에서 유일하도록 종목코드·아젠다를 앞에 붙인다(#127 10번).
    Bear의 bull_claim_ref도 같은 규칙으로 바꾼다."""
    update = {"claims": [c.model_copy(update={"claim_id": _rename(ticker, agenda, c.claim_id)}) for c in out.claims]}
    if isinstance(out, BearOutput):
        update["bull_claim_ref"] = _rename(ticker, agenda, out.bull_claim_ref)
    return out.model_copy(update=update)


async def _role_completed(send, emit, ticker: str, role: str, agenda: AgendaId, claims) -> None:
    for c in claims:
        await send(emit, "claim_completed", {"ticker": ticker, "role": role, "agenda_id": agenda.value,
                                             "agenda_title": AGENDA_GUIDE[agenda][0], "claim": c.model_dump(mode="json")})
    await send(emit, f"{role}_completed", {"ticker": ticker, "agenda_id": agenda.value, "claim_count": len(claims)})
