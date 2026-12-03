from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TrendReportRequest:
    ticker: str
    company: str
    sector: str = ""
    query: str | None = None
    intent: str | None = None          # 아젠다 ID(AgendaId) 하나. 버튼 경로는 보통 None
    date_from: str | None = None
    date_to: str | None = None
    as_of_date: str | None = None      # 모든 조회의 상한. 없으면 오늘(KST)


@dataclass
class TrendReportResult:
    ticker: str
    company: str
    as_of_date: str
    cards: dict[str, Any]
    evidence: list[dict[str, Any]]
    data_status: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "company": self.company,
            "as_of_date": self.as_of_date,
            "cards": self.cards,
            "evidence": self.evidence,
            "data_status": self.data_status,
        }
