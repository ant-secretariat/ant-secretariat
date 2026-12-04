"""시뮬레이션 결과 모양(계약 RunSimulationOutput)과 문구 검사 (시뮬레이션 기획서 3-3·4절)."""
import asyncio
from pathlib import Path

import numpy as np
import pytest
import yaml

from agents.simulation import monte_carlo as mc
from agents.simulation import service
from agents.simulation.result_packager import failure, package_result
from verification.text_rules import find_forbidden

PARAMS = {"omega": 0.05, "alpha": 0.05, "gamma": 0.08, "beta": 0.85, "next_variance": 4.0, "persistence": 0.94,
          "std_resid": list(np.random.default_rng(0).standard_normal(500).round(4))}
SENS = {
    ("USD_KRW", "multi"): {"beta": 2.0, "ci_low": 0.5, "ci_high": 3.5, "direction_uncertain": False, "factor_sigma": 3.1},
    ("KTB_3Y_KR", "multi"): {"beta": -1.0, "ci_low": -2.5, "ci_high": 0.5, "direction_uncertain": True, "factor_sigma": 0.2},
}
FACTORS = [{"variable": "USD_KRW", "direction": "up"}, {"variable": "KTB_3Y_KR", "direction": "up"},
           {"variable": "BASE_RATE_KR", "direction": "up"}]
SCHEMAS = yaml.safe_load((Path(__file__).resolve().parents[2] / "docs/api/openapi.yaml").read_text(encoding="utf-8")
                         )["components"]["schemas"]


def _inputs(**overrides):
    return {"params": PARAMS, "params_as_of": "2026-11-23", "returns_since_fit": np.array([0.5, -1.0]),
            "current_price": 100000.0, "price_as_of": "2026-11-25", "sensitivities": SENS,
            "sensitivities_as_of": "2026-11-23", **overrides}


def _result(**overrides):
    mc_result = mc.run_monte_carlo("005930", "2026-11-25", risk_factors=FACTORS, inputs=_inputs(**overrides),
                                   n_paths=2000)
    return package_result("005930", mc_result, "2026-11-25")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def test_result_has_every_contract_key():
    result = _result()
    schema = SCHEMAS["SimulationResult"]
    assert set(schema["required"]) <= set(result)
    for key in ("summary", "quantiles"):
        assert set(schema["properties"][key]["required"]) <= set(result[key])
    for item in result["what_if"]:
        assert set(SCHEMAS["SimulationWhatIf"]["required"]) <= set(item)
    # 지운 예전 키는 없다(정성 리스크 Q6, 성향별 문장)
    assert not {"interpretation", "risk_card", "qualitative_risks", "user_profile", "scenarios"} & set(result)


def test_result_values_and_units():
    result = _result()
    q = result["quantiles"]
    assert q["p5"] < q["p25"] < q["p50"] < q["p75"] < q["p95"]
    assert result["summary"]["median_return_pct"] == q["p50"]
    assert 0 < result["summary"]["expected_volatility_annualized"] < 5        # 소수(0.35 = 35%)
    assert 0 <= result["summary"]["prob_loss_10pct"] <= 1
    fan = result["fan_chart"]
    assert set(fan) == {"p5", "p25", "p50", "p75", "p95"} and len(fan["p50"]) == mc.HORIZON + 1
    assert fan["p5"][0] == fan["p95"][0] == 100000.0                          # 0일은 현재가
    assert (result["seed"], result["model_id"], result["data_as_of"]) == (mc.SEED, "gjr_garch_fhs_v1", "2026-11-25")
    assert result["model_detail"]["params_as_of"] == "2026-11-23"


def test_what_if_follows_contract_and_flags_uncertain_direction():
    by_var = {w["variable"]: w for w in _result()["what_if"]}
    assert set(by_var) == {"usd_krw", "ktb_3y_kr"}                            # 계약 예시처럼 소문자
    usd, ktb = by_var["usd_krw"], by_var["ktb_3y_kr"]
    assert usd["shock_sigma"] == 1 and usd["ci_low"] < usd["impact_pct"] < usd["ci_high"]
    assert usd["significant"] is True and ktb["significant"] is False        # 구간이 0을 포함하면 false
    assert ktb["ci_low"] < 0 < ktb["ci_high"]


def test_scenario_without_beta_is_listed_apart_not_as_zero():
    result = _result()
    assert [w["variable"] for w in result["what_if_unavailable"]] == ["base_rate_kr"]
    assert result["what_if_unavailable"][0]["note"]


def test_baseline_fallback_is_marked():
    result = _result(mode="baseline", fallback_reason="nonstationary", params=None,
                     baseline_returns=np.random.default_rng(1).normal(0, 2, 63))
    assert result["model_id"] == "baseline_vol63"
    assert result["model_detail"]["fallback_reason"] == "nonstationary" and result["model_detail"]["method_note"]


def test_no_advice_wording_anywhere_in_result():
    # 투자 권유로 읽히는 문구 금지(계약 SimulationResult 설명, 기획서 4절). 결과에 나가는 모든 문자열을 검사한다
    texts = list(_strings(_result())) + list(_strings(_result(mode="baseline", fallback_reason="no_params", params=None,
                                                              baseline_returns=np.random.default_rng(2).normal(0, 2, 63))))
    texts += list(mc.NO_BETA.values()) + [service.INTERNAL_ERROR_MESSAGE]
    assert all(find_forbidden(t) is None for t in texts)
    assert not any("매수" in t or "매도" in t for t in texts)


def test_failure_follows_contract():
    assert set(SCHEMAS["SimulationFailure"]["required"]) <= set(failure("005930", "insufficient_history", "x"))
    assert failure("005930", "upstream_unavailable", "x")["error_code"] == "upstream_unavailable"
    assert failure("005930", "no_such_code", "x")["error_code"] == "internal_error"   # 계약 enum 밖은 internal_error


def _no_debate(debate_job_id):
    return {"agendas": []}


class _Result:
    def __init__(self, data, error=None):
        self.data, self.error = data, error


def _service_env(monkeypatch, snapshot=_Result({"price_trend": {"volatility_1m": 0.42}})):
    """분류기·엔진 입력은 가짜로, 엔진 계산은 진짜로. invoke는 실현 변동성 조회만 받는다."""
    calls = []

    async def fake_fetch(ticker, as_of, invoke):
        return _inputs()

    async def fake_invoke(name, args, *, caller):
        calls.append((name, args, caller))
        return snapshot

    monkeypatch.setattr(service, "classify_risk_factors", lambda **kw: [])
    monkeypatch.setattr(service, "fetch_engine_inputs", fake_fetch)
    monkeypatch.setattr(service, "run_monte_carlo", lambda **kw: mc.run_monte_carlo(n_paths=500, **kw))
    return fake_invoke, calls


@pytest.mark.parametrize("error, code", [(mc.InsufficientHistoryError("수익률 10개"), "insufficient_history"),
                                         (RuntimeError("postgresql://secret@host"), "internal_error"),
                                         (mc.UpstreamUnavailableError("get_price_data: price_unavailable"),
                                          "upstream_unavailable")])
def test_service_returns_failure_without_leaking_exception(monkeypatch, error, code):
    invoke, _ = _service_env(monkeypatch)

    async def boom(ticker, as_of, invoke):
        raise error

    monkeypatch.setattr(service, "fetch_engine_inputs", boom)
    result = asyncio.run(service.run_simulation("005930", "u1", "debate_1", as_of="2026-11-25", invoke=invoke, load_debate_result=_no_debate))
    assert result["error_code"] == code
    assert "secret" not in result["message"] and "price_unavailable" not in result["message"]


def test_upstream_failure_is_upstream_unavailable(monkeypatch):
    invoke, _ = _service_env(monkeypatch)

    async def boom(ticker, as_of, invoke):
        raise mc.UpstreamUnavailableError("get_simulation_params: x")

    monkeypatch.setattr(service, "fetch_engine_inputs", boom)
    result = asyncio.run(service.run_simulation("005930", "u1", "debate_1", as_of="2026-11-25", invoke=invoke, load_debate_result=_no_debate))
    assert result["error_code"] == "upstream_unavailable"
    assert result["message"] == service.INTERNAL_ERROR_MESSAGE


def test_service_does_not_need_user_profile(monkeypatch):
    # 온보딩 전 사용자도 돈다: 성향을 읽지 않는다
    invoke, _ = _service_env(monkeypatch)
    result = asyncio.run(service.run_simulation("005930", "not_onboarded", "debate_1", as_of="2026-11-25", invoke=invoke,
                                               load_debate_result=_no_debate))
    assert "error_code" not in result and result["ticker"] == "005930"


def test_historical_volatility_from_derived_snapshot(monkeypatch):
    invoke, calls = _service_env(monkeypatch)
    result = asyncio.run(service.run_simulation("005930", "u1", "debate_1", as_of="2026-11-25", invoke=invoke, load_debate_result=_no_debate))
    assert result["historical_volatility_1m"] == 0.42
    assert calls == [("get_derived_snapshot", {"ticker": "005930", "as_of": "2026-11-25"}, "simulation")]


def test_historical_volatility_failure_is_null_not_failure(monkeypatch):
    # 비교용 값이라 조회에 실패해도 시뮬레이션은 끝낸다
    invoke, _ = _service_env(monkeypatch, snapshot=_Result(None, "get_derived_snapshot_failed"))
    result = asyncio.run(service.run_simulation("005930", "u1", "debate_1", as_of="2026-11-25", invoke=invoke, load_debate_result=_no_debate))
    assert "error_code" not in result and result["historical_volatility_1m"] is None


@pytest.mark.parametrize("stored, sent", [("upstream_unavailable", "upstream_unavailable"),
                                          ("insufficient_history", "insufficient_history"),
                                          ("something_else", "internal_error")])
def test_simulation_route_keeps_contract_error_codes(monkeypatch, stored, sent):
    # GET /debate/jobs/{id}/simulation은 계약 enum 안의 코드는 그대로, 밖은 internal_error로 내보낸다
    from fastapi.testclient import TestClient

    from api import debate_jobs
    from main import app

    monkeypatch.setattr(debate_jobs.job_store, "get_job", lambda job_id: {"job_id": job_id})
    monkeypatch.setattr(debate_jobs.job_store, "latest_simulation_of", lambda job_id: {
        "job_id": "simulation_1", "status": "failed", "error_code": stored, "result": None,
        "companies": [{"ticker": "005930", "company": "삼성전자", "sector": "반도체"}]})
    body = TestClient(app).get("/debate/jobs/debate_1/simulation").json()
    assert body["simulation_result"]["error_code"] == sent
