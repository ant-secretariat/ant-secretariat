"""온톨로지 시드 정합성 테스트.  python -m pytest ontology/seed/tests -q"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SEED = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SEED))
import ontology_seed as o  # noqa: E402


def test_regenerated_seed_matches_committed_file(tmp_path):
    subprocess.run([sys.executable, "-X", "utf8", str(SEED / "scripts" / "build_seed.py"),
                    str(SEED / "core_companies_2026-11-09.csv"), str(tmp_path)], check=True, capture_output=True)
    assert (tmp_path / "ontology_seed.json").read_bytes() == (SEED / "ontology_seed.json").read_bytes()


def test_default_exposure_hides_drafts_and_review_items():
    assert o.edges("benefits_hurts") == [] and o.edges("exposed_to") == []
    assert [(e["src"], e["dst"]) for e in o.edges("impacts")] == [("CPI_KR", "BASE_RATE_KR")]  # v0.8 데이터 확인분만
    assert o.nodes("issues") == {}
    for e in o.edges("sensitive_to"):
        assert e["status"] == "active" and e["reviewed"] and e["sign_check"] not in ("mismatch", "near_zero")


def test_every_exposed_edge_has_source_method_as_of():
    for kind in o.load()["edges"]:
        for e in o.edges(kind):
            assert e["source"] and e["method"] and e["as_of"], e


def test_company_context_returns_only_reviewed_identity_by_default():
    ctx = o.company_context("005930")
    assert ctx["issues"] == []
    assert "fx_sensitivity" not in ctx["sector"] and "sub_industry" not in ctx["company"]
    assert ctx["sector"]["name"] == "IT"
    assert set(ctx["sector_sensitivities"]) == {"daily", "monthly"}
    assert all(e["weight_frequency"] == "monthly" for e in ctx["sector_sensitivities"]["monthly"])


def test_rejected_sensitivity_is_never_shown_and_keeps_its_basis():
    # 금융 ← 국고채 3년: 가설 +(NIM), 중앙값 −0.087, 시장 효과를 빼면 관계가 사라짐 → rejected (v0.7)
    for draft in (False, True):
        ctx = o.company_context("105560", include_draft=draft)
        assert not any(e["dst"] == "KTB_3Y_KR" for e in ctx["sector_sensitivities"]["daily"])
    e = next(e for e in o.load()["edges"]["sensitive_to"] if (e["src"], e["dst"]) == ("SEC_FIN", "KTB_3Y_KR"))
    assert e["status"] == "rejected" and e["reviewed"] and e["rejection"]["decided_by"] == "유민"
    assert "시장 제거" in e["rejection"]["detail"]
    assert sum(x["status"] == "rejected" for x in o.load()["edges"]["sensitive_to"]) == 19


def test_market_adjusted_check_rejects_the_ten_pending_edges():
    # #56: 시장 효과를 양쪽에서 뺀 값도 기준 미달 → 보류 10개 모두 rejected, 섹터 노출은 KOSPI 8개 그대로
    exposed = [e for e in o.edges("sensitive_to") if e["src_type"] == "SECTOR"]
    assert {e["dst"] for e in exposed} == {"KOSPI"} and len(exposed) == 8
    sens = o.load()["edges"]["sensitive_to"]
    assert not any(e["review_reason"] == "market_unadjusted" for e in sens)
    e = next(e for e in sens if (e["src"], e["dst"]) == ("SEC_IT", "KTB_3Y_KR"))
    assert e["status"] == "rejected" and "#56" in e["rejection"]["basis"]
    ctx = o.company_context("005930", include_draft=True)  # 검수용으로도 기각 엣지는 숨김
    assert not any(e["dst"] == "KTB_3Y_KR" for e in ctx["sector_sensitivities"]["daily"])


def test_include_draft_shows_drafts_but_never_inactive_or_rejected():
    ctx = o.company_context("005930", include_draft=True)
    assert len(ctx["issues"]) >= 4 and "fx_sensitivity" in ctx["sector"]
    assert all(e["status"] not in ("inactive", "rejected") for k in o.load()["edges"] for e in o.edges(k, include_draft=True))


def test_unknown_ticker_returns_empty():
    assert o.company_context("999999") == {}


@pytest.mark.parametrize("kind", ["belongs_to", "sensitive_to", "impacts", "benefits_hurts", "exposed_to", "competes_with"])
def test_edges_use_contract_relation_fields(kind):
    for e in o.load()["edges"][kind]:
        assert {"relation", "src", "dst", "source", "method", "as_of", "valid_from", "valid_to", "evidence_ids", "reviewed"} <= set(e)


def test_tickers_are_six_char_strings_and_weights_in_range():
    for c in o.load()["nodes"]["companies_t1"]:
        assert isinstance(c["ticker"], str) and len(c["ticker"]) == 6
    for e in o.load()["edges"]["sensitive_to"]:
        assert e["weight"] is None or -1 <= e["weight"] <= 1
        assert e["weight_low_n"] is None if e["weight"] is None else isinstance(e["weight_low_n"], bool)


def test_every_sector_has_a_kospi_edge_and_low_n_ones_wait():
    kospi = {e["src"]: e for e in o.load()["edges"]["sensitive_to"] if e["dst"] == "KOSPI"}
    assert set(kospi) == set(o.nodes("sectors"))
    assert all(e["weight"] is not None and e["source"] for e in kospi.values())
    for sec in ("SEC_CONS_STAP", "SEC_UTIL"):  # 종목 2개·1개
        assert kospi[sec]["status"] == "needs_review" and kospi[sec]["review_reason"] == "low_n"


def test_macro_direction_is_exposed_only_with_matching_data():
    # v0.8 (#61): 데이터 판정이 초안과 같은 4개만 direction 노출, 나머지는 초안이라 숨김
    macros = o.nodes("macros")
    shown = {k for k, m in macros.items() if "direction" in m}
    assert shown == {"KTB_3Y_KR", "KTB_10Y_KR", "USD_KRW", "BRENT"}
    ev = macros["KTB_3Y_KR"]["direction_evidence"]
    assert macros["KTB_3Y_KR"]["direction"] == "up_negative" and ev["ci95"][1] < 0 and ev["as_of"] == "2026-11-23"
    assert macros["BASE_RATE_KR"]["direction_evidence"] is None


def test_confirmed_impacts_carries_evidence_and_others_stay_draft():
    imp = o.load()["edges"]["impacts"]
    active = [e for e in imp if e["status"] == "active"]
    assert len(active) == 1 and active[0]["reviewed"] and active[0]["evidence"]["ci95"][0] > 0
    assert all(e["evidence"] is None for e in imp if e["status"] != "active")


def test_holdings_and_reviewed_sub_industry():
    cs = o.nodes("companies_t1")
    holdings = {t for t, c in cs.items() if c["is_holding"]}
    assert len(holdings) == 19 and {"105560", "005490", "028260"} <= holdings  # 금융지주·법적 지주·사업형 지주
    assert cs["105560"]["holding_type"] == "financial" and cs["005930"]["holding_type"] is None
    assert cs["009830"]["sub_industry"] == "화학·태양광" and cs["277810"]["sub_industry"] == "로봇"  # KIND 후보 정정
    assert "sub_industry" not in cs["278470"]  # KIND 후보가 없는 초안은 기본값에서 숨김
    assert sum("sub_industry" in c for c in cs.values()) == 34


def test_company_sensitivity_edges_follow_the_exposure_rule():
    # v0.9 (#56): 종목 → 매크로 10개. 확실·|값|≥0.10·가설 부호 일치
    co = [e for e in o.edges("sensitive_to") if e["src_type"] == "COMPANY"]
    assert len(co) == 10 and all(e["market_adjusted"] and abs(e["weight"]) >= 0.10 for e in co)
    assert all(e["weight_ci95"][0] > 0 or e["weight_ci95"][1] < 0 for e in co)
    assert all(e["sign_check"] == "match" for e in co)
    assert all(e["weight_q_value_hypothesis"] < 0.05 for e in co)  # 가설 엣지끼리 BH 보정 (수경 #56 제안)
    assert sum(e["weight_q_value_all"] < 0.05 for e in co) == 4  # 99종목 전체 보정은 참고값 (대한항공·한국전력)
    ctx = o.company_context("005930")
    assert [e["dst"] for e in ctx["company_sensitivities"]["monthly"]] == ["DRAM_EXPORT_PRICE"]
    assert ctx["company_sensitivities"]["daily"] == []
    assert all(e["src_type"] == "SECTOR" for f in ("daily", "monthly") for e in ctx["sector_sensitivities"][f])
    assert o.company_context("278470")["company_sensitivities"] == {"daily": [], "monthly": []}  # 가설과 반대라 제외


def test_company_sensitivity_chip_text_is_not_causal():
    # 수경 #64 리뷰: 월별은 "주가가 다음 달 지표 변화를 먼저 반영"하는 관계라 원인처럼 쓰지 않는다
    co = {(e["src"], e["dst"]): e for e in o.edges("sensitive_to") if e["src_type"] == "COMPANY"}
    dram = co[("005930", "DRAM_EXPORT_PRICE")]["chip_text"]
    assert "경향" in dram and "다음 달" in dram and "같은 방향" in dram
    assert "약한 경향" in co[("003490", "KTB_3Y_KR")]["chip_text"]
    assert all(not e["hypothesis_preregistered"] and e["hypothesis_fixed_on"] == "2026-11-23" for e in co.values())
    assert all(e["rationale"].endswith("수 있음") for e in co.values())



# ── v0.10: 종목 → 매크로 엣지를 #67 표 스냅샷 CSV에서 읽고 ADR 0011 기준으로 판정 ──
sys.path.insert(0, str(SEED / "scripts"))
from co_hypotheses import CO_HYPOTHESES, co_failed_criteria, co_status  # noqa: E402


def test_company_edges_read_from_inputs_snapshot():
    import csv
    meta = o.load()["meta"]
    rows = list(csv.DictReader((SEED / "sensitivity_inputs_2026-11-23.csv").open(encoding="utf-8")))
    assert {(r["group_id"], r["factor"]) for r in rows} == {(h[0], h[1]) for h in CO_HYPOTHESES}
    company = [e for e in o.load()["edges"]["sensitive_to"] if e["src_type"] == "COMPANY"]
    assert len(company) == len(CO_HYPOTHESES) and meta["version"] == "seed-v0.13"
    by = {(r["group_id"], r["factor"]): r for r in rows}
    for e in company:
        r = by[(e["src"], e["dst"])]
        assert e["method"] == r["method"] and "ontology_sensitivity_inputs" in e["source"]
        assert e["weight"] == round(float(r["adjusted"]), 3) and e["weight_q_value_all"] == float(r["q_value"])
        assert e["status"] == "active" and e["weight_q_value_hypothesis"] < 0.05  # 11/23 값은 10개 모두 통과


@pytest.mark.parametrize("row,sign,q,failed", [
    ({"adjusted": "-0.15", "ci_low": "-0.2", "ci_high": "-0.1"}, "-", 0.01, []),
    ({"adjusted": "-0.15", "ci_low": "-0.3", "ci_high": "0.01"}, "-", 0.01, ["ci_includes_zero"]),
    ({"adjusted": "-0.08", "ci_low": "-0.12", "ci_high": "-0.04"}, "-", 0.01, ["below_min_size"]),
    ({"adjusted": "0.15", "ci_low": "0.1", "ci_high": "0.2"}, "-", 0.01, ["sign_mismatch"]),
    ({"adjusted": "-0.15", "ci_low": "-0.2", "ci_high": "-0.1"}, "-", 0.05, ["q_not_significant"]),
])
def test_exposure_criteria(row, sign, q, failed):
    assert co_failed_criteria(row, sign, q) == failed


# ── ISSUE 근거 후보 (사람이 고르기 전 단계) ──
def test_issue_candidates_search_top_exposed_tickers_and_dedupe():
    from issue_evidence_candidates import candidates, to_markdown
    seed = {"nodes": {"issues": [{"issue_id": "ISS_A", "name": "이슈", "notes": "메모"}]},
            "edges": {"exposed_to": [{"dst": "ISS_A", "src": t, "exposure": x}
                                     for t, x in [("000001", .3), ("000002", .9), ("000003", .6), ("000004", .6)]]}}
    calls = []

    def search(query, ticker, top_k, as_of, doc_type):
        calls.append((query, ticker, top_k, doc_type))
        if doc_type != "news":
            return []
        return [{"chunk_id": "c-same", "content": "본문 " * 200, "title": "t"}, {"chunk_id": f"c-{ticker}"}]
    found = candidates(seed, search, 2, None)
    assert [c[1] for c in calls] == ["000002", "000002", "000004", "000004", "000003", "000003"]  # 노출도 높은 3종목
    assert [c[3] for c in calls[:2]] == ["news", "report"]  # 뉴스·리포트 따로
    assert calls[0][0] == "이슈" and calls[0][2] == 2  # 메모 전체는 붙이지 않음
    assert [r["chunk_id"] for r in found["ISS_A"]] == ["c-same", "c-000002", "c-000004", "c-000003"]
    md = to_markdown(seed, found)
    assert "- [ ] `c-same` 000002" in md and len(md.split("> ")[1].splitlines()[0]) <= 220


def test_issue_evidence_csv_has_header_only_until_reviewed():
    lines = (SEED / "issue_evidence.csv").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "issue_id,chunk_id,ticker,published_at,decided_by,decided_on"
    linked = {i["issue_id"] for i in o.load()["nodes"]["issues"] if i["evidence_chunk_ids"]}
    assert len(linked) == len({l.split(",")[0] for l in lines[1:]})

@pytest.mark.parametrize("now,prev,status", [
    ([], [], "active"), ([], ["below_min_size"], "active"),
    (["below_min_size"], [], "needs_review"), (["below_min_size"], ["no_input"], "rejected"),
])
def test_two_consecutive_failures_reject(now, prev, status):
    assert co_status(now, prev) == status


def test_issue_evidence_verify_reports_missing_and_date_mismatch():
    from issue_evidence_candidates import verify
    rows = [{"chunk_id": "a", "published_at": "2026-11-01"}, {"chunk_id": "b", "published_at": "2026-11-02"},
            {"chunk_id": "c", "published_at": "2026-11-03"}]

    def db(ids):
        return {"chunks": [{"chunk_id": "a", "published_at": "2026-11-01T09:00:00+09:00"},
                           {"chunk_id": "b", "published_at": "2026-11-05"}], "missing": ["c"]}
    assert verify(rows, db) == ["c: DB에 없음", "b: published_at 2026-11-02 ≠ DB 2026-11-05"]


def test_competitor_candidates_rules():
    # #142: 같은 업종(KIND 또는 WICS 중분류)에서 제품 유사도가 높거나 종목별 상위만 후보. 판정 칸은 비워 둔다
    from datetime import date

    from competitor_candidates import (DECISION_COLUMNS, candidate_rows, co_mentions, name_pattern,
                                       overlap_terms)

    companies = [
        {"ticker": "000001", "name": "가전자", "sector_l2": "반도체", "kind_industry": "반도체 제조업",
         "main_products": "메모리반도체, 낸드", "market_cap": 100},
        {"ticker": "000002", "name": "나하이닉스", "sector_l2": "반도체", "kind_industry": "반도체 제조업",
         "main_products": "D램, 반도체", "market_cap": 50},
        {"ticker": "000003", "name": "다은행", "sector_l2": "은행", "kind_industry": "은행",
         "main_products": "예금", "market_cap": 10},
    ]
    similarity = [[1, 0.7, 0.9], [0.7, 1, 0.1], [0.9, 0.1, 1]]   # 다은행은 업종이 달라 유사도가 높아도 후보가 아님
    chunks = [{"chunk_id": "c1", "ticker": "000001", "document_type": "news", "published_at": date(2026, 11, 1),
               "body": "나하이닉스와 점유율 경쟁"},
              {"chunk_id": "c2", "ticker": "000002", "document_type": "report", "published_at": date(2026, 10, 1),
               "body": "가전자는 고객사"}]
    patterns = {c["ticker"]: name_pattern([c["name"]]) for c in companies}
    rows = candidate_rows(companies, similarity, co_mentions(chunks, patterns))
    assert [(r["ticker_a"], r["ticker_b"]) for r in rows] == [("000001", "000002")]
    row = rows[0]
    assert row["co_mention_chunks"] == 2 and row["compete_word_chunks"] == 1
    assert row["chunk_id_candidates"] == "c1; c2"   # 경쟁 단어가 있는 조각이 먼저
    assert all(row[c] == "" for c in DECISION_COLUMNS)
    assert overlap_terms("메모리반도체, 낸드", "D램, 반도체") == ["반도체"]   # 짧은 쪽 낱말을 겹치는 제품으로


def test_competitor_name_pattern_and_groups():
    from competitor_candidates import business_group, name_pattern

    kt = name_pattern(["KT"])
    assert kt.search("KT는 통신") and kt.search("KT, LG유플러스") and not kt.search("KT&G 담배")
    sk = name_pattern(["SK"])
    assert not sk.search("SK하이닉스가") and sk.search("SK가 지분")
    assert business_group("현대차") == business_group("기아") == "현대차"
    assert business_group("KT") != business_group("KT&G") and business_group("NAVER") is None


def test_competitor_holding_pairs_only_between_financial_holdings():
    from competitor_candidates import candidate_rows

    base = {"sector_l2": "지주", "kind_industry": "기타 금융업", "main_products": "", "market_cap": 1}
    companies = [{**base, "ticker": "000001", "name": "가금융", "holding_type": "financial"},
                 {**base, "ticker": "000002", "name": "나금융", "holding_type": "financial"},
                 {**base, "ticker": "000003", "name": "다지주", "holding_type": "legal"}]
    rows = candidate_rows(companies, [[1, 0.9, 0.9], [0.9, 1, 0.9], [0.9, 0.9, 1]], {})
    assert [(r["ticker_a"], r["ticker_b"]) for r in rows] == [("000001", "000002")]


def test_competes_with_follows_review_and_exposure_rule():
    """v0.13: competitor_review.csv 판정 223쌍. accept만 노출, reject는 사유와 함께 남고 보이지 않는다."""
    allw = o.load()["edges"]["competes_with"]
    assert len(allw) == 223 and sum(e["status"] == "active" for e in allw) == 65
    shown = o.edges("competes_with")
    assert len(shown) == 65 and all(e["status"] == "active" and e["reviewed"] for e in shown)
    assert all(e["status"] != "rejected" for e in o.edges("competes_with", include_draft=True))
    for e in allw:
        assert e["src"] < e["dst"] and e["src_type"] == e["dst_type"] == "COMPANY"  # 작은 코드 → 큰 코드 한 방향
        known = [p for p in (e["src_share_pct"], e["dst_share_pct"]) if p is not None]
        if e["status"] == "active":
            assert e["reason_code"] in ("E1", "E2") and e["overlap"] in ("높음", "중간") and e["evidence_ids"]
            if len(known) == 2:  # 겹침 = 작은 쪽 비중: 50% 이상 높음, 10–50% 중간
                assert e["overlap"] == ("높음" if min(known) >= 50 else "중간") and min(known) >= 10
        else:
            assert e["status"] == "rejected" and e["reason_code"] in ("R1", "R2", "R3", "R4", "R5") and e["overlap"] is None
    pair = {(e["src"], e["dst"]): e for e in allw}
    assert [e["overlap"] for e in allw if e["status"] == "active"].count("높음") == 48
    assert pair[("000660", "005930")]["overlap"] == "중간"          # SK하이닉스·삼성전자: 삼성전자 DS 39%
    assert pair[("000660", "005930")]["dst_share_pct"] == 39.0      # 비중은 src·dst 방향으로 저장
    assert pair[("028050", "047040")]["overlap"] == "중간"          # 대우건설 플랜트 10.4%: 낮음 등급은 없앰
    assert pair[("011070", "353200")]["reason_code"] == "R4"        # LG이노텍 패키지 7.9%
    assert pair[("047810", "272210")]["reason_code"] == "R2"        # 한화시스템 → KAI 장비 공급


def test_calibrate_overlap_finds_single_break():
    """겹침 경계 보정: 경계 위에서만 상관이 오르는 자료면 그 경계를 찾고, 잔차는 시장 효과를 뺀다."""
    import numpy as np
    from calibrate_overlap import best_break, residuals
    overlap = np.arange(11, 100, 2, dtype=float)  # 49 다음이 51이라 경계 50이 처음 나뉘는 값
    corr = np.where(overlap >= 50, 0.55, 0.35) + np.linspace(-0.01, 0.01, len(overlap))
    t, r2, effect = best_break(overlap, corr, np.zeros(len(overlap)))
    assert t == 50 and r2 > 0.9 and abs(effect - 0.2) < 0.02
    market = np.sin(np.arange(100.0))
    assert np.allclose(residuals(2 * market + 0.1, market), 0, atol=1e-9)
