import asyncio
import logging
import secrets
from contextlib import aclosing
from datetime import UTC, datetime

from .http import BlockedError
from .models import Job, RunError, RunInfo, RunStatus, SearchQuery, SearchRequest, SourceProgress
from .sources import Source, SourceContext

log = logging.getLogger("job_agent.runner")
FINISHED: set[RunStatus] = {"succeeded", "partial", "failed", "cancelled"}


class UnknownSourceError(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _describe(query: SearchQuery) -> str:
    return f"{query.keywords} in {query.location}" if query.location else query.keywords


class Run:
    def __init__(self, request: SearchRequest, source_names: list[str], max_jobs: int):
        self.id = secrets.token_urlsafe(8)
        self.request = request
        self.status: RunStatus = "queued"
        self.created_at = _now()
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.jobs: list[Job] = []
        self.errors: list[RunError] = []
        self.progress = {n: SourceProgress(queries_total=len(request.queries)) for n in source_names}
        self.task: asyncio.Task | None = None
        self._keys: set[str] = set()
        self._max_jobs = max_jobs

    @property
    def finished(self) -> bool:
        return self.status in FINISHED

    @property
    def full(self) -> bool:
        return len(self.jobs) >= self._max_jobs

    def add(self, job: Job) -> bool:
        """Adds a job unless the run already holds it. Returns whether it was new."""
        if job.id in self._keys or self.full:
            return False
        self._keys.add(job.id)
        self.jobs.append(job)
        self.progress[job.source].jobs += 1
        return True

    def info(self) -> RunInfo:
        return RunInfo(
            id=self.id,
            status=self.status,
            created_at=self.created_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            job_count=len(self.jobs),
            progress=self.progress,
            errors=self.errors,
            request=self.request,
        )


class RunManager:
    """Runs searches in the background and keeps their results for a while so clients can poll them."""

    def __init__(self, sources: dict[str, Source], ctx: SourceContext):
        self._sources = sources
        self._ctx = ctx
        self._runs: dict[str, Run] = {}
        self._gate = asyncio.Semaphore(max(1, ctx.settings.max_concurrent_runs))

    @property
    def sources(self) -> dict[str, Source]:
        return self._sources

    def create(self, request: SearchRequest) -> Run:
        names = request.sources or list(self._sources)
        unknown = [n for n in names if n not in self._sources]
        if unknown:
            raise UnknownSourceError(f"Unknown or disabled source(s): {unknown}. Enabled: {list(self._sources)}")
        names = list(dict.fromkeys(names))
        self._cleanup()
        run = Run(request, names, self._ctx.settings.max_jobs_per_run)
        self._runs[run.id] = run
        run.task = asyncio.create_task(self._execute(run, names))
        return run

    def get(self, run_id: str) -> Run | None:
        self._cleanup()
        return self._runs.get(run_id)

    def cancel(self, run_id: str) -> Run | None:
        run = self._runs.get(run_id)
        if run and not run.finished and run.task:
            run.task.cancel()
        return run

    def all(self) -> list[Run]:
        return list(self._runs.values())

    async def shutdown(self) -> None:
        tasks = [r.task for r in self._runs.values() if r.task and not r.task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _cleanup(self) -> None:
        s = self._ctx.settings
        now = _now()
        for run in list(self._runs.values()):
            if run.finished and run.finished_at and (now - run.finished_at).total_seconds() > s.run_ttl_seconds:
                del self._runs[run.id]
        overflow = len(self._runs) - s.max_stored_runs
        if overflow > 0:
            for run in sorted((r for r in self._runs.values() if r.finished), key=lambda r: r.created_at)[:overflow]:
                del self._runs[run.id]

    async def _execute(self, run: Run, names: list[str]) -> None:
        try:
            async with self._gate:
                run.status = "running"
                run.started_at = _now()
                await asyncio.gather(*(self._run_source(run, n, self._sources[n]) for n in names))
            if run.errors:
                run.status = "partial" if run.jobs else "failed"
            else:
                run.status = "succeeded"
        except asyncio.CancelledError:
            run.status = "cancelled"
        except Exception as exc:
            log.exception("run %s crashed", run.id)
            run.errors.append(RunError(source="*", message=f"{type(exc).__name__}: {exc}"))
            run.status = "failed"
        finally:
            run.finished_at = _now()
            for progress in run.progress.values():
                if progress.status in ("pending", "running"):
                    progress.status = "done" if run.status in ("succeeded", "partial") else "error"

    async def _run_source(self, run: Run, name: str, source: Source) -> None:
        progress = run.progress[name]
        progress.status = "running"
        failed = False
        for query in run.request.queries:
            if run.full:
                break
            try:
                async with aclosing(source.search(query, run.request, self._ctx)) as stream:
                    async for job in stream:
                        run.add(job)
                        if run.full:
                            break
            except BlockedError as exc:
                run.errors.append(RunError(source=name, query=_describe(query), message=f"Blocked: {exc}"))
                failed = True
                break  # the next query would be refused too
            except Exception as exc:  # one bad query should not sink the others
                log.warning("%s failed for %r: %s", name, query.keywords, exc)
                run.errors.append(RunError(source=name, query=_describe(query), message=f"{type(exc).__name__}: {exc}"))
                failed = True
            progress.queries_done += 1
        progress.status = "error" if failed else "done"
