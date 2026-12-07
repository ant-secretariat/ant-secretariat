"""비교 모드 기준선 실행기(eval/compare) 테스트. LLM·데이터 없이 순수 부분만."""
from __future__ import annotations

import json
import re

from agents.debate_renewal.compare_flow import presentation_order
from agents.debate_renewal.contracts import AgendaId, DataTier
from agents.debate_renewal.eval.compare.run import PAIRS, cited_tickers, order_trace_ids, summarize
from agents.debate_renewal.schemas import CompanyMeta

SS = CompanyMeta(ticker="005930", company="삼성전자", sector="IT", data_tier=DataTier.REPORT)
HX = CompanyMeta(ticker="000660", company="SK하이닉스", sector="IT", data_tier=DataTier.REPORT)


def test_pairs_file_is_well_formed():
    spec = json.loads(PAIRS.read_text(encoding="utf-8"))
    ids = [p["id"] for p in spec["pairs"]]
    assert spec["version"].startswith("cs-") and re.fullmatch(r"\d{4}-\d{2}-\d{2}", spec["as_of"])
    assert len(ids) == len(set(ids))
    for p in spec["pairs"]:
        assert len(p["tickers"]) == 2 and p["tickers"][0] != p["tickers"][1]
        assert all(re.fullmatch(r"\d{6}", t) for t in p["tickers"])
        assert p["focus"] is None or p["focus"] in {a.value for a in AgendaId}
        assert p.get("relation") in (None, "affiliate", "parent_subsidiary")
        assert set(p.get("expected") or {}) <= {a.value for a in AgendaId}
        assert set((p.get("expected") or {}).values()) <= set(p["tickers"]) | {"tie"}


def test_order_trace_ids_give_both_orders():
    traces = order_trace_ids("p01", [SS, HX])
    assert presentation_order([SS, HX], traces["ab"])[0].ticker == "005930"
    assert presentation_order([SS, HX], traces["ba"])[0].ticker == "000660"


def _row(pair, order, axes, stances, mode="compare"):
    return {"pair": pair, "order": order, "mode": mode, "secs": 30.0, "prompt_tokens": 100, "completion_tokens": 10,
            "repaired": False, "removed": 0, "axes": axes, "stances": stances}


def test_summarize_counts_ties_neutral_and_order_flips():
    rows = [
        _row("p01", "ab", {"valuation": "tie", "risk": "005930"}, {"005930": "neutral", "000660": "bullish"}),
        _row("p01", "ba", {"valuation": "tie", "risk": "000660"}, {"005930": "neutral", "000660": "neutral"}),
        _row("p02", "ab", {}, {}, mode="single"),
    ]
    s = summarize(rows)
    assert s["runs"] == 3 and s["compare_runs"] == 2 and s["single_fallback"] == 1
    assert s["axes"] == 4 and s["tie_rate"] == 0.5
    assert s["neutral_rate"] == 0.75
    assert s["order_pairs"] == 2 and s["order_flip_rate"] == 0.5  # risk만 순서에 따라 달라짐


def _axis(reason, a_ids, b_ids):
    side = lambda ids: {"claims": [{"evidence_ids": ids}]}
    return {"per_company": {"005930": {"bull": side(a_ids), "bear": side([])},
                            "000660": {"bull": side(b_ids), "bear": side([])}},
            "axis_verdict": {"stronger": "tie", "reason": reason}}


def test_cited_tickers_maps_reason_refs_to_companies():
    assert cited_tickers(_axis("삼성은 (S1, S4), 하이닉스는 S12", ["S1"], ["S12"])) == ["000660", "005930"]
    assert cited_tickers(_axis("삼성은 S1만", ["S1"], ["S12"])) == ["005930"]
    assert cited_tickers(_axis("S121은 없는 근거, XS12도 아님", ["S1"], ["S12"])) == []


def test_summarize_counts_tie_reasons_citing_both_companies():
    rows = [dict(_row("p01", "ab", {"valuation": "tie", "risk": "005930"}, {}),
                 cited={"valuation": ["000660", "005930"], "risk": ["005930"]}),
            dict(_row("p02", "ab", {"valuation": "tie"}, {}), cited={"valuation": []})]
    s = summarize(rows)
    assert s["both_cited_rate"] == round(1 / 3, 3) and s["tie_both_cited_rate"] == 0.5


def test_summarize_uses_focus_expected_and_relation_notes():
    pairs = {"p01": {"focus": "risk", "expected": {"risk": "005930"}},
             "p02": {"focus": "growth", "relation": "affiliate"}}
    rows = [dict(_row("p01", "ab", {"valuation": "tie", "risk": "005930"}, {}), selected=["valuation", "risk"],
                 cited={"valuation": ["000660", "005930"], "risk": ["005930"]}),
            dict(_row("p02", "ab", {"valuation": "tie"}, {}), selected=["valuation"], cited={"valuation": []})]
    s = summarize(rows, pairs)
    assert s["focus_selected_rate"] == 0.5  # p02는 growth가 뽑히지 않음
    assert s["focus_axes"] == 1 and s["focus_tie_rate"] == 0.0 and s["focus_both_cited_rate"] == 0.0
    assert s["expected_axes"] == 1 and s["expected_match_rate"] == 1.0
    assert s["by_relation"]["competitor"]["axes"] == 2 and s["by_relation"]["affiliate"]["tie_rate"] == 1.0
