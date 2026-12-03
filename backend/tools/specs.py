"""MVP 도구 등록 (오케스트레이터 기획서 8장). import하면 한 번 등록된다.

get_ontology_context는 데이터 함수가 생기면 여기에 더한다(기능 플래그 뒤, ADR 0008).
"""
from __future__ import annotations

from processing.functions.extract_company_mentions import extract_company_mentions
from processing.functions.get_agent_context import get_agent_context
from processing.functions.get_available_data_status import get_available_data_status
from processing.functions.get_derived_snapshot import get_derived_snapshot
from processing.functions.get_disclosure_data import get_disclosure_data
from processing.functions.get_financials import get_financials
from processing.functions.get_index_data import get_index_data
from processing.functions.get_macro_data import get_macro_data
from processing.functions.get_metric import get_metric
from processing.functions.get_price_data import get_price_data
from processing.functions.get_sensitivities import get_sensitivities
from processing.functions.get_simulation_params import get_simulation_params
from processing.functions.get_target_price_data import get_target_price_data
from processing.functions.resolve_company import resolve_company
from processing.functions.search_documents import search_documents
from processing.functions.suggest_alternatives import suggest_alternatives
from tools.registry import ToolSpec, register

for fn, description, cost in (
    (resolve_company, "회사 이름·종목코드 → 종목 확정", "db"),
    (extract_company_mentions, "문장 속 종목 언급 찾기", "db"),
    (get_available_data_status, "종목의 데이터 보유 상태", "db"),
    (suggest_alternatives, "거절 시 대안 종목 3개", "db"),
    (get_agent_context, "에이전트별 근거 묶음", "vector"),
    (search_documents, "리포트·뉴스·공시 문서 검색", "vector"),
    (get_target_price_data, "목표주가·투자의견", "db"),
    (get_price_data, "일별 시세", "db"),
    (get_macro_data, "매크로 지표", "db"),
    (get_disclosure_data, "공시 목록", "db"),
    (get_derived_snapshot, "계산 근거 4묶음", "db"),
    (get_financials, "분기 재무", "db"),
    (get_metric, "지표 하나 계산", "db"),
    (get_index_data, "코스피·코스닥 지수", "db"),
    (get_sensitivities, "매크로 민감도(시장 효과 제외)", "db"),
):
    register(ToolSpec(name=fn.__name__, description=description, fn=fn, cost_class=cost))

# 시뮬레이션 엔진 입력(GARCH 파라미터·시나리오 베타)은 시뮬레이션만 쓴다
register(ToolSpec(name="get_simulation_params", description="GARCH 파라미터·시나리오 베타", fn=get_simulation_params,
                  cost_class="db", allowed_callers=frozenset({"simulation"})))
