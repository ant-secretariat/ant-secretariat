"""경로별 실행 조건 (오케스트레이터 기획서 5.3). 조건은 표로 선언하고 판정 함수 하나가 모든 경로를 처리한다.

각 행의 소유자는 그 에이전트 기획서("실행 조건" 절)다. 바꿀 때는 기획서와 이 표를 같은 PR에서 고친다.
토론은 precheck가 아젠다별로 판정하므로 이 표에 없다(종목 커버 판정만 거친다).
"""
from __future__ import annotations

from typing import Literal, Optional

Coverage = Literal["unavailable", "uncovered", "no_data", "ok"]

ROUTE_REQUIREMENTS: dict[tuple[str, Optional[str]], dict] = {
    ("insight_board", "price"): {"requires_any": ["price"]},
    ("insight_board", "disclosure"): {"requires_any": []},  # 0건도 거절 안 함, 빈 칸으로 (#70)
    ("insight_board", "macro"): {"requires_any": []},       # 종목 데이터 불필요
    ("trend_report", None): {"requires_any": ["report", "news", "disclosure", "derived"]},
    ("debate", None): {"requires_any": []},                 # 아젠다별 판정은 precheck
}
# macro는 종목과 상관없는 시장 지표 수라 T0 종목에도 늘 있다. 미커버 판정에서 뺀다(#68)
MARKET_SOURCES = frozenset({"macro"})


def _count(data_status: dict, source: str) -> int:
    return ((data_status.get("sources") or {}).get(source) or {}).get("count") or 0


def check_coverage(data_status: Optional[dict], requirement: dict, *, is_preferred: bool = False) -> Coverage:
    if not data_status or data_status.get("error"):
        return "unavailable"
    company_sources = [s for s in (data_status.get("sources") or {}) if s not in MARKET_SOURCES]
    if is_preferred or not any(_count(data_status, s) for s in company_sources):
        return "uncovered"
    wanted = requirement["requires_any"]
    if wanted and not any(_count(data_status, s) for s in wanted):
        return "no_data"
    return "ok"
