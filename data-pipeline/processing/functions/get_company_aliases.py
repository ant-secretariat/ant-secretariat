"""종목 하나를 가리키는 표기 목록(정식명·별칭·종목코드). 비교 모드 대칭 검색에서 상대 종목 표기를 질문에서 지울 때 쓴다(#127 7번).

- 종목 찾기 색인(processing.company_lookup)과 같은 사전을 읽는다: Supabase companies의 정식명, company_terms.json의 별칭
- 이 종목 하나만 가리키는 표기만 준다. 그룹 별칭('삼성', '엘지')은 여러 종목을 가리켜 빼고, 흔한 낱말과 같은
  정식명(extract_exclude, 예: '대상')도 extract_company_mentions와 같게 뺀다
- 긴 표기부터 준다. 그 순서로 지우면 'SK하이닉스' 안의 '하이닉스'를 먼저 지워 'SK'만 남는 일이 없다
- 사전에 적힌 글자 그대로다. 띄어쓰기('SK 하이닉스')·대소문자('hynix') 변형은 쓰는 쪽에서 비교할 때 무시한다
- 종목 목록을 못 읽으면 error="company_lookup_unavailable". 없는 종목이면 reason="unknown_ticker"(조회 실패와 섞지 않음)
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def get_company_aliases(ticker: str) -> dict:
    ticker = (ticker or "").strip().upper()
    base = {"ticker": ticker, "company": None, "aliases": [], "reason": None, "error": None}
    try:
        from processing.company_lookup import get_index

        index = get_index()
    except Exception as exc:  # 접속 주소가 섞일 수 있어 종류만 남긴다
        logger.error("종목 목록 조회 실패: %s", type(exc).__name__)
        return {**base, "error": "company_lookup_unavailable"}
    return company_aliases(index, ticker)


def company_aliases(index, ticker: str) -> dict:
    """색인에서 표기 목록을 만든다(DB 없이 테스트할 수 있게 나눔)."""
    base = {"ticker": ticker, "company": None, "aliases": [], "reason": None, "error": None}
    company = index.companies.get(ticker)
    if company is None:
        return {**base, "reason": "unknown_ticker"}
    excluded = set(index.terms.get("extract_exclude", {}).get("names", []))
    names = {alias for alias, target in index.terms.get("aliases", {}).items()
             if target == ticker and not alias.startswith("_")}
    if company.name not in excluded:
        names.add(company.name)
    names.add(ticker)
    return {**base, "company": company.name, "aliases": sorted(names, key=lambda s: (-len(s), s))}
