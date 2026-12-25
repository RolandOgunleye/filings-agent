"""Async SEC EDGAR client: declared User-Agent, shared rate limit, cache, retry."""
import asyncio
import hashlib
import os
import random
import re
import sqlite3
import time
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import httpx
import redis.asyncio as redis

RATE = 8.0          # SEC limit is 10 req/s; stay under it
MAX_ATTEMPTS = 4
RETRY_STATUS = {429, 500, 502, 503, 504}


class TokenBucket:
    """Limits one process. RedisBucket below limits several."""
    def __init__(self, rate: float, capacity: float = 1.0):
        self.rate, self.capacity = rate, capacity
        self.tokens, self.updated = capacity, time.monotonic()
        self.lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self.lock:  # one waiter at a time keeps the spacing fair
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)


class RedisBucket:
    """The same limit shared by every process using this Redis: each caller atomically books the next free slot."""
    BOOK = """local t = redis.call('TIME')
local now = t[1] + t[2] / 1e6
local slot = math.max(now, tonumber(redis.call('GET', KEYS[1]) or 0))
redis.call('SET', KEYS[1], string.format('%.6f', slot + ARGV[1]), 'EX', 60)
return tostring(slot - now)"""

    def __init__(self, url: str, rate: float, key: str = "sec:next_slot"):
        self.redis, self.rate, self.key = redis.from_url(url), rate, key

    async def acquire(self) -> None:
        await asyncio.sleep(float(await self.redis.eval(self.BOOK, 1, self.key, 1 / self.rate)))


def ttl_for(url: str) -> float | None:
    """None = never expires. Archived filing documents are immutable."""
    p = urlsplit(url)
    if p.netloc.endswith("sec.gov") and p.path.startswith("/Archives/"):
        return None
    if "/api/xbrl/" in p.path:
        return 6 * 3600
    return 3600  # submissions/filing lists change when a company files


def cache_key(method: str, url: str) -> str:
    p = urlsplit(url)
    query = urlencode(sorted(parse_qsl(p.query)))
    norm = urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path, query, ""))
    return hashlib.sha256(f"{method.upper()} {norm}".encode()).hexdigest()


class EdgarError(Exception):
    pass


class EdgarClient:
    def __init__(self, cache_path: str | None = None, user_agent: str | None = None):
        ua = user_agent or os.environ.get("SEC_USER_AGENT")
        if not ua or not re.fullmatch(r"\S.*\s\S+@\S+", ua.strip()):  # app name + contact email
            raise EdgarError("Set SEC_USER_AGENT to 'Name contact@email' (SEC requires it)")
        self.http = httpx.AsyncClient(headers={"User-Agent": ua}, timeout=30, follow_redirects=True)
        url = os.environ.get("REDIS_URL")
        self.bucket = RedisBucket(url, RATE) if url else TokenBucket(RATE)
        # shortcut: local sqlite cache; move to Postgres when the jobs DB exists
        self.db = sqlite3.connect(cache_path or os.environ.get("EDGAR_CACHE", "edgar_cache.sqlite"))
        self.db.execute("CREATE TABLE IF NOT EXISTS cache (k TEXT PRIMARY KEY, body BLOB, expires REAL)")

    async def get(self, url: str) -> bytes:
        key = cache_key("GET", url)
        row = self.db.execute("SELECT body, expires FROM cache WHERE k=?", (key,)).fetchone()
        if row and (row[1] is None or row[1] > time.time()):
            return row[0]
        body = await self._fetch(url)
        ttl = ttl_for(url)
        self.db.execute("REPLACE INTO cache VALUES (?,?,?)",
                        (key, body, None if ttl is None else time.time() + ttl))
        self.db.commit()
        return body

    async def _fetch(self, url: str) -> bytes:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            await self.bucket.acquire()
            try:
                r = await self.http.get(url)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                if attempt == MAX_ATTEMPTS:
                    raise EdgarError(f"{url}: {e!r}") from e
                await asyncio.sleep(_backoff(attempt))
                continue
            if r.status_code < 400:
                return r.content
            if r.status_code not in RETRY_STATUS or attempt == MAX_ATTEMPTS:
                # 400/403/404 can't be fixed by retrying; retrying 403 can deepen an SEC block
                raise EdgarError(f"{url}: HTTP {r.status_code}")
            await asyncio.sleep(_retry_after(r) or _backoff(attempt))
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        await self.http.aclose()
        self.db.close()


def _backoff(attempt: int) -> float:
    return random.uniform(0, min(30, 2 ** attempt))  # full jitter


def _retry_after(r: httpx.Response) -> float | None:
    try:
        return min(60.0, float(r.headers["Retry-After"]))
    except (KeyError, ValueError):
        return None  # missing or HTTP-date form: fall back to backoff
