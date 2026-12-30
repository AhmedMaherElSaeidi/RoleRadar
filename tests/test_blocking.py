"""What the agent does when a site refuses it: say so, pause that site, and keep what it already found."""
import asyncio

import httpx
import pytest

from job_agent.cache import JobCache
from job_agent.config import Settings
from job_agent.http import BlockedError, Fetcher
from job_agent.main import create_app
from job_agent.models import SearchRequest
from job_agent.sources.base import SourceContext
from job_agent.sources.linkedin import LinkedInSource, challenge_reason, looks_like_challenge_page


def make_settings(**kw):
    base = dict(api_keys="k1", database_path=":memory:", min_delay_seconds=0, delay_jitter_seconds=0,
                retry_backoff_seconds=0, max_retries=1, block_cooldown_seconds=60, _env_file=None)
    return Settings(**{**base, **kw})


class Site:
    """A scripted web server: records every request and answers with `respond(request)`."""

    def __init__(self, respond):
        self.respond, self.requests = respond, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    def count(self, part: str) -> int:
        return sum(part in str(r.url) for r in self.requests)


def fetcher_for(site, **kw):
    return Fetcher(make_settings(**kw), transport=httpx.MockTransport(site))


# ------------------------------------------------------------------ the pause after a block
async def test_a_block_pauses_that_site_and_nothing_more_is_sent():
    site = Site(lambda r: httpx.Response(429, headers={"Retry-After": "0"}))
    fetcher = fetcher_for(site)
    with pytest.raises(BlockedError, match=r"HTTP 429\. Pausing requests to this site for 60s"):
        await fetcher.get("https://example.test/a")
    sent = len(site.requests)
    assert sent == 2  # the first try and one retry

    with pytest.raises(BlockedError, match="paused for another"):
        await fetcher.get("https://example.test/b")
    assert len(site.requests) == sent, "nothing may be sent to a paused site"
    assert fetcher.stats["paused"] == 1
    await fetcher.aclose()


async def test_other_sites_are_not_affected_by_the_pause():
    site = Site(lambda r: httpx.Response(429) if r.url.host == "bad.test" else httpx.Response(200, text="fine"))
    fetcher = fetcher_for(site)
    with pytest.raises(BlockedError):
        await fetcher.get("https://bad.test/")
    assert (await fetcher.get("https://good.test/")).text == "fine"
    await fetcher.aclose()


async def test_the_pause_ends_by_itself():
    state = {"blocked": True}
    site = Site(lambda r: httpx.Response(429) if state["blocked"] else httpx.Response(200, text="back"))
    fetcher = fetcher_for(site, block_cooldown_seconds=0.05, max_retries=0)
    with pytest.raises(BlockedError):
        await fetcher.get("https://example.test/")
    state["blocked"] = False
    with pytest.raises(BlockedError, match="paused"):
        await fetcher.get("https://example.test/")
    await asyncio.sleep(0.08)
    assert (await fetcher.get("https://example.test/")).text == "back"
    await fetcher.aclose()


async def test_a_cooldown_of_zero_turns_the_pause_off():
    site = Site(lambda r: httpx.Response(429))
    fetcher = fetcher_for(site, block_cooldown_seconds=0, max_retries=0)
    for _ in range(2):
        with pytest.raises(BlockedError) as caught:
            await fetcher.get("https://example.test/")
        assert "Pausing" not in str(caught.value)
    assert len(site.requests) == 2
    await fetcher.aclose()


async def test_ordinary_server_errors_do_not_pause_a_site():
    site = Site(lambda r: httpx.Response(503))
    fetcher = fetcher_for(site, max_retries=0)
    with pytest.raises(Exception) as caught:
        await fetcher.get("https://example.test/")
    assert not isinstance(caught.value, BlockedError)
    assert fetcher.pause_remaining("example.test") == 0
    await fetcher.aclose()


# ------------------------------------------------------------------ LinkedIn
def card(i):
    return (
        f'<li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:{i}">'
        f'<a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/dev-at-acme-{i}?trk=x"></a>'
        f'<h3 class="base-search-card__title">Developer {i}</h3><h4 class="base-search-card__subtitle">Acme</h4>'
        f'<span class="job-search-card__location">Cairo, Egypt</span><time datetime="2026-12-20">2 days ago</time>'
        "</div></li>"
    )


DETAIL_HTML = (
    '<div class="show-more-less-html__markup">Build things with React.</div>'
    '<ul><li class="description__job-criteria-item"><h3 class="description__job-criteria-subheader">Seniority level</h3>'
    '<span class="description__job-criteria-text">Entry level</span></li></ul>'
)


def linkedin_site(*, cards=4, detail=lambda r: httpx.Response(200, text=DETAIL_HTML), listing=None):
    def respond(request):
        if "seeMoreJobPostings" in str(request.url):
            if listing:
                return listing(request)
            first = request.url.params.get("start") == "0"
            return httpx.Response(200, text="".join(card(i) for i in range(1, cards + 1)) if first else "")
        return detail(request)

    return Site(respond)


def ctx_for(site, **kw):
    settings = make_settings(**kw)
    return SourceContext(Fetcher(settings, transport=httpx.MockTransport(site)), JobCache(":memory:"), settings)


def request_for(limit=4, details=True):
    return SearchRequest.model_validate({"queries": [{"keywords": "react"}], "limitPerQuery": limit, "fetchDetails": details})


async def collect(ctx, request):
    """Runs the source; returns (jobs_found_before_it_stopped, the_error_or_None)."""
    jobs, error = [], None
    try:
        async for job in LinkedInSource().search(request.queries[0], request, ctx):
            jobs.append(job)
    except Exception as exc:  # noqa: BLE001 - the test wants to look at it
        error = exc
    return jobs, error


async def test_linkedin_normal_search_still_returns_full_jobs():
    ctx = ctx_for(linkedin_site())
    jobs, error = await collect(ctx, request_for())
    assert error is None and len(jobs) == 4
    assert jobs[0].description_text == "Build things with React." and jobs[0].seniority_level == "Entry level"


async def test_a_login_wall_is_reported_as_a_block_not_as_no_results():
    site = linkedin_site(listing=lambda r: httpx.Response(200, text="<html><script>authwall</script></html>"))
    ctx = ctx_for(site)
    jobs, error = await collect(ctx, request_for())
    assert jobs == [] and isinstance(error, BlockedError)
    assert "verification page" in str(error) and "Pausing requests" in str(error)
    assert ctx.fetcher.pause_remaining("www.linkedin.com") > 0


async def test_a_redirect_to_the_login_page_is_a_block():
    wall = lambda r: httpx.Response(302, headers={"Location": "https://www.linkedin.com/authwall?trk=gf"})  # noqa: E731
    jobs, error = await collect(ctx_for(linkedin_site(listing=wall)), request_for())
    assert jobs == [] and isinstance(error, BlockedError) and "login page" in str(error)


async def test_an_empty_results_page_is_still_just_the_end_of_the_list():
    jobs, error = await collect(ctx_for(linkedin_site(cards=0)), request_for())
    assert jobs == [] and error is None


async def test_refused_posting_pages_keep_the_jobs_found_and_stop_asking():
    site = linkedin_site(cards=6, detail=lambda r: httpx.Response(429))
    ctx = ctx_for(site, max_retries=0)
    jobs, error = await collect(ctx, request_for(limit=6))
    assert len(jobs) == 6, "every card is kept, even though no description could be fetched"
    assert all(j.title and j.link and not j.description_text for j in jobs)
    assert isinstance(error, BlockedError) and "kept" in str(error)
    assert site.count("jobPosting/") <= 3, "after the first refusal no more posting pages are requested"
    assert ctx.fetcher.pause_remaining("www.linkedin.com") > 0


async def test_cards_only_mode_never_opens_a_posting():
    site = linkedin_site(detail=lambda r: httpx.Response(429))
    jobs, error = await collect(ctx_for(site), request_for(details=False))
    assert len(jobs) == 4 and error is None and site.count("jobPosting/") == 0


async def test_the_challenge_detectors():
    wall = httpx.Response(200, text="x", request=httpx.Request("GET", "https://www.linkedin.com/authwall?trk=1"))
    fine = httpx.Response(200, text="x", request=httpx.Request("GET", "https://www.linkedin.com/jobs-guest/jobs/api/x"))
    assert challenge_reason(wall) and challenge_reason(fine) is None
    assert challenge_reason(httpx.Response(200, text="x")) is None  # a response with no request attached
    assert looks_like_challenge_page("<html>Please complete the CAPTCHA</html>")
    assert not looks_like_challenge_page("")


# ------------------------------------------------------------------ end to end through the API
async def test_a_blocked_search_ends_as_partial_with_a_readable_error():
    site = linkedin_site(cards=3, detail=lambda r: httpx.Response(429))
    settings = make_settings(max_retries=0)
    fetcher = Fetcher(settings, transport=httpx.MockTransport(site))
    cache = JobCache(":memory:")
    app = create_app(settings, fetcher=fetcher, cache=cache, sources={"linkedin": LinkedInSource()})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", headers={"X-API-Key": "k1"}) as client:
        run = (await client.post("/v1/searches", json={"queries": [{"keywords": "react"}], "limitPerQuery": 3})).json()
        for _ in range(100):
            info = (await client.get(f"/v1/searches/{run['id']}")).json()
            if info["status"] in {"succeeded", "partial", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.05)
        jobs = (await client.get(f"/v1/searches/{run['id']}/jobs")).json()
    await app.state.manager.shutdown()
    await fetcher.aclose()
    cache.close()
    assert info["status"] == "partial" and jobs["total"] == 3
    assert info["errors"][0]["message"].startswith("Blocked: www.linkedin.com: HTTP 429")
    assert "kept" in info["errors"][0]["message"]


async def test_proxy_list_rotates_round_robin_and_retries_on_another_proxy():
    used: list[str | None] = []
    fetcher = Fetcher(make_settings(proxy_urls="http://p1:8080,http://p2:8080", max_retries=1))

    async def fake_send(slot, url, params, headers, json_body):
        used.append(slot.proxy)
        if slot.proxy == "http://p1:8080":
            return httpx.Response(429)
        return httpx.Response(200, text="ok")

    fetcher._send = fake_send
    # First request hits p1 -> 429, immediately retries on p2 -> 200
    assert (await fetcher.get("https://example.test/1")).text == "ok"
    # Second request skips cooled-down p1 and goes straight to p2 -> 200
    assert (await fetcher.get("https://example.test/2")).text == "ok"
    assert used == ["http://p1:8080", "http://p2:8080", "http://p2:8080"]
    await fetcher.aclose()


async def test_proxy_rotate_per_request_sends_connection_close():
    seen_headers: list[str | None] = []
    site = Site(lambda r: (seen_headers.append(r.headers.get("connection")), httpx.Response(200, text="ok"))[1])
    fetcher = fetcher_for(site, proxy_url="http://gw:8080", proxy_rotate_per_request=True)
    assert (await fetcher.get("https://example.test/a")).text == "ok"
    assert seen_headers == ["close"]
    await fetcher.aclose()
