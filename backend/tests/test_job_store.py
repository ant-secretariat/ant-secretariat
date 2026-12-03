"""job 저장소 SQL (functions/job_store.py) — 실제 Postgres에서 돌린다.

JOB_STORE_TEST_DB_URL에 빈 테스트용 DB 주소를 주면 마이그레이션을 적용하고 실행한다(없으면 건너뜀).
운영 DB 주소를 넣지 않는다: 테이블을 지우고 다시 만든다.
"""
import os
import threading
from pathlib import Path

import psycopg
import pytest

from core.errors import ConcurrentJobLimitError
from functions import job_store

URL = os.getenv("JOB_STORE_TEST_DB_URL")
MIGRATION = Path(__file__).resolve().parents[2] / "supabase" / "migrations" / "20261202100000_agent_jobs.sql"
pytestmark = pytest.mark.skipif(not URL, reason="JOB_STORE_TEST_DB_URL 없음")

COMPANY = [{"ticker": "005930", "company": "삼성전자", "sector": "IT"}]


@pytest.fixture(autouse=True)
def db(monkeypatch):
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("drop table if exists job_events, agent_jobs cascade")
        conn.execute(MIGRATION.read_text(encoding="utf-8"))
    monkeypatch.setattr(job_store, "_connect", lambda: psycopg.connect(URL))


def _create(user="u1", **kw):
    return job_store.create_job(user_id=user, job_type="debate", companies=COMPANY, data_as_of="2026-12-02",
                                trace_id="t1", mode="single", query="지금 어때?", **kw)


def test_one_active_job_per_user_is_409_with_existing_job_id():
    first = _create()
    with pytest.raises(ConcurrentJobLimitError) as exc:
        _create()
    assert exc.value.payload == {"job_id": first["job_id"]}
    assert _create(user="u2")["status"] == "queued"  # 다른 사용자는 상관없음


def test_claim_runs_oldest_once_and_finish_frees_user():
    first, second = _create(), _create(user="u2")
    claimed = job_store.claim_one("w1")
    assert claimed["job_id"] == first["job_id"] and claimed["status"] == "running" and claimed["attempts"] == 1
    assert job_store.claim_one("w1")["job_id"] == second["job_id"]
    assert job_store.claim_one("w1") is None
    job_store.finish_job(first["job_id"], status="completed", result={"ok": True}, simulation_ready=True)
    done = job_store.get_job(first["job_id"])
    assert done["status"] == "completed" and done["result"] == {"ok": True} and done["simulation_ready"] is True
    assert _create()["status"] == "queued"  # 끝난 job은 한도에서 빠짐


def test_concurrent_events_get_unique_increasing_seq():
    job_id = _create()["job_id"]
    threads = [threading.Thread(target=job_store.append_event, args=(job_id, "claim_completed", {"i": i}))
               for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    events = job_store.list_events(job_id)
    assert [e["seq"] for e in events] == list(range(1, 9))
    assert [e["seq"] for e in job_store.list_events(job_id, after_seq=6)] == [7, 8]


def test_lost_heartbeat_fails_without_retry():
    job_id = _create()["job_id"]
    job_store.claim_one("w1")
    with psycopg.connect(URL, autocommit=True) as conn:
        conn.execute("update agent_jobs set heartbeat_at = now() - interval '3 minutes'")
    assert job_store.recover_lost_jobs() == [job_id]
    job = job_store.get_job(job_id)
    assert job["status"] == "failed" and job["error_code"] == "worker_lost"
    assert job_store.list_events(job_id)[-1]["type"] == "failed"
    assert job_store.claim_one("w1") is None  # 다시 큐에 넣지 않음


def test_reusable_and_daily_count():
    job = _create()
    found = job_store.find_reusable_job(user_id="u1", job_type="debate", tickers=["005930"], query="지금 어때?")
    assert found["job_id"] == job["job_id"]
    assert job_store.find_reusable_job(user_id="u1", job_type="debate", tickers=["005930"], query=None) is None
    assert job_store.count_jobs_today("u1", "debate") == 1
    assert [j["job_id"] for j in job_store.list_user_jobs("u1")] == [job["job_id"]]


def test_latest_simulation_of_debate():
    debate = _create()
    assert job_store.latest_simulation_of(debate["job_id"]) is None
    sim = job_store.create_job(user_id="u2", job_type="simulation", companies=COMPANY, data_as_of="2026-12-02",
                               trace_id="t2", mode="single", debate_job_id=debate["job_id"])
    assert job_store.latest_simulation_of(debate["job_id"])["job_id"] == sim["job_id"]
