from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import ClassVar

from ..cache import JobCache
from ..config import Settings
from ..http import Fetcher
from ..models import Job, SearchQuery, SearchRequest


@dataclass
class SourceContext:
    fetcher: Fetcher
    cache: JobCache
    settings: Settings


class Source(ABC):
    """One job site. To add a site: subclass this, then list the class in sources/__init__.py."""

    name: ClassVar[str]  # short id used in the API, e.g. "linkedin"
    label: ClassVar[str]
    notes: ClassVar[str] = ""

    @abstractmethod
    def search(self, query: SearchQuery, request: SearchRequest, ctx: SourceContext) -> AsyncIterator[Job]:
        """Yields jobs for one query, newest first, as soon as each is ready.

        Must stop after request.limit_per_query jobs. Raise BlockedError if the site refuses us
        (jobs already yielded are kept) and FetchError for other failures.
        """
