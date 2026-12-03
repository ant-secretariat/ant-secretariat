from typing import Any

from agents.trend_report.schemas import TrendReportRequest


SYSTEM_PROMPT = """당신은 한국 주식시장 트렌드 리포트를 작성하는 리서치 애널리스트다.
제공된 근거 목록만 사용한다. 근거에 없는 사실, 주가, 목표주가, 전망을 만들지 않는다.
숫자는 인용한 근거 본문에 있는 값만 그대로 쓴다.
오래된 근거를 오늘 발생한 변화처럼 표현하지 않는다.
투자 권유가 아니라 정보 요약이다. 매수·매도 권유, 종목 추천, 적합 판정 표현을 쓰지 않는다. 간결한 한국어로 쓴다.
"""


def format_evidence(evidence: list[dict[str, Any]]) -> str:
    """[S1] 날짜 | 출처 | 제목 | 본문 일부 (기획서 3.2)."""
    return "\n".join(
        f"[{e['evidence_id']}] {e.get('date') or ''} | {e.get('author_org') or e.get('source') or ''} | "
        f"{e.get('title') or ''} | {e.get('content') or e.get('content_preview') or ''}"
        for e in evidence
    )


def build_messages(
    request: TrendReportRequest,
    evidence: list[dict[str, Any]],
    target_trend: dict[str, Any],
    brokers: list[dict[str, Any]],
) -> list[dict[str, str]]:
    broker_lines = "\n".join(
        f"- broker_key={b['broker_key']} ({b['broker']}, 목표가 {b['target_price']:,}원, {b['published_at']})"
        for b in brokers
    ) or "- 없음 (broker_views는 빈 목록)"
    user = f"""아래 근거 목록만 사용해 {request.company}({request.ticker}, {request.sector}) 트렌드 리포트 카드를 만든다.
질문: {request.query or '없음'}

카드:
- summary: 핵심 흐름 2~3개
- positive_factors / risk_factors: 긍정 요인 / 위험 요인
- news_issue_cards: 뉴스·공시 근거의 최신 이슈
- broker_views: 아래 증권사마다 그 증권사 리포트 근거로 다른 증권사와 구분되는 관점 한 문장
- target_price_comment: 목표주가 흐름 해석 한두 문장. 아래 숫자를 바꾸지 않는다
- macro_comment: 매크로 지표가 이 기업 해석에 주는 시사점 한 문장. 근거가 없으면 null

주장 규칙:
- 각 주장은 text, claim_type(numeric·event·opinion·table), evidence_ids(근거 목록의 S번호, 1개 이상)로 쓴다.
- text에는 [S1] 같은 번호를 쓰지 않는다. 번호는 evidence_ids에만 넣는다.
- 근거가 부족한 주장은 만들지 않는다. 빈 목록도 된다.

목표주가(코드가 계산한 값):
- 방향: {target_trend['direction']}
- {target_trend['display'] or '목표주가 자료 없음'}

시각차를 쓸 증권사:
{broker_lines}

근거 목록:
{format_evidence(evidence)}
"""
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]
