"""코멘트 입력 요약 (기획서 5.1). LLM에는 원본 시계열 대신 코드가 계산한 이 값만 넘긴다.

배지(badges.py)도 같은 요약에서 만든다. 화면 숫자와 코멘트 숫자의 출처가 하나가 된다.
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

VOLATILITY_LABEL = "최근 1개월 변동성 상위 20%"  # 기준값이 핵심 종목 volatility_1m의 상위 20% 값이다
# 공시 분류 코드(data-pipeline disclosure_chunks_loader.CATEGORY_RULES) → 한글. LLM 코멘트에 영어 코드가 섞이지 않게
DISCLOSURE_TYPE_NAMES = {"earnings": "실적", "contract": "공급계약", "shareholder_return": "주주환원",
                         "capital": "증자·사채 발행", "investment": "투자·인수합병", "risk": "위험 관련", "other": "기타"}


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
            "by_type": dict(Counter(DISCLOSURE_TYPE_NAMES.get(d.get("disclosure_type"), "기타") for d in rows)),
            "latest_titles": [d["title"] for d in rows[:3]]}


def _indicator(indicator: dict, date_from: Optional[str]) -> dict:
    """기간 시작 시점 값(date_from 이전 최신, 이력보다 이르면 가장 오래된 값) vs 기간 끝 값.
    시작과 끝이 같은 값이거나 기간이 없으면 직전값과 비교한다(월간 지표 발표 지연)."""
    records = indicator["records"]  # 최신 날짜부터, date_to 이전만
    end = records[0]
    base = None
    if date_from:
        base = next((r for r in records if r["date"][:10] <= date_from), records[-1])
    if base is None or base is end:
        base = records[1] if len(records) > 1 else None
    latest, base_value = end["value"], base["value"] if base else None
    direction = None
    if latest is not None and base_value is not None:
        direction = "up" if latest > base_value else "down" if latest < base_value else "flat"
    return {"name": indicator.get("indicator_name") or indicator["indicator_id"], "unit": indicator.get("unit"),
            "frequency": indicator.get("frequency"), "latest": latest, "base": base_value,
            "direction": direction, "date": end["date"], "base_date": base["date"] if base else None}


def summarize_for_comment(feature: str, items: list[dict], snapshots: dict[str, dict],
                          date_from: Optional[str] = None) -> dict:
    ok = [i for i in items if i["status"] == "ok"]
    # empty 종목은 이름만 알린다. 코멘트가 없는 숫자를 만들지 않게(5.1)
    summary: dict = {"feature": feature, "no_data": [i["company"] for i in items if i["status"] == "empty"]}
    if feature == "price":
        summary["companies"] = [_price(i, snapshots.get(i["ticker"])) for i in ok]
    elif feature == "disclosure":
        summary["companies"] = [_disclosure(i) for i in ok]
    else:
        summary["indicators"] = [_indicator(ind, date_from) for i in ok for ind in i["data"]["indicators"] if ind.get("records")]
    return summary
