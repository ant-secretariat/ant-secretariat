"""시뮬레이션 엔진: GJR-GARCH + FHS 경로 생성과 시나리오(what-if) (시뮬레이션 기획서 2절, LSTM 대체).

1. 파라미터: 기준일(as_of) 이전(당일 포함) 가장 최근 sim_params. 데이터 파이프라인이 매달 적합해 쌓는다.
   데이터는 도구 레지스트리(get_simulation_params·get_price_data)로 읽는다. 상태가 ok가 아니면 아래 단순 기준선으로 대체한다.
2. 출발점 갱신: 적합일 다음 거래일부터 기준일까지의 실제 수익률로 분산을 하루씩 굴린다(garch_fhs.roll_forward_variance).
3. 경로: 표준화 잔차를 다시 뽑아 30거래일 경로를 만든다(crawling.analytics.garch.simulate_paths, 평균 0).
4. 시나리오: sensitivities 표의 30일 베타(요인 1σ 변화 → 종목 30일 수익률 % 변화)로 분포 전체를 옮긴다.
   코스피·원/달러·국고채 3년은 함께 넣은 회귀(multi, 다른 요인 고정), 국고채 10년은 단독 회귀(simple).
   충격 크기는 그 요인의 과거 30일 변화 폭 1σ(·2σ). 베타의 95% 신뢰구간이 0을 포함하면 "방향 불확실".
   기준금리·소비자물가는 베타가 없어(정책·월별 지표) 영향 크기를 내지 않는다.
같은 입력·seed면 같은 결과다. 기본 결과와 시나리오는 같은 경로를 옮긴 것이라 차이가 순수한 충격 효과다.

**단순 기준선으로 대체:** GARCH 파라미터를 쓸 수 없으면(지속성 1에 붙은 nonstationary 등 수렴 실패, 이력 부족 250개 미만,
파라미터 없음) 최근 63거래일 수익률의 표준편차를 고정한 정규분포로 경로를 만든다(model_id baseline_vol63).
평가(#126, T1 100종목)에서 범위 정확도가 GARCH와 같았던 방식이다. 최근 64거래일(거래정지일 제외) 중 수익률이
55개 미만이면 그때만 거절한다. 데이터 에이전트의 3개월 변동성(get_derived_snapshot volatility_3m)과 같은 조건이다.
"""
from __future__ import annotations

import logging
import math
from datetime import date, timedelta
from typing import Optional

import numpy as np

from agents.simulation.garch_fhs import roll_forward_variance

logger = logging.getLogger(__name__)

N_PATHS = 10000
HORIZON = 30
SEED = 42

OPTIMISTIC_PERCENTILE = 90
PESSIMISTIC_PERCENTILE = 10
QUANTILES = (5, 25, 50, 75, 95)
DROP_LEVEL = -10.0                  # 30일 안 누적 −10% 이하 확률(화면 위험 지표, 기획서 4절)
TRADING_DAYS = 252
# 시나리오 변수 → sensitivities 표에서 쓸 회귀 방식
SCENARIO_METHODS = {"KOSPI": "multi", "USD_KRW": "multi", "KTB_3Y_KR": "multi", "KTB_10Y_KR": "simple"}
NO_BETA = {"BASE_RATE_KR": "기준금리는 계단식 정책 변수라 30일 베타가 없음",
           "CPI_KR": "소비자물가는 월별 지표라 30일 베타가 없음(같이 움직이는 경향만 참고)"}


class InsufficientHistoryError(Exception):
    """GARCH 파라미터도 없고 대체 기준선에 쓸 수익률도 모자라다(계약 error_code insufficient_history)."""


GARCH_MODEL_ID = "gjr_garch_fhs_v1"
BASELINE_MODEL_ID = "baseline_vol63"
BASELINE_WINDOW = 63            # 대체 기준선 변동성 창(거래일). 평가(#125)의 기준선과 같다
BASELINE_MIN_RETURNS = 55       # 창 안 수익률이 이보다 적으면 거절(volatility_3m과 같은 조건, #122)


# ---------------------------------------------------------------------------
# 입력 (도구 레지스트리 invoke로 조회, 오케스트레이터 기획서 8장)

BASELINE_LOOKBACK_DAYS = 180    # 대체 기준선용 시세 조회 기간(달력일). 64거래일과 연휴·거래정지일을 넉넉히 덮는다


class UpstreamUnavailableError(Exception):
    """데이터 조회 실패. "데이터 없음"과 구분한다(헌법 원칙 III)."""


async def fetch_engine_inputs(ticker: str, as_of: str, invoke) -> dict:
    """파라미터·시나리오 베타·시세를 invoke로 읽어 엔진 입력을 만든다. 그날까지 알 수 있던 값만 읽는다."""
    sim = await invoke("get_simulation_params", {"ticker": ticker, "as_of": as_of}, caller="simulation")
    if sim.error:
        raise UpstreamUnavailableError(f"get_simulation_params: {sim.error}")
    params = sim.data.get("params")
    garch_ok = bool(params and params["status"] == "ok")
    # GARCH: 적합일 종가부터 기준일까지. 대체 기준선: 기준일까지 최근 64거래일(아래 build_engine_inputs에서 자름)
    date_from = params["as_of"] if garch_ok else (date.fromisoformat(as_of) - timedelta(days=BASELINE_LOOKBACK_DAYS)).isoformat()
    price = await invoke("get_price_data", {"ticker": ticker, "date_from": date_from, "date_to": as_of, "as_of": as_of},
                         caller="simulation")
    if price.error:
        raise UpstreamUnavailableError(f"get_price_data: {price.error}")
    closes = [(row["price_date"], row["close"]) for row in price.data.get("prices") or []
              if (row.get("volume") or 0) > 0 and row.get("close")]   # 거래정지일 제외(sim_loader와 같은 규칙)
    return build_engine_inputs(ticker, as_of, sim.data, closes)


def build_engine_inputs(ticker: str, as_of: str, simulation_params: dict, closes: list[tuple]) -> dict:
    """get_simulation_params 결과와 (거래일, 종가) 목록 → 엔진 입력. DB 없이 테스트할 수 있게 값만 받는다."""
    params = simulation_params.get("params")
    betas = simulation_params.get("betas")
    garch_ok = bool(params and params["status"] == "ok")
    closes = sorted(closes)
    if not garch_ok:
        closes = closes[-(BASELINE_WINDOW + 1):]   # 최근 64거래일 종가(수익률 63개)
    if not closes:
        raise InsufficientHistoryError(f"{ticker}: {as_of}까지 시세가 없습니다")
    values = np.array([float(c) for _, c in closes])
    returns = (np.diff(np.log(values)) * 100) if len(values) > 1 else np.array([])
    reason = None
    if not garch_ok:
        reason = "no_params" if params is None else (params.get("status_reason") or params["status"])
        if len(returns) < BASELINE_MIN_RETURNS:
            raise InsufficientHistoryError(
                f"{ticker}: GARCH 파라미터를 쓸 수 없고({reason}) 최근 수익률이 {len(returns)}개뿐입니다"
                f"(대체 기준선은 {BASELINE_MIN_RETURNS}개 이상)")
    return {
        "mode": "garch" if garch_ok else "baseline",
        "fallback_reason": reason,
        "params": params["values"] if garch_ok else None,
        "params_as_of": params["as_of"] if params else None,
        "returns_since_fit": returns if garch_ok else np.array([]),
        "baseline_returns": None if garch_ok else returns,
        "current_price": float(values[-1]),
        "price_as_of": str(closes[-1][0]),
        "sensitivities": {(f["factor"], f["method"]): {key: f[key] for key in
                                                         ("beta", "ci_low", "ci_high", "direction_uncertain", "factor_sigma")}
                          for f in (betas or {}).get("factors") or []},
        "sensitivities_as_of": betas["as_of"] if betas else None,
    }


# ---------------------------------------------------------------------------
# 경로와 요약 (DB 없이 테스트할 수 있게 값만 받는다)

def simulate_cumulative(params: dict, returns_since_fit, horizon: int = HORIZON, n_paths: int = N_PATHS,
                        seed: int = SEED) -> np.ndarray:
    """출발점을 갱신한 GJR-GARCH + FHS 경로. (n_paths, horizon) 누적 % 로그수익률."""
    from crawling.analytics.garch import simulate_paths

    rolled = {**params, "next_variance": roll_forward_variance(params, returns_since_fit)}
    return simulate_paths(rolled, horizon=horizon, n_paths=n_paths, seed=seed)


def simulate_baseline(returns, horizon: int = HORIZON, n_paths: int = N_PATHS, seed: int = SEED) -> np.ndarray:
    """대체 기준선: 최근 수익률 표준편차를 고정한 정규분포를 하루씩 이어 붙인 경로(평균 0, % 로그)."""
    sigma = float(np.std(np.asarray(returns, dtype=float)[-BASELINE_WINDOW:], ddof=1))
    return np.random.default_rng(seed).normal(0.0, sigma, size=(n_paths, horizon)).cumsum(axis=1)


def to_price_paths(cumulative: np.ndarray, current_price: float) -> np.ndarray:
    """누적 % 로그수익률 → 가격 경로(첫 열은 현재가)."""
    n_paths = cumulative.shape[0]
    return current_price * np.exp(np.concatenate([np.zeros((n_paths, 1)), cumulative], axis=1) / 100)


def summarize_paths(price_paths: np.ndarray, current_price: float) -> dict:
    """가격 경로 → 요약. 기존 결과 모양(평균·상승 확률·낙관/중립/비관·대표 경로)에 분위수·위험 지표를 더한다."""
    final_prices = price_paths[:, -1]
    final_returns = (final_prices - current_price) / current_price
    n_paths = len(final_returns)

    opt_mask = final_returns >= np.percentile(final_returns, OPTIMISTIC_PERCENTILE)
    pes_mask = final_returns <= np.percentile(final_returns, PESSIMISTIC_PERCENTILE)
    neu_mask = ~opt_mask & ~pes_mask

    def scenario_summary(mask: np.ndarray) -> dict:
        return {
            "expected_return_pct": float(np.mean(final_returns[mask]) * 100),
            "avg_final_price": float(np.mean(price_paths[mask][:, -1])),
            "path_count": int(mask.sum()),
        }

    # 대표 경로는 실제 경로 수 기준 위치(예전 코드는 고정 경로 수 1000을 가정해 경로 수를 바꾸면 틀렸다)
    order = np.argsort(final_returns)
    pick = {f"p{q}": price_paths[order[min(int(n_paths * q / 100), n_paths - 1)]].tolist() for q in (10, 50, 90)}
    path_min = (price_paths.min(axis=1) - current_price) / current_price
    by_day = np.percentile(price_paths, QUANTILES, axis=0)   # (분위수, 날짜) 날짜별 가격 분위수(팬차트)
    return {
        "expected_return_pct": float(np.mean(final_returns) * 100),
        "median_return_pct": float(np.median(final_returns) * 100),
        "upside_probability": float(np.mean(final_returns > 0)),
        "volatility": float(np.std(final_returns)),
        "quantiles_pct": {f"p{q}": float(v * 100) for q, v in zip(QUANTILES, np.percentile(final_returns, QUANTILES))},
        "var95_pct": float(-np.percentile(final_returns, 5) * 100),            # 하위 5% 손실 기준(양수 = 손실)
        "drop10_probability": float(np.mean(path_min <= DROP_LEVEL / 100)),   # 30일 안 한 번이라도 −10% 이하
        "scenarios": {
            "optimistic": scenario_summary(opt_mask),
            "neutral": scenario_summary(neu_mask),
            "pessimistic": scenario_summary(pes_mask),
        },
        "percentile_paths": pick,
        "fan_chart": {f"p{q}": [float(v) for v in row] for q, row in zip(QUANTILES, by_day)},
    }


def scenario_shift(sensitivities: dict, variable: str, direction: str, sigmas: int = 1) -> dict:
    """시나리오 충격의 30일 수익률 영향(% 로그). 베타 × 충격(1σ 배수), 95% 구간, 방향 확실 여부."""
    if variable in NO_BETA:
        return {"impact_log_pct": None, "note": NO_BETA[variable]}
    method = SCENARIO_METHODS.get(variable)
    row = sensitivities.get((variable, method)) if method else None
    if row is None:
        return {"impact_log_pct": None, "note": "이 종목의 민감도 값이 없음"}
    k = sigmas if direction == "up" else -sigmas
    low, high = sorted((row["ci_low"] * k, row["ci_high"] * k))
    return {
        "impact_log_pct": row["beta"] * k,
        "impact_ci95": [low, high],
        "direction_uncertain": row["direction_uncertain"],
        "shock": {"sigmas": sigmas, "factor_sigma": row["factor_sigma"], "method": method},
        "note": "베타의 95% 구간이 0을 포함해 방향이 불확실" if row["direction_uncertain"] else None,
    }


def run_monte_carlo(
    ticker: str,
    as_of: str,
    risk_factors: Optional[list] = None,
    horizon: int = HORIZON,
    n_paths: int = N_PATHS,
    seed: int = SEED,
    inputs: Optional[dict] = None,
) -> dict:
    """기본 결과와 시나리오(what-if). inputs는 fetch_engine_inputs(또는 build_engine_inputs) 결과다."""
    if inputs is None:
        raise ValueError("inputs가 필요합니다(fetch_engine_inputs로 조회)")
    current_price = inputs["current_price"]
    garch = inputs.get("mode", "garch") == "garch"
    if garch:
        cumulative = simulate_cumulative(inputs["params"], inputs["returns_since_fit"], horizon, n_paths, seed)
    else:
        logger.info("%s: GARCH 파라미터를 쓸 수 없어(%s) 단순 기준선으로 계산", ticker, inputs.get("fallback_reason"))
        cumulative = simulate_baseline(inputs["baseline_returns"], horizon, n_paths, seed)
    base = summarize_paths(to_price_paths(cumulative, current_price), current_price)
    params = inputs["params"] or {}
    result = {
        "current_price": current_price,
        "base": base,
        "what_if": [],
        "model": {
            "model_id": GARCH_MODEL_ID if garch else BASELINE_MODEL_ID,
            "fallback_reason": None if garch else inputs.get("fallback_reason"),
            "method_note": None if garch else (
                f"GARCH 파라미터를 쓸 수 없어 최근 {BASELINE_WINDOW}거래일 변동성을 고정한 단순 방식으로 계산"),
            "seed": seed, "n_paths": n_paths, "horizon_days": horizon,
            "params_as_of": inputs["params_as_of"], "price_as_of": inputs["price_as_of"],
            "sensitivities_as_of": inputs["sensitivities_as_of"],
            # 시뮬레이션 변동성(GARCH, 연율): 30일 경로 끝 수익률 표준편차 × √(252/30)
            "simulated_vol_annual": float(np.std(cumulative[:, -1]) / 100 * math.sqrt(TRADING_DAYS / horizon)),
            "fit_persistence": params.get("persistence"),
        },
    }
    steps = np.arange(1, horizon + 1) / horizon
    for rf in risk_factors or []:
        shift = scenario_shift(inputs["sensitivities"], rf["variable"], rf["direction"])
        entry = {"variable": rf["variable"], "direction": rf["direction"], **shift}
        if shift["impact_log_pct"] is None:
            entry.update(result=None, impact_pct=None)
        else:
            # 30일 끝에서 영향만큼 옮겨지도록 날짜에 비례해 더한다(경로 모양은 그대로)
            shocked = summarize_paths(to_price_paths(cumulative + shift["impact_log_pct"] * steps, current_price),
                                      current_price)
            entry.update(result=shocked,
                         impact_pct=round(shocked["expected_return_pct"] - base["expected_return_pct"], 2),
                         impact_2sigma_log_pct=scenario_shift(inputs["sensitivities"], rf["variable"],
                                                              rf["direction"], 2)["impact_log_pct"])
            logger.info("What-if [%s %s]: 기대수익률 변화 %+.2f%%", rf["variable"], rf["direction"], entry["impact_pct"])
        result["what_if"].append(entry)
    return result
