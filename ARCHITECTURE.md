# Erecruit Hub – architecture

## What was there

Six folders, each a set of standalone scripts with its own copy of the API client, `.env`, lookup
tables and venv. Specific problems:

- **Duplication.** Five WebAPI clients, two QuickSearch clients, two duplicate-check engines, two
  `Table of Owner IDs.xlsx` copies, the same constants (sources, owners, types) in a dozen places.
  `add_companies_*` existed as 5 versions (`*_UPGRADE`, `_v2`, `_v3`, `_PROD`, `.bak`).
- **Coupling by file path.** The company loader imported the precheck through
  `sys.path.insert(.., "../add contact using company via api")`; the precheck read credentials from a
  third folder's `.env`.
- **Run time.** Every row was sequential. Tokens lasted ~10 minutes and were pasted by hand, so long
  loads died with a 401 midway (one script asked for a fresh token after the precheck "in case").
  Lookup workbooks were re-read on every run; QuickSearch logged in again every run.
- **Unsafe defaults.** `add_positions.py` was hard-wired to the TEST host; a failed QuickSearch
  silently counted as "no duplicate"; `update_*` scripts only partly read back their writes.
- **No interface.** PowerShell, one command at a time, results read back from `.txt` files.

## Shape now

```
erecruit-hub/
  run.py                      entry point (serve | tools | run)
  data/lookups/*.xlsx         the one copy of owner/state/position tables
  backend/erecruit_hub/
    settings.py               one .env; (environment, entity) -> host/credentials
    reference.py              static IDs (sources, types, industries, tags, statuses...)
    lookups.py                spreadsheet lookups, cached until the file changes
    tables.py                 read any xlsx/csv; write the styled result workbooks
    clients/
      auth.py                 token store: client_credentials auto-refresh > pasted > env
      webapi.py               the WebAPI client: pooling, rate limit, retry, 401 refresh, dry-run recorder
      quicksearch.py          v1 QuickSearch: shared logins, 10-min result cache, rate limit
    services/                 one module per tool, all with run(ctx, params) -> summary
      precheck.py             QuickSearch duplicate rules (shared by loaders + dupe check)
      dupecheck/              SQL duplicate engine (ported intact)
      company_loader.py  contact_loader.py  position_loader.py
      owner_update.py  contact_fields.py  dupe_check.py  address_validation.py
    jobs.py                   background jobs: log, progress, result table, files, cancel, history
    tools.py                  tool registry (API, CLI and UI all read it)
    main.py                   FastAPI: /api/* + serves the built frontend
  frontend/                   React + TypeScript (Vite), one page per tool
  tests/
```

Layers only depend downward: `main/cli -> tools -> services -> clients -> settings/reference`.
A service never knows whether it is running from the web or the CLI; it gets a `JobContext` to log,
report progress, add result rows and save files.

## Run-time changes

| Before | Now |
|---|---|
| Rows one at a time | Independent units in parallel (`HUB_ROW_WORKERS`, default 4). A company and its contact rows stay together and in order. |
| No rate control | Shared rate limiter per host (WebAPI 12/s, under the 1000/min limit) so parallelism can't trip throttling. |
| Pasted tokens expire mid-load | Client-credentials tokens refresh before expiry and on 401, once per process for all threads. |
| Precheck, then a token-expiry gap, then the load | Precheck and load are one job. |
| QuickSearch login per run, no cache | Logins kept 20 min, results cached 10 min across jobs. |
| Lookup xlsx re-read every run | Cached until the file's modified time changes. |
| Retry only in some scripts | Every call retries network errors, 429 and 502–504 with backoff. |

## Behaviour changes (intentional)

- Contact phones are sent as digits (the company loader already did; the contact loader sent them raw).
  Numbers with an extension (`x102`) are kept as typed.
- A QuickSearch failure makes the row **REVIEW**, never NEW.
- Every created company/contact/position is read back (GET) after the writes.
- Positions: a row with an unresolved required lookup is **not sent** (it used to post ID 0).
- A live run with no token fails before the first write instead of failing every row.
- Positions: `StartTime`/`EndTime` are sent empty (the old script sent the API docs' sample word "string");
  a start date typed as text is read as a date (end = start + 30 days), and an unreadable one stops the
  row. If a position fails after its worksite address was created, the result names that address.
- Change owners, "also move the company": the company only moves if its contact moved, and it gets the same
  "currently owned by" check (the old script moved it unconditionally).
- Contact status / type / source: after a STOP, the contacts not reached are listed as NOT RUN.
- Tokens: with client ID/secret set up, they always win; pasting a token for that target is refused.
- Job history keeps every result row (the browser still gets the first 5000) and shows jobs cut off by a
  restart as "Interrupted".

Request payloads were verified against the legacy scripts' dry runs: the company loader's 373
requests for the Permit 11.2026 file are identical; the contact loader differs only in phone format.

## Safety model

- Dry run is the default everywhere; the Live toggle resets on reload.
- Live needs `confirm_live=true` server-side (UI: type `LIVE`; CLI: `--live` + typed confirmation).
- Read-only tools (duplicate check, quick search, address validation) can't run writes at all.
- Credentials are only read from `.env`/memory and never returned by the API (only "set / not set").
- Server binds to 127.0.0.1.

## Adding a tool

1. `services/my_tool.py` with `run(ctx, params) -> dict`.
2. Register it in `tools.py`.
3. Add a page in `frontend/src/pages/tools.tsx` (wrap `ToolPage`, declare options) and a route + nav entry.

## Known gaps / next steps

- The SQL duplicate engine (`services/dupecheck/`) keeps its own normalizer and a short hard-coded
  owner list for load files; it should move onto `lookups.owners()` and `precheck` normalizers.
- `PUT /Contact` ignores StatusID (Erecruit bug); the tool reports it, Workflow 2.0 covers new contacts.
- Single-user local app: no login. If it is ever hosted for the team, add auth (e.g. Entra ID) first.
- The planned MCP server (`find_company`, `find_contact`, `dupe_check_sheet`) can call `services/` directly.
