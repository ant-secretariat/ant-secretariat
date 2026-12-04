"""인사이트보드 데이터 조회 (기획서 3장 ①②).

데이터 함수는 도구 레지스트리 invoke로 부르고, 항목마다 ok·empty·error를 판정한다.
실패는 ToolResult.error(함수의 error 필드)와 예외 둘 다로 본다. 행이 0개면 실패가 아니라 empty다.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta
from typing import Optional

from tools.registry import invoke

CALLER = "insight_board"
FUNCTIONS = {"price": "get_price_data", "disclosure": "get_disclosure_data", "macro": "get_macro_data"}
ROWS = {"price": "prices", "disclosure": "disclosures", "macro": "indicators"}
# 매크로는 기간 시작보다 이만큼 앞부터 읽는다. 월간 지표의 기간 시작 시점 값·직전 달 값을 덮고,
# 전체 이력(지표 10개 약 3만 행, 4–5초)을 읽지 않게 한다. 토론 묶음(get_agent_context MACRO_LOOKBACK_DAYS)과 같은 값
MACRO_LOOKBACK_DAYS = 430


def _item(ticker: str, company: str, feature: str, result) -> dict:
    failed = isinstance(result, BaseException) or result.error
    if failed:
        error = type(result).__name__ if isinstance(result, BaseException) else result.error
        return {"ticker": ticker, "company": company, "status": "error", "data": None, "error": error}
    rows = (result.data or {}).get(ROWS[feature]) or []
    return {"ticker": ticker, "company": company, "status": "ok" if rows else "empty", "data": result.data,
            "error": None}


async def fetch_items(feature: str, companies: list[dict], date_from: Optional[str], date_to: Optional[str],
                      as_of: str) -> tuple[list[dict], dict[str, dict]]:
    """(항목들, 종목별 계산 근거 묶음). 계산 근거는 시세의 변동성 배지에만 쓰고, 실패한 종목은 빠진다."""
    period = {"date_from": date_from, "date_to": date_to, "as_of": as_of}
    if feature == "macro":  # 종목과 무관해 한 번만 부르고, 계약상 ticker가 필수라 "macro"로 둔다
        # date_from을 그대로 넘기지 않는다: 월간 지표는 날짜가 그 달 1일이고 발표가 늦어, 짧은 기간이면 값이 0~1개라
        # 방향 배지가 안 나온다. 기간 시작보다 MACRO_LOOKBACK_DAYS 앞부터 읽어 시작 시점 값·직전 값을 덮는다
        start = date.fromisoformat(date_from or date_to or as_of)
        macro_period = {"date_from": (start - timedelta(days=MACRO_LOOKBACK_DAYS)).isoformat(),
                        "date_to": date_to, "as_of": as_of}
        (result,) = await asyncio.gather(invoke(FUNCTIONS[feature], macro_period, caller=CALLER),
                                         return_exceptions=True)
        return [_item("macro", "매크로 지표", feature, result)], {}

    calls = [invoke(FUNCTIONS[feature], {"ticker": c["ticker"], **period}, caller=CALLER) for c in companies]
    if feature == "price":
        calls += [invoke("get_derived_snapshot", {"ticker": c["ticker"], "as_of": as_of}, caller=CALLER)
                  for c in companies]
    results = await asyncio.gather(*calls, return_exceptions=True)
    items = [_item(c["ticker"], c["company"], feature, r) for c, r in zip(companies, results)]
    snapshots = {c["ticker"]: r.data for c, r in zip(companies, results[len(companies):])
                 if not isinstance(r, BaseException) and not r.error and r.data}
    return items, snapshots
