from collections.abc import AsyncIterator

from ..filters import location_matches, parse_when, within_window
from ..http import FetchError
from ..models import Job, SearchQuery, SearchRequest
from ..text import html_to_text
from .base import Source, SourceContext

API_URL = "https://remotive.com/api/remote-jobs"
CACHE_SECONDS = 6 * 3600  # Remotive asks API users to keep requests rare
JOB_TYPES = {
    "full_time": "Full-time",
    "part_time": "Part-time",
    "contract": "Contract",
    "freelance": "Freelance",
    "internship": "Internship",
}


class RemotiveSource(Source):
    name = "remotive"
    label = "Remotive"
    notes = "Remote jobs only. A place name matches postings open to that place or to the whole world."

    async def search(self, query: SearchQuery, request: SearchRequest, ctx: SourceContext) -> AsyncIterator[Job]:
        if request.work_types and "remote" not in request.work_types:
            return
        resp = await ctx.fetcher.get(
            API_URL,
            params={"search": query.keywords, "limit": str(min(500, request.limit_per_query * 4))},
            cache_ttl=CACHE_SECONDS,
        )
        if resp.status_code != 200:
            raise FetchError(f"Remotive answered HTTP {resp.status_code}")

        emitted = 0
        for item in resp.json().get("jobs", []):
            if emitted >= request.limit_per_query:
                break
            if not location_matches(query.location, item.get("candidate_required_location")):
                continue
            if not within_window(parse_when(item.get("publication_date")), request.posted_within_seconds):
                continue
            emitted += 1
            yield Job(
                id=f"remotive:{item['id']}",
                source="remotive",
                title=item.get("title", ""),
                company_name=item.get("company_name", ""),
                location=item.get("candidate_required_location", "") or "Remote",
                posted_at=item.get("publication_date", ""),
                employment_type=JOB_TYPES.get(item.get("job_type", ""), item.get("job_type", "")),
                link=item.get("url", ""),
                description_text=html_to_text(item.get("description")),
            )
