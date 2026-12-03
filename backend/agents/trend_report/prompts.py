from typing import Any

from agents.trend_report.schemas import TrendReportRequest


SYSTEM_PROMPT = """당신은 한국 주식시장 트렌드 리포트를 작성하는 리서치 애널리스트다.
제공된 근거 목록만 사용한다. 근거에 없는 사실, 주가, 목표주가, 전망을 만들지 않는다.
각 핵심 주장 끝에는 반드시 [S숫자] 형식의 근거 번호를 붙인다.
오래된 근거를 오늘 발생한 변화처럼 표현하지 않는다.
투자 권유가 아니라 정보 요약임을 분명히 한다. 간결하고 자연스러운 한국어로 작성한다.
"""


def format_evidence(evidence: list[dict[str, Any]]) -> str:
    """[S1] 날짜 | 출처 | 제목 | 본문 일부 (기획서 3.2)."""
    return "\n".join(
        f"[{e['evidence_id']}] {e.get('date') or ''} | {e.get('author_org') or e.get('source') or ''} | "
        f"{e.get('title') or ''} | {e.get('content_preview') or ''}"
        for e in evidence
    )


def build_trend_json_prompt(
    request: TrendReportRequest,
    evidence: list[dict[str, Any]],
    target_trend: dict[str, Any],
) -> str:
    return f"""아래 근거 목록만 사용해 트렌드 리포트 카드 JSON을 생성하라.

분석 대상:
- ticker: {request.ticker}
- company: {request.company}
- sector: {request.sector}
- query: {request.query}

목표주가(코드가 계산한 값, 숫자를 바꾸지 말고 comment에서만 해석):
- 방향: {target_trend['direction']}
- {target_trend['display'] or '목표주가 자료 없음'}

출력 규칙:
- 반드시 JSON 객체만 출력한다. Markdown 코드블록을 쓰지 않는다.
- 모든 구체적 주장에는 근거 목록에 있는 [S숫자]를 붙인다.
- 근거가 부족하면 단정하지 말고 "근거 부족" 또는 "확인 필요"라고 쓴다.
- 투자 권유 문구는 쓰지 않는다.

JSON 스키마:
{{
  "summary": ["핵심 트렌드 1", "핵심 트렌드 2", "핵심 트렌드 3"],
  "positive_factors": [
    {{"title": "요인명", "description": "설명 [S1]", "evidence": ["S1"]}}
  ],
  "risk_factors": [
    {{"title": "리스크명", "description": "설명 [S2]", "evidence": ["S2"]}}
  ],
  "broker_differences": [
    {{"broker": "증권사/기관명", "view": "다른 증권사와 구분되는 관점 [S3]"}}
  ],
  "target_price_trend": {{"comment": "목표주가와 투자의견 흐름 설명"}},
  "news_issue_cards": [
    {{"title": "최신 이슈", "description": "뉴스·공시 근거 기반 설명 [S4]", "evidence": ["S4"]}}
  ],
  "macro_comment": "금리, 환율, 물가 등 매크로 지표가 기업 해석에 주는 시사점"
}}

근거 목록:
{format_evidence(evidence)}
"""
