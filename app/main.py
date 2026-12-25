import asyncio
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.sse import EventSourceResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from redis.exceptions import RedisError

from app import store
from app.worker import QUEUE, log, queue

STATIC = Path(__file__).parent / "static"  # the built React app: cd web && npm run build
MAX_QUESTION = 1000
# jobs a day. The client is an IP address, which a caller can fake behind a proxy, so the total is the real cost limit
PER_CLIENT = int(os.environ.get("DAILY_JOBS_PER_CLIENT", "20"))
TOTAL = int(os.environ.get("DAILY_JOBS", "200"))


@asynccontextmanager
async def lifespan(app):
    await store.init()  # create the jobs table once, before any request
    yield


app = FastAPI(title="Filings Agent", lifespan=lifespan)


@app.exception_handler(RedisError)
@app.exception_handler(psycopg.OperationalError)  # includes the pool's timeout
async def dependency_down(request: Request, e: Exception):
    log(event="dependency_down", path=request.url.path, error=repr(e))
    return JSONResponse({"detail": "The service is temporarily unavailable. Try again in a minute."}, status_code=503)


@app.middleware("http")
async def log_request(request: Request, call_next):
    start, status = time.monotonic(), 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:  # for an event stream this is the time to the first byte
        log(event="request", method=request.method, path=request.url.path, status=status,
            ms=round((time.monotonic() - start) * 1000))


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


@app.get("/readyz")
async def readyz():
    await store.ping()
    await queue.ping()  # either one failing becomes a 503 above
    return {"status": "ok"}


@app.get("/stats")
async def stats():
    return await store.stats()


async def over_quota(client: str) -> bool:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    for key, limit in ((f"quota:{day}:{client}", PER_CLIENT), (f"quota:{day}", TOTAL)):
        await queue.set(key, 0, ex=2 * 86400, nx=True)
        if await queue.incr(key) > limit:
            return True
    return False


app.mount("/assets", StaticFiles(directory=STATIC / "assets", check_dir=False))  # unbuilt UI: the API still works


async def page():
    if not (STATIC / "index.html").exists():
        raise HTTPException(status_code=404, detail="The web app is not built. Run: cd web && npm ci && npm run build")
    # always revalidated: an old copy would point at script files a new build has replaced
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


PAGES = ["/", "/report/{job_id}", "/history", "/how-it-works"]  # React picks the page from the address
for path in PAGES:
    app.add_api_route(path, page, include_in_schema=False)


@app.post("/research", status_code=202)
async def research(request: Request, question: str = ""):
    question = question.strip()
    if not question or len(question) > MAX_QUESTION:
        raise HTTPException(status_code=400, detail=f"Ask a question of 1 to {MAX_QUESTION} characters.")
    if await over_quota(request.client.host):
        raise HTTPException(status_code=429, detail="The daily question limit is reached. Try again tomorrow.")
    job_id = uuid4().hex
    await store.create(job_id, {"status": "queued", "question": question, "progress": []})  # record first, so the worker finds it
    await queue.lpush(QUEUE, job_id)  # the worker process (python -m app.worker) runs it
    return {"job_id": job_id}


async def find_job(job_id: str) -> str:
    # a dependency runs before the endpoint, so the 404 goes out before a stream starts
    if await store.get(job_id) is None:
        raise HTTPException(status_code=404, detail="This report doesn't exist.")
    return job_id


@app.get("/jobs/{job_id}")
async def get_job(job_id: str = Depends(find_job)):
    return await store.get(job_id)


class Feedback(BaseModel):
    claim: int | None = None  # position in result.claims; None = the whole report
    helpful: bool


@app.post("/jobs/{job_id}/feedback", status_code=204)
async def feedback(vote: Feedback, job_id: str = Depends(find_job)):
    claims = (await store.get(job_id)).get("result", {}).get("claims", [])
    if vote.claim is not None and not 0 <= vote.claim < len(claims):
        raise HTTPException(status_code=404, detail="claim not found")
    await store.add_feedback(job_id, "report" if vote.claim is None else str(vote.claim), vote.helpful)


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
