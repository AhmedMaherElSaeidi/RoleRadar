---
title: RoleRadar
emoji: 📡
colorFrom: indigo
colorTo: blue
sdk: docker
app_port: 7860
---

# Job agent

A small service that scrapes job sites and serves the results over a REST API. It is built to sit next to
Apify as a second way for Huntly to get jobs: same job fields, same "start a search, then poll for results"
pattern, but you run it yourself.

- **Sources:** LinkedIn (public guest pages), Wuzzuf, Bayt, Workable, Remotive, Remote OK. Adding a site is one small file.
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

## Web UI

The agent serves its own page at `/` (it redirects to `/ui/`), so there is nothing extra to install or build.
Paste an API key, describe a search, and watch jobs arrive on a radar as they are found. You can filter, sort and
page the results, read descriptions, open postings, cancel a running search, reopen recent searches, and download
everything as CSV or JSON. *Show as an API call* prints the exact `curl` the button sends.

The page is plain HTML, CSS and JavaScript with no dependencies and nothing loaded from other sites, served with a
strict Content-Security-Policy. Job text from the web is only ever shown as text. Set `AGENT_UI_ENABLED=false` to turn
it off.

## Why a search takes a while

The agent sends one request at a time to each site, about 1.25 seconds apart, on purpose. LinkedIn needs one request per
posting to read its description, so 50 jobs take about a minute with descriptions and about 6 seconds without. Jobs
appear as soon as each one is read. Running more processes does not help: it only sends more requests per second from
your address, which gets it blocked. What does help (skip descriptions, ask for less, use the cache) is in
[docs/API.md](docs/API.md#speed-why-a-search-takes-the-time-it-does).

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

| `wuzzuf` | The JSON endpoints behind wuzzuf.net | Egypt and MENA. Location is matched against the posting's city and country (English names). |
| `bayt` | Public search and job pages | Middle East. Write the location as `City, Country` or just the country. Bot protection may block it. |
| `workable` | The JSON search behind jobs.workable.com | Employers that hire through Workable. Their terms limit it to looking for and applying to jobs. |
| `adzuna` | Official Adzuna Jobs API | Requires `AGENT_ADZUNA_APP_ID` and `AGENT_ADZUNA_APP_KEY`, plus adding `adzuna` to `AGENT_ENABLED_SOURCES`. |
| `jsearch` | RapidAPI JSearch (Google Jobs aggregator) | Aggregates Indeed, Glassdoor, LinkedIn, and ZipRecruiter reliably from cloud servers. Requires `AGENT_JSEARCH_API_KEY` and adding `jsearch` to `AGENT_ENABLED_SOURCES`. |

Not included: direct Indeed and Glassdoor scrapers (aggressive bot protection; use `jsearch` instead). To add a source, subclass `Source` in `job_agent/sources/`, yield
`Job` objects from `search()`, and list the class in `sources/__init__.py`.

## Settings

All via `AGENT_*` environment variables; see `.env.example`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `AGENT_API_KEYS` | none | Required (comma separated), unless `AGENT_AUTH_DISABLED=true`. |
| `AGENT_CORS_ORIGINS` | none | Origins allowed to call from a browser, e.g. your Huntly site. |
| `AGENT_UI_ENABLED` | true | Serve the web UI at `/ui/`. |
| `AGENT_BLOCK_COOLDOWN_SECONDS` | 120 | After a site blocks the agent, send it nothing for this long (0 = never pause). |
| `AGENT_ENABLED_SOURCES` | all six | Which sites run. |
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

### Free hosting on Hugging Face Spaces

This repository includes the `Dockerfile`, `.dockerignore`, and `README.md` metadata needed for a free **Docker Space**
(2 vCPU / 16 GB RAM, no credit card required):

1. Create a new Space on [Hugging Face Spaces](https://huggingface.co/spaces) and choose **Docker** (Blank) as the SDK.
2. Push this repository to the Space's Git remote (or upload the files).
3. In the Space's **Settings → Variables and secrets**, add a **Secret**:
   - `AGENT_API_KEYS`: a strong random key (generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"`). The Space will fail to start without it.
   - Optional: `AGENT_CORS_ORIGINS` (your Huntly site's `https://...` URL if calling the API from another site) and `AGENT_PROXY_URL`.
4. Wait for the build to finish. Because the web UI enforces a strict `frame-ancestors 'none'` Content-Security-Policy,
   open the direct Space URL (`https://<your-username>-<space-name>.hf.space`) rather than the embedded `huggingface.co/spaces/...` frame.

Free Spaces sleep after extended inactivity, `data/cache.db` resets on rebuild/restart, and LinkedIn may still block
cloud IPs unless `AGENT_PROXY_URL` is configured.

## Using it from Huntly

Add a second provider next to Apify. Its `testConnection` calls `GET /v1/sources`; its run starts
`POST /v1/searches`, polls `GET /v1/searches/{id}` for status and `/jobs?offset=` for new jobs, and treats
`succeeded` like Apify's `SUCCEEDED`. The service takes keywords and places, not LinkedIn URLs, so Huntly's plan
builder needs a small variant that produces those.

## A note on scraping

Most job sites, LinkedIn included, restrict automated access in their terms. Use this for your own job search at
modest volume, keep the delays, and do not republish the data. Respect any site that asks you to stop.
