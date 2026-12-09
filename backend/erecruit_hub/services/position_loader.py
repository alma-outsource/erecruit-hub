"""Create positions on existing companies - replaces add_positions.py.

Per row: POST /Address (worksite) -> POST /Position -> PATCH owner -> PUT Facility Type custom field.
Every lookup (state, type, folder group, source, owner) is resolved and reported *before* any write,
and a row with an unresolved required lookup is not sent (the old script sent ID 0 and hoped).

Note: the old script was hard-wired to erecruitupgrade (TEST). Here the environment toggle decides.

For the business user: one sheet row = one job opening (position) on a company that already exists in
Erecruit. Columns (header case/spacing around the name is ignored, but the words must match):
    Company ID, Company Name, Position Contact ID, Job Title, Position Type, Folder Group, Position Source,
    Position Owner, Facility Type, AddressLine1, AddressLine2, City, State, PostalCode,
    Estimated Start Date, Number of Positions, Max Number of Submittals, Position Description,
    General Comments
Type, folder group, source and owner names are looked up in the position tables in data/lookups.

Blocking lookups (marked '!'): State, Position Type, Folder Group, Position Source, Company ID, Position
Contact ID, and an Estimated Start Date that is filled in but is not a date.
Non-blocking: Position Owner (owner not set), Facility Type (custom field not set).

No duplicate precheck here. Output: result table (Result = OK / PARTIAL / FAILED / NOT SENT, with the
lookup problems per row), positions_results.xlsx, and in a dry run dry_run_requests.txt.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import lookups
from ..reference import (ADDRESS_TYPE_ID, COUNTRY_USA, FACILITY_TYPE_FIELD_ID, OWNER_ADDITIONAL_TYPE_ID,
                         POSITION_STATUS_ID)
from ..tables import read_table, write_xlsx
from .common import as_int, client_for, input_path, require_live_confirmation, run_parallel, text
from .company_loader import _verify, _write_preview

END_DATE_OFFSET_DAYS = 30      # EndDate = start date + 30 days
RESULT_COLUMNS = ["Row", "Company ID", "Company Name", "Job Title", "AddressID", "PositionID", "Result",
                  "Lookups", "Errors"]


def _get(row: dict, *names: str):
    """Cell value for the first matching header (trimmed, case-insensitive exact name), else None."""
    for n in names:
        for k, v in row.items():
            if k.strip().lower() == n.lower():
                return v
    return None


DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%Y/%m/%d", "%b %d %Y", "%B %d %Y",
                "%d-%b-%Y", "%Y-%m-%d %H:%M:%S")


def parse_date(v) -> datetime | None:
    """A real Excel date cell, or a date typed as text in a common US/ISO format; None if blank/unreadable."""
    if isinstance(v, datetime):
        return v
    s = text(v).replace(",", "")
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def resolve(row: dict, tables) -> tuple[dict, list[str]]:
    """Return resolved IDs and the list of problems (blocking ones are marked '!').

    A '!' problem means the Position POST would carry an invalid ID (the old script sent 0), so the row
    is not sent at all. The others only skip an optional follow-up step.
    """
    ids, problems = {}, []
    ids["state_id"] = lookups.state_id(_get(row, "State"))
    if ids["state_id"] is None:
        problems.append(f"!State '{text(_get(row, 'State'))}' not found")
    ids["type_id"] = tables.types.get(text(_get(row, "Position Type")).lower())
    if ids["type_id"] is None:
        problems.append(f"!Position Type '{text(_get(row, 'Position Type'))}' not found")
    ids["folder_group_id"] = tables.folder_groups.get(text(_get(row, "Folder Group")).lower())
    if ids["folder_group_id"] is None:
        problems.append(f"!Folder Group '{text(_get(row, 'Folder Group'))}' not found")
    ids["source_id"] = tables.sources.get(text(_get(row, "Position Source")).lower())
    if ids["source_id"] is None:
        problems.append(f"!Position Source '{text(_get(row, 'Position Source'))}' not found")
    # The owner row also supplies the position's department (the owner's PrimaryDepartmentID).
    owner = tables.owners.get(text(_get(row, "Position Owner")).lower())
    ids["owner_id"] = owner["hr_rep_id"] if owner else None
    ids["department_id"] = owner["department_id"] if owner else None
    if owner is None:
        problems.append(f"Position Owner '{text(_get(row, 'Position Owner'))}' not found (owner not set)")
    elif ids["department_id"] is None:
        problems.append("Owner has no default department (PrimaryDepartmentID 0)")
    ids["facility"] = text(_get(row, "Facility Type"))
    if not ids["facility"]:
        problems.append("Facility Type blank (custom field not set)")
    # The start date is checked here, before any write, so a bad date stops the row instead of reaching
    # Erecruit as free text. Blank is allowed (no dates are sent).
    raw_start = _get(row, "Estimated Start Date")
    ids["start"] = parse_date(raw_start)
    if ids["start"] is None and text(raw_start):
        problems.append(f"!Estimated Start Date '{text(raw_start)}' is not a date (use e.g. 3/15/2027)")
    if as_int(_get(row, "Company ID")) is None:
        problems.append("!Company ID missing")
    if as_int(_get(row, "Position Contact ID")) is None:
        problems.append("!Position Contact ID missing")
    return ids, problems


def run(ctx, params: dict) -> dict:
    """Job entry point: resolve each row's lookups, create the positions in parallel, write the results.

    params: dry_run/confirm_live, environment, entity, sheet, limit.
    """
    require_live_confirmation(params)
    path = input_path(params)
    table = read_table(path, params.get("sheet") or None)
    tables = lookups.position_tables()      # cached until the lookup workbook changes
    client = client_for(params, ctx)
    ctx.log(f"{len(table.rows)} position row(s)")
    ctx.set_table(RESULT_COLUMNS, [])
    ctx.stage(f"{'Previewing' if client.dry_run else 'Creating'} positions", len(table.rows))

    def one(item):
        """Create one position: worksite address -> position -> owner -> Facility Type -> read-back.

        Never raises. If the address or the position POST fails, later steps are skipped (they need its
        ID) and the row is FAILED; a failed owner/custom-field/verify step makes it PARTIAL.
        """
        row_no, row = item
        ids, problems = resolve(row, tables)
        out = {"Row": row_no, "Company ID": as_int(_get(row, "Company ID")),
               "Company Name": text(_get(row, "Company Name")), "Job Title": text(_get(row, "Job Title")),
               "Lookups": "; ".join(p.lstrip("!") for p in problems) or "all resolved"}
        if any(p.startswith("!") for p in problems):
            return out | {"Result": "NOT SENT", "Errors": "required lookup missing"}
        errors = []
        # The worksite address is created first, on its own; its AddressID becomes the position's
        # DefaultAddressID. Numeric zips get their leading zero back (Excel drops it: 2134 -> 02134).
        try:
            postal = text(_get(row, "PostalCode"))
            address_id = client.new_id(client.post("/Address", {
                "Name": "Worksite", "AddressLine1": text(_get(row, "AddressLine1")),
                "AddressLine2": text(_get(row, "AddressLine2")), "City": text(_get(row, "City")),
                "PostalCode": postal.zfill(5) if postal.isdigit() else postal, "StateID": ids["state_id"],
                "RegionID": 0, "CountryID": COUNTRY_USA, "TypeID": ADDRESS_TYPE_ID}), "AddressID")
            out["AddressID"] = address_id
        except Exception as e:  # noqa: BLE001
            return out | {"Result": "FAILED", "Errors": f"Address: {e}"}
        # Start date (a date cell or a date typed as text, already validated in resolve) becomes ISO
        # start/end, with end = start + 30 days. Blank start: no dates.
        start = ids["start"]
        if start is not None:
            start_iso = start.strftime("%Y-%m-%dT%H:%M:%S.000Z")
            end_iso = (start + timedelta(days=END_DATE_OFFSET_DAYS)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        else:
            start_iso = end_iso = ""
        # StartTime/EndTime are text fields with no value in the sheet, so they are sent empty. (The old
        # script sent the API docs' sample value, the literal word "string".)
        try:
            pid = client.new_id(client.post("/Position", {
                "CompanyID": as_int(_get(row, "Company ID")), "CompanyName": out["Company Name"],
                "ContactID": as_int(_get(row, "Position Contact ID")),
                "NumberOfPositions": as_int(_get(row, "Number of Positions"), 1), "ExternalPositionID": "",
                "PositionStatusID": POSITION_STATUS_ID, "PositionTypeID": ids["type_id"], "Title": out["Job Title"],
                "Description": text(_get(row, "Position Description")),
                "GeneralComments": text(_get(row, "General Comments")),
                "StartDate": start_iso, "EndDate": end_iso, "MinBillRate": 0, "MaxBillRate": 0, "MinPayRate": 0,
                "MaxPayRate": 0, "MaxNumberOfSubmittals": as_int(_get(row, "Max Number of Submittals"), 0),
                "StartTime": "", "EndTime": "", "IsVMS": False, "DefaultVendorRateMarkupPercentage": 0,
                "AdSourceID": ids["source_id"], "AdSourceAdditionalInfo": "", "FolderGroupID": ids["folder_group_id"],
                "PrimaryDepartmentID": ids["department_id"] or 0, "DefaultAddressID": address_id,
                "UseCompanyAddress": False}))
            out["PositionID"] = pid
        except Exception as e:  # noqa: BLE001
            # The worksite address already exists but nothing uses it. The WebAPI has no delete for it, so
            # name it in the result for someone to remove in Erecruit (not needed in a dry run: nothing exists).
            orphan = "" if client.dry_run else (f" | worksite address {address_id} was created but is unused:"
                                                f" delete it in Erecruit")
            return out | {"Result": "FAILED", "Errors": f"Position: {e}{orphan}"}
        if ids["owner_id"]:
            try:
                client.patch(f"/Owner/Position/{pid}", {"RecruiterID": ids["owner_id"],
                                                         "AdditionalOwnerTypeID": OWNER_ADDITIONAL_TYPE_ID,
                                                         "DemoteCurrentPrimary": False})
            except Exception as e:  # noqa: BLE001
                errors.append(f"Owner: {e}")
        if ids["facility"]:
            try:
                client.put(f"/CustomField/Position/{pid}/{FACILITY_TYPE_FIELD_ID}",
                           {"Value": ids["facility"], "ID": 0, "Name": "string"})
            except Exception as e:  # noqa: BLE001
                errors.append(f"Facility Type: {e}")
        if not client.dry_run:      # read back the new position; skipped in a dry run (the ID is fake)
            try:
                _verify(client, f"/Position/{pid}")
            except Exception as e:  # noqa: BLE001
                errors.append(f"verify: {e}")
        return out | {"Result": "PARTIAL" if errors else "OK", "Errors": " | ".join(errors)}

    def done(_item, row):
        ctx.add_row(row)
        ctx.log(f"Row {row['Row']}: {row['Company Name']} / {row['Job Title'][:40]} -> "
                f"{row.get('PositionID', '-')} {row['Result']}" + (f" ({row['Errors']})" if row.get("Errors") else ""))

    # Positions are independent of each other, so rows run in parallel. `limit` ("run only the first
    # record") counts sheet rows here, including any that will turn out NOT SENT.
    items = list(zip(table.row_numbers, table.rows))
    if as_int(params.get("limit")):
        items = items[: as_int(params["limit"])]
    run_parallel(ctx, items, one, done)
    final = sorted(ctx.job.rows, key=lambda r: r["Row"])
    ctx.set_table(RESULT_COLUMNS, final)
    ctx.artifact(write_xlsx(ctx.path("positions_results.xlsx"), [("Results", RESULT_COLUMNS, final)],
                            verdict_column="Result"))
    if client.dry_run:
        _write_preview(ctx, client)
    return {"created": sum(1 for r in final if r["Result"] in ("OK", "PARTIAL")),
            "not_sent": sum(1 for r in final if r["Result"] == "NOT SENT"),
            "failed": sum(1 for r in final if r["Result"] == "FAILED"), "api_calls": client.calls,
            "dry_run": client.dry_run}
