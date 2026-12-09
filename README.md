# Erecruit Hub

One app for every Erecruit data tool that used to live in six separate folders of scripts.
A Python backend does the work; a web frontend (multi-page) runs it.

| Page | Replaces |
|---|---|
| Quick search | `probe_quicksearch_*.py` |
| Duplicate check (Live API / SQL / SSMS) | `Erecruit Duplicate Check`, `qs_dupecheck.py`, `erecruit_company_lookup.py` |
| Validate addresses | `Address Validator/address_validator.py` |
| Load → New companies | `add_companies_and_contacts_from_csv_PROD.py` (and the UPGRADE v1–v3 copies) |
| Load → Contacts to companies | `add_contacts_to_company.py` |
| Load → Positions | `add_positions.py` |
| Update → Change owners | `update_contact_owner.py` |
| Update → Contact status / type / source | `update_contact_status.py`, `update_contact_source_type.py` |

The old folders were not changed. Their lookup tables were copied to `data/lookups/`.

## Setup (once)

```powershell
cd erecruit-hub
.\setup.ps1          # venv + Python packages + frontend build + creates .env
notepad .env         # fill in what you have (see comments in the file)
```

## Run

Double-click **Erecruit Hub.bat**, or:

```powershell
.\.venv\Scripts\python.exe run.py serve
```

Then open http://127.0.0.1:8765. The server listens on this PC only.

## The toggles (top bar, every page)

- **Environment**: Production or Test (erecruitupgrade).
- **Entity**: Outsource or Crewforce. Records land in the entity of the API client, so this picks the client.
- **Run mode**: **Dry run** (default; shows every request that *would* be sent, writes nothing) or **Live**.
  Live resets to Dry run on reload, and every live run asks you to type `LIVE`.

On a job page, after a dry run, **Preview looks right – run LIVE…** re-runs the same file and settings live.
The confirmation shows what the dry run found; tick **Only the first record** to load one record as a test,
check it in Erecruit, then run the rest.

A tool page warns before you run if a connection it needs (WebAPI token, QuickSearch login, SQL, Google key)
is not set up.

New to the project? Start with the plain-English guide: [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md).
Developers: architecture, API, security model and how to add a tool are in [docs/DEVELOPER-GUIDE.md](docs/DEVELOPER-GUIDE.md).

## Command line

Same code as the web app; runs appear in the web app's Job history.

```powershell
.\.venv\Scripts\python.exe run.py tools
.\.venv\Scripts\python.exe run.py run load-contacts "C:\path\contacts.xlsx" --entity crewforce --set source_id=331
.\.venv\Scripts\python.exe run.py run load-contacts "C:\path\contacts.xlsx" --entity crewforce --live --set limit=1
```

## Development

```powershell
.\.venv\Scripts\python.exe -m pytest tests        # backend tests
cd frontend; npm run dev                         # hot-reload UI on :5173 (proxies /api to :8765)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the design.
