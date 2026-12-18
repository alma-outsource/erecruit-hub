"""Add contacts to existing companies - replaces add_contacts_to_company.py.

Input (xlsx or csv), one row per company with up to 3 contacts:
    CompanyID, Contact N First Name / Last Name / Title / Phone / Email
    [/ Mobile Phone / Type], Company and Contact Owner, [Tags]

Tags may be names (looked up via GET /Tags/Contact) or numeric TagIds; an unknown tag
name stops the job before anything is created. Contacts are loaded in parallel.

For the business user: you already have the companies in Erecruit and want to add people to them. Each
non-empty "Contact N" slot on a row becomes one new contact under that row's CompanyID. Headers are matched
loosely ("Contact 1 First Name", "contact1_firstname" ...). Type may be a name ("Decision Maker") or an ID.

Per contact: POST /Contact, then mobile / phone / email communications, owner, tags, and a read-back GET.
Phones are sent as digits (extensions kept as typed) - a deliberate change from the old script, which
sent them raw. The "phone_type" option says whether the plain Phone column is a work or a mobile number.

Before loading, a QuickSearch precheck runs per contact (unless switched off): EXISTS is skipped, REVIEW is
held unless "Load REVIEW rows" is on.

Output: a result table with one row per contact (Row + Slot), precheck_report.xlsx, <file>_run_log.csv,
<file>_results.xlsx, and in a dry run dry_run_requests.txt with every write that would have been sent.
"""
from __future__ import annotations

import re

from .. import lookups
from ..reference import (CONTACT_AUDIT_NOTE, COMM_EMAIL, COMM_MOBILE, COMM_WORK, CONTACT_TYPES,
                         DEFAULT_CONTACT_STATUS_ID, DEFAULT_SOURCE_ID)
from ..tables import header_key, read_table, write_csv, write_xlsx
from . import precheck as pc
from .common import (as_int, check_columns, client_for, input_path, phone_value, require_live_confirmation,
                     run_parallel, split_list, text)
from .company_loader import _set_owner, _verify, _write_preview, contact_body

# Wide-format headers after header_key(): "contact2mobilephone" -> slot 2, field Mobile.
WIDE = re.compile(r"^contact(\d)(firstname|lastname|title|phone|email|mobilephone|mobile|type)$")
FIELD = {"firstname": "First", "lastname": "Last", "title": "Title", "phone": "Phone", "email": "Email",
         "mobilephone": "Mobile", "mobile": "Mobile", "type": "Type"}
RESULT_COLUMNS = ["Row", "Slot", "CompanyID", "CompanyName", "First", "Last", "Title", "Phone", "Mobile", "Email",
                  "OwnerName", "OwnerID", "ContactID", "Result", "Steps", "Precheck", "Errors"]


def parse(table) -> tuple[list[dict], list[str]]:
    """Wide 'Contact 1/2/3 ...' rows -> one dict per contact.

    Returns (contacts, problems). A slot with no first and no last name is empty and ignored. A row whose
    CompanyID is not a number can't be loaded; it is reported once as a problem (a warning, not fatal)
    and none of its contacts are loaded. Owner and Tags are per row and shared by all its contacts.
    """
    cols = {h: header_key(h) for h in table.headers}
    id_col = next((h for h, k in cols.items() if k in ("companyid", "erecruitcompanyid")), None)
    owner_col = next((h for h, k in cols.items() if k in ("companyandcontactowner", "owner", "contactowner")), None)
    tags_col = next((h for h, k in cols.items() if k in ("tags", "tag")), None)
    if not id_col:
        raise ValueError(f"No CompanyID column. Headers found: {table.headers}")
    slots: dict[int, dict[str, str]] = {}
    for h, k in cols.items():
        m = WIDE.match(k)
        if m:
            slots.setdefault(int(m.group(1)), {})[FIELD[m.group(2)]] = h
    if not slots:
        raise ValueError("No 'Contact 1 First Name' / 'Contact 1 Last Name' columns found.")
    contacts, problems = [], []
    for row_no, r in zip(table.row_numbers, table.rows):
        cid = as_int(r.get(id_col))
        for n in sorted(slots):
            f = {k: text(r.get(h)) for k, h in slots[n].items()}
            if not (f.get("First") or f.get("Last")):
                continue
            if cid is None:
                problems.append(f"Row {row_no}: bad CompanyID {r.get(id_col)!r}")
                break
            contacts.append({"Row": row_no, "Slot": n, "CompanyID": cid, **f,
                             "Owner": text(r.get(owner_col)) if owner_col else "",
                             "Tags": split_list(r.get(tags_col)) if tags_col else []})
    return contacts, problems


def column_check(headers: list[str]) -> tuple[dict, list[str]]:
    """(used, ignored) headers for common.check_columns, matched the same way :func:`parse` reads them."""
    used, ignored = {}, []
    for h in headers:
        k = header_key(h)
        m = WIDE.match(k)
        if m:
            used[h] = f"Contact {m.group(1)} {FIELD[m.group(2)]}"
        elif k in ("companyid", "erecruitcompanyid") and "CompanyID" not in used.values():
            used[h] = "CompanyID"
        elif k in ("companyandcontactowner", "owner", "contactowner") and "Owner" not in used.values():
            used[h] = "Owner"
        elif k in ("tags", "tag") and "Tags" not in used.values():
            used[h] = "Tags"
        else:
            ignored.append(h)
    return used, ignored


def run(ctx, params: dict) -> dict:
    """Job entry point: parse, validate lookups, precheck, load the remaining contacts, write results.

    params: dry_run/confirm_live, environment, entity, sheet, precheck (default on), load_review,
    qs_entities, limit, source_id, type_id, status_id, phone_type ("work" | "mobile").
    """
    require_live_confirmation(params)
    path = input_path(params)
    table = read_table(path, params.get("sheet") or None)
    check_columns(ctx, params, *column_check(table.headers), [])
    contacts, problems = parse(table)
    for p in problems:
        ctx.warn(p)
    ctx.log(f"{len(contacts)} contact(s) on {len({c['CompanyID'] for c in contacts})} compan(ies)")
    if not contacts:
        raise ValueError("No contacts found in the file.")

    client = client_for(params, ctx)
    owners = lookups.owners()
    unknown = sorted({c["Owner"] for c in contacts if c["Owner"] and owners.resolve(c["Owner"]) is None})
    if unknown:
        ctx.warn(f"Owner name(s) not in the owner table - owner will be skipped: {unknown}")
    # Unknown owner only skips the owner step, but an unknown contact type is fatal: loading people with
    # the wrong type is worse than fixing the sheet and re-running.
    bad_types = sorted({c["Type"] for c in contacts if c.get("Type") and _type_id(c["Type"]) is None})
    if bad_types:
        raise ValueError(f"Unknown contact type(s): {bad_types}. Use a name like 'Decision Maker' or an ID.")

    # tags: resolve names before anything is created. The API can't create tags, so a misspelt tag would
    # otherwise fail on every contact after the contact itself was already created.
    tag_names = {t for c in contacts for t in c["Tags"] if not t.isdigit()}
    tag_lookup: dict[str, int] = {}
    if tag_names:
        if client.can_read:
            tag_lookup = client.tags("Contact")
            missing = sorted(t for t in tag_names if t.lower() not in tag_lookup)
            if missing:
                raise ValueError(f"Tag(s) not found in Erecruit: {missing}. Create them in Erecruit first "
                                 "(the API can't create tags) or fix the spelling.")
        else:
            ctx.warn(f"No token, so tag names {sorted(tag_names)} were not checked (dry run).")

    defaults = {"contact_source_id": as_int(params.get("source_id"), DEFAULT_SOURCE_ID),
                "contact_type_id": as_int(params.get("type_id"), 0),
                "contact_status_id": as_int(params.get("status_id"), DEFAULT_CONTACT_STATUS_ID)}
    phone_type = COMM_MOBILE if params.get("phone_type") == "mobile" else COMM_WORK

    # company names (for the report and for "same name at same company" in the precheck). Read-only, so
    # done in dry runs too when a token exists. A CompanyID that can't be read just gets a blank name;
    # it is not treated as an error here (the contact POST will fail if the company really doesn't exist).
    names: dict[int, str] = {}
    company_ids = sorted({c["CompanyID"] for c in contacts})
    if client.can_read:
        ctx.stage(f"Looking up {len(company_ids)} company name(s)", len(company_ids))
        run_parallel(ctx, company_ids, client.company_name, lambda cid, n: names.__setitem__(cid, n))
    for c in contacts:
        c["CompanyName"] = names.get(c["CompanyID"], "")

    # Precheck keyed by (Row, Slot), since one row holds up to 3 contacts. EXISTS is skipped; REVIEW (a
    # possible duplicate, or a search that failed and so proves nothing) is held unless load_review is on.
    skip: dict[tuple, pc.Result] = {}
    if params.get("precheck", True):
        items = [pc.ContactIn((c["Row"], c["Slot"]), c.get("First", ""), c.get("Last", ""),
                              [e for e in [pc.norm_email(c.get("Email"))] if e],
                              list(dict.fromkeys(p for p in (pc.digits10(c.get("Mobile")),
                                                             pc.digits10(c.get("Phone"))) if p)),
                              c["CompanyName"]) for c in contacts]
        results = pc.run_precheck(ctx, items, "contact", params.get("qs_entities") or pc.ALL_ENTITIES)
        ctx.artifact(write_xlsx(ctx.path("precheck_report.xlsx"),
                                [("QuickSearch precheck", pc.REPORT_COLUMNS,
                                  [r.as_row() for r in results.values()])], verdict_column="Verdict"))
        for k, r in results.items():
            if r.verdict == "EXISTS" or (r.verdict == "REVIEW" and not params.get("load_review")):
                skip[k] = r

    rows: list[dict] = []
    for c in contacts:
        p = skip.get((c["Row"], c["Slot"]))
        if p:
            rows.append(_base(c) | {"Result": f"SKIPPED ({p.verdict})", "Precheck": p.short()})
    ctx.set_table(RESULT_COLUMNS, rows)
    todo = [c for c in contacts if (c["Row"], c["Slot"]) not in skip]
    # `limit` backs "run only the first record": load one contact, check it in Erecruit, then run the rest.
    # It counts contacts left after the precheck, not sheet rows.
    if as_int(params.get("limit")):
        todo = todo[: as_int(params["limit"])]
        ctx.log(f"Limit: only the first {len(todo)} contact(s) this run")
    ctx.stage(f"{'Previewing' if client.dry_run else 'Loading'} {len(todo)} contact(s)", len(todo))

    def load(c: dict) -> dict:
        """Create one contact and its details. Never raises; Result is OK, PARTIAL (created, but a
        follow-up step failed - see Errors) or FAILED (the contact itself was not created)."""
        out = _base(c)
        owner_id = owners.resolve(c["Owner"])
        out["OwnerID"] = owner_id or ""
        type_id = _type_id(c["Type"]) if c.get("Type") else None
        try:
            cid = client.new_id(client.post("/Contact", contact_body(c["CompanyID"], c, defaults, type_id)))
        except Exception as e:  # noqa: BLE001
            return out | {"Result": "FAILED", "Errors": str(e)}
        out["ContactID"] = cid
        steps, errors = [], []

        def step(name, fn):
            try:
                fn()
                steps.append(f"{name}=ok")
            except Exception as e:  # noqa: BLE001
                steps.append(f"{name}=FAILED")
                errors.append(f"{name}: {e}")

        mobile, phone = phone_value(c.get("Mobile")), phone_value(c.get("Phone"))
        if mobile:   # mobile present: mobile is primary, the Phone column is secondary
            step("mobile", lambda: _comm(client, cid, COMM_MOBILE, mobile, True))
        if phone:
            step("phone", lambda: _comm(client, cid, phone_type, phone, not mobile))
        if c.get("Email"):
            step("email", lambda: _comm(client, cid, COMM_EMAIL, c["Email"], True))
        if owner_id:
            step("owner", lambda: _set_owner(client, "Contact", cid, owner_id))
        for t in c["Tags"]:
            tid = int(t) if t.isdigit() else tag_lookup.get(t.lower())
            if tid:     # only unresolved in a dry run without a token (a live run stopped earlier)
                step(f"tag {t}", lambda tid=tid: client.post(f"/Tags/Contact/{cid}", {"TagId": tid}))
        if not client.dry_run:      # read back the new contact; skipped in a dry run (the ID is fake)
            step("verify", lambda: _verify(client, f"/Contact/{cid}"))
        return out | {"Result": "PARTIAL" if errors else "OK", "Steps": ", ".join(steps),
                      "Errors": " | ".join(errors)}

    def done(_c, row):
        ctx.add_row(row)
        ctx.log(f"Row {row['Row']}.{row['Slot']}: {row['First']} {row['Last']} @ {row['CompanyID']} -> "
                f"{row.get('ContactID', '-')} {row['Result']}" + (f"  ({row['Errors'][:150]})" if row.get("Errors") else ""))

    # Each contact is independent (its company already exists), so contacts run in parallel; the
    # results are put back in sheet order afterwards.
    run_parallel(ctx, todo, load, done)
    final = sorted(ctx.job.rows, key=lambda r: (r["Row"], r["Slot"]))
    ctx.set_table(RESULT_COLUMNS, final)
    stem = path.stem.removeprefix("input_")
    ctx.artifact(write_csv(ctx.path(f"{stem}_run_log.csv"), RESULT_COLUMNS, final))
    ctx.artifact(write_xlsx(ctx.path(f"{stem}_results.xlsx"), [("Results", RESULT_COLUMNS, final)],
                            verdict_column="Result"))
    if client.dry_run:
        _write_preview(ctx, client)
    return {"contacts_created": sum(1 for r in final if r["Result"] in ("OK", "PARTIAL")),
            "partial": sum(1 for r in final if r["Result"] == "PARTIAL"),
            "failed": sum(1 for r in final if r["Result"] == "FAILED"),
            "skipped_by_precheck": len(skip), "api_calls": client.calls, "dry_run": client.dry_run}


def _base(c: dict) -> dict:
    """The input columns echoed into a result row."""
    return {k: c.get(k, "") for k in ("Row", "Slot", "CompanyID", "CompanyName", "First", "Last", "Title",
                                      "Phone", "Mobile", "Email")} | {"OwnerName": c.get("Owner", "")}


def _type_id(v: str) -> int | None:
    """Contact type as an ID: numeric values are used as-is, names looked up in reference.CONTACT_TYPES."""
    v = text(v)
    return int(v) if v.isdigit() else CONTACT_TYPES.get(v.lower())


def _comm(client, contact_id: int, type_id: int, value: str, primary: bool):
    """Add one phone/email ("communication") to a contact."""
    return client.post(f"/Communication/Contact/{contact_id}", {
        "TypeID": type_id, "Value": value, "IsPrimary": primary, "Note": "", "AuditNote": CONTACT_AUDIT_NOTE})
