"""2종목 비교 모드 토론 실행 (기획서 v3.0 D3, #127 확정).

흐름: 축(아젠다)마다 두 종목을 같은 질문으로 검색 → 두 종목 모두 근거가 있는 축만 비교 →
(종목·축끼리 병렬) Bull → Bear → 비교 Judge(제시 순서 무작위) → Comparison 조립 → L1.

- 대칭 검색: 질문에서 상대 종목 표기를 지운 질문을 종목마다 넣는다(`comparison.query_for`, #127 7번).
- 한쪽 근거가 없는 축은 `comparable=false`, 토론·판정하지 않는다.
- 제시 순서는 `random.Random(trace_id)`. 같은 job을 다시 돌려도 순서가 같다(#127 9번, 파이썬 hash()는 프로세스마다 다름).
- claim_id는 `{종목코드}-{아젠다}-B1`(#127 10번), 지표 자리표시자는 `{{종목코드.metric_id}}`.
- 진행 이벤트: 종목별 이벤트(`data_collected`·`claim_completed`·`bull_completed`·`bear_completed`)에 `payload.ticker`(ADR 0009).
- `data_richness`는 두 종목 모두 `report`일 때만 `rich`(#127 11번).

- 실패는 종목 단위로 가둔다(#127 3번). 한 종목의 근거 조회(`evidence_unavailable` 포함)나 Bull·Bear가 실패하면
  성공한 종목의 단일 분석으로 바꾸고 `scope.selection_reason` 앞에 한 줄로 알린다(#127 2번). 두 종목 모두 실패하거나
  Judge가 실패하면 토론 실패. 비교할 축이 없고 한쪽만 근거가 있으면 그 종목 단일 분석, 둘 다 없으면
  `NoComparableAxisError`(조회 실패와 구분, #127 4번).
- 축마다 `as_of_dates`(종목별 근거 기준일)·`as_of_gap_warning`(30일 초과), 재무 기준이 다르면 Judge 입력에 한 줄(#127 5–8번).

아직 하지 않는 것: 비교 모드 근거 부족 루프·1회 수정(PR 3). 지금은 L1에 걸린 Claim을 바로 뺀다.
"""
from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

from agents.debate_renewal.comparison import (
    BASIS_MISMATCH_NOTE, as_of_gap_warning, evidence_as_of, financial_basis_differs, query_for,
)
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


# 근거 조회 동시 개수. get_agent_context 한 번이 DB 연결을 최대 6개까지 열어서, 6개(2종목 × 3축)를 한꺼번에 부르면
# Supabase 세션 풀 한도(25)를 넘어 조회가 실패했다(실데이터 점검 2026-12-05). 단일 모드(아젠다 3개 병렬)와 같은 수로 둔다
FETCH_CONCURRENCY = 3


def _limited(fetch, limit: int):
    sem = asyncio.Semaphore(limit)

    async def call(*args):
        async with sem:
            return await fetch(*args)
    return call


def own_values(values: Mapping[str, str], ticker: str) -> dict:
    """그 종목 Bull·Bear 문장을 채울 값. `{{종목코드.metric_id}}`와 접두어 없는 `{{metric_id}}`를 모두 자기 종목 값으로 채운다.

    근거 행 문장이 "주장에 쓸 때는 {{eps}}로 쓴다"라서 LLM이 접두어 없이 쓰는 일이 잦다(실데이터 점검). 한 종목 토론 안에서는
    뜻이 하나라 채워도 된다. 상대 종목 지표는 채우지 않고, 두 종목을 함께 보는 Judge 문장은 접두어가 있어야 채운다.
    """
    prefix = f"{ticker}."
    mine = {k: v for k, v in values.items() if k.startswith(prefix)}
    return {**mine, **{k[len(prefix):]: v for k, v in mine.items()}}


class NoComparableAxisError(RuntimeError):
    """비교할 축이 없음: 두 종목 모두 근거가 없거나, 둘 다 근거는 있는데 겹치는 축이 없음.
    근거 조회 실패와 구분하려고 따로 둔다(#127 4번, 드문 경우라 로그로 먼저 본다, #180 리뷰)."""


def company_aliases(tickers: list[str]) -> dict[str, list[str]]:
    """두 종목의 표기 목록(#185, 데이터 쪽 함수를 바로 import). 못 읽은 종목은 빼고 질문 속 언급(mentions)만으로 지운다."""
    from processing.functions.get_company_aliases import get_company_aliases

    out = {}
    for t in tickers:
        got = get_company_aliases(t)
        if got.get("error") or got.get("reason"):
            logger.warning("debate compare aliases unavailable ticker=%s error=%s reason=%s", t, got.get("error"),
                           got.get("reason"))
            continue
        out[t] = list(got.get("aliases") or [])
    return out


def presentation_order(companies: list[CompanyMeta], trace_id: str) -> list[CompanyMeta]:
    order = list(companies)
    random.Random(trace_id).shuffle(order)
    return order


def not_comparable_reason(missing: list[CompanyMeta]) -> str:
    names = "·".join(c.company for c in missing)
    return f"{names}의 이 축 근거가 없어 비교하지 않는다"


def fallback_note(kept: CompanyMeta, dropped: CompanyMeta, failed: bool) -> str:
    """단일 전환 고지. `scope.selection_reason` 앞에 붙인다(#127 2번, 새 칸·사유 코드 없음)."""
    why = "분석에 실패해" if failed else "비교할 근거가 없어"
    return f"{dropped.company} {why} {kept.company}만 분석했어요."


async def _isolated(coros: list) -> list:
    """종목 단위로 실패를 가둔다: 한 종목의 실패가 다른 종목 작업을 취소하지 않는다(#127 3번).
    종목 안의 작업은 `_all`(TaskGroup)이라 그 종목 안에서는 하나가 실패하면 나머지를 취소한다."""
    return list(await asyncio.gather(*coros, return_exceptions=True))


async def run_compare(*, query: str, companies: list[CompanyMeta], precheck: PrecheckResult, fetch_evidence,
                      trace_id: str, data_as_of: Optional[str], profile: UserProfile, emit, llm_client: Any,
                      mentions: Any = None):
    # 순환 import를 피하려고 함수 안에서 가져온다(service가 이 모듈을 부른다)
    from agents.debate_renewal.service import DebateRun, _all, _call, _filled, _send, _usage, run_single

    agendas = list(precheck.allowed_agendas)
    tickers = [c.ticker for c in companies]
    usage: list[dict] = []
    fetch_evidence = _limited(fetch_evidence, FETCH_CONCURRENCY)

    names = await asyncio.to_thread(company_aliases, [c.ticker for c in companies])
    queries = {c.ticker: query_for(query, c.ticker, mentions or [], names) for c in companies}

    async def single(kept: CompanyMeta, dropped: CompanyMeta, failed: bool, bundles: dict):
        """성공한 종목의 단일 분석으로 바꾼다. 이미 받은 근거는 다시 조회하지 않는다."""
        logger.warning("debate compare fallback trace_id=%s kept=%s dropped=%s failed=%s",
                       trace_id, kept.ticker, dropped.ticker, failed)

        async def cached(c, a, q, as_of):
            hit = bundles.get(a) if q == queries[kept.ticker] else None
            return hit if hit is not None else await fetch_evidence(c, a, q, as_of)

        note = fallback_note(kept, dropped, failed)
        pre = precheck.model_copy(update={"mode": "single",
                                          "selection_reason": f"{note} {precheck.selection_reason}".strip()})
        return await run_single(query=queries[kept.ticker], company=kept, precheck=pre, fetch_evidence=cached,
                                trace_id=trace_id, data_as_of=data_as_of, profile=profile, emit=emit,
                                llm_client=llm_client)

    def survivor(outcomes: list):
        """두 종목 결과 중 실패를 본다. 둘 다 실패면 첫 실패를 올리고(job failed), 하나면 (성공, 실패) 종목."""
        errors = [o for o in outcomes if isinstance(o, BaseException)]
        if len(errors) == 2:
            raise errors[0]
        if errors:
            i = 0 if isinstance(outcomes[1], BaseException) else 1
            logger.warning("debate compare company failed trace_id=%s ticker=%s error=%s",
                           trace_id, companies[1 - i].ticker, type(errors[0]).__name__)
            return companies[i], companies[1 - i]
        return None

    # 1. 대칭 검색: 축마다 같은 질문(상대 표기만 지움)으로 두 종목을 검색한다. 종목 단위로 실패를 가둔다
    async def fetch_all(c: CompanyMeta) -> list:
        return await _all([fetch_evidence(c, a, queries[c.ticker], data_as_of) for a in agendas])

    got = await _isolated([fetch_all(c) for c in companies])
    raw = {c.ticker: dict(zip(agendas, g)) for c, g in zip(companies, got) if not isinstance(g, BaseException)}
    split = survivor(got)
    if split:
        return await single(*split, failed=True, bundles=raw[split[0].ticker])
    pool = EvidencePool()
    contexts = {(t, a): from_bundle(f) for t, by in raw.items() for a, f in by.items()}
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
    if not comparable:  # 한쪽만 근거가 있으면 그 종목 단일 분석(#127 4번)
        has = [c for c in companies if any(ev_by[(c.ticker, a)] for a in agendas)]
        if len(has) == 1:
            dropped = companies[1 - companies.index(has[0])]
            return await single(has[0], dropped, failed=False, bundles=raw[has[0].ticker])
        # 두 종목 모두 근거가 없거나, 둘 다 근거는 있는데 겹치는 축이 없는 경우. 어느 쪽인지 with_evidence로 가린다
        logger.warning("debate compare no comparable axis trace_id=%s tickers=%s with_evidence=%s",
                       trace_id, tickers, [c.ticker for c in has])
        raise NoComparableAxisError()

    # 2. 종목·축끼리 병렬로 Bull → Bear. 종목 단위로 실패를 가둔다
    async def debate(c: CompanyMeta, a: AgendaId) -> CompanyDebate:
        ev, metric_ids = ev_by[(c.ticker, a)], [f"{c.ticker}.{m}" for m in contexts[(c.ticker, a)].metrics]
        own = own_values(values, c.ticker)
        raw_bull = _filled(await _call("bull", a, bull_messages(c, a, ev, metric_ids), BullOutput, usage, llm_client),
                           own)
        bull = _prefixed(raw_bull, c.ticker, a)
        await _role_completed(_send, emit, c.ticker, "bull", a, bull.claims)
        raw_bear = await _call("bear", a, bear_messages(c, a, ev, raw_bull, metric_ids), BearOutput, usage, llm_client)
        bear = _prefixed(_filled(raw_bear, own), c.ticker, a)
        await _role_completed(_send, emit, c.ticker, "bear", a, bear.claims)
        return CompanyDebate(bull=bull, bear=bear)

    async def debate_all(c: CompanyMeta) -> list:
        return await _all([debate(c, a) for a in comparable])

    done = await _isolated([debate_all(c) for c in companies])
    split = survivor(done)
    if split:
        return await single(*split, failed=True, bundles=raw[split[0].ticker])
    debated = {(c.ticker, a): d for c, ds in zip(companies, done) for a, d in zip(comparable, ds)}

    # 3. 비교 Judge: 제시 순서 무작위
    axes_in = [(a, {t: debated[(t, a)] for t in tickers}) for a in comparable]
    bundles = [[raw[t][a] for t in tickers] for a in comparable]
    notes = {a: BASIS_MISMATCH_NOTE for a, (x, y) in zip(comparable, bundles)  # #127 8번
             if isinstance(x, Mapping) and isinstance(y, Mapping) and financial_basis_differs(x, y)}
    judged = await complete_structured(
        judge_compare_messages(presentation_order(companies, trace_id), axes_in, pool.all(), profile, notes),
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

    def axis(a: AgendaId) -> ComparisonAxis:
        dates = {t: evidence_as_of(contexts[(t, a)].rows) for t in tickers}  # #127 5·6번
        dated = {"as_of_dates": {t: d for t, d in dates.items() if d}, "as_of_gap_warning": as_of_gap_warning(dates)}
        if a not in comparable:
            return ComparisonAxis(agenda_id=a, comparable=False, not_comparable_reason=not_comparable_reason(missing[a]),
                                  **dated)
        return ComparisonAxis(agenda_id=a, comparable=True, per_company={t: debated[(t, a)] for t in tickers},
                              axis_verdict=verdicts[a], **dated)

    axes = [axis(a) for a in agendas]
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
