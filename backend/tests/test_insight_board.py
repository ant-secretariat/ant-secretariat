"""인사이트보드 (agents/insight_board, 인사이트보드 기획서 v2.3)."""
import asyncio

import pytest

from agents.insight_board import data_client, service
from agents.insight_board.badges import compute_badges
from agents.insight_board.comment_generator import verify_comment
from agents.insight_board.summary import VOLATILITY_LABEL, summarize_for_comment
from core.errors import UpstreamUnavailableError
from tools.registry import ToolResult

SAMSUNG = {"ticker": "005930", "company": "삼성전자"}
HYNIX = {"ticker": "000660", "company": "SK하이닉스"}
PRICES = [{"price_date": "2026-12-02", "close": 101_200}, {"price_date": "2026-12-01", "close": 99_000},
          {"price_date": "2026-11-28", "close": 100_000}]  # 최신 날짜부터
SNAPSHOT = {"price_trend": {"volatility_1m": 0.40, "volatility_1m_market_threshold": 0.35}}


@pytest.fixture
def tools(monkeypatch):
    """도구 이름·ticker → 결과. 값이 Exception이면 던진다."""
    table, comments = {}, {"text": "삼성전자는 기간 중 1.2% 올랐어요.", "calls": 0}

    async def fake_invoke(name, args, *, caller):
        assert caller == "insight_board" and args["as_of"]
        value = table.get((name, args.get("ticker")), ToolResult({}))
        if isinstance(value, Exception):
            raise value
        return value

    def fake_generate(summary):
        comments["calls"] += 1
        return comments["text"]

    monkeypatch.setattr(data_client, "invoke", fake_invoke)
    monkeypatch.setattr(service, "generate_comment", fake_generate)
    return table, comments


def run(companies, feature):
    return asyncio.run(service.run_insight_board(companies, feature))


def test_one_failing_company_is_partial_and_others_still_shown(tools):
    table, _ = tools
    table[("get_price_data", "005930")] = ToolResult({"prices": PRICES})
    table[("get_derived_snapshot", "005930")] = ToolResult(SNAPSHOT)
    table[("get_price_data", "000660")] = ToolResult({"prices": [], "error": "price_unavailable"}, "price_unavailable")
    envelope = run([SAMSUNG, HYNIX], "price")

    assert envelope["status"] == "partial"
    assert envelope["reason"]["next_action"] == {"type": "retry_failed_parts", "payload": {"failed_parts": ["000660"]}}
    items = {i["ticker"]: i for i in envelope["data"]["items"]}
    assert items["005930"]["status"] == "ok" and items["000660"]["error"] == "price_unavailable"
    badges = envelope["data"]["badges"]
    assert [b["type"] for b in badges] == ["price_change", "volatility_high"]
    assert badges[0]["label"] == "삼성전자 +1.2%" and badges[0]["value"] == 0.012 and badges[0]["direction"] == "up"
    assert envelope["data"]["comment"] == {"text": "삼성전자는 기간 중 1.2% 올랐어요.", "verified": True}
    assert envelope["meta"]["data_as_of"] == "2026-12-02"


def test_derived_snapshot_failure_only_drops_volatility_badge(tools):
    table, _ = tools
    table[("get_price_data", "005930")] = ToolResult({"prices": PRICES})
    table[("get_derived_snapshot", "005930")] = RuntimeError("db")
    envelope = run([SAMSUNG], "price")
    assert envelope["status"] == "ok"
    assert [b["type"] for b in envelope["data"]["badges"]] == ["price_change"]


def test_all_empty_is_ok_without_badges_or_llm(tools):
    table, comments = tools
    table[("get_disclosure_data", "005930")] = ToolResult({"disclosures": []})
    envelope = run([SAMSUNG], "disclosure")
    assert envelope["status"] == "ok" and envelope["data"]["items"][0]["status"] == "empty"
    assert envelope["data"]["badges"] == [] and envelope["data"]["comment"] == {"text": "", "verified": False}
    assert comments["calls"] == 0 and envelope["meta"]["data_as_of"] is None


def test_all_failed_is_503(tools):
    table, _ = tools
    table[("get_disclosure_data", "005930")] = ToolResult(None, "get_disclosure_data_failed")
    with pytest.raises(UpstreamUnavailableError):
        run([SAMSUNG], "disclosure")


def test_unverified_comment_is_dropped(tools):
    table, comments = tools
    table[("get_price_data", "005930")] = ToolResult({"prices": PRICES})
    comments["text"] = "삼성전자는 5% 올랐어요."  # 요약에 없는 숫자
    assert run([SAMSUNG], "price")["data"]["comment"] == {"text": "", "verified": False}


def test_macro_is_one_item_with_direction_badges(tools):
    table, _ = tools
    table[("get_macro_data", None)] = ToolResult({"indicators": [
        {"indicator_id": "CPI", "indicator_name": "소비자물가", "frequency": "monthly",
         "records": [{"date": "2026-10-01", "value": 3.1}, {"date": "2026-09-01", "value": 2.9}]},
        {"indicator_id": "USDKRW", "indicator_name": "원달러 환율", "frequency": "daily",
         "records": [{"date": "2026-12-02", "value": 1400.0}, {"date": "2026-12-01", "value": 1400.0}]}]})
    envelope = run([SAMSUNG, HYNIX], "macro")
    assert [(i["ticker"], i["status"]) for i in envelope["data"]["items"]] == [("macro", "ok")]
    assert [b["label"] for b in envelope["data"]["badges"]] == ["소비자물가 상승 · 10월", "원달러 환율 보합 · 12월 2일"]
    assert {b["ticker"] for b in envelope["data"]["badges"]} == {None}


def test_macro_reads_before_date_from_but_not_whole_history(monkeypatch):
    # 월간 지표의 기간 시작 시점 값·직전 달 값이 필요해 date_from보다 앞부터 읽되, 전체 이력은 읽지 않는다
    seen = []

    async def fake_invoke(name, args, *, caller):
        seen.append(args)
        return ToolResult({"indicators": []})

    monkeypatch.setattr(data_client, "invoke", fake_invoke)
    asyncio.run(data_client.fetch_items("macro", [SAMSUNG], "2026-11-20", "2026-12-03", "2026-12-03"))
    asyncio.run(data_client.fetch_items("macro", [SAMSUNG], None, None, "2026-12-03"))   # 기간 없음 → 기준일부터
    assert seen == [{"date_from": "2025-09-16", "date_to": "2026-12-03", "as_of": "2026-12-03"},
                    {"date_from": "2025-09-29", "date_to": None, "as_of": "2026-12-03"}]


CPI = {"indicator_id": "CPI", "indicator_name": "소비자물가", "frequency": "monthly", "records": [
    {"date": "2026-11-01", "value": 3.0}, {"date": "2026-10-01", "value": 3.1}, {"date": "2026-09-01", "value": 2.9}]}
FX = {"indicator_id": "USDKRW", "indicator_name": "원달러 환율", "frequency": "daily", "records": [
    {"date": "2026-12-03", "value": 1400.0}, {"date": "2026-12-02", "value": 1400.0},
    {"date": "2026-11-03", "value": 1380.0}]}


@pytest.mark.parametrize("indicator, date_from, expected", [
    (FX, "2026-11-03", ("2026-11-03", "2026-12-03", "up")),    # 일간: 기간 첫날 vs 마지막 날
    (CPI, "2026-09-01", ("2026-09-01", "2026-11-01", "up")),   # 월간: 기간 시작 달 vs 끝 달
    (CPI, "2026-11-20", ("2026-10-01", "2026-11-01", "down")),  # 시작·끝이 같은 달(발표 지연) → 직전 달
    (FX, None, ("2026-12-02", "2026-12-03", "flat")),           # 기간 없음 → 직전값
    (CPI, "2020-01-01", ("2026-09-01", "2026-11-01", "up")),   # 이력보다 이른 시작 → 가장 오래된 값
])
def test_macro_badge_compares_period_start_and_end(indicator, date_from, expected):
    item = {"ticker": "macro", "company": "매크로 지표", "status": "ok", "data": {"indicators": [indicator]}}
    badge = compute_badges("macro", summarize_for_comment("macro", [item], {}, date_from))[0]
    assert (badge["compared_from"], badge["compared_to"], badge["direction"]) == expected


def test_price_change_within_tenth_percent_is_flat():
    summary = {"companies": [{"ticker": "005930", "company": "삼성전자", "change_rate": 0.0004}]}
    assert compute_badges("price", summary)[0]["direction"] == "flat"


def test_disclosure_summary_counts_types_and_titles():
    item = {"ticker": "005930", "company": "삼성전자", "status": "ok", "data": {"disclosures": [
        {"title": f"공시{n}", "disclosure_type": ["earnings", None, "other", "earnings"][n]} for n in range(4)]}}
    summary = summarize_for_comment("disclosure", [item], {})
    assert summary["companies"][0] == {"ticker": "005930", "company": "삼성전자", "count": 4,
                                       "by_type": {"실적": 2, "기타": 2}, "latest_titles": ["공시0", "공시1", "공시2"]}
    assert compute_badges("disclosure", summary)[0]["label"] == "공시 4건"


@pytest.mark.parametrize("text, expected", [
    ("삼성전자는 1.2% 오르며 101,200원에 마감했어요.", True),   # 비율×100 반올림, 천 단위 쉼표
    ("최고 종가는 12월 2일의 10만 원대였어요.", True),            # 날짜 속 숫자, 만 단위
    (f"{VOLATILITY_LABEL}에 들었어요.", True),                     # 라벨 속 숫자
    ("삼성전자는 3.5% 올랐어요.", False),                          # 요약에 없는 숫자
    ("삼성전자를 지금 매수하세요.", False),                        # 금지 표현
    ("", False),
])
def test_verify_comment(text, expected):
    item = {"ticker": "005930", "company": "삼성전자", "status": "ok", "data": {"prices": PRICES}}
    summary = summarize_for_comment("price", [item], {"005930": SNAPSHOT})
    assert verify_comment(text, summary) is expected


def test_route_runs_gate_then_board_without_user_id(tools, monkeypatch):
    from fastapi.testclient import TestClient

    from api import orchestrator as route
    from main import app
    from orchestrator.gate import GateResult

    table, _ = tools
    table[("get_price_data", "005930")] = ToolResult({"prices": PRICES})
    seen = {}

    async def gate(inputs, **kw):
        seen.update(kw)
        return GateResult(companies=[SAMSUNG], data_status={}, resolved={}, mentioned_in_query=None)

    monkeypatch.setattr(route, "resolve_and_check", gate)
    response = TestClient(app).post("/orchestrate/insight-board", json={"companies": ["삼성전자"], "feature": "price"})
    assert response.status_code == 200 and response.json()["status"] == "ok"
    assert seen["route"] == ("insight_board", "price") and seen["max_companies"] == 3
