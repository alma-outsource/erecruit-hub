"""Change the primary owner on existing contacts or companies - replaces update_contact_owner.py.

Per record: GET current owners -> safety check (current owner must be the expected one unless
'any owner') -> PATCH -> GET again and verify. Dry run reads current owners only.

For the business user: typically "move these contacts from recruiter X (who left) to recruiter Y". Input
is a sheet with a Contact ID (or Company ID) column; optional name columns are echoed into the report. The
new owner is either one name for every row, or a column naming the new owner per row. Likewise the
expected current owner ("only change if currently owned by X") is one name, a column, or 'any owner'.

The safety check is why this tool is safe to run on a stale list: if someone already reassigned the
record to a third person since the list was pulled, it is SKIPPED instead of being taken from them.

Options: demote (new owner replaces the current primary), also_company (for contacts, also give the
contact's company to the new owner, once per company, only when the contact itself moved and the company
passes the same current-owner check; skip_companies lists company IDs on hold), only
(comma list of IDs), start (1-based position in the de-duplicated list), limit.

Result per record: ALREADY, SKIPPED, WOULD CHANGE (dry run), UPDATED, CHECK (PATCH OK but read-back
differs), NO OWNER, ERROR. Output: the result table and owner_update_DRYRUN/LIVE.xlsx.
"""
from __future__ import annotations

import threading

from .. import lookups
from ..reference import OWNER_ADDITIONAL_TYPE_ID
from ..tables import read_table, write_xlsx
from .common import as_int, client_for, input_path, require_live_confirmation, run_parallel, text

ID_ALIASES = {"Contact": ("Contact ID", "ContactID", "contact_id", "CONTACT_ID", "ID"),
              "Company": ("Company ID", "CompanyID", "company_id", "COMPANY_ID", "ID")}
COLUMNS = ["Row", "Record ID", "Name", "Company Name", "Owner Before", "Owner After", "Result", "Detail",
           "Company ID", "Company Owner Before", "Company Owner After", "Company Result"]
# Contact results after which the contact's company may follow it to the new owner.
COMPANY_FOLLOWS = {"UPDATED", "ALREADY", "WOULD CHANGE"}


def run(ctx, params: dict) -> dict:
    """Job entry point. All option and owner-name validation happens before any record is read."""
    require_live_confirmation(params)
    rtype = params.get("record_type", "Contact")
    if rtype not in ID_ALIASES:
        raise ValueError("record_type must be Contact or Company")
    owners = lookups.owners()
    to_id = owners.resolve(params.get("to_owner")) if params.get("to_owner") else None
    to_col = params.get("to_column") or None
    any_owner = bool(params.get("any_owner"))
    from_id = owners.resolve(params.get("from_owner")) if params.get("from_owner") and not any_owner else None
    from_col = None if any_owner else (params.get("from_column") or None)
    if params.get("to_owner") and to_id is None:
        raise ValueError(f"New owner {params['to_owner']!r} is not in the owner table.")
    if params.get("from_owner") and not any_owner and from_id is None:
        raise ValueError(f"Current owner {params['from_owner']!r} is not in the owner table.")
    if not (to_id or to_col):
        raise ValueError("Choose the new owner (or a column holding the new owner per row).")
    # The user must state who is expected to own the records today; 'any owner' is an explicit opt-out,
    # never the default.
    if not (from_id or from_col or any_owner):
        raise ValueError("Safety check: choose the current owner, a current-owner column, or 'any owner'.")

    table = read_table(input_path(params), params.get("sheet") or None)
    id_col = table.column(*ID_ALIASES[rtype])
    if not id_col:
        raise ValueError(f"No '{rtype} ID' column. Headers: {table.headers}")
    for col in (to_col, from_col):
        if col and col not in table.headers:
            raise ValueError(f"Column {col!r} not found. Headers: {table.headers}")
        if col:     # one misspelt owner name stops the whole job, before any change
            bad = sorted({text(r.get(col)) for r in table.rows if text(r.get(col)) and owners.resolve(r.get(col)) is None})
            if bad:
                raise ValueError(f"Owner name(s) in {col!r} not in the owner table: {bad}")

    # Each record ID is handled once (first row wins). `only`, `start` and `limit` narrow the list, e.g. to
    # resume a run part-way or to try the first record live before doing the rest.
    items, seen = [], set()
    only = {as_int(x) for x in str(params.get("only") or "").replace(" ", "").split(",") if x}
    for n, r in zip(table.row_numbers, table.rows):
        rid = as_int(r.get(id_col))
        if rid is None or rid in seen or (only and rid not in only):
            continue
        seen.add(rid)
        items.append((n, rid, r))
    start = max(as_int(params.get("start"), 1), 1)
    items = items[start - 1:]
    if as_int(params.get("limit")):
        items = items[: as_int(params["limit"])]

    client = client_for(params, ctx)
    if not client.can_read:     # the dry run is a real preview: it reads every current owner
        raise ValueError("A WebAPI token is needed even for a dry run (current owners are read).")
    demote = bool(params.get("demote"))
    also_company = bool(params.get("also_company")) and rtype == "Contact"
    skip_cos = {as_int(x) for x in str(params.get("skip_companies") or "").split(",") if x.strip()}
    # Several contacts often share a company: the first worker to reach a company claims it (under the lock)
    # so it is changed once, not raced by parallel rows.
    done_cos: dict[int, str] = {}
    co_lock = threading.Lock()
    name = owners.name

    def change(rid: int, rt: str, check_from, new_id: int) -> tuple[str, str, str, str]:
        """Change one record's primary owner. Returns (owner before, owner after, result, detail).

        check_from is the "only change if currently owned by X" guard: if X is not among the current
        primary owners, nothing is written. None means no guard. Raises on API errors (caller reports ERROR).
        """
        before = client.primary_owners(rt, rid)
        before_s = ", ".join(name(x) for x in before) or "(none)"
        if before == [new_id]:
            return before_s, before_s, "ALREADY", ""
        if check_from is not None and check_from not in before:
            return before_s, "", "SKIPPED", f"owner is {before_s}, not {name(check_from)}"
        if client.dry_run:      # the guard above already ran on real data, so this is an accurate preview
            return before_s, "", "WOULD CHANGE", ""
        client.patch(f"/Owner/{rt}/{rid}", {"RecruiterID": new_id, "AdditionalOwnerTypeID": OWNER_ADDITIONAL_TYPE_ID,
                                            "DemoteCurrentPrimary": demote})
        # Read back: success means the new owner is now the *only* primary owner. Anything else (e.g. the
        # old owner still primary alongside, when demote is off) is flagged CHECK for a person to look at.
        after = client.primary_owners(rt, rid)
        after_s = ", ".join(name(x) for x in after) or "(none)"
        if after == [new_id]:
            return before_s, after_s, "UPDATED", ""
        return before_s, after_s, "CHECK", "PATCH returned OK but the read-back owner differs"

    def work(item) -> dict:
        """One sheet record: change its owner, then (if also_company) its company's. Never raises."""
        n, rid, r = item
        new_id = owners.resolve(r.get(to_col)) if to_col else to_id
        rec = {"Row": n, "Record ID": rid,
               "Name": text(r.get("Contact Name") or r.get("Name") or
                            f"{text(r.get('First Name'))} {text(r.get('Last Name'))}".strip() or r.get("Company Name")),
               "Company Name": text(r.get("Company Name") or r.get("Company"))}
        if not new_id:
            return rec | {"Result": "NO OWNER", "Detail": f"no owner in {to_col!r}"}
        # Per-row expected owner if that column has a value, else the job-wide one (None = 'any owner').
        check_from = owners.resolve(r.get(from_col)) if from_col and text(r.get(from_col)) else from_id
        try:
            b, a, s, d = change(rid, rtype, check_from, new_id)
        except Exception as e:  # noqa: BLE001
            return rec | {"Result": "ERROR", "Detail": str(e)[:300]}
        rec.update({"Owner Before": b, "Owner After": a, "Result": s, "Detail": d})
        if also_company:
            # The company follows its contact: it only moves if the contact moved (or already belonged to,
            # or in a dry run would move to, the new owner). A contact SKIPPED by the safety check, or one
            # that failed, leaves its company alone.
            if s not in COMPANY_FOLLOWS:
                rec["Company Result"] = f"NOT CHANGED (contact {s})"
                return rec
            # Company ID from the sheet, else from the contact record.
            co = as_int(r.get("Company ID"))
            if co is None:
                d = client.get(f"/Contact/{rid}", allow_404=True) or {}
                co = as_int(d.get("CompanyID") or d.get("CompanyId"))
            rec["Company ID"] = co
            with co_lock:
                first = co is not None and co not in done_cos
                if first:
                    done_cos[co] = "in progress"
            if co is None:
                rec["Company Result"] = "ERROR: company not found"
            elif co in skip_cos:
                rec["Company Result"] = "SKIPPED (on hold)"
            elif not first:
                rec["Company Result"] = "see earlier row"
            else:
                try:
                    # Same "only if currently owned by" guard as the contact: a company that someone else
                    # owns today is SKIPPED, not taken from them.
                    cb, ca, cs, cd = change(co, "Company", check_from, new_id)
                    rec.update({"Company Owner Before": cb, "Company Owner After": ca,
                                "Company Result": cs + (f" ({cd})" if cd else "")})
                except Exception as e:  # noqa: BLE001
                    rec["Company Result"] = f"ERROR: {str(e)[:200]}"
        return rec

    ctx.set_table(COLUMNS, [])
    ctx.stage(f"{'Checking' if client.dry_run else 'Updating'} {len(items)} {rtype.lower()} owner(s)", len(items))

    def done(_i, rec):
        ctx.add_row(rec)
        ctx.log(f"{rec['Record ID']} {rec['Name'][:30]:<30} {rec.get('Owner Before', '')} -> "
                f"{rec.get('Owner After') or '-'}  {rec['Result']}" + (f" ({rec['Detail']})" if rec.get("Detail") else ""))

    # Records are independent, so they run in parallel (the shared rate limiter keeps the API happy).
    run_parallel(ctx, items, work, done, workers=as_int(params.get("workers"), 4))
    final = sorted(ctx.job.rows, key=lambda r: r["Row"])
    ctx.set_table(COLUMNS, final)
    ctx.artifact(write_xlsx(ctx.path(f"owner_update_{'DRYRUN' if client.dry_run else 'LIVE'}.xlsx"),
                            [("Owner changes", COLUMNS, final)], verdict_column="Result"))
    counts: dict[str, int] = {}
    for r in final:
        counts[r["Result"]] = counts.get(r["Result"], 0) + 1
    return {"results": counts, "api_calls": client.calls, "dry_run": client.dry_run}
