"""Langfuse 추적 (오케스트레이터 기획서 9장).

LANGFUSE_PUBLIC_KEY·LANGFUSE_SECRET_KEY가 없으면 아무것도 보내지 않는다(로컬·테스트).
trace는 요청 trace_id(응답 meta.trace_id, job 행의 trace_id)에서 만들어서, 한 요청·job의 span이 한 trace에 모인다.
성향 답변·관심 종목은 넣지 않는다: 도구 span에는 인자·결과 없이 호출자·지연·크기·오류만 남긴다.
"""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from functools import lru_cache
from typing import Any, Optional

from core.logging_setup import trace_id_var

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _client():
    if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return None
    from langfuse import Langfuse

    return Langfuse()  # 주소는 LANGFUSE_BASE_URL(기본 Cloud)에서 읽는다


def _trace_context(client) -> dict:
    trace_id = trace_id_var.get()
    return {"trace_id": client.create_trace_id(seed=None if trace_id == "-" else trace_id)}


@contextmanager
def observe(name: str, *, as_type: str = "span", **fields: Any):
    """span 하나. 꺼져 있으면 None을 내준다. 호출자는 obs가 있을 때만 obs.update(...)를 부른다."""
    client = _client()
    if client is None:
        yield None
        return
    with client.start_as_current_observation(trace_context=_trace_context(client), name=name, as_type=as_type,
                                             **fields) as obs:
        yield obs


def record_generation(name: str, *, model: Optional[str], input_tokens: Optional[int],
                      output_tokens: Optional[int], metadata: Optional[dict] = None) -> None:
    """끝난 LLM 호출의 모델·토큰을 남긴다(토론처럼 호출마다 usage를 모아 돌려주는 곳용). 실패해도 본 작업은 계속한다."""
    client = _client()
    if client is None:
        return
    try:
        usage = {k: v for k, v in (("input", input_tokens), ("output", output_tokens)) if v is not None}
        client.start_observation(trace_context=_trace_context(client), name=name, as_type="generation", model=model,
                                 usage_details=usage, metadata=metadata).end()
    except Exception as exc:
        logger.warning("Langfuse 기록 실패: %s(%s)", name, type(exc).__name__)
