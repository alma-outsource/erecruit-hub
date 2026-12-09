# Erecruit Hub: developer guide

For engineers who will run, change or extend the Hub. It covers how the system is put together, how a
request flows through it, every configuration setting, and the security model in detail.

Related documents:
- [HOW-IT-WORKS.md](HOW-IT-WORKS.md): the plain-English overview (start there if you're new).
- [../ARCHITECTURE.md](../ARCHITECTURE.md): why it was rebuilt, and deliberate behaviour changes vs the
  legacy scripts.
- [../README.md](../README.md): day-to-day commands.

---

## 1. Quick start

```powershell
cd erecruit-hub
.\setup.ps1                                   # venv (Python 3.12) + packages + frontend build + creates .env
notepad .env                                  # fill in credentials (see section 8)
.\.venv\Scripts\python.exe run.py serve       # http://127.0.0.1:8765
```

Development loop:

```powershell
.\.venv\Scripts\python.exe run.py serve                 # terminal 1: API on :8765
cd frontend; npm run dev                                # terminal 2: UI with hot reload on :5173 (proxies /api)
.\.venv\Scripts\python.exe -m pytest tests -q           # backend tests
cd frontend; npx tsc -b                                 # frontend type check
cd frontend; npm run build                              # rebuild the UI the Python server serves
```

The Python server serves `frontend/dist`. After changing frontend code, run `npm run build` (or use the
Vite dev server) or you will keep seeing the old UI.

## 2. Repository layout

```
erecruit-hub/
  run.py                        entry point: serve | tools | run
  setup.ps1, Erecruit Hub.bat   one-time setup / double-click launcher
  requirements.txt              Python dependencies
  .env.example                  every setting, documented (copy to .env)
  data/lookups/*.xlsx           owner, state and position lookup tables (the one copy)
  var/                          runtime data (git-ignored): var/jobs/<job id>/...
  backend/erecruit_hub/
    settings.py                 .env loading; (environment, entity) -> Target (host + credential names)
    reference.py                static Erecruit IDs (sources, types, statuses, tags, owner type...)
    lookups.py                  spreadsheet lookups, cached until the file's mtime changes
    tables.py                   read xlsx/csv; write styled result workbooks and CSVs
    clients/
      auth.py                   TokenStore: client_credentials (auto-refresh) > pasted > env token
      webapi.py                 WebApiClient: pooling, rate limit, retries, 401 refresh, dry-run recorder
      quicksearch.py            v1 QuickSearch: cookie login, session + result caches, XML parsing
    services/                   one module per tool, each exposing run(ctx, params) -> dict
      common.py                 client_for, run_parallel, value helpers, require_live_confirmation
      precheck.py               duplicate rules on QuickSearch (used by loaders and the dupe check)
      company_loader.py contact_loader.py position_loader.py
      owner_update.py contact_fields.py dupe_check.py address_validation.py
      dupecheck/                SQL duplicate engine (ported from the legacy app)
    jobs.py                     Job, JobContext, JobManager (background execution + history)
    tools.py                    tool registry (name, title, writes?, run function)
    main.py                     FastAPI app: request guard, /api/*, SPA
    __main__.py                 CLI
  frontend/                     React 19 + TypeScript + Vite + Tailwind v4
  tests/                        pytest suite (no network, no real credentials)
  docs/                         this guide and the plain-English overview
```

## 3. Architecture

### 3.1 Layers

```
  main.py (HTTP)  /  __main__.py (CLI)        transport: parse input, enforce safety, return JSON
              │
          tools.py                              registry: which tools exist, which ones write
              │
          services/*                            business rules, one module per tool
              │
          clients/*  +  jobs.JobContext         outside systems / reporting back
              │
  settings · reference · lookups · tables      configuration, static data, file I/O
```

**Rule: dependencies only point downward.** A service never imports `main`, never knows if it was started
from the web or the CLI, and never talks HTTP itself; it goes through a client. This is what lets one
change (for example token refresh) apply to every tool.

### 3.2 Key abstractions

| Abstraction | Where | Responsibility |
|---|---|---|
| `Target(environment, entity)` | `settings.py` | Which Erecruit site: host URL and the *names* of the env vars holding its credentials. `production`/`test` × `outsource`/`crewforce`. Test uses `ERECRUIT_TEST_*` names, so production credentials can't be sent to the test host. |
| `TokenStore` (`TOKENS`) | `clients/auth.py` | Process-wide bearer tokens per target. Fetches client-credentials tokens, refreshes 60 s before expiry and after a 401, using a generation counter so parallel threads fetch once. |
| `WebApiClient` | `clients/webapi.py` | All WebAPI calls. Per-thread `requests.Session`, shared `RateLimiter` per host, 5 attempts with backoff on network errors, 429 and 502–504. **Dry-run mode records writes (`RecordedCall`) instead of sending them** and returns fake IDs from 900001; reads still go to the server. |
| `QuickSearch` | `clients/quicksearch.py` | v1 RESTServices search. Cookie login per entity (kept 20 min), results cached 10 min, rate-limited. |
| `Job` / `JobContext` / `JobManager` | `jobs.py` | A job is one tool run. `JobContext` is what a service uses to report: `log`, `stage`/`advance` (progress), `set_table`/`add_row` (results), `artifact` (files), `check_cancelled`. `JobManager` runs jobs on a thread pool and persists them. |
| `Tool` | `tools.py` | Registry entry: `name` (URL/CLI id), `title`, `description`, `writes`, `run`, `replaces`. The API, CLI and UI all read it. |

### 3.3 Lifecycle of a run

```
Browser                         main.py                       JobManager / service            Erecruit
  │ POST /api/tools/{t}/jobs        │                                │                          │
  │  (multipart: file, params)      │                                │                          │
  │────────────────────────────────▶│ request guard (Host/Origin)    │                          │
  │                                 │ save upload (extension         │                          │
  │                                 │   whitelist, basename only)    │                          │
  │                                 │ read-only tool → dry_run=True  │                          │
  │                                 │ live without confirm_live → 400│                          │
  │                                 │ submit() ─────────────────────▶│ job folder, input copy,  │
  │◀──── 200 {job}  ────────────────│                                │ job.json ("queued")      │
  │ GET /api/jobs/{id}/events (SSE) │                                │ thread: run(ctx, params) │
  │────────────────────────────────▶│ stream log + status ◀──────────│ ctx.log / add_row ...    │
  │                                 │                                │ client.get/post ────────▶│ (dry run: post/put/
  │                                 │                                │                          │  patch only recorded)
  │◀──── event: status (finished) ──│                                │ summary, artifacts,      │
  │ GET /api/jobs/{id}  (rows)      │                                │ job.json ("succeeded")   │
```

Each job writes `var/jobs/<id>/`: `input_<name>` (copy of the upload, used by "rerun"), `job.log` (full
log), `job.json` (status, summary, every row, newest 5000 log lines), result files (`*_results.xlsx`,
`dry_run_requests.txt`...), and `traceback.txt` on failure.

### 3.4 Concurrency and rate limiting

- `HUB_JOB_WORKERS` (2) jobs run at once; inside a job, `run_parallel` uses `HUB_ROW_WORKERS` (4) threads
  with a bounded queue (2× workers in flight) and stops submitting on cancel.
- Units of work are chosen so ordering that matters is kept: a company and its contact rows are one unit;
  `contact_fields` runs sequentially on purpose (its guard must stop before the next write).
- One `RateLimiter` per host per **process** (`HUB_WEBAPI_RATE`, 12/s vs Erecruit's ~1000/min). The CLI
  and the server are separate processes, so running both at full speed can double the rate.
- Token refresh is thread-safe; a 401 in many threads leads to (normally) one refresh.

## 4. Backend module notes

- **`settings.py`**: `load_env_file()` reads `ROOT/.env` once with `setdefault`, so real environment
  variables win and **editing `.env` needs a restart**. `settings()` (tuning values) is cached. `env()` reads
  live from `os.environ`.
- **`reference.py`**: static IDs that used to be copy-pasted in a dozen scripts. Change them here only.
- **`lookups.py`**: owner/state/position tables from `data/lookups/*.xlsx`, cached by file mtime. `owners()`
  resolves a name or Recruiter ID; unknown names are errors before any write.
- **`tables.py`**: `read_table()` reads the first *visible* sheet (or a named one) and de-duplicates
  headers; `write_xlsx()` colours a verdict column (OK green, EXISTS/FAILED red, REVIEW amber...).
- **Services**: each module docstring describes the input sheet, what is written, the result values and
  output files. Common patterns: resolve every lookup before writing; read back after writing
  (`_verify`); `limit` param ("only the first record"); dry run produces `dry_run_requests.txt`.
- **`main.py`**: thin transport. Pydantic models for JSON bodies; uploads go to a temp folder and are moved
  into the job folder; SSE sends the log after `?after=` (the last seq the page saw, 0 at first) then streams new lines and status every 0.5 s.
- **`__main__.py`**: `run.py tools`, `run.py run TOOL FILE [--environment] [--entity] [--live --yes]
  [--set k=v]`. `--live` asks you to type LIVE unless `--yes`. CLI jobs appear in the web history.

## 5. HTTP API

All under `/api`. JSON unless noted. No authentication (local single-user app; see section 7).

| Method & path | Purpose |
|---|---|
| `GET /health` | Liveness: `{ok, time}` |
| `GET /meta` | Tools (name, title, description, writes, replaces) and lookup lists for the forms |
| `GET /status` | Credential **status** per target (booleans, host) and token source/expiry. Never values. |
| `POST /auth/token` `{environment, entity, token}` | Keep a pasted token in memory. 400 if client credentials are configured for that target. |
| `DELETE /auth/token?environment=&entity=` | Forget a pasted token |
| `GET /search?q=&entities=&environment=` | QuickSearch across entities (read-only) |
| `POST /files/inspect` (multipart `file`, `sheet`) | Preview: sheets, headers, first rows, suggested tool |
| `POST /tools/{tool}/jobs` (multipart `file`, `export_file`, `params` JSON) | Start a job. Server merges safety rules (below). |
| `POST /jobs/{id}/rerun` `{dry_run, confirm_live, limit}` | Same input and options, new mode/limit |
| `GET /jobs?tool=&limit=` | History, newest first (no rows) |
| `GET /jobs/{id}` | One job with rows (first 5000) |
| `POST /jobs/{id}/cancel` | Cooperative cancel: stops at the next row boundary |
| `GET /jobs/{id}/events` | Server-sent events: `event: log` and `event: status` |
| `GET /jobs/{id}/files/{name}` | Download a result file (only names registered as artifacts) |

Any other path serves the built SPA; unknown `/api/...` paths return 404.

## 6. Frontend

```
src/
  api.ts            the only module that calls the backend; typed responses
  mode.tsx          ModeProvider: Environment / Entity / Dry-run toggles (+ /api/meta)
  requirements.ts   which connections a run needs (drives the "Not connected" warning)
  main.tsx          routes
  components/
    Layout.tsx      sidebar, top-bar toggles, Live / Test banners
    ToolPage.tsx    shared frame for every tool: file → options → run
    JobView.tsx     live job page: SSE log, progress, outcome line, results, downloads, go-live
    LiveDialog.tsx  confirmation dialog for anything that writes
    ui.tsx          Card, Field, Badge, DataTable, FileDrop, ...
  pages/tools.tsx   one small component per tool (declares its options only)
  pages/other.tsx   Home, Quick search, Job history, Job page, Settings
  styles.css        Tailwind v4 theme: brand #1A5598 / #50853D, navy #13263a, Helvetica + Calibri
```

- The frontend holds **no secrets and no business rules**. It sends options; the server decides.
- Global toggles are merged into every job's params in `ToolPage`. Live mode is **not** persisted: it
  resets to Dry run on reload.
- Live runs require typing `LIVE` in `LiveDialog`, which sends `confirm_live: true` (and `limit: 1` for
  "only the first record"). The server enforces `confirm_live` independently.

## 7. Security

### 7.1 Threat model

The Hub is a **single-user application running on the user's own PC**. It holds credentials that can
create and change records in production Erecruit, and its job folders contain business contact data
(names, emails, phones) from uploaded spreadsheets.

| Threat | Mitigation |
|---|---|
| Someone on the network uses the app | Binds to `127.0.0.1` only. `--host` exists but must not be used without adding authentication. |
| A website open in the user's browser drives the app (CSRF), e.g. posts a file with `confirm_live` | **Request guard** in `main.py`: state-changing requests (POST/PUT/PATCH/DELETE) with a non-local `Origin` header get 403. Browsers always send `Origin` on cross-site POSTs. |
| DNS rebinding: a website re-points its domain to 127.0.0.1 to read job results | **Request guard**: any request whose `Host` header isn't a local name (`127.0.0.1`, `localhost`, `::1`, plus `HUB_ALLOWED_HOSTS`) gets 403. |
| Accidental live writes | Dry run is the default everywhere; Live resets on reload; typed `LIVE` confirmation; server rejects live runs without `confirm_live`; read-only tools are forced to dry run server-side; "only the first record" option. |
| Writing to the wrong system | Separate `ERECRUIT_TEST_*` credentials (production credentials are never sent to the test host, and vice versa); target shown in every confirmation and on every job. |
| Changing records someone else owns | `owner_update` "currently owned by" guard on contacts **and** companies; `contact_fields` stops the whole run if a guarded field (name, title, company) changes. |
| Secrets leaking | See 7.2. |
| Path traversal via upload/download names | Uploads keep only the basename (`Path(name).name`) and an extension whitelist (`.xlsx .xlsm .csv .pdf .txt`); downloads only serve names the job registered as artifacts. |
| Malicious spreadsheet content | Files are parsed as data (openpyxl/csv/pdfplumber); nothing is executed. Result workbooks are written by openpyxl. |

### 7.2 Secrets: where they live and where they must never go

| Secret | Stored | Sent to | Never |
|---|---|---|---|
| WebAPI client ID/secret (`ERECRUIT_[TEST_]CLIENT_ID/SECRET[_CF]`) | `.env` | Erecruit `/t/token` (HTTPS, form body) | API responses, logs, the browser |
| WebAPI bearer tokens | Process memory (`TokenStore`) | Erecruit, `Authorization` header | Disk, logs, API responses (`/status` shows source and expiry only) |
| Pasted token (Settings page) | Process memory only | Browser → server once (POST body) | Disk; lost on restart by design |
| QuickSearch user/password | `.env` | Erecruit `Authenticate`, **in the query string** (that API's design) | Error messages: login network errors are re-raised without the URL (`from None`) |
| SQL user/password | `.env` | SQL Server via ODBC | Logs |
| Google Maps key | `.env` | Google, `X-Goog-Api-Key` **header** (not `?key=`) | URLs, error messages, result files |

Rules for contributors:

1. **Never return, log, or write a secret.** Status endpoints return booleans. When wrapping a `requests`
   exception, remember its message contains the full URL; never put a secret in a URL if you can avoid it,
   and if the API forces it, re-raise without the original (`raise X(...) from None`).
2. **Secrets come from `.env` via `settings.env()`/`Target`**, never from request parameters, never from
   the frontend, never hard-coded.
3. **`.env` and `var/` are git-ignored.** Never commit them, paste them into tickets, or attach job folders
   to emails without removing `input_*` files.
4. **Tests must not use real credentials.** `conftest.py` strips `ERECRUIT_*`/`GOOGLE_MAPS*` and disables
   `.env` loading for every test.

### 7.3 Frontend vs backend: where configuration and secrets belong

Anything in the frontend is **public**. Vite inlines `import.meta.env.VITE_*` values into the JavaScript
bundle at build time; anyone who opens the app can read them with the browser's developer tools, and they
sit in plain text in `frontend/dist`. A client secret placed there is effectively published.

So in this project:

- **Backend (`erecruit-hub/.env`, read by Python):** client IDs and secrets, tokens, passwords, API keys,
  hosts, tuning. The server uses them to call Erecruit/Google on the user's behalf. The browser only ever
  learns *whether* they are set.
- **Frontend:** no secrets and no `VITE_*` credentials. It knows only its own API (`/api`, proxied by Vite in
  development). The one secret that passes through it is a token the user pastes on the Settings page,
  which goes straight to the server and is kept in server memory.

This is also why the browser never calls Erecruit directly: it would need the token in JavaScript, and
Erecruit would have to allow cross-origin calls.

### 7.4 Data at rest

`var/jobs/<id>/` keeps the uploaded spreadsheet (`input_*`), results and logs **indefinitely**, unencrypted.
These contain business contact data. Treat the folder as confidential, rely on the PC's disk encryption
(BitLocker) and account security, and clear old jobs periodically. Automatic retention is a known gap.

### 7.5 Before hosting this for a team

The current model assumes one trusted user on one PC. To serve it to others you would need at least:
sign-in (e.g. Microsoft Entra ID) on every route, per-user audit of live runs, HTTPS, server-side secret
storage (e.g. a vault rather than `.env`), per-user job visibility, job-folder retention, and
`HUB_ALLOWED_HOSTS` set to the real host name. Do not just change `--host`.

## 8. Configuration reference

All settings live in `erecruit-hub/.env` (template: `.env.example`). Restart the server after editing.

| Variable | Default | Used by |
|---|---|---|
| `ERECRUIT_CLIENT_ID`, `ERECRUIT_CLIENT_SECRET` (+ `_CF`) | | Production WebAPI tokens (preferred) |
| `ERECRUIT_TOKEN` (+ `_CF`) | | Production fallback token |
| `ERECRUIT_TEST_CLIENT_ID`, `ERECRUIT_TEST_CLIENT_SECRET`, `ERECRUIT_TEST_TOKEN` (+ `_CF`) | | Test environment credentials |
| `ERECRUIT_HOST` / `_CF` | `https://erecruit.outsource.net` / `https://erecruit.crewforce.com` | Production hosts |
| `ERECRUIT_TEST_HOST` / `_CF` | `https://erecruitupgrade.outsource.net` / empty (no Crewforce test) | Test hosts |
| `ERECRUIT_USER`, `ERECRUIT_PASS` | | QuickSearch login |
| `ERECRUIT_SQL_SERVER`, `_DB`, `_TRUSTED`, `_USER`, `_PASSWORD`, `_DRIVER`, `_ENCRYPT`, `_TRUST_CERT` | `TRUSTED=1`, `ENCRYPT=yes` | SQL duplicate check |
| `ERECRUIT_SQL_TIMEOUT`, `ERECRUIT_SQL_QUERY_TIMEOUT` | 15, 600 s | SQL connect / query timeouts |
| `GOOGLE_MAPS_API_KEY` | | Address validation |
| `HUB_ROW_WORKERS`, `HUB_JOB_WORKERS` | 4, 2 | Parallelism |
| `HUB_WEBAPI_RATE`, `HUB_QS_RATE` | 12, 12 per second | Rate limits |
| `HUB_REQUEST_TIMEOUT` | 30 s | HTTP timeout for Erecruit calls |
| `HUB_WORK_DIR` | `var` | Job storage |
| `HUB_ALLOWED_HOSTS` | empty | Extra Host names the request guard accepts |

## 9. Testing

`tests/` runs offline in about a second. Fakes stand in for Erecruit (fake clients, monkeypatched
`requests`), and every test gets its own `HUB_WORK_DIR`.

| File | Covers |
|---|---|
| `test_loaders.py` | Company blocks, dry-run payloads (digits phones, owner IDs, audit notes), live confirmation, precheck verdicts |
| `test_webapi.py` | Dry run sends nothing, 401 refresh, retries, missing-token errors, test/production credential separation |
| `test_api.py` | Meta, inspect, job lifecycle, rerun, live-without-confirmation rejected |
| `test_fixes.py` | Owner guard on companies, position dates/times, token preference, job history, stopped runs |
| `test_security.py` | Request guard (cross-site, DNS rebinding), no secrets in QuickSearch errors, Google key in header |

Before merging a change to a loader, also compare its `dry_run_requests.txt` for a real file before and
after: request payloads are the contract with Erecruit.

## 10. Adding a tool

1. `backend/erecruit_hub/services/my_tool.py` with `run(ctx, params) -> dict`:
   - call `require_live_confirmation(params)` first if it writes;
   - get a client with `client_for(params, ctx)` (honours environment, entity and dry run);
   - resolve every lookup and validate input **before** the first write;
   - `ctx.set_table(columns, [])`, then `ctx.add_row(...)` per row; `ctx.stage(...)`/`ctx.advance()`;
   - read back what you wrote; support `limit`; return summary counts.
2. Register it in `tools.py` (set `writes=True` if it can change Erecruit).
3. Frontend: a page in `pages/tools.tsx` wrapping `ToolPage` with its options, a route in `main.tsx`, a nav
   entry in `Layout.tsx`, and its connection needs in `requirements.ts`.
4. Tests: a dry-run test with a fixture file, plus tests for its safety rules.

## 11. Conventions

- Dry run first, always; a writing tool must produce an accurate preview.
- Comments explain *why* (business rules, safety); module docstrings describe the tool for its users.
- Python line length ~110; keep a file's existing line endings (some are CRLF).
- Result values are short upper-case words (OK, NEW, EXISTS, REVIEW, SKIPPED, FAILED, NOT SENT...): the
  UI colours them by the first word.

## 12. Troubleshooting

| Symptom | Likely cause |
|---|---|
| "Not connected" warning on a tool page | The connection it needs isn't in `.env` (or the server wasn't restarted after editing it) |
| 401 errors on a pasted token | Pasted tokens expire after ~10 minutes; set up client credentials instead |
| `403 Host not allowed` | Opened via a name other than `127.0.0.1`/`localhost`; use those, or set `HUB_ALLOWED_HOSTS` |
| UI changes don't appear | Rebuild the frontend (`npm run build`) or use the Vite dev server |
| A job shows "Interrupted (server restarted)" | The server stopped while it ran; check `job.log`, rerun what is missing |
| Position result names an unused worksite address | The position POST failed after the address was created; delete it in Erecruit |

## 13. Known gaps

- The SQL duplicate engine (`services/dupecheck/`) has its own normaliser and a short owner list.
- `PUT /Contact` ignores `StatusID` (Erecruit bug); the tool reports it.
- Rate limiting is per process (CLI + server together can exceed it).
- The QuickSearch result cache doesn't evict; uploads' temp folders aren't always cleaned.
- No retention policy for `var/jobs`.
- Position `StartTime`/`EndTime` are now sent empty and the Google key is sent as a header: both are
  correct per the API contracts but should be confirmed on the first real run.
