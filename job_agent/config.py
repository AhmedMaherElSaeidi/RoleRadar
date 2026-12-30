from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


class Settings(BaseSettings):
    """All settings come from AGENT_* environment variables (or a .env file)."""

    model_config = SettingsConfigDict(env_prefix="AGENT_", env_file=".env", extra="ignore")

    # access
    api_keys: str = ""  # comma separated; clients send one as "Authorization: Bearer <key>" or "X-API-Key"
    auth_disabled: bool = False  # only for local development
    cors_origins: str = ""  # comma separated origins that may call the API from a browser, or "*"
    ui_enabled: bool = True  # serve the built-in web page at /ui/ (it still needs an API key to do anything)

    # sources
    enabled_sources: str = "linkedin,wuzzuf,bayt,workable,remotive,remoteok"

    # storage
    database_path: str = "data/cache.db"
    detail_cache_ttl_seconds: int = 7 * 24 * 3600

    # outgoing requests
    fetch_backend: Literal["httpx", "curl_cffi"] = "httpx"
    proxy_url: str | None = None
    proxy_urls: str = ""  # comma separated list of proxies for per-request IP rotation
    proxy_rotate_per_request: bool = False  # disable keep-alive reuse so gateway proxies rotate IP per request
    user_agent: str = DEFAULT_UA
    request_timeout_seconds: float = 20.0
    min_delay_seconds: float = 1.0  # between two requests to the same host
    delay_jitter_seconds: float = 0.5
    host_concurrency: int = 2
    max_retries: int = 3
    retry_backoff_seconds: float = 2.0
    block_cooldown_seconds: float = 120.0  # after a site blocks us, send it nothing for this long (0 = never pause)

    # runs
    max_concurrent_runs: int = 2
    max_stored_runs: int = 100
    run_ttl_seconds: int = 3600
    max_jobs_per_run: int = 5000

    log_level: str = "INFO"

    @property
    def api_key_list(self) -> list[str]:
        return _split(self.api_keys)

    @property
    def cors_origin_list(self) -> list[str]:
        return _split(self.cors_origins)

    @property
    def enabled_source_list(self) -> list[str]:
        return _split(self.enabled_sources)

    @property
    def proxy_list(self) -> list[str]:
        items = _split(self.proxy_urls)
        if self.proxy_url and self.proxy_url.strip():
            items.append(self.proxy_url.strip())
        return list(dict.fromkeys(items))
