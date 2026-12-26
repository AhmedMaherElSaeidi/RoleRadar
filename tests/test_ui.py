import re
from pathlib import Path

import httpx
import pytest

from job_agent.cache import JobCache
from job_agent.config import Settings
from job_agent.http import Fetcher
from job_agent.main import UI_DIR, create_app


def make_settings(**kw):
    base = dict(api_keys="k1", database_path=":memory:", min_delay_seconds=0, delay_jitter_seconds=0,
                retry_backoff_seconds=0, _env_file=None)
    return Settings(**{**base, **kw})


@pytest.fixture
async def ui_client():
    opened = []

    async def factory(**settings_kw):
        settings = make_settings(**settings_kw)
        fetcher = Fetcher(settings, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
        cache = JobCache(":memory:")
        app = create_app(settings, fetcher=fetcher, cache=cache, sources={})
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        opened.append((client, app, fetcher, cache))
        return client

    yield factory
    for client, app, fetcher, cache in opened:
        await app.state.manager.shutdown()
        await client.aclose()
        await fetcher.aclose()
        cache.close()


async def test_root_redirects_to_the_ui(ui_client):
    client = await ui_client()
    res = await client.get("/")
    assert res.status_code == 307 and res.headers["location"] == "/ui/"


async def test_ui_page_is_public_but_the_api_still_needs_a_key(ui_client):
    client = await ui_client()  # no API key on this client
    page = await client.get("/ui/")
    assert page.status_code == 200 and "text/html" in page.headers["content-type"] and "RoleRadar" in page.text
    assert (await client.get("/v1/sources")).status_code == 401
    assert (await client.get("/v1/sources", headers={"Authorization": "Bearer k1"})).status_code == 200


async def test_ui_is_served_with_security_headers(ui_client):
    client = await ui_client()
    for path in ("/ui/", "/ui/app.js", "/ui/app.css"):
        res = await client.get(path)
        assert res.status_code == 200, path
        csp = res.headers["content-security-policy"]
        assert "default-src 'none'" in csp and "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["cache-control"] == "no-cache"
    assert "javascript" in (await client.get("/ui/app.js")).headers["content-type"]
    assert "css" in (await client.get("/ui/app.css")).headers["content-type"]


async def test_ui_can_be_turned_off(ui_client):
    client = await ui_client(ui_enabled=False)
    assert (await client.get("/ui/")).status_code == 404
    assert (await client.get("/")).status_code == 404
    assert (await client.get("/healthz")).status_code == 200


def test_every_file_the_page_loads_exists():
    html = (UI_DIR / "index.html").read_text()
    assets = re.findall(r'(?:src|href)="([^"#:]+\.(?:js|css))"', html)
    assert {"app.js", "app.css"} <= set(assets)
    for name in assets:
        assert (UI_DIR / name).is_file(), name


def test_page_follows_its_own_content_security_policy():
    """The policy forbids inline code, so the page must not contain any."""
    html = (UI_DIR / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\ssrc=)", html), "inline <script>"
    assert not re.search(r"<style", html), "inline <style>"
    assert not re.search(r'\sstyle="', html), "inline style attribute"
    assert not re.search(r'\son[a-z]+="', html), "inline event handler"


def test_script_never_writes_untrusted_text_as_html():
    """Job postings come from the open web, so they may only be written as text."""
    code = (UI_DIR / "app.js").read_text()
    assert not re.search(r"\.innerHTML|insertAdjacentHTML|outerHTML|document\.write|\beval\(|new Function", code)


def test_ui_files_are_part_of_the_package_data():
    assert 'job_agent = ["ui/*"]' in Path("pyproject.toml").read_text()
