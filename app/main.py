import asyncio
from uuid import uuid4

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException
from fastapi.sse import EventSourceResponse

from agents.graph import run

app = FastAPI()
jobs = {}  # job_id -> job record; lives only while the server runs


async def work(job_id: str):
    job = jobs[job_id]
    job["status"] = "running"
    try:
        job["result"] = await run(job["question"], on_progress=job["progress"].append)
        job["status"] = "done"
    except Exception as e:  # noqa: BLE001 — any crash must end as a failed job, not a stuck "running" one
        job["status"] = "failed"
        job["error"] = str(e)


@app.post("/research", status_code=202)
async def research(question: str, background: BackgroundTasks):
    job_id = uuid4().hex
    jobs[job_id] = {"status": "queued", "question": question, "progress": []}
    background.add_task(work, job_id)
    return {"job_id": job_id}


def find_job(job_id: str) -> dict:
    # a dependency runs before the endpoint, so the 404 goes out before a stream starts
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="job not found")
    return jobs[job_id]


@app.get("/jobs/{job_id}")
async def get_job(job: dict = Depends(find_job)):
    return job


@app.get("/jobs/{job_id}/events", response_class=EventSourceResponse)
async def job_events(job: dict = Depends(find_job)):
    sent = 0
    while True:
        finished = job["status"] in ("done", "failed")  # read before sending: anything appended later is caught next loop
        new = job["progress"][sent:]
        for msg in new:
            yield msg
        sent += len(new)
        if finished:
            yield job["status"]
            return
        await asyncio.sleep(0.5)
