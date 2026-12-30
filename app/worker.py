"""Runs queued research jobs: the API pushes job ids to Redis, this process pops and runs them.

Start it next to the API with: python -m app.worker
"""
import asyncio
import json
import os
import socket
import time
from functools import partial

import psycopg
import redis.asyncio as redis
from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError

from agents.graph import run, usage
from app import store

QUEUE = "jobs"  # a Redis list: the API pushes ids on the left, the worker pops from the right (first in, first out)
# each worker's in-flight job sits in its own list until done, so a crash never loses it
# shortcut: the id defaults to the hostname; give each replica a fixed WORKER_ID if containers get recreated with new names
WORKER_ID = os.environ.get("WORKER_ID", socket.gethostname())
PROCESSING = f"jobs:processing:{WORKER_ID}"
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379")
queue = redis.from_url(REDIS_URL, decode_responses=True)  # ids as str, not bytes
MAX_ATTEMPTS = 2  # a job that kills the worker must not come back forever
RETRY_DELAY = 5  # seconds before trying Redis or Postgres again
JOB_TIMEOUT = float(os.environ.get("JOB_TIMEOUT", "900"))  # seconds


def log(**fields):
    print(json.dumps(fields), flush=True)  # one JSON line per event


def root_error(e: BaseException) -> str:
    # LangGraph runs nodes in a TaskGroup, which wraps the real error (e.g. Gemini 429) in an ExceptionGroup
    while isinstance(e, BaseExceptionGroup) and len(e.exceptions) == 1:
        e = e.exceptions[0]
    return str(e) or type(e).__name__  # e.g. TimeoutError has no message


async def report_progress(job_id: str, msg: str):
    try:
        await store.add_progress(job_id, msg)
    except psycopg.OperationalError as e:  # progress is only for display: losing a line must not fail the job
        log(event="progress_lost", job_id=job_id, error=repr(e))


async def work(job_id: str):
    job = await store.get(job_id)
    if job is None or job["status"] in ("done", "failed"):  # deleted while queued, or finished but its claim wasn't released
        return
    attempts = job.get("attempts", 0) + 1
    if attempts > MAX_ATTEMPTS:
        await store.update(job_id, status="failed", error=f"gave up after {MAX_ATTEMPTS} attempts")
        return log(event="job", job_id=job_id, status="failed", attempts=MAX_ATTEMPTS)
    await store.update(job_id, status="running", attempts=attempts)
    tokens = {"input": 0, "output": 0}
    usage.set(tokens)
    start = time.monotonic()
    try:
        result = await asyncio.wait_for(run(job["question"], on_progress=partial(report_progress, job_id)), JOB_TIMEOUT)
        end = {"status": "done", "result": jsonable_encoder(result)}  # claims are pydantic, not JSON
    except Exception as e:  # noqa: BLE001 — any crash must end as a failed job, not a stuck "running" one
        end = {"status": "failed", "error": root_error(e)}
    ms = round((time.monotonic() - start) * 1000)
    await store.update(job_id, **end, latency_ms=ms, tokens=tokens)
    log(event="job", job_id=job_id, status=end["status"], attempts=attempts, latency_ms=ms, tokens=tokens,
        error=end.get("error"), tool_errors=end.get("result", {}).get("errors", []))


async def recover():
    # anything in this worker's own processing list was mid-run when it died: back to the front of the queue.
    # Other workers' lists are untouched, so a job a live worker is running is never run twice.
    while await queue.lmove(PROCESSING, QUEUE, "LEFT", "RIGHT"):
        pass


async def main():
    os.environ.setdefault("REDIS_URL", REDIS_URL)  # the MCP child process shares the SEC rate limit through it
    await store.init()
    while True:
        try:
            await consume()
        except (RedisError, psycopg.OperationalError) as e:  # a slow or restarting dependency must not end the worker
            log(event="dependency_down", error=repr(e))
            await asyncio.sleep(RETRY_DELAY)


async def consume():
    await recover()  # also after an error: a pop can time out here yet still have claimed a job
    while True:
        # atomic pop + claim. Waits at most 2s: redis-py 8 times out reads after 5s, so never block forever
        job_id = await queue.blmove(QUEUE, PROCESSING, 2, "RIGHT", "LEFT")
        if job_id is None:
            continue
        await work(job_id)
        await queue.lrem(PROCESSING, 1, job_id)  # finished (done or failed): release the claim


if __name__ == "__main__":
    asyncio.run(main())
