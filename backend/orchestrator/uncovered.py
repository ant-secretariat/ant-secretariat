"""미커버 질의 로그 (오케스트레이터 기획서 7장). 적재 실패는 요청을 막지 않는다(로그만)."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from typing import Optional

logger = logging.getLogger(__name__)

# 숫자 6자리 이상(계좌·전화 일부), 이메일, 전화번호를 가린다. 종목코드(6자리)도 가려지지만 entity에 따로 남는다
_MASKS = (
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    re.compile(r"\d{2,4}[- .]\d{3,4}[- .]\d{4}"),
    re.compile(r"\d{6,}"),
)


def mask_query(query: Optional[str]) -> str:
    text = query or ""
    for pattern in _MASKS:
        text = pattern.sub("***", text)
    return text


def user_hash(user_id: str) -> str:
    # shortcut: SESSION_SECRET이 없으면(세션 PR-6 전) 빈 키 HMAC. 원문 user_id는 남기지 않는다
    return hmac.new(os.getenv("SESSION_SECRET", "").encode(), user_id.encode(), hashlib.sha256).hexdigest()


def log_uncovered_query(*, user_id: str, query: Optional[str], gate: int, reason_code: str,
                        entity: Optional[str] = None, sector: Optional[str] = None) -> None:
    try:
        from crawling.db.postgres import connect

        with connect() as conn:
            conn.execute(
                """insert into uncovered_query_log (user_hash, query_masked, gate, reason_code, entity, sector)
                   values (%s, %s, %s, %s, %s, %s)""",
                (user_hash(user_id), mask_query(query), gate, reason_code, entity, sector or None),
            )
    except Exception as exc:
        logger.error("미커버 로그 적재 실패: gate=%s %s(%s)", gate, reason_code, type(exc).__name__)
