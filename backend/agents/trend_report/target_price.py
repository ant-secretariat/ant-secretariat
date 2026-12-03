"""목표주가 수준과 방향 (기획서 4.2). LLM은 comment만 쓰고 숫자는 여기서 정한다."""
from __future__ import annotations

from typing import Any

from agents.trend_report.config import DOWN_RATIO, MIN_CONSENSUS_BROKERS, UP_RATIO


def compute_target_price_trend(target_prices: dict[str, Any]) -> dict[str, Any]:
    """get_target_price_data 결과의 consensus(수준)와 revisions(방향)로 카드 값을 만든다.

    방향은 같은 증권사의 직전 → 최신 개정만 센다. 평균 차이는 증권사 구성이 바뀌어도 움직여서 쓰지 않는다.
    revisions가 null(조회 실패)이면 개정 수도 null이다(0으로 두면 "개정 없음"으로 읽힘).
    """
    consensus = target_prices.get("consensus") or {}
    revisions = target_prices.get("revisions")
    broker_count = consensus.get("broker_count") or 0
    up = revisions["up"] if revisions else None
    down = revisions["down"] if revisions else None

    if broker_count < MIN_CONSENSUS_BROKERS or revisions is None:
        direction = "근거 부족"
    elif up + down == 0:
        direction = "유지"
    else:
        ratio = up / (up + down)
        direction = "상향" if ratio >= UP_RATIO else "하향" if ratio <= DOWN_RATIO else "혼조"

    return {
        "direction": direction,
        "avg_target_price": consensus.get("avg_target_price"),
        "min_target_price": consensus.get("min_target_price"),
        "max_target_price": consensus.get("max_target_price"),
        "broker_count": broker_count,
        "revision_up": up,
        "revision_down": down,
        "revision_unchanged": revisions["unchanged"] if revisions else None,
        "display": _display(revisions, consensus.get("avg_target_price")),
    }


def _display(revisions: dict | None, avg: int | None) -> str | None:
    """화면 문구: "최근 3개월 목표가 상향 5곳 · 하향 1곳 · 평균 95,000원"."""
    parts = []
    if revisions:
        parts.append(f"최근 {revisions['window_days'] // 30}개월 목표가 상향 {revisions['up']}곳")
        parts.append(f"하향 {revisions['down']}곳")
    if avg is not None:
        parts.append(f"평균 {avg:,}원")
    return " · ".join(parts) or None
