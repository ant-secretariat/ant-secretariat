"""시뮬레이션 엔진 입력: GARCH 파라미터(sim_params)와 시나리오 베타(sensitivities) (시뮬레이션 기획서 2·5절).

둘 다 데이터 파이프라인이 매달 1일 함께 계산해 기준일별로 쌓는다(crawling.sim_loader). 시뮬레이션만 쓴다.
토론 macro 아젠다의 민감도(get_sensitivities, 시장 효과를 뺀 상관)와는 다른 표다. 여기 베타는 "요인 1σ 변화 →
종목 30일 수익률 % 변화"로, 시장(코스피)을 함께 넣은 회귀(multi)와 단독 회귀(simple) 두 가지다.
"""
from __future__ import annotations

import logging
from datetime import date
from typing import Optional

from crawling.config.clock import today_kst

logger = logging.getLogger(__name__)

# 상태 사유를 그대로 내보내는 상태. error 상태의 사유에는 예외 메시지가 들어 있어(sim_loader.error_fit) 내보내지 않는다
REASON_STATUSES = ("not_converged", "insufficient_history")
BETA_COLUMNS = ("factor", "method", "beta", "ci_low", "ci_high", "direction_uncertain", "factor_sigma")


def get_simulation_params(ticker: str, as_of: Optional[str] = None) -> dict:
    """as_of 이전(당일 포함) 가장 최근 기준일의 GARCH 파라미터와 시나리오 베타.

    - params: {as_of, status, status_reason, model_id, values}. status는 ok·not_converged·insufficient_history·error.
      values는 계수·next_variance·std_resid(표준화 잔차) 등 params_json 그대로이고 status가 ok일 때만 준다.
      그날 이전에 적합한 값이 없으면 null(시뮬레이션은 단순 기준선으로 대체)
    - betas: {as_of, factors}. factors는 요인마다 factor·method·beta·ci_low·ci_high·direction_uncertain·factor_sigma.
      없으면 null
    - 둘 다 없으면 reason="no_data". 조회에 실패하면 params·betas는 null, error="simulation_params_unavailable"
    """
    ticker = (ticker or "").strip()
    requested = date.fromisoformat(as_of).isoformat() if as_of else today_kst().isoformat()  # 형식이 틀리면 ValueError
    base = {"ticker": ticker, "requested_as_of": requested}

    # 접속 주소가 메시지에 섞일 수 있어 종류만 남긴다
    try:
        from crawling.db.postgres import connect

        with connect() as connection:
            sim = connection.execute(
                "select as_of, status, model_id, params_json from sim_params where ticker = %s and as_of <= %s::date "
                "order by as_of desc limit 1", (ticker, requested)).fetchall()
            betas = connection.execute(
                f"select as_of, {', '.join(BETA_COLUMNS)} from sensitivities where ticker = %(ticker)s "
                "and as_of = (select max(as_of) from sensitivities where ticker = %(ticker)s and as_of <= %(as_of)s::date) "
                "order by factor, method", {"ticker": ticker, "as_of": requested}).fetchall()
    except Exception as exc:
        logger.error("시뮬레이션 파라미터 조회 실패: %s(%s)", ticker, type(exc).__name__)
        return {**base, "params": None, "betas": None, "error": "simulation_params_unavailable"}

    params = _params(sim[0]) if sim else None
    beta_block = {"as_of": betas[0][0].isoformat(), "factors": [_beta(row[1:]) for row in betas]} if betas else None
    return {**base, "params": params, "betas": beta_block,
            "reason": None if params or beta_block else "no_data"}


def _params(row) -> dict:
    fit_as_of, status, model_id, values = row
    values = values or {}
    return {
        "as_of": fit_as_of.isoformat(),
        "status": status,
        "status_reason": values.get("status_reason") if status in REASON_STATUSES else None,
        "model_id": model_id,
        "values": values if status == "ok" else None,
    }


def _beta(row) -> dict:
    item = dict(zip(BETA_COLUMNS, row))
    return {**item, **{key: float(item[key]) for key in ("beta", "ci_low", "ci_high", "factor_sigma")},
            "direction_uncertain": bool(item["direction_uncertain"])}
