"""트렌드 리포트 에이전트(Agent D) 설정.

종목은 companies 테이블(관문1), 오늘 날짜는 crawling.config.clock.today_kst, 필수 키는 core.config가 맡는다.
"""
from __future__ import annotations

import os

SEARCH_QUERY = "실적 전망 성장 동력 산업 전망 투자 의견 목표주가 위험 요인 향후 촉매"
LLM_MODEL = os.getenv("TREND_REPORT_LLM_MODEL", "solar-mini")

# 근거 선택(기획서 3.1). 종류별 상한은 초기값이고 #81 실험으로 확정한다
EVIDENCE_CAPS = {"report": 5, "news": 4, "disclosure": 3}
MAX_CHUNKS_PER_DOC = 2
PREVIEW_CHARS = 240

# 목표주가 방향(기획서 4.2). 경계값은 초기값이고 #82에서 확정한다
MIN_CONSENSUS_BROKERS = 3
UP_RATIO = 2 / 3
DOWN_RATIO = 1 / 3
