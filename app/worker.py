"""Runs queued research jobs: the API pushes job ids to Redis, this process pops and runs them.

Start it next to the API with: python -m app.worker
"""
import asyncio
import os
from functools import partial

import redis.asyncio as redis
from fastapi.encoders import jsonable_encoder

from agents.graph import run
from app import store

QUEUE = "jobs"  # a Redis list: the API pushes ids on the left, the worker pops from the right (first in, first out)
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
    # a job still "running" at startup belonged to a worker that died mid-run: put it at the front of the queue
    # shortcut: assumes one worker; with several, a live worker's job would be re-run (use BLMOVE + a processing list)
    for job_id in await store.running_ids():
        await queue.rpush(QUEUE, job_id)


async def main():
    await store.init()
    await recover()
    while True:
        _, job_id = await queue.brpop(QUEUE)  # sleeps until a job arrives
        await work(job_id)


if __name__ == "__main__":
    asyncio.run(main())
