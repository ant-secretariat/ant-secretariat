from unittest.mock import patch

from processing.company_lookup import build_index
from processing.functions.get_company_aliases import company_aliases, get_company_aliases
from processing.tests.test_company_lookup import ROWS, TERMS

INDEX = build_index(ROWS, {**TERMS, "aliases": {**TERMS["aliases"], "에스케이하이닉스": "000660", "_설명": "000660"}})


def test_name_aliases_and_ticker_longest_first():
    result = company_aliases(INDEX, "000660")
    assert result["company"] == "SK하이닉스"
    assert result["aliases"] == ["에스케이하이닉스", "000660", "SK하이닉스", "하이닉스"]
    assert result["reason"] is None and result["error"] is None


def test_group_alias_is_not_included():
    # '삼성'은 삼성전자·삼성바이오로직스·삼성SDI를 함께 가리켜, 지우면 자기 종목 이름까지 지울 수 있다
    assert "삼성" not in company_aliases(INDEX, "005930")["aliases"]
    assert company_aliases(INDEX, "005930")["aliases"] == ["005930", "삼성전자", "삼전"]


def test_common_word_name_is_excluded_like_mentions():
    assert company_aliases(INDEX, "001680")["aliases"] == ["001680"]   # '대상'은 문장에서 종목으로 보지 않음


def test_unknown_ticker_is_reason_not_error():
    result = company_aliases(INDEX, "999999")
    assert result["aliases"] == [] and result["reason"] == "unknown_ticker" and result["error"] is None


def test_lookup_failure_is_error_and_hides_message():
    with patch("processing.company_lookup.get_index", side_effect=RuntimeError("postgresql://secret@host")):
        result = get_company_aliases(" 000660 ")
    assert result == {"ticker": "000660", "company": None, "aliases": [], "reason": None,
                      "error": "company_lookup_unavailable"}
