"""공통 봉투와 사유 정책표 (contracts/envelope.py, 오케스트레이터 기획서 4장)."""
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from contracts.envelope import REASON_POLICY, job_started, make_reason, partial, rejected, response_meta
from core.errors import RateLimitedError, register_exception_handlers

OPENAPI = Path(__file__).resolve().parents[2] / "docs" / "api" / "openapi.yaml"


def _contract_block(start: str, end: str) -> str:
    text = OPENAPI.read_text(encoding="utf-8")
    return text[text.index(f"\n    {start}:\n"):text.index(f"\n    {end}:\n")]


def test_policy_covers_contract_codes_and_actions():
    codes = set(re.findall(r"\n      - (\w+)", _contract_block("ReasonCode", "NextAction")))
    actions = set(re.findall(r"const: ([a-z_]+)", _contract_block("NextAction", "Reason")))
    assert set(REASON_POLICY) == codes
    assert {p.next_action for p in REASON_POLICY.values()} == actions


def test_make_reason_requires_payload():
    with pytest.raises(ValueError):
        make_reason("no_data", "다른 종목을 골라 주세요.", alternatives=[])
    alt = [{"ticker": "000660", "company": "SK하이닉스"}]
    assert make_reason("no_data", "다른 종목을 골라 주세요.", alternatives=alt)["next_action"] == {
        "type": "choose_alternative_company", "payload": {"alternatives": alt}}
    assert make_reason("company_not_found", "회사 이름을 확인해 주세요.")["next_action"] == {"type": "rephrase_company"}


def test_envelopes():
    meta = response_meta(None)
    assert set(meta) == {"trace_id", "data_as_of", "generated_at"} and meta["data_as_of"] is None
    assert rejected(make_reason("company_not_found", "x"), meta)["status"] == "rejected"
    with pytest.raises(ValueError):
        rejected(make_reason("upstream_unavailable", "x"), meta)  # Problem 사유는 봉투로 보내지 않음
    assert partial({}, ["price"], "일부를 불러오지 못했어요.", meta)["reason"]["next_action"] == {
        "type": "retry_failed_parts", "payload": {"failed_parts": ["price"]}}
    assert job_started("debate_1", True, meta)["job"] == {"job_id": "debate_1", "reused": True}


def test_problem_reads_policy_and_sets_retry_after():
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/limited")
    def limited():
        raise RateLimitedError("오늘 토론 횟수를 다 썼어요.", retry_after_seconds=3600)

    response = TestClient(app).get("/limited")
    assert response.status_code == 429 and response.headers["retry-after"] == "3600"
    assert response.json()["reason"]["next_action"] == {"type": "retry_later", "payload": {"retry_after_seconds": 3600}}
