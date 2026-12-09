"""Duplicate check for any list of companies/contacts (read-only, never writes to Erecruit).

One input reader (dupecheck.inputs: templates, ZoomInfo, callsheets, loader files, PDFs), matched against
live Erecruit data with the QuickSearch rules in precheck.py (the same ones the loaders use).

For the business user: "which of these companies/contacts do we already have?" before handing a list to a
loader or to the team. Rows are grouped first (the same company on several rows is checked once).

Verdicts are New / Exists / Review. Review means a person should look: a possible match, or a search that
failed - a failed search is never reported as New, since that would invite a duplicate.

Output: the result table, plus dupecheck_quicksearch.xlsx (Companies and Contacts sheets).
PDF / odd inputs also produce *_extracted.xlsx showing what was read from the file.
"""
from __future__ import annotations

from ..tables import write_xlsx
from . import precheck as pc
from .common import input_path
from .dupecheck.grouping import group_inputs
from .dupecheck.inputs import load_rows

# Which Erecruit entity a row is checked against (an EXISTS needs a match in the same entity).
ENTITY_RULES = {
    "auto": "Use the Entity/OrgName column (rows without one use the default entity)",
    "outsource": "Treat every row as Outsource",
    "crewforce": "Treat every row as Crewforce",
}
COLUMNS = ["Kind", "Key", "Rows", "Name", "Company", "City", "State", "Entity", "Verdict", "Reason",
           "Matched ID", "Matched Name", "Matched Entity"]


def run(ctx, params: dict) -> dict:
    """Job entry point. Read-only: no WebAPI client is created and require_live_confirmation isn't needed.

    params: entity_rule, sheet, pdf_company_list, qs_entities, entity.
    """
    path = input_path(params)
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
    companies, contacts = group_inputs(rows)
    ctx.log(f"Sheet '{sheet}': {len(rows)} rows -> {len(companies)} unique companies, {len(contacts)} contacts")
    if not companies and not contacts:
        raise ValueError("Nothing to check - no company names or contacts were found.")
    return _run_quicksearch(ctx, params, companies, contacts)


def _run_quicksearch(ctx, params, companies, contacts) -> dict:
    """Check the grouped rows with the live QuickSearch rules in precheck.py (the same ones the loaders use).

    Searches span all entities (qs_entities); a company is EXISTS only when the match is in the row's own
    entity. Rows without an entity use params['entity'].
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
    """Precheck's NEW/EXISTS/REVIEW as the report's New/Exists/Review."""
    return {"NEW": "New", "EXISTS": "Exists", "REVIEW": "Review"}.get(v, v)


def _counts(table: list[dict]) -> dict:
    """Job summary: verdict counts for companies and for contacts."""
    out = {}
    for kind in ("Company", "Contact"):
        rows = [t for t in table if t["Kind"] == kind]
        out[f"{kind.lower()}_verdicts"] = {v: sum(1 for t in rows if t["Verdict"] == v)
                                           for v in ("New", "Exists", "Review")}
    return out
