"""Simulation Agent(Agent G) 진입점.

파이프라인: 토론 결과의 매크로·리스크 아젠다 → 리스크 분류(risk_classifier) → GJR-GARCH + FHS 경로와 시나리오(monte_carlo) → 결과(result_packager).
결과는 계약 RunSimulationOutput(SimulationResult 또는 SimulationFailure)이다. 진행 이벤트·상태 전환은 작업 워커가 맡는다.

- 호출 모양은 계약 RunSimulationInput(ticker, user_id, debate_job_id, as_of). 토론 결과는 debate_job_id로 직접 읽고,
  아젠다는 순서가 아니라 ID(macro, risk)로 꺼낸다(기획서 3-2절). 주장이 하나도 없는 아젠다는 없는 것과 같다.
- 사용자 성향은 읽지 않는다. 결과에 성향별 문장이 없어서(계약) 필요가 없고, 온보딩 전 사용자도 그대로 돈다.
- 데이터는 도구 레지스트리(invoke, caller="simulation")로 기준일(as_of)까지만 읽는다. 조회 실패는 "데이터 없음"으로
  바꾸지 않고 실패(upstream_unavailable)로 끝낸다. 화면은 다른 job 실패와 같은 "다시 시도"라 문구는 공통 문구를 쓴다.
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


async def run_simulation(
    ticker: str,
    user_id: str,
    debate_job_id: str,
    as_of: str | None = None,
    *,
    invoke=None,
    load_debate_result=None,
) -> dict:
    """as_of: 시뮬레이션 기준일(토론 job의 data_as_of). 없으면 오늘(KST). 그날 이전 가장 최근 파라미터를 쓴다.
    user_id는 호출 기록용으로만 받는다. invoke: 도구 레지스트리(없으면 tools.registry.invoke).
    load_debate_result: 토론 job ID → 토론 결과(없으면 job_store에서 읽음)."""
    if invoke is None:
        import tools.specs  # noqa: F401  도구 등록
        from tools.registry import invoke
    if as_of is None:
        from crawling.config.clock import today_kst
        as_of = today_kst().isoformat()

    logger.info("[G] run_simulation 시작 - ticker=%s, user_id=%s, as_of=%s", ticker, user_id, as_of)
    try:
        debate_result = (load_debate_result or _load_debate_result)(debate_job_id)
        macro_agenda, risk_agenda = debate_agendas(debate_result)
        risk_factors = classify_risk_factors(macro_agenda=macro_agenda, risk_agenda=risk_agenda)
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
        return failure(ticker, "upstream_unavailable", INTERNAL_ERROR_MESSAGE)
    except Exception as e:
        # 예외 메시지에는 접속 주소 등이 섞일 수 있어 결과에는 넣지 않고 로그에만 남긴다
        logger.error("[G] 시뮬레이션 실패: %s(%s)", ticker, type(e).__name__, exc_info=True)
        return failure(ticker, "internal_error", INTERNAL_ERROR_MESSAGE)


def _load_debate_result(debate_job_id: str) -> dict:
    """토론 job의 결과. 토론 job이 없으면 NotFoundError 그대로(internal_error), DB 오류는 데이터 조회 실패
    (upstream_unavailable)로 바꾼다. 예외 메시지에는 접속 주소가 섞일 수 있어 종류만 남긴다."""
    from core.errors import NotFoundError
    from functions import job_store

    try:
        job = job_store.get_job(debate_job_id)
    except NotFoundError:
        raise
    except Exception as exc:
        raise UpstreamUnavailableError(f"get_job: {type(exc).__name__}") from None
    return job.get("result") or {}


def _has_claims(agenda: dict | None) -> bool:
    return bool(agenda and (agenda["bull"]["claims"] or agenda["bear"]["claims"]))


def _classifier_input(agenda: dict) -> dict:
    """AgendaResult → 리스크 분류기 입력(Bull 주장·Bear 반박 문장)."""
    return {"bull_arguments": " ".join(c["text"] for c in agenda["bull"]["claims"]),
            "bear_arguments": " ".join(c["text"] for c in agenda["bear"]["claims"])}


def debate_agendas(debate_result: dict | None) -> tuple[dict | None, dict | None]:
    """토론 결과(단일 모드 DebateResult)에서 매크로·리스크 아젠다를 ID로 꺼낸다. 없거나 주장이 0개면 None.
    둘 다 None이면 리스크 분류를 건너뛰고 시나리오 없이 기본 분포만 낸다."""
    agendas = {a["id"]: a for a in (debate_result or {}).get("agendas") or []}
    return tuple(_classifier_input(a) if _has_claims(a) else None
                 for a in (agendas.get("macro"), agendas.get("risk")))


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
    parser.add_argument("--debate-job-id", required=True)
    parser.add_argument("--as-of", default=None)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    output = asyncio.run(run_simulation(ticker=args.ticker, user_id=args.user_id, debate_job_id=args.debate_job_id,
                                        as_of=args.as_of))
    print(json.dumps({k: v for k, v in output.items() if k != "fan_chart"}, ensure_ascii=False, indent=2))
