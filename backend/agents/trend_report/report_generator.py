from __future__ import annotations

import json
import os
from typing import Any

from openai import OpenAI

from agents.trend_report.config import LLM_MODEL
from agents.trend_report.prompts import SYSTEM_PROMPT, build_trend_json_prompt
from agents.trend_report.schemas import TrendReportRequest

CARD_DEFAULTS = {
    "summary": [],
    "positive_factors": [],
    "risk_factors": [],
    "broker_differences": [],
    "target_price_trend": {},
    "news_issue_cards": [],
    "macro_comment": "",
}


class ReportGenerator:
    def __init__(self) -> None:
        # UPSTAGE_API_KEY는 앱 시작 시 core.config가 확인한다
        self.client = OpenAI(api_key=os.environ["UPSTAGE_API_KEY"], base_url="https://api.upstage.ai/v1")
        self.model = LLM_MODEL

    def generate_cards(
        self,
        request: TrendReportRequest,
        evidence: list[dict[str, Any]],
        target_trend: dict[str, Any],
    ) -> dict[str, Any]:
        prompt = build_trend_json_prompt(request, evidence, target_trend)
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
        return parse_cards(response.choices[0].message.content or "")


def parse_cards(body: str) -> dict[str, Any]:
    # shortcut: 파싱 실패면 본문을 요약 한 줄로 둔다. 스키마 강제·재요청·503은 PR-10(generate_cards)
    cleaned = body.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.startswith("json"):
            cleaned = cleaned[4:].strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        parsed = {"summary": [body.strip()]}
    return {**CARD_DEFAULTS, **(parsed if isinstance(parsed, dict) else {})}
