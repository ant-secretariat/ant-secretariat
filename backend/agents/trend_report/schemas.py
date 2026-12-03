from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from agents.debate_renewal.schemas import _Strict

ClaimType = Literal["numeric", "event", "opinion", "table"]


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


# LLM 출력 모양(기획서 3.2 TrendCardsDraft). claim_id·숫자·증권사 정보는 코드가 채운다
class ClaimDraft(_Strict):
    text: str
    claim_type: ClaimType
    evidence_ids: list[str]


class BrokerViewDraft(_Strict):
    broker_key: str
    view: ClaimDraft


class TrendCardsDraft(_Strict):
    summary: list[ClaimDraft]
    positive_factors: list[ClaimDraft]
    risk_factors: list[ClaimDraft]
    news_issue_cards: list[ClaimDraft]
    broker_views: list[BrokerViewDraft]
    target_price_comment: str
    macro_comment: Optional[ClaimDraft]


@dataclass
class TrendReportResult:
    status: Literal["ok", "partial", "empty"]
    ticker: str
    company: str
    as_of_date: str
    data_tier: Optional[str]
    cards: dict[str, Any]
    evidence: list[dict[str, Any]]
    data_status: Optional[dict[str, Any]]
    verification: dict[str, Any]
    meta: dict[str, Any]
    failed_parts: list[str] = field(default_factory=list)  # 봉투 partial_result payload. 결과 본문에는 넣지 않음

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "ticker": self.ticker,
            "company": self.company,
            "as_of_date": self.as_of_date,
            "data_tier": self.data_tier,
            "cards": self.cards,
            "evidence": self.evidence,
            "data_status": self.data_status,
            "verification": self.verification,
            "meta": self.meta,
        }
