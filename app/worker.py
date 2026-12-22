"""Runs queued research jobs: the API pushes job ids to Redis, this process pops and runs them.

Start it next to the API with: python -m app.worker
"""
import asyncio
import os
import socket
from functools import partial

import redis.asyncio as redis
from fastapi.encoders import jsonable_encoder

from agents.graph import run
from app import store

QUEUE = "jobs"  # a Redis list: the API pushes ids on the left, the worker pops from the right (first in, first out)
# each worker's in-flight job sits in its own list until done, so a crash never loses it
# shortcut: the id defaults to the hostname; give each replica a fixed WORKER_ID if containers get recreated with new names
WORKER_ID = os.environ.get("WORKER_ID", socket.gethostname())
PROCESSING = f"jobs:processing:{WORKER_ID}"
queue = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379"), decode_responses=True)  # ids as str, not bytes


def root_error(e: BaseException) -> str:
    # LangGraph runs nodes in a TaskGroup, which wraps the real error (e.g. Gemini 429) in an ExceptionGroup
    while isinstance(e, BaseExceptionGroup) and len(e.exceptions) == 1:
        e = e.exceptions[0]
    return str(e)


async def work(job_id: str):
    await store.update(job_id, status="running")
    try:
        job = await store.get(job_id)
        result = await run(job["question"], on_progress=partial(store.add_progress, job_id))
        await store.update(job_id, status="done", result=jsonable_encoder(result))  # claims are pydantic, not JSON
    except Exception as e:  # noqa: BLE001 — any crash must end as a failed job, not a stuck "running" one
        await store.update(job_id, status="failed", error=root_error(e))


async def recover():
    # anything in this worker's own processing list was mid-run when it died: back to the front of the queue.
    # Other workers' lists are untouched, so a job a live worker is running is never run twice.
    while await queue.lmove(PROCESSING, QUEUE, "LEFT", "RIGHT"):
        pass


async def main():
    await store.init()
    await recover()
    while True:
        # atomic pop + claim. Waits at most 2s: redis-py 8 times out reads after 5s, so never block forever
        job_id = await queue.blmove(QUEUE, PROCESSING, 2, "RIGHT", "LEFT")
        if job_id is None:
            continue
        await work(job_id)
        await queue.lrem(PROCESSING, 1, job_id)  # finished (done or failed): release the claim


if __name__ == "__main__":
    asyncio.run(main())
