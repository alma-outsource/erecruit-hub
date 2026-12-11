"""Background jobs: every tool run is a Job with live log, progress, result table and files.

Replaces "run the script in PowerShell and read the output .txt back". The web UI
starts a job, streams its log, and downloads the artifacts; the CLI uses the same
runner synchronously.

Layer: between tools and the services. main.py/CLI submit a tool's ``run`` function here; the service
only sees a :class:`JobContext`, so it never knows whether it was started from the web or the CLI.
Each job writes to ``var/jobs/<id>/`` (input copy, job.log, result files, job.json for history).
"""
from __future__ import annotations

import json
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
import copy
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

from .settings import settings
from .storage import job_store

# Caps that keep memory and API responses bounded. The full log is still on disk in job.log.
MAX_LOG_LINES = 5000
MAX_TABLE_ROWS_IN_API = 5000


class Cancelled(Exception):
    """Raised inside a running tool (by JobContext.check_cancelled) to stop it cleanly."""
    pass


@dataclass
class LogLine:
    """One log entry. ``seq`` increases per job so clients can ask for "lines after N"."""
    seq: int
    ts: float
    level: str
    msg: str


@dataclass
class Job:
    """State of one tool run, read by the API while a worker thread updates it.

    Fields starting with "_" are internal and never serialized. ``_lock`` guards logs/rows/progress
    because the job's own threads write while API requests read.
    """
    id: str
    tool: str
    title: str
    params: dict
    status: str = "queued"          # queued | running | succeeded | failed | cancelled
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    done: int = 0
    total: int = 0
    stage: str = ""
    summary: dict = field(default_factory=dict)
    error: str = ""
    columns: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    artifacts: list[str] = field(default_factory=list)
    input_name: str = ""
    run_by: str = ""                # who started it: signed-in name on Cloudflare, Windows user locally
    run_by_email: str = ""          # their sign-in email (Cloudflare only)
    cancelled_by: str = ""
    logs: list[LogLine] = field(default_factory=list)
    _seq: int = 0
    # Cancellation is cooperative: the API sets this event and the tool checks it between rows.
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def dir(self) -> Path:
        return settings().jobs_dir / self.id

    def to_dict(self, include_rows: bool = False, log_after: int | None = None,
                row_limit: int | None = MAX_TABLE_ROWS_IN_API) -> dict:
        """JSON-ready snapshot. Rows and logs are optional because they can be large.

        ``log_after=N`` includes only log lines with seq > N (polling/SSE send just the new lines).
        ``row_limit`` caps the rows sent to the browser; saving to disk passes None to keep every row.
        Values are deep-copied under the lock so the caller gets a consistent copy, not live lists.
        """
        with self._lock:
            d = {f.name: copy.deepcopy(getattr(self, f.name)) for f in fields(self)
                 if not f.name.startswith("_") and f.name not in ("logs", "rows")}
            d["row_count"] = len(self.rows)
            d["elapsed"] = ((self.finished or time.time()) - self.started) if self.started else 0
            if include_rows:
                d["rows"] = self.rows if row_limit is None else self.rows[:row_limit]
            if log_after is not None:
                d["logs"] = [asdict(line) for line in self.logs if line.seq > log_after]
        return d


class JobContext:
    """Handed to a tool's run() function. Everything a tool needs to report back."""

    def __init__(self, job: Job):
        self.job = job
        self.dir = job.dir
        self.dir.mkdir(parents=True, exist_ok=True)

    # logging / progress -------------------------------------------------------
    def log(self, msg: str, level: str = "info") -> None:
        """Add a line to the in-memory log (seen live in the UI) and append it to job.log on disk."""
        j = self.job
        with j._lock:
            j._seq += 1
            j.logs.append(LogLine(j._seq, time.time(), level, str(msg)))
            # Keep only the newest lines in memory; job.log on disk keeps everything.
            if len(j.logs) > MAX_LOG_LINES:
                del j.logs[: len(j.logs) - MAX_LOG_LINES]
        with open(self.dir / "job.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')}  {level.upper():<5}  {msg}\n")

    def warn(self, msg: str) -> None:
        self.log(msg, "warn")

    def error(self, msg: str) -> None:
        self.log(msg, "error")

    def stage(self, name: str, total: int = 0) -> None:
        """Start a new phase (e.g. "Precheck", "Load"): resets the progress bar to 0 of ``total``."""
        with self.job._lock:
            self.job.stage, self.job.done, self.job.total = name, 0, total
        self.log(f"== {name}")

    def advance(self, n: int = 1) -> None:
        with self.job._lock:
            self.job.done += n

    def check_cancelled(self) -> None:
        """Call between units of work; raises Cancelled if the user pressed Cancel."""
        if self.job._cancel.is_set():
            raise Cancelled()

    @property
    def cancelled(self) -> bool:
        return self.job._cancel.is_set()

    # results ------------------------------------------------------------------
    def set_table(self, columns: list[str], rows: list[dict]) -> None:
        """Replace the whole result table shown in the UI."""
        with self.job._lock:
            self.job.columns, self.job.rows = list(columns), list(rows)

    def add_row(self, row: dict) -> None:
        """Append one result row as soon as it is done, so the UI shows results while the job runs."""
        with self.job._lock:
            self.job.rows.append(row)

    def set_columns(self, columns: list[str]) -> None:
        with self.job._lock:
            self.job.columns = list(columns)

    def summary(self, **values: Any) -> None:
        """Merge headline numbers (created, failed, ...) into the job summary."""
        with self.job._lock:
            self.job.summary.update(values)

    def artifact(self, path: Path) -> Path:
        """Publish a file for download. Files outside the job folder are copied in first.

        Only names listed in ``job.artifacts`` can be downloaded through the API.
        """
        path = Path(path)
        if path.parent.resolve() != self.dir.resolve():
            dest = self.dir / path.name
            shutil.copy2(path, dest)
            path = dest
        with self.job._lock:
            if path.name not in self.job.artifacts:
                self.job.artifacts.append(path.name)
        return path

    def path(self, name: str) -> Path:
        """Where to write an output file inside this job's folder."""
        return self.dir / name


# A tool's entry point: run(ctx, params) -> summary dict (merged into job.summary) or None.
Runner = Callable[[JobContext, dict], dict | None]


class JobManager:
    """Runs jobs on a small thread pool and keeps every job (including past ones) in memory."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        # HUB_JOB_WORKERS jobs run at once (default 2); others wait as "queued". Rows inside a job have
        # their own parallelism, and all of them share the per-host rate limiter.
        self._pool = ThreadPoolExecutor(max_workers=settings().job_workers, thread_name_prefix="job")
        # R2 copy of the history (Cloudflare hosting); None when HUB_R2_* is not set.
        self._store = job_store()
        self._load_history()

    def submit(self, tool: str, title: str, params: dict, runner: Runner,
               input_file: Path | None = None, run_by: str = "", run_by_email: str = "") -> Job:
        """Queue a job and return it immediately (web path).

        ``input_file`` is moved into the job folder as ``input_<name>`` so the job keeps its own copy
        (this is what makes "rerun live" possible later); the tool finds it in ``params["_input"]``.
        """
        job = Job(id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6], tool=tool,
                  title=title, params=params, run_by=run_by,
                  run_by_email=run_by_email)
        job.dir.mkdir(parents=True, exist_ok=True)
        if input_file:
            dest = job.dir / ("input_" + input_file.name)
            shutil.move(str(input_file), dest)
            try:
                input_file.parent.rmdir()      # the upload's temp folder, if now empty
            except OSError:
                pass
            job.input_name = input_file.name
            params = {**params, "_input": str(dest)}
        with self._lock:
            self.jobs[job.id] = job
        self._persist(job)      # in history from the start, even if the server stops before it runs
        self._pool.submit(self._run, job, runner, params)
        return job

    def run_sync(self, tool: str, title: str, params: dict, runner: Runner,
                 echo: Callable[[str], None] = print) -> Job:
        """CLI path: same runner, same artifacts, printed log."""
        job = Job(id=time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6], tool=tool, title=title,
                  params=params)
        ctx = JobContext(job)
        # Wrap log() so the CLI also prints each line; the job log and history are still written.
        orig = ctx.log

        def log(msg, level="info"):
            orig(msg, level)
            echo(f"{level.upper():<5} {msg}" if level != "info" else str(msg))
        ctx.log = log  # type: ignore[method-assign]
        with self._lock:
            self.jobs[job.id] = job
        self._execute(job, ctx, runner, params)
        return job

    def _run(self, job: Job, runner: Runner, params: dict) -> None:
        self._execute(job, JobContext(job), runner, params)

    def _execute(self, job: Job, ctx: JobContext, runner: Runner, params: dict) -> None:
        """Run the tool and record the outcome. Never raises: failures become status "failed"."""
        job.status, job.started = "running", time.time()
        ctx.log(f"Started {job.title}" + (f" (run by {job.run_by})" if job.run_by else ""))
        # Saved now as "running": if the server stops mid-job, the restart finds it and marks it
        # "Interrupted" instead of the job silently vanishing from history.
        self._persist(job)
        try:
            result = runner(ctx, params) or {}
            ctx.summary(**result)
            job.status = "succeeded"
            ctx.log(f"Finished in {time.time() - job.started:.1f}s")
        except Cancelled:
            job.status = "cancelled"
            ctx.warn("Cancelled by user. Rows already processed are in the results.")
        except Exception as e:  # noqa: BLE001
            job.status, job.error = "failed", str(e)
            ctx.error(str(e))
            # The UI shows only the message; the full traceback is kept on disk for debugging.
            (ctx.dir / "traceback.txt").write_text(traceback.format_exc(), encoding="utf-8")
        finally:
            # Always save, even on failure/cancel, so the job appears in history after a restart.
            job.finished = time.time()
            self._persist(job)

    def cancel(self, job_id: str, by: str = "") -> Job:
        """Ask a job to stop. It ends at its next check_cancelled(); rows already done are kept."""
        job = self.get(job_id)
        if job.status in ("queued", "running") and not job._cancel.is_set():
            job.cancelled_by = by
            if by:
                JobContext(job).warn(f"Cancel requested by {by}")
        job._cancel.set()
        return job

    def get(self, job_id: str) -> Job:
        """The job with this id; raises KeyError if unknown."""
        job = self.jobs.get(job_id)
        if not job:
            raise KeyError(job_id)
        return job

    def active(self) -> int:
        """Jobs queued or running. The Cloudflare Worker reads this (via /api/health) to keep the
        container awake until they finish."""
        return sum(1 for j in self.jobs.values() if j.status in ("queued", "running"))

    def list(self) -> list[Job]:
        """All known jobs, newest first."""
        return sorted(self.jobs.values(), key=lambda j: j.created, reverse=True)

    # persistence: finished jobs survive a restart ----------------------------
    def _persist(self, job: Job) -> None:
        """Write job.json (status, summary, every row, logs) so the job survives a restart.

        Written to a temp file and renamed, so a crash mid-write can't leave a half-written job.json.
        """
        d = job.to_dict(include_rows=True, log_after=0, row_limit=None)
        job.dir.mkdir(parents=True, exist_ok=True)
        tmp = job.dir / "job.json.tmp"
        tmp.write_text(json.dumps(d, default=str), encoding="utf-8")
        tmp.replace(job.dir / "job.json")
        if self._store:
            self._store.sync_dir(job.dir)

    def _load_history(self) -> None:
        """Rebuild the job list from var/jobs/*/job.json at start-up (after pulling it from R2 if set)."""
        if self._store:
            try:
                self._store.restore(settings().jobs_dir)
            except Exception:  # noqa: BLE001 - start without old history rather than not start
                import logging
                logging.getLogger("erecruit_hub.storage").exception("R2 restore failed")
        for f in settings().jobs_dir.glob("*/job.json"):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                job = Job(id=d["id"], tool=d["tool"], title=d["title"], params=d.get("params", {}))
                for k in ("status", "created", "started", "finished", "done", "total", "stage", "summary",
                          "error", "columns", "rows", "artifacts", "input_name", "run_by", "run_by_email",
                          "cancelled_by"):
                    if k in d:
                        setattr(job, k, d[k])
                job.logs = [LogLine(**line) for line in d.get("logs", [])]
                job._seq = job.logs[-1].seq if job.logs else 0
                # Saved at start but never finished: the server stopped mid-job. It can't be resumed.
                if job.status in ("queued", "running"):
                    job.status, job.error = "failed", "Interrupted (server restarted)"
                    job.finished = job.finished or job.started or job.created   # stop the elapsed clock
                self.jobs[job.id] = job
            except Exception:  # noqa: BLE001 - a corrupt history file must not stop the app
                continue


_manager: JobManager | None = None


def manager() -> JobManager:
    """The process-wide JobManager, created (and history loaded) on first use."""
    global _manager
    if _manager is None:
        _manager = JobManager()
    return _manager
