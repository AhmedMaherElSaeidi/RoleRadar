import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import urlsplit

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

# When LinkedIn does not want to talk to us it often does not say "429": it sends us to a login or
# verification page instead. That page is a normal-looking 200, so it has to be recognised or the search
# would end as "found nothing".
CHALLENGE_PATHS = ("/authwall", "/checkpoint", "/uas/login", "/login")
CHALLENGE_WORDS = ("authwall", "captcha", "security verification", "verify you are not a robot")
REDIRECTS = (301, 302, 303, 307, 308)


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


def challenge_reason(resp) -> str | None:
    """Why this answer is a login/verification wall rather than data, or None when it looks like data."""
    try:
        path = urlsplit(str(resp.url)).path.lower()
    except Exception:  # a response built without its request has no url
        path = ""
    if any(path.startswith(p) for p in CHALLENGE_PATHS):
        return "sent the agent to a login page"
    if resp.status_code in REDIRECTS:
        where = urlsplit(resp.headers.get("location", "")).path.lower()
        if any(where.startswith(p) for p in CHALLENGE_PATHS):
            return "redirected the agent to a login page"
    return None


def looks_like_challenge_page(html: str) -> bool:
    """A page with no postings that is really a verification page. Only checked when no cards were found."""
    head = html[:20000].lower()
    return any(word in head for word in CHALLENGE_WORDS)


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
            self._refuse_if_walled(resp, ctx)
            if resp.status_code in (400, 404):
                break  # past the last page
            if resp.status_code != 200:
                raise FetchError(f"LinkedIn search answered HTTP {resp.status_code}")
            cards = parse_cards(resp.text)
            if not cards:
                if looks_like_challenge_page(resp.text):
                    self._refuse(ctx, "showed a verification page instead of results")
                break
            start += len(cards)

            fresh = []
            for card in cards:
                if card.id not in seen and len(seen) + len(fresh) < request.limit_per_query:
                    fresh.append(card)
            seen.update(c.id for c in fresh)

            problems: list[Exception] = []
            async for job in self._open(fresh, request, ctx, problems):
                yield job
            if problems:
                raise problems[0]

    @staticmethod
    def _refuse(ctx: SourceContext, why: str):
        """The site is refusing us: leave it alone for a while and report it as a block."""
        host = urlsplit(SEARCH_URL).hostname or ""
        seconds = ctx.fetcher.pause_host(host)
        note = f". Pausing requests to this site for {seconds:.0f}s" if seconds else ""
        raise BlockedError(f"{host}: LinkedIn {why}{note}")

    def _refuse_if_walled(self, resp, ctx: SourceContext) -> None:
        why = challenge_reason(resp)
        if why:
            self._refuse(ctx, why)

    async def _open(self, cards: list[Card], request: SearchRequest, ctx: SourceContext, problems: list):
        """Yields one job per card, each as soon as it is ready: at once for postings already in the cache, and
        for the rest as soon as their own page arrives (not when the slowest of the page's postings does).

        If LinkedIn refuses a posting page, the card data (title, company, place, link) is kept without the
        description, no further posting pages are requested, and the refusal is added to `problems`
        for the caller to raise once the page's jobs have been delivered.
        """
        gate = asyncio.Semaphore(DETAIL_CONCURRENCY)
        ttl = ctx.settings.detail_cache_ttl_seconds
        blocked: list[BlockedError] = []

        async def one(card: Card) -> Job:
            cached = await ctx.cache.get(f"linkedin:{card.id}", ttl)
            if cached:
                return cached
            job = _job_from_card(card)
            if not request.fetch_details or blocked:
                return job
            async with gate:
                if blocked:  # another posting was refused while this one waited for its turn
                    return job
                try:
                    resp = await ctx.fetcher.get(DETAIL_URL.format(id=card.id))
                    self._refuse_if_walled(resp, ctx)
                except BlockedError as exc:
                    blocked.append(exc)
                    return job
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

        tasks = [asyncio.ensure_future(one(card)) for card in cards]
        unexpected: list[Exception] = []
        try:
            for finished in asyncio.as_completed(tasks):
                try:
                    job = await finished
                except Exception as exc:  # a bug in parsing one posting must not lose the rest
                    unexpected.append(exc)
                    continue
                yield job
        finally:  # the caller stopped early (search full, cancelled): do not leave requests running
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if blocked:
            problems.append(BlockedError(f"{blocked[0]}. Jobs found so far were kept, some without their description"))
        elif unexpected:
            problems.append(unexpected[0])
