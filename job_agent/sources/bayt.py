import json
import re
from collections.abc import AsyncIterator
from urllib.parse import quote, urljoin

from bs4 import BeautifulSoup

from ..filters import parse_when, within_window
from ..http import BlockedError, FetchError
from ..models import Job, SearchQuery, SearchRequest
from ..text import clean, html_to_text
from .base import Source, SourceContext
from .linkedin import looks_like_challenge_page

BASE_URL = "https://www.bayt.com"
MAX_PAGES = 50
REMOTE_FILTER = {"remote": "1", "hybrid": "2"}
COUNTRIES = {
    "egypt": "egypt", "uae": "uae", "united arab emirates": "uae", "saudi arabia": "saudi-arabia",
    "ksa": "saudi-arabia", "qatar": "qatar", "kuwait": "kuwait", "oman": "oman", "bahrain": "bahrain",
    "jordan": "jordan", "lebanon": "lebanon", "iraq": "iraq", "morocco": "morocco",
}


def _slug(text: str) -> str:
    return quote("-".join(text.lower().replace("/", " ").split()), safe="")


def search_url(keywords: str, location: str | None) -> str:
    parts = [p.strip() for p in (location or "").split(",") if p.strip()]
    country = COUNTRIES.get(parts[-1].lower()) if parts else None
    city = parts[0] if parts and (len(parts) > 1 or not country) else None
    tail = f"jobs-in-{_slug(city)}" if city else "jobs"
    return f"{BASE_URL}/en/{country or 'international'}/jobs/{_slug(keywords)}-{tail}/"


def parse_cards(html: str) -> list[dict]:
    cards = []
    for node in BeautifulSoup(html, "lxml").select("li[data-js-job]"):
        link = node.select_one("h2 a[href]")
        job_id = node.get("data-job-id")
        if not link or not job_id:
            continue
        company = node.select_one("h2 + div.job-company-location-wrapper")
        place = node.select_one("dt.jb-label-location")
        stamp = node.select_one("[data-automation-jobactivedate]")
        raw = stamp.get("data-automation-jobactivedate", "") if stamp else ""
        remote = node.select_one("dt.jb-label-remote")
        cards.append({
            "id": str(job_id),
            "title": clean(link.get_text(" ")),
            "company": clean(company.get_text(" ")) if company else "",
            "location": ", ".join(clean(s.get_text()) for s in place.find_all("span")) if place else "",
            "posted": parse_when(int(raw)) if raw.isdecimal() else None,
            "remote": bool(remote) and clean(remote.get_text()) == "Remote",
            "link": urljoin(BASE_URL, link["href"]),
        })
    return cards


def parse_description(html: str) -> str:
    """The job page carries a schema.org JobPosting block."""
    for script in BeautifulSoup(html, "lxml").select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            return html_to_text(data.get("description"))
    return ""


class BaytSource(Source):
    name = "bayt"
    label = "Bayt"
    notes = "Middle East. Write the place as City, Country (or just the country)."

    async def search(self, query: SearchQuery, request: SearchRequest, ctx: SourceContext) -> AsyncIterator[Job]:
        # the site filters by one remote type per search; with "onsite" asked for we search unfiltered
        wanted = request.work_types
        filters = [REMOTE_FILTER[w] for w in wanted] if wanted and "onsite" not in wanted else [None]
        url = search_url(query.keywords, query.location)
        seen: set[str] = set()
        emitted = 0
        blocked: BlockedError | None = None

        for remote_filter in filters:
            for page in range(1, MAX_PAGES + 1):
                params = {"page": str(page), "options[sort][]": "d"}
                if remote_filter:
                    params["filters[remote_working_type][]"] = remote_filter
                resp = await ctx.fetcher.get(url, params=params)
                if resp.status_code == 404:
                    break
                if resp.status_code != 200:
                    raise FetchError(f"Bayt answered HTTP {resp.status_code}")
                cards = parse_cards(resp.text)
                if not cards and re.search(r"just a moment|cf-challenge", resp.text, re.I) or (
                    not cards and looks_like_challenge_page(resp.text)
                ):
                    raise BlockedError("www.bayt.com: Bayt showed a verification page instead of results")
                fresh = [c for c in cards if c["id"] not in seen]
                if not fresh:
                    break
                for card in fresh:
                    seen.add(card["id"])
                    if not within_window(card["posted"], request.posted_within_seconds):
                        continue
                    if wanted and card["remote"] and "remote" not in wanted:
                        continue
                    job = await ctx.cache.get(f"bayt:{card['id']}", ctx.settings.detail_cache_ttl_seconds)
                    if not job:
                        job = Job(
                            id=f"bayt:{card['id']}",
                            source="bayt",
                            title=card["title"],
                            company_name=card["company"],
                            location=card["location"],
                            posted_at=card["posted"].isoformat() if card["posted"] else "",
                            link=card["link"],
                        )
                        if request.fetch_details and not blocked:
                            try:
                                detail = await ctx.fetcher.get(card["link"])
                                if detail.status_code == 200:
                                    job.description_text = parse_description(detail.text)
                            except BlockedError as exc:
                                blocked = exc  # keep the card data, open no more job pages
                            except FetchError:
                                pass
                            if job.description_text:
                                await ctx.cache.put(job)
                    yield job
                    emitted += 1
                    if emitted >= request.limit_per_query:
                        break
                if blocked:
                    raise BlockedError(f"{blocked}. Jobs found so far were kept, some without their description")
                if emitted >= request.limit_per_query:
                    return
