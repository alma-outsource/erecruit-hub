"""Helpers shared by the tool services.

Not a tool itself. Holds the pieces every loader/updater needs: picking the right WebAPI client for the
chosen environment/entity (and refusing a live run without a token), finding the uploaded input file,
running rows in parallel without losing cancel support, cleaning spreadsheet cell values, formatting
phones the way Erecruit stores them, and the server-side "live run must be confirmed" check.
"""
from __future__ import annotations

import re
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Callable, Iterable, TypeVar

from ..clients.webapi import WebApiClient
from ..jobs import Cancelled, JobContext
from ..settings import settings, target

T = TypeVar("T")
R = TypeVar("R")


def client_for(params: dict, ctx: JobContext | None = None, entity: str | None = None) -> WebApiClient:
    """Build the WebAPI client for the job's environment + entity (Outsource / Crewforce / Skyhawk).

    dry_run defaults to True: a missing or garbled flag must never turn into a live run. In dry run the
    client still performs real GETs but only records POST/PUT/PATCH/DELETE and hands back fake IDs
    (900001, 900002, ...) so later steps that need a new record's ID can still be previewed.
    """
    t = target(params.get("environment", "production"), entity or params.get("entity", "outsource"))
    c = WebApiClient(t, dry_run=bool(params.get("dry_run", True)))
    if not c.dry_run and not c.can_read:
        # fail before the first write instead of failing every row
        raise ValueError(f"No WebAPI token for {t.entity} ({t.environment}). Paste one on the Settings page "
                         f"or set {t.client_id_var}/{t.client_secret_var} in .env.")
    if ctx:
        mode = "DRY RUN - writes are previewed, nothing is changed" if c.dry_run else "LIVE - records will be changed"
        ctx.log(f"Target: {t.entity.title()} {t.environment} ({t.host})  |  {mode}")
    return c


def input_path(params: dict) -> Path:
    """Path of the spreadsheet the user uploaded for this job (the job runner stores it under `_input`)."""
    p = params.get("_input")
    if not p:
        raise ValueError("No input file was uploaded.")
    return Path(p)


def run_parallel(ctx: JobContext, items: Iterable[T], fn: Callable[[T], R],
                 on_result: Callable[[T, R], None], workers: int | None = None) -> None:
    """Run fn over items on a bounded pool; results are handed back in completion order.

    Stops submitting new work as soon as the job is cancelled; work already in flight finishes.

    Each item must be an independent unit of work (e.g. one company *with* its contacts), because
    items finish in any order. on_result and ctx.advance() run on the calling thread, so callers can
    update shared result lists there without locks. An exception raised by fn propagates and fails
    the job, so fn should catch per-row errors itself and return them as data.
    """
    workers = max(1, workers or settings().row_workers)
    items = list(items)
    it = iter(items)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="row") as pool:
        # Only keep ~2x workers queued at a time (instead of submitting everything up front) so that a
        # cancel takes effect quickly and the not-yet-submitted rows are simply never started.
        pending = {}
        for item in it:
            pending[pool.submit(fn, item)] = item
            if len(pending) >= workers * 2:
                break
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                item = pending.pop(fut)
                on_result(item, fut.result())
                ctx.advance()
            if ctx.cancelled:
                for f in pending:
                    f.cancel()
                raise Cancelled()
            for item in it:
                pending[pool.submit(fn, item)] = item
                if len(pending) >= workers * 2:
                    break


def text(v: Any) -> str:
    """Cell value as a trimmed string. Excel hands back numbers like IDs and zips as floats (12345.0);
    whole floats are turned back into ints first so they don't come out as '12345.0'."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def as_int(v: Any, default: int | None = None) -> int | None:
    """Cell/param value as an int, or `default` when blank or not a number (never raises)."""
    s = text(v).removesuffix(".0")
    try:
        return int(s) if s else default
    except ValueError:
        return default


def digits_only(v: Any) -> str:
    return re.sub(r"\D", "", text(v))


def phone_value(v: Any) -> str:
    """Phones are stored as digits; numbers with an extension keep their text so 'x102' is not merged in.

    '(503) 555-0100' -> '5035550100'. '503-555-0100 x102' is kept as typed, because stripping it to digits
    would give '5035550100102', a wrong 13-digit number. Note the check is a plain substring match, so any
    value containing an 'x' or 'ext' anywhere is left untouched.
    """
    s = text(v)
    if re.search(r"(x|ext)", s, re.I):
        return s
    return digits_only(s)


def split_list(v: Any) -> list[str]:
    """Split a cell holding several values ('a@x.com; b@x.com' or 'a, b') into a clean list."""
    s = text(v).replace(";", ",")
    return [p.strip() for p in s.split(",") if p.strip()]


# An ignored column whose header matches this almost certainly holds data the user expected to load
# (a contact's email, a phone, an address...). Headers are compared after tables.header_key().
LOADABLE_LOOKING = re.compile(r"email|mobile|cellphone|phone|direct|role|title|firstname|lastname|contactname|"
                              r"fullname|person|address|street|city|location|zip|postal|website|mainline")


def check_columns(ctx: JobContext, params: dict, used: dict[str, str], ignored: list[str],
                  problems: list[str], notes: list[str] = ()) -> None:
    """Show which columns a loader will use, and refuse a live run when the sheet looks wrong.

    used: sheet header -> what the tool loads it as. ignored: headers it does not read. problems: reasons
    the sheet looks mis-shaped (wrong template, columns it will silently drop...). Ignored columns that
    look like contact/phone/address data are added to problems here. notes are warnings that never block.

    A dry run logs the problems as warnings and carries on so the user can see the preview. A live run
    raises before anything is written: a wrong sheet must be fixed, not loaded.
    """
    from ..tables import header_key
    ctx.log("Columns used: " + (", ".join(f"{h} -> {f}" for h, f in used.items()) or "none"))
    if ignored:
        ctx.log("Columns ignored: " + ", ".join(ignored))
    problems = list(problems)
    dropped = [h for h in ignored if LOADABLE_LOOKING.search(header_key(h))]
    if dropped:
        problems.append(f"These columns look like data to load, but this tool doesn't read them and "
                        f"would drop them: {', '.join(dropped)}. Rename them to the template's headers.")
    for n in notes:
        ctx.warn(n)
    if not problems:
        return
    if params.get("dry_run", True):
        for p in problems:
            ctx.warn(p)
        ctx.warn("A live run of this sheet will be refused until the problems above are fixed.")
        return
    raise ValueError("The sheet doesn't match this tool's template; nothing was changed. "
                     + " ".join(problems))


def require_live_confirmation(params: dict) -> None:
    """Server-side half of the safety model: a live run must also carry confirm_live=true.

    The UI sends it only after the user types LIVE (CLI: --live plus a typed confirmation), so a stray
    dry_run=false alone can't change records. Write tools call this first, before reading the input.
    """
    if not params.get("dry_run", True) and not params.get("confirm_live"):
        raise ValueError("Live run not confirmed. Re-submit with confirm_live=true.")
