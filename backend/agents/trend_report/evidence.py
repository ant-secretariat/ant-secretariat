"""근거 선택 `select_evidence` (기획서 3.1).

데이터 쪽이 종류당 약 15개를 넉넉히 주면, 여기서 문서당 2조각·관련도 상위·종류별 상한으로 줄이고
종류 안에서 최신순으로 놓는다. 정형 데이터(목표주가·시세·매크로)는 document_type="structured" 근거 1개씩이다.

근거 행의 `content`는 LLM 프롬프트와 숫자 대조에 쓰는 본문 일부다. 응답에서는 `public_evidence`가 뺀다.
"""
from __future__ import annotations

import json
from collections import Counter
from typing import Any

from agents.trend_report.config import EVIDENCE_CAPS, MAX_CHUNKS_PER_DOC, PREVIEW_CHARS, PROMPT_CHARS


def select_evidence(
    context: dict[str, Any],
    disclosures: list[dict[str, Any]],
    target_trend: dict[str, Any],
    derived: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for kind in ("report", "news"):
        results = (context.get(f"{kind}_documents") or {}).get("results") or []
        rows += [document_row(r) for r in _top_chunks(results, EVIDENCE_CAPS[kind])]
    # 공시는 get_disclosure_data가 최신순으로 준다(관련도 점수 없음)
    rows += [_disclosure_row(d) for d in disclosures[: EVIDENCE_CAPS["disclosure"]]]
    rows += _structured_rows(context, target_trend)
    if derived:
        rows.append(derived_row(derived))
    return number_rows(rows)


def number_rows(rows: list[dict], start: int = 1) -> list[dict]:
    return [{"evidence_id": f"S{no}", **row} for no, row in enumerate(rows, start)]


def public_evidence(evidence: list[dict]) -> list[dict]:
    return [{key: value for key, value in e.items() if key != "content"} for e in evidence]


def _top_chunks(results: list[dict], cap: int) -> list[dict]:
    """관련도(하이브리드 점수) 순으로 문서당 2조각까지 cap개를 고른 뒤 최신순으로 놓는다."""
    per_doc: Counter = Counter()
    chosen = []
    for result in sorted(results, key=lambda r: r.get("score") or 0, reverse=True):
        doc = result.get("doc_id") or result.get("report_id") or result["chunk_id"]
        if per_doc[doc] >= MAX_CHUNKS_PER_DOC:
            continue
        per_doc[doc] += 1
        chosen.append(result)
        if len(chosen) == cap:
            break
    return sorted(chosen, key=lambda r: r.get("date") or "", reverse=True)


def document_row(item: dict, evidence_source: str = "original") -> dict:
    content = item.get("content") or ""
    return {
        "chunk_id": item.get("chunk_id"),
        "doc_id": item.get("doc_id") or item.get("report_id"),
        "report_id": item.get("report_id"),
        "ticker": item.get("ticker"),
        "company": item.get("company"),
        "document_type": item.get("document_type"),
        "report_type": item.get("report_type"),
        "title": item.get("title"),
        "source": item.get("source"),
        "author_org": item.get("author_org"),
        "broker_key": item.get("broker_key"),
        "date": item.get("date"),
        "page_start": item.get("page_start"),
        "page_end": item.get("page_end"),
        "score": item.get("score"),
        "url": item.get("url"),
        "content_preview": content[:PREVIEW_CHARS],
        "content": content[:PROMPT_CHARS],
        "evidence_source": evidence_source,
    }


def _disclosure_row(item: dict) -> dict:
    chunk_ids = item.get("chunk_ids") or []
    summary = item.get("summary") or ""
    return {
        "chunk_id": chunk_ids[0] if chunk_ids else None,
        "doc_id": item.get("disclosure_id"),
        "document_type": "disclosure",
        "title": item.get("title"),
        "source": item.get("source"),
        "author_org": item.get("filer"),
        "date": item.get("date"),
        "url": item.get("url"),
        "content_preview": summary[:PREVIEW_CHARS],
        "content": summary[:PROMPT_CHARS],
        "evidence_source": "original",
    }


def _structured_rows(context: dict, target_trend: dict) -> list[dict]:
    ticker = context.get("ticker")
    rows = []
    records = (context.get("target_prices") or {}).get("records") or []
    if target_trend.get("broker_count") and records:
        latest = max(r["published_at"] for r in records)
        rows.append(_structured("target_price", ticker, latest, "증권사 목표주가(KIS 집계)", "KIS",
                                target_trend["display"]))

    price = (context.get("price_data") or {}).get("latest")
    if price and price.get("current_price") is not None:
        rows.append(_structured("price", ticker, price["price_date"], "주가", None,
                                f"종가 {price['current_price']:,}원 ({price['price_date']})"))

    latest_macro = []
    for indicator in (context.get("macro_data") or {}).get("indicators") or []:
        if indicator.get("records"):
            record = max(indicator["records"], key=lambda r: r["date"])
            latest_macro.append((record["date"], f"{indicator['indicator_name']} {record['value']}{indicator.get('unit') or ''} ({record['date']})"))
    if latest_macro:
        rows.append(_structured("macro", "macro", max(d for d, _ in latest_macro), "매크로 지표", None,
                                " · ".join(text for _, text in latest_macro)))
    return rows


def derived_row(snapshot: dict, evidence_source: str = "original") -> dict:
    """get_derived_snapshot 계산 근거(밸류에이션·주가·실적 추이·수급)를 정형 근거 하나로."""
    groups = {key: snapshot[key] for key in ("valuation", "price_trend", "fundamental_trend", "flow")
              if isinstance(snapshot.get(key), dict)}
    text = json.dumps(groups, ensure_ascii=False, default=str)
    return {**_structured("derived", snapshot.get("ticker"), snapshot.get("as_of"), "계산 근거(최근 3개월 실현 변동성 등)",
                          None, text), "evidence_source": evidence_source}


def _structured(kind: str, ticker: str | None, as_of: str | None, title: str, source: str | None, text: str) -> dict:
    # 목표주가 근거는 특정 리포트가 아니라 KIS 집계라 리포트 ID를 붙이지 않는다
    return {
        "chunk_id": f"structured:{kind}:{ticker}:{as_of}",
        "document_type": "structured",
        "title": title,
        "source": source,
        "date": as_of,
        "content_preview": text[:PREVIEW_CHARS],
        "content": text,
        "evidence_source": "original",
    }
