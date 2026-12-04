"""트렌드 리포트 L1 검사 `verify_cards` (기획서 5.1). LLM·네트워크 없음.

금지 표현·자리표시는 공용 규칙(verification.text_rules), 인용·숫자 대조는 트렌드 리포트 전용이다.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Optional

from agents.trend_report.config import STALE_DAYS
from verification.text_rules import PLACEHOLDER, find_forbidden

CITATION_MARK = re.compile(r"\s*\[S\d+\]")
# 앞뒤가 영문·숫자면 제품명(HBM3E)·코드라 숫자로 보지 않는다
_NUMBER = re.compile(r"(?<![A-Za-z\d.,])(\d+(?:,\d{3})*(?:\.\d+)?)(?![A-Za-z\d])\s*(조|억|만)?")
# 기간 표시(2026년, 3분기, 6개월)는 주장 숫자가 아니라서 대조하지 않는다
_PERIOD_AFTER = re.compile(r"\s*(년|월|일|분기|개월|주|Q|H)")
_UNITS = {"조": 1e12, "억": 1e8, "만": 1e4, None: 1}
NUMBER_TOLERANCE = 0.01  # 단위 환산·반올림 허용 오차 1%


def numbers(text: str, *, skip_periods: bool = True) -> list[float]:
    found = []
    for m in _NUMBER.finditer(text):
        if skip_periods and _PERIOD_AFTER.match(text, m.end(1)):
            continue
        found.append(float(m.group(1).replace(",", "")) * _UNITS[m.group(2)])
    return found


def _matches(value: float, pool: list[float]) -> bool:
    return any(abs(value - p) <= NUMBER_TOLERANCE * abs(p) for p in pool if p) or (value == 0 and 0 in pool)


def check_claim(claim: dict, evidence_by_id: dict[str, dict]) -> list[str]:
    """실패한 검사 이름 목록(citation·number·forbidden·placeholder). 비면 통과."""
    failed = []
    cited = [evidence_by_id[i] for i in claim["evidence_ids"] if i in evidence_by_id]
    if not claim["evidence_ids"] or len(cited) < len(claim["evidence_ids"]):
        failed.append("citation")
    pool = [n for e in cited for n in numbers(e.get("content") or e.get("content_preview") or "", skip_periods=False)]
    if any(not _matches(n, pool) for n in numbers(claim["text"])):
        failed.append("number")
    if find_forbidden(claim["text"]):
        failed.append("forbidden")
    if PLACEHOLDER.search(claim["text"]):
        failed.append("placeholder")
    return failed


def text_ok(text: Optional[str]) -> bool:
    """근거를 달지 않는 문장(목표주가 comment)은 금지 표현·자리표시만 본다."""
    return bool(text) and not find_forbidden(text) and not PLACEHOLDER.search(text)


def mark_stale(claim: dict, evidence_by_id: dict[str, dict], as_of: str) -> None:
    """인용 근거가 모두 as_of 기준 180일보다 오래되면 실패가 아니라 문장 끝에 기준일을 붙인다."""
    dates = [evidence_by_id[i].get("date") for i in claim["evidence_ids"] if i in evidence_by_id]
    dates = [d for d in dates if d]
    cutoff = (date.fromisoformat(as_of) - timedelta(days=STALE_DAYS)).isoformat()
    if dates and max(dates) < cutoff:
        claim["text"] = f"{claim['text']} ({max(dates)} 기준)"
