"""카드 생성 `generate_cards` (기획서 3.2). LLM 1회, JSON 스키마 강제.

토론과 같은 Solar 구조화 호출(complete_structured)을 쓴다: strict json_schema, 형식 오류면 1회 재요청,
그래도 틀리거나 Solar에 닿지 못하면 503 upstream_unavailable.
"""
from __future__ import annotations

from typing import Any

from agents.debate_renewal.llm import LLMResult, complete_structured
from agents.trend_report.config import LLM_MODEL
from agents.trend_report.prompts import build_messages
from agents.trend_report.schemas import TrendCardsDraft, TrendReportRequest
from core.errors import UpstreamUnavailableError
from observability.tracing import record_generation

UNAVAILABLE_MESSAGE = "트렌드 리포트를 만들지 못했어요. 잠시 후 다시 시도해 주세요."


async def generate_cards(
    request: TrendReportRequest,
    evidence: list[dict[str, Any]],
    target_trend: dict[str, Any],
    brokers: list[dict[str, Any]],
    *,
    client: Any = None,
) -> LLMResult[TrendCardsDraft]:
    try:
        result = await complete_structured(build_messages(request, evidence, target_trend, brokers),
                                           TrendCardsDraft, client=client, model=LLM_MODEL)
    except UpstreamUnavailableError as exc:  # 토론 문구 대신 트렌드 리포트 문구로. 원인은 예외 종류로 로그에
        raise UpstreamUnavailableError(UNAVAILABLE_MESSAGE) from exc
    record_generation("llm:trend_report", model=result.model, input_tokens=result.prompt_tokens,
                      output_tokens=result.completion_tokens,
                      metadata={"latency_ms": result.latency_ms, "attempts": result.attempts})
    return result
