"""공통 봉투와 사유 정책표 (오케스트레이터 기획서 4장, 계약 Envelope·Reason·Problem).

- 업무 결과는 HTTP 200 + `status`(ok·partial·rejected·job_started), 인프라·정책 오류는 Problem(core/errors.py).
- 사유는 반드시 `make_reason(code, message, **payload)`로 만든다. 채널·HTTP 상태·다음 행동은 `REASON_POLICY`가 정한다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Optional

from crawling.config.clock import KST
from core.logging_setup import trace_id_var

Channel = Literal["rejected", "partial", "problem"]


@dataclass(frozen=True)
class ReasonPolicy:
    channel: Channel
    http_status: int
    next_action: str
    required: tuple[str, ...] = ()  # payload에 꼭 있어야 하는 키(값이 비면 안 됨)


REASON_POLICY: dict[str, ReasonPolicy] = {
    "uncovered_company": ReasonPolicy("rejected", 200, "choose_alternative_company", ("alternatives",)),
    "no_data": ReasonPolicy("rejected", 200, "choose_alternative_company", ("alternatives",)),
    "company_not_found": ReasonPolicy("rejected", 200, "rephrase_company"),
    "too_many_companies": ReasonPolicy("rejected", 200, "select_companies", ("candidates", "max_select")),
    "partial_coverage": ReasonPolicy("rejected", 200, "run_single_analysis", ("company",)),
    "out_of_scope_topic": ReasonPolicy("rejected", 200, "choose_supported_topic", ("topics",)),
    "data_collecting": ReasonPolicy("rejected", 200, "check_back_later"),
    "partial_result": ReasonPolicy("partial", 200, "retry_failed_parts", ("failed_parts",)),
    "unauthenticated": ReasonPolicy("problem", 401, "login"),
    "invalid_request": ReasonPolicy("problem", 422, "fix_input"),
    "concurrent_job_limit": ReasonPolicy("problem", 409, "view_existing_job", ("job_id",)),
    "invalid_job_state": ReasonPolicy("problem", 409, "view_existing_job", ("job_id",)),
    "job_not_found": ReasonPolicy("problem", 404, "fix_input"),
    "rate_limited": ReasonPolicy("problem", 429, "retry_later", ("retry_after_seconds",)),
    "upstream_unavailable": ReasonPolicy("problem", 503, "retry"),
    "internal_error": ReasonPolicy("problem", 500, "retry"),
}


def make_reason(code: str, message: str, **payload: Any) -> dict:
    """계약 Reason. 필수 payload가 비면 코드 실수라 ValueError(사용자 오류가 아님)."""
    policy = REASON_POLICY[code]
    missing = [key for key in policy.required if payload.get(key) in (None, [], "")]
    if missing:
        raise ValueError(f"{code} 사유에 payload {missing}가 필요합니다")
    next_action: dict[str, Any] = {"type": policy.next_action}
    payload = {key: value for key, value in payload.items() if value is not None}
    if payload:
        next_action["payload"] = payload
    return {"code": code, "message": message, "next_action": next_action}


def response_meta(data_as_of: Optional[str], *, prompt_version: Optional[str] = None,
                  model: Optional[str] = None) -> dict:
    """계약 ResponseMeta. data_as_of는 기본값 없이 호출자가 채운다(해당 없으면 None을 명시)."""
    meta = {"trace_id": trace_id_var.get(), "data_as_of": data_as_of,
            "generated_at": datetime.now(KST).isoformat()}
    if prompt_version is not None:
        meta["prompt_version"] = prompt_version
    if model is not None:
        meta["model"] = model
    return meta


def ok(data: Any, meta: dict) -> dict:
    return {"status": "ok", "data": data, "meta": meta}


def partial(data: Any, failed_parts: list[str], message: str, meta: dict) -> dict:
    return {"status": "partial", "data": data,
            "reason": make_reason("partial_result", message, failed_parts=failed_parts), "meta": meta}


def rejected(reason: dict, meta: dict) -> dict:
    if REASON_POLICY[reason["code"]].channel != "rejected":
        raise ValueError(f"{reason['code']}는 rejected 사유가 아닙니다")
    return {"status": "rejected", "reason": reason, "meta": meta}


def job_started(job_id: str, reused: bool, meta: dict) -> dict:
    return {"status": "job_started", "job": {"job_id": job_id, "reused": reused}, "meta": meta}
