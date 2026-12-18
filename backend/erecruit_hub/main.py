"""HTTP API + static frontend. Run: python -m erecruit_hub serve

Top layer: turns HTTP requests into calls on tools/jobs/clients; no business logic lives here.
Routes under /api/* serve the React app; any other path returns the built SPA (frontend/dist).
The server binds to 127.0.0.1 and has no login, so it must not be exposed to a network as is.

Safety rules enforced here (not only in the UI): live runs of writing tools need confirm_live=true,
read-only tools are always forced to dry run, and credentials are never returned (status only).
"""
from __future__ import annotations

import asyncio
import getpass
import io
import json
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import lookups, reference
from .clients.auth import TOKENS
from .clients.quicksearch import QuickSearchError, quicksearch
from .jobs import manager
from .settings import ENTITIES, ENVIRONMENTS, FRONTEND_DIST, credential_status, env, settings, target
from .tables import list_sheets, read_table, write_xlsx
from .templates import TEMPLATES, template_name, write_template
from .tools import TOOLS

app = FastAPI(title="Erecruit Hub", version="1.0.0")

# ------------------------------------------------------------------ request guard (security)
# The server has no login and listens on 127.0.0.1, but any web page open in the user's browser can still
# send requests to 127.0.0.1. Two browser attacks are blocked here:
#  * Cross-site requests: a page on evil.example POSTs a file + {"dry_run": false, "confirm_live": true} to
#    /api/tools/.../jobs. Multipart form posts need no CORS preflight, so the browser sends them. Browsers
#    always attach an Origin header to cross-site POSTs, so unsafe methods with a non-local Origin are refused.
#  * DNS rebinding: evil.example re-points its DNS to 127.0.0.1, making its pages "same-origin" with this
#    server so they could also *read* job results. The Host header then says evil.example, so any request
#    whose Host is not a local name is refused.
# Requests without an Origin header (CLI, curl, scripts on this PC) are allowed: they are not from a browser
# page. HUB_ALLOWED_HOSTS (comma list) adds names, e.g. a hostname behind a reverse proxy WITH auth.
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _hostname(value: str) -> str:
    """'http://localhost:5173' or 'localhost:8765' or '[::1]:8765' -> 'localhost' / '[::1]'."""
    v = value.split("://", 1)[-1].split("/", 1)[0].lower()
    if v.startswith("["):
        return v.split("]", 1)[0] + "]"
    return v.rsplit(":", 1)[0] if ":" in v else v


def _allowed_hosts() -> set[str]:
    extra = {h.strip().lower() for h in env("HUB_ALLOWED_HOSTS").split(",") if h.strip()}
    return LOCAL_HOSTS | extra


@app.middleware("http")
async def request_guard(request, call_next):
    allowed = _allowed_hosts()
    if _hostname(request.headers.get("host", "")) not in allowed:
        return JSONResponse({"detail": "Host not allowed"}, status_code=403)
    origin = request.headers.get("origin")
    if request.method not in SAFE_METHODS and origin and _hostname(origin) not in allowed:
        return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
    return await call_next(request)

# Upload whitelist; PDFs are only used by the duplicate check (it extracts tables from them).
ALLOWED_EXT = {".xlsx", ".xlsm", ".csv", ".pdf", ".txt"}


# ------------------------------------------------------------------ meta
@app.get("/api/health")
def health():
    """Liveness check used by the UI/launcher. ``active_jobs`` keeps the Cloudflare container awake."""
    return {"ok": True, "time": time.time(), "active_jobs": manager().active()}


@app.get("/api/meta")
def meta(request: Request):
    """Tool list and dropdown options for the frontend (owners, types, sources, industries, tags...).

    ``user`` is the signed-in person on the hosted app (the UI shows it with a Sign out button), or null
    when run locally, where there is no sign-in and so nothing to sign out of.
    """
    owners = lookups.owners()
    user = None
    if env("HUB_TRUST_USER_HEADER") == "1":
        name, email = _who(request)
        user = {"name": name, "email": email}
    return {
        "user": user,
        "tools": [{"name": t.name, "title": t.title, "description": t.description, "writes": t.writes,
                   "replaces": t.replaces} for t in TOOLS.values()],
        "environments": ENVIRONMENTS,
        "entities": ENTITIES,
        "lookups": {
            # Former owners are marked "(old)" in the table; keep them resolvable but don't offer them.
            "owners": sorted({n for n in owners.by_id.values() if "(old)" not in n.lower()}),
            # Short aliases ("hr", "av", ...) share an ID with a full name; show only the full names.
            "contact_types": _pairs({k.title(): v for k, v in reference.CONTACT_TYPES.items()
                                     if k not in ("hr", "ap")}),
            "sources": _pairs({k.title(): v for k, v in reference.COMPANY_SOURCES.items()}),
            "industries": _pairs({k.title(): v for k, v in reference.INDUSTRIES.items()
                                  if k not in ("av", "hvac", "gc", "it", "comm")}),
            "tags": _pairs({k.title(): v for k, v in reference.TAGS.items()}),
            "contact_statuses": _pairs({v: k for k, v in reference.CONTACT_STATUS.items()}),
        },
    }


def _pairs(d: dict) -> list[dict]:
    """{label: id} -> sorted [{"label": "Name (id)", "value": id}], one entry per id (first label wins)."""
    seen, out = set(), []
    for label, v in sorted(d.items(), key=lambda kv: kv[0]):
        if v not in seen:
            seen.add(v)
            out.append({"label": f"{label} ({v})", "value": v})
    return out


@app.get("/api/status")
def status():
    """What is configured and where each token comes from / when it expires.

    Booleans and expiry times only: credentials and tokens are never sent back to the browser.
    """
    creds = credential_status()
    tokens = {}
    for environment in ENVIRONMENTS:
        for entity in ENTITIES:
            try:
                t = target(environment, entity)
            except ValueError:
                continue          # pair with no host configured (e.g. test Crewforce)
            tokens[t.key] = TOKENS.describe(t)
    return {"credentials": creds, "tokens": tokens}


class TokenIn(BaseModel):
    """Body of POST /api/auth/token: a token pasted on the Settings page."""
    environment: str = "production"
    entity: str = "outsource"
    token: str


@app.post("/api/auth/token")
def set_token(body: TokenIn):
    """Keep a pasted token in memory for this environment/entity. Returns its status, not the token."""
    try:
        return TOKENS.set_manual(target(body.environment, body.entity), body.token)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/auth/token")
def clear_token(environment: str = "production", entity: str = "outsource"):
    """Forget the pasted/cached token for this environment/entity."""
    TOKENS.clear(target(environment, entity))
    return {"ok": True}


# ------------------------------------------------------------------ quick search
@app.get("/api/search")
def search(q: str = Query(..., min_length=2), entities: str = "outsource,crewforce,skyhawk",
           environment: str = "production", types: str = ""):
    """Live QuickSearch across entities, de-duplicated. ``types`` filters by record type (e.g. "Company")."""
    ents = [e for e in entities.split(",") if e in reference.ENTITY_GUIDS]
    qs = quicksearch(environment)
    # Something that looks like a phone number is searched as digits only (QuickSearch requires that),
    # and a 10-digit number is also tried with a leading 1, since Erecruit stores both forms.
    term = re.sub(r"\D", "", q) if re.fullmatch(r"[\d\s().+-]{7,}", q.strip()) else q
    try:
        hits = qs.search(term, ents)
        if term.isdigit() and len(term) == 10:
            hits += qs.search("1" + term, ents)
    except QuickSearchError as e:
        # 502: the upstream Erecruit service failed, not this request.
        raise HTTPException(502, str(e)) from e
    wanted = {t.strip().lower() for t in types.split(",") if t.strip()}
    rows = [h.as_dict() for h in hits if not wanted or h.about.lower() in wanted]
    uniq = {(r["entity"], r["type"], r["id"]): r for r in rows}
    return {"term": term, "count": len(uniq), "results": list(uniq.values())}


# ------------------------------------------------------------------ files
@app.post("/api/files/inspect")
async def inspect(file: UploadFile = File(...), sheet: str = Form("")):
    """Preview an uploaded file (sheets, headers, first 25 rows) and guess which tool fits it.

    The upload is only read for the preview and deleted afterwards; starting a job uploads it again.
    """
    path = await _save_upload(file)
    try:
        if path.suffix.lower() == ".pdf":
            return {"name": file.filename, "sheets": [], "headers": [], "rows": [], "row_count": None,
                    "note": "PDF: tables are extracted when the duplicate check runs."}
        t = read_table(path, sheet or None)
        return {"name": file.filename, "sheets": list_sheets(path), "sheet": t.sheet, "headers": t.headers,
                "rows": [{k: _jsonable(v) for k, v in r.items()} for r in t.rows[:25]],
                "row_count": len(t.rows), "suggested_tool": suggest_tool(t.headers)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        path.unlink(missing_ok=True)


def suggest_tool(headers: list[str]) -> str | None:
    """Guess the tool from the column names (most specific first); falls back to the duplicate check."""
    keys = {re.sub(r"[^a-z0-9]", "", h.lower()) for h in headers}
    if {"jobtitle", "positiontype"} & keys and "companyid" in keys:
        return "load-positions"
    if "contact1firstname" in keys and "companyid" in keys:
        return "load-contacts"
    if "companyname" in keys and {"addressline1", "postalcode"} <= keys:
        return "load-companies"
    if {"addressline1", "zipcode"} <= keys and "recordid" in keys:
        return "validate-addresses"
    if "contactid" in keys:
        # An Entity column (and no owner columns) is the contact-fields layout; otherwise owners.
        if "entity" in keys and not {"newowner", "currentowner"} & keys:
            return "update-contact-fields"
        return "update-owners"
    return "dupe-check"


def _jsonable(v):
    """Cell value -> JSON-safe value (dates and other objects become strings)."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)


async def _save_upload(file: UploadFile) -> Path:
    """Stream an upload to its own temp folder under the work dir and return the path."""
    # .name drops any folder part of the client-supplied filename, so it can't escape the temp folder.
    name = Path(file.filename or "upload").name
    if Path(name).suffix.lower() not in ALLOWED_EXT:
        raise HTTPException(400, f"Unsupported file type: {name}")
    tmpdir = Path(tempfile.mkdtemp(prefix="hub_", dir=settings().work_dir))
    dest = tmpdir / name
    # Copy in 1 MB chunks so a large spreadsheet is never held in memory at once.
    with open(dest, "wb") as f:
        while chunk := await file.read(1 << 20):
            f.write(chunk)
    return dest


@app.get("/api/tools/{tool}/template")
def tool_template(tool: str):
    """Blank xlsx input template for a tool: header row + an Instructions sheet (see templates.py)."""
    if tool not in TEMPLATES:
        raise HTTPException(404, f"No template for {tool}")
    # Built in memory on every request (it is tiny), so it always matches the current column list.
    buf = io.BytesIO()
    write_template(tool, buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{template_name(tool)}"'})


# ------------------------------------------------------------------ jobs
# Who is using the app, recorded on every job as "Run by". On Cloudflare the Worker puts the verified
# sign-in email in X-Hub-User and the person's name (URI-encoded) in X-Hub-User-Name, after deleting any
# copies the browser sent; HUB_TRUST_USER_HEADER=1 (set in the Dockerfile) says to believe them. Run
# locally there is no sign-in, so the headers are ignored and the Windows user is recorded instead.
USER_HEADER, NAME_HEADER = "x-hub-user", "x-hub-user-name"


def _who(request: Request) -> tuple[str, str]:
    """(name to show, email) of the person making the request."""
    if env("HUB_TRUST_USER_HEADER") == "1":
        email = request.headers.get(USER_HEADER, "").strip().lower()
        name = unquote(request.headers.get(NAME_HEADER, "")).strip()
        return name or email or "unknown", email
    try:
        return getpass.getuser(), ""
    except Exception:  # noqa: BLE001 - no user name available (e.g. some containers)
        return "local", ""


# ------------------------------------------------------------------ sanitize
# The Sanitize page (services/sanitize.py). Each call re-sends the file, like /api/files/inspect: the
# upload is read and deleted, so nothing is kept between steps. None of these write to Erecruit.
def _json_form(value: str, what: str):
    try:
        return json.loads(value or "{}")
    except json.JSONDecodeError as e:
        raise HTTPException(400, f"{what} is not valid JSON: {e}") from e


async def _with_upload(file: UploadFile, fn):
    """Save the upload, run fn(path) in a worker thread, and always delete the upload."""
    path = await _save_upload(file)
    try:
        return await asyncio.to_thread(fn, path)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    finally:
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass


def _sanitized(path: Path, sheet: str, mapping: str, default_owner: str, branches: str, decisions: str):
    from .services import sanitize
    recs = sanitize.clean_rows(path, sheet or None, _json_form(mapping, "mapping"), default_owner.strip())
    return recs, *sanitize.build(recs, _json_form(branches, "branches"), _json_form(decisions, "decisions"))


@app.post("/api/sanitize/analyze")
async def sanitize_analyze(file: UploadFile = File(...), sheet: str = Form("")):
    """Headers, sample values and the suggested column mapping for the Sanitize page."""
    from .services import sanitize

    def run(path: Path):
        if path.suffix.lower() == ".pdf":
            raise ValueError("Sanitize works on xlsx and csv files. Run PDFs through the Duplicate check.")
        out = sanitize.analyze(path, sheet or None)
        return {**out, "name": file.filename, "sheets": list_sheets(path), "suggested_tool": suggest_tool(out["headers"]),
                "supported_tools": sanitize.SUPPORTED_TOOLS}
    return await _with_upload(file, run)


@app.post("/api/sanitize/branches")
async def sanitize_branches(file: UploadFile = File(...), sheet: str = Form(""), mapping: str = Form("{}"),
                            environment: str = Form("production"), entity: str = Form("outsource"),
                            search_names: str = Form("{}")):
    """Every Erecruit company record matching each company on the sheet (QuickSearch, read-only)."""
    from .services import sanitize
    if environment not in ENVIRONMENTS or entity not in ENTITIES:
        raise HTTPException(400, "Unknown environment or entity")

    def run(path: Path):
        recs = sanitize.clean_rows(path, sheet or None, _json_form(mapping, "mapping"))
        try:
            return {"companies": sanitize.branches(recs, environment, entity, _json_form(search_names, "search_names"))}
        except QuickSearchError as e:
            raise HTTPException(502, str(e)) from e
    return await _with_upload(file, run)


@app.post("/api/sanitize/preview")
async def sanitize_preview(file: UploadFile = File(...), sheet: str = Form(""), mapping: str = Form("{}"),
                           default_owner: str = Form(""), branches: str = Form("{}"), decisions: str = Form("{}")):
    """The cleaned outputs (template columns and rows, with per-cell problems), the notes, and each office's
    branch match and decision."""
    def run(path: Path):
        recs, outputs, notes, offices = _sanitized(path, sheet, mapping, default_owner, branches, decisions)
        return {"records": len(recs), "notes": notes, "offices": offices, "outputs": [
            {"tool": o.tool, "title": TOOLS[o.tool].title, "columns": o.columns, "rows": o.rows,
             "sources": o.sources, "issues": o.cell_issues,
             "problem_count": sum(len(i) for i in o.cell_issues)} for o in outputs.values()]}
    return await _with_upload(file, run)


@app.post("/api/sanitize/build")
async def sanitize_build(file: UploadFile = File(...), tool: str = Form(...), sheet: str = Form(""),
                         mapping: str = Form("{}"), default_owner: str = Form(""), branches: str = Form("{}"),
                         decisions: str = Form("{}")):
    """One cleaned output as an xlsx: the "Template" sheet for the tool, then a "Problems" sheet."""
    from .services import sanitize
    stem = Path(file.filename or "sheet").stem

    def run(path: Path):
        _, outputs, notes, _ = _sanitized(path, sheet, mapping, default_owner, branches, decisions)
        if tool not in outputs:
            raise ValueError(f"Nothing in this sheet goes to {tool}.")
        buf = path.with_name("out.xlsx")
        try:
            sanitize.write_output(outputs[tool], notes, buf)
            return buf.read_bytes()
        finally:
            buf.unlink(missing_ok=True)
    data = await _with_upload(file, run)
    name = re.sub(r"[^\w.-]+", "_", f"{stem}_{tool}_clean.xlsx")
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/tools/{tool}/jobs")
async def create_job(request: Request, tool: str, params: str = Form("{}"),
                     file: UploadFile | None = File(None)):
    """Start a tool run on an uploaded file. Returns the new job immediately; progress comes via /events.

    ``params`` is a JSON string of tool options (multipart forms can't carry nested JSON directly).
    """
    spec = TOOLS.get(tool)
    if not spec:
        raise HTTPException(404, f"Unknown tool {tool}")
    try:
        p = json.loads(params or "{}")
    except json.JSONDecodeError as e:
        raise HTTPException(400, f"params is not valid JSON: {e}") from e
    if not file:
        raise HTTPException(400, "Upload an input file.")
    # Server-side safety net: a live run must be explicitly confirmed (the UI asks the user to type LIVE),
    # so a buggy or hand-made request can't write to Erecruit by just leaving out dry_run.
    if spec.writes and not p.get("dry_run", True) and not p.get("confirm_live"):
        raise HTTPException(400, "Live runs change Erecruit records: confirm_live must be true.")
    # Read-only tools never write, whatever the request says.
    if not spec.writes:
        p["dry_run"] = True
    input_file = await _save_upload(file)
    job = manager().submit(tool, _title(spec, p, file.filename), p, spec.run, input_file, *_who(request))
    return job.to_dict()


@app.post("/api/jobs/{job_id}/rerun")
def rerun(request: Request, job_id: str, body: dict):
    """Run the same file and settings again - typically 'preview looked right, now run it live'."""
    old = _job(job_id)
    spec = TOOLS[old.tool]
    # Same options as before; only the run mode and row limit (e.g. "LIVE 1" = first record) may change.
    # _input is dropped because submit() sets it again for the fresh copy of the file.
    p = {k: v for k, v in old.params.items() if k != "_input"}
    p.update({k: body[k] for k in ("dry_run", "confirm_live", "limit") if k in body})
    if spec.writes and not p.get("dry_run", True) and not p.get("confirm_live"):
        raise HTTPException(400, "Live runs change Erecruit records: confirm_live must be true.")
    # Copy the job's saved input to a new temp folder; submit() then moves it into the new job's folder.
    src = next(old.dir.glob("input_*"), None)
    if not src:
        raise HTTPException(410, "The original input file is no longer available.")
    tmp = Path(tempfile.mkdtemp(prefix="hub_", dir=settings().work_dir)) / old.input_name
    tmp.write_bytes(src.read_bytes())
    job = manager().submit(old.tool, _title(spec, p, old.input_name), p, spec.run, tmp, *_who(request))
    return job.to_dict()


def _title(spec, p: dict, filename: str | None) -> str:
    """Job title for the history list; writing tools are tagged [dry run] or [LIVE]."""
    mode = "" if not spec.writes else (" [dry run]" if p.get("dry_run", True) else " [LIVE]")
    return f"{spec.title}: {filename or ''}{mode}"


@app.get("/api/jobs")
def list_jobs(limit: int = 100, tool: str = "", run_by: str = ""):
    """Job history, newest first, without rows or logs (they are fetched per job)."""
    jobs = [j for j in manager().list() if (not tool or j.tool == tool) and (not run_by or j.run_by == run_by)]
    return [j.to_dict() for j in jobs[:limit]]


LOG_COLUMNS = ["Created", "Run by", "Email", "Tool", "Environment", "Entity", "Mode", "Input file", "Status",
               "Results", "Error", "Cancelled by", "Started", "Finished", "Job ID"]


def _when(ts) -> str:
    """Timestamp -> '2026-12-11 14:03:05 EST' in the server's time zone (UTC on Cloudflare)."""
    return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(ts)) if ts else ""


def _log_row(j) -> dict:
    spec = TOOLS.get(j.tool)
    p = j.params or {}
    mode = "Read only" if spec and not spec.writes else ("Dry run" if p.get("dry_run", True) else "LIVE")
    results = (j.summary or {}).get("results")
    return {"Created": _when(j.created), "Run by": j.run_by or "unknown", "Email": j.run_by_email, "Tool": spec.title if spec else j.tool,
            "Environment": p.get("environment", ""), "Entity": p.get("entity", ""), "Mode": mode,
            "Input file": j.input_name, "Status": j.status, "Error": j.error, "Cancelled by": j.cancelled_by,
            "Results": ", ".join(f"{k} {v}" for k, v in results.items()) if isinstance(results, dict) else "",
            "Started": _when(j.started), "Finished": _when(j.finished), "Job ID": j.id}


# Registered before /api/jobs/{job_id} so "log.xlsx" is not taken for a job id.
@app.get("/api/jobs/log.xlsx")
def job_log():
    """Every job ever run, one row each (who, what, when, how it ended), as a spreadsheet."""
    rows = [_log_row(j) for j in manager().list()]
    out = Path(tempfile.mkdtemp(prefix="hub_", dir=settings().work_dir)) / "job_log.xlsx"
    write_xlsx(out, [("Job log", LOG_COLUMNS, rows)])
    stamp = time.strftime("%Y%m%d")
    return FileResponse(out, filename=f"erecruit_hub_job_log_{stamp}.xlsx")


def _job(job_id: str):
    """Look up a job or answer 404."""
    try:
        return manager().get(job_id)
    except KeyError as e:
        raise HTTPException(404, "Job not found") from e


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str, rows: bool = True, log_after: int = 0):
    """One job with its result rows and log lines after ``log_after``."""
    return _job(job_id).to_dict(include_rows=rows, log_after=log_after)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    """Request cancellation; the job stops at its next check and keeps the rows already done."""
    _job(job_id)
    return manager().cancel(job_id, by=_who(request)[0]).to_dict()


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str, after: int = 0):
    """Server-sent events: log lines and progress until the job ends.

    SSE is a one-way HTTP stream the browser's EventSource reads; it reconnects by itself and can pass
    ``after`` = last seq it saw, so no log line is sent twice.
    """
    job = _job(job_id)

    async def stream():
        seq = after
        # Poll the in-memory job twice a second and push only what is new. Each message is
        # "event: <type>\ndata: <json>\n\n" as the SSE format requires.
        while True:
            d = job.to_dict(log_after=seq)
            for line in d.pop("logs"):
                seq = line["seq"]
                yield f"event: log\ndata: {json.dumps(line)}\n\n"
            yield f"event: status\ndata: {json.dumps(d, default=str)}\n\n"
            if d["status"] in ("succeeded", "failed", "cancelled"):
                return            # final status already sent; ending the stream closes the connection
            await asyncio.sleep(0.5)

    # no-cache / X-Accel-Buffering: stop caches and proxies from buffering, so lines arrive immediately.
    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs/{job_id}/files/{name}")
def job_file(job_id: str, name: str):
    """Download a result file. Only names the job registered as artifacts are served (no path tricks)."""
    job = _job(job_id)
    if name not in job.artifacts:
        raise HTTPException(404, "File not found")
    return FileResponse(job.dir / name, filename=name)


# ------------------------------------------------------------------ frontend
# Only when the frontend has been built (npm run build). In development Vite serves the UI on :5173.
if FRONTEND_DIST.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        """Serve built files, and index.html for every other path so client-side routes work on reload."""
        # A mistyped /api/ URL must get a real 404, not index.html with status 200 (which the frontend
        # would try to parse as JSON). This catch-all is registered last, so real API routes win.
        if full_path.startswith("api/"):
            raise HTTPException(404, "Not found")
        # resolve() + parents check: "../" in the path can't reach files outside frontend/dist.
        f = (FRONTEND_DIST / full_path).resolve()
        if full_path and f.is_file() and FRONTEND_DIST.resolve() in f.parents:
            return FileResponse(f)
        return FileResponse(FRONTEND_DIST / "index.html")
