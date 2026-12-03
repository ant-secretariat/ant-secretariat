"""InsightBoard 배지 (기획서 4장). 요약 값(summary.py)에서 코드가 만든다.

퍼센트는 value에 소수로 두고 label에서만 %로 보인다. 매크로는 방향만 보이고 좋고 나쁨은 붙이지 않는다.
"""
from __future__ import annotations

from typing import Optional

FLAT_RATE = 0.001  # 기간 변화율이 ±0.1% 안이면 보합
WORDS = {"up": "상승", "down": "하락", "flat": "보합"}


def _badge(type_: str, ticker: Optional[str], label: str, value=None, direction: Optional[str] = None,
           compared_from: Optional[str] = None, compared_to: Optional[str] = None) -> dict:
    return {"type": type_, "ticker": ticker, "label": label, "value": value, "direction": direction,
            "compared_from": compared_from, "compared_to": compared_to}


def _period(indicator: dict) -> str:
    _, month, day = indicator["date"][:10].split("-")
    return f"{int(month)}월 {int(day)}일" if indicator.get("frequency") == "daily" else f"{int(month)}월"


def compute_badges(feature: str, summary: dict) -> list[dict]:
    badges = []
    for c in summary.get("companies", []):
        if feature == "price":
            rate = c.get("change_rate")
            if rate is not None:
                direction = "flat" if abs(rate) < FLAT_RATE else "up" if rate > 0 else "down"
                badges.append(_badge("price_change", c["ticker"], f"{c['company']} {rate * 100:+.1f}%", rate, direction))
            if c.get("volatility"):
                badges.append(_badge("volatility_high", c["ticker"], c["volatility"]))
        elif c.get("count"):  # 공시 0건은 배지 없이 빈 칸(4.1)
            badges.append(_badge("disclosure_count", c["ticker"], f"공시 {c['count']}건", c["count"]))
    for ind in summary.get("indicators", []):
        if ind["direction"]:
            badges.append(_badge("macro_direction", None, f"{ind['name']} {WORDS[ind['direction']]} · {_period(ind)}",
                                 ind["latest"], ind["direction"], ind["base_date"], ind["date"]))
    return badges
