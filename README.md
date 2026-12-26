# Job agent

A small service that scrapes job sites and serves the results over a REST API. It is built to sit next to
Apify as a second way for Huntly to get jobs: same job fields, same "start a search, then poll for results"
pattern, but you run it yourself.

- **Sources:** LinkedIn (public guest pages), Remotive, Remote OK. Adding a site is one small file.
- **Results stream in:** poll `/jobs?offset=N` while a search runs and receive only what is new.
- **Skips what it already opened:** a posting that was scraped before is served from a local SQLite cache
  instead of being requested again. This is what keeps repeat searches fast and lowers the block risk.
- **Polite by default:** a pause between requests to the same site, retries with backoff, no logins or cookies.

## Run it

```bash
cp .env.example .env            # set AGENT_API_KEYS and AGENT_CORS_ORIGINS
docker compose up -d --build    # http://localhost:8000  (web UI at /, interactive API docs at /docs)
```

Open `http://localhost:8000` in a browser for the [web UI](#web-ui).

Without Docker:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
AGENT_API_KEYS=devkey uvicorn job_agent.main:create_app --factory --reload
pytest                           # 60 tests, no internet needed
```

**Before you rely on it, run the live check once** from the machine that will host the service:

```bash
python scripts/live_check.py "react developer" "Egypt"
```

It runs a tiny real search per source and tells you which work. The parsers were written against LinkedIn's
public guest markup and the Remotive / Remote OK feeds and are tested with saved samples, but they were not
run against the live sites while building this, and sites change their markup without notice.

### Generating an API key

The agent does not require a special key format or prefix—any non-empty string listed in `AGENT_API_KEYS`
(comma-separated, without commas or leading/trailing spaces) is accepted via `Authorization: Bearer <key>` or
`X-API-Key: <key>`.

Generate a strong random key with Python:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

You can also add a prefix if you want keys to be easy to recognize (for example,
`python -c "import secrets; print(secrets.token_urlsafe(32))"`).

Add the generated value to `.env`:

```ini
AGENT_API_KEYS=your-generated-key
```

To configure multiple keys (such as one per user or app), separate them with commas (`AGENT_API_KEYS=key1,key2`).
On Windows, running `start-roleradar.bat` automatically generates and saves a key in `.venv\roleradar-key.txt` if
neither `AGENT_API_KEYS` nor `.env` already provides one.

## Web UI

The agent serves its own page at `/` (it redirects to `/ui/`), so there is nothing extra to install or build.
Paste an API key, describe a search, and watch jobs arrive on a radar as they are found. You can filter, sort and
page the results, read descriptions, open postings, cancel a running search, reopen recent searches, and download
everything as CSV or JSON. *Show as an API call* prints the exact `curl` the button sends.

The page is plain HTML, CSS and JavaScript with no dependencies and nothing loaded from other sites, served with a
strict Content-Security-Policy. Job text from the web is only ever shown as text. Set `AGENT_UI_ENABLED=false` to turn
it off.

## If a site blocks the agent

LinkedIn in particular refuses automated visitors, especially from cloud servers and when many postings are opened. When that
happens the agent says so (`Blocked: ...`), leaves that site alone for a couple of minutes, and keeps the jobs it had
already found. Press **Check sources** in the web UI to see which sites answer right now. What helps is in
[docs/API.md](docs/API.md#troubleshooting-blocked-errors): wait, ask for less (turn off *Open every posting*), use the other
sources meanwhile, and run it from your own computer rather than a server.

## API

The full guide, with every field, error, status and runnable examples in curl, JavaScript and Python, is in
**[docs/API.md](docs/API.md)**. The short version:

Every `/v1` call needs a key: `Authorization: Bearer <key>` (or `X-API-Key: <key>`). `/healthz` needs none.

```bash
# 1. start a search (returns at once, 202)
curl -X POST http://localhost:8000/v1/searches \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{
        "queries": [{"keywords": "react developer", "location": "Egypt"}],
        "sources": ["linkedin", "remotive"],
        "postedWithinSeconds": 604800,
        "limitPerQuery": 50,
        "workTypes": ["remote", "hybrid"],
        "fetchDetails": true
      }'
# -> {"id": "aBNeP2wiICU", "status": "queued", ...}

# 2. check progress
curl -H "Authorization: Bearer $KEY" http://localhost:8000/v1/searches/aBNeP2wiICU

# 3. read jobs as they arrive: keep the offset you reached
curl -H "Authorization: Bearer $KEY" "http://localhost:8000/v1/searches/aBNeP2wiICU/jobs?offset=0"
# -> {"items": [...], "offset": 0, "count": 12, "total": 12, "done": false}
```

| Call | What it does |
| --- | --- |
| `GET /v1/sources` | Enabled sources, with notes on how each behaves. Also a cheap way to test a key. |
| `POST /v1/searches` | Starts a search. All fields except `queries` are optional. |
| `GET /v1/searches/{id}` | Status, per-source progress, errors. |
| `GET /v1/searches/{id}/jobs?offset=&limit=` | Jobs found so far, oldest first. `done: true` once the search finished and you have everything. |
| `DELETE /v1/searches/{id}` | Cancels a running search. Jobs found so far stay readable. |
| `GET /v1/stats` | Request counts, blocks, cached postings. |
| `GET /healthz` | Liveness, no key. |

**Search fields:** `queries` (1-20, each `keywords` + optional `location`), `sources`, `postedWithinSeconds`
(60 s to 90 days), `limitPerQuery` (1-1000, per query and per source), `workTypes` (`onsite`, `remote`,
`hybrid`), `fetchDetails` (open each posting for its description; turn off for a fast, card-only listing).

**Statuses:** `queued`, `running`, then `succeeded`, `partial` (some jobs, but a source failed or was blocked),
`failed` (nothing, with errors), or `cancelled`. Treat only `succeeded` as "everything was covered". This matches
how Huntly decides what it may skip next time.

**A job** uses the fields Huntly already knows, plus `id` and `source`:

```json
{ "id": "linkedin:4011111111", "source": "linkedin", "title": "React Developer", "companyName": "Acme",
  "location": "Cairo, Egypt", "postedAt": "2026-12-20", "seniorityLevel": "Mid-Senior level",
  "employmentType": "Full-time", "applicantsCount": "200", "link": "https://...", "descriptionText": "..." }
```

Searches are kept in memory for an hour after they finish (`AGENT_RUN_TTL_SECONDS`) and lost on restart.
The posting cache survives restarts.

## Sources

| Source | How | Notes |
| --- | --- | --- |
| `linkedin` | Public guest pages, newest first, time window via LinkedIn's own filter | Most likely to be blocked. A VPS address is easy to flag: set `AGENT_PROXY_URL`, keep `AGENT_MIN_DELAY_SECONDS` at 1 or more, and consider the `stealth` extra. |
| `remotive` | Their public JSON API | Remote only. Responses cached 6 h because they ask API users to keep requests rare. A place name matches postings open to that place or to the whole world. |
| `remoteok` | Their public JSON feed | Remote only. One request per 15 min serves every query. Links point to remoteok.com, as their terms require. |

Not included: Indeed and Glassdoor (aggressive bot protection) and Wuzzuf (its pages use generated CSS class
names that need checking against the live site). To add one, subclass `Source` in `job_agent/sources/`, yield
`Job` objects from `search()`, and list the class in `sources/__init__.py`.

## Settings

All via `AGENT_*` environment variables; see `.env.example`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `AGENT_API_KEYS` | none | Required (comma separated), unless `AGENT_AUTH_DISABLED=true`. |
| `AGENT_CORS_ORIGINS` | none | Origins allowed to call from a browser, e.g. your Huntly site. |
| `AGENT_UI_ENABLED` | true | Serve the web UI at `/ui/`. |
| `AGENT_BLOCK_COOLDOWN_SECONDS` | 120 | After a site blocks the agent, send it nothing for this long (0 = never pause). |
| `AGENT_ENABLED_SOURCES` | all three | Which sites run. |
| `AGENT_MIN_DELAY_SECONDS` | 1.0 | Pause between requests to one site. |
| `AGENT_PROXY_URL` | none | Outgoing proxy. |
| `AGENT_FETCH_BACKEND` | `httpx` | `curl_cffi` impersonates Chrome's TLS fingerprint (`pip install ".[stealth]"`, or Docker `--build-arg EXTRAS=stealth`). Not exercised by the tests. |
| `AGENT_DETAIL_CACHE_TTL_SECONDS` | 7 days | How long an opened posting is reused. |
| `AGENT_MAX_CONCURRENT_RUNS` | 2 | Searches running at once. |
| `AGENT_MAX_JOBS_PER_RUN` | 5000 | Safety cap per search. |

## Deploying

It needs a normal server because scraping is long-running and keeps a cache on disk, so it will not run on
Cloudflare Workers. A small VPS with Docker is enough. Put it behind HTTPS (a Cloudflare Tunnel or proxy works
well), set `AGENT_CORS_ORIGINS` to your Huntly URL, and mount `/data` so the cache survives redeploys.

The API key is entered in Huntly and sent from the browser, like an Apify token, so anyone using that browser
can read it. Give each person their own key and rotate it if it leaks.

### Free local hosting with Cloudflare Quick Tunnel

If you do not want to pay for a VPS (and want to use your home IP so LinkedIn blocks less often), you can run
RoleRadar on your own computer and expose it over HTTPS for free with `cloudflared` (no Cloudflare account or
credit card needed):

1. Install `cloudflared` (on Windows: `winget install Cloudflare.cloudflared`, or download it from
   [Cloudflare's releases](https://github.com/cloudflare/cloudflared/releases)).
2. Make sure `.env` sets a strong `AGENT_API_KEYS` value. If an external site such as Huntly will call the
   tunnel from a browser, set `AGENT_CORS_ORIGINS` to that site's exact `https://...` URL (without a trailing
   slash).
3. Start RoleRadar locally (e.g. via `start-roleradar.bat` on Windows or `uvicorn`) and note the port it prints
   (usually `8000`).
4. In a second terminal, open a quick tunnel to that port:

   ```bash
   cloudflared tunnel --url http://127.0.0.1:8000
   ```

5. Use the printed `https://<random>.trycloudflare.com` URL in your browser or Huntly.

Keep both windows open while using it; closing `cloudflared` stops public access immediately. Quick tunnel URLs
change on each restart (a Cloudflare named tunnel gives a permanent URL if you own a domain).

## Using it from Huntly

Add a second provider next to Apify. Its `testConnection` calls `GET /v1/sources`; its run starts
`POST /v1/searches`, polls `GET /v1/searches/{id}` for status and `/jobs?offset=` for new jobs, and treats
`succeeded` like Apify's `SUCCEEDED`. The service takes keywords and places, not LinkedIn URLs, so Huntly's plan
builder needs a small variant that produces those.

## A note on scraping

Most job sites, LinkedIn included, restrict automated access in their terms. Use this for your own job search at
modest volume, keep the delays, and do not republish the data. Respect any site that asks you to stop.
