"""Set Status, Type and/or Source on existing contacts.

Merges update_contact_status.py and update_contact_source_type.py. Per contact:
GET (before) -> PUT /Contact/{id} (full record, only the changed fields) and/or
PUT /AdSource/Contact/{id} -> GET (after). The run STOPS if any guarded field
(First, Last, Title, CompanyID) changed unexpectedly.

Known Erecruit bug: PUT /Contact ignores StatusID (returns 200, nothing saved). The
read-back reports that as FAILED instead of pretending it worked. New API contacts get
Active from Workflow 2.0 ("Outsource API creates Contact").

For the business user: upload a sheet with a Contact ID column (and optionally an Entity/Site column,
outsource or crewforce, for mixed lists) and pick the new Status, Type and/or Source to apply to all of
them. "Only if status is" restricts the change to contacts currently in that status (others: SKIPPED).

Result per contact: WOULD CHANGE (dry run), UPDATED, SKIPPED, FAILED (saved but the read-back shows a
field didn't take), ERROR (API error on this contact; the run continues), STOPPED (guard tripped; run ends),
NOT RUN (not reached because the run stopped).
Output: the result table and contact_fields_DRYRUN/LIVE.xlsx.
"""
from __future__ import annotations

from ..tables import read_table, write_xlsx
from .common import as_int, client_for, input_path, require_live_confirmation, text

# PUT /Contact replaces the record, so the body is the contact's current values for these fields with only
# StatusID/TypeID swapped in, so every other field is written back unchanged.
WRITABLE = ["ID", "First", "Last", "Middle", "StatusID", "CompanyID", "Title", "DefaultAddressID", "RoleID", "TypeID"]
# Fields this tool must never change. If any differs after the PUT, the full-record write is doing something
# we didn't intend, so the run stops rather than repeat the damage on every remaining contact.
GUARD = ["First", "Last", "Title", "CompanyID"]
COLUMNS = ["Row", "Contact ID", "Entity", "Name", "Company ID", "Status Before", "Status After", "Type Before",
           "Type After", "Source Before", "Source After", "Result", "Detail"]


class Stop(RuntimeError):
    """A guarded field changed: end the whole run (unlike other errors, which only fail one contact)."""
    pass


def run(ctx, params: dict) -> dict:
    """Job entry point. params: status_id / type_id / source_id (at least one), only_if_status, entity
    (used when a row has no valid Entity value), sheet, limit, dry_run/confirm_live, environment."""
    require_live_confirmation(params)
    status_id = as_int(params.get("status_id"))
    type_id = as_int(params.get("type_id"))
    source_id = as_int(params.get("source_id"))
    only_status = as_int(params.get("only_if_status"))
    if status_id is None and type_id is None and source_id is None:
        raise ValueError("Nothing to change: choose a Status, Type and/or Source.")

    table = read_table(input_path(params), params.get("sheet") or None)
    id_col = table.column("Contact ID", "ContactID", "contact_id", "CONTACT_ID")
    ent_col = table.column("Entity", "Site")
    if not id_col:
        raise ValueError(f"No Contact ID column. Headers: {table.headers}")
    items = []
    for n, r in zip(table.row_numbers, table.rows):
        cid = as_int(r.get(id_col))
        if cid and cid > 0:
            # Each entity is a separate Erecruit site with its own IDs, so each row goes to its entity's API.
            # Anything other than outsource/crewforce (blank, typo, skyhawk) falls back to the job's entity.
            ent = text(r.get(ent_col)).lower() if ent_col else ""
            items.append((n, cid, ent if ent in ("outsource", "crewforce") else params.get("entity", "outsource")))
    if as_int(params.get("limit")):     # "run only the first record": try one live, check it, then the rest
        items = items[: as_int(params["limit"])]
    # One client per entity in the file; every one needs a token, even for a dry run, because the preview
    # reads each contact's current values.
    clients = {e: client_for(params, None, e) for e in sorted({i[2] for i in items})}
    for c in clients.values():
        if not c.can_read:
            raise ValueError(f"A WebAPI token for {c.target.entity} is needed (records are read before changing).")
    dry = next(iter(clients.values())).dry_run if clients else True
    ctx.log(f"{len(items)} contact(s) | Status->{status_id} Type->{type_id} Source->{source_id} | "
            f"{'DRY RUN' if dry else 'LIVE'}")
    ctx.set_table(COLUMNS, [])
    ctx.stage("Updating contacts", len(items))

    # sequential on purpose: a guard failure must stop before the next record is touched.
    # (In parallel, other workers would already be mid-write on more contacts when the guard trips.)
    # The guard is checked after this contact's writes, so at most one contact is affected.
    stopped_at = None
    for i, (n, cid, ent) in enumerate(items):
        ctx.check_cancelled()
        api = clients[ent]
        rec = {"Row": n, "Contact ID": cid, "Entity": ent}
        try:
            before = api.get(f"/Contact/{cid}", allow_404=True)
            if before is None:
                raise RuntimeError("contact not found")
            src_before = api.get(f"/AdSource/Contact/{cid}", allow_404=True) or {} if source_id is not None else {}
            rec.update({"Name": f"{before.get('First', '')} {before.get('Last', '')}".strip(),
                        "Company ID": before.get("CompanyID"), "Status Before": before.get("StatusID"),
                        "Type Before": before.get("TypeID"), "Source Before": src_before.get("AdSourceID")})
            if only_status is not None and before.get("StatusID") != only_status:
                rec.update(Result="SKIPPED", Detail=f"status is {before.get('StatusID')}, not {only_status}")
                continue    # `finally` below still records the row
            # Full record from the current values (see WRITABLE), with only the requested fields changed.
            body = {k: before.get(k) for k in WRITABLE}
            if status_id is not None:
                body["StatusID"] = status_id
            if type_id is not None:
                body["TypeID"] = type_id
            if api.dry_run:     # real "before" values were read above; no writes, no read-back
                rec["Result"] = "WOULD CHANGE"
                continue
            # Source lives on a separate endpoint; keep its existing AdditionalInfo text.
            if status_id is not None or type_id is not None:
                api.put(f"/Contact/{cid}", body)
            if source_id is not None:
                api.put(f"/AdSource/Contact/{cid}", {"AdSourceID": source_id,
                                                      "AdditionalInfo": src_before.get("AdditionalInfo") or ""})
            # Read back: a 200 from PUT doesn't prove anything was saved (see the StatusID bug).
            after = api.get(f"/Contact/{cid}") or {}
            src_after = api.get(f"/AdSource/Contact/{cid}") or {} if source_id is not None else {}
            rec.update({"Status After": after.get("StatusID"), "Type After": after.get("TypeID"),
                        "Source After": src_after.get("AdSourceID")})
            changed = [k for k in GUARD if before.get(k) != after.get(k)]
            if changed:
                raise Stop(f"STOPPED - other fields changed: {changed}")
            # A requested field that didn't take is reported as FAILED for this contact, but doesn't stop
            # the run: with the StatusID bug that would be every contact.
            problems = []
            if status_id is not None and after.get("StatusID") != status_id:
                problems.append(f"StatusID is {after.get('StatusID')} after update (known API bug: PUT ignores StatusID)")
            if type_id is not None and after.get("TypeID") != type_id:
                problems.append(f"TypeID is {after.get('TypeID')} after update")
            if source_id is not None and src_after.get("AdSourceID") != source_id:
                problems.append(f"AdSourceID is {src_after.get('AdSourceID')} after update")
            rec.update(Result="FAILED" if problems else "UPDATED", Detail="; ".join(problems))
        except Stop as e:
            rec.update(Result="STOPPED", Detail=str(e))
            ctx.error(f"{cid}: {e}")
            stopped_at = i
            break           # remaining contacts are not touched (listed as NOT RUN below)
        except Exception as e:  # noqa: BLE001
            rec.update(Result="ERROR", Detail=str(e)[:300])
        finally:
            ctx.add_row(rec)
            ctx.advance()
            ctx.log(f"{cid} {rec.get('Name', '')[:30]}: {rec.get('Result')} {rec.get('Detail', '')}")

    # After a STOP, list the contacts that were never reached, so the results account for every row and
    # it is clear which contacts still need doing once the problem is understood.
    if stopped_at is not None:
        for n, cid, ent in items[stopped_at + 1:]:
            ctx.add_row({"Row": n, "Contact ID": cid, "Entity": ent, "Result": "NOT RUN",
                         "Detail": "run stopped before this contact"})
    final = list(ctx.job.rows)
    ctx.artifact(write_xlsx(ctx.path(f"contact_fields_{'DRYRUN' if dry else 'LIVE'}.xlsx"),
                            [("Contact updates", COLUMNS, final)], verdict_column="Result"))
    counts: dict[str, int] = {}
    for r in final:
        counts[r.get("Result", "?")] = counts.get(r.get("Result", "?"), 0) + 1
    return {"results": counts, "dry_run": dry}
