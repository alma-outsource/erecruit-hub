"""Blank input templates, one per tool, served as xlsx by GET /api/tools/{tool}/template.

Each workbook has two sheets:
  * "Template" (first, so the tools read it by default): the header row only. No sample rows on purpose:
    a forgotten "Example Co" row must never be loaded into Erecruit by a live run.
  * "Instructions": one line per column - required or optional, what goes in it, an example value.

The headers are the canonical spellings each service matches (see the ALIASES in the services). Keep this
file in step with them: tests/test_templates.py checks every template is read back as the right tool.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

REQ, OPT = "Required", "Optional"


@dataclass(frozen=True)
class Col:
    header: str
    need: str           # REQ / OPT, or a short condition such as "Required on company rows"
    note: str
    example: str = ""


def _contact_slot(n: int) -> list[Col]:
    first = REQ if n == 1 else OPT
    return [
        Col(f"Contact {n} First Name", first, "First name. A slot with no first and no last name is ignored.", "Jane"),
        Col(f"Contact {n} Last Name", first, "Last name.", "Doe"),
        Col(f"Contact {n} Title", OPT, "Job title.", "Project Manager"),
        Col(f"Contact {n} Phone", OPT, "Work phone (or mobile - choose on the page). Extensions are kept.", "(212) 555-0100 x12"),
        Col(f"Contact {n} Mobile Phone", OPT, "Mobile phone.", "212-555-0101"),
        Col(f"Contact {n} Email", OPT, "Email address.", "jane.doe@example.com"),
        Col(f"Contact {n} Type", OPT, "Contact type name or ID. Overrides the type chosen on the page.", "Decision Maker"),
    ]


TEMPLATES: dict[str, list[Col]] = {
    "dupe-check": [
        Col("Company Name", REQ, "Company to look for.", "Acme Electric LLC"),
        Col("Entity", OPT, "Outsource or Crewforce. Used when Entity rule is Auto.", "Outsource"),
        Col("Address Line 1", OPT, "Street address. Helps tell same-name companies apart.", "123 Main St"),
        Col("Address Line 2", OPT, "Suite / unit.", "Suite 200"),
        Col("City", OPT, "City.", "Boston"),
        Col("State", OPT, "State (code or name).", "MA"),
        Col("Zip", OPT, "ZIP code.", "02110"),
        Col("Company Phone", OPT, "Main company phone.", "617-555-0100"),
        Col("Website", OPT, "Company website or domain.", "acme-electric.com"),
        Col("First Name", OPT, "Contact first name. Leave the contact columns blank for a company-only check.", "Jane"),
        Col("Last Name", OPT, "Contact last name.", "Doe"),
        Col("Title", OPT, "Contact job title.", "Project Manager"),
        Col("Email", OPT, "Contact email - the strongest match for contacts.", "jane.doe@acme-electric.com"),
        Col("Office Phone", OPT, "Contact direct / office phone.", "617-555-0123"),
        Col("Mobile", OPT, "Contact mobile phone.", "617-555-0199"),
    ],
    "load-companies": [
        Col("CompanyName", "Required on company rows",
            "One row per contact. Fill the company columns on the company's first row; leave them blank on "
            "its extra contact rows.", "Acme Electric LLC"),
        Col("Phone", OPT, "Company main phone.", "617-555-0100"),
        Col("Website", OPT, "Company website.", "https://acme-electric.com"),
        Col("AddressLine1", REQ, "Street address.", "123 Main St"),
        Col("AddressLine2", OPT, "Suite / unit.", "Suite 200"),
        Col("City", REQ, "City.", "Boston"),
        Col("State", REQ, "State code.", "MA"),
        Col("PostalCode", REQ, "ZIP code.", "02110"),
        Col("IndustryID", OPT, "Industry ID. Overrides the Industry chosen on the page for this row.", ""),
        Col("AdSourceID", OPT, "Source ID. Overrides the Company source chosen on the page.", "322"),
        Col("TagID", OPT, "Tag ID. Overrides the Company tag chosen on the page.", ""),
        Col("Company and Contact Owner", OPT, "Owner name exactly as in the owner table (or a Recruiter ID).", "Max Montplaisir"),
        Col("Contact First Name", OPT, "Contact first name.", "Jane"),
        Col("Contact Last Name", OPT, "Contact last name.", "Doe"),
        Col("Contact Title", OPT, "Contact job title.", "Project Manager"),
        Col("Contact Work Phone", OPT, "Contact work phone.", "617-555-0123"),
        Col("Contact Mobile Phone", OPT, "Contact mobile phone.", "617-555-0199"),
        Col("Contact Email", OPT, "Contact email.", "jane.doe@acme-electric.com"),
        Col("Contact Type", OPT, "Contact type name or ID. Overrides the type chosen on the page.", "Decision Maker"),
        Col("New Branch", OPT, "Yes = you checked this is a new branch (another city) of a company already in "
            "Erecruit, so a same-name record elsewhere in the state doesn't hold it. Same city still counts "
            "as a duplicate.", ""),
    ],
    "load-contacts": [
        Col("CompanyID", REQ, "Erecruit Company ID of an existing company. One row per company.", "123456"),
        Col("Company Name", OPT, "For your reference only; not sent.", "Acme Electric LLC"),
        Col("Company and Contact Owner", OPT, "Owner name exactly as in the owner table (or a Recruiter ID).", "Max Montplaisir"),
        Col("Tags", OPT, "Contact tag names or IDs, comma separated. Tags must already exist in Erecruit.", "Trade Show 2026"),
        *_contact_slot(1), *_contact_slot(2), *_contact_slot(3),
    ],
    "load-positions": [
        Col("Company ID", REQ, "Erecruit Company ID of an existing company.", "123456"),
        Col("Company Name", OPT, "For your reference and the results.", "Acme Electric LLC"),
        Col("Position Contact ID", REQ, "Contact ID of the position contact.", "654321"),
        Col("AddressLine1", REQ, "Worksite street address.", "500 Harbor Blvd"),
        Col("AddressLine2", OPT, "Suite / unit.", ""),
        Col("City", REQ, "Worksite city.", "Boston"),
        Col("PostalCode", REQ, "Worksite ZIP code.", "02110"),
        Col("State", REQ, "State name or code (Table of State IDs).", "MA"),
        Col("Number of Positions", OPT, "How many openings.", "2"),
        Col("Position Type", REQ, "Name from the Table of Position Type.", "Contract"),
        Col("Job Title", REQ, "Job title.", "Journeyman Electrician"),
        Col("Position Description", OPT, "Description.", ""),
        Col("General Comments", OPT, "Comments.", ""),
        Col("Estimated Start Date", OPT, "Date (MM/DD/YYYY or an Excel date).", "01/15/2027"),
        Col("Max Number of Submittals", OPT, "Number.", "5"),
        Col("Position Source", REQ, "Name from the Table of Position Source.", ""),
        Col("Folder Group", REQ, "Name from the Table of Folder Groups.", ""),
        Col("Position Owner", OPT, "Name from the Table of Position Owner and Primary Department ID. "
            "Blank or unknown = position created without an owner.", ""),
        Col("Facility Type", OPT, "Name from the Table of Facility Type. Blank = custom field not set.", ""),
    ],
    "update-owners": [
        Col("Contact ID", "Required (or Company ID)",
            "Erecruit Contact ID. For companies, rename this column to Company ID. A Search Contacts export works as-is.",
            "654321"),
        Col("New Owner", REQ, "Who should own the record: owner name as in the owner table (or a Recruiter ID).",
            "Max Montplaisir"),
        Col("Current Owner", REQ, "Safety check: the record only changes if this person owns it today. "
            "Write Any to change it whoever owns it. A blank cell skips the row.", "Brian Smith"),
        Col("Keep Old Owner", OPT, "Yes = the old owner stays on as an additional owner. Blank = No.", "No"),
        Col("Also Move Company", OPT, "Contacts only. Yes = also give the contact's company to the new owner "
            "(only if the contact moved and the company passes the same Current Owner check). Blank = No.", "Yes"),
        Col("Contact Name", OPT, "Shown in the results only.", "Jane Doe"),
        Col("Company ID", OPT, "Used with Also Move Company (saves a lookup).", "123456"),
        Col("Company Name", OPT, "Shown in the results only.", "Acme Electric LLC"),
    ],
    "update-contact-fields": [
        Col("Contact ID", REQ, "Erecruit Contact ID. An add-contacts run log works as-is.", "654321"),
        Col("Contact Name", OPT, "For your reference only.", "Jane Doe"),
        Col("Entity", OPT, "Outsource or Crewforce, to send each contact to its own site. Blank = the site picked at the top.", "Outsource"),
    ],
    "validate-addresses": [
        Col("Record Type", OPT, "Carried into the results so you can find the record (e.g. Candidate, Position).", "Candidate"),
        Col("Record ID", OPT, "Erecruit ID of the record.", "778899"),
        Col("Address Line 1", REQ, "Street address.", "123 Main St"),
        Col("Address Line 2", OPT, "Apt / suite / unit.", "Apt 4B"),
        Col("City", REQ, "City.", "Boston"),
        Col("State", REQ, "State.", "MA"),
        Col("Zip Code", REQ, "ZIP code.", "02110"),
        Col("Candidate Owner", OPT, "Carried into the results.", ""),
        Col("Position Owner", OPT, "Carried into the results.", ""),
    ],
}


def template_name(tool: str) -> str:
    return f"{tool}_template.xlsx"


def write_template(tool: str, path: Path | BinaryIO) -> Path | BinaryIO:
    """Write the blank template for ``tool`` to a file path or binary stream. KeyError if no template."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    cols = TEMPLATES[tool]
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E79")
    req_fill = PatternFill("solid", fgColor="C00000")

    wb = Workbook()
    ws = wb.active
    ws.title = "Template"
    ws.append([c.header for c in cols])
    for i, c in enumerate(cols, start=1):
        cell = ws.cell(1, i)
        cell.font = head_font
        # required columns get a dark red header so they stand out
        cell.fill = req_fill if c.need.startswith("Required") else head_fill
        ws.column_dimensions[get_column_letter(i)].width = max(len(c.header) + 4, 14)
    ws.freeze_panes = "A2"

    info = wb.create_sheet("Instructions")
    info.append(["Column", "Required?", "What to put in it", "Example"])
    for cell in info[1]:
        cell.font, cell.fill = head_font, head_fill
    for c in cols:
        info.append([c.header, c.need, c.note, c.example])
    info.append([])
    info.append(["Fill in the Template sheet: one header row, then your data. Dark red headers are required. "
                 "Optional columns can be left blank or deleted; column order does not matter."])
    for col, w in zip("ABCD", (30, 24, 90, 30)):
        info.column_dimensions[col].width = w
    for row in info.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    info.freeze_panes = "A2"

    if isinstance(path, Path):
        path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
