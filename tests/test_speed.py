"""Jobs are handed over as soon as each one is ready, instead of when the slowest posting on a page arrives."""
import asyncio
import time
from contextlib import aclosing

import httpx

from job_agent.cache import JobCache
from job_agent.config import Settings
from job_agent.http import Fetcher
from job_agent.models import Job, SearchRequest
from job_agent.sources.base import SourceContext
from job_agent.sources.linkedin import LinkedInSource


def card(i):
    return (
        f'<li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:{i}">'
        f'<a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/dev-{i}?trk=x"></a>'
        f'<h3 class="base-search-card__title">Developer {i}</h3><h4 class="base-search-card__subtitle">Acme</h4>'
        f'<span class="job-search-card__location">Cairo, Egypt</span><time datetime="2026-12-20">2 days ago</time>'
        "</div></li>"
    )


DETAIL = '<div class="show-more-less-html__markup">Build things with React.</div>'


def setup(delays: dict[int, float], cards=4, *, record=None):
    """A LinkedIn whose posting `n` takes delays.get(n, 0) seconds to answer. `record` collects cancelled requests."""
    settings = Settings(api_keys="k", database_path=":memory:", min_delay_seconds=0, delay_jitter_seconds=0,
                        retry_backoff_seconds=0, max_retries=0, _env_file=None)

    async def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "seeMoreJobPostings" in url:
            first = request.url.params.get("start") == "0"
            return httpx.Response(200, text="".join(card(i) for i in range(1, cards + 1)) if first else "")
        number = int(url.rsplit("/", 1)[1])
        try:
            await asyncio.sleep(delays.get(number, 0))
        except asyncio.CancelledError:
            if record is not None:
                record.append(number)
            raise
        return httpx.Response(200, text=DETAIL)

    fetcher = Fetcher(settings, transport=httpx.MockTransport(handler))
    return SourceContext(fetcher, JobCache(":memory:"), settings)


def request_for(limit=4):
    return SearchRequest.model_validate({"queries": [{"keywords": "react"}], "limitPerQuery": limit, "fetchDetails": True})


async def test_a_slow_posting_does_not_hold_back_the_others():
    ctx = setup({1: 0.4})  # posting 1 is slow, 2 to 4 are quick
    request, arrived, t0 = request_for(), [], time.perf_counter()
    async for job in LinkedInSource().search(request.queries[0], request, ctx):
        arrived.append((job.id.split(":")[1], time.perf_counter() - t0))
    ids = [i for i, _ in arrived]
    assert sorted(ids) == ["1", "2", "3", "4"], "every posting is still delivered"
    assert ids[-1] == "1", "the slow one comes last, not first"
    assert arrived[0][1] < 0.2, "the first job arrived without waiting for the slow posting"
    assert arrived[-1][1] >= 0.35
    await ctx.fetcher.aclose()


async def test_stopping_early_cancels_the_requests_still_in_flight():
    cancelled: list[int] = []
    ctx = setup({1: 5, 2: 0, 3: 5, 4: 5}, record=cancelled)  # only 2 requests per site are in flight at once; 2 is the quick one
    request = request_for()
    started = time.perf_counter()
    async with aclosing(LinkedInSource().search(request.queries[0], request, ctx)) as stream:
        async for job in stream:
            assert job.id == "linkedin:2"
            break  # e.g. the search already has enough jobs
    await asyncio.sleep(0.05)
    assert time.perf_counter() - started < 1, "did not wait for the slow postings"
    assert sorted(cancelled) == [1, 3], "the slow requests in flight were abandoned, not left running"
    await ctx.fetcher.aclose()


async def test_postings_already_in_the_cache_arrive_first_and_cost_no_request():
    ctx = setup({1: 0.2, 2: 0.2, 3: 0.2, 4: 0.2})
    await ctx.cache.put(Job(id="linkedin:3", source="linkedin", title="Cached", link="https://x/3", description_text="Old"))
    request, order = request_for(), []
    async for job in LinkedInSource().search(request.queries[0], request, ctx):
        order.append(job.id)
    assert order[0] == "linkedin:3" and len(order) == 4
    await ctx.fetcher.aclose()


async def test_stats_tell_clients_how_fast_the_agent_is_allowed_to_go():
    from job_agent.main import create_app

    for delay, jitter, expected in [(1.0, 0.5, 1.25), (0.0, 0.0, 0.0), (0.6, 0.2, 0.7)]:
        settings = Settings(api_keys="k1", database_path=":memory:", min_delay_seconds=delay, delay_jitter_seconds=jitter, _env_file=None)
        fetcher = Fetcher(settings, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
        cache = JobCache(":memory:")
        app = create_app(settings, fetcher=fetcher, cache=cache, sources={})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers={"X-API-Key": "k1"}) as client:
            body = (await client.get("/v1/stats")).json()
        await app.state.manager.shutdown()
        await fetcher.aclose()
        cache.close()
        assert body["pacingSeconds"] == expected
        assert {"runs", "requests", "cachedJobs"} <= set(body), "the existing fields are still there"
