"""프로세스 전체 DB 연결 상한 (#123 리뷰). 실제 DB 없이 연결 생성만 가짜로 바꿔 확인한다."""
import threading
import time

import pytest

import crawling.db.postgres as pg


class FakeSettings:
    supabase_db_url = "postgresql://example.invalid/db"


@pytest.fixture
def limited(monkeypatch):
    """상한 2, 대기 0.2초로 바꾸고, 진짜 접속 대신 close()만 되는 연결을 돌려준다."""
    monkeypatch.setattr(pg, "_slots", threading.BoundedSemaphore(2))
    monkeypatch.setattr(pg, "MAX_CONNECTIONS", 2)
    monkeypatch.setattr(pg, "CONNECT_WAIT_SECONDS", 0.2)

    class Fake(pg._LimitedConnection):
        def __init__(self):   # psycopg 연결을 만들지 않음
            pass

        def close(self):
            # 부모의 실제 close 대신 자리만 돌려주는 부분을 확인한다
            if self._slot_held:
                self._slot_held = False
                pg._slots.release()

    monkeypatch.setattr(pg._LimitedConnection, "connect", classmethod(lambda cls, *a, **k: Fake()))
    return Fake


def test_connections_over_limit_wait_then_fail(limited):
    a = pg.connect(FakeSettings())
    b = pg.connect(FakeSettings())
    started = time.time()
    with pytest.raises(RuntimeError, match="연결 상한"):
        pg.connect(FakeSettings())
    assert time.time() - started >= 0.15   # 바로 실패하지 않고 기다렸다
    a.close()
    c = pg.connect(FakeSettings())          # 자리가 나면 다시 열림
    b.close()
    c.close()


def test_close_returns_slot_once(limited):
    a = pg.connect(FakeSettings())
    a.close()
    a.close()   # 두 번 닫아도 자리를 두 번 돌려주지 않음(BoundedSemaphore라 넘치면 ValueError)
    x, y = pg.connect(FakeSettings()), pg.connect(FakeSettings())
    x.close()
    y.close()


def test_failed_connect_returns_slot(monkeypatch, limited):
    def boom(cls, *a, **k):
        raise OSError("접속 실패")

    monkeypatch.setattr(pg._LimitedConnection, "connect", classmethod(boom))
    for _ in range(3):   # 상한 2보다 많이 실패해도 자리가 새지 않음
        with pytest.raises(OSError):
            pg.connect(FakeSettings())


def test_connect_disables_server_prepared_statements(monkeypatch, limited):
    # Transaction pooler(6543)에서도 되게 자동 prepare를 끈다. autocommit도 그대로
    seen = {}

    def capture(cls, *a, **k):
        seen.update(k)
        return limited()

    monkeypatch.setattr(pg._LimitedConnection, "connect", classmethod(capture))
    pg.connect(FakeSettings()).close()
    assert seen == {"autocommit": True, "prepare_threshold": None}
