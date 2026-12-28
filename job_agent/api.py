import secrets

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from .models import JobsPage, RunInfo, SearchRequest
from .runner import UnknownSourceError


def _presented_key(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key", "").strip()


def require_key(request: Request) -> None:
    settings = request.app.state.settings
    if settings.auth_disabled:
        return
    key = _presented_key(request)
    if key and any(secrets.compare_digest(key, valid) for valid in settings.api_key_list):
        return
    raise HTTPException(401, "Missing or invalid API key.", headers={"WWW-Authenticate": "Bearer"})


router = APIRouter(prefix="/v1", dependencies=[Depends(require_key)])


def _run_or_404(request: Request, run_id: str):
    run = request.app.state.manager.get(run_id)
    if not run:
        raise HTTPException(404, "No such search. It may have expired.")
    return run


@router.get("/sources")
async def list_sources(request: Request):
    sources = request.app.state.manager.sources
    return [{"name": name, "label": src.label, "notes": src.notes} for name, src in sources.items()]


@router.post("/searches", response_model=RunInfo, status_code=202)
async def create_search(body: SearchRequest, request: Request, response: Response):
    try:
        run = request.app.state.manager.create(body)
    except UnknownSourceError as exc:
        raise HTTPException(422, str(exc)) from exc
    response.headers["Location"] = f"/v1/searches/{run.id}"
    return run.info()


@router.get("/searches/{run_id}", response_model=RunInfo)
async def get_search(run_id: str, request: Request):
    return _run_or_404(request, run_id).info()


@router.get("/searches/{run_id}/jobs", response_model=JobsPage)
async def get_jobs(
    run_id: str,
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=1000),
):
    """Jobs found so far, oldest first. Poll with the offset you last reached to receive only new ones."""
    run = _run_or_404(request, run_id)
    items = run.jobs[offset : offset + limit]
    return JobsPage(
        items=items,
        offset=offset,
        count=len(items),
        total=len(run.jobs),
        done=run.finished and offset + len(items) >= len(run.jobs),
    )


@router.delete("/searches/{run_id}", response_model=RunInfo)
async def cancel_search(run_id: str, request: Request):
    """Stops a running search. Jobs found so far stay available."""
    run = _run_or_404(request, run_id)
    request.app.state.manager.cancel(run_id)
    return run.info()


@router.get("/stats")
async def stats(request: Request):
    state = request.app.state
    counts: dict[str, int] = {}
    for run in state.manager.all():
        counts[run.status] = counts.get(run.status, 0) + 1
    settings = state.settings
    return {
        "runs": counts,
        "requests": dict(state.fetcher.stats),
        "cachedJobs": await state.cache.count(),
        # the average gap between two requests to the same site: the speed limit of a search, on purpose
        "pacingSeconds": round(settings.min_delay_seconds + settings.delay_jitter_seconds / 2, 3),
    }
