"""도구 레지스트리 (오케스트레이터 기획서 8장). 에이전트의 모든 데이터 조회는 invoke()를 거친다.

invoke가 하는 일: 인자 검증 → 호출자 권한 확인 → asyncio.to_thread로 실행 → 지연·결과 크기 로그.
데이터 함수는 실패해도 예외 대신 error(또는 reason="…_unavailable")를 붙여 돌려준다. invoke는 이를
ToolResult.error로 올려, 호출자가 "데이터 없음"과 "조회 실패"를 ToolResult만 보고 구분하게 한다.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from core.errors import InvalidRequestError
from observability.tracing import observe

logger = logging.getLogger(__name__)

AgentId = Literal["orchestrator", "trend_report", "insight_board", "debate", "simulation"]
ALL_CALLERS: frozenset[str] = frozenset(AgentId.__args__)
# 데이터 함수가 내부 테스트용으로 받는 저장소 주입 인자. 도구 인자로 열지 않는다
INJECTED_PARAMS = frozenset({"relational_db", "vector_db", "embedding_model"})


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    fn: Callable[..., dict]  # data-pipeline 함수 (동기)
    cost_class: Literal["db", "vector", "external_api", "llm"] = "db"
    allowed_callers: frozenset[str] = ALL_CALLERS
    side_effects: Literal["none", "enqueue"] = "none"
    args_schema: type[BaseModel] = field(init=False)

    def __post_init__(self) -> None:
        # 인자 스키마는 함수 시그니처에서 만든다(도구마다 손으로 쓰면 함수와 어긋남)
        fields = {
            name: (param.annotation if param.annotation is not inspect.Parameter.empty else Any,
                   ... if param.default is inspect.Parameter.empty else param.default)
            for name, param in inspect.signature(self.fn).parameters.items()
            if name not in INJECTED_PARAMS
        }
        schema = create_model(f"{self.name}_args", __config__=ConfigDict(extra="forbid"), **fields)
        object.__setattr__(self, "args_schema", schema)


@dataclass(frozen=True)
class ToolResult:
    data: Optional[dict]
    error: Optional[str] = None
    latency_ms: int = 0


_TOOLS: dict[str, ToolSpec] = {}


def register(spec: ToolSpec) -> None:
    if spec.name in _TOOLS:
        raise ValueError(f"이미 등록된 도구: {spec.name}")
    _TOOLS[spec.name] = spec


def get(name: str) -> ToolSpec:
    if name not in _TOOLS:
        raise InvalidRequestError(f"없는 도구: {name}")
    return _TOOLS[name]


def list_for(caller: str) -> list[ToolSpec]:
    return [spec for spec in _TOOLS.values() if caller in spec.allowed_callers]


def error_of(data: Any) -> Optional[str]:
    """데이터 함수 결과에서 조회 실패 코드를 꺼낸다. 값 없음(reason="no_data" 등)은 실패가 아니다."""
    if not isinstance(data, dict):
        return None
    if data.get("error"):
        return str(data["error"])
    reason = data.get("reason")
    return reason if isinstance(reason, str) and reason.endswith("_unavailable") else None


async def invoke(name: str, args: dict, *, caller: str) -> ToolResult:
    spec = get(name)
    if caller not in spec.allowed_callers:
        raise InvalidRequestError(f"{caller}는 {name}을 부를 수 없습니다")
    try:
        validated = spec.args_schema.model_validate(args).model_dump(exclude_unset=True)
    except ValidationError as exc:
        raise InvalidRequestError(f"{name} 인자 오류: {exc.errors()[0]['loc']}") from exc
    with observe(f"tool:{name}", as_type="tool", metadata={"caller": caller}) as obs:
        result = await _run(spec, name, validated, caller)
        if obs:
            obs.update(metadata={"caller": caller, "latency_ms": result.latency_ms, "error": result.error},
                       level="WARNING" if result.error else "DEFAULT")
        return result


async def _run(spec: ToolSpec, name: str, validated: dict, caller: str) -> ToolResult:
    started = time.perf_counter()
    try:
        data = await asyncio.to_thread(spec.fn, **validated)
    except Exception as exc:  # 함수가 예외를 던져도 호출자는 ToolResult.error 하나로 판단한다
        latency = int((time.perf_counter() - started) * 1000)
        logger.error("도구 실패: %s caller=%s %dms (%s)", name, caller, latency, type(exc).__name__)
        return ToolResult(None, f"{name}_failed", latency)
    latency = int((time.perf_counter() - started) * 1000)
    error = error_of(data)
    size = len(json.dumps(data, ensure_ascii=False, default=str))
    (logger.warning if error else logger.info)(
        "도구 호출: %s caller=%s %dms %d자%s", name, caller, latency, size, f" error={error}" if error else "")
    return ToolResult(data, error, latency)
