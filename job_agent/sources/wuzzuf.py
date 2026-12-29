from collections.abc import AsyncIterator
from datetime import UTC, datetime

from ..filters import parse_when, within_window
from ..http import FetchError
from ..models import Job, SearchQuery, SearchRequest
from ..text import clean, html_to_text
from .base import Source, SourceContext

SEARCH_URL = "https://wuzzuf.net/api/search/job"
JOBS_URL = "https://wuzzuf.net/api/job"
COMPANIES_URL = "https://wuzzuf.net/api/company"
PAGE_SIZE = 20
MAX_RESULTS = 2000


def _label(value) -> str:
    """Wuzzuf wraps some values as {"name": ...} or {"displayedName": ...}, sometimes inside a list."""
    if isinstance(value, list):
        return ", ".join(filter(None, (_label(v) for v in value)))
    if isinstance(value, dict):
        value = value.get("displayedName") or value.get("name")
    return clean(value) if isinstance(value, str) else ""


def _posted(value) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%m/%d/%Y %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return parse_when(value)


def _work_type(attrs: dict) -> str:
    text = _label(attrs.get("workplaceArrangement")).lower()
    if "hybrid" in text:
        return "hybrid"
    if "remote" in text:
        return "remote"
    return "onsite" if text else ""


class WuzzufSource(Source):
    name = "wuzzuf"
    label = "Wuzzuf"
    notes = "Egypt and MENA. Write places in English, for example Cairo or Egypt."

    async def search(self, query: SearchQuery, request: SearchRequest, ctx: SourceContext) -> AsyncIterator[Job]:
        places = [p.strip().lower() for p in (query.location or "").split(",") if p.strip()]
        emitted = 0
        for page in range(MAX_RESULTS // PAGE_SIZE):
            body = {
                "startIndex": page,  # a page number, despite the name
                "pageSize": PAGE_SIZE,
                "longitude": "0",
                "latitude": "0",
                "query": query.keywords,
                "searchFilters": {},
            }
            ids = [str(j["id"]) for j in (await self._json(ctx, SEARCH_URL, json_body=body)).get("data") or []]
            if not ids:
                return
            items = (await self._json(ctx, JOBS_URL, params={"filter[other][ids]": ",".join(ids)})).get("data") or []
            companies = await self._companies(ctx, items)

            for item in items:
                attrs = item.get("attributes") or {}
                loc = attrs.get("location") or {}
                location = ", ".join(filter(None, (_label(loc.get(k)) for k in ("area", "city", "country"))))
                if not all(p in location.lower() for p in places):
                    continue
                kind = _work_type(attrs)
                if request.work_types and kind and kind not in request.work_types:
                    continue
                when = _posted(attrs.get("postedAt"))
                if not within_window(when, request.posted_within_seconds):
                    continue
                uri = attrs.get("uri") or f"jobs/p/{item['id']}"
                yield Job(
                    id=f"wuzzuf:{item['id']}",
                    source="wuzzuf",
                    title=clean(attrs.get("title")),
                    company_name=companies.get(self._company_id(item), ""),
                    location=location,
                    posted_at=when.isoformat() if when else "",
                    seniority_level=_label(attrs.get("careerLevel")),
                    employment_type=_label(attrs.get("workTypes")),
                    link=uri if uri.startswith("http") else f"https://wuzzuf.net/{uri.lstrip('/')}",
                    description_text=html_to_text(
                        "".join(filter(None, (attrs.get("description"), attrs.get("requirements"))))
                    ),
                )
                emitted += 1
                if emitted >= request.limit_per_query:
                    return

    @staticmethod
    def _company_id(item: dict) -> str:
        data = ((item.get("relationships") or {}).get("company") or {}).get("data") or {}
        return str(data.get("id") or "")

    async def _companies(self, ctx: SourceContext, items: list[dict]) -> dict[str, str]:
        ids = sorted({self._company_id(i) for i in items} - {""})
        if not ids:
            return {}
        data = (await self._json(ctx, COMPANIES_URL, params={"filter[id]": ",".join(ids)})).get("data") or []
        return {str(c.get("id")): _label((c.get("attributes") or {}).get("name")) for c in data}

    @staticmethod
    async def _json(ctx: SourceContext, url: str, **kwargs) -> dict:
        headers = {"Accept": "application/vnd.api+json"}
        if "json_body" in kwargs:
            headers["Content-Type"] = "application/vnd.api+json"
        resp = await ctx.fetcher.get(url, headers=headers, **kwargs)
        if resp.status_code != 200:
            raise FetchError(f"Wuzzuf answered HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:  # a web page instead of data
            raise FetchError("Wuzzuf did not answer with JSON; the endpoint may have changed") from exc
