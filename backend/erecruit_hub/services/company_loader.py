"""Create new companies (and their contacts) - replaces add_companies_and_contacts_from_csv_PROD.py.

Input (csv or xlsx), one row per contact. A row with CompanyName starts a new company;
following rows with a blank CompanyName add contacts to it.

    CompanyName, Phone, Website, AddressLine1, AddressLine2, City, State, PostalCode,
    IndustryID, AdSourceID, TagID, Company and Contact Owner,
    Contact First Name, Contact Last Name, Contact Title, Contact Work Phone,
    Contact Mobile Phone, Contact Email

Per company: POST /Company, phone, website, address, owner, tag, then each contact
(POST /Contact, phones, email, owner) and a read-back GET of each new record.

Header names are matched loosely (see ALIASES: "Zip", "Postal Code" and "PostalCode" all work). Column
values override the job's defaults (industry, source, tag, contact type/status) row by row.

Before loading, a QuickSearch duplicate precheck runs (unless switched off): EXISTS companies are
skipped, REVIEW companies are held unless "Load REVIEW rows" is on. A skipped company skips its contacts.

Output: a result table with one row per input row (company step results + contact step results),
precheck_report.xlsx, <file>_results.csv/.xlsx, and in a dry run dry_run_requests.txt listing every write
that would have been sent.

Speed: companies are independent, so they are loaded in parallel (rows of one company
stay in order). Precheck and load run in one job, so the token can't expire in between.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .. import lookups
from ..reference import (ADDRESS_TYPE_ID, CONTACT_TYPES, AUDIT_NOTE, CONTACT_AUDIT_NOTE, COMM_EMAIL, COMM_MOBILE, COMM_WEBSITE, COMM_WORK,
                         COUNTRY_USA, DEFAULT_COMPANY_STATUS_ID, DEFAULT_CONTACT_STATUS_ID, DEFAULT_SOURCE_ID,
                         INVOICE_MODE_ID, OWNER_ADDITIONAL_TYPE_ID)
from ..tables import header_key, read_table, write_csv, write_xlsx
from . import precheck as pc
from .common import (as_int, check_columns, client_for, input_path, phone_value, require_live_confirmation,
                     run_parallel, text)

# Normalized header (lower case, no spaces/punctuation, via tables.header_key) -> canonical field name.
ALIASES = {
    "companyname": "CompanyName", "name": "CompanyName", "company": "CompanyName",
    "phone": "Phone", "companyphone": "Phone",
    "website": "Website", "companywebsite": "Website", "homepage": "Website", "url": "Website",
    "addressline1": "AddressLine1", "address1": "AddressLine1", "address": "AddressLine1", "street": "AddressLine1",
    "addressline2": "AddressLine2", "address2": "AddressLine2",
    "city": "City", "state": "State",
    "postalcode": "PostalCode", "zip": "PostalCode", "zipcode": "PostalCode", "postal": "PostalCode",
    "industryid": "IndustryID", "adsourceid": "AdSourceID", "sourceid": "AdSourceID", "tagid": "TagID",
    "companyandcontactowner": "Owner", "owner": "Owner", "ownername": "Owner",
    "contactfirstname": "First", "contactfirst": "First", "firstname": "First", "first": "First",
    "contactlastname": "Last", "contactlast": "Last", "lastname": "Last", "last": "Last",
    "contacttitle": "Title", "title": "Title",
    "contactworkphone": "WorkPhone", "workphone": "WorkPhone", "contactphone": "WorkPhone",
    "contactmobilephone": "Mobile", "mobilephone": "Mobile", "mobile": "Mobile",
    "contactemail": "Email", "email": "Email",
    "contacttype": "Type", "type": "Type",
    "newbranch": "NewBranch",
}

RESULT_COLUMNS = ["Row", "CompanyName", "CompanyID", "Company", "Phone", "Website", "Address", "Owner",
                  "Tag", "ContactName", "ContactID", "Contact", "OwnerName", "OwnerID", "Precheck", "Errors"]


@dataclass
class Block:
    """One company and the contact rows under it.

    The block is the unit of parallel work: its contacts need the CompanyID created by the company
    POST, so they must run after it, on the same thread, in sheet order. Different blocks share nothing
    and can run side by side.
    """
    row_no: int
    company: dict
    contacts: list[tuple[int, dict]] = field(default_factory=list)


def normalize(raw: dict) -> dict:
    """Map one sheet row onto canonical field names (unknown columns are dropped)."""
    out = {}
    for k, v in raw.items():
        canon = ALIASES.get(header_key(k))
        if canon and canon not in out:      # two columns aliasing the same field: the leftmost wins
            out[canon] = text(v)
    if out.get("PostalCode", "").isdigit() and len(out["PostalCode"]) < 5:
        out["PostalCode"] = out["PostalCode"].zfill(5)      # MA/NJ/CT zips lose their leading zero
    if "CompanyName" in out:
        out["CompanyName"] = out["CompanyName"].replace("&amp;", "&")
    return out


def build_blocks(rows: list[tuple[int, dict]]) -> tuple[list[Block], list[dict]]:
    """Group sheet rows into companies. Returns (blocks, orphan result rows).

    A row with CompanyName starts a block; a blank-CompanyName row with a contact name belongs to the
    block above it. Contact rows before the first company can't be placed and are reported, not loaded.
    Rows with neither a company nor a contact name are ignored.
    """
    blocks: list[Block] = []
    orphans: list[dict] = []
    for row_no, r in rows:
        if r.get("CompanyName"):
            blocks.append(Block(row_no, r))
            if r.get("First") or r.get("Last"):     # the company row can carry the first contact too
                blocks[-1].contacts.append((row_no, r))
        elif r.get("First") or r.get("Last"):
            if blocks:
                blocks[-1].contacts.append((row_no, r))
            else:
                orphans.append({"Row": row_no, "Company": "NO_COMPANY",
                                "ContactName": f"{r.get('First', '')} {r.get('Last', '')}".strip(),
                                "Errors": "Contact row before any company row"})
    return blocks, orphans


def column_check(headers: list[str], blocks: list[Block]) -> tuple[dict, list[str], list[str], list[str]]:
    """(used, ignored, problems, notes) for common.check_columns.

    Problems: a company name on more than one company row (each such row would create its own company,
    e.g. three "Ace Electric" rows -> three Ace Electrics). Note: a bare "Name" column is read as the
    company name, which is wrong when it holds people's names.
    """
    used, ignored = {}, []
    for h in headers:
        canon = ALIASES.get(header_key(h))
        if canon and canon not in used.values():
            used[h] = canon
        else:
            ignored.append(h)       # unknown, or a second column for a field already taken (leftmost wins)
    problems, notes = [], []
    # Same name in another city is a branch, which is fine; same name and same city (or no city) is a repeat.
    seen: dict[tuple, list[int]] = {}
    for b in blocks:
        key = (b.company["CompanyName"].casefold(), b.company.get("City", "").casefold(), b.company.get("State", "").upper())
        seen.setdefault(key, []).append(b.row_no)
    repeats = [(rows, next(b.company["CompanyName"] for b in blocks if b.row_no == rows[0]))
               for rows in seen.values() if len(rows) > 1]
    if repeats:
        listed = "; ".join(f"{name} (rows {', '.join(map(str, rows))})" for rows, name in repeats[:5])
        more = f" and {len(repeats) - 5} more" if len(repeats) > 5 else ""
        problems.append(f"{len(repeats)} company name(s) appear on more than one row in the same city, and each "
                        f"row would create its own company: {listed}{more}. Fill CompanyName only on a company's "
                        f"first row and leave it blank on the contact rows under it.")
    name_col = next((h for h, f in used.items() if f == "CompanyName"), None)
    if name_col and header_key(name_col) == "name":
        notes.append(f"The column '{name_col}' is read as the company name. If it holds people's names, this is "
                     f"the wrong sheet for this tool: rename it 'CompanyName' only if it really holds companies.")
    return used, ignored, problems, notes


def run(ctx, params: dict) -> dict:
    """Job entry point: read the sheet, precheck, load the remaining companies, write the result files.

    params: dry_run/confirm_live, environment, entity, sheet, precheck (default on), load_review,
    qs_entities, limit, plus default IDs (industry_id, source_id, tag_id, contact_*).
    """
    require_live_confirmation(params)
    path = input_path(params)
    table = read_table(path, params.get("sheet") or None)
    rows = [(n, normalize(r)) for n, r in zip(table.row_numbers, table.rows)]
    blocks, orphans = build_blocks(rows)
    ctx.log(f"{path.name.removeprefix('input_')}: {len(rows)} rows -> {len(blocks)} companies, "
            f"{sum(len(b.contacts) for b in blocks)} contacts")
    check_columns(ctx, params, *column_check(table.headers, blocks))
    if not blocks:
        raise ValueError("No CompanyName values found. Check the column headers.")

    # Warn up front about lookups that will fail, so the user can stop and fix the sheet before a long
    # load. These rows still load; only the owner / address step is skipped or fails for them.
    owners = lookups.owners()
    unknown = sorted({r["Owner"] for _, r in rows if r.get("Owner") and owners.resolve(r["Owner"]) is None})
    if unknown:
        ctx.warn(f"Owner name(s) not in the owner table - owner will be skipped: {unknown}")
    bad_states = sorted({b.company["State"] for b in blocks
                         if b.company.get("State") and lookups.state_id(b.company["State"]) is None})
    if bad_states:
        ctx.warn(f"Unknown state value(s) - address will fail: {bad_states}")
    # An unknown contact type is fatal, as in the contact loader: wrong types are worse than a re-run.
    bad_types = sorted({c["Type"] for b in blocks for _, c in b.contacts
                        if c.get("Type") and not c["Type"].isdigit() and c["Type"].lower() not in CONTACT_TYPES})
    if bad_types:
        raise ValueError(f"Unknown contact type(s): {bad_types}. Use a name like 'Decision Maker' or an ID.")

    # Job-level defaults; a non-blank cell in the sheet takes precedence for that row.
    defaults = {
        "industry_id": as_int(params.get("industry_id"), 0),
        "source_id": as_int(params.get("source_id"), DEFAULT_SOURCE_ID),
        "tag_id": as_int(params.get("tag_id")),
        "contact_source_id": as_int(params.get("contact_source_id"), DEFAULT_SOURCE_ID),
        "contact_type_id": as_int(params.get("contact_type_id"), 0),
        "contact_status_id": as_int(params.get("contact_status_id"), DEFAULT_CONTACT_STATUS_ID),
    }
    client = client_for(params, ctx)

    # ---- precheck -----------------------------------------------------------
    # Done inside this job (not as a separate step) so no token-expiry gap opens between check and load.
    # EXISTS is always skipped. REVIEW (possible duplicate, or the search failed) is held by default:
    # creating a duplicate is worse than a person re-running the few REVIEW rows after checking them.
    skip: dict[int, pc.Result] = {}
    if params.get("precheck", True):
        items = [pc.CompanyIn(b.row_no, b.company["CompanyName"], pc.digits10(b.company.get("Phone")),
                              b.company.get("City", ""), pc.state_code(b.company.get("State")))
                 for b in blocks]
        results = pc.run_precheck(ctx, items, "company", params.get("qs_entities") or pc.ALL_ENTITIES,
                                  client.target.entity)
        report = write_xlsx(ctx.path("precheck_report.xlsx"),
                            [("QuickSearch precheck", pc.REPORT_COLUMNS, [r.as_row() for r in results.values()])],
                            verdict_column="Verdict")
        ctx.artifact(report)
        new_branch = {b.row_no for b in blocks if b.company.get("NewBranch", "").lower() in ("yes", "y", "true", "1")}
        for k, r in results.items():
            # "New Branch = Yes": someone checked this office isn't in Erecruit, so a REVIEW (same name in
            # another city) doesn't hold it. EXISTS (same city) still does.
            if r.verdict == "REVIEW" and k in new_branch:
                ctx.log(f"  Loading row {k} as a new branch despite REVIEW: {r.reason}")
                continue
            if r.verdict == "EXISTS" or (r.verdict == "REVIEW" and not params.get("load_review")):
                skip[k] = r
        ctx.log(f"Skipping {len(skip)} compan(ies) flagged by the precheck"
                + ("" if params.get("load_review") else " (REVIEW rows are held; enable 'Load REVIEW rows' to create them)"))

    # ---- load ---------------------------------------------------------------
    todo = [b for b in blocks if b.row_no not in skip]
    # `limit` backs the "run only the first record" option: try one company live, check it in Erecruit,
    # then run the rest. It counts companies (with their contacts) left after the precheck, not sheet rows.
    if as_int(params.get("limit")):
        todo = todo[: as_int(params["limit"])]
        ctx.log(f"Limit: only the first {len(todo)} compan(ies) this run")
    ctx.stage(f"{'Previewing' if client.dry_run else 'Loading'} {len(todo)} compan(ies)", len(todo))
    # Seed the result table with rows that won't be loaded (orphans + precheck skips) so every input row
    # shows up in the output. Companies cut off by `limit` are simply not listed.
    results_rows: list[dict] = list(orphans)
    for b in blocks:
        if b.row_no in skip:
            p = skip[b.row_no]
            results_rows.append({"Row": b.row_no, "CompanyName": b.company["CompanyName"],
                                 "Company": f"SKIPPED ({p.verdict})", "Precheck": p.short()})
            for rn, c in b.contacts:
                if rn != b.row_no:
                    results_rows.append({"Row": rn, "CompanyName": b.company["CompanyName"],
                                         "Company": f"SKIPPED ({p.verdict})",
                                         "ContactName": f"{c.get('First', '')} {c.get('Last', '')}".strip()})
    ctx.set_table(RESULT_COLUMNS, results_rows)

    def done(_b, rows_out):
        """Called on the job thread as each company block finishes (completion order, not sheet order)."""
        for r in rows_out:
            ctx.add_row(r)
        first = rows_out[0]
        flag = "ERRORS" if any(r.get("Errors") for r in rows_out) else "ok"
        ctx.log(f"Row {first['Row']}: {first['CompanyName']} -> {first.get('CompanyID') or '-'}  "
                f"({len(rows_out)} row(s), {flag})")

    run_parallel(ctx, todo, lambda b: load_block(client, b, owners, defaults), done)

    # Blocks finished in any order; put the output back in sheet order.
    final = sorted(ctx.job.rows, key=lambda r: r.get("Row", 0))
    ctx.set_table(RESULT_COLUMNS, final)
    stem = path.stem.removeprefix("input_")
    ctx.artifact(write_csv(ctx.path(f"{stem}_results.csv"), RESULT_COLUMNS, final))
    ctx.artifact(write_xlsx(ctx.path(f"{stem}_results.xlsx"), [("Results", RESULT_COLUMNS, final)],
                            verdict_column="Company"))
    if client.dry_run:
        _write_preview(ctx, client)
    return {
        "companies_created": sum(1 for r in final if r.get("Company") == "OK"),
        "contacts_created": sum(1 for r in final if str(r.get("Contact", "")).startswith("OK")),
        "skipped_by_precheck": len(skip),
        "rows_with_errors": sum(1 for r in final if r.get("Errors")),
        "api_calls": client.calls,
        "dry_run": client.dry_run,
    }


def load_block(client, b: Block, owners, d: dict) -> list[dict]:
    """Create one company, its details, then its contacts. Returns one result row per sheet row.

    Never raises: every failure is recorded in the row's Errors column so one bad company can't stop
    the job. If the company POST itself fails, nothing else is attempted for the block - its contacts
    are reported as not created rather than attached to some other company.
    """
    co = b.company
    errors: list[str] = []
    owner_raw = co.get("Owner", "")
    owner_id = owners.resolve(owner_raw)
    res = {"Row": b.row_no, "CompanyName": co["CompanyName"], "Company": "FAILED", "OwnerName": owner_raw,
           "OwnerID": owner_id or ""}

    def step(name: str, fn, *, label: str | None = None):
        """Run one follow-up write; mark its column OK/FAILED and keep going either way."""
        try:
            fn()
            res[label or name] = "OK"
        except Exception as e:  # noqa: BLE001
            res[label or name] = "FAILED"
            errors.append(f"{name}: {e}")

    try:
        company_id = client.new_id(client.post("/Company", {
            "Name": co["CompanyName"],
            "IndustryID": as_int(co.get("IndustryID"), d["industry_id"]),
            "AdSourceID": as_int(co.get("AdSourceID"), d["source_id"]),
            "AdSourceAdditionalInfo": "",
            "CompanyStatusID": DEFAULT_COMPANY_STATUS_ID,
        }))
        res.update(CompanyID=company_id, Company="OK")
    except Exception as e:  # noqa: BLE001 - never attach this block's rows to another company
        res["Errors"] = f"Company: {e}"
        out = [res]
        for rn, c in b.contacts:
            if rn != b.row_no:
                out.append({"Row": rn, "CompanyName": co["CompanyName"], "Company": "FAILED",
                            "ContactName": f"{c.get('First', '')} {c.get('Last', '')}".strip(),
                            "Errors": "company was not created"})
        return out

    phone = phone_value(co.get("Phone"))
    if phone:
        step("Phone", lambda: client.post(f"/Communication/Company/{company_id}", {
            "TypeID": COMM_WORK, "Value": phone, "IsPrimary": True, "Note": "", "AuditNote": AUDIT_NOTE}))
    if co.get("Website"):
        step("Website", lambda: client.post(f"/Communication/Company/{company_id}", {
            "TypeID": COMM_WEBSITE, "Value": co["Website"], "IsPrimary": True, "Note": "", "AuditNote": AUDIT_NOTE}))
    # An address is only sent when street, city, state and zip are all present; a partial one is flagged
    # INCOMPLETE instead of creating a half-filled address. An unknown state is not sent either (it would
    # need a StateID we don't have).
    addr = [co.get(k, "") for k in ("AddressLine1", "City", "State", "PostalCode")]
    if all(addr):
        sid = lookups.state_id(co["State"])
        if sid is None:
            res["Address"] = "FAILED"
            errors.append(f"Address: unknown state {co['State']!r}")
        else:
            step("Address", lambda: client.post(f"/Address/Company/{company_id}", {
                "Name": "Main Address", "AddressLine1": co["AddressLine1"], "AddressLine2": co.get("AddressLine2", ""),
                "City": co["City"], "PostalCode": co["PostalCode"], "StateID": sid, "RegionID": 0,
                "CountryID": COUNTRY_USA, "TypeID": ADDRESS_TYPE_ID}))
    elif any(addr):
        res["Address"] = "INCOMPLETE"
    if owner_id:
        step("Owner", lambda: _set_owner(client, "Company", company_id, owner_id))
    elif owner_raw:
        res["Owner"] = "UNRESOLVED"     # name not in the owner table: no owner call is sent
    tag_id = as_int(co.get("TagID"), d["tag_id"])
    if tag_id:
        step("Tag", lambda: client.post(f"/Tags/Company/{company_id}", {"TagId": tag_id}))
    # Read-back after the writes (a 200 isn't proof it saved). Skipped in a dry run: the ID is fake.
    # A failure lands in Errors; the "_verify" key itself is not one of the result columns.
    if not client.dry_run:
        step("Verify", lambda: _verify(client, f"/Company/{company_id}"), label="_verify")
    res["Errors"] = " | ".join(errors)

    # Contacts go in sheet order under the new company. A contact on the company's own row shares that
    # result row; later rows get their own row marked REUSED (they reuse this CompanyID).
    out = []
    for rn, c in b.contacts:
        row = res if rn == b.row_no else {"Row": rn, "CompanyName": co["CompanyName"], "CompanyID": company_id,
                                          "Company": "REUSED"}
        # A contact row's own Owner wins; otherwise the contact gets the company's owner.
        c_owner_raw = c.get("Owner") or owner_raw
        c_owner = owners.resolve(c_owner_raw) if c.get("Owner") else owner_id
        contact = _load_contact(client, company_id, c, c_owner, c_owner_raw, d)
        contact_errors = contact.pop("Errors", "")
        row.update(contact)
        row["Errors"] = " | ".join(e for e in (row.get("Errors", ""), contact_errors) if e)
        out.append(row)
    if not any(rn == b.row_no for rn, _ in b.contacts):
        out.insert(0, res)
    return out


def _load_contact(client, company_id: int, c: dict, owner_id, owner_name: str, d: dict) -> dict:
    """Create one contact under company_id, then its phones, email and owner, then read it back.

    Returns the contact's result columns; the Contact column lists each step (e.g. "OK ; mobile=OK ;
    email=FAILED"). A failed step doesn't stop the others; the contact itself stays created.
    """
    name = f"{c.get('First', '')} {c.get('Last', '')}".strip()
    out = {"ContactName": name, "OwnerName": owner_name, "OwnerID": owner_id or ""}
    try:
        type_id = None
        if c.get("Type"):
            type_id = int(c["Type"]) if c["Type"].isdigit() else CONTACT_TYPES.get(c["Type"].lower())
        cid = client.new_id(client.post("/Contact", contact_body(company_id, c, d, type_id)))
    except Exception as e:  # noqa: BLE001
        out.update(Contact="FAILED", Errors=f"Contact: {e}")
        return out
    out["ContactID"] = cid
    parts, errors = ["OK"], []
    # Phones as digits (extensions kept as typed, see phone_value). Mobile is the primary phone; the work
    # phone is primary only when there is no mobile.
    mobile, work = phone_value(c.get("Mobile")), phone_value(c.get("WorkPhone"))
    for label, type_id, value, primary in (("mobile", COMM_MOBILE, mobile, True),
                                           ("work_phone", COMM_WORK, work, not mobile),
                                           ("email", COMM_EMAIL, c.get("Email", ""), True)):
        if value:
            try:
                client.post(f"/Communication/Contact/{cid}", {"TypeID": type_id, "Value": value,
                                                              "IsPrimary": primary, "Note": "", "AuditNote": CONTACT_AUDIT_NOTE})
                parts.append(f"{label}=OK")
            except Exception as e:  # noqa: BLE001
                parts.append(f"{label}=FAILED")
                errors.append(f"{label}: {e}")
    if owner_id:
        try:
            _set_owner(client, "Contact", cid, owner_id)
            parts.append("owner=OK")
        except Exception as e:  # noqa: BLE001
            parts.append("owner=FAILED")
            errors.append(f"owner: {e}")
    elif owner_name:
        parts.append("owner=UNRESOLVED")
    if not client.dry_run:
        try:
            _verify(client, f"/Contact/{cid}")
        except Exception as e:  # noqa: BLE001
            errors.append(f"verify: {e}")
    out["Contact"] = " ; ".join(parts)
    if errors:
        out["Errors"] = " | ".join(errors)
    return out


def contact_body(company_id: int, c: dict, d: dict, type_id: int | None = None) -> dict:
    """POST /Contact payload. Kept identical to the legacy script's (verified against its dry runs).

    StatusID is accepted on create; it is PUT /Contact that ignores StatusID (an Erecruit bug).
    """
    return {
        "First": c.get("First", ""), "Last": c.get("Last", ""), "Middle": "", "CompanyID": int(company_id),
        "AdSourceID": d["contact_source_id"], "AdSourceAdditionalInfo": "", "NamePrefix": "", "NameSuffix": "",
        "Title": c.get("Title", ""), "InvoiceModeID": INVOICE_MODE_ID,
        "TypeID": d["contact_type_id"] if type_id is None else type_id, "RoleID": 0, "AddressID": 0,
        "StatusID": d["contact_status_id"],
    }


def _set_owner(client, rtype: str, rid: int, recruiter_id: int, demote: bool = False):
    """Set recruiter_id as owner of a new Company/Contact (also used by contact_loader).

    Sent with DemoteCurrentPrimary=False, as the legacy loader did (the `demote` argument is never passed).
    owner_update builds its own PATCH with a user-chosen demote flag.
    """
    return client.patch(f"/Owner/{rtype}/{rid}", {"RecruiterID": int(recruiter_id),
                                                  "AdditionalOwnerTypeID": OWNER_ADDITIONAL_TYPE_ID,
                                                  "DemoteCurrentPrimary": demote})


def _verify(client, path: str):
    """A 200 on a write doesn't prove it saved - read it back."""
    if client.get(path, allow_404=True) is None:
        raise RuntimeError(f"read-back of {path} returned 404")


def _write_preview(ctx, client) -> None:
    """Dry run output: every write the client recorded (method, URL, JSON body) in dry_run_requests.txt.

    IDs in later URLs are the client's fake ones (900001...), standing in for the IDs Erecruit would assign.
    """
    import json
    lines = [f"{c.method} {client.target.webapi}{c.path}\n    {json.dumps(c.payload)}" for c in client.recorded]
    p = ctx.path("dry_run_requests.txt")
    p.write_text("\n".join(lines) or "(no write requests)", encoding="utf-8")
    ctx.artifact(p)
    ctx.log(f"Dry run: {len(client.recorded)} write request(s) previewed -> dry_run_requests.txt")
