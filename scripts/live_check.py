"""Runs one tiny real search per source.   python scripts/live_check.py "react developer" "Egypt" """

import asyncio
import sys

from job_agent.cache import JobCache
from job_agent.config import Settings
from job_agent.http import Fetcher
from job_agent.models import SearchRequest
from job_agent.sources import ALL_SOURCES, SourceContext


async def main() -> None:
    keywords = sys.argv[1] if len(sys.argv) > 1 else "developer"
    location = sys.argv[2] if len(sys.argv) > 2 else None
    settings = Settings()
    ctx = SourceContext(Fetcher(settings), JobCache(":memory:"), settings)
    request = SearchRequest(queries=[{"keywords": keywords, "location": location}], limit_per_query=3)
    for name, cls in ALL_SOURCES.items():
        try:
            jobs = [job async for job in cls().search(request.queries[0], request, ctx)]
        except Exception as exc:
            print(f"{name:9} FAILED  {type(exc).__name__}: {exc}")
            continue
        print(f"{name:9} {len(jobs)} job(s)")
        for job in jobs:
            print(f"          {job.title} | {job.company_name or '(no company)'} | {job.location} | "
                  f"{len(job.description_text)} chars of description")
    await ctx.fetcher.aclose()


if __name__ == "__main__":
    asyncio.run(main())
