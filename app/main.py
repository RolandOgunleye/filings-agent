import asyncio
from contextlib import asynccontextmanager
from functools import partial
from uuid import uuid4

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.sse import EventSourceResponse

from agents.graph import run
from app import store


@asynccontextmanager
async def lifespan(app):
    await store.init()  # create the jobs table once, before any request
    yield


app = FastAPI(lifespan=lifespan)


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


@app.post("/research", status_code=202)
async def research(question: str, background: BackgroundTasks):
    job_id = uuid4().hex
    await store.create(job_id, {"status": "queued", "question": question, "progress": []})
    background.add_task(work, job_id)
    return {"job_id": job_id}


async def find_job(job_id: str) -> str:
    # a dependency runs before the endpoint, so the 404 goes out before a stream starts
    if await store.get(job_id) is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job_id


@app.get("/jobs/{job_id}")
async def get_job(job_id: str = Depends(find_job)):
    return await store.get(job_id)


@app.get("/jobs/{job_id}/events", response_class=EventSourceResponse)
async def job_events(job_id: str = Depends(find_job)):
    sent = 0
    while True:
        job = await store.get(job_id)  # a fresh read each pass: the stored row is what changes now
        finished = job["status"] in ("done", "failed")
        new = job["progress"][sent:]
        for msg in new:
            yield msg
        sent += len(new)
        if finished:
            yield job["status"]
            return
        await asyncio.sleep(0.5)
