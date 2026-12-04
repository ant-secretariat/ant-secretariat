"""목표주가 수준·방향(기획서 4.2)과 증권사 시각차 대상 고르기(4.3). LLM은 comment·view만 쓴다."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from agents.trend_report.config import DOWN_RATIO, MIN_CONSENSUS_BROKERS, UP_RATIO

CONSENSUS_WINDOW_DAYS = 180  # get_target_price_data consensus와 같은 창(ADR 0010)


def compute_target_price_trend(target_prices: dict[str, Any]) -> dict[str, Any]:
    """get_target_price_data 결과의 consensus(수준)와 revisions(방향)로 계약 TargetPriceTrend를 만든다.

    방향은 같은 증권사의 직전 → 최신 개정만 센다. 평균 차이는 증권사 구성이 바뀌어도 움직여서 쓰지 않는다.
    revisions 조회가 실패하면 revisions는 null이다(0으로 두면 "개정 없음"으로 읽힘).
    """
    consensus = target_prices.get("consensus") or {}
    raw = target_prices.get("revisions")
    broker_count = consensus.get("broker_count") or 0
    revisions = {key: raw[key] for key in ("window_days", "up", "down", "unchanged")} if raw else None

    if broker_count < MIN_CONSENSUS_BROKERS or revisions is None:
        direction = "근거 부족"
    elif revisions["up"] + revisions["down"] == 0:
        direction = "유지"
    else:
        ratio = revisions["up"] / (revisions["up"] + revisions["down"])
        direction = "상향" if ratio >= UP_RATIO else "하향" if ratio <= DOWN_RATIO else "혼조"

    return {
        "direction": direction,
        "avg_target_price": consensus.get("avg_target_price"),
        "min_target_price": consensus.get("min_target_price"),
        "max_target_price": consensus.get("max_target_price"),
        "broker_count": broker_count,
        "revisions": revisions,
        "display": _display(revisions, consensus.get("avg_target_price")),
        "comment": None,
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


def pick_brokers(target_prices: dict[str, Any], evidence: list[dict], as_of: str) -> list[dict]:
    """컨센서스 평균에서 가장 먼 증권사 위·아래 1곳씩. 그 증권사 리포트가 근거에 있을 때만(broker_key로 매칭)."""
    avg = (target_prices.get("consensus") or {}).get("avg_target_price")
    if avg is None:
        return []
    cutoff = (date.fromisoformat(as_of) - timedelta(days=CONSENSUS_WINDOW_DAYS)).isoformat()
    latest: dict[str, dict] = {}
    for record in target_prices.get("records") or []:
        key = record.get("broker_key") or record["mbcr_name"]
        if key not in latest or record["published_at"] > latest[key]["published_at"]:
            latest[key] = record
    with_reports = {e.get("broker_key") for e in evidence if e["document_type"] == "report" and e.get("broker_key")}
    candidates = [(key, r) for key, r in latest.items()
                  if key in with_reports and r["target_price_adjusted"] is not None and r["published_at"] >= cutoff]
    picked = []
    above = [c for c in candidates if c[1]["target_price_adjusted"] > avg]
    below = [c for c in candidates if c[1]["target_price_adjusted"] < avg]
    if above:
        picked.append(max(above, key=lambda c: c[1]["target_price_adjusted"]))
    if below:
        picked.append(min(below, key=lambda c: c[1]["target_price_adjusted"]))
    return [{"broker": r["mbcr_name"], "broker_key": key, "opinion": r.get("opinion_norm"),
             "target_price": round(r["target_price_adjusted"]), "published_at": r["published_at"]}
            for key, r in picked]
