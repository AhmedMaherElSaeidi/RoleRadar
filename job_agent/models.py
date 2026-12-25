from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

WorkType = Literal["onsite", "remote", "hybrid"]
RunStatus = Literal["queued", "running", "succeeded", "partial", "failed", "cancelled"]
SourceStatus = Literal["pending", "running", "done", "error"]

MAX_WINDOW_SECONDS = 90 * 24 * 3600


class CamelModel(BaseModel):
    """JSON uses camelCase (the same names Huntly already uses); Python code uses snake_case."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class Job(CamelModel):
    id: str  # "<source>:<id on that source>"
    source: str
    title: str
    company_name: str = ""
    location: str = ""
    posted_at: str = ""
    seniority_level: str = ""
    employment_type: str = ""
    applicants_count: str = ""
    link: str
    description_text: str = ""


class SearchQuery(CamelModel):
    keywords: str = Field(min_length=1, max_length=200)
    location: str | None = Field(default=None, max_length=200)


class SearchRequest(CamelModel):
    queries: list[SearchQuery] = Field(min_length=1, max_length=20)
    sources: list[str] | None = None  # default: every enabled source
    posted_within_seconds: int | None = Field(default=None, ge=60, le=MAX_WINDOW_SECONDS)
    limit_per_query: int = Field(default=50, ge=1, le=1000)  # per query and per source
    work_types: list[WorkType] = Field(default_factory=list, max_length=3)
    fetch_details: bool = True  # open every posting for its description; slower, but this is what ranking needs


class SourceProgress(CamelModel):
    status: SourceStatus = "pending"
    queries_total: int = 0
    queries_done: int = 0
    jobs: int = 0


class RunError(CamelModel):
    source: str
    query: str | None = None
    message: str


class RunInfo(CamelModel):
    id: str
    status: RunStatus
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    job_count: int
    progress: dict[str, SourceProgress]
    errors: list[RunError]
    request: SearchRequest


class JobsPage(CamelModel):
    items: list[Job]
    offset: int
    count: int
    total: int
    done: bool  # true once the run has finished and this page reaches the last job
