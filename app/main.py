from uuid import uuid4

from fastapi import BackgroundTasks, FastAPI, HTTPException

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


@app.get("/jobs/{job_id}")
async def get_job(job_id: str):
    if job_id not in jobs:
        raise HTTPException(status_code=404, detail="job not found")
    return jobs[job_id]
