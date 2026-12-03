"""InsightBoard 에이전트(Agent E) 진입점 (기획서 3장).

① 조회 → ② 종목별 판정 → ③ 배지 → ④ 요약 → ⑤ 코멘트 → ⑥ 검증 → ⑦ 봉투.
한 종목이 실패해도 나머지는 보여 주고(partial), 모든 종목이 실패할 때만 503이다. empty는 실패가 아니다.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from agents.insight_board.badges import compute_badges
from agents.insight_board.comment_generator import generate_comment, verify_comment
from agents.insight_board.config import InsightBoardFeature
from agents.insight_board.data_client import fetch_items
from agents.insight_board.summary import summarize_for_comment
from contracts.envelope import ok, partial, response_meta
from core.errors import UpstreamUnavailableError
from crawling.config.clock import today_kst

logger = logging.getLogger(__name__)


def _latest_date(feature: str, data: dict) -> str:
    if feature == "price":
        return data["prices"][0]["price_date"]
    if feature == "disclosure":
        return data["disclosures"][0]["date"][:10]
    return max(ind["records"][0]["date"] for ind in data["indicators"] if ind.get("records"))


def _data_as_of(feature: str, items: list[dict]) -> Optional[str]:
    """성공한 항목의 최신 데이터 날짜 중 가장 이른 날. 종목마다 기준일이 다르면 보수적으로(3장)."""
    dates = [_latest_date(feature, i["data"]) for i in items if i["status"] == "ok"]
    return min(dates) if dates else None


async def _comment(summary: dict, has_data: bool) -> str:
    if not has_data:  # 보여 줄 숫자가 없으면 LLM을 부르지 않는다
        return ""
    try:
        text = await asyncio.to_thread(generate_comment, summary)
    except Exception as exc:  # 코멘트는 부가 정보라 요청을 실패시키지 않는다(5.2)
        logger.warning("인사이트보드 코멘트 생성 실패: %s", type(exc).__name__)
        return ""
    if verify_comment(text, summary):
        return text
    logger.info("인사이트보드 코멘트 검증 실패로 뺌")
    return ""


async def run_insight_board(companies: list[dict], feature: InsightBoardFeature, date_from: Optional[str] = None,
                            date_to: Optional[str] = None, as_of: Optional[str] = None) -> dict:
    """companies는 관문1이 확정한 종목(ticker·company). 반환은 InsightBoardEnvelope(ok 또는 partial)."""
    items, snapshots = await fetch_items(feature, companies, date_from, date_to, as_of or today_kst().isoformat())
    failed = [i["ticker"] for i in items if i["status"] == "error"]
    if len(failed) == len(items):
        raise UpstreamUnavailableError("데이터를 불러오지 못했어요. 잠시 후 다시 시도해 주세요.")

    summary = summarize_for_comment(feature, items, snapshots, date_from)
    text = await _comment(summary, any(i["status"] == "ok" for i in items))
    meta = response_meta(_data_as_of(feature, items))
    result = {"status": "partial" if failed else "ok", "feature": feature, "items": items,
              "badges": compute_badges(feature, summary), "comment": {"text": text, "verified": bool(text)},
              "meta": meta}
    if failed:
        return partial(result, failed, "일부 종목을 불러오지 못했어요. 다시 시도해 주세요.", meta)
    return ok(result, meta)
