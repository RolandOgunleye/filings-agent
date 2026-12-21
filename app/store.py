"""Job records in Postgres: one row per job, the record itself as JSON."""
import asyncio
import os

import psycopg
from psycopg.types.json import Jsonb

DSN = os.environ.get("DATABASE_URL", "postgresql://filings:filings@localhost:55432/filings")


def query(sql: str, params=()):
    # shortcut: a new connection per call, fine for a few jobs; switch to psycopg_pool under real load
    with psycopg.connect(DSN, autocommit=True) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchone() if cur.description else None


async def run(sql: str, params=()):
    # sync psycopg in a thread: async psycopg needs the Selector loop on Windows,
    # but the agent's MCP subprocess needs the Proactor loop
    return await asyncio.to_thread(query, sql, params)


async def init():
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


async def running_ids() -> list[str]:
    rows = await asyncio.to_thread(all_rows, "SELECT id FROM jobs WHERE job->>'status' = 'running'")
    return [r[0] for r in rows]


def all_rows(sql: str):
    with psycopg.connect(DSN, autocommit=True) as conn:
        return conn.execute(sql).fetchall()


async def get(job_id: str) -> dict | None:
    row = await run("SELECT job FROM jobs WHERE id = %s", (job_id,))
    return row[0] if row else None
