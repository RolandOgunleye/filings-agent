import asyncio

import pytest
from fastapi.testclient import TestClient

import app.main as api
import app.worker as worker


class FakeStore:
    """Same functions as app.store, kept in a dict, so tests need no Postgres."""
    def __init__(self):
        self.jobs = {}

    async def create(self, job_id, job):
        self.jobs[job_id] = job

    async def update(self, job_id, **fields):
        self.jobs[job_id].update(fields)

    async def add_progress(self, job_id, msg):
        self.jobs[job_id]["progress"].append(msg)

    async def get(self, job_id):
        return self.jobs.get(job_id)


class FakeQueue:
    """Named Redis lists; index 0 is the left end. The worker pops from the right."""
    def __init__(self):
        self.lists = {}

    def __getitem__(self, name):
        return self.lists.setdefault(name, [])

    @property
    def items(self):
        return self[worker.QUEUE]

    async def lpush(self, name, value):
        self[name].insert(0, value)

    async def lmove(self, src, dst, wherefrom, whereto):
        if not self[src]:
            return None
        v = self[src].pop(0 if wherefrom == "LEFT" else -1)
        self[dst].insert(0, v) if whereto == "LEFT" else self[dst].append(v)
        return v


@pytest.fixture
def client(monkeypatch):
    store, queue = FakeStore(), FakeQueue()  # each test starts with no jobs; API and worker share them
    for mod in (api, worker):
        monkeypatch.setattr(mod, "store", store)
        monkeypatch.setattr(mod, "queue", queue)
    return TestClient(api.app)  # not used as a context manager, so the lifespan (store.init) never runs


def fake_agent(monkeypatch, result=None, crash=None):
    """Replace the real agent so tests need no Gemini key, network, or quota."""
    async def run(question, on_progress):
        await on_progress("planning")
        if crash:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [RuntimeError(crash)])
        return result or {"claims": [], "errors": []}
    monkeypatch.setattr(worker, "run", run)


def test_post_returns_202_with_job_id(client, monkeypatch):
    fake_agent(monkeypatch)
    r = client.post("/research", params={"question": "Apple revenue?"})
    assert r.status_code == 202
    assert api.queue.items == [r.json()["job_id"]]  # queued for the worker, not run by the API
    assert client.get(f"/jobs/{r.json()['job_id']}").json()["status"] == "queued"


def test_unknown_job_is_404(client):
    assert client.get("/jobs/nope").status_code == 404


def post_and_work(client) -> str:
    """POST a question, then do what the worker process does with the queued id."""
    job_id = client.post("/research", params={"question": "Apple revenue?"}).json()["job_id"]
    asyncio.run(worker.work(job_id))
    return job_id


def submit(client) -> dict:
    """POST a question, run it, and return the job as GET sees it."""
    return client.get(f"/jobs/{post_and_work(client)}").json()


def test_finished_job_is_done_with_progress(client, monkeypatch):
    fake_agent(monkeypatch, result={"claims": [], "errors": ["none"]})
    job = submit(client)
    assert job["status"] == "done"
    assert job["progress"] == ["planning"]
    assert job["result"] == {"claims": [], "errors": ["none"]}


def test_events_stream_progress_then_final_status(client, monkeypatch):
    fake_agent(monkeypatch)
    job_id = post_and_work(client)
    r = client.get(f"/jobs/{job_id}/events")
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.text == 'data: "planning"\n\ndata: "done"\n\n'
    assert client.get("/jobs/nope/events").status_code == 404


def test_crashing_agent_marks_job_failed(client, monkeypatch):
    fake_agent(monkeypatch, crash="Gemini down")
    job = submit(client)
    assert job["status"] == "failed"
    assert job["error"] == "Gemini down"
    assert "result" not in job


def test_worker_requeues_only_its_own_unfinished_job(client):
    q = worker.queue
    q[worker.QUEUE].append("new")
    q[worker.PROCESSING].append("dead")            # this worker died mid-run
    q["jobs:processing:other"].append("busy")       # another live worker's job
    asyncio.run(worker.recover())
    assert q.items == ["new", "dead"]  # right end = popped next
    assert q[worker.PROCESSING] == [] and q["jobs:processing:other"] == ["busy"]


def test_home_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "<title>Filings Agent</title>" in r.text
