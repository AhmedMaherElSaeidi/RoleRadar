import asyncio
import logging
import random
import time
from collections import Counter
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .config import DEFAULT_UA, Settings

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


@dataclass
class _ProxySlot:
    proxy: str | None
    client: httpx.AsyncClient | None = None
    curl: object | None = None


class Fetcher:
    """HTTP client with per-host/per-proxy pacing, round-robin proxy rotation, retries, and response caching."""

    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._s = settings
        self._hosts: dict[tuple[str, str | None], _HostState] = {}
        self._cache: dict[tuple, tuple[float, httpx.Response]] = {}
        self._paused_until: dict[tuple[str, str | None], float] = {}  # (host, proxy) -> monotonic deadline
        self._next_slot = 0
        self.stats: Counter[str] = Counter()
        headers = {
            "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if settings.fetch_backend != "curl_cffi" or settings.user_agent != DEFAULT_UA:
            headers["User-Agent"] = settings.user_agent
        self._headers = headers
        proxies: list[str | None] = list(settings.proxy_list) or [None]
        self._slots: list[_ProxySlot] = []

        if settings.fetch_backend == "curl_cffi":
            from curl_cffi.requests import AsyncSession  # optional dependency: pip install ".[stealth]"

            for proxy in proxies:
                self._slots.append(
                    _ProxySlot(
                        proxy=proxy,
                        curl=AsyncSession(
                            impersonate="chrome",
                            proxy=proxy,
                            timeout=settings.request_timeout_seconds,
                        ),
                    )
                )
        elif transport is not None:
            for proxy in proxies:
                self._slots.append(
                    _ProxySlot(
                        proxy=proxy,
                        client=httpx.AsyncClient(
                            transport=transport,
                            headers=headers,
                            timeout=settings.request_timeout_seconds,
                        ),
                    )
                )
        else:
            limits = httpx.Limits(max_keepalive_connections=0) if settings.proxy_rotate_per_request else httpx.Limits()
            for proxy in proxies:
                self._slots.append(
                    _ProxySlot(
                        proxy=proxy,
                        client=httpx.AsyncClient(
                            headers=headers,
                            timeout=settings.request_timeout_seconds,
                            follow_redirects=True,
                            proxy=proxy,
                            limits=limits,
                        ),
                    )
                )

    async def aclose(self) -> None:
        for slot in self._slots:
            if slot.client:
                await slot.client.aclose()
            if slot.curl:
                await slot.curl.close()

    async def _send(self, slot: _ProxySlot, url: str, params: dict | None, headers: dict | None, json_body: dict | None):
        extra = dict(headers or {})
        if self._s.proxy_rotate_per_request:
            extra.setdefault("Connection", "close")
        if slot.curl:
            merged = {**self._headers, **extra}
            if json_body is not None:
                merged.setdefault("Content-Type", "application/json")
                return await slot.curl.post(url, params=params, headers=merged, json=json_body)
            return await slot.curl.get(url, params=params, headers=merged)
        if json_body is not None:
            return await slot.client.post(url, params=params, headers=extra or None, json=json_body)
        return await slot.client.get(url, params=params, headers=extra or None)

    def _slot_pause_remaining(self, host: str, proxy: str | None) -> float:
        return max(0.0, self._paused_until.get((host, proxy), 0.0) - time.monotonic())

    def _pause_slot(self, host: str, proxy: str | None) -> float:
        seconds = self._s.block_cooldown_seconds
        if seconds > 0:
            self._paused_until[(host, proxy)] = time.monotonic() + seconds
        return max(0.0, seconds)

    def pause_remaining(self, host: str) -> float:
        """Seconds left before at least one proxy/path can reach `host` again (0 when available)."""
        now = time.monotonic()
        remaining = [max(0.0, self._paused_until.get((host, slot.proxy), 0.0) - now) for slot in self._slots]
        return min(remaining) if remaining else 0.0

    def pause_host(self, host: str) -> float:
        """Stop sending requests to `host` across all proxies for `block_cooldown_seconds`."""
        seconds = self._s.block_cooldown_seconds
        if seconds > 0:
            deadline = time.monotonic() + seconds
            for slot in self._slots:
                self._paused_until[(host, slot.proxy)] = deadline
        return max(0.0, seconds)

    def _has_available_slot(self, host: str) -> bool:
        return any(self._slot_pause_remaining(host, slot.proxy) == 0.0 for slot in self._slots)

    def _pick_slot(self, host: str) -> _ProxySlot | None:
        total = len(self._slots)
        for offset in range(total):
            idx = (self._next_slot + offset) % total
            slot = self._slots[idx]
            if self._slot_pause_remaining(host, slot.proxy) == 0.0:
                self._next_slot = (idx + 1) % total
                return slot
        return None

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
        """GET with per-request proxy rotation and retries.

        Raises BlockedError when all proxies/paths for the site are refusing us, FetchError for other failures.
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

        problem, blocked = "no attempt made", False
        multi_proxy = len(self._slots) > 1

        for attempt in range(self._s.max_retries + 1):
            slot = self._pick_slot(host)
            if slot is None:
                break
            state = self._hosts.setdefault((host, slot.proxy), _HostState(self._s.host_concurrency))
            retry_after = 0.0
            async with state.sem:
                await self._pace(state)
                self.stats["requests"] += 1
                self.stats[f"requests:{host}"] += 1
                try:
                    resp = await self._send(slot, url, params, headers, json_body)
                except Exception as exc:  # transport level: DNS, timeout, reset ...
                    problem, blocked = f"{type(exc).__name__}: {exc}", False
                else:
                    code = resp.status_code
                    if code in BLOCKED_STATUSES:
                        problem, blocked = f"HTTP {code}", True
                        if multi_proxy:
                            self._pause_slot(host, slot.proxy)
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
                if multi_proxy and blocked and self._has_available_slot(host):
                    continue  # immediately try a different proxy without sleeping
                await asyncio.sleep(max(retry_after, self._s.retry_backoff_seconds * (2**attempt)))

        self.stats["blocked" if blocked else "errors"] += 1
        log.warning("giving up on %s: %s", url, problem)
        if blocked:
            seconds = self.pause_remaining(host) if multi_proxy and self.pause_remaining(host) > 0 else self.pause_host(host)
            note = f". Pausing requests to this site for {seconds:.0f}s" if seconds else ""
            raise BlockedError(f"{host}: {problem}{note}")
        raise FetchError(f"{host}: {problem}")
