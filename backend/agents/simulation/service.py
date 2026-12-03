"""Simulation Agent(Agent G) 진입점.

파이프라인: 데이터 수집(data_collector) → 리스크 분류(risk_classifier) →
GJR-GARCH + FHS 경로와 시나리오(monte_carlo) → 결과 패키징(result_packager) → 프론트 전송.
LSTM은 지웠다(시뮬레이션 기획서 7·8절). 호출·결과 모양 개편(계약 RunSimulationOutput)은 다음 단계다.
"""
import logging
from pathlib import Path

from dotenv import load_dotenv

from agents.simulation.data_collector import collect_simulation_inputs, DEFAULT_B_DB_PATH
from agents.simulation.preprocessor import InsufficientDataError
from agents.simulation.risk_classifier import classify_risk_factors
from agents.simulation.monte_carlo import InsufficientHistoryError, run_monte_carlo
from agents.simulation.result_packager import package_result

load_dotenv(Path(__file__).resolve().parents[2] / ".env")
logger = logging.getLogger(__name__)


async def run_simulation(
    ticker: str,
    user_id: str,
    agenda_2: dict,
    db_path: str = DEFAULT_B_DB_PATH,
    send_result_fn=None,
    as_of: str | None = None,
) -> dict:
    # as_of: 시뮬레이션 기준일(토론 job의 data_as_of). 없으면 오늘(KST). 그날 이전 가장 최근 파라미터를 쓴다
    if as_of is None:
        from crawling.config.clock import today_kst
        as_of = today_kst().isoformat()

    logger.info("[G] run_simulation 시작 - ticker=%s, user_id=%s", ticker, user_id)

    try:
        logger.info("[G] 1단계: 데이터 수집")
        raw = collect_simulation_inputs(
            ticker=ticker, user_id=user_id, db_path=db_path
        )
        logger.info("[G] 2단계: 리스크 분류")
        risk_factors = classify_risk_factors(macro_agenda=agenda_2)
        logger.info("[G] 분류된 리스크 요인: %s", risk_factors)

        logger.info("[G] 3단계: GJR-GARCH + FHS 경로와 시나리오 (기준일 %s)", as_of)
        mc_result = run_monte_carlo(ticker=ticker, as_of=as_of, risk_factors=risk_factors)
        current_price = mc_result["current_price"]

        logger.info("[G] 4단계: 결과 패키징")
        final_result = package_result(
            ticker=ticker,
            mc_result=mc_result,
            user_context=raw["user_context"],
            risk_factors=risk_factors,
            current_price=current_price,
        )

        logger.info("[G] 5단계: 프론트 전송")
        if send_result_fn:
            await send_result_fn(final_result)
        else:
            import json
            logger.info("[G] 전송 결과:\n%s", json.dumps(
                {k: v for k, v in final_result.items() if k != "chart_data"},
                ensure_ascii=False, indent=2
            ))

        logger.info("[G] run_simulation 완료 - ticker=%s", ticker)
        return final_result

    except (InsufficientDataError, InsufficientHistoryError) as e:
        logger.error("[G] 데이터 부족으로 시뮬레이션 불가: %s", e)
        error_result = {
            "ticker": ticker,
            "error": "데이터 부족",
            "message": str(e),
        }
        if send_result_fn:
            await send_result_fn(error_result)
        return error_result

    except Exception as e:
        logger.error("[G] 시뮬레이션 실패: %s", e, exc_info=True)
        error_result = {
            "ticker": ticker,
            "error": "시뮬레이션 실패",
            "message": str(e),
        }
        if send_result_fn:
            await send_result_fn(error_result)
        return error_result


if __name__ == "__main__":
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description="Agent G 전체 파이프라인 테스트")
    parser.add_argument("--ticker", default="005930")
    parser.add_argument("--user-id", default="u1")
    parser.add_argument("--db-path", default=DEFAULT_B_DB_PATH)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    agenda_2 = {
        "bull_summary": "환율 상승이 수출에 긍정적",
        "bull_arguments": "원달러 환율 상승으로 수출 채산성 개선",
        "bear_summary": "금리 인상 우려",
        "bear_arguments": "기준금리 추가 인상 시 투자심리 위축 우려",
    }

    asyncio.run(run_simulation(
        ticker=args.ticker,
        user_id=args.user_id,
        agenda_2=agenda_2,
        db_path=args.db_path,
    ))
