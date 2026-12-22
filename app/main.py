import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.sse import EventSourceResponse

from app import store
from app.worker import QUEUE, queue


@asynccontextmanager
async def lifespan(app):
    await store.init()  # create the jobs table once, before any request
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/", include_in_schema=False)
async def page():
    return FileResponse(Path(__file__).parent / "static" / "index.html")  # the whole UI: one file, no build step


@app.post("/research", status_code=202)
async def research(question: str):
    job_id = uuid4().hex
    await store.create(job_id, {"status": "queued", "question": question, "progress": []})  # record first, so the worker finds it
    await queue.lpush(QUEUE, job_id)  # the worker process (python -m app.worker) runs it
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
