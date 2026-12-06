"""비교 모드 보조 규칙 (#127 5–8번)."""
from agents.debate_renewal.comparison import (
    AS_OF_GAP_DAYS, as_of_gap_warning, evidence_as_of, financial_basis, financial_basis_differs, query_for,
)


def _doc(date):
    return {"chunk_id": f"NEWS_x:{date}", "document_type": "news", "date": date}


def _structured(chunk_id):
    return {"chunk_id": chunk_id, "document_type": "structured", "date": chunk_id.rsplit(":", 1)[1]}


def test_evidence_as_of_counts_documents_financials_and_report_blocks_only():
    # 문서·재무 지표(공시 접수일)·재무/목표가/공시 블록만 센다. 매일 갱신 지표·공통 블록·계산 근거 블록은 뺀다(#127 5번)
    rows = [
        _doc("2026-10-20"),
        _structured("metric:005930:roe_ttm:2026-11-14"),        # 재무 지표 → 셈
        _structured("metric:005930:per:2026-11-20"),            # 매일 갱신 → 뺌
        _structured("metric:005930:foreign_net_buy_20d:2026-11-20"),
        _structured("block:005930:macro:2026-11-25"),           # 두 종목 공통 → 뺌
        _structured("block:005930:price_trend:2026-11-20"),     # 매일 갱신 계산 근거 → 뺌
        _structured("block:005930:target_price:2026-11-10"),
    ]
    assert evidence_as_of(rows) == "2026-11-14"


def test_evidence_as_of_is_none_without_countable_evidence():
    rows = [_structured("metric:005930:close:2026-11-20"), _structured("block:005930:index:2026-11-20"),
            {"chunk_id": "NEWS_y", "document_type": "news", "date": ""}]
    assert evidence_as_of(rows) is None


def test_gap_warning_uses_threshold_and_skips_unknown():
    assert AS_OF_GAP_DAYS == 30
    assert as_of_gap_warning({"005930": "2026-11-14", "000660": "2026-10-14"}) is True    # 31일
    assert as_of_gap_warning({"005930": "2026-11-14", "000660": "2026-10-15"}) is False   # 30일은 경고 아님
    assert as_of_gap_warning({"005930": "2026-11-14", "000660": None}) is False           # 한쪽 모르면 계산 안 함


def test_query_for_removes_every_other_company_mention_and_keeps_own():
    mentions = [{"mention": "삼전", "ticker": "005930", "status": "exact"},
                {"mention": "하이닉스", "ticker": "000660", "status": "exact"},
                {"mention": "SK", "ticker": None, "status": "ambiguous"}]   # 종목을 못 정한 표기는 남김
    q = "삼전이랑 하이닉스 비교해줘. 하이닉스 HBM은? SK 쪽은"
    assert query_for(q, "005930", mentions) == "삼전이랑 비교해줘. HBM은? SK 쪽은"
    assert query_for(q, "000660", mentions) == "이랑 하이닉스 비교해줘. 하이닉스 HBM은? SK 쪽은"
    assert query_for(q, "005930", {"mentions": mentions}) == "삼전이랑 비교해줘. HBM은? SK 쪽은"  # 함수 결과 그대로


def test_query_for_removes_longer_mention_first():
    mentions = [{"mention": "카카오뱅크", "ticker": "323410"}, {"mention": "카카오", "ticker": "035720"}]
    assert query_for("카카오뱅크랑 카카오 비교", "035720", mentions) == "랑 카카오 비교"
    assert query_for("카카오뱅크랑 카카오 비교", "323410", mentions) == "카카오뱅크랑 비교"  # 자기 표기는 지키기


def test_query_for_uses_alias_list_for_other_spellings():
    mentions = [{"mention": "하이닉스", "ticker": "000660"}]   # 같은 종목은 처음 표기만 온다
    aliases = {"005930": ["005930", "삼성전자", "삼전"], "000660": ["SKhynix", "SK하이닉스", "Hynix", "하이닉스"]}
    q = "하이닉스랑 삼성전자 비교. SK하이닉스 HBM은?"
    assert query_for(q, "005930", mentions, aliases) == "랑 삼성전자 비교. HBM은?"
    assert query_for(q, "000660", mentions, aliases) == "하이닉스랑 비교. SK하이닉스 HBM은?"


def test_query_for_ignores_case_and_spaces():
    aliases = {"005930": ["삼성전자"], "000660": ["SK하이닉스", "Hynix"]}
    assert query_for("SK 하이닉스랑 삼성 전자, hynix 실적", "005930", [], aliases) == "랑 삼성 전자, 실적"


def test_query_for_own_longer_name_wins_with_aliases():
    aliases = {"323410": ["카카오뱅크"], "035720": ["카카오"]}
    assert query_for("카카오뱅크랑 카카오 비교", "323410", [], aliases) == "카카오뱅크랑 비교"


def _fin_block(fs_div, period):
    return {"financials": {"records": [{"period": period, "fs_div": fs_div}]}}


def test_financial_basis_prefers_block_then_financial_metric():
    assert financial_basis(_fin_block("연결", "2026Q3")) == ("연결", "2026Q3")
    assert financial_basis(_fin_block("CFS", "2026Q3")) == ("연결", "2026Q3")
    metrics = {"metrics": [{"metric_id": "per", "period": None, "basis": "종가 ÷ EPS"},
                           {"metric_id": "roe_ttm", "period": "2026Q2", "basis": "2026Q2 별도, 지배주주 기준: …"}]}
    assert financial_basis(metrics) == ("별도", "2026Q2")
    assert financial_basis({}) == (None, None)


def test_financial_basis_differs_on_fs_div_or_period():
    a = _fin_block("연결", "2026Q3")
    assert financial_basis_differs(a, _fin_block("연결", "2026Q3")) is False
    assert financial_basis_differs(a, _fin_block("별도", "2026Q3")) is True    # 연결·별도
    assert financial_basis_differs(a, _fin_block("연결", "2026Q2")) is True    # 기준 분기
    assert financial_basis_differs(a, {}) is False                            # 한쪽을 모르면 비교 안 함
