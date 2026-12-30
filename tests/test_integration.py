"""Real Postgres and Redis. Skipped when they aren't running (docker compose up -d); CI always runs them."""
import asyncio
import os
import time
from uuid import uuid4

import psycopg
import pytest
import redis

from app import store
from app.worker import REDIS_URL
from mcp_server.edgar_client import RedisBucket

try:
    psycopg.connect(store.DSN, connect_timeout=2).close()
    redis.from_url(REDIS_URL, socket_connect_timeout=2).ping()
except (psycopg.OperationalError, redis.RedisError):
    if os.environ.get("CI"):
        raise
    pytest.skip("needs docker compose up -d", allow_module_level=True)


def test_job_record_round_trip():
    async def go():
        await store.init()
        job_id = f"test-{uuid4().hex}"
        try:
            await store.create(job_id, {"status": "queued", "question": "q", "progress": []})
            await asyncio.gather(*(store.add_progress(job_id, str(i)) for i in range(5)))
            await store.update(job_id, status="done", latency_ms=1200, tokens={"input": 3, "output": 4})
            await store.add_feedback(job_id, "0", True)
            await store.add_feedback(job_id, "0", False)  # replaces the first vote
            await store.add_feedback(job_id, "report", True)
            job = await store.get(job_id)
            assert sorted(job["progress"]) == list("01234") and job["status"] == "done"
            assert job["feedback"] == {"0": False, "report": True}
            s = await store.stats()
            assert s["done"] >= 1 and s["p50_ms"] and s["tokens"] >= 7 and s["reports_helpful"] >= 1
        finally:
            await store.run("DELETE FROM jobs WHERE id = %s", (job_id,))
            await asyncio.to_thread(store.pool.close)
    asyncio.run(go())


def test_a_connection_killed_by_a_postgres_restart_is_replaced():
    pool = store.new_pool()
    pool.open(wait=True)
    try:
        with pool.connection() as conn:
            pid = conn.info.backend_pid
        with psycopg.connect(store.DSN, autocommit=True) as admin:
            admin.execute("SELECT pg_terminate_backend(%s, 2000)", (pid,))
        with pool.connection() as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
    finally:
        pool.close()


def test_processes_share_one_sec_rate_limit():
    async def go():
        key = f"test:{uuid4().hex}"
        buckets = [RedisBucket(REDIS_URL, 20, key) for _ in range(3)]  # three workers
        start = time.monotonic()
        await asyncio.gather(*(b.acquire() for b in buckets for _ in range(4)))
        took = time.monotonic() - start
        for b in buckets:
            await b.redis.aclose()
        return took
    assert asyncio.run(go()) >= 0.5  # 12 calls at 20/s: 11 waits
