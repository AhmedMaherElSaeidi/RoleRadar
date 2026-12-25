from collections.abc import AsyncIterator

from ..filters import keyword_tokens, location_matches, parse_when, within_window
from ..http import FetchError
from ..models import Job, SearchQuery, SearchRequest
from ..text import html_to_text
from .base import Source, SourceContext

API_URL = "https://remoteok.com/api"
CACHE_SECONDS = 900  # the whole feed is one request, shared by every query


class RemoteOKSource(Source):
    name = "remoteok"
    label = "Remote OK"
    notes = "Remote jobs only. Links go to remoteok.com, as their terms ask. Keywords must all appear in the posting."

    async def search(self, query: SearchQuery, request: SearchRequest, ctx: SourceContext) -> AsyncIterator[Job]:
        if request.work_types and "remote" not in request.work_types:
            return
        resp = await ctx.fetcher.get(API_URL, cache_ttl=CACHE_SECONDS)
        if resp.status_code != 200:
            raise FetchError(f"Remote OK answered HTTP {resp.status_code}")

        tokens = keyword_tokens(query.keywords)
        postings = [p for p in resp.json() if isinstance(p, dict) and p.get("position")]  # first entry is a legal notice
        postings.sort(key=lambda p: p.get("epoch") or 0, reverse=True)

        emitted = 0
        for item in postings:
            if emitted >= request.limit_per_query:
                break
            description = html_to_text(item.get("description"))
            haystack = " ".join(
                [item.get("position", ""), item.get("company", ""), " ".join(item.get("tags") or []), description]
            ).lower()
            if not all(token in haystack for token in tokens):
                continue
            if not location_matches(query.location, item.get("location")):
                continue
            when = parse_when(item.get("epoch") or item.get("date"))
            if not within_window(when, request.posted_within_seconds):
                continue
            emitted += 1
            yield Job(
                id=f"remoteok:{item.get('id') or item.get('slug')}",
                source="remoteok",
                title=item["position"],
                company_name=item.get("company", ""),
                location=item.get("location") or "Remote",
                posted_at=item.get("date", ""),
                link=item.get("url") or item.get("apply_url", ""),
                description_text=description,
            )
