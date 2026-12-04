"""시뮬레이션 엔진(GJR-GARCH + FHS, LSTM 대체) 자동 테스트 (시뮬레이션 기획서 6절 '시나리오'·'데이터·재현성')."""
import numpy as np
import pytest

from agents.simulation import monte_carlo as mc

PARAMS = {"omega": 0.05, "alpha": 0.05, "gamma": 0.08, "beta": 0.85, "next_variance": 4.0, "persistence": 0.94,
          "std_resid": list(np.random.default_rng(0).standard_normal(500).round(4))}
SENS = {
    ("USD_KRW", "multi"): {"beta": 2.0, "ci_low": 0.5, "ci_high": 3.5, "direction_uncertain": False, "factor_sigma": 3.1},
    ("KTB_3Y_KR", "multi"): {"beta": -1.0, "ci_low": -2.5, "ci_high": 0.5, "direction_uncertain": True, "factor_sigma": 0.2},
}


def _inputs(**overrides):
    return {"params": PARAMS, "params_as_of": "2026-11-23", "returns_since_fit": np.array([0.5, -1.0]),
            "current_price": 100000.0, "price_as_of": "2026-11-25", "sensitivities": SENS,
            "sensitivities_as_of": "2026-11-23", **overrides}


def test_same_seed_same_result_and_reproducibility_info():
    a = mc.run_monte_carlo("005930", "2026-11-25", inputs=_inputs(), n_paths=2000)
    b = mc.run_monte_carlo("005930", "2026-11-25", inputs=_inputs(), n_paths=2000)
    assert a["base"]["quantiles_pct"] == b["base"]["quantiles_pct"]
    assert a["model"]["seed"] == mc.SEED
    assert (a["model"]["model_id"], a["model"]["params_as_of"], a["model"]["price_as_of"]) == \
        ("gjr_garch_fhs_v1", "2026-11-23", "2026-11-25")


def test_scenario_actually_moves_the_distribution_by_beta():
    # 예전 LSTM은 정규화에서 충격이 지워져 결과가 같았다(기획서 7절). 이제 30일 끝이 베타만큼 옮겨져야 한다
    r = mc.run_monte_carlo("005930", "2026-11-25", n_paths=4000, inputs=_inputs(),
                           risk_factors=[{"variable": "USD_KRW", "direction": "up"},
                                         {"variable": "USD_KRW", "direction": "down"}])
    up, down = r["what_if"]
    assert up["impact_log_pct"] == pytest.approx(2.0) and down["impact_log_pct"] == pytest.approx(-2.0)
    base_median = r["base"]["median_return_pct"]
    assert up["result"]["median_return_pct"] > base_median > down["result"]["median_return_pct"]
    assert up["impact_pct"] > 0 > down["impact_pct"]
    assert up["impact_ci95"] == [0.5, 3.5] and down["impact_ci95"] == [-3.5, -0.5]
    assert up["impact_2sigma_log_pct"] == pytest.approx(4.0)


def test_uncertain_direction_and_variables_without_beta():
    r = mc.run_monte_carlo("005930", "2026-11-25", n_paths=1000, inputs=_inputs(),
                           risk_factors=[{"variable": "KTB_3Y_KR", "direction": "up"},
                                         {"variable": "BASE_RATE_KR", "direction": "up"},
                                         {"variable": "KTB_10Y_KR", "direction": "up"}])
    rate3, base_rate, rate10 = r["what_if"]
    assert rate3["direction_uncertain"] is True and "불확실" in rate3["note"]
    assert base_rate["impact_pct"] is None and base_rate["result"] is None and "기준금리" in base_rate["note"]
    assert rate10["impact_pct"] is None and "민감도 값이 없음" in rate10["note"]   # 이 종목 표에 10년물 행이 없음


def test_roll_forward_changes_start_and_big_drop_widens_range():
    calm = mc.run_monte_carlo("005930", "2026-11-25", n_paths=4000, inputs=_inputs(returns_since_fit=np.array([0.1, -0.1])))
    shock = mc.run_monte_carlo("005930", "2026-11-25", n_paths=4000, inputs=_inputs(returns_since_fit=np.array([0.1, -9.0])))
    width = lambda r: r["base"]["quantiles_pct"]["p95"] - r["base"]["quantiles_pct"]["p5"]
    assert width(shock) > width(calm)
    assert shock["base"]["drop10_probability"] > calm["base"]["drop10_probability"]


def test_summary_risk_metrics_and_representative_paths_with_any_path_count():
    r = mc.run_monte_carlo("005930", "2026-11-25", n_paths=777, inputs=_inputs())
    base = r["base"]
    q = base["quantiles_pct"]
    assert q["p5"] < q["p25"] < q["p50"] < q["p75"] < q["p95"]
    assert base["var95_pct"] == pytest.approx(-q["p5"])
    assert 0 <= base["drop10_probability"] <= 1
    assert set(base["percentile_paths"]) == {"p10", "p50", "p90"}
    assert len(base["percentile_paths"]["p50"]) == mc.HORIZON + 1   # 첫 값은 현재가
    assert base["percentile_paths"]["p50"][0] == pytest.approx(100000.0)


def test_no_params_and_no_prices_is_refused():
    # 파라미터도 없고 시세도 없으면 거절
    with pytest.raises(mc.InsufficientHistoryError, match="시세가 없습니다"):
        mc.build_engine_inputs("005930", "2026-11-25", {"params": None, "betas": None}, [])


# ---- 단순 기준선으로 대체 (GARCH 파라미터를 쓸 수 없을 때) ----

def _closes(n):
    from datetime import date, timedelta
    rng = np.random.default_rng(3)
    prices = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    return [((date(2026, 1, 1) + timedelta(days=i)).isoformat(), float(p)) for i, p in enumerate(prices)]


def _sim(status=None, reason=None, values=None):
    params = None if status is None else {"as_of": "2026-11-23", "status": status, "status_reason": reason,
                                          "model_id": mc.GARCH_MODEL_ID, "values": values}
    return {"params": params, "betas": None}


def test_nonstationary_params_fall_back_to_baseline():
    inputs = mc.build_engine_inputs("373220", "2026-11-25", _sim("not_converged", "nonstationary"), _closes(80))
    assert (inputs["mode"], inputs["fallback_reason"], len(inputs["baseline_returns"])) == ("baseline", "nonstationary", 63)

    r = mc.run_monte_carlo("373220", "2026-11-25", inputs=inputs, n_paths=3000,
                           risk_factors=[{"variable": "USD_KRW", "direction": "up"}])
    assert r["model"]["model_id"] == mc.BASELINE_MODEL_ID and r["model"]["fallback_reason"] == "nonstationary"
    assert "단순 방식" in r["model"]["method_note"]
    # 기준선 30일 표준편차 ≈ 하루 σ × √30
    sigma = float(np.std(inputs["baseline_returns"], ddof=1))
    cum = mc.simulate_baseline(inputs["baseline_returns"], n_paths=20000)
    assert np.std(cum[:, -1]) == pytest.approx(sigma * np.sqrt(30), rel=0.03)
    assert r["what_if"][0]["impact_pct"] is None   # 민감도가 없음


def test_short_history_uses_baseline_and_under_55_returns_is_refused():
    assert mc.build_engine_inputs("0126Z0", "2026-11-25", _sim(), _closes(56))["fallback_reason"] == "no_params"
    with pytest.raises(mc.InsufficientHistoryError, match="54개뿐"):
        mc.build_engine_inputs("0126Z0", "2026-11-25", _sim(), _closes(55))   # 수익률 54개


def test_error_status_does_not_expose_reason():
    # error 상태의 사유(예외 메시지)는 데이터 함수가 내보내지 않는다. 상태 이름만 사유로 쓴다
    assert mc.build_engine_inputs("005930", "2026-11-25", _sim("error"), _closes(70))["fallback_reason"] == "error"


def test_garch_inputs_from_params_and_betas():
    sim = {"params": {"as_of": "2026-11-23", "status": "ok", "status_reason": None, "model_id": mc.GARCH_MODEL_ID,
                      "values": PARAMS},
           "betas": {"as_of": "2026-11-23", "factors": [
               {"factor": "USD_KRW", "method": "multi", "beta": 2.0, "ci_low": 0.5, "ci_high": 3.5,
                "direction_uncertain": False, "factor_sigma": 3.1}]}}
    inputs = mc.build_engine_inputs("005930", "2026-11-25", sim,
                                    [("2026-11-25", 110.0), ("2026-11-23", 100.0), ("2026-11-24", 105.0)])
    assert inputs["mode"] == "garch" and inputs["params"] is PARAMS
    assert (inputs["params_as_of"], inputs["price_as_of"], inputs["current_price"]) == ("2026-11-23", "2026-11-25", 110.0)
    assert len(inputs["returns_since_fit"]) == 2                     # 적합일 종가부터 기준일까지, 날짜순
    assert inputs["sensitivities"][("USD_KRW", "multi")]["beta"] == 2.0 and inputs["sensitivities_as_of"] == "2026-11-23"


class _Result:
    def __init__(self, data, error=None):
        self.data, self.error = data, error


def _fake_invoke(sim, prices, calls):
    async def invoke(name, args, *, caller):
        calls.append((name, args, caller))
        return sim if name == "get_simulation_params" else prices
    return invoke


def test_fetch_reads_through_registry_until_as_of():
    import asyncio
    calls = []
    sim = _Result({"params": {"as_of": "2026-11-23", "status": "ok", "status_reason": None, "model_id": "m",
                              "values": PARAMS}, "betas": None})
    prices = _Result({"prices": [
        {"price_date": "2026-11-25", "close": 110.0, "volume": 10},
        {"price_date": "2026-11-24", "close": 999.0, "volume": 0},          # 거래정지일은 뺀다
        {"price_date": "2026-11-23", "close": 100.0, "volume": 10}]})
    inputs = asyncio.run(mc.fetch_engine_inputs("005930", "2026-11-25", _fake_invoke(sim, prices, calls)))

    assert [(n, c) for n, _, c in calls] == [("get_simulation_params", "simulation"), ("get_price_data", "simulation")]
    assert calls[0][1] == {"ticker": "005930", "as_of": "2026-11-25"}
    assert calls[1][1] == {"ticker": "005930", "date_from": "2026-11-23", "date_to": "2026-11-25", "as_of": "2026-11-25"}
    assert inputs["current_price"] == 110.0 and len(inputs["returns_since_fit"]) == 1


def test_fetch_without_params_looks_back_for_baseline():
    import asyncio
    calls = []
    prices = _Result({"prices": [{"price_date": d, "close": c, "volume": 1} for d, c in _closes(100)]})
    inputs = asyncio.run(mc.fetch_engine_inputs("0126Z0", "2026-11-25",
                                                _fake_invoke(_Result({"params": None, "betas": None}), prices, calls)))
    assert calls[1][1]["date_from"] == "2026-05-29"                     # 기준일 180일 전
    assert inputs["mode"] == "baseline" and len(inputs["baseline_returns"]) == 63


@pytest.mark.parametrize("failing", ["get_simulation_params", "get_price_data"])
def test_fetch_failure_is_not_no_data(failing):
    import asyncio

    async def invoke(name, args, *, caller):
        if name == failing:
            return _Result(None, f"{name}_failed")
        return _Result({"params": None, "betas": None} if name == "get_simulation_params" else {"prices": []})
    with pytest.raises(mc.UpstreamUnavailableError, match=failing):
        asyncio.run(mc.fetch_engine_inputs("005930", "2026-11-25", invoke))


def test_scenario_also_applies_to_baseline_paths():
    inputs = {**_inputs(), "mode": "baseline", "fallback_reason": "nonstationary", "params": None,
              "baseline_returns": np.random.default_rng(1).normal(0, 2, 63)}
    r = mc.run_monte_carlo("373220", "2026-11-25", inputs=inputs, n_paths=2000,
                           risk_factors=[{"variable": "USD_KRW", "direction": "up"}])
    assert r["what_if"][0]["impact_log_pct"] == pytest.approx(2.0) and r["what_if"][0]["impact_pct"] > 0

