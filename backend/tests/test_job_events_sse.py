"""진행 이벤트 SSE (api/debate_jobs.py, 오케스트레이터 기획서 6.4·ADR 0009)."""
import asyncio
import json

from fastapi.testclient import TestClient

from api import debate_jobs


def collect(gen):
    async def run():
        return [chunk async for chunk in gen]
    return asyncio.run(run())


def test_sends_after_last_seq_and_closes_on_terminal(monkeypatch):
    batches = [[], [{"seq": 3, "type": "bull_completed", "payload": {}}],
               [{"seq": 4, "type": "completed", "payload": {"simulation_ready": True}},
                {"seq": 5, "type": "never_sent", "payload": {}}]]
    asked = []

    def list_events(job_id, after_seq):
        asked.append(after_seq)
        return batches.pop(0)

    monkeypatch.setattr(debate_jobs.job_store, "list_events", list_events)
    chunks = collect(debate_jobs.event_stream("debate_1", 2, poll=0, ping=0))
    assert asked == [2, 2, 3]  # Last-Event-ID 다음부터, 보낸 seq 다음부터
    assert chunks[0] == ": ping\n\n"  # 새 이벤트가 없으면 ping
    assert chunks[1].startswith("id: 3\nevent: bull_completed\n")
    last = chunks[-1]
    assert last.startswith("id: 4\nevent: completed\n") and len(chunks) == 3
    assert json.loads(last.split("data: ")[1]) == {"seq": 4, "type": "completed", "payload": {"simulation_ready": True}}


def test_endpoint_reads_last_event_id_header(monkeypatch):
    from main import app

    seen = {}
    monkeypatch.setattr(debate_jobs.job_store, "get_job", lambda job_id: {"job_id": job_id})

    def list_events(job_id, after_seq):
        seen["after"] = after_seq
        return [{"seq": after_seq + 1, "type": "failed", "payload": {"error_code": "timeout"}}]

    monkeypatch.setattr(debate_jobs.job_store, "list_events", list_events)
    response = TestClient(app).get("/jobs/debate_1/events", headers={"Last-Event-ID": "7"})
    assert response.headers["content-type"].startswith("text/event-stream")
    assert seen["after"] == 7 and "event: failed" in response.text
