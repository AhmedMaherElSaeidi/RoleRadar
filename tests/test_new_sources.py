"""The Wuzzuf, Bayt and Workable parsers against hand-written samples (not captured from the live sites)."""

import httpx

from job_agent.cache import JobCache
from job_agent.config import Settings
from job_agent.http import Fetcher
from job_agent.models import SearchRequest
from job_agent.sources import SourceContext, build_sources
from job_agent.sources.adzuna import resolve_country_and_where
from job_agent.sources.bayt import search_url


async def run(name, handler, settings_kw=None, **request):
    settings = Settings(_env_file=None, min_delay_seconds=0, delay_jitter_seconds=0, max_retries=0, **(settings_kw or {}))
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


def test_adzuna_resolves_country_and_where():
    assert resolve_country_and_where("London, UK", "us") == ("gb", "London")
    assert resolve_country_and_where("United States", "gb") == ("us", "")
    assert resolve_country_and_where("Cairo", "gb") == ("gb", "Cairo")


async def test_adzuna_maps_results_and_paginates():
    def handler(r):
        assert "/v1/api/jobs/gb/search/" in r.url.path
        assert r.url.params["app_id"] == "aid" and r.url.params["app_key"] == "akey"
        page = r.url.path.rsplit("/", 1)[-1]
        if page == "1":
            return httpx.Response(200, json={"results": [{
                "id": "101",
                "title": "Python Dev",
                "company": {"display_name": "Acme"},
                "location": {"display_name": "London, UK"},
                "created": "2026-12-28T10:00:00Z",
                "contract_time": "full_time",
                "redirect_url": "https://adzuna.co.uk/jobs/101",
                "description": "<p>Build APIs</p>",
            }]})
        return httpx.Response(200, json={"results": []})

    [job] = await run(
        "adzuna",
        handler,
        settings_kw={"adzuna_app_id": "aid", "adzuna_app_key": "akey"},
        queries=[{"keywords": "python", "location": "London, UK"}],
    )
    assert job.id == "adzuna:101"
    assert (job.title, job.company_name, job.location, job.employment_type, job.description_text) == (
        "Python Dev", "Acme", "London, UK", "Full-time", "Build APIs"
    )


async def test_jsearch_maps_results_and_headers():
    def handler(r):
        assert r.headers["x-rapidapi-key"] == "rkey"
        assert r.url.params["query"] == "react in Cairo"
        assert r.url.params["date_posted"] == "week"
        return httpx.Response(200, json={"data": [{
            "job_id": "abc123",
            "job_title": "React Dev",
            "employer_name": "Nile Tech",
            "job_city": "Cairo",
            "job_country": "EG",
            "job_is_remote": False,
            "job_posted_at_datetime_utc": "2026-12-28T12:00:00.000Z",
            "job_employment_type": "FULLTIME",
            "job_apply_link": "https://indeed.com/viewjob?jk=abc123",
            "job_description": "Build React apps",
        }]})

    [job] = await run(
        "jsearch",
        handler,
        settings_kw={"jsearch_api_key": "rkey"},
        queries=[{"keywords": "react", "location": "Cairo"}],
        postedWithinSeconds=7 * 86400,
    )
    assert job.id == "jsearch:abc123"
    assert (job.title, job.company_name, job.location, job.employment_type, job.link, job.description_text) == (
        "React Dev", "Nile Tech", "Cairo, EG", "Full-time", "https://indeed.com/viewjob?jk=abc123", "Build React apps"
    )


async def test_api_keyed_sources_require_credentials():
    import pytest
    from job_agent.http import FetchError

    for name in ("adzuna", "jsearch"):
        with pytest.raises(FetchError):
            await run(name, lambda r: httpx.Response(200, json={}))
