"""비교 모드 run_debate 테스트 (#127). LLM·데이터는 가짜로 주입한다."""
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace

import pytest

from agents.debate_renewal.compare_flow import NoComparableAxisError, presentation_order
from agents.debate_renewal.comparison import BASIS_MISMATCH_NOTE
from agents.debate_renewal.contracts import AgendaId as A
from agents.debate_renewal.contracts import DataTier, PrecheckResult
from agents.debate_renewal.llm import LLMOutputInvalidError
from agents.debate_renewal.schemas import CompanyMeta
from agents.debate_renewal.service import run_debate

SS = CompanyMeta(ticker="005930", company="삼성전자", sector="IT", data_tier=DataTier.REPORT)
HX = CompanyMeta(ticker="000660", company="SK하이닉스", sector="IT", data_tier=DataTier.NEWS_ONLY)
MENTIONS = {"mentions": [{"mention": "삼성전자", "ticker": "005930"}, {"mention": "하이닉스", "ticker": "000660"}]}


@pytest.fixture(autouse=True)
def _no_alias_lookup(monkeypatch):
    """표기 목록(#185)은 DB를 읽는다. 테스트는 질문 속 언급(MENTIONS)만으로 지운다."""
    from agents.debate_renewal import compare_flow
    monkeypatch.setattr(compare_flow, "company_aliases", lambda tickers: {})


def _doc(chunk):
    return {"chunk_id": chunk, "document_type": "report", "title": f"문서 {chunk}", "source": "교보증권",
            "date": "2026-10-29", "content": "본문"}


def _resp(payload):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False)))],
                           usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50))


class FakeLLM:
    """Bull 주장 근거는 그 종목 첫 근거 id. Judge는 judge_axes 축과 두 종목 판정을 낸다."""

    def __init__(self, judge_axes, bull_text="주장", bull_ev=None, fail_bull_for=None):
        self.judge_axes, self.bull_text, self.bull_ev, self.fail_bull_for = judge_axes, bull_text, bull_ev, fail_bull_for
        self.calls, self.judge_prompt = [], ""
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kw):
        name = kw["response_format"]["json_schema"]["name"]
        user = kw["messages"][-1]["content"]
        self.calls.append(name)
        ev = self.bull_ev or re.search(r"\[(S\d+)\]", user).group(1)
        if name == "BullOutput" and self.fail_bull_for and f"({self.fail_bull_for}," in user:
            raise RuntimeError("bull down")
        if name == "BullOutput":
            return _resp({"claims": [{"claim_id": "B1", "text": self.bull_text, "claim_type": "event",
                                      "evidence_ids": [ev]}], "confidence": "mid"})
        if name == "BearOutput":
            return _resp({"bull_claim_ref": "B1", "agreed_points": [], "confidence": "mid",
                          "claims": [{"claim_id": "R1", "text": "반박", "claim_type": "event", "evidence_ids": [ev]}]})
        self.judge_prompt = user
        if name == "JudgeSingleOutput":  # 단일 전환
            return _resp({"agenda_verdicts": [{"agenda_id": a.value, "winner": "neutral", "reason": "엇갈림",
                                               "score": {"bull": 5, "bear": 5}} for a in self.judge_axes],
                          "overall_verdict": {"stance": "neutral", "confidence": "mid", "bull_score": 5,
                                              "bear_score": 5, "final_brief": "요약", "caution": "",
                                              "points_to_check": []}})
        verdict = {"stance": "neutral", "confidence": "mid", "bull_score": 5, "bear_score": 5, "final_brief": "요약",
                   "caution": "", "points_to_check": []}
        return _resp({"axis_verdicts": [{"agenda_id": a.value, "stronger": "tie", "reason": "비슷함"} for a in self.judge_axes],
                      "company_verdicts": [{**verdict, "ticker": t} for t in ("005930", "000660")]})


def _pre(agendas):
    return PrecheckResult(verdict="full", mode="compare", allowed_agendas=agendas, dictionary_version="t")


async def _run(agendas, llm=None, rows=None, events=None, seen=None, trace_id="t-1", fail_fetch=()):
    llm = llm or FakeLLM(agendas)

    async def fetch(company, agenda, query, as_of):
        if seen is not None:
            seen.append((company.ticker, agenda, query))
        if company.ticker in fail_fetch:
            raise LookupError(f"fetch down {company.ticker}")
        got = (rows or {}).get((company.ticker, agenda))
        return got if got is not None else [_doc(f"{company.ticker}-{agenda.value}")]

    async def emit(event, payload):
        if events is not None:
            events.append((event, payload))

    run = await run_debate(query="삼성전자랑 하이닉스 비교해줘", companies=[SS, HX], precheck=_pre(agendas),
                           fetch_evidence=fetch, trace_id=trace_id, data_as_of="2026-11-10", llm_client=llm,
                           emit=emit, mentions=MENTIONS)
    return run, llm


async def test_compare_builds_valid_result():
    run, llm = await _run([A.VALUATION, A.RISK])
    r = run.result
    assert run.l1.ok and r.meta.mode == "compare" and r.agendas == [] and r.meta.ticker is None
    assert [c.ticker for c in r.meta.companies] == ["005930", "000660"]  # 사용자가 고른 순서
    assert r.meta.data_richness == "limited"  # 한쪽이 report가 아님(#127 11번)
    ax = r.comparison.axes[0]
    assert ax.comparable and ax.axis_verdict.stronger == "tie" and set(ax.per_company) == {"005930", "000660"}
    d = ax.per_company["000660"]
    assert d.bull.claims[0].claim_id == "000660-valuation-B1" and d.bear.bull_claim_ref == "000660-valuation-B1"
    assert set(r.judge.per_company_verdict) == {"005930", "000660"} and r.judge.overall_verdict is None
    assert llm.calls.count("BullOutput") == 4 and llm.calls[-1] == "JudgeCompareOutput"


async def test_axis_without_one_side_evidence_is_not_compared():
    run, llm = await _run([A.VALUATION, A.RISK], llm=FakeLLM([A.VALUATION]), rows={("000660", A.RISK): []})
    risk = run.result.comparison.axes[1]
    assert not risk.comparable and risk.axis_verdict is None and risk.per_company == {}
    assert "SK하이닉스" in risk.not_comparable_reason
    assert llm.calls.count("BullOutput") == 2 and "축: risk" not in llm.judge_prompt  # 그 축은 토론·판정 안 함
    assert run.l1.ok


async def test_one_side_without_any_evidence_switches_to_single():
    run, _ = await _run([A.VALUATION], rows={("005930", A.VALUATION): []})
    r = run.result
    assert r.meta.mode == "single" and [c.ticker for c in r.meta.companies] == ["000660"]
    assert r.scope.selection_reason.startswith("삼성전자 비교할 근거가 없어 SK하이닉스만 분석했어요.")


async def test_both_without_evidence_raises():
    with pytest.raises(NoComparableAxisError):
        await _run([A.VALUATION], rows={("005930", A.VALUATION): [], ("000660", A.VALUATION): []})


async def test_one_company_fetch_failure_switches_to_single_without_refetch():
    seen = []
    run, _ = await _run([A.VALUATION, A.RISK], seen=seen, fail_fetch=("000660",))
    r = run.result
    assert r.meta.mode == "single" and r.meta.ticker == "005930" and run.l1.ok
    assert r.scope.selection_reason.startswith("SK하이닉스 분석에 실패해 삼성전자만 분석했어요.")
    assert sum(t == "005930" for t, _, _ in seen) == 2  # 이미 받은 근거는 다시 조회하지 않는다
    assert r.agendas[0].bull.claims[0].claim_id == "valuation-B1"  # 단일 모드 id 형식


async def test_one_company_debate_failure_switches_to_single():
    run, llm = await _run([A.VALUATION], llm=FakeLLM([A.VALUATION], fail_bull_for="000660"))
    assert run.result.meta.mode == "single" and run.result.meta.ticker == "005930"
    assert "JudgeCompareOutput" not in llm.calls and llm.calls[-1] == "JudgeSingleOutput"


async def test_both_companies_failing_fails_the_run():
    with pytest.raises(LookupError):
        await _run([A.VALUATION], fail_fetch=("005930", "000660"))


async def test_as_of_dates_and_gap_warning():
    old = {**_doc("old"), "date": "2026-08-01"}
    run, _ = await _run([A.VALUATION], rows={("000660", A.VALUATION): [old]})
    ax = run.result.comparison.axes[0]
    assert ax.as_of_dates == {"005930": "2026-10-29", "000660": "2026-08-01"} and ax.as_of_gap_warning


async def test_financial_basis_mismatch_adds_judge_note():
    def bundle(chunk, fs):
        return {"documents": {"results": [_doc(chunk)]}, "financials": {"records": [{"fs_div": fs, "period": "2026Q3"}]}}
    rows = {("005930", A.VALUATION): bundle("a", "CFS"), ("000660", A.VALUATION): bundle("b", "OFS")}
    _, llm = await _run([A.VALUATION], rows=rows)
    assert BASIS_MISMATCH_NOTE in llm.judge_prompt
    _, llm = await _run([A.VALUATION])
    assert BASIS_MISMATCH_NOTE not in llm.judge_prompt


async def test_symmetric_search_removes_the_other_company():
    seen = []
    await _run([A.VALUATION], seen=seen)
    queries = {t: q for t, _, q in seen}
    assert queries == {"005930": "삼성전자랑 비교해줘", "000660": "랑 하이닉스 비교해줘"}


async def test_events_carry_ticker_and_job_wide_events_once():
    events = []
    await _run([A.VALUATION], events=events)
    names = [e for e, _ in events]
    assert names.count("data_collected") == 2 and names.count("judge_completed") == 1 and names[-1] == "verifying"
    for e, p in events:
        if e in ("data_collected", "claim_completed", "bull_completed", "bear_completed"):
            assert p["ticker"] in ("005930", "000660")
    claim = next(p for e, p in events if e == "claim_completed" and p["ticker"] == "005930")
    assert claim["claim"]["claim_id"] == "005930-valuation-B1" and claim["role"] == "bull"
    assert claim["agenda_title"] == "실적 및 밸류에이션"  # 단일 모드와 같은 키(#178)


async def test_ticker_placeholder_is_filled():
    bundle = {"documents": {"results": [_doc("d1")]},
              "metrics": [{"metric_id": "per", "name": "PER", "value": 12.3, "display": "12.3배",
                           "chunk_id": "metric:005930:per:2026-11-10", "as_of": "2026-11-10"}]}
    llm = FakeLLM([A.VALUATION], bull_text="PER {{005930.per}}")
    run, _ = await _run([A.VALUATION], llm=llm, rows={("005930", A.VALUATION): bundle})
    assert run.result.comparison.axes[0].per_company["005930"].bull.claims[0].text == "PER 12.3배"
    # 하이닉스 Bull이 상대 종목 지표를 쓰면 채우지 않고 남겨 L1이 잡아 뺀다
    assert run.removed_claim_ids == ["000660-valuation-B1"]


async def test_judge_order_follows_trace_id():
    order = [c.ticker for c in presentation_order([SS, HX], "t-1")]
    assert order == [c.ticker for c in presentation_order([SS, HX], "t-1")]  # 다시 돌려도 같은 순서
    _, llm = await _run([A.VALUATION], trace_id="t-1")
    first = llm.judge_prompt.index(f"({order[0]},")
    assert first < llm.judge_prompt.index(f"({order[1]},")


async def test_judge_missing_axis_raises():
    with pytest.raises(LLMOutputInvalidError):
        await _run([A.VALUATION, A.RISK], llm=FakeLLM([A.VALUATION]))


async def test_ungrounded_claims_are_dropped():
    run, _ = await _run([A.VALUATION], llm=FakeLLM([A.VALUATION], bull_ev="S99"))
    assert sorted(run.removed_claim_ids) == ["000660-valuation-B1", "000660-valuation-R1",
                                             "005930-valuation-B1", "005930-valuation-R1"]
    assert run.result.comparison.axes[0].per_company["005930"].bull.claims == []


@pytest.mark.parametrize("companies", [[SS], [SS, SS]])
async def test_rejects_wrong_companies_for_compare(companies):
    async def fetch(*_):
        return []
    with pytest.raises(ValueError):
        await run_debate(query="q", companies=companies, precheck=_pre([A.VALUATION]), fetch_evidence=fetch,
                         trace_id="t", data_as_of=None)


def test_own_values_fill_bare_and_prefixed_ids_for_own_company_only():
    from agents.debate_renewal.compare_flow import own_values
    values = {"005930.per": "12.3배", "000660.per": "8.1배"}
    assert own_values(values, "005930") == {"005930.per": "12.3배", "per": "12.3배"}


async def test_bare_placeholder_in_company_debate_is_filled():
    bundle = {"documents": {"results": [_doc("d1")]},
              "metrics": [{"metric_id": "per", "name": "PER", "value": 12.3, "display": "12.3배",
                           "chunk_id": "metric:005930:per:2026-11-10", "as_of": "2026-11-10"}]}
    run, _ = await _run([A.VALUATION], llm=FakeLLM([A.VALUATION], bull_text="PER {{per}}"),
                        rows={("005930", A.VALUATION): bundle})
    assert run.result.comparison.axes[0].per_company["005930"].bull.claims[0].text == "PER 12.3배"


async def test_fetch_concurrency_is_limited():
    from agents.debate_renewal import compare_flow
    state = {"now": 0, "max": 0}

    async def fetch(company, agenda, query, as_of):
        state["now"] += 1
        state["max"] = max(state["max"], state["now"])
        await asyncio.sleep(0.01)
        state["now"] -= 1
        return [_doc(f"{company.ticker}-{agenda.value}")]

    await run_debate(query="q", companies=[SS, HX], precheck=_pre([A.VALUATION, A.RISK, A.GROWTH]), fetch_evidence=fetch,
                     trace_id="t", data_as_of=None, llm_client=FakeLLM([A.VALUATION, A.RISK, A.GROWTH]))
    assert state["max"] == compare_flow.FETCH_CONCURRENCY


async def test_alias_list_removes_other_spelling_of_the_other_company(monkeypatch):
    from agents.debate_renewal import compare_flow
    monkeypatch.setattr(compare_flow, "company_aliases",
                        lambda tickers: {"005930": ["삼성전자"], "000660": ["SK하이닉스", "하이닉스"]})
    seen = []
    async def fetch(company, agenda, query, as_of):
        seen.append((company.ticker, query))
        return [_doc(f"{company.ticker}-{agenda.value}")]
    await run_debate(query="삼성전자랑 하이닉스 비교. SK하이닉스 HBM은?", companies=[SS, HX], precheck=_pre([A.VALUATION]),
                     fetch_evidence=fetch, trace_id="t", data_as_of=None, llm_client=FakeLLM([A.VALUATION]),
                     mentions=MENTIONS)
    assert dict(seen)["005930"] == "삼성전자랑 비교. HBM은?"
