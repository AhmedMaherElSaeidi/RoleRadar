from collections.abc import AsyncIterator

from ..filters import parse_when, within_window
from ..http import FetchError
from ..models import Job, SearchQuery, SearchRequest
from ..text import clean, html_to_text
from .base import Source, SourceContext

API_URL = "https://jobs.workable.com/api/v1/jobs"
WORKPLACE = {"onsite": "on_site", "remote": "remote", "hybrid": "hybrid"}
MAX_PAGES = 50  # 20 jobs a page


class WorkableSource(Source):
    name = "workable"
    label = "Workable"
    notes = "Employers that hire through Workable. Results are ordered by relevance."

    async def search(self, query: SearchQuery, request: SearchRequest, ctx: SourceContext) -> AsyncIterator[Job]:
        params = {"query": query.keywords}
        if query.location:
            params["location"] = query.location
        wanted = {WORKPLACE[w] for w in request.work_types}
        if len(wanted) == 1:
            params["workplace"] = next(iter(wanted))
        if request.posted_within_seconds:
            params["day_range"] = str(-(-request.posted_within_seconds // 86400))  # rounded up

        seen: set[str] = set()
        emitted = 0
        for _ in range(MAX_PAGES):
            resp = await ctx.fetcher.get(API_URL, params=dict(params))
            if resp.status_code != 200:
                raise FetchError(f"Workable answered HTTP {resp.status_code}")
            data = resp.json()
            items = [i for i in data.get("jobs") or [] if str(i.get("id")) not in seen]
            if not items:
                return
            for item in items:
                seen.add(str(item.get("id")))
                if wanted and item.get("workplace") and item["workplace"] not in wanted:
                    continue
                posted = item.get("created") or item.get("updated") or ""
                if not within_window(parse_when(posted), request.posted_within_seconds):
                    continue
                company = item.get("company") or {}
                place = item.get("location") or {}
                parts = [item.get("description"), item.get("requirementsSection"), item.get("benefitsSection")]
                yield Job(
                    id=f"workable:{item['id']}",
                    source="workable",
                    title=clean(item.get("title")),
                    company_name=clean(company.get("title") or company.get("name")),
                    location=", ".join(p for p in (place.get("city"), place.get("countryName")) if p),
                    posted_at=posted,
                    employment_type=item.get("employmentType") or "",
                    link=item.get("url") or f"https://jobs.workable.com/view/{item['id']}",
                    description_text=html_to_text("".join(p for p in parts if p)),
                )
                emitted += 1
                if emitted >= request.limit_per_query:
                    return
            token = data.get("nextPageToken")
            if not token:
                return
            params["nextPageToken"] = token
