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
PREVIEW_CHARS = 240   # 계약 Evidence.content_preview
PROMPT_CHARS = 700    # LLM에 넣고 숫자를 대조하는 본문 길이(기존 ReportGenerator 값)

# 검증·보완(기획서 5장)
STALE_DAYS = 180                      # 인용 근거가 모두 이보다 오래되면 문장 끝에 기준일 표시
GAP_FILL_CARD_BUDGET = 2              # 카드당 보완 조회 횟수
GAP_FILL_TOTAL_SECONDS = 3.0          # 리포트 전체 보완 시간
GAP_FILL_WINDOWS = (30, 90, 180)      # S1 기간 확대
PROMPT_VERSION = "trend_report.v2"

# 목표주가 방향(기획서 4.2). 경계값은 초기값이고 #82에서 확정한다
MIN_CONSENSUS_BROKERS = 3
UP_RATIO = 2 / 3
DOWN_RATIO = 1 / 3
