import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from .api import router
from .cache import JobCache
from .config import Settings
from .http import Fetcher
from .runner import RunManager
from .sources import Source, SourceContext, build_sources


UI_DIR = Path(__file__).parent / "ui"

# The page only talks to its own server and loads nothing from elsewhere, so the policy can be strict.
UI_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",  # always revalidate (cheap: files carry an ETag), so upgrades show up at once
}


class UIFiles(StaticFiles):
    """The built-in web UI, served with security headers."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update(UI_HEADERS)
        return response


def create_app(
    settings: Settings | None = None,
    *,
    fetcher: Fetcher | None = None,
    cache: JobCache | None = None,
    sources: dict[str, Source] | None = None,
) -> FastAPI:
    """Builds the app. Run with: uvicorn job_agent.main:create_app --factory"""
    settings = settings or Settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not settings.api_keys and not settings.auth_disabled:
        raise RuntimeError("Set AGENT_API_KEYS (comma separated) or, for local development only, AGENT_AUTH_DISABLED=true.")

    fetcher = fetcher or Fetcher(settings)
    cache = cache or JobCache(settings.database_path)
    ctx = SourceContext(fetcher=fetcher, cache=cache, settings=settings)
    manager = RunManager(sources if sources is not None else build_sources(settings.enabled_source_list), ctx)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await cache.purge(settings.detail_cache_ttl_seconds)
        yield
        await manager.shutdown()
        await fetcher.aclose()
        cache.close()

    app = FastAPI(title="Job agent", version="0.1.0", lifespan=lifespan)
    app.state.settings, app.state.fetcher, app.state.cache, app.state.manager = settings, fetcher, cache, manager

    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["Authorization", "X-API-Key", "Content-Type"],
        )

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"status": "ok"}

    app.include_router(router)

    if settings.ui_enabled:
        @app.get("/", include_in_schema=False)
        async def root():
            return RedirectResponse("/ui/")

        app.mount("/ui", UIFiles(directory=UI_DIR, html=True), name="ui")
    return app
