import asyncio
import logging
import random
import time
from collections import Counter
from urllib.parse import urlsplit

import httpx

from .config import Settings

log = logging.getLogger("job_agent.http")

# Statuses that mean "slow down / you are being blocked". Retried with backoff, then reported as blocked.
BLOCKED_STATUSES = {403, 429, 999}


class FetchError(Exception):
    """A request failed for a reason other than being blocked."""


class BlockedError(FetchError):
    """The site is refusing us (rate limit or bot protection). Retrying right away will not help."""


class _HostState:
    def __init__(self, concurrency: int):
        self.sem = asyncio.Semaphore(max(1, concurrency))
        self.lock = asyncio.Lock()
        self.next_at = 0.0


class Fetcher:
    """HTTP client with per-host pacing, retries with backoff, and an optional short-lived response cache."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._s = settings
        self._hosts: dict[str, _HostState] = {}
        self._cache: dict[tuple, tuple[float, httpx.Response]] = {}
        self._paused_until: dict[str, float] = {}  # host -> time.monotonic() until which we leave it alone
        self.stats: Counter[str] = Counter()
        headers = {
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        self._curl = None
        if settings.fetch_backend == "curl_cffi":
            from curl_cffi.requests import AsyncSession  # optional dependency: pip install ".[stealth]"

            self._curl = AsyncSession(
                impersonate="chrome", proxy=settings.proxy_url, timeout=settings.request_timeout_seconds
            )
            self._headers = headers
            self._client = None
        elif transport is not None:
            self._client = httpx.AsyncClient(transport=transport, headers=headers, timeout=settings.request_timeout_seconds)
        else:
            self._client = httpx.AsyncClient(
                headers=headers,
                timeout=settings.request_timeout_seconds,
                follow_redirects=True,
                proxy=settings.proxy_url,
            )

    async def aclose(self) -> None:
        if self._client:
            await self._client.aclose()
        if self._curl:
            await self._curl.close()

    async def _send(self, url: str, params: dict | None, headers: dict | None, json_body: dict | None):
        if self._curl:
            merged = {**self._headers, **(headers or {})}
            if json_body is not None:
                merged.setdefault("Content-Type", "application/json")
                return await self._curl.post(url, params=params, headers=merged, json=json_body)
            return await self._curl.get(url, params=params, headers=merged)
        if json_body is not None:
            return await self._client.post(url, params=params, headers=headers, json=json_body)
        return await self._client.get(url, params=params, headers=headers)

    def pause_remaining(self, host: str) -> float:
        """Seconds left before we send this host anything again (0 when it is not paused)."""
        return max(0.0, self._paused_until.get(host, 0.0) - time.monotonic())

    def pause_host(self, host: str) -> float:
        """Stop sending requests to `host` for `block_cooldown_seconds`. Returns how long it is paused.

        A site that has just refused us stays suspicious for a while: carrying on only makes the block last longer.
        """
        seconds = self._s.block_cooldown_seconds
        if seconds > 0:
            self._paused_until[host] = time.monotonic() + seconds
        return max(0.0, seconds)

    async def _pace(self, state: _HostState) -> None:
        loop = asyncio.get_running_loop()
        async with state.lock:
            now = loop.time()
            wait = state.next_at - now
            gap = self._s.min_delay_seconds + random.uniform(0, self._s.delay_jitter_seconds)
            state.next_at = max(now, state.next_at) + gap
        if wait > 0:
            await asyncio.sleep(wait)

    async def get(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        cache_ttl: float = 0.0,
        json_body: dict | None = None,  # when given, the request is a POST (never cached)
    ):
        """GET with retries. Returns any response below 500 that is not a block; callers check the status code.

        Raises BlockedError when the site keeps refusing us, FetchError for other failures.
        """
        key = (url, tuple(sorted((params or {}).items())))
        if json_body is not None:
            cache_ttl = 0.0
        if cache_ttl:
            hit = self._cache.get(key)
            if hit and hit[0] > time.monotonic():
                self.stats["cache_hits"] += 1
                return hit[1]

        host = urlsplit(url).hostname or ""
        paused = self.pause_remaining(host)
        if paused > 0:
            self.stats["paused"] += 1
            raise BlockedError(f"{host}: paused for another {paused:.0f}s after refusing us, so it can calm down")
        state = self._hosts.setdefault(host, _HostState(self._s.host_concurrency))
        problem, blocked = "no attempt made", False

        for attempt in range(self._s.max_retries + 1):
            retry_after = 0.0
            async with state.sem:
                await self._pace(state)
                self.stats["requests"] += 1
                self.stats[f"requests:{host}"] += 1
                try:
                    resp = await self._send(url, params, headers, json_body)
                except Exception as exc:  # transport level: DNS, timeout, reset ...
                    problem, blocked = f"{type(exc).__name__}: {exc}", False
                else:
                    code = resp.status_code
                    if code in BLOCKED_STATUSES:
                        problem, blocked = f"HTTP {code}", True
                        try:
                            retry_after = min(30.0, float(resp.headers.get("Retry-After", 0)))
                        except ValueError:
                            retry_after = 0.0
                    elif code >= 500:
                        problem, blocked = f"HTTP {code}", False
                    else:
                        if cache_ttl and 200 <= code < 300:
                            self._cache[key] = (time.monotonic() + cache_ttl, resp)
                        return resp
            self.stats["failures"] += 1
            if attempt < self._s.max_retries:
                await asyncio.sleep(max(retry_after, self._s.retry_backoff_seconds * (2**attempt)))

        self.stats["blocked" if blocked else "errors"] += 1
        log.warning("giving up on %s: %s", url, problem)
        if blocked:
            seconds = self.pause_host(host)
            note = f". Pausing requests to this site for {seconds:.0f}s" if seconds else ""
            raise BlockedError(f"{host}: {problem}{note}")
        raise FetchError(f"{host}: {problem}")
