from .base import Source, SourceContext
from .linkedin import LinkedInSource
from .remoteok import RemoteOKSource
from .remotive import RemotiveSource

# Every site the service knows. Which ones run is controlled by AGENT_ENABLED_SOURCES.
ALL_SOURCES: dict[str, type[Source]] = {cls.name: cls for cls in (LinkedInSource, RemotiveSource, RemoteOKSource)}


def build_sources(enabled: list[str]) -> dict[str, Source]:
    unknown = [name for name in enabled if name not in ALL_SOURCES]
    if unknown:
        raise ValueError(f"Unknown source(s) {unknown}. Available: {sorted(ALL_SOURCES)}")
    return {name: ALL_SOURCES[name]() for name in enabled}


__all__ = ["ALL_SOURCES", "Source", "SourceContext", "build_sources"]
