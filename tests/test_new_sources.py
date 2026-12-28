"""The Wuzzuf, Bayt and Workable parsers against hand-written samples (not captured from the live sites)."""

import httpx

from job_agent.cache import JobCache
from job_agent.config import Settings
from job_agent.http import Fetcher
from job_agent.models import SearchRequest
from job_agent.sources import SourceContext, build_sources
from job_agent.sources.bayt import search_url


async def run(name, handler, **request):
    settings = Settings(_env_file=None, min_delay_seconds=0, delay_jitter_seconds=0, max_retries=0)
    ctx = SourceContext(Fetcher(settings, transport=httpx.MockTransport(handler)), JobCache(":memory:"), settings)
    req = SearchRequest(**{"queries": [{"keywords": "dev", "location": "Egypt"}], **request})
    source = build_sources([name])[name]
    return [job async for job in source.search(req.queries[0], req, ctx)]


async def test_workable_pages_until_the_limit():
    def handler(r):
        second = "nextPageToken" in r.url.params
        item = {"id": "b" if second else "a", "title": "Dev", "company": {"title": "Acme"}}
        return httpx.Response(200, json={"jobs": [item], "nextPageToken": "t"})

    jobs = await run("workable", handler, limitPerQuery=5)
    assert [j.id for j in jobs] == ["workable:a", "workable:b"]
    assert jobs[0].company_name == "Acme"


async def test_wuzzuf_joins_search_jobs_and_companies():
    def handler(r):
        if r.url.path == "/api/search/job":
            page = 0 if b'"startIndex":0' in r.content.replace(b" ", b"") else 1
            return httpx.Response(200, json={"data": [{"id": "1"}] if page == 0 else []})
        if r.url.path == "/api/company":
            return httpx.Response(200, json={"data": [{"id": "9", "attributes": {"name": "Acme"}}]})
        attrs = {"title": "Dev", "location": {"country": {"name": "Egypt"}}, "description": "<p>Code</p>"}
        rel = {"company": {"data": {"id": "9"}}}
        return httpx.Response(200, json={"data": [{"id": "1", "attributes": attrs, "relationships": rel}]})

    [job] = await run("wuzzuf", handler)
    assert (job.company_name, job.location, job.description_text) == ("Acme", "Egypt", "Code")


async def test_bayt_reads_cards_and_description():
    card = (
        '<ul><li data-js-job data-job-id="7"><h2><a href="/en/egypt/jobs/dev-7/">Dev</a></h2>'
        '<div class="job-company-location-wrapper">Acme</div></li></ul>'
    )
    page = '<script type="application/ld+json">{"@type":"JobPosting","description":"Code"}</script>'

    def handler(r):
        return httpx.Response(200, text=page if r.url.path.endswith("dev-7/") else card)

    [job] = await run("bayt", handler)
    assert (job.title, job.company_name, job.description_text) == ("Dev", "Acme", "Code")


def test_bayt_search_url():
    assert search_url("react developer", "Cairo, Egypt").endswith("/en/egypt/jobs/react-developer-jobs-in-cairo/")
    assert search_url("qa", "Cairo").endswith("/en/international/jobs/qa-jobs-in-cairo/")
