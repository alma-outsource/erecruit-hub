"""Review workbook, load-ready files and the plain-text summary."""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .config import (COMPANY_SOURCES, INDUSTRIES, OWNER_PLACEHOLDER, OWNERS, TAGS,
                     CONTACT_TYPES, state_full_name)
from .normalize import phone_dash

HEAD_FILL = PatternFill("solid", fgColor="1F4E79")
HEAD_FONT = Font(bold=True, color="FFFFFF")
FILLS = {"New": PatternFill("solid", fgColor="C6EFCE"),
         "Review": PatternFill("solid", fgColor="FFEB9C"),
         "Exists": PatternFill("solid", fgColor="DDEBF7")}


def _sheet(wb, title, headers, rows, widths=None, verdict_col="Verdict", highlight_new=True):
    ws = wb.create_sheet(title)
    ws.append(headers)
    for c in ws[1]:
        c.fill, c.font = HEAD_FILL, HEAD_FONT
        c.alignment = Alignment(vertical="center", wrap_text=True)
    vidx = headers.index(verdict_col) + 1 if verdict_col in headers else None
    for r in rows:
        ws.append(["" if v is None else v for v in r])
        if vidx:
            v = ws.cell(ws.max_row, vidx).value
            if v in FILLS:
                ws.cell(ws.max_row, vidx).fill = FILLS[v]
                if v == "New" and highlight_new:
                    for c in ws[ws.max_row]:
                        c.fill = FILLS["New"]
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = ws.dimensions
    for i, h in enumerate(headers, start=1):
        w = (widths or {}).get(h)
        if w is None:
            longest = max([len(str(h))] + [len(str(r[i - 1])) for r in rows[:300]
                                           if i - 1 < len(r) and r[i - 1] is not None])
            w = min(max(10, longest + 2), 60)
        ws.column_dimensions[get_column_letter(i)].width = w
    return ws


def write_review(path: Path, ctx: dict) -> None:
    comps, contacts, cleanup = ctx["companies"], ctx["contacts"], ctx["cleanup"]
    wb = Workbook()
    wb.remove(wb.active)

    # ---- Summary
    ws = wb.create_sheet("Summary")
    lines = [
        ["Erecruit Dupe Check (read-only)"],
        ["Input file", ctx["input"]], ["Sheet", ctx["sheet"]], ["Run", ctx["when"]],
        ["Data source", ctx["mode"]], ["Entity rule", ctx["entity_label"]], [],
        ["Companies", "New", "Exists", "Review", "Total"],
    ]
    for ent, cnt in _counts(comps, lambda r: r.inp.entity or "(no entity)"):
        lines.append([ent, cnt["New"], cnt["Exists"], cnt["Review"], sum(cnt.values())])
    lines += [[], ["Contacts", "New", "Exists", "Review", "Total"]]
    for ent, cnt in _counts(contacts, lambda r: r.inp.row.entity or "(no entity)"):
        lines.append([ent, cnt["New"], cnt["Exists"], cnt["Review"], sum(cnt.values())])
    lines += [[], ["Cleanup items found", len(cleanup)], []]
    if ctx.get("load_files"):
        lines.append(["Load-ready files (New rows only)"])
        lines += [["", f] for f in ctx["load_files"]]
        lines.append([])
    lines.append(["Notes"])
    lines += [["", w] for w in ctx.get("warnings", [])]
    lines += [["", "New = not found in Erecruit. Exists = already there (IDs given). "
                   "Review = a person should decide (reason column explains why)."],
              ["", "This report never changes Erecruit. Load files are for the existing "
                   "loader apps - always --dry-run and a 1-row TEST first."]]
    for ln in lines:
        ws.append(ln)
    ws["A1"].font = Font(bold=True, size=14, color="1F4E79")
    for row in ws.iter_rows():
        if row[0].value in {"Companies", "Contacts"}:
            for c in row:
                c.fill, c.font = HEAD_FILL, HEAD_FONT
    ws.column_dimensions["A"].width = 34
    for col in "BCDE":
        ws.column_dimensions[col].width = 14
    ws.column_dimensions["B"].width = 60

    # ---- Companies
    _sheet(wb, "Companies",
           ["Verdict", "Input Rows", "Entity", "Company Name", "Address", "City", "State",
            "Zip", "Matched CompanyID", "Matched Name", "Matched Entity", "Reason",
            "All Candidates"],
           [[r.verdict, _rows(r.inp.rows), r.inp.entity, r.inp.name,
             " ".join(x for x in (r.inp.address1, r.inp.address2) if x), r.inp.city,
             r.inp.state, r.inp.zip, _int(r.matched_id), r.matched_name, r.matched_entity,
             r.reason, " | ".join(x["label"] for x in r.candidates[:15])]
            for r in comps],
           widths={"Reason": 55, "All Candidates": 80, "Company Name": 36})

    # ---- Company candidates
    cand_rows = []
    for r in comps:
        for x in r.candidates:
            cand_rows.append([r.inp.key, r.inp.name, r.inp.state, _int(x["CompanyID"]),
                              x["CompanyName"], x["Entity"], x["Status"], x["Type"],
                              x["Street1"], x["City"], x["State"], x["Zip"], x["DateEntered"],
                              _int(x["MergedTo"]), x["MatchedBy"], x["NameScore"],
                              "Y" if x["same_state"] else "", "Y" if x["same_street"] else ""])
    _sheet(wb, "Company Candidates",
           ["Input Key", "Input Company", "Input State", "CompanyID", "Erecruit Name", "Entity",
            "Status", "Type", "Street", "City", "State", "Zip", "Date Entered", "Merged To",
            "Matched By", "Name Score", "Same State", "Same Street"], cand_rows,
           verdict_col="-")

    # ---- Contacts
    _sheet(wb, "Contacts",
           ["Verdict", "Input Row", "Entity", "First", "Last", "Title", "Email",
            "Office Phone", "Mobile", "Company", "Company Verdict", "Matched ContactID",
            "Matched CompanyID", "Matched Company", "Matched Entity", "Reason",
            "Differences", "Load to CompanyID", "Same Email Domain In Erecruit",
            "Other Records"],
           [[r.verdict, r.inp.row.row_no, r.inp.row.entity, r.inp.row.first, r.inp.row.last,
             r.inp.row.title, r.inp.row.email, phone_dash(r.inp.row.office_phone),
             phone_dash(r.inp.row.mobile), r.inp.row.company,
             ctx["company_by_key"].get(r.inp.company_key, ""), _int(r.contact_id),
             _int(r.company_id), r.company_name, r.entity, r.reason, r.differences,
             _int(r.load_company_id), r.domain_info, r.other_records] for r in contacts],
           widths={"Reason": 50, "Differences": 50, "Same Email Domain In Erecruit": 60,
                   "Other Records": 40})

    # ---- Contact candidates
    crow = []
    for r in contacts:
        for x in r.candidates:
            crow.append([r.inp.key, f"{r.inp.row.first} {r.inp.row.last}", _int(x["ContactID"]),
                         x["FirstName"], x["LastName"], x["Title"], x["Email"], x["Phone"],
                         _int(x["CompanyID"]), x["CompanyName"], x["Entity"], x["City"],
                         x["State"], x["Owner"], x["DateEntered"], _int(x["MergedTo"]),
                         x["MatchedBy"]])
    _sheet(wb, "Contact Candidates",
           ["Input Key", "Input Name", "ContactID", "First", "Last", "Title", "Emails",
            "Phone", "CompanyID", "Company", "Entity", "City", "State", "Owner",
            "Date Entered", "Merged To", "Matched By"], crow, verdict_col="-")

    # ---- Cleanup
    _sheet(wb, "Cleanup", ["Issue", "Erecruit ID(s)", "Name", "Details"],
           [list(c) for c in cleanup], widths={"Details": 90}, verdict_col="-")

    wb.save(path)


def _counts(results, key):
    out: dict[str, Counter] = {}
    for r in results:
        out.setdefault(key(r), Counter())[r.verdict] += 1
    return sorted(out.items())


def _rows(rows):
    return ", ".join(str(r) for r in rows[:10]) + (" ..." if len(rows) > 10 else "")


def _int(v):
    try:
        return int(str(v)) if str(v).strip() else ""
    except ValueError:
        return v


# ---------------------------------------------------------------------------
# Load-ready files
# ---------------------------------------------------------------------------
COMPANY_LOAD_COLS = ["CompanyName", "Phone", "Website", "AddressLine1", "AddressLine2", "City",
                     "State", "PostalCode", "IndustryID", "AdSourceID", "TagID",
                     "Company and Contact Owner"]
CONTACT_LOAD_COLS = (["CompanyID"]
                     + [f"Contact {n} {f}" for n in (1, 2, 3)
                        for f in ("First Name", "Last Name", "Title", "Phone", "Email")]
                     + ["Company and Contact Owner", "Contact 1 Mobile Phone", "Contact 1 Type",
                        "Tags"])


def _lookup(value: str, table: dict) -> str:
    v = (value or "").strip()
    if not v:
        return ""
    if v.isdigit():
        return v
    return str(table.get(v.lower(), ""))


def _owner(value: str) -> str:
    v = (value or "").strip()
    if not v:
        return OWNER_PLACEHOLDER
    for name in OWNERS:
        if name.lower() == v.lower():
            return name
    return v


def _tag(value: str) -> str:
    first = (value or "").split(";")[0].split(",")[0].strip()
    return _lookup(first, TAGS)


def write_load_files(folder: Path, stem: str, comps, contacts) -> list[str]:
    written: list[str] = []
    # --- companies (New only) by entity
    by_ent: dict[str, list] = {}
    for r in comps:
        if r.verdict != "New":
            continue
        c = r.inp
        by_ent.setdefault(c.entity or "NoEntity", []).append([
            c.name, phone_dash(c.phone) if c.phone else "", c.website, c.address1, c.address2,
            c.city, state_full_name(c.state), c.zip, _lookup(c.industry, INDUSTRIES),
            _lookup(c.source, COMPANY_SOURCES), _tag(c.tags), _owner(c.owner)])
    for ent, rows in by_ent.items():
        for suffix, chunk in (("TEST", rows[:1]), ("REMAINING", rows[1:])):
            if not chunk:
                continue
            p = folder / f"{stem}_LOAD_new_companies_{ent}_{suffix}.csv"
            with open(p, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(COMPANY_LOAD_COLS)
                w.writerows(chunk)
            written.append(p.name)

    # --- contacts (New) at existing companies, and ones waiting on a new company
    ready: dict[str, list] = {}
    waiting: list = []
    for r in contacts:
        if r.verdict != "New":
            continue
        x = r.inp.row
        ctype = x.contact_type
        if ctype and not ctype.isdigit() and ctype.lower() not in CONTACT_TYPES:
            ctype = f"{ctype} (unknown type)"
        row = [_int(r.load_company_id), x.first, x.last, x.title, phone_dash(x.office_phone)
               if x.office_phone else "", x.email] + [""] * 10 + [
            _owner(x.owner), phone_dash(x.mobile) if x.mobile else "", ctype, x.tags]
        if r.load_company_id:
            ready.setdefault(x.entity or r.entity or "NoEntity", []).append(row)
        else:
            waiting.append(row + [x.company, x.entity])
    for ent, rows in ready.items():
        for suffix, chunk in (("TEST", rows[:1]), ("REMAINING", rows[1:])):
            if not chunk:
                continue
            p = folder / f"{stem}_LOAD_new_contacts_{ent}_{suffix}.xlsx"
            _xlsx(p, CONTACT_LOAD_COLS, chunk)
            written.append(p.name)
    if waiting:
        p = folder / f"{stem}_contacts_WAITING_on_company.xlsx"
        _xlsx(p, CONTACT_LOAD_COLS + ["Pending Company (create first)", "Entity"], waiting)
        written.append(p.name)
    return written


def _xlsx(path: Path, headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "Contacts"
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append(r)
    wb.save(path)


def summary_text(ctx: dict) -> str:
    lines = [f"Erecruit Dupe Check - {ctx['when']}",
             f"Input: {ctx['input']}  (sheet: {ctx['sheet']})",
             f"Data source: {ctx['mode']} | Entity rule: {ctx['entity_label']}", ""]
    for title, res, key in (("Companies", ctx["companies"], lambda r: r.inp.entity),
                            ("Contacts", ctx["contacts"], lambda r: r.inp.row.entity)):
        c = Counter(r.verdict for r in res)
        lines.append(f"{title}: {len(res)}  New {c['New']} | Exists {c['Exists']} | "
                     f"Review {c['Review']}")
    lines.append(f"Cleanup items: {len(ctx['cleanup'])}")
    lines.append("")
    lines.append("COMPANIES")
    for r in ctx["companies"]:
        lines.append(f"  [{r.verdict:6}] {r.inp.name} ({r.inp.city}, {r.inp.state}) "
                     f"{r.inp.entity} -> {r.matched_id or '-'} {r.reason}")
    lines.append("CONTACTS")
    for r in ctx["contacts"]:
        x = r.inp.row
        lines.append(f"  [{r.verdict:6}] {x.first} {x.last} <{x.email}> @ {x.company} -> "
                     f"{r.contact_id or '-'} co {r.company_id or '-'} {r.reason}"
                     + (f" | DIFF {r.differences}" if r.differences else ""))
    if ctx["cleanup"]:
        lines.append("CLEANUP")
        for c in ctx["cleanup"]:
            lines.append("  " + " | ".join(str(x) for x in c))
    if ctx.get("load_files"):
        lines.append("LOAD FILES")
        lines += [f"  {f}" for f in ctx["load_files"]]
    lines.append(f"Review workbook: {ctx.get('review_path', '')}")
    return "\n".join(lines)
