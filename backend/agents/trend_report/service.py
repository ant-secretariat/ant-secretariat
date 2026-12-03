"""트렌드 리포트 에이전트(Agent D) 진입점.

① get_agent_context(trend_report) + get_disclosure_data를 도구 레지스트리로 조회 (as_of가 모든 조회의 상한)
② select_evidence  ③ compute_target_price_trend  ④ generate_cards (LLM 1회)
검증·보완(⑤⑥)과 봉투(⑦)는 PR-10에서 붙인다.
"""
from __future__ import annotations

import asyncio
import logging

from agents.trend_report.config import SEARCH_QUERY
from agents.trend_report.evidence import select_evidence
from agents.trend_report.report_generator import ReportGenerator
from agents.trend_report.schemas import TrendReportRequest, TrendReportResult
from agents.trend_report.target_price import compute_target_price_trend
from core.errors import UpstreamUnavailableError
from crawling.config.clock import today_kst
from tools.registry import invoke

logger = logging.getLogger(__name__)


class TrendReportAgent:
    def __init__(self, generator: ReportGenerator | None = None) -> None:
        self.generator = generator

    async def run_trend_report(self, request: TrendReportRequest) -> TrendReportResult:
        as_of = request.as_of_date or today_kst().isoformat()
        query = request.query or f"{request.company} {request.sector} {SEARCH_QUERY}"
        context, disclosures, failed = await fetch_context(request, query, as_of)

        target_trend = compute_target_price_trend(context.get("target_prices") or {})
        evidence = select_evidence(context, disclosures, target_trend)
        if not evidence and failed:  # 근거 0개가 조회 실패 때문이면 "데이터 없음"이 아니라 503
            raise UpstreamUnavailableError("트렌드 리포트 데이터를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")
        generator = self.generator or ReportGenerator()
        cards = await asyncio.to_thread(generator.generate_cards, request, evidence, target_trend)
        # 목표주가 숫자·방향은 코드 값만 쓰고, LLM에서는 comment만 받는다
        cards["target_price_trend"] = {**target_trend, "comment": (cards.get("target_price_trend") or {}).get("comment")}

        counts = {kind: sum(e["document_type"] == kind for e in evidence) for kind in ("report", "news", "disclosure")}
        return TrendReportResult(
            ticker=request.ticker,
            company=request.company,
            as_of_date=as_of,
            cards=cards,
            evidence=evidence,
            data_status={"data_tier": context.get("data_tier"), "evidence_counts": counts,
                         "consensus_brokers": target_trend["broker_count"]},
        )


async def fetch_context(request: TrendReportRequest, query: str, as_of: str) -> tuple[dict, list[dict], list[str]]:
    """(묶음, 공시 목록, 실패한 조회 이름). 일부 조회 실패는 그 근거만 빠지고 로그에 남는다."""
    context, disclosure = await asyncio.gather(
        invoke("get_agent_context", {"ticker": request.ticker, "agent_type": "trend_report", "query": query,
                                     "intent": request.intent, "as_of": as_of}, caller="trend_report"),
        invoke("get_disclosure_data", {"ticker": request.ticker, "date_from": request.date_from,
                                       "date_to": request.date_to, "as_of": as_of}, caller="trend_report"),
    )
    if context.data is None:
        raise UpstreamUnavailableError("트렌드 리포트 데이터를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")
    # 실패 칸 표시(partial)는 PR-10 봉투에서 붙인다
    parts = {key: context.data.get(key) or {} for key in
             ("target_prices", "price_data", "macro_data", "report_documents", "news_documents")}
    parts["disclosures"] = disclosure.data or {"error": disclosure.error}
    failed = [key for key, part in parts.items() if part.get("error") or part.get("reason") == "search_unavailable"]
    if failed:
        logger.warning("트렌드 리포트 조회 일부 실패: %s %s", request.ticker, failed)
    return context.data, parts["disclosures"].get("disclosures") or [], failed
