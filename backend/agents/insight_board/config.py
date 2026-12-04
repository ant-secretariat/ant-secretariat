"""InsightBoard 에이전트(Agent E) 설정. 환경변수 로드는 main·core가 한다."""
from __future__ import annotations

import os
from typing import Literal

InsightBoardFeature = Literal["price", "macro", "disclosure"]

COMMENT_MODEL = os.getenv("INSIGHT_BOARD_LLM_MODEL", "solar-mini")
