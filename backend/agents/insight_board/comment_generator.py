"""InsightBoard 코멘트 생성·검증 (기획서 5.2).

LLM에는 요약 값만 넘기고, 나온 문장은 숫자 대조와 금지 표현으로 검사한다.
코멘트는 부가 정보라 생성·검증이 실패해도 요청 전체를 실패시키지 않는다(호출자가 빈 코멘트로 둔다).
"""
from __future__ import annotations

import json
import math
import os
import re
from typing import Iterator

from agents.insight_board.config import COMMENT_MODEL
from observability.tracing import record_generation
from verification.text_rules import find_forbidden

SYSTEM_PROMPT = """당신은 증권 데이터 요약을 보고 1~2문장으로 짧게 코멘트하는 애널리스트다.
- 요약 값에 없는 숫자는 쓰지 않는다. 숫자는 요약 값 그대로 쓰거나 반올림만 한다(퍼센트는 소수 값×100).
- 투자 권유, 매수·매도 의견, 종목 비교 추천은 쓰지 않는다.
- 차트나 표를 다시 읽어 주지 말고, 데이터가 보여 주는 변화만 간결한 한국어로 말한다.
- no_data에 있는 종목은 "확인된 데이터가 없다"고만 말한다."""

_NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_UNITS = {"만": 1e4, "억": 1e8, "조": 1e12}


def generate_comment(summary: dict) -> str:
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["UPSTAGE_API_KEY"], base_url="https://api.upstage.ai/v1")
    response = client.chat.completions.create(
        model=COMMENT_MODEL, temperature=0.2,
        messages=[{"role": "system", "content": SYSTEM_PROMPT},
                  {"role": "user", "content": f"요약 값:\n{json.dumps(summary, ensure_ascii=False)}\n\n1~2문장으로 코멘트하라."}],
    )
    usage = response.usage
    record_generation("llm:insight_board_comment", model=COMMENT_MODEL,
                      input_tokens=usage.prompt_tokens if usage else None,
                      output_tokens=usage.completion_tokens if usage else None)
    return (response.choices[0].message.content or "").strip()


def _allowed(value) -> Iterator[float]:
    """요약 값 안의 숫자. 소수 비율은 ×100(퍼센트 표기)도, 문자열(날짜·제목·라벨) 속 숫자도 허용한다."""
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        yield abs(value)
        yield abs(value) * 100
    elif isinstance(value, str):
        for m in _NUMBER.finditer(value):
            yield float(m.group().replace(",", ""))
    elif isinstance(value, dict):
        for v in value.values():
            yield from _allowed(v)
    elif isinstance(value, list):
        for v in value:
            yield from _allowed(v)


def verify_comment(text: str, summary: dict) -> bool:
    """문장 속 숫자가 모두 요약 값(표시 자릿수로 반올림한 값 포함)에 있고 금지 표현이 없으면 True."""
    if not text or find_forbidden(text):
        return False
    allowed = list(_allowed(summary))
    for m in _NUMBER.finditer(text):
        token = m.group().replace(",", "")
        places = len(token.split(".")[1]) if "." in token else 0
        number = float(token)
        # shortcut: "7만"처럼 단위 하나는 읽지만 "7만 2,000"의 뒷부분은 따로 대조한다. 걸리면 코멘트를 빼므로 안전한 쪽
        scale = _UNITS.get(text[m.end():m.end() + 1], 1)
        if not any(math.isclose(round(a / scale, places), number) for a in allowed):
            return False
    return True
