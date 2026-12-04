"""근거 부족 보완 `fill_card_gaps` (기획서 5.2, MVP: S1~S3). LLM 없음.

citation·number로 실패한 주장만 대상이다. 같은 입력은 같은 결과라 실패할 때마다 입력을 바꾼다.
S1 기간 확대(리포트 30 → 90 → 180일) → S2 유형 전환(뉴스 → 공시) → S3 도구 전환(table: 리포트 표 조각,
numeric: get_derived_snapshot). 예산은 카드당 2회·전체 3초이고 먼저 소진되는 쪽에서 멈춘다.
보완된 주장은 다시 생성하지 않고 인용·숫자 검사만 다시 한다(L2는 MVP 밖).
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, timedelta
from typing import Any

from agents.trend_report.config import GAP_FILL_CARD_BUDGET, GAP_FILL_TOTAL_SECONDS, GAP_FILL_WINDOWS
from agents.trend_report.evidence import derived_row, document_row, number_rows
from agents.trend_report.verify import check_claim
from tools.registry import invoke

logger = logging.getLogger(__name__)

GAP_CHECKS = {"citation", "number"}


def _steps(claim: dict, ticker: str, as_of: str) -> list[tuple[str, dict]]:
    search = {"query": claim["text"], "ticker": ticker, "as_of": as_of, "top_k": 3}
    day = date.fromisoformat(as_of)
    steps = [("search_documents", {**search, "document_type": "report",
                                   "date_from": (day - timedelta(days=d)).isoformat()}) for d in GAP_FILL_WINDOWS]
    steps += [("search_documents", {**search, "document_type": kind}) for kind in ("news", "disclosure")]
    if claim["claim_type"] == "table":
        steps.append(("search_documents", {**search, "document_type": "report", "chunk_type": "table"}))
    elif claim["claim_type"] == "numeric":
        steps.append(("get_derived_snapshot", {"ticker": ticker, "as_of": as_of}))
    return steps


async def fill_card_gaps(failures: list[tuple[str, dict]], evidence: list[dict], ticker: str, as_of: str) -> set[str]:
    """(카드, 주장) 목록을 보완한다. 통과한 주장의 claim_id 집합을 돌려주고, evidence에 새 근거를 덧붙인다."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + GAP_FILL_TOTAL_SECONDS
    budget = {card: GAP_FILL_CARD_BUDGET for card, _ in failures}
    tried: set[str] = set()
    by_chunk = {e["chunk_id"]: e for e in evidence if e.get("chunk_id")}

    def attach(rows: list[dict], claim: dict) -> tuple[bool, bool]:
        """(새 청크가 있었나, 주장에 근거가 붙었나)."""
        new = changed = False
        for row in rows:
            existing = by_chunk.get(row["chunk_id"])
            if existing is None:
                existing = number_rows([row], start=len(evidence) + 1)[0]
                evidence.append(existing)
                by_chunk[row["chunk_id"]] = existing
                new = True
            if existing["evidence_id"] not in claim["evidence_ids"]:
                claim["evidence_ids"].append(existing["evidence_id"])
                changed = True
        return new, changed

    async def fill(card: str, claim: dict) -> bool:
        # 없는 근거 ID는 떼고 시작한다(인용 검사가 다시 실패하지 않게)
        claim["evidence_ids"] = [i for i in claim["evidence_ids"] if any(e["evidence_id"] == i for e in evidence)]
        empty_streak = 0
        for name, args in _steps(claim, ticker, as_of):
            if budget[card] <= 0 or loop.time() >= deadline or empty_streak >= 2:
                return False
            key = json.dumps([name, args], sort_keys=True, ensure_ascii=False)
            if key in tried:
                continue
            tried.add(key)
            budget[card] -= 1
            result = await invoke(name, args, caller="trend_report")
            new, changed = attach(_rows(name, result.data), claim)
            empty_streak = 0 if new else empty_streak + 1
            if not changed:
                continue
            by_id = {e["evidence_id"]: e for e in evidence}
            if not GAP_CHECKS & set(check_claim(claim, by_id)):
                return True
        return False

    results = await asyncio.gather(*(fill(card, claim) for card, claim in failures))
    filled = {claim["claim_id"] for (_, claim), ok in zip(failures, results) if ok}
    logger.info("트렌드 리포트 보완: %s 대상 %d 통과 %d", ticker, len(failures), len(filled))
    return filled


def _rows(name: str, data: Any) -> list[dict]:
    if not data or data.get("error"):
        return []
    if name == "get_derived_snapshot":
        return [derived_row(data, evidence_source="gap_fill")]
    return [document_row(r, evidence_source="gap_fill") for r in data.get("results") or []]
