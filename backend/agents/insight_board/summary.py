"""코멘트 입력 요약 (기획서 5.1). LLM에는 원본 시계열 대신 코드가 계산한 이 값만 넘긴다.

배지(badges.py)도 같은 요약에서 만든다. 화면 숫자와 코멘트 숫자의 출처가 하나가 된다.
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

VOLATILITY_LABEL = "최근 1개월 변동성 상위 20%"  # 기준값이 핵심 종목 volatility_1m의 상위 20% 값이다


def _price(item: dict, snapshot: Optional[dict]) -> dict:
    prices = [p for p in item["data"]["prices"] if p.get("close") is not None]  # 최신 날짜부터
    entry = {"ticker": item["ticker"], "company": item["company"]}
    if not prices:
        return entry
    high = max(prices, key=lambda p: p["close"])
    low = min(prices, key=lambda p: p["close"])
    first, last = prices[-1]["close"], prices[0]["close"]
    trend = (snapshot or {}).get("price_trend") or {}
    vol, threshold = trend.get("volatility_1m"), trend.get("volatility_1m_market_threshold")
    return {**entry,
            "change_rate": round(last / first - 1, 4) if len(prices) > 1 and first else None,
            "last_close": last, "last_date": prices[0]["price_date"],
            "high": {"close": high["close"], "date": high["price_date"]},
            "low": {"close": low["close"], "date": low["price_date"]},
            "volatility": VOLATILITY_LABEL if vol is not None and threshold is not None and vol >= threshold else None}


def _disclosure(item: dict) -> dict:
    rows = item["data"]["disclosures"]  # 최신순
    return {"ticker": item["ticker"], "company": item["company"], "count": len(rows),
            "by_type": dict(Counter(d.get("disclosure_type") or "기타" for d in rows)),
            "latest_titles": [d["title"] for d in rows[:3]]}


def _indicator(indicator: dict) -> dict:
    records = indicator["records"]  # 최신 날짜부터
    latest = records[0]["value"]
    previous = records[1]["value"] if len(records) > 1 else None
    direction = None
    if latest is not None and previous is not None:
        direction = "up" if latest > previous else "down" if latest < previous else "flat"
    return {"name": indicator.get("indicator_name") or indicator["indicator_id"], "unit": indicator.get("unit"),
            "frequency": indicator.get("frequency"), "latest": latest, "previous": previous,
            "direction": direction, "date": records[0]["date"]}


def summarize_for_comment(feature: str, items: list[dict], snapshots: dict[str, dict]) -> dict:
    ok = [i for i in items if i["status"] == "ok"]
    # empty 종목은 이름만 알린다. 코멘트가 없는 숫자를 만들지 않게(5.1)
    summary: dict = {"feature": feature, "no_data": [i["company"] for i in items if i["status"] == "empty"]}
    if feature == "price":
        summary["companies"] = [_price(i, snapshots.get(i["ticker"])) for i in ok]
    elif feature == "disclosure":
        summary["companies"] = [_disclosure(i) for i in ok]
    else:
        summary["indicators"] = [_indicator(ind) for i in ok for ind in i["data"]["indicators"] if ind.get("records")]
    return summary
