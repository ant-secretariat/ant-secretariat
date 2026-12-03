import pytest

from agents.trend_report import service
from agents.trend_report.evidence import select_evidence
from agents.trend_report.report_generator import parse_cards
from agents.trend_report.schemas import TrendReportRequest
from agents.trend_report.service import TrendReportAgent
from agents.trend_report.target_price import compute_target_price_trend
from core.errors import UpstreamUnavailableError
from tools.registry import ToolResult


def _target_prices(brokers=3, up=0, down=0, unchanged=0, revisions=True):
    return {
        "consensus": {"avg_target_price": 95000 if brokers else None, "min_target_price": 90000 if brokers else None,
                      "max_target_price": 100000 if brokers else None, "broker_count": brokers},
        "revisions": {"window_days": 90, "up": up, "down": down, "unchanged": unchanged, "new": 0, "brokers": []}
        if revisions else None,
        "records": [{"published_at": "2026-11-20"}, {"published_at": "2026-11-28"}] if brokers else [],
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
    assert trend["avg_target_price"] == 95000

    unknown = compute_target_price_trend(_target_prices(revisions=False))
    assert unknown["revision_up"] is None and unknown["revision_down"] is None  # 0이 아니라 null


def _chunk(chunk_id, doc_id, score, day, kind="report"):
    return {"chunk_id": chunk_id, "doc_id": doc_id, "report_id": doc_id, "score": score, "date": f"2026-11-{day:02d}",
            "document_type": kind, "content": "가" * 500, "author_org": "키움증권", "broker_key": "키움"}


def test_select_evidence_dedupes_caps_and_orders():
    reports = [_chunk(f"A{i}", "A", 0.9 - i * 0.01, 10 + i) for i in range(3)]          # 같은 문서 3조각
    reports += [_chunk(f"B{i}", f"B{i}", 0.5 - i * 0.01, 1 + i) for i in range(6)]       # 관련도 낮은 순
    context = {
        "ticker": "005930",
        "report_documents": {"results": reports},
        "news_documents": {"results": [_chunk("N1", "N1", 0.3, 5, "news")]},
        "target_prices": _target_prices(up=2, down=1),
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
    assert len(reports_picked[0]["content_preview"]) == 240
    assert sum(e["document_type"] == "disclosure" for e in evidence) == 3
    structured = {e["chunk_id"]: e for e in evidence if e["document_type"] == "structured"}
    assert structured["structured:target_price:005930:2026-11-28"]["content_preview"].startswith("최근 3개월 목표가 상향 2곳")
    assert structured["structured:price:005930:2026-11-28"]["content_preview"] == "종가 71,000원 (2026-11-28)"
    assert "원/달러 1388.0원 (2026-11-28)" in structured["structured:macro:macro:2026-11-28"]["content_preview"]
    assert [e["evidence_id"] for e in evidence] == [f"S{i}" for i in range(1, len(evidence) + 1)]


class FakeGenerator:
    def generate_cards(self, request, evidence, target_trend):
        self.evidence = evidence
        return {**parse_cards('{"summary": ["HBM 수요가 핵심이다 [S1]"]}'),
                "target_price_trend": {"direction": "상향", "avg_target_price": 1, "comment": "목표가 상향 흐름"}}


async def test_run_trend_report_uses_registry_and_code_target_price(monkeypatch):
    calls = []

    async def fake_invoke(name, args, *, caller):
        calls.append((name, args, caller))
        if name == "get_agent_context":
            return ToolResult(data={"ticker": "005930", "data_tier": "report",
                                    "report_documents": {"results": [_chunk("A0", "A", 0.9, 20)]},
                                    "target_prices": _target_prices(brokers=2)})
        return ToolResult(data=None, error="timeout")  # 공시 실패는 공시 근거만 빠진다

    monkeypatch.setattr(service, "invoke", fake_invoke)
    result = await TrendReportAgent(generator=FakeGenerator()).run_trend_report(
        TrendReportRequest(ticker="005930", company="삼성전자", sector="반도체", as_of_date="2026-11-30"))

    assert {(name, args["as_of"], caller) for name, args, caller in calls} == {
        ("get_agent_context", "2026-11-30", "trend_report"), ("get_disclosure_data", "2026-11-30", "trend_report")}
    card = result.cards["target_price_trend"]
    assert card["direction"] == "근거 부족" and card["avg_target_price"] == 95000  # LLM 숫자는 버림
    assert card["comment"] == "목표가 상향 흐름"
    assert result.data_status["evidence_counts"] == {"report": 1, "news": 0, "disclosure": 0}


async def test_run_trend_report_context_failure_is_503(monkeypatch):
    async def fake_invoke(name, args, *, caller):
        return ToolResult(data=None, error="timeout")

    monkeypatch.setattr(service, "invoke", fake_invoke)
    with pytest.raises(UpstreamUnavailableError):
        await TrendReportAgent(generator=FakeGenerator()).run_trend_report(
            TrendReportRequest(ticker="005930", company="삼성전자"))


async def test_run_trend_report_all_parts_failed_is_503(monkeypatch):
    async def fake_invoke(name, args, *, caller):
        if name == "get_agent_context":  # 묶음은 왔지만 안의 조회가 모두 실패
            return ToolResult(data={"ticker": "005930", "target_prices": {"error": "target_price_unavailable"},
                                    "report_documents": {"results": [], "reason": "search_unavailable"}})
        return ToolResult(data={"disclosures": [], "error": "disclosure_unavailable"})

    monkeypatch.setattr(service, "invoke", fake_invoke)
    with pytest.raises(UpstreamUnavailableError):
        await TrendReportAgent(generator=FakeGenerator()).run_trend_report(
            TrendReportRequest(ticker="005930", company="삼성전자"))
