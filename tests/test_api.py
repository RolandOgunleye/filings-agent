import pytest
from fastapi.testclient import TestClient

import app.main as api


@pytest.fixture
def client():
    api.jobs.clear()  # each test starts with no jobs
    return TestClient(api.app)


def fake_agent(monkeypatch, result=None, crash=None):
    """Replace the real agent so tests need no Gemini key, network, or quota."""
    async def run(question, on_progress=print):
        on_progress("planning")
        if crash:
            raise RuntimeError(crash)
        return result or {"claims": [], "errors": []}
    monkeypatch.setattr(api, "run", run)


def test_post_returns_202_with_job_id(client, monkeypatch):
    fake_agent(monkeypatch)
    r = client.post("/research", params={"question": "Apple revenue?"})
    assert r.status_code == 202
    assert "job_id" in r.json()


def test_unknown_job_is_404(client):
    assert client.get("/jobs/nope").status_code == 404


def submit(client) -> dict:
    """POST a question and return the job as GET sees it (TestClient runs the background task first)."""
    job_id = client.post("/research", params={"question": "Apple revenue?"}).json()["job_id"]
    return client.get(f"/jobs/{job_id}").json()


def test_finished_job_is_done_with_progress(client, monkeypatch):
    fake_agent(monkeypatch, result={"claims": [], "errors": ["none"]})
    job = submit(client)
    assert job["status"] == "done"
    assert job["progress"] == ["planning"]
    assert job["result"] == {"claims": [], "errors": ["none"]}


def test_events_stream_progress_then_final_status(client, monkeypatch):
    fake_agent(monkeypatch)
    job_id = client.post("/research", params={"question": "Apple revenue?"}).json()["job_id"]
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
