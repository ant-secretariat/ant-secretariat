"""관문1 (orchestrator/gate.py·requirements.py·uncovered.py, 오케스트레이터 기획서 5·7장)."""
import asyncio

import pytest

from core.errors import UpstreamUnavailableError
from orchestrator import gate
from orchestrator.requirements import ROUTE_REQUIREMENTS, check_coverage
from orchestrator.uncovered import mask_query
from tools.registry import ToolResult


def status(**counts):
    sources = {s: {"count": 0, "latest": None} for s in ("report", "news", "disclosure", "price", "macro", "derived")}
    sources["macro"]["count"] = 13  # 시장 지표는 T0 종목에도 늘 있음
    for source, count in counts.items():
        sources[source]["count"] = count
    return {"sources": sources, "error": None}


COMPANIES = {
    "삼성전자": {"status": "exact", "ticker": "005930", "company": "삼성전자", "sector": "IT", "tier": "T1",
               "data_status": status(report=10, price=700, derived=1)},
    "SK하이닉스": {"status": "exact", "ticker": "000660", "company": "SK하이닉스", "sector": "IT", "tier": "T1",
                "data_status": status(price=700)},
    "작은회사": {"status": "exact", "ticker": "999990", "company": "작은회사", "sector": "", "tier": "T0",
             "data_status": status()},
    "삼성전자우": {"status": "exact", "ticker": "005935", "company": "삼성전자우", "sector": "IT", "tier": "T1",
               "is_preferred": True, "data_status": status(price=700)},
    "삼성": {"status": "ambiguous", "candidates": [{"ticker": "005930"}]},
    "없는회사": {"status": "not_found"},
}
ALTERNATIVES = [{"ticker": "000660", "company": "SK하이닉스", "match": "sector_l2", "market_cap": 1}]


@pytest.fixture
def calls(monkeypatch):
    log, tools = [], {"alternatives": ALTERNATIVES, "mentions": [{"ticker": "005930"}], "down": set()}

    async def fake_invoke(name, args, *, caller):
        assert caller == "orchestrator"
        if name in tools["down"]:
            return ToolResult(None, f"{name}_unavailable")
        if name == "resolve_company":
            return ToolResult(COMPANIES[args["company_input"]])
        if name == "suggest_alternatives":
            return ToolResult({"alternatives": tools["alternatives"]})
        return ToolResult({"mentions": tools["mentions"]})

    monkeypatch.setattr(gate, "invoke", fake_invoke)
    monkeypatch.setattr(gate, "log_uncovered_query", lambda **kw: log.append(kw))
    return {"log": log, "tools": tools}


def check(inputs, route=("trend_report", None), max_companies=1, query=None):
    return asyncio.run(gate.resolve_and_check(inputs, route=route, max_companies=max_companies, user_id="u1",
                                              query=query))


def reason(result):
    return result.envelope["reason"]


def test_ok_returns_contexts_and_mention(calls):
    result = check(["삼성전자"], route=("debate", None), max_companies=2, query="삼성전자 지금 어때?")
    assert not result.rejected and result.mode == "single" and result.mentioned_in_query is True
    assert result.companies == [{"ticker": "005930", "company": "삼성전자", "sector": "IT", "tier": "T1"}]
    calls["tools"]["mentions"] = []
    assert check(["삼성전자"], query="요즘 어때?").mentioned_in_query is None  # 못 찾음 ≠ 언급 없음(R13)
    assert check(["삼성전자"]).mentioned_in_query is False  # 질문 없음


def test_not_found_and_ambiguous_are_rephrase(calls):
    for name in ("없는회사", "삼성"):
        assert reason(check([name]))["next_action"] == {"type": "rephrase_company"}
    assert calls["log"][0]["gate"] == 1 and calls["log"][0]["entity"] is None


def test_uncovered_and_no_data_offer_alternatives(calls):
    for name, code in (("작은회사", "uncovered_company"), ("삼성전자우", "uncovered_company"), ("SK하이닉스", "no_data")):
        r = reason(check([name]))
        assert r["code"] == code
        assert r["next_action"]["payload"]["alternatives"] == [{"ticker": "000660", "company": "SK하이닉스"}]
    assert calls["log"][-1]["entity"] == "000660"


def test_alternatives_failure_or_empty_is_503(calls):
    calls["tools"]["alternatives"] = []
    with pytest.raises(UpstreamUnavailableError):
        check(["작은회사"])
    calls["tools"]["down"].add("suggest_alternatives")
    with pytest.raises(UpstreamUnavailableError):
        check(["작은회사"])


def test_lookup_failure_is_503_not_not_found(calls, monkeypatch):
    calls["tools"]["down"].add("resolve_company")
    with pytest.raises(UpstreamUnavailableError):
        check(["삼성전자"])
    monkeypatch.setitem(COMPANIES, "고장", {**COMPANIES["삼성전자"], "data_status": None})
    calls["tools"]["down"].clear()
    with pytest.raises(UpstreamUnavailableError):
        check(["고장"])


def test_debate_compare_rules(calls):
    r = reason(check(["삼성전자", "SK하이닉스", "작은회사"], route=("debate", None), max_companies=2))
    assert r["code"] == "too_many_companies" and r["next_action"]["payload"]["max_select"] == 2
    r = reason(check(["삼성전자", "작은회사"], route=("debate", None), max_companies=2))
    assert r["code"] == "partial_coverage" and r["next_action"]["payload"]["company"]["ticker"] == "005930"
    assert check(["삼성전자", "SK하이닉스"], route=("debate", None), max_companies=2).mode == "compare"


def test_insight_board_rejects_whole_request_on_one_failing_company(calls):
    route = ("insight_board", "price")
    assert not check(["삼성전자", "SK하이닉스"], route=route, max_companies=3).rejected
    assert reason(check(["삼성전자", "작은회사"], route=route, max_companies=3))["code"] == "uncovered_company"


def test_check_coverage_table():
    trend = ROUTE_REQUIREMENTS[("trend_report", None)]
    assert check_coverage(None, trend) == "unavailable"
    assert check_coverage({"error": "data_status_unavailable", "sources": {}}, trend) == "unavailable"
    assert check_coverage(status(), trend) == "uncovered"  # macro만 있으면 미커버
    assert check_coverage(status(price=1), trend) == "no_data"
    assert check_coverage(status(derived=1), trend) == "ok"
    assert check_coverage(status(price=1), ROUTE_REQUIREMENTS[("insight_board", "disclosure")]) == "ok"


def test_mask_query():
    assert mask_query("내 계좌 12345678 a@b.com 010-1234-5678 삼성 어때") == "내 계좌 *** *** *** 삼성 어때"


def test_uncovered_log_inserts_masked_row(monkeypatch):
    import os
    from pathlib import Path

    import psycopg

    import crawling.db.postgres
    from orchestrator.uncovered import log_uncovered_query

    url = os.getenv("JOB_STORE_TEST_DB_URL")
    if not url:
        pytest.skip("JOB_STORE_TEST_DB_URL 없음")
    migration = Path(__file__).resolve().parents[2] / "supabase" / "migrations" / "20261202110000_uncovered_query_log.sql"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("drop table if exists uncovered_query_log")
        conn.execute(migration.read_text(encoding="utf-8"))
    monkeypatch.setattr(crawling.db.postgres, "connect", lambda: psycopg.connect(url))
    log_uncovered_query(user_id="u1", query="계좌 12345678 작은회사", gate=1, reason_code="uncovered_company",
                        entity="999990", sector="")
    with psycopg.connect(url) as conn:
        row = conn.execute("select user_hash, query_masked, entity, sector from uncovered_query_log").fetchone()
    assert row[0] != "u1" and row[1] == "계좌 *** 작은회사" and row[2] == "999990" and row[3] is None
