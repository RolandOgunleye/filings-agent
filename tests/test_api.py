import asyncio

import pytest
from fastapi.testclient import TestClient

import app.main as api
import app.worker as worker
from redis.exceptions import TimeoutError as RedisTimeout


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

    async def add_feedback(self, job_id, target, helpful):
        self.jobs[job_id].setdefault("feedback", {})[target] = helpful

    async def ping(self):
        pass

    async def get(self, job_id):
        return self.jobs.get(job_id)


class FakeQueue:
    """Named Redis lists; index 0 is the left end. The worker pops from the right."""
    def __init__(self):
        self.lists = {}
        self.counts = {}

    async def set(self, key, value, ex, nx):
        self.counts.setdefault(key, value)

    async def incr(self, key):
        self.counts[key] += 1
        return self.counts[key]

    async def ping(self):
        pass

    def __getitem__(self, name):
        return self.lists.setdefault(name, [])

    @property
    def items(self):
        return self[worker.QUEUE]

    async def lpush(self, name, value):
        self[name].insert(0, value)

    async def lrem(self, name, count, value):
        self[name].remove(value)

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


def test_every_page_address_serves_the_react_app(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "STATIC", tmp_path)
    assert "npm run build" in client.get("/").json()["detail"]
    (tmp_path / "index.html").write_text("<title>Filings Agent</title>")
    for path in ("/", "/report/abc", "/history", "/how-it-works"):
        assert "<title>Filings Agent</title>" in client.get(path).text
    assert client.get("/nope").status_code == 404


def test_bad_questions_are_400_and_not_queued(client):
    for q in ("", "   ", "x" * (api.MAX_QUESTION + 1)):
        assert client.post("/research", params={"question": q}).status_code == 400
    assert client.post("/research").status_code == 400
    assert api.queue.items == []


def test_daily_quota_is_429(client, monkeypatch):
    monkeypatch.setattr(api, "PER_CLIENT", 1)
    assert client.post("/research", params={"question": "a"}).status_code == 202
    assert client.post("/research", params={"question": "b"}).status_code == 429
    monkeypatch.setattr(api, "PER_CLIENT", 99)
    monkeypatch.setattr(api, "TOTAL", 1)
    assert client.post("/research", params={"question": "c"}).status_code == 429
    assert len(api.queue.items) == 1


def test_health_and_a_clean_503_when_redis_is_down(client, monkeypatch):
    assert client.get("/healthz").status_code == client.get("/readyz").status_code == 200

    async def down(*a, **k):
        raise api.RedisError("connection refused at 10.0.0.5")
    monkeypatch.setattr(api.queue, "ping", down)
    r = client.get("/readyz")
    assert r.status_code == 503 and "10.0.0.5" not in r.text
    assert client.get("/healthz").status_code == 200  # the process itself is fine


def test_feedback_on_a_claim_and_on_the_report(client, monkeypatch):
    fake_agent(monkeypatch, result={"claims": [{"text": "x"}], "errors": []})
    job_id = post_and_work(client)
    url = f"/jobs/{job_id}/feedback"
    assert client.post(url, json={"claim": 0, "helpful": False}).status_code == 204
    assert client.post(url, json={"helpful": True}).status_code == 204
    assert client.post(url, json={"claim": 1, "helpful": False}).status_code == 404
    assert client.post("/jobs/nope/feedback", json={"helpful": True}).status_code == 404
    assert client.get(f"/jobs/{job_id}").json()["feedback"] == {"0": False, "report": True}


def test_job_that_keeps_killing_the_worker_is_given_up(client, monkeypatch):
    fake_agent(monkeypatch)
    job_id = client.post("/research", params={"question": "a"}).json()["job_id"]
    worker.store.jobs[job_id]["attempts"] = worker.MAX_ATTEMPTS  # it died this many times without finishing
    asyncio.run(worker.work(job_id))
    job = client.get(f"/jobs/{job_id}").json()
    assert job["status"] == "failed" and "gave up" in job["error"]


def test_stuck_job_times_out(client, monkeypatch):
    async def hang(question, on_progress):
        await asyncio.sleep(60)
    monkeypatch.setattr(worker, "run", hang)
    monkeypatch.setattr(worker, "JOB_TIMEOUT", 0.05)
    job = submit(client)
    assert job["status"] == "failed" and job["error"] == "TimeoutError" and job["latency_ms"] < 5000


def test_worker_survives_a_redis_timeout_and_never_reruns_a_finished_job(client, monkeypatch):
    class Stop(Exception):
        pass

    q, ran, pops = worker.queue, [], []
    for status in ("queued", "done"):
        worker.store.jobs[status] = {"status": status, "question": "q", "progress": []}

    async def run(question, on_progress):
        ran.append(question)
        return {}

    async def blmove(src, dst, timeout, *ends):
        pops.append(1)
        if len(pops) == 1:  # Redis claimed both jobs, but the reply never came
            q[dst].extend(["done", "queued"])
            raise RedisTimeout("Timeout reading from localhost:6379")
        if not q[src]:
            raise Stop
        q[dst].insert(0, q[src].pop())
        return q[dst][0]

    async def init():
        pass
    monkeypatch.setattr(worker, "run", run)
    monkeypatch.setenv("REDIS_URL", worker.REDIS_URL)  # main() sets it for the child process: undo that after the test
    monkeypatch.setattr(worker, "RETRY_DELAY", 0)
    monkeypatch.setattr(q, "blmove", blmove, raising=False)
    monkeypatch.setattr(worker.store, "init", init, raising=False)
    with pytest.raises(Stop):
        asyncio.run(worker.main())
    assert ran == ["q"] and worker.store.jobs["queued"]["status"] == "done" and q[worker.PROCESSING] == []


def test_job_survives_postgres_going_down_while_it_reports_progress(client, monkeypatch):
    fake_agent(monkeypatch)

    async def down(job_id, msg):
        raise worker.psycopg.OperationalError("terminating connection")
    monkeypatch.setattr(worker.store, "add_progress", down)
    assert submit(client)["status"] == "done"
