# RoleRadar API guide

How to use the job agent from your own code. For a point-and-click version of everything here, open the
server's address in a browser: the [built-in web UI](#the-built-in-web-ui) is a thin client over this same API.

- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Conventions](#conventions)
- [Authentication](#authentication)
- [The life of a search](#the-life-of-a-search)
- [Endpoints](#endpoints)
- [Data reference](#data-reference)
- [Errors](#errors)
- [Recipes](#recipes): curl, JavaScript, Python
- [Behaviour worth knowing](#behaviour-worth-knowing)
- [Configuration](#configuration)
- [The built-in web UI](#the-built-in-web-ui)

---

## How it works

You describe what you want (keywords, optional places, which sites, how recent). The agent starts a **search**
and answers straight away with an id. The search then runs in the background: every selected **source**
(LinkedIn, Remotive, Remote OK, ...) works side by side, and each one goes through your **queries** one after
another, politely paced. Jobs are added to the search as they are found, so you can read them while it is still
running.

```
POST /v1/searches          ->  202 { "id": "aBNeP2wiICU", "status": "queued", ... }
GET  /v1/searches/{id}     ->  status, progress per source, errors
GET  /v1/searches/{id}/jobs?offset=N   ->  the jobs found so far (only the new ones if you pass your offset)
DELETE /v1/searches/{id}   ->  stop it early
```

One search is `queries x sources` pieces of work. Two queries on three sources is six pieces, each of which stops
after `limitPerQuery` jobs. A search is kept in memory for an hour after it finishes.

## Quick start

Set a key when you start the server (`AGENT_API_KEYS=devkey`), then:

```bash
export KEY=devkey
export BASE=http://localhost:8000

# 1. Start a search. Returns at once with 202.
curl -s -X POST $BASE/v1/searches \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"queries": [{"keywords": "react developer", "location": "Egypt"}], "limitPerQuery": 25}'
# {"id":"w1x_IAoY99w","status":"queued", ...}

# 2. Look at it (repeat until "status" is succeeded, partial, failed or cancelled)
curl -s -H "Authorization: Bearer $KEY" $BASE/v1/searches/w1x_IAoY99w

# 3. Read the jobs
curl -s -H "Authorization: Bearer $KEY" "$BASE/v1/searches/w1x_IAoY99w/jobs?offset=0"
```

If you only want to see it work, open `$BASE` in a browser and use the form instead.

## Conventions

| | |
| --- | --- |
| Base URL | The address the server runs on, e.g. `http://localhost:8000`. All endpoints are under `/v1`. |
| Format | JSON in, JSON out. Send `Content-Type: application/json` with a body. |
| Field names | `camelCase` (`limitPerQuery`, `companyName`). |
| Times | ISO 8601 in UTC, e.g. `2026-12-25T11:24:49.340714Z`. |
| Ids | Search ids are short URL-safe strings. Job ids look like `linkedin:4011111111` and are unique per site. |
| Interactive reference | `GET /docs` (Swagger UI) and `GET /openapi.json` are generated from the code and always match it. |

## Authentication

Every `/v1` call needs one of the keys listed in the server's `AGENT_API_KEYS` (comma separated). Send it either way:

```
Authorization: Bearer <key>
X-API-Key: <key>
```

| Request | Result |
| --- | --- |
| No key, or a wrong one | `401` `{"detail": "Missing or invalid API key."}` with `WWW-Authenticate: Bearer` |
| `GET /healthz` | No key needed. Returns `{"status": "ok"}`. Use it for health checks. |
| `GET /`, `GET /ui/` | The web page itself needs no key (it contains no secrets), but it cannot do anything without one. |

If the operator set `AGENT_AUTH_DISABLED=true`, no key is checked at all. Only do that on a private network.

Give each person or app its own key so you can rotate one without touching the others. A key typed into a browser
UI is readable by anyone using that browser.

## The life of a search

```
queued ──> running ──> succeeded
                  ├──> partial
                  ├──> failed
                  └──> cancelled
```

| Status | Meaning | Is the job list complete? |
| --- | --- | --- |
| `queued` | Waiting for a free slot. The agent runs `AGENT_MAX_CONCURRENT_RUNS` searches at once (default 2). | not started |
| `running` | Working. Jobs may already be readable. | no |
| `succeeded` | Every source answered for every query. Zero jobs is possible: nothing matched. | **yes** |
| `partial` | Some jobs were found, but at least one source failed or was blocked. See `errors`. | no, treat as incomplete |
| `failed` | Nothing found, and there were errors. | no |
| `cancelled` | You stopped it. Jobs found before that stay readable. | no |

`succeeded`, `partial`, `failed` and `cancelled` are **final**: the search will not change any more.

Each source has its own progress inside a search (`progress.<source>.status`):
`pending` -> `running` -> `done` or `error`.

### Reading jobs while it runs

Jobs are returned in the order they were found and are never reordered or removed, so an **offset** is a safe
bookmark. The loop is:

1. `offset = 0`.
2. `GET /jobs?offset=<offset>`. Append `items`, then `offset += count`.
3. If `count` equals your `limit`, ask again straight away. Otherwise wait a second.
4. Stop when `done` is `true`. That is only ever true when the search is final **and** you have read the last job.

Then call `GET /v1/searches/{id}` once more to learn the final `status` and `errors`.

## Endpoints

### `GET /v1/sources`

The sites this server will search, with notes on how each behaves. It is also the cheapest way to test a key.

```json
[
  {"name": "linkedin", "label": "LinkedIn", "notes": "Public guest pages. ..."},
  {"name": "remotive", "label": "Remotive", "notes": "Remote only. ..."},
  {"name": "remoteok", "label": "Remote OK", "notes": "Remote only. ..."}
]
```

Use `name` values in a search's `sources`.

### `POST /v1/searches`

Starts a search. Returns **`202 Accepted`** immediately, with a `Location: /v1/searches/{id}` header and the run
in the body (status `queued`).

Body (only `queries` is required):

```json
{
  "queries": [
    {"keywords": "react developer", "location": "Egypt"},
    {"keywords": "frontend engineer"}
  ],
  "sources": ["linkedin", "remotive"],
  "postedWithinSeconds": 604800,
  "limitPerQuery": 50,
  "workTypes": ["remote", "hybrid"],
  "fetchDetails": true
}
```

| Field | Type | Default | Rules and meaning |
| --- | --- | --- | --- |
| `queries` | list | required | 1 to 20 items. Each has `keywords` (1 to 200 characters, required) and `location` (up to 200 characters, optional). A query with no `location` searches anywhere. |
| `sources` | list of names | every enabled source | Names from `GET /v1/sources`. An unknown or disabled name is rejected with `422`. |
| `postedWithinSeconds` | integer | none (any age) | 60 to 7,776,000 (90 days). Only jobs posted in this window. Common values: `86400` day, `604800` week, `2592000` month. |
| `limitPerQuery` | integer | `50` | 1 to 1000. The most jobs to take **per query and per source**. |
| `workTypes` | list | `[]` (any) | Any of `onsite`, `remote`, `hybrid`. See [work types](#work-types). |
| `fetchDetails` | boolean | `true` | Open each posting for its full description and extra fields. `false` gives a faster, card-only list. See [fetchDetails](#fetchdetails). |

Returns a [Run](#run-search). Errors: `401`, `422` (see [Errors](#errors)).

### `GET /v1/searches/{id}`

The current state of a search: status, per-source progress, errors, and the request that started it.
Returns a [Run](#run-search). `404` if the id is unknown or the search expired.

### `GET /v1/searches/{id}/jobs`

A page of the jobs found so far, in the order they were found.

| Query parameter | Default | Rules |
| --- | --- | --- |
| `offset` | `0` | 0 or more. Jobs to skip. Pass the offset you last reached to get only new ones. |
| `limit` | `500` | 1 to 1000. Page size. |

```json
{
  "items": [ { "id": "flaky:0", "source": "flaky", "title": "Flaky role 0", "...": "..." } ],
  "offset": 0,
  "count": 2,
  "total": 15,
  "done": false
}
```

| Field | Meaning |
| --- | --- |
| `items` | The jobs in this page. |
| `offset` | The offset you asked for. |
| `count` | How many jobs are in `items`. |
| `total` | How many jobs the search holds right now. It grows while the search runs. |
| `done` | `true` only when the search is final **and** `offset + count >= total`. |

`404` if the search is unknown or expired.

### `DELETE /v1/searches/{id}`

Stops a search. Jobs already found stay readable (for the same hour as any finished search).

The reply is the run **as it is at that instant**, which is usually still `running`. The status becomes
`cancelled` a moment later, so keep polling `GET /v1/searches/{id}` until it is final. Cancelling a search that
already finished changes nothing. `404` if unknown.

### `GET /v1/stats`

Counters, mostly for monitoring.

```json
{"runs": {"partial": 13, "cancelled": 3}, "requests": {"requests": 12, "requests:www.linkedin.com": 9, "cache_hits": 4, "blocked": 1}, "cachedJobs": 130, "pacingSeconds": 1.25}
```

| Field | Meaning |
| --- | --- |
| `runs` | How many stored searches are in each status. |
| `requests` | Counters for outgoing requests: `requests` (total), `requests:<host>`, `cache_hits`, `failures`, `blocked`, `errors`. Only counters that have happened appear. |
| `cachedJobs` | Postings in the on-disk detail cache. |
| `pacingSeconds` | The average gap the agent leaves between two requests to the same site. Use it to estimate how long a search will take. |

### `GET /healthz`

`{"status": "ok"}`. No key. Not part of the OpenAPI document.

## Data reference

### Run (search)

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | The search id. |
| `status` | string | One of the [statuses](#the-life-of-a-search). |
| `createdAt` | time | When the request was accepted. |
| `startedAt` | time or `null` | When it left the queue. |
| `finishedAt` | time or `null` | When it became final. |
| `jobCount` | integer | Jobs found so far (same as `total` in the jobs page). |
| `progress` | object | One entry per selected source, see below. |
| `errors` | list | What went wrong, see below. Empty when all is well. |
| `request` | object | The request that started it, with defaults filled in (`workTypes: []`, `fetchDetails: true`, ...). |

**`progress.<source>`**

| Field | Meaning |
| --- | --- |
| `status` | `pending`, `running`, `done` or `error`. |
| `queriesTotal` | Number of queries this source has to answer (the same as `queries.length`). |
| `queriesDone` | Queries it has finished. |
| `jobs` | Jobs this source contributed. |

**`errors[]`**

| Field | Meaning |
| --- | --- |
| `source` | Which source failed. `*` for a failure of the search itself. |
| `query` | Which query, like `react developer in Egypt`. May be `null`. |
| `message` | Human-readable. Messages starting with `Blocked:` mean the site refused or throttled the agent. |

What a failure costs depends on its kind:

- **Blocked** (`Blocked: ...`): the site refused or throttled the agent. That source **stops for the rest of the
  search**, because the next query would be refused too. Its remaining queries are not attempted (so its
  `queriesDone` stays below `queriesTotal`). Other sources carry on.
- **Any other error** (a timeout, an unexpected page): only that one query is skipped. The source continues with the
  next one.

Either way the source ends with `status: "error"`, and the search ends as `partial` (jobs found) or `failed` (none).

```json
{
  "id": "w1x_IAoY99w",
  "status": "partial",
  "createdAt": "2026-12-25T11:24:49.340714Z",
  "startedAt": "2026-12-25T11:24:49.341473Z",
  "finishedAt": "2026-12-25T11:24:51.603622Z",
  "jobCount": 15,
  "progress": {"flaky": {"status": "error", "queriesTotal": 1, "queriesDone": 0, "jobs": 15}},
  "errors": [{"source": "flaky", "query": "react developer in Egypt", "message": "Blocked: flaky.example: HTTP 429"}],
  "request": {"queries": [{"keywords": "react developer", "location": "Egypt"}], "sources": ["flaky"],
              "postedWithinSeconds": 604800, "limitPerQuery": 5, "workTypes": [], "fetchDetails": true}
}
```

### Job

Every field is a string. Fields a site does not provide are empty strings.

| Field | Example | Notes |
| --- | --- | --- |
| `id` | `linkedin:4011111111` | Unique across sites. Two postings with the same id are the same posting. |
| `source` | `linkedin` | The source name. |
| `title` | `React Developer` | |
| `companyName` | `Acme` | |
| `location` | `Cairo, Egypt` | As the site writes it. |
| `postedAt` | `2026-12-20` | An ISO date or date-time. Treat it as text that is *usually* a date: parse defensively. |
| `seniorityLevel` | `Mid-Senior level` | LinkedIn only, and only with `fetchDetails`. |
| `employmentType` | `Full-time` | |
| `applicantsCount` | `200` | Digits only. LinkedIn only, with `fetchDetails`. |
| `link` | `https://...` | The posting on the site. Open it in a new tab. Never run it as code. |
| `descriptionText` | `We are looking for...` | Plain text with line breaks. Empty without `fetchDetails` on LinkedIn. |

Job text comes from the open web. If you show it in a page, insert it as **text**, not as HTML.

## Errors

Errors are JSON with a `detail` field.

| Code | When | Body |
| --- | --- | --- |
| `401` | Missing or wrong key | `{"detail": "Missing or invalid API key."}` |
| `404` | Unknown search id, or it expired | `{"detail": "No such search. It may have expired."}` |
| `422` | Unknown or disabled source | `{"detail": "Unknown or disabled source(s): ['indeed']. Enabled: ['linkedin', 'remotive', 'remoteok']"}` |
| `422` | A field breaks a rule | `detail` is a list, one entry per problem (below) |
| `5xx` | A bug or the server is shutting down | Retry later; searches in memory are lost on restart |

A validation error lists each problem with the field path in `loc` (the first element is always `body` or `query`):

```json
{"detail": [
  {"type": "too_short", "loc": ["body", "queries"], "msg": "List should have at least 1 item after validation, not 0"},
  {"type": "less_than_equal", "loc": ["body", "limitPerQuery"], "msg": "Input should be less than or equal to 1000"}
]}
```

A failure *inside* a search (a blocked site, a timeout) is **not** an HTTP error: the search still answers `200`
and reports it in the run's `errors` and `status`.

## Recipes

### curl and jq

```bash
ID=$(curl -s -X POST $BASE/v1/searches -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"queries":[{"keywords":"react developer","location":"Egypt"}]}' | jq -r .id)

OFFSET=0
while :; do
  PAGE=$(curl -s -H "Authorization: Bearer $KEY" "$BASE/v1/searches/$ID/jobs?offset=$OFFSET&limit=500")
  echo "$PAGE" | jq -c '.items[] | {title, companyName, link}'
  OFFSET=$((OFFSET + $(echo "$PAGE" | jq .count)))
  [ "$(echo "$PAGE" | jq .done)" = true ] && break
  sleep 1
done
curl -s -H "Authorization: Bearer $KEY" $BASE/v1/searches/$ID | jq '{status, jobCount, errors}'
```

### JavaScript (browser or Node 18+)

```js
const BASE = "http://localhost:8000";
const KEY = "devkey";
const call = async (path, options = {}) => {
  const res = await fetch(BASE + path, {
    ...options,
    headers: { Authorization: `Bearer ${KEY}`, "Content-Type": "application/json" },
  });
  if (!res.ok) throw new Error(`${res.status}: ${JSON.stringify((await res.json()).detail)}`);
  return res.json();
};

/** Starts a search and calls onJobs(newJobs) as they arrive. Resolves with the final run. */
async function search(body, onJobs) {
  const { id } = await call("/v1/searches", { method: "POST", body: JSON.stringify(body) });
  let offset = 0;
  for (;;) {
    const page = await call(`/v1/searches/${id}/jobs?offset=${offset}&limit=500`);
    if (page.count) onJobs(page.items);
    offset += page.count;
    if (page.done) return call(`/v1/searches/${id}`);
    if (page.count < 500) await new Promise((r) => setTimeout(r, 1000));
  }
}

const run = await search(
  { queries: [{ keywords: "react developer", location: "Egypt" }], postedWithinSeconds: 604800 },
  (jobs) => jobs.forEach((j) => console.log(j.title, "-", j.companyName)),
);
console.log(run.status, run.jobCount, run.errors);
```

From a browser page on **another origin**, the server must allow it: set `AGENT_CORS_ORIGINS` to that origin.

### Python (httpx)

```python
import time
import httpx

BASE, KEY = "http://localhost:8000", "devkey"
client = httpx.Client(base_url=BASE, headers={"Authorization": f"Bearer {KEY}"}, timeout=30)


def search(body: dict):
    """Yields jobs as they are found. The final run is available afterwards via client.get(...)."""
    run = client.post("/v1/searches", json=body)
    run.raise_for_status()
    run_id, offset = run.json()["id"], 0
    while True:
        page = client.get(f"/v1/searches/{run_id}/jobs", params={"offset": offset, "limit": 500}).json()
        yield from page["items"]
        offset += page["count"]
        if page["done"]:
            return
        if page["count"] < 500:
            time.sleep(1)


for job in search({"queries": [{"keywords": "react developer", "location": "Egypt"}]}):
    print(job["title"], "-", job["companyName"])
```

### Stop a search that is taking too long

```bash
curl -s -X DELETE -H "Authorization: Bearer $KEY" $BASE/v1/searches/$ID   # still says "running"
sleep 1
curl -s -H "Authorization: Bearer $KEY" $BASE/v1/searches/$ID | jq .status  # "cancelled"
```

### Pick up a search later or from another process

Searches live on the server, not in your client. Anyone with a key and the id can read the same search for an
hour after it finishes. Remember the id (the web UI keeps its recent ids in the browser) and start reading again
from `offset=0`.

### Which sources work from here?

```bash
python scripts/live_check.py "react developer" "Egypt"
```

The script runs one tiny real search per source and reports which succeeded. Run it from the machine that hosts
the agent: whether a site blocks you depends on that machine's address.

## Behaviour worth knowing

### Limits and caps

| Limit | Value | Where it comes from |
| --- | --- | --- |
| Queries per search | 20 | request validation |
| Jobs per query, per source | 1000 | request validation |
| Posting window | 90 days | request validation |
| Jobs held by one search | 5000 (`AGENT_MAX_JOBS_PER_RUN`) | extra jobs are dropped and sources stop early |
| Searches running at once | 2 (`AGENT_MAX_CONCURRENT_RUNS`) | the rest wait as `queued` |
| Searches kept in memory | 100, and for 1 hour after finishing | `AGENT_MAX_STORED_RUNS`, `AGENT_RUN_TTL_SECONDS` |

The maximum a search can return is about `queries x sources x limitPerQuery`, capped by the 5000 above.

### Speed: why a search takes the time it does

The agent sends **one request at a time to each site, about 1.25 seconds apart** (`AGENT_MIN_DELAY_SECONDS` plus half
of `AGENT_DELAY_JITTER_SECONDS`), with at most 2 in flight (`AGENT_HOST_CONCURRENCY`). That is on purpose: it is what
keeps sites from blocking the agent. Different sites run side by side, so the slowest site decides how long a search
takes, and that is nearly always LinkedIn, because of how many requests it needs:

> requests per query = `ceil(limitPerQuery / 10)` result lists **+ `limitPerQuery` posting pages** (if `fetchDetails`)

| Search (LinkedIn only) | With descriptions | Without (`fetchDetails: false`) |
| --- | --- | --- |
| 1 query x 50 jobs | 55 requests, about 70 seconds | 5 requests, about 6 seconds |
| 6 queries x 50 jobs | 330 requests, about 7 minutes | 30 requests, about 40 seconds |
| 20 queries x 50 jobs | 1,100 requests, about 23 minutes | 100 requests, about 2 minutes |

Postings already in the cache cost nothing, so repeats are faster. The web UI shows this estimate under the form.

**Jobs stream in while it works.** Each job is available as soon as its own posting has been read (the first one after
a few seconds), so read the jobs while the search runs instead of waiting for `succeeded`.

**What does not make it faster** (measured, not guessed):

- *Running queries in parallel:* the pacing is per site, so the total stays the same.
- *More simultaneous searches* (`AGENT_MAX_CONCURRENT_RUNS`): they share the same per-site pacing.
- *Running several agent processes:* each process paces itself, so two of them send LinkedIn **twice as many requests
  per second from your address**. That halves the time and is exactly what gets an address blocked. Don't.

**What does:**

1. **Skip descriptions when you can** (`fetchDetails: false`, the UI's "Open every posting" box): about 10 times fewer
   requests. You still get title, company, place, date and link.
2. **Ask for less:** fewer queries (merge near-duplicates such as "react developer" and "react engineer"), a shorter
   `postedWithinSeconds`, a lower `limitPerQuery`.
3. **Use the cache:** run the same search again later and the postings already opened are free.
4. **Let the quick sites carry some of the load.** Remotive and Remote OK answer in seconds.

**If you accept a higher chance of being blocked,** lower `AGENT_MIN_DELAY_SECONDS` (and the jitter). For example 0.6 and
0.3 gives a gap of 0.75 seconds, about 1.7 times faster than the default. LinkedIn blocks fast requests quickly, and a
block costs far more time than it saves (the agent then pauses that site for `AGENT_BLOCK_COOLDOWN_SECONDS`).

### De-duplication

Within one search each job id appears once, even when two queries find the same posting.

### Ordering

Jobs come back in the order they became ready, which is not sorted by date or relevance. A posting that was already
cached arrives before ones that had to be fetched. Sort on your side.

### Work types

`workTypes` is applied by each source in its own way:

- **LinkedIn** sends it to LinkedIn's own work-type filter.
- **Remotive and Remote OK** only list remote jobs. If you pass `workTypes` that does not include `remote`, those
  sources return nothing (and finish as `done`, not as an error).

### Locations

- **LinkedIn** searches the place you give.
- **Remotive** keeps postings open to that place or to the whole world.
- **Remote OK** has one worldwide feed; the place is matched against its location text.

### Time window

`postedWithinSeconds` is sent to LinkedIn as its own filter, and applied to the posting date by the two feed sources.

### fetchDetails

On LinkedIn the search page only shows cards (title, company, place, date, link). With `fetchDetails: true`
the agent opens each posting too, to add `descriptionText`, `seniorityLevel`, `employmentType` and
`applicantsCount`. That is one extra request per job, so it is slower and more likely to be blocked. Postings it
opened in the last week are served from the on-disk cache without a new request
(`AGENT_DETAIL_CACHE_TTL_SECONDS`). Remotive and Remote OK already include the description in their feeds, so the flag
changes nothing there.

### Politeness and blocking

The agent pauses between requests to the same site (`AGENT_MIN_DELAY_SECONDS`), retries with backoff (and obeys a
`Retry-After` header), uses no logins or cookies, and keeps an on-disk cache so it never opens the same posting twice
in a week. Sites can still refuse it, LinkedIn most of all. What happens then:

- **It says so.** A refusal shows up in the run's `errors` as a message starting with `Blocked:`, naming the site and
  the reason (`HTTP 429`, or `LinkedIn sent the agent to a login page`). The search ends as `partial` (some jobs) or
  `failed` (none). A login or verification page is recognised as a refusal, not mistaken for "no results".
- **It backs off.** The agent stops sending anything to that site for `AGENT_BLOCK_COOLDOWN_SECONDS` (default 120).
  Further searches in that time fail at once with `paused for another Ns`, instead of prolonging the block. Other
  sites are not affected. Set it to `0` to turn the pause off.
- **It keeps what it found.** On LinkedIn, if the posting pages are refused but the result list worked, every job from
  the list is kept (title, company, place, date, link) and only the descriptions are missing. Run the same search later
  and the postings it did open are served from the cache.

No setting can guarantee a site will answer. LinkedIn's terms of use do not allow automated access, and it blocks
datacenter addresses and heavy use quickly. The agent is built for light, personal searches.
See [Troubleshooting](#troubleshooting-blocked-errors) for what helps.

### Restarts

Searches are held in memory: after a restart their ids return `404`. The detail cache is on disk and survives.

## Configuration

Environment variables, all prefixed `AGENT_` (also read from a `.env` file). See `.env.example`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `AGENT_API_KEYS` | none | Comma separated keys. Required unless auth is disabled. |
| `AGENT_AUTH_DISABLED` | `false` | Skip key checks. Private networks only. |
| `AGENT_CORS_ORIGINS` | none | Origins allowed to call from a browser on another site, or `*`. |
| `AGENT_UI_ENABLED` | `true` | Serve the web UI at `/ui/`. `false` removes it and the `/` redirect. |
| `AGENT_ENABLED_SOURCES` | `linkedin,remotive,remoteok` | Which sites run. |
| `AGENT_DATABASE_PATH` | `data/cache.db` | The on-disk detail cache. |
| `AGENT_DETAIL_CACHE_TTL_SECONDS` | 7 days | How long an opened posting is reused. |
| `AGENT_FETCH_BACKEND` | `httpx` | `curl_cffi` impersonates a browser's TLS fingerprint (needs the `stealth` extra). |
| `AGENT_PROXY_URL` | none | Outgoing proxy. |
| `AGENT_USER_AGENT` | a desktop browser | The `User-Agent` sent to sites. |
| `AGENT_REQUEST_TIMEOUT_SECONDS` | 20 | Per request. |
| `AGENT_MIN_DELAY_SECONDS` / `AGENT_DELAY_JITTER_SECONDS` | 1.0 / 0.5 | Pause between requests to one host, plus a random extra. |
| `AGENT_HOST_CONCURRENCY` | 2 | Requests in flight to one host. |
| `AGENT_MAX_RETRIES` / `AGENT_RETRY_BACKOFF_SECONDS` | 3 / 2.0 | Retries on failures and throttling. |
| `AGENT_BLOCK_COOLDOWN_SECONDS` | 120 | After a site blocks the agent, send it nothing for this long. `0` turns the pause off. |
| `AGENT_MAX_CONCURRENT_RUNS` | 2 | Searches running at once. |
| `AGENT_MAX_STORED_RUNS` / `AGENT_RUN_TTL_SECONDS` | 100 / 3600 | How many searches are kept and for how long. |
| `AGENT_MAX_JOBS_PER_RUN` | 5000 | Cap on jobs in one search. |
| `AGENT_LOG_LEVEL` | `INFO` | Logging level. |

## Troubleshooting: "Blocked" errors

A `Blocked:` error means the site refused or throttled the agent. It is the site protecting itself, not a fault in your
request. Things that help, roughly in order:

1. **Find out who answers right now.** In the web UI, press **Check sources** in the Agent box. It sends one tiny
   request to each site and tells you which ones work and which are blocked, with the exact reason.
2. **Wait a few minutes.** Blocks on light use usually pass. The agent already leaves the site alone for
   `AGENT_BLOCK_COOLDOWN_SECONDS`; searching again before that ends fails immediately by design.
3. **Ask for less.** Fewer queries per search, a lower `limitPerQuery`, and `"fetchDetails": false` (the UI's
   "Open every posting" box). Opening each posting is one extra request per job, which is what most often trips
   LinkedIn. You still get title, company, place, date and link, and you can search again later for descriptions.
4. **Use the other sources meanwhile.** Remotive and Remote OK publish open JSON feeds, so they are much less likely to refuse the agent.
5. **Run it from your own computer** on your normal home connection. Cloud and datacenter addresses are blocked far
   more often than home ones.

What each message means:

| Message contains | Meaning |
| --- | --- |
| `HTTP 429` | Too many requests. Wait, then ask for less. |
| `HTTP 999` or `HTTP 403` | The site flagged the agent as automated. Same advice; if it persists from your connection, that site is not usable from there. |
| `sent the agent to a login page` / `showed a verification page` | LinkedIn wants a login or a human check. The agent will not log in or solve checks. |
| `paused for another Ns` | An earlier refusal started the cool-down. Nothing was sent. |
| `Jobs found so far were kept` | The list worked but the posting pages were refused, so some jobs have no description. |

## The built-in web UI

Open the server's address in a browser (`http://localhost:8000/`). It redirects to `/ui/`.

1. **Connect**: paste one of your API keys. It is kept for the tab, or on the device if you tick *Remember*.
   A server running without keys lets you straight in.
2. **New search**: queries (keywords and an optional place), sources, how recent, jobs per query, work type, and
   whether to open every posting. *Show as an API call* prints the exact `curl` command the button sends, which is
   the quickest way to learn the request format.
3. **Watch it run**: a radar shows each job as it is found; below it are per-source progress, errors and a
   *Cancel search* button.
4. **Work with the results**: filter by text or source, sort, page through them, expand descriptions, open the
   posting, or download everything as CSV or JSON.
5. **Check sources** (Agent box) tests each site with one tiny request, and a search that hits a block explains what to try.
6. **Recent searches** (kept in the browser) reopen a finished search, and *Edit as new search* loads a past
   request back into the form. The server keeps a search for about an hour after it finishes.

The UI is plain HTML, CSS and JavaScript served by the agent itself: no build step, nothing loaded from other sites,
and a strict Content-Security-Policy. It only calls the API documented above, so anything you can do there you can
script. Set `AGENT_UI_ENABLED=false` to turn it off.
