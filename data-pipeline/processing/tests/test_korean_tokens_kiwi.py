"""Kiwi는 프로세스에 하나만 만든다(여러 스레드가 처음 동시에 불러도). 실제 Kiwi 대신 느린 가짜로 확인한다."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import kiwipiepy
import pytest

from processing.search import korean_tokens


@pytest.fixture
def fake_kiwi(monkeypatch):
    built = []

    class SlowKiwi:
        def __init__(self):
            time.sleep(0.2)          # 만드는 데 시간이 걸리는 동안 다른 스레드가 들어온다
            built.append(threading.get_ident())

    monkeypatch.setattr(kiwipiepy, "Kiwi", SlowKiwi)
    monkeypatch.setattr(korean_tokens, "_kiwi_instance", None)
    return built


def test_concurrent_first_calls_build_one_kiwi(fake_kiwi):
    with ThreadPoolExecutor(6) as pool:
        instances = list(pool.map(lambda _: korean_tokens._kiwi(), range(6)))
    assert len(fake_kiwi) == 1
    assert all(instance is instances[0] for instance in instances)


def test_warm_up_builds_once(fake_kiwi):
    korean_tokens.warm_up()
    korean_tokens.warm_up()
    korean_tokens._kiwi()
    assert len(fake_kiwi) == 1


def test_failed_build_is_not_kept(monkeypatch):
    calls = []

    class Broken:
        def __init__(self):
            calls.append(1)
            raise RuntimeError("모델 파일 없음")

    monkeypatch.setattr(kiwipiepy, "Kiwi", Broken)
    monkeypatch.setattr(korean_tokens, "_kiwi_instance", None)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            korean_tokens._kiwi()
    assert len(calls) == 2              # 실패는 저장하지 않고 다음 호출에서 다시 만든다
    assert korean_tokens._kiwi_instance is None
