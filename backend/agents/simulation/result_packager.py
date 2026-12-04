"""엔진 결과 → 계약 SimulationResult / SimulationFailure (계약 RunSimulationOutput, 시뮬레이션 기획서 4절).

화면에 보이는 문장은 두지 않고 숫자만 준다(계약에 문장 칸이 없음). 투자 권유로 읽힐 수 있는 해석 문구
("저점 매수 기회" 등)와 성향별 말투는 지웠다. 계약에 없는 정성 리스크(qualitative_risks)는 MVP에서 뺐다
(기획서 9절 Q6). 목표주가는 쓰지 않는다(Q7).

단위
- `quantiles`·`summary.median_return_pct`·`var95_pct`·`what_if[].impact_pct`·`ci_low`·`ci_high`: 30일 수익률 %
  (var95_pct는 양수가 손실)
- `fan_chart`: 날짜별(0일 = 현재가, 30일까지) 가격 분위수
- `summary.expected_volatility_annualized`: 소수(0.35 = 35%). 데이터 에이전트의 실현 변동성(volatility_1m)과 같은 단위
- `summary.prob_loss_10pct`: 30일 안에 한 번이라도 −10% 이하로 내려갈 확률(0–1)
"""
from __future__ import annotations

import math
from typing import Optional

FAILURE_CODES = ("insufficient_history", "timeout", "worker_lost", "upstream_unavailable", "internal_error")  # 계약 SimulationFailure.error_code


def _pct(log_pct: float) -> float:
    """% 로그수익률 → % 단순수익률(엔진은 분포를 로그 기준으로 옮긴다)."""
    return (math.exp(log_pct / 100) - 1) * 100


def _what_if(entry: dict) -> dict:
    shock = entry["shock"]
    ci_low, ci_high = entry["impact_ci95"]
    return {
        "variable": entry["variable"].lower(),   # 계약 예시 usd_krw
        "direction": entry["direction"],
        "shock_sigma": shock["sigmas"],
        "impact_pct": round(_pct(entry["impact_log_pct"]), 2),
        "ci_low": round(_pct(ci_low), 2),
        "ci_high": round(_pct(ci_high), 2),
        # 베타의 95% 구간이 0을 포함하면 방향 불확실(계약 significant=false)
        "significant": not entry["direction_uncertain"],
    }


def package_result(ticker: str, mc_result: dict, as_of: str,
                   historical_volatility_1m: Optional[float] = None) -> dict:
    """run_monte_carlo 결과 → 계약 SimulationResult. 계약 밖 키는 재현 정보(`model_detail`)와
    영향 크기를 낼 수 없는 시나리오(`what_if_unavailable`) 두 개뿐이다."""
    base, model = mc_result["base"], mc_result["model"]
    scenarios = mc_result.get("what_if", [])
    return {
        "ticker": ticker,
        "current_price": mc_result["current_price"],
        "summary": {
            "median_return_pct": round(base["median_return_pct"], 2),
            "expected_volatility_annualized": round(model["simulated_vol_annual"], 4),
            "var95_pct": round(base["var95_pct"], 2),
            "prob_loss_10pct": round(base["drop10_probability"], 4),
        },
        "quantiles": {k: round(v, 2) for k, v in base["quantiles_pct"].items()},
        "fan_chart": {k: [round(v, 2) for v in row] for k, row in base["fan_chart"].items()},
        "what_if": [_what_if(w) for w in scenarios if w.get("impact_log_pct") is not None],
        "historical_volatility_1m": historical_volatility_1m,
        "seed": model["seed"],
        "model_id": model["model_id"],
        "data_as_of": as_of,
        # 계약 밖(재현 정보, 기획서 4절): 파라미터·시세·민감도 기준일과 대체 기준선 사유
        "model_detail": {
            "params_as_of": model["params_as_of"],
            "price_as_of": model["price_as_of"],
            "sensitivities_as_of": model["sensitivities_as_of"],
            "horizon_days": model["horizon_days"],
            "n_paths": model["n_paths"],
            "fallback_reason": model["fallback_reason"],
            "method_note": model["method_note"],
        },
        # 계약 밖: 토론에서 나왔지만 베타가 없어 영향 크기를 내지 않는 시나리오(기준금리·소비자물가 등)
        "what_if_unavailable": [
            {"variable": w["variable"].lower(), "direction": w["direction"], "note": w.get("note")}
            for w in scenarios if w.get("impact_log_pct") is None
        ],
    }


def failure(ticker: str, error_code: str, message: str) -> dict:
    """계약 SimulationFailure."""
    if error_code not in FAILURE_CODES:
        error_code = "internal_error"
    return {"ticker": ticker, "error_code": error_code, "message": message}
