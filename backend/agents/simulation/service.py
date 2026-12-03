"""Simulation Agent(Agent G) 진입점.

파이프라인: 리스크 분류(risk_classifier) → GJR-GARCH + FHS 경로와 시나리오(monte_carlo) → 결과(result_packager).
결과는 계약 RunSimulationOutput(SimulationResult 또는 SimulationFailure)이다. 진행 이벤트·상태 전환은 작업 워커가 맡는다.

- 사용자 성향은 읽지 않는다. 결과에 성향별 문장이 없어서(계약) 필요가 없고, 온보딩 전 사용자도 그대로 돈다.
- 데이터는 도구 레지스트리(invoke, caller="simulation")로 기준일(as_of)까지만 읽는다. 조회 실패는 "데이터 없음"으로
  바꾸지 않고 실패(internal_error, 데이터 조회 실패 문구)로 끝낸다. 계약 SimulationFailure.error_code에 upstream_unavailable이 없다.
- historical_volatility_1m(get_derived_snapshot의 최근 1개월 실현 변동성)은 비교용이라 조회에 실패하면 null로 두고 계속한다.
"""
import logging
from pathlib import Path

from dotenv import load_dotenv

from agents.simulation.monte_carlo import (InsufficientHistoryError, UpstreamUnavailableError, fetch_engine_inputs,
                                          run_monte_carlo)
from agents.simulation.preprocessor import InsufficientDataError
from agents.simulation.result_packager import failure, package_result
from agents.simulation.risk_classifier import classify_risk_factors

load_dotenv(Path(__file__).resolve().parents[2] / ".env")
logger = logging.getLogger(__name__)

INTERNAL_ERROR_MESSAGE = "시뮬레이션을 끝내지 못했어요."
UPSTREAM_ERROR_MESSAGE = "데이터를 불러오지 못해 시뮬레이션을 끝내지 못했어요."


async def run_simulation(
    ticker: str,
    user_id: str,
    agenda_2: dict,
    as_of: str | None = None,
    *,
    invoke=None,
) -> dict:
    """as_of: 시뮬레이션 기준일(토론 job의 data_as_of). 없으면 오늘(KST). 그날 이전 가장 최근 파라미터를 쓴다.
    user_id는 호출 기록용으로만 받는다. invoke: 도구 레지스트리(없으면 tools.registry.invoke)."""
    if invoke is None:
        import tools.specs  # noqa: F401  도구 등록
        from tools.registry import invoke
    if as_of is None:
        from crawling.config.clock import today_kst
        as_of = today_kst().isoformat()

    logger.info("[G] run_simulation 시작 - ticker=%s, user_id=%s, as_of=%s", ticker, user_id, as_of)
    try:
        risk_factors = classify_risk_factors(macro_agenda=agenda_2)
        logger.info("[G] 분류된 리스크 요인: %s", risk_factors)
        inputs = await fetch_engine_inputs(ticker, as_of, invoke)
        mc_result = run_monte_carlo(ticker=ticker, as_of=as_of, risk_factors=risk_factors, inputs=inputs)
        result = package_result(ticker, mc_result, as_of,
                                historical_volatility_1m=await _historical_volatility_1m(ticker, as_of, invoke))
        logger.info("[G] run_simulation 완료 - ticker=%s model=%s", ticker, result["model_id"])
        return result
    except (InsufficientDataError, InsufficientHistoryError) as e:
        logger.warning("[G] 이력 부족으로 시뮬레이션 불가: %s", e)
        return failure(ticker, "insufficient_history", str(e))
    except UpstreamUnavailableError as e:
        logger.error("[G] 데이터 조회 실패로 시뮬레이션 불가: %s %s", ticker, e)
        return failure(ticker, "internal_error", UPSTREAM_ERROR_MESSAGE)
    except Exception as e:
        # 예외 메시지에는 접속 주소 등이 섞일 수 있어 결과에는 넣지 않고 로그에만 남긴다
        logger.error("[G] 시뮬레이션 실패: %s(%s)", ticker, type(e).__name__, exc_info=True)
        return failure(ticker, "internal_error", INTERNAL_ERROR_MESSAGE)


async def _historical_volatility_1m(ticker: str, as_of: str, invoke):
    """데이터 에이전트의 최근 1개월 실현 변동성(연율, 소수). 비교용이라 못 구하면 None."""
    snapshot = await invoke("get_derived_snapshot", {"ticker": ticker, "as_of": as_of}, caller="simulation")
    if snapshot.error:
        logger.warning("[G] 실현 변동성 조회 실패, null로 둠: %s %s", ticker, snapshot.error)
        return None
    return ((snapshot.data or {}).get("price_trend") or {}).get("volatility_1m")


if __name__ == "__main__":
    import argparse
    import asyncio
    import json

    parser = argparse.ArgumentParser(description="Agent G 전체 파이프라인 테스트")
    parser.add_argument("--ticker", default="005930")
    parser.add_argument("--user-id", default="u1")
    parser.add_argument("--as-of", default=None)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    agenda_2 = {
        "bull_summary": "환율 상승이 수출에 긍정적",
        "bull_arguments": "원달러 환율 상승으로 수출 채산성 개선",
        "bear_summary": "금리 인상 우려",
        "bear_arguments": "기준금리 추가 인상 시 투자심리 위축 우려",
    }
    output = asyncio.run(run_simulation(ticker=args.ticker, user_id=args.user_id, agenda_2=agenda_2,
                                        as_of=args.as_of))
    print(json.dumps({k: v for k, v in output.items() if k != "fan_chart"}, ensure_ascii=False, indent=2))
