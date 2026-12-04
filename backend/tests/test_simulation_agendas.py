"""시뮬레이션이 토론 결과에서 매크로·리스크 아젠다를 꺼내는 방식과 분류기 토큰 기록 (시뮬레이션 기획서 3-2절)."""
import asyncio
from types import SimpleNamespace

from agents.simulation import risk_classifier, service


def _agenda(id_, bull=(), bear=()):
    return {"id": id_, "title": id_, "verdict": {"winner": "neutral", "reason": "r", "score": {"bull": 1, "bear": 1}},
            "bull": {"claims": [{"claim_id": f"b{i}", "text": t} for i, t in enumerate(bull)], "confidence": "mid"},
            "bear": {"claims": [{"claim_id": f"r{i}", "text": t} for i, t in enumerate(bear)], "confidence": "mid"}}


def test_agendas_are_found_by_id_not_order():
    result = {"agendas": [_agenda("risk", ["규제 리스크"], ["금리 인상 부담"]), _agenda("valuation", ["싸다"]),
                          _agenda("macro", ["환율 상승 수혜"], ["수요 둔화"])]}
    macro, risk = service.debate_agendas(result)
    assert macro == {"bull_arguments": "환율 상승 수혜", "bear_arguments": "수요 둔화"}
    assert risk == {"bull_arguments": "규제 리스크", "bear_arguments": "금리 인상 부담"}


def test_agenda_without_claims_counts_as_missing():
    # 근거 부족 루프(#78)로 주장이 모두 빠진 아젠다는 없는 것과 같다
    macro, risk = service.debate_agendas({"agendas": [_agenda("macro"), _agenda("risk", bear=["유상증자"])]})
    assert macro is None and risk == {"bull_arguments": "", "bear_arguments": "유상증자"}
    assert service.debate_agendas({"agendas": [_agenda("valuation", ["x"])]}) == (None, None)
    assert service.debate_agendas(None) == (None, None)


def test_service_reads_debate_and_passes_both_agendas(monkeypatch):
    seen = {}

    def classify(**kw):
        seen.update(kw)
        raise RuntimeError("멈춤")   # 분류기 입력만 확인한다

    monkeypatch.setattr(service, "classify_risk_factors", classify)
    result = {"agendas": [_agenda("macro", ["환율"]), _agenda("risk", bear=["금리"])]}
    out = asyncio.run(service.run_simulation("005930", "u1", "debate_1", as_of="2026-12-01", invoke=object(),
                                             load_debate_result=lambda job_id: result if job_id == "debate_1" else None))
    assert seen["macro_agenda"]["bull_arguments"] == "환율" and seen["risk_agenda"]["bear_arguments"] == "금리"
    assert out["error_code"] == "internal_error"


def test_classifier_records_model_and_tokens_only(monkeypatch):
    recorded = []
    monkeypatch.setattr(risk_classifier, "record_generation", lambda name, **kw: recorded.append((name, kw)))
    response = SimpleNamespace(
        model="solar-mini-250422",
        usage=SimpleNamespace(prompt_tokens=321, completion_tokens=12),
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"risk_factors": [{"variable": "USD_KRW", "direction": "up"}]}'))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: response)))

    factors = risk_classifier.classify_risk_factors(macro_agenda={"bull_arguments": "환율 상승"}, client=client)

    assert factors == [{"variable": "USD_KRW", "direction": "up"}]
    assert recorded == [("llm:simulation_risk_classifier",
                         {"model": "solar-mini-250422", "input_tokens": 321, "output_tokens": 12})]


def test_no_agendas_skips_llm_and_records_nothing(monkeypatch):
    recorded = []
    monkeypatch.setattr(risk_classifier, "record_generation", lambda name, **kw: recorded.append(name))
    assert risk_classifier.classify_risk_factors(macro_agenda=None, risk_agenda=None) == []
    assert recorded == []


def _run_with_get_job(monkeypatch, get_job):
    from functions import job_store

    async def no_invoke(name, args, *, caller):
        raise AssertionError("토론 결과를 못 읽으면 데이터 조회까지 가지 않는다")

    monkeypatch.setattr(job_store, "get_job", get_job)
    return asyncio.run(service.run_simulation("005930", "u1", "debate_1", as_of="2026-11-25", invoke=no_invoke))


def test_debate_result_db_error_is_upstream_unavailable(monkeypatch):
    def broken(job_id):
        raise ConnectionError("postgresql://secret@host")

    result = _run_with_get_job(monkeypatch, broken)
    assert result["error_code"] == "upstream_unavailable"
    assert "secret" not in result["message"]


def test_missing_debate_job_stays_internal_error(monkeypatch):
    from core.errors import NotFoundError

    def missing(job_id):
        raise NotFoundError("분석 내역을 찾을 수 없어요.")

    assert _run_with_get_job(monkeypatch, missing)["error_code"] == "internal_error"
