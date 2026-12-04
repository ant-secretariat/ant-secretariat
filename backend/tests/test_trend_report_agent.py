import json
from types import SimpleNamespace

import pytest

from agents.trend_report import service
from agents.trend_report.evidence import public_evidence, select_evidence
from agents.trend_report.schemas import TrendReportRequest
from agents.trend_report.service import TrendReportAgent, to_envelope
from agents.trend_report.target_price import compute_target_price_trend, pick_brokers
from agents.trend_report.verify import check_claim, numbers
from api import trend_report as api
from core.errors import UpstreamUnavailableError
from tools.registry import ToolResult

AS_OF = "2026-11-30"


def _target_prices(brokers=3, up=0, down=0, unchanged=0, revisions=True, records=None):
    return {
        "consensus": {"avg_target_price": 95000 if brokers else None, "min_target_price": 90000 if brokers else None,
                      "max_target_price": 100000 if brokers else None, "broker_count": brokers},
        "revisions": {"window_days": 90, "up": up, "down": down, "unchanged": unchanged, "new": 0, "brokers": []}
        if revisions else None,
        "records": records if records is not None else
        ([{"published_at": "2026-11-20", "mbcr_name": "A", "broker_key": "A", "target_price_adjusted": 95000}]
         if brokers else []),
    }


@pytest.mark.parametrize("kwargs, direction", [
    ({"brokers": 2, "up": 5}, "근거 부족"),          # 컨센서스 3곳 미만
    ({"revisions": False}, "근거 부족"),             # 개정 조회 실패
    ({}, "유지"),                                    # 개정 없음
    ({"unchanged": 3}, "유지"),                      # 모두 같은 가격
    ({"up": 2, "down": 1}, "상향"),                  # r = 2/3 경계
    ({"up": 1, "down": 2}, "하향"),                  # r = 1/3 경계
    ({"up": 1, "down": 1}, "혼조"),
])
def test_target_price_direction(kwargs, direction):
    assert compute_target_price_trend(_target_prices(**kwargs))["direction"] == direction


def test_target_price_display_and_unknown_revisions():
    trend = compute_target_price_trend(_target_prices(up=5, down=1))
    assert trend["display"] == "최근 3개월 목표가 상향 5곳 · 하향 1곳 · 평균 95,000원"
    assert trend["revisions"] == {"window_days": 90, "up": 5, "down": 1, "unchanged": 0}  # 계약 모양
    assert compute_target_price_trend(_target_prices(revisions=False))["revisions"] is None  # 0이 아니라 null


def _chunk(chunk_id, doc_id, score, day, kind="report", content="가" * 800, broker_key="키움"):
    return {"chunk_id": chunk_id, "doc_id": doc_id, "report_id": doc_id, "score": score, "date": f"2026-11-{day:02d}",
            "document_type": kind, "content": content, "author_org": "키움증권", "broker_key": broker_key}


def test_select_evidence_dedupes_caps_and_orders():
    reports = [_chunk(f"A{i}", "A", 0.9 - i * 0.01, 10 + i) for i in range(3)]          # 같은 문서 3조각
    reports += [_chunk(f"B{i}", f"B{i}", 0.5 - i * 0.01, 1 + i) for i in range(6)]       # 관련도 낮은 순
    context = {
        "ticker": "005930",
        "report_documents": {"results": reports},
        "news_documents": {"results": [_chunk("N1", "N1", 0.3, 5, "news")]},
        "target_prices": _target_prices(up=2, down=1, records=[{"published_at": "2026-11-28"}]),
        "price_data": {"latest": {"price_date": "2026-11-28", "current_price": 71000}},
        "macro_data": {"indicators": [{"indicator_name": "원/달러", "unit": "원",
                                       "records": [{"date": "2026-11-27", "value": 1390.5},
                                                   {"date": "2026-11-28", "value": 1388.0}]}]},
    }
    disclosures = [{"disclosure_id": f"DART_{i}", "date": "2026-11-20", "title": f"공시{i}", "summary": "요약"}
                   for i in range(5)]
    trend = compute_target_price_trend(context["target_prices"])

    evidence = select_evidence(context, disclosures, trend)
    reports_picked = [e for e in evidence if e["document_type"] == "report"]

    assert [e["chunk_id"] for e in reports_picked] == ["A1", "A0", "B2", "B1", "B0"]  # A2 제외, 상위 5개, 최신순
    assert len(reports_picked[0]["content_preview"]) == 240 and len(reports_picked[0]["content"]) == 700
    assert sum(e["document_type"] == "disclosure" for e in evidence) == 3
    structured = {e["chunk_id"]: e for e in evidence if e["document_type"] == "structured"}
    assert structured["structured:target_price:005930:2026-11-28"]["content_preview"].startswith("최근 3개월 목표가 상향 2곳")
    assert structured["structured:price:005930:2026-11-28"]["content_preview"] == "종가 71,000원 (2026-11-28)"
    assert "원/달러 1388.0원 (2026-11-28)" in structured["structured:macro:macro:2026-11-28"]["content_preview"]
    assert [e["evidence_id"] for e in evidence] == [f"S{i}" for i in range(1, len(evidence) + 1)]
    assert all("content" not in e for e in public_evidence(evidence))


def test_pick_brokers_farthest_above_and_below_with_reports():
    records = [
        {"mbcr_name": "키움", "broker_key": "키움", "published_at": "2026-11-20", "target_price_adjusted": 120000, "opinion_norm": "매수"},
        {"mbcr_name": "NH투자", "broker_key": "NH", "published_at": "2026-11-21", "target_price_adjusted": 80000, "opinion_norm": "중립"},
        {"mbcr_name": "삼성", "broker_key": "삼성", "published_at": "2026-11-22", "target_price_adjusted": 130000, "opinion_norm": "매수"},
    ]
    evidence = [{"document_type": "report", "broker_key": key} for key in ("키움", "NH")]  # 삼성 리포트 없음
    picked = pick_brokers(_target_prices(records=records), evidence, AS_OF)
    assert [(b["broker"], b["target_price"]) for b in picked] == [("키움", 120000), ("NH투자", 80000)]


def test_numbers_and_check_claim():
    assert numbers("HBM3E 2026년 3분기 매출 10.4조원, 점유율 35%") == [10.4e12, 35]
    evidence = {"S1": {"content": "3분기 매출 10조 4,000억원에서 10.4조로 늘었고 점유율 35.2%"}}
    ok = {"claim_id": "c", "text": "매출 10.4조원, 점유율 34%", "claim_type": "numeric", "evidence_ids": ["S1"]}
    assert check_claim(ok, evidence) == ["number"]  # 34 vs 35.2는 1% 밖 (35였다면 통과)
    ok["text"] = "매출이 10.4조원으로 늘었다"
    assert check_claim(ok, evidence) == []
    bad = {"claim_id": "d", "text": "지금 매수하세요 {{per}}", "claim_type": "opinion", "evidence_ids": ["S9"]}
    assert check_claim(bad, evidence) == ["citation", "forbidden", "placeholder"]


def _llm(payloads):
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        payload = payloads[min(len(calls), len(payloads)) - 1]
        content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=None)

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)), calls=calls)


def _draft(**over):
    claim = lambda text, ids, kind="event": {"text": text, "claim_type": kind, "evidence_ids": ids}  # noqa: E731
    base = {
        "summary": [claim("HBM 수요가 늘고 있다 [S1]", ["S1"])],
        "positive_factors": [claim("지금 매수하세요", ["S1"], "opinion")],          # 금지 표현 → 바로 철회
        "risk_factors": [claim("재고 9조원이 부담이다", ["S1"], "numeric")],          # 숫자 없음 → 보완으로 통과
        "news_issue_cards": [],
        "broker_views": [{"broker_key": "키움", "view": claim("키움은 HBM 수요를 강조한다", ["S1"], "opinion")}],
        "target_price_comment": "목표가는 상향 흐름이다",
        "macro_comment": None,
    }
    return {**base, **over}


def _context(tier="report", results=None):
    records = [{"mbcr_name": "키움", "broker_key": "키움", "published_at": "2026-11-20",
                "target_price_adjusted": 120000, "opinion_norm": "매수"}]
    return {"ticker": "005930", "data_tier": tier,
            "report_documents": {"results": results if results is not None else
                                 [_chunk("A0", "A", 0.9, 20, content="HBM 수요 증가")]},
            "target_prices": _target_prices(brokers=3, up=2, down=1, records=records)}


def _fake_invoke(calls, context, gap_results=()):
    async def fake_invoke(name, args, *, caller):
        calls.append((name, args, caller))
        if name == "get_agent_context":
            return ToolResult(data=context)
        if name == "get_disclosure_data":
            return ToolResult(data=None, error="timeout")  # 공시 실패는 공시 근거만 빠지고 failed_parts에
        if name == "search_documents":
            return ToolResult(data={"results": list(gap_results)})
        if name == "get_derived_snapshot":
            return ToolResult(data={"ticker": "005930", "as_of": AS_OF, "valuation": {"per": 12.3}})
        raise AssertionError(name)
    return fake_invoke


def _patch(monkeypatch, fake):
    monkeypatch.setattr(service, "invoke", fake)
    monkeypatch.setattr("agents.trend_report.gap_fill.invoke", fake)


def _request(**over):
    return TrendReportRequest(**{"ticker": "005930", "company": "삼성전자", "sector": "반도체", "as_of_date": AS_OF, **over})


async def test_run_trend_report_verifies_fills_and_retracts(monkeypatch):
    calls = []
    gap = [_chunk("G1", "G", 0.8, 25, content="재고자산 9조원 수준")]
    _patch(monkeypatch, _fake_invoke(calls, _context(), gap))
    llm = _llm([_draft()])

    result = await TrendReportAgent(llm_client=llm).run_trend_report(_request())

    assert {(n, a["as_of"], c) for n, a, c in calls if n != "search_documents"} == {
        ("get_agent_context", AS_OF, "trend_report"), ("get_disclosure_data", AS_OF, "trend_report")}
    cards = result.cards
    assert cards["summary"][0] == {"claim_id": "summary-1", "text": "HBM 수요가 늘고 있다", "claim_type": "event",
                                   "evidence_ids": ["S1"]}  # [S1] 표시는 text에서 뺀다
    assert cards["positive_factors"] == []
    gap_id = next(e["evidence_id"] for e in result.evidence if e["chunk_id"] == "G1")
    assert cards["risk_factors"][0]["evidence_ids"] == ["S1", gap_id]
    assert next(e for e in result.evidence if e["chunk_id"] == "G1")["evidence_source"] == "gap_fill"
    assert cards["broker_differences"][0]["broker"] == "키움" and cards["broker_differences"][0]["target_price"] == 120000
    assert cards["target_price_trend"]["direction"] == "상향" and cards["target_price_trend"]["comment"] == "목표가는 상향 흐름이다"
    assert result.verification == {"checked": 4, "retracted": 1, "gap_filled": 1,
                                   "failed_checks": {"forbidden": 1, "number": 1}}
    assert result.status == "partial" and result.failed_parts == ["disclosures", "positive_factors"]
    envelope = to_envelope(result)
    assert envelope["reason"]["next_action"] == {"type": "retry_failed_parts",
                                                 "payload": {"failed_parts": ["disclosures", "positive_factors"]}}
    assert envelope["meta"]["data_as_of"] == "2026-11-25" and envelope["meta"]["prompt_version"] == "trend_report.v2"


async def test_all_core_claims_retracted_is_empty(monkeypatch):
    _patch(monkeypatch, _fake_invoke([], _context()))
    llm = _llm([_draft(summary=[], risk_factors=[{"text": "부채 7조원", "claim_type": "numeric", "evidence_ids": ["S1"]}])])
    result = await TrendReportAgent(llm_client=llm).run_trend_report(_request())
    assert result.status == "empty" and result.cards["risk_factors"] == []
    assert to_envelope(result)["status"] == "partial"  # 다시 시도할 수 있게


async def test_news_only_hides_broker_view_and_derived_only_uses_snapshot(monkeypatch):
    calls = []
    _patch(monkeypatch, _fake_invoke(calls, _context("news_only")))
    result = await TrendReportAgent(llm_client=_llm([_draft()])).run_trend_report(_request())
    assert result.cards["broker_differences"] == []

    _patch(monkeypatch, _fake_invoke(calls, _context("derived_only", results=[])))
    result = await TrendReportAgent(llm_client=_llm([_draft()])).run_trend_report(_request())
    assert any(n == "get_derived_snapshot" for n, _, _ in calls)
    assert any(e["chunk_id"].startswith("structured:derived:") for e in result.evidence)
    assert result.cards["positive_factors"] == [] and result.cards["broker_differences"] == []


async def test_invalid_llm_output_twice_is_503(monkeypatch):
    monkeypatch.setattr(service, "invoke", _fake_invoke([], _context()))
    llm = _llm(["{not json"])
    with pytest.raises(UpstreamUnavailableError, match="트렌드 리포트"):
        await TrendReportAgent(llm_client=llm).run_trend_report(_request())
    assert len(llm.calls) == 2  # 1회 재요청


async def test_context_failure_is_503(monkeypatch):
    async def fake_invoke(name, args, *, caller):
        return ToolResult(data=None, error="timeout")

    monkeypatch.setattr(service, "invoke", fake_invoke)
    with pytest.raises(UpstreamUnavailableError):
        await TrendReportAgent(llm_client=_llm([_draft()])).run_trend_report(_request())


async def test_all_parts_failed_is_503(monkeypatch):
    async def fake_invoke(name, args, *, caller):
        if name == "get_agent_context":  # 묶음은 왔지만 안의 조회가 모두 실패
            return ToolResult(data={"ticker": "005930", "target_prices": {"error": "target_price_unavailable"},
                                    "report_documents": {"results": [], "reason": "search_unavailable"}})
        return ToolResult(data={"disclosures": [], "error": "disclosure_unavailable"})

    monkeypatch.setattr(service, "invoke", fake_invoke)
    with pytest.raises(UpstreamUnavailableError):
        await TrendReportAgent(llm_client=_llm([_draft()])).run_trend_report(_request())


async def test_orchestrate_route_gate_and_macro_only(monkeypatch):
    from orchestrator.gate import GateResult

    async def fake_gate(inputs, **kwargs):
        assert kwargs["route"] == ("trend_report", None)
        return GateResult(companies=[{"ticker": "005930", "company": "삼성전자", "sector": "반도체", "tier": "T1"}],
                          data_status={"005930": {"ticker": "005930", "report_count": 3}})

    async def fake_alternatives(ticker):
        return [{"ticker": "000660", "company": "SK하이닉스"}]

    monkeypatch.setattr(api, "resolve_and_check", fake_gate)
    monkeypatch.setattr(api, "alternatives_for", fake_alternatives)
    monkeypatch.setattr(service, "invoke", _fake_invoke([], _context("macro_only", results=[])))
    envelope = await api.orchestrate_trend_report(api.TrendReportApiRequest(company="삼성전자"))
    assert envelope["status"] == "rejected" and envelope["reason"]["code"] == "no_data"


def test_legacy_cards_keep_old_fe_shape():
    claim = {"claim_id": "summary-1", "text": "HBM 수요", "claim_type": "event", "evidence_ids": ["S1", "S2"]}
    cards = {"summary": [claim], "positive_factors": [claim], "risk_factors": [], "news_issue_cards": [],
             "broker_differences": [{"broker": "키움", "view": claim}], "target_price_trend": {"comment": "x"},
             "macro_comment": None}
    legacy = api.legacy_cards(cards)
    assert legacy["summary"] == ["HBM 수요 [S1][S2]"]
    assert legacy["positive_factors"] == [{"description": "HBM 수요 [S1][S2]", "evidence": ["S1", "S2"]}]
    assert legacy["broker_differences"] == [{"broker": "키움", "view": "HBM 수요 [S1][S2]"}]
    assert legacy["macro_comment"] == ""
