"""시뮬레이션 전처리에서 남은 것: 시나리오 변수 목록과 데이터 부족 예외.

LSTM 입력(특징 표·시퀀스) 만들기는 GJR-GARCH + FHS 엔진으로 바꾸면서 지웠다(시뮬레이션 기획서 8절).
수익률·이상 수익률 처리는 데이터 파이프라인이 파라미터를 적합할 때 한다(crawling.sim_loader).
"""

# 리스크 분류기(risk_classifier)가 토론 텍스트에서 고르는 시나리오 변수
MACRO_INDICATORS = ["BASE_RATE_KR", "CPI_KR", "KTB_3Y_KR", "KTB_10Y_KR", "USD_KRW"]


class InsufficientDataError(Exception):
    pass
