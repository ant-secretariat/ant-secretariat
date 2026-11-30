"""pykrx.stock을 처음 쓸 때 불러오는 프록시.

pykrx는 import하는 순간 KRX에 로그인한다(KRX_ID/KRX_PW 환경변수). 수집 모듈 맨 위에서 import하면
그 모듈을 불러오기만 해도(예: sim_loader가 market_loader의 대상 종목 함수만 쓸 때) 로그인이 일어난다.
그래서 모듈에는 이 프록시를 두고, 속성을 처음 꺼낼 때 pykrx를 불러온다. 테스트는 지금처럼
patch.object(collector.stock, "get_…")로 바꿔 끼울 수 있다(인스턴스 속성이 먼저 잡힌다).
"""
from __future__ import annotations


class LazyStock:
    def __getattr__(self, name: str):
        from pykrx import stock   # 여기서 처음 로그인

        return getattr(stock, name)


stock = LazyStock()
