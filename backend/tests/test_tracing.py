"""Langfuse 추적 (observability/tracing.py, 오케스트레이터 기획서 9장)."""
import asyncio
from contextlib import contextmanager

import pytest

from core.logging_setup import trace_id_var
from observability import tracing
from tools import registry


class FakeObs:
    def __init__(self, log, name):
        self.log, self.name = log, name

    def update(self, **kw):
        self.log.append(("update", self.name, kw))

    def end(self):
        self.log.append(("end", self.name))


class FakeClient:
    def __init__(self):
        self.log = []

    def create_trace_id(self, *, seed=None):
        return f"trace-of-{seed}"

    @contextmanager
    def start_as_current_observation(self, *, trace_context, name, as_type, **kw):
        self.log.append(("start", name, as_type, trace_context["trace_id"], kw))
        yield FakeObs(self.log, name)

    def start_observation(self, *, trace_context, name, as_type, **kw):
        self.log.append(("start", name, as_type, trace_context["trace_id"], kw))
        return FakeObs(self.log, name)


@pytest.fixture
def client(monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(tracing, "_client", lambda: fake)
    token = trace_id_var.set("req-1")
    yield fake
    trace_id_var.reset(token)


def test_off_without_keys(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    tracing._client.cache_clear()
    with tracing.observe("x") as obs:
        assert obs is None
    tracing.record_generation("llm:x", model="m", input_tokens=1, output_tokens=2)  # 아무것도 안 함


def test_invoke_span_keeps_args_out_and_joins_request_trace(client, monkeypatch):
    spec = registry.ToolSpec(name="t_profile", description="", fn=lambda user_id: {"risk_profile": "공격형"})
    monkeypatch.setitem(registry._TOOLS, "t_profile", spec)
    result = asyncio.run(registry.invoke("t_profile", {"user_id": "u1"}, caller="orchestrator"))
    assert result.data == {"risk_profile": "공격형"}
    start, update = client.log
    assert start[:4] == ("start", "tool:t_profile", "tool", "trace-of-req-1")
    assert "공격형" not in repr(client.log) and "u1" not in repr(client.log)  # 인자·결과는 안 남긴다
    assert update[2]["metadata"]["error"] is None


def test_generation_records_tokens(client):
    tracing.record_generation("llm:judge", model="solar", input_tokens=10, output_tokens=None)
    start, end = client.log
    assert start[1:3] == ("llm:judge", "generation") and start[4]["usage_details"] == {"input": 10}
    assert end == ("end", "llm:judge")
