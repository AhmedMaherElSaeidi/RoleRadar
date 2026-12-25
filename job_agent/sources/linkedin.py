import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass

from bs4 import BeautifulSoup

from ..http import BlockedError, FetchError
from ..models import Job, SearchQuery, SearchRequest
from ..text import clean, html_to_text
from .base import Source, SourceContext

# Public "guest" endpoints behind linkedin.com/jobs: no login and no cookies are used.
SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"
WORK_TYPE = {"onsite": "1", "remote": "2", "hybrid": "3"}
RESULT_CAP = 1000  # LinkedIn serves nothing past roughly this many results per search
DETAIL_CONCURRENCY = 3


@dataclass
class Card:
    id: str
    title: str
    company: str
    location: str
    posted: str
    link: str


@dataclass
class Detail:
    description: str = ""
    seniority: str = ""
    employment: str = ""
    applicants: str = ""


def _text(node) -> str:
    return clean(node.get_text(" ")) if node else ""


def parse_cards(html: str) -> list[Card]:
    """Result list HTML -> one Card per posting."""
    cards: list[Card] = []
    for node in BeautifulSoup(html, "lxml").select("div.base-search-card, div.base-card"):
        anchor = node.select_one("a.base-card__full-link")
        href = (anchor.get("href") if anchor else "") or ""
        urn = node.get("data-entity-urn") or ""
        job_id = urn.rsplit(":", 1)[-1] if urn else ""
        if not job_id.isdigit():
            match = re.search(r"-(\d{6,})(?:\?|$)", href.split("?")[0] + "?")
            job_id = match.group(1) if match else ""
        title = _text(node.select_one(".base-search-card__title"))
        if not job_id or not title:
            continue
        when = node.select_one("time")
        cards.append(
            Card(
                id=job_id,
                title=title,
                company=_text(node.select_one(".base-search-card__subtitle")),
                location=_text(node.select_one(".job-search-card__location")),
                posted=(when.get("datetime") or _text(when)) if when else "",
                link=href.split("?")[0] or f"https://www.linkedin.com/jobs/view/{job_id}",
            )
        )
    return cards


def parse_detail(html: str) -> Detail:
    """Posting page HTML -> description and criteria."""
    soup = BeautifulSoup(html, "lxml")
    detail = Detail(description=html_to_text(str(soup.select_one(".show-more-less-html__markup") or "")))
    for item in soup.select("li.description__job-criteria-item"):
        label = _text(item.select_one(".description__job-criteria-subheader")).lower()
        value = _text(item.select_one(".description__job-criteria-text"))
        if label.startswith("seniority"):
            detail.seniority = value
        elif label.startswith("employment"):
            detail.employment = value
    caption = _text(soup.select_one(".num-applicants__caption"))
    count = re.search(r"\d[\d,]*", caption)
    detail.applicants = count.group(0).replace(",", "") if count else ""
    return detail


def _job_from_card(card: Card) -> Job:
    return Job(
        id=f"linkedin:{card.id}",
        source="linkedin",
        title=card.title,
        company_name=card.company,
        location=card.location,
        posted_at=card.posted,
        link=card.link,
    )


class LinkedInSource(Source):
    name = "linkedin"
    label = "LinkedIn"
    notes = "Public guest pages. Postings already opened are cached, so repeat searches only open new ones."

    async def search(self, query: SearchQuery, request: SearchRequest, ctx: SourceContext) -> AsyncIterator[Job]:
        params = {"keywords": query.keywords, "location": query.location or "", "sortBy": "DD"}
        if request.posted_within_seconds:
            params["f_TPR"] = f"r{request.posted_within_seconds}"
        if request.work_types:
            params["f_WT"] = ",".join(WORK_TYPE[w] for w in request.work_types)

        seen: set[str] = set()
        start = 0
        while len(seen) < request.limit_per_query and start < RESULT_CAP:
            resp = await ctx.fetcher.get(SEARCH_URL, params={**params, "start": str(start)})
            if resp.status_code in (400, 404):
                break  # past the last page
            if resp.status_code != 200:
                raise FetchError(f"LinkedIn search answered HTTP {resp.status_code}")
            cards = parse_cards(resp.text)
            if not cards:
                break
            start += len(cards)

            fresh = []
            for card in cards:
                if card.id not in seen and len(seen) + len(fresh) < request.limit_per_query:
                    fresh.append(card)
            seen.update(c.id for c in fresh)

            jobs, problem = await self._open(fresh, request, ctx)
            for job in jobs:
                yield job
            if problem:
                raise problem

    async def _open(self, cards: list[Card], request: SearchRequest, ctx: SourceContext):
        """Turns a page of cards into jobs. Returns (jobs, first_blocking_error_or_None)."""
        gate = asyncio.Semaphore(DETAIL_CONCURRENCY)
        ttl = ctx.settings.detail_cache_ttl_seconds

        async def one(card: Card) -> Job:
            cached = await ctx.cache.get(f"linkedin:{card.id}", ttl)
            if cached:
                return cached
            job = _job_from_card(card)
            if not request.fetch_details:
                return job
            async with gate:
                try:
                    resp = await ctx.fetcher.get(DETAIL_URL.format(id=card.id))
                except BlockedError:
                    raise
                except FetchError:
                    return job  # keep the card data, try the description another time
            if resp.status_code == 200:
                detail = parse_detail(resp.text)
                job.description_text = detail.description
                job.seniority_level = detail.seniority
                job.employment_type = detail.employment
                job.applicants_count = detail.applicants
                if detail.description:
                    await ctx.cache.put(job)
            return job

        results = await asyncio.gather(*(one(c) for c in cards), return_exceptions=True)
        jobs = [r for r in results if isinstance(r, Job)]
        problem = next((r for r in results if isinstance(r, Exception)), None)
        return jobs, problem
