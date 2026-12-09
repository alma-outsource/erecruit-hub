"""Registry of every tool the hub runs. The API, the CLI and the frontend all read this.

Layer: sits between main/CLI and services. Adding a tool = write ``services/<tool>.py`` with
``run(ctx, params) -> dict`` and add one ``Tool(...)`` entry below (plus a frontend page).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .services import (address_validation, company_loader, contact_fields, contact_loader, dupe_check,
                       owner_update, position_loader)


@dataclass(frozen=True)
class Tool:
    """One runnable tool. ``name`` is the id used in URLs and on the CLI (e.g. "load-contacts")."""
    name: str
    title: str
    description: str
    # writes=True: the API demands confirm_live for live runs. writes=False: always forced to dry run.
    writes: bool          # changes Erecruit when run live
    run: Callable
    replaces: str         # the legacy script(s) this tool replaces, shown in the UI


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("dupe-check", "Duplicate check",
         "Report New / Exists / Review for any list of companies and contacts, checked against live Erecruit data.",
         False, dupe_check.run, "Erecruit Duplicate Check, Quick Search qs_dupecheck.py, erecruit_company_lookup.py"),
    Tool("load-companies", "Load new companies",
         "Create companies (phone, website, address, owner, tag) and their contacts.",
         True, company_loader.run, "add_companies_and_contacts_from_csv_PROD.py (+ UPGRADE v1-v3 copies)"),
    Tool("load-contacts", "Add contacts to companies",
         "Create contacts on existing companies (phones, email, owner, type, tags).",
         True, contact_loader.run, "add_contacts_to_company.py"),
    Tool("load-positions", "Create positions",
         "Create positions with worksite address, owner and facility type.",
         True, position_loader.run, "add_positions.py"),
    Tool("update-owners", "Change owners",
         "Move the primary owner of contacts or companies, with a safety check and read-back.",
         True, owner_update.run, "update_contact_owner.py"),
    Tool("update-contact-fields", "Update contact status / type / source",
         "Set Status, Type and/or Source on existing contacts, verified by read-back.",
         True, contact_fields.run, "update_contact_status.py, update_contact_source_type.py"),
    Tool("validate-addresses", "Validate addresses",
         "Check addresses with Google Address Validation and USPS CASS.",
         False, address_validation.run, "Address Validator/address_validator.py"),
]}
