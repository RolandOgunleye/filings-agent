"""Job records in Postgres: one row per job, the record itself as JSON."""
import asyncio
import os

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

DSN = os.environ.get("DATABASE_URL", "postgresql://filings:filings@localhost:55432/filings")


# connections are reused instead of opened per query; opened in init(), so importing needs no database
def new_pool() -> ConnectionPool:
    # check: a Postgres restart kills idle connections; test each one before use and replace the dead ones
    return ConnectionPool(DSN, min_size=1, max_size=10, timeout=5, kwargs={"autocommit": True}, open=False,
                          check=ConnectionPool.check_connection)


pool = new_pool()


def query(sql: str, params=()):
    with pool.connection() as conn:
        cur = conn.execute(sql, params)
        return cur.fetchone() if cur.description else None


async def run(sql: str, params=()):
    # sync psycopg in a thread: async psycopg needs the Selector loop on Windows,
    # but the agent's MCP subprocess needs the Proactor loop
    return await asyncio.to_thread(query, sql, params)


async def init():
    await asyncio.to_thread(pool.open, wait=True)  # wait: fail at startup, not on the first request
    await run("CREATE TABLE IF NOT EXISTS jobs (id text PRIMARY KEY, job jsonb NOT NULL)")


async def create(job_id: str, job: dict):
    await run("INSERT INTO jobs (id, job) VALUES (%s, %s)", (job_id, Jsonb(job)))


async def update(job_id: str, **fields):
    # || merges the given keys into the stored record
    await run("UPDATE jobs SET job = job || %s WHERE id = %s", (Jsonb(fields), job_id))


async def add_progress(job_id: str, msg: str):
    # appended inside Postgres, so concurrent writes never overwrite each other
    await run("UPDATE jobs SET job = jsonb_set(job, '{progress}', job->'progress' || %s) WHERE id = %s",
              (Jsonb([msg]), job_id))


async def add_feedback(job_id: str, target: str, helpful: bool):
    # keyed by target, so repeat clicks replace the vote instead of growing the row
    await run("UPDATE jobs SET job = jsonb_set(job, '{feedback}', coalesce(job->'feedback', '{}') || %s) WHERE id = %s",
              (Jsonb({target: helpful}), job_id))


async def stats() -> dict:
    row = await run("""
        SELECT jsonb_build_object(
            'jobs', count(*),
            'done', count(*) FILTER (WHERE job->>'status' = 'done'),
            'failed', count(*) FILTER (WHERE job->>'status' = 'failed'),
            'p50_ms', percentile_cont(0.5) WITHIN GROUP (ORDER BY (job->>'latency_ms')::int),
            'p95_ms', percentile_cont(0.95) WITHIN GROUP (ORDER BY (job->>'latency_ms')::int),
            'tokens', coalesce(sum((job->'tokens'->>'input')::bigint + (job->'tokens'->>'output')::bigint), 0),
            'reports_helpful', count(*) FILTER (WHERE job->'feedback'->>'report' = 'true'),
            'reports_not_helpful', count(*) FILTER (WHERE job->'feedback'->>'report' = 'false'))
        FROM jobs""")
    return row[0]


async def ping():
    await run("SELECT 1")


async def get(job_id: str) -> dict | None:
    row = await run("SELECT job FROM jobs WHERE id = %s", (job_id,))
    return row[0] if row else None
