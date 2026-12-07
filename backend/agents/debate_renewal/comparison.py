"""2종목 비교 모드 보조 규칙 (기획서 v3.0 D3, #127 5–8번 확정).

실행 흐름(종목별 Bull→Bear 병렬, 비교 Judge)과는 분리된 순수 함수만 둔다. 흐름 연결은 #127 1–4·9–11번이 정해진 뒤.

- `evidence_as_of`: 한 종목·한 축의 근거 기준일(`Comparison.as_of_dates` 값). #127 5번
- `as_of_gap_warning`: 두 종목 기준일 차이가 임계값(30일)을 넘는지. #127 6번
- `query_for`: 대칭 검색에 넣을 질문(상대 종목 표기를 지움, 별칭 목록 #185 포함). #127 7번
- `financial_basis_differs` / `BASIS_MISMATCH_NOTE`: 두 종목 재무 기준(연결·별도, 기준 분기)이 다른지와 Judge 입력 한 줄. #127 8번
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Mapping, Optional, Sequence, Union

from processing.functions.get_metric import DAILY_METRIC_IDS  # 매일 갱신되는 지표(#143, 데이터 쪽 상수)

AS_OF_GAP_DAYS = 30  # #127 6번. 비교셋에서 격차 분포를 받아 조정
# 기준일을 셀 블록: 재무(공시 접수일)·목표가·공시. 두 종목이 같은 블록(macro·index·sensitivities)과
# 매일 갱신되는 계산 근거 블록(valuation·price_trend·flow)은 뺀다(#127 5번)
AS_OF_BLOCKS = frozenset({"financials", "target_price", "disclosures"})
BASIS_MISMATCH_NOTE = "이 축은 두 종목 재무 기준이 달라 수치를 직접 비교하지 않는다"
_FS_LABELS = {"CFS": "연결", "OFS": "별도", "연결": "연결", "별도": "별도"}


def evidence_as_of(rows: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """Bull·Bear에 넘긴 근거 행(`from_bundle(...).rows`) 중 기준일을 셀 근거의 가장 최근 날짜. 없으면 None.

    문서는 `date`, 지표·블록은 근거 ID(`metric:{종목}:{지표}:{날짜}`, `block:{종목}:{블록}:{날짜}`)로 종류를 가린다.
    """
    dates = []
    for row in rows:
        day = (row.get("date") or "")[:10]
        if not day:
            continue
        if row.get("document_type") != "structured":
            dates.append(day)
            continue
        parts = (row.get("chunk_id") or "").split(":")
        kind, name = (parts[0], parts[2]) if len(parts) >= 3 else ("", "")
        if (kind == "metric" and name not in DAILY_METRIC_IDS) or (kind == "block" and name in AS_OF_BLOCKS):
            dates.append(day)
    return max(dates) if dates else None


def as_of_gap_warning(as_of_dates: Mapping[str, Optional[str]], threshold_days: int = AS_OF_GAP_DAYS) -> bool:
    """두 종목 기준일 차이가 임계값을 넘으면 True. 한쪽이라도 None이면 격차를 계산하지 않는다(False)."""
    days = list(as_of_dates.values())
    if len(days) != 2 or any(d is None for d in days):
        return False
    a, b = (date.fromisoformat(d[:10]) for d in days)
    return abs((a - b).days) > threshold_days


def query_for(query: str, own_ticker: str, mentions: Union[Mapping[str, Any], Sequence[Mapping[str, Any]]],
              aliases: Optional[Mapping[str, Sequence[str]]] = None) -> str:
    """대칭 검색 질문: 상대 종목 표기를 질문에서 모두 지운다. 자기 종목 이름은 남긴다(#127 7번).

    - `mentions`: `extract_company_mentions(query)` 결과(`{"mentions": [...]}`) 또는 그 목록. 종목을 못 정한 표기(ticker 없음)는 남긴다.
    - `aliases`: 종목코드 → 표기 목록(`get_company_aliases`, #185). 질문에 다른 표기로 또 나와도("하이닉스… SK하이닉스") 지운다.
    - 대소문자·띄어쓰기는 무시하고 맞춘다("SK 하이닉스", "hynix").
    - 위치마다 두 종목 표기를 합친 목록에서 가장 긴 것을 고른다. 자기 표기 안에 상대 표기가 들어 있으면(자기 카카오뱅크,
      상대 카카오) 자기 표기가 먼저 맞아 지워지지 않는다.
    """
    if isinstance(mentions, Mapping):
        mentions = mentions.get("mentions") or []
    named = {_norm(m["mention"]): m["ticker"] != own_ticker for m in mentions if m.get("mention") and m.get("ticker")}
    for ticker, names in (aliases or {}).items():
        for name in names:
            if _norm(name):
                named.setdefault(_norm(name), ticker != own_ticker)
    ordered = sorted(named, key=len, reverse=True)
    out, i = [], 0
    while i < len(query):
        hit = next(((t, end) for t in ordered if (end := _match_at(query, i, t)) is not None), None)
        if hit is None:
            out.append(query[i])
            i += 1
            continue
        term, end = hit
        out.append(" " if named[term] else query[i:end])  # 상대 표기는 지우고 자기 표기는 남긴다
        i = end
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def _match_at(query: str, i: int, term: str) -> Optional[int]:
    """query[i:]가 정규화한 표기 term으로 시작하면 끝 위치. 표기 글자 사이의 공백·대소문자는 무시한다."""
    if query[i].isspace():
        return None
    j = i
    for k, ch in enumerate(term):
        while k and j < len(query) and query[j].isspace():
            j += 1
        if j >= len(query) or query[j].lower() != ch:
            return None
        j += 1
    return j


def financial_basis(bundle: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """묶음의 재무 기준 (연결·별도, 기준 분기). 재무 블록 `records[0]`을 먼저, 없으면 재무 지표의 `basis`·`period`."""
    records = (bundle.get("financials") or {}).get("records") or []
    if records:
        r = records[0]
        return _FS_LABELS.get(r.get("fs_div") or "", None), r.get("period")
    for m in bundle.get("metrics") or []:
        if m.get("metric_id") in DAILY_METRIC_IDS or not m.get("period"):
            continue
        basis = m.get("basis") or ""
        fs = "연결" if "연결" in basis else "별도" if "별도" in basis else None
        return fs, m["period"]
    return None, None


def financial_basis_differs(bundle_a: Mapping[str, Any], bundle_b: Mapping[str, Any]) -> bool:
    """두 종목 재무 기준이 다르면 True: 연결·별도가 다르거나 기준 분기가 다를 때. 한쪽을 모르면 그 항목은 비교하지 않는다."""
    (fs_a, period_a), (fs_b, period_b) = financial_basis(bundle_a), financial_basis(bundle_b)
    return bool((fs_a and fs_b and fs_a != fs_b) or (period_a and period_b and period_a != period_b))
