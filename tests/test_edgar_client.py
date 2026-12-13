import asyncio
import time

import httpx

from mcp_server.edgar_client import EdgarClient, EdgarError, TokenBucket, cache_key, ttl_for


def test_cache_key_normalizes():
    assert cache_key("get", "HTTPS://Data.SEC.gov/x?b=2&a=1#f") == cache_key("GET", "https://data.sec.gov/x?a=1&b=2")


def test_ttl():
    assert ttl_for("https://www.sec.gov/Archives/edgar/data/1/a.htm") is None
    assert ttl_for("https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json") == 6 * 3600
    assert ttl_for("https://data.sec.gov/submissions/CIK0000000001.json") == 3600


def test_bucket_rate():
    async def run():
        b = TokenBucket(rate=20)
        t = time.monotonic()
        await asyncio.gather(*(b.acquire() for _ in range(11)))
        return time.monotonic() - t
    assert asyncio.run(run()) >= 0.45  # 10 waits at 20/s


def _client(tmp_path, handler):
    c = EdgarClient(str(tmp_path / "c.sqlite"), user_agent="Test test@example.com")
    c.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return c


def test_retries_then_caches(tmp_path, monkeypatch):
    monkeypatch.setattr("mcp_server.edgar_client._backoff", lambda a: 0)
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(503 if len(calls) < 3 else 200, content=b"ok")

    async def run():
        c = _client(tmp_path, handler)
        url = "https://www.sec.gov/Archives/edgar/data/1/a.htm"
        assert await c.get(url) == b"ok"
        assert await c.get(url) == b"ok"  # served from cache
        await c.aclose()
    asyncio.run(run())
    assert len(calls) == 3


def test_user_agent_required(tmp_path, monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    for bad in (None, "test@example.com", "FilingsAgent"):
        try:
            EdgarClient(str(tmp_path / "c.sqlite"), user_agent=bad)
        except EdgarError:
            continue
        raise AssertionError(f"accepted {bad!r}")


def test_403_fails_fast(tmp_path):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(403)

    async def run():
        c = _client(tmp_path, handler)
        try:
            await c.get("https://data.sec.gov/submissions/CIK1.json")
        except EdgarError:
            pass
        else:
            raise AssertionError("expected EdgarError")
        await c.aclose()
    asyncio.run(run())
    assert len(calls) == 1
