"""Duplicate check for any list of companies/contacts (read-only, never writes to Erecruit).

One input reader (dupecheck.inputs: templates, ZoomInfo, callsheets, loader files, PDFs) and
three ways to match - the user picks with the method toggle:

  quicksearch  live Erecruit API (always current, slower, no SQL access needed)
  sql          read-only SQL snapshot via pyodbc (fast, refreshed at noon/midnight PT)
  sql-only     write the SELECT for SSMS when Python can't reach the database
  export       finish a 'sql-only' run from the SSMS result grid saved as xlsx/csv

For the business user: "which of these companies/contacts do we already have?" before handing a list to a
loader or to the team. Rows are grouped first (the same company on several rows is checked once).

Verdicts are New / Exists / Review. Review means a person should look: a possible match, or (QuickSearch)
a search that failed - a failed search is never reported as New, since that would invite a duplicate.

Output: the result table, plus
  quicksearch      dupecheck_quicksearch.xlsx (Companies and Contacts sheets)
  sql / export     <file>_dupecheck.xlsx review workbook, dupecheck_output.txt summary, and (unless
                   write_load_files is off) load files containing the New rows, ready for the loaders
  sql-only         <file>_dupecheck_query.sql to run in SSMS
PDF / odd inputs also produce *_extracted.xlsx showing what was read from the file.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from ..tables import write_xlsx
from . import precheck as pc
from .common import input_path
from .dupecheck import db, matcher, outputs
from .dupecheck.config import SQL_CHUNK_SIZE
from .dupecheck.inputs import load_rows
from .dupecheck.sqlbuild import SSMS_HEADER, build_query

# Which Erecruit entity a row is checked against (an EXISTS needs a match in the same entity).
ENTITY_RULES = {
    "auto": "Use the Entity/OrgName column (rows without one match any entity)",
    "outsource": "Treat every row as Outsource",
    "crewforce": "Treat every row as Crewforce",
    "any": "Ignore entity (a match in either entity counts)",
}
COLUMNS = ["Kind", "Key", "Rows", "Name", "Company", "City", "State", "Entity", "Verdict", "Reason",
           "Matched ID", "Matched Name", "Matched Company ID", "Matched Entity", "Differences"]


def run(ctx, params: dict) -> dict:
    """Job entry point. Read-only: no WebAPI client is created and require_live_confirmation isn't needed.

    params: method, entity_rule, sheet, pdf_company_list, qs_entities, entity, write_load_files, and for
    method 'export' a second uploaded file (_export).
    """
    path = input_path(params)
    method = params.get("method", "quicksearch")
    entity_rule = params.get("entity_rule", "auto")
    forced = {"outsource": "Outsource", "crewforce": "Crewforce"}.get(entity_rule, "")

    sheet, rows, warnings = load_rows(path, params.get("sheet") or None, default_entity="",
                                      pdf_lines_as_companies=bool(params.get("pdf_company_list")))
    for p in path.parent.glob("*_extracted.xlsx"):      # written by load_rows for PDFs etc.
        ctx.artifact(p)
    if forced:
        for r in rows:
            r.entity = forced
    for w in warnings:
        ctx.log(w)
    companies, contacts = matcher.group_inputs(rows)
    ctx.log(f"Sheet '{sheet}': {len(rows)} rows -> {len(companies)} unique companies, {len(contacts)} contacts")
    if not companies and not contacts:
        raise ValueError("Nothing to check - no company names or contacts were found.")

    if method == "quicksearch":
        return _run_quicksearch(ctx, params, companies, contacts)

    # SQL paths: build_spec collects the names/phones/emails to look for; build_query turns that into one
    # SELECT returning every candidate record, which the matcher then judges in Python.
    spec = matcher.build_spec(companies, contacts)
    stem = path.stem.removeprefix("input_")
    if method == "sql-only":
        # Two-step flow for machines without database access: run this .sql in SSMS, save the grid, and
        # come back with method 'export'.
        sql = SSMS_HEADER.format(input=stem, when=datetime.now().strftime("%Y-%m-%d %H:%M"),
                                 export=f"{stem}_dupecheck_export.xlsx") + build_query(spec)
        p = ctx.path(f"{stem}_dupecheck_query.sql")
        p.write_text(sql, encoding="utf-8")
        ctx.artifact(p)
        ctx.log("Run the .sql in SSMS, Copy with Headers into Excel, save it, then run again with "
                "method 'SSMS export' and upload both files.")
        return {"sql_file": p.name}

    if method == "export":
        export = params.get("_export")
        if not export:
            raise ValueError("Upload the SSMS export (xlsx/csv) as the second file.")
        cand_rows = db.read_export(Path(export))
        source = f"SSMS export {Path(export).name}"
    elif method == "sql":
        ctx.stage("Querying the read-only SQL database")
        conn = db.connect()
        cand_rows = []
        try:
            # Large lists are split into several smaller queries (SQL_CHUNK_SIZE); cancel is checked between them.
            parts = matcher.split_spec(spec, SQL_CHUNK_SIZE)
            for i, part in enumerate(parts, 1):
                ctx.check_cancelled()
                ctx.log(f"  query {i}/{len(parts)}")
                cand_rows += db.run_query(conn, build_query(part))
        finally:
            conn.close()
        source = "Direct SQL (read-only snapshot)"
    else:
        raise ValueError(f"Unknown method {method!r}")
    ctx.log(f"{len(cand_rows)} candidate rows returned")

    # Companies are judged first because a contact's verdict depends on its company's (e.g. a contact under
    # an existing company is looked for at that company). `cleanup` collects data-quality findings in
    # Erecruit itself (e.g. existing duplicates) for a separate sheet in the review workbook.
    entity_mode = "any" if entity_rule == "any" else "row"
    cleanup: list = []
    comp_res = matcher.evaluate_companies(companies, cand_rows, entity_mode)
    matcher.company_cleanup(comp_res, cleanup)
    cont_res = matcher.evaluate_contacts(contacts, cand_rows, comp_res, entity_mode, cleanup)
    report_ctx = {
        "input": stem, "sheet": sheet, "when": datetime.now().strftime("%Y-%m-%d %H:%M"), "mode": source,
        "entity_label": ENTITY_RULES.get(entity_rule, entity_rule), "companies": list(comp_res.values()),
        "contacts": list(cont_res.values()), "company_by_key": {k: v.verdict for k, v in comp_res.items()},
        "cleanup": cleanup, "warnings": warnings,
    }
    if params.get("write_load_files", True):
        for f in outputs.write_load_files(ctx.dir, stem, report_ctx["companies"], report_ctx["contacts"]):
            ctx.artifact(Path(f))
    review = ctx.path(f"{stem}_dupecheck.xlsx")
    outputs.write_review(review, report_ctx)
    ctx.artifact(review)
    summary = outputs.summary_text(report_ctx)
    ctx.path("dupecheck_output.txt").write_text(summary, encoding="utf-8")
    ctx.artifact(ctx.path("dupecheck_output.txt"))

    table = []
    for r in report_ctx["companies"]:
        i = r.inp
        table.append({"Kind": "Company", "Key": i.key, "Rows": ",".join(map(str, i.rows)), "Name": i.name,
                      "Company": i.name, "City": i.city, "State": i.state, "Entity": i.entity,
                      "Verdict": r.verdict, "Reason": r.reason, "Matched ID": r.matched_id,
                      "Matched Name": r.matched_name, "Matched Entity": r.matched_entity})
    for r in report_ctx["contacts"]:
        x = r.inp.row
        table.append({"Kind": "Contact", "Key": r.inp.key, "Rows": x.row_no, "Name": f"{x.first} {x.last}".strip(),
                      "Company": x.company, "State": x.state, "Entity": x.entity, "Verdict": r.verdict,
                      "Reason": r.reason, "Matched ID": r.contact_id, "Matched Company ID": r.company_id,
                      "Matched Name": r.company_name, "Matched Entity": r.entity, "Differences": r.differences})
    ctx.set_table(COLUMNS, table)
    return _counts(table) | {"cleanup_items": len(cleanup), "source": source}


def _run_quicksearch(ctx, params, companies, contacts) -> dict:
    """Check the grouped rows with the live QuickSearch rules in precheck.py (the same ones the loaders use).

    Searches span all entities (qs_entities); a company is EXISTS only when the match is in the row's own
    entity. Rows without an entity use params['entity']. Note: entity_rule 'any' has no special effect
    here - only the SQL matcher reads it.
    """
    entities = params.get("qs_entities") or pc.ALL_ENTITIES
    default_site = params.get("entity", "outsource")
    by_key = {c.key: c for c in companies}
    table: list[dict] = []

    if companies:
        items = [pc.CompanyIn(c.key, c.name, pc.digits10(c.phone), c.city, pc.state_code(c.state))
                 for c in companies if c.name]
        # rstrip("?"): reference.normalize_entity maps "sky..." to the tentative "Skyhawk?". Sites other than
        # outsource/crewforce (i.e. skyhawk) are then judged against params['entity'] below.
        sites = {c.key: (c.entity or default_site).lower().rstrip("?") for c in companies}
        # one precheck per target entity so "same entity" is judged against the row's entity
        res: dict = {}
        for site in sorted(set(sites.values())):
            group = [i for i in items if sites[i.key] == site]
            if group:
                res.update(pc.run_precheck(ctx, group, "company", entities,
                                           site if site in ("outsource", "crewforce") else default_site))
        for c in companies:
            r = res.get(c.key)      # None for a company with no name: it couldn't be searched -> Review
            table.append({"Kind": "Company", "Key": c.key, "Rows": ",".join(map(str, c.rows)), "Name": c.name,
                          "Company": c.name, "City": c.city, "State": c.state, "Entity": c.entity,
                          "Verdict": _title(r.verdict) if r else "Review",
                          "Reason": (r.reason if r and r.verdict != "NEW" else "") or ("no name" if not r else ""),
                          "Matched ID": r.ref if r else "", "Matched Name": r.name if r else "",
                          "Matched Entity": r.entity if r else ""})
    if contacts:
        items = []
        for ct in contacts:
            x = ct.row
            # Use the grouped company's name when known, for the "same name at same company" rule.
            company = by_key[ct.company_key].name if ct.company_key in by_key else x.company
            items.append(pc.ContactIn(ct.key, x.first, x.last, [e for e in [pc.norm_email(x.email)] if e],
                                      list(dict.fromkeys(p for p in (pc.digits10(x.mobile),
                                                                     pc.digits10(x.office_phone)) if p)),
                                      company))
        res = pc.run_precheck(ctx, items, "contact", entities)
        for ct in contacts:
            x, r = ct.row, res[ct.key]
            table.append({"Kind": "Contact", "Key": ct.key, "Rows": x.row_no, "Name": f"{x.first} {x.last}".strip(),
                          "Company": x.company, "State": x.state, "Entity": x.entity, "Verdict": _title(r.verdict),
                          # for New rows show the notes instead (e.g. "email is on candidate ...")
                          "Reason": r.reason if r.verdict != "NEW" else "; ".join(r.notes),
                          "Matched ID": r.ref, "Matched Name": r.name, "Matched Entity": r.entity})
    ctx.set_table(COLUMNS, table)
    out = write_xlsx(ctx.path("dupecheck_quicksearch.xlsx"),
                     [("Companies", COLUMNS, [t for t in table if t["Kind"] == "Company"]),
                      ("Contacts", COLUMNS, [t for t in table if t["Kind"] == "Contact"])],
                     verdict_column="Verdict")
    ctx.artifact(out)
    return _counts(table) | {"source": "Live QuickSearch API"}


def _title(v: str) -> str:
    """Precheck's NEW/EXISTS/REVIEW in the SQL engine's New/Exists/Review spelling, so both reports match."""
    return {"NEW": "New", "EXISTS": "Exists", "REVIEW": "Review"}.get(v, v)


def _counts(table: list[dict]) -> dict:
    """Job summary: verdict counts for companies and for contacts."""
    out = {}
    for kind in ("Company", "Contact"):
        rows = [t for t in table if t["Kind"] == kind]
        out[f"{kind.lower()}_verdicts"] = {v: sum(1 for t in rows if t["Verdict"] == v)
                                           for v in ("New", "Exists", "Review")}
    return out
