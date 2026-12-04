"""트렌드 리포트 에이전트(Agent D) 진입점 (기획서 3장).

① get_agent_context(trend_report) + get_disclosure_data 조회 (as_of가 모든 조회의 상한)
② select_evidence  ③ compute_target_price_trend·pick_brokers  ④ generate_cards (LLM 1회)
⑤ verify_cards  ⑥ fill_card_gaps  ⑦ 실패한 주장 철회 → data_tier 카드 정책 → status
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from agents.trend_report import report_generator
from agents.trend_report.config import PROMPT_VERSION, SEARCH_QUERY
from agents.trend_report.evidence import public_evidence, select_evidence
from agents.trend_report.gap_fill import GAP_CHECKS, fill_card_gaps
from agents.trend_report.schemas import ClaimDraft, TrendReportRequest, TrendReportResult
from agents.trend_report.target_price import compute_target_price_trend, pick_brokers
from agents.trend_report.verify import CITATION_MARK, check_claim, mark_stale, text_ok
from contracts.envelope import ok, partial, response_meta
from core.errors import UpstreamUnavailableError
from crawling.config.clock import today_kst
from tools.registry import invoke

logger = logging.getLogger(__name__)

LOOKUP_FAILED = "트렌드 리포트 데이터를 불러오지 못했어요. 잠시 후 다시 시도해 주세요."
PARTIAL_MESSAGE = "일부 내용을 확인하지 못해 빼고 보여 드려요. 다시 시도하면 채워질 수 있어요."
CLAIM_CARDS = ("summary", "positive_factors", "risk_factors", "news_issue_cards")

# 기획서 7장. 여기 없는 카드는 숨긴다(빈 값). target_price_trend는 코드 값이라 늘 둔다
VISIBLE_CARDS: dict[Optional[str], set[str]] = {
    "news_only": {*CLAIM_CARDS, "macro_comment"},
    "disclosure_only": {*CLAIM_CARDS, "macro_comment"},
    "derived_only": {"summary", "risk_factors"},
}
ALL_CARDS = {*CLAIM_CARDS, "broker_differences", "macro_comment"}


class TrendReportAgent:
    def __init__(self, llm_client: Any = None) -> None:
        self.llm_client = llm_client

    async def run_trend_report(self, request: TrendReportRequest,
                               data_status: Optional[dict] = None) -> TrendReportResult:
        as_of = request.as_of_date or today_kst().isoformat()
        query = request.query or f"{request.company} {request.sector} {SEARCH_QUERY}"
        context, disclosures, failed = await fetch_context(request, query, as_of)
        tier = context.get("data_tier")
        visible = VISIBLE_CARDS.get(tier, ALL_CARDS)

        def result(status, cards, evidence, verification, failed_parts, model=None):
            dates = [e["date"] for e in evidence if e.get("date")]
            return TrendReportResult(
                status=status, ticker=request.ticker, company=request.company, as_of_date=as_of, data_tier=tier,
                cards=cards, evidence=public_evidence(evidence), data_status=data_status, verification=verification,
                meta=response_meta(max(dates) if dates else None, prompt_version=PROMPT_VERSION, model=model),
                failed_parts=failed_parts)

        target_trend = compute_target_price_trend(context.get("target_prices") or {})
        if tier == "macro_only":  # 종목 근거가 없음 → 봉투에서 rejected no_data
            return result("empty", _empty_cards(target_trend), [], _verification(0, 0, 0, {}), [])

        derived = await _derived(request.ticker, as_of) if tier == "derived_only" else None
        evidence = select_evidence(context, disclosures, target_trend, derived)
        if not evidence and failed:  # 근거 0개가 조회 실패 때문이면 "데이터 없음"이 아니라 503
            raise UpstreamUnavailableError(LOOKUP_FAILED)
        brokers = pick_brokers(context.get("target_prices") or {}, evidence, as_of) \
            if "broker_differences" in visible else []

        llm = await report_generator.generate_cards(request, evidence, target_trend, brokers, client=self.llm_client)
        cards = _build_cards(llm.output, target_trend, brokers, visible)
        verification, retracted_cards = await _verify_and_fill(cards, evidence, request.ticker, as_of)

        if not cards["summary"] and not cards["risk_factors"]:
            status, failed_parts = "empty", ["summary", "risk_factors"]
        else:
            failed_parts = sorted(retracted_cards | set(failed))
            status = "partial" if failed_parts else "ok"
        return result(status, cards, evidence, verification, failed_parts, model=llm.model)


def to_envelope(result: TrendReportResult) -> dict:
    """ok·partial 봉투. empty(요약·리스크 모두 철회)도 다시 시도할 수 있게 partial로 낸다.
    macro_only의 empty는 대안 종목이 필요해 호출하는 쪽(라우트)이 rejected no_data로 바꾼다."""
    data = result.to_dict()
    if result.status == "ok":
        return ok(data, result.meta)
    return partial(data, result.failed_parts, PARTIAL_MESSAGE, result.meta)


async def fetch_context(request: TrendReportRequest, query: str, as_of: str) -> tuple[dict, list[dict], list[str]]:
    """(묶음, 공시 목록, 실패한 조회 이름). 일부 조회 실패는 그 근거만 빠지고 로그·failed_parts에 남는다."""
    context, disclosure = await asyncio.gather(
        invoke("get_agent_context", {"ticker": request.ticker, "agent_type": "trend_report", "query": query,
                                     "intent": request.intent, "as_of": as_of}, caller="trend_report"),
        invoke("get_disclosure_data", {"ticker": request.ticker, "date_from": request.date_from,
                                       "date_to": request.date_to, "as_of": as_of}, caller="trend_report"),
    )
    if context.data is None:
        raise UpstreamUnavailableError(LOOKUP_FAILED)
    parts = {key: context.data.get(key) or {} for key in
             ("target_prices", "price_data", "macro_data", "report_documents", "news_documents")}
    parts["disclosures"] = disclosure.data or {"error": disclosure.error}
    failed = [key for key, part in parts.items() if part.get("error") or part.get("reason") == "search_unavailable"]
    if failed:
        logger.warning("트렌드 리포트 조회 일부 실패: %s %s", request.ticker, failed)
    return context.data, parts["disclosures"].get("disclosures") or [], failed


async def _derived(ticker: str, as_of: str) -> Optional[dict]:
    result = await invoke("get_derived_snapshot", {"ticker": ticker, "as_of": as_of}, caller="trend_report")
    if result.data is None or result.data.get("error"):
        logger.warning("트렌드 리포트 계산 근거 조회 실패: %s(%s)", ticker,
                       result.error or (result.data or {}).get("error"))
        return None
    return result.data


def _claim(card: str, no: int, draft: ClaimDraft) -> dict:
    return {"claim_id": f"{card}-{no}", "text": CITATION_MARK.sub("", draft.text).strip(),
            "claim_type": draft.claim_type, "evidence_ids": list(dict.fromkeys(draft.evidence_ids))}


def _empty_cards(target_trend: dict) -> dict:
    return {**{card: [] for card in CLAIM_CARDS}, "broker_differences": [], "target_price_trend": target_trend,
            "macro_comment": None}


def _build_cards(draft, target_trend: dict, brokers: list[dict], visible: set[str]) -> dict:
    cards = _empty_cards({**target_trend, "comment": draft.target_price_comment})
    for card in CLAIM_CARDS:
        if card in visible:
            cards[card] = [_claim(card, no, c) for no, c in enumerate(getattr(draft, card), 1)]
    if "macro_comment" in visible and draft.macro_comment:
        cards["macro_comment"] = _claim("macro_comment", 1, draft.macro_comment)
    views = {v.broker_key: v.view for v in draft.broker_views}
    cards["broker_differences"] = [
        {**{k: b[k] for k in ("broker", "opinion", "target_price", "published_at")},
         "view": _claim("broker_differences", no, views[b["broker_key"]])}
        for no, b in enumerate(brokers, 1) if b["broker_key"] in views]  # LLM이 안 쓴 증권사는 뺀다
    return cards


def _claims_of(cards: dict) -> list[tuple[str, dict]]:
    found = [(card, c) for card in CLAIM_CARDS for c in cards[card]]
    found += [("broker_differences", b["view"]) for b in cards["broker_differences"]]
    if cards["macro_comment"]:
        found.append(("macro_comment", cards["macro_comment"]))
    return found


async def _verify_and_fill(cards: dict, evidence: list[dict], ticker: str, as_of: str) -> tuple[dict, set[str]]:
    by_id = {e["evidence_id"]: e for e in evidence}
    claims = _claims_of(cards)
    failed_checks: dict[str, int] = {}
    failures: dict[str, list[str]] = {}
    for _, claim in claims:
        checks = check_claim(claim, by_id)
        for check in checks:
            failed_checks[check] = failed_checks.get(check, 0) + 1
        if checks:
            failures[claim["claim_id"]] = checks

    # 인용·숫자만 실패한 주장은 보완 근거를 찾는다. 금지 표현·자리표시는 근거로 고칠 수 없어 바로 철회
    gap_targets = [(card, c) for card, c in claims if failures.get(c["claim_id"]) and set(failures[c["claim_id"]]) <= GAP_CHECKS]
    filled = await fill_card_gaps(gap_targets, evidence, ticker, as_of) if gap_targets else set()
    retract = {cid for cid in failures if cid not in filled}
    if retract:
        logger.info("트렌드 리포트 검증 실패로 뺀 주장: %s %s", ticker, sorted(retract))

    by_id = {e["evidence_id"]: e for e in evidence}
    retracted_cards = set()
    for card in CLAIM_CARDS:
        kept = [c for c in cards[card] if c["claim_id"] not in retract]
        retracted_cards |= {card} if len(kept) < len(cards[card]) else set()
        cards[card] = kept
    kept_brokers = [b for b in cards["broker_differences"] if b["view"]["claim_id"] not in retract]
    retracted_cards |= {"broker_differences"} if len(kept_brokers) < len(cards["broker_differences"]) else set()
    cards["broker_differences"] = kept_brokers
    if cards["macro_comment"] and cards["macro_comment"]["claim_id"] in retract:
        cards["macro_comment"] = None
        retracted_cards.add("macro_comment")
    if not text_ok(cards["target_price_trend"]["comment"]):
        cards["target_price_trend"]["comment"] = None
    for _, claim in _claims_of(cards):
        mark_stale(claim, by_id, as_of)
    return _verification(len(claims), len(retract), len(filled), failed_checks), retracted_cards


def _verification(checked: int, retracted: int, gap_filled: int, failed_checks: dict) -> dict:
    return {"checked": checked, "retracted": retracted, "gap_filled": gap_filled, "failed_checks": failed_checks}
