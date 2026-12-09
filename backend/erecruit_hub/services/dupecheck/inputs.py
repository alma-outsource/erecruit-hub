"""Read xlsx / csv / pdf inputs and normalize them to one schema.

Supported layouts (detected by column headers, any order):
  * Chris Wallace "Add New Company TEMPLATE" (tab Company)
  * Jon Chacon ISC-style contact sheets (CompanyName/OrgName + contact columns)
  * Claude callsheet "Erecruit" tab (Company, Company Address, First Name, ...)
  * ZoomInfo exports (Company Name, Job Title, Direct Phone Number, ...)
  * Loader inputs: Folder B company CSV, Folder A "Contact 1/2/3 ..." xlsx
  * PDFs that contain tables (Claude callsheets, ZoomInfo PDFs, exhibitor lists)
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

from .normalize import (clean, compact, email_norm, fix_case, is_international_country,
                        phone_dash, phone_digits, split_address, state_code, zip5)
from .config import normalize_entity


def hkey(h) -> str:
    return re.sub(r"[^a-z0-9]", "", clean(h).lower())


# canonical field -> header aliases (already hkey-normalized)
ALIASES = {
    "company": ["companyname", "company", "organization", "organizationname", "account",
                "accountname", "employer", "exhibitor", "exhibitorname", "businessname",
                "company1", "companyorg", "firm", "contractor", "contractorname"],
    "entity": ["orgname", "entity", "site", "brand", "erecruitentity"],
    "address_full": ["companyaddress", "fulladdress", "address", "companyfulladdress",
                     "mailingaddress", "location", "officeaddress"],
    "address1": ["addressline1", "address1", "street", "streetaddress", "street1",
                 "companystreetaddress", "companyaddress1", "companystreet"],
    "address2": ["addressline2", "address2", "suite", "street2", "companyaddress2"],
    "city": ["city", "companycity"],
    "state": ["state", "st", "stateprovince", "companystate", "province", "statecode"],
    "zip": ["zip", "zipcode", "postalcode", "postal", "companyzipcode", "companyzip",
            "companypostalcode"],
    "country": ["country", "companycountry"],
    "company_phone": ["companyphone", "mainphone", "companyhqphone", "hqphone",
                      "companymainphone", "phonemain"],
    "phone_generic": ["phone", "phonenumber", "telephone", "tel"],
    "website": ["website", "companywebsite", "url", "web", "domain", "websiteurl",
                "companydomain"],
    "industry": ["industry", "industryid", "primaryindustry", "companyindustry"],
    "source": ["source", "adsource", "adsourceid", "leadsource", "companysource"],
    "company_type": ["companytype"],
    "owner": ["owner", "companyandcontactowner", "accountowner", "recruiter", "salesrep",
              "assignedto", "companyowner", "contactowner"],
    "tags": ["tags", "tag", "tagid", "tagids"],
    "company_id": ["companyid", "erecruitcompanyid", "erecruitid", "existingcompanyid",
                   "companyidcandidates"],
    "first": ["firstname", "first", "fname", "contactfirstname", "givenname"],
    "last": ["lastname", "last", "lname", "contactlastname", "surname", "familyname"],
    "full_name": ["fullname", "contactname", "contact", "name", "attendee", "attendeename"],
    "title": ["title", "jobtitle", "contacttitle", "position", "role"],
    "email": ["email", "emailaddress", "workemail", "businessemail", "contactemail",
              "email1"],
    "office_phone": ["officephone", "directphone", "directphonenumber", "workphone",
                     "businessphone", "contactphone", "directdial", "officephonenumber"],
    "mobile": ["mobile", "mobilephone", "cell", "cellphone", "mobilephonenumber",
               "mobilenumber", "cellnumber"],
    "contact_type": ["contacttype", "type", "contactrole"],
}
ALIAS_LOOKUP = {a: f for f, lst in ALIASES.items() for a in lst}
WIDE_CONTACT_RE = re.compile(r"^contact(\d)(firstname|lastname|title|phone|email|mobilephone|"
                             r"mobile|type)$")
WIDE_MAP = {"firstname": "first", "lastname": "last", "title": "title", "phone": "office_phone",
            "email": "email", "mobilephone": "mobile", "mobile": "mobile", "type": "contact_type"}


@dataclass
class InputRow:
    row_no: int                 # 1-based row in the source (or PDF line)
    sheet: str
    entity: str = ""
    company: str = ""
    address1: str = ""
    address2: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""
    country: str = ""
    company_phone: str = ""
    website: str = ""
    industry: str = ""
    source: str = ""
    owner: str = ""
    tags: str = ""
    company_id: str = ""
    first: str = ""
    last: str = ""
    title: str = ""
    email: str = ""
    office_phone: str = ""
    mobile: str = ""
    contact_type: str = ""
    contact_slot: int = 1
    international: bool = False
    notes: list = field(default_factory=list)

    @property
    def has_contact(self) -> bool:
        return bool(self.last or self.email or (self.first and self.mobile))

    @property
    def company_key(self) -> tuple:
        return (self.entity, compact(self.company), self.state)


# ---------------------------------------------------------------------------
# Raw table readers -> list of (sheet, row_no, [cells])
# ---------------------------------------------------------------------------

def list_sheets(path: Path) -> list[str]:
    path = Path(path)
    if path.suffix.lower() in {".xlsx", ".xlsm"}:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True)
        return [ws.title for ws in wb.worksheets if ws.sheet_state == "visible"]
    return []


def pick_sheet(path: Path, sheet: str | None) -> str:
    sheets = list_sheets(path)
    if sheet:
        if sheet not in sheets:
            raise ValueError(f"Sheet '{sheet}' not found. Sheets: {', '.join(sheets)}")
        return sheet
    for s in sheets:
        if s.strip().lower() == "erecruit":
            return s
    return sheets[0]


def read_xlsx(path: Path, sheet: str | None):
    import openpyxl
    name = pick_sheet(path, sheet)
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[name]
    rows = []
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        rows.append((name, i, list(r)))
    return name, rows


def read_csv(path: Path):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            with open(path, newline="", encoding=enc) as f:
                data = list(csv.reader(f))
            break
        except UnicodeDecodeError:
            continue
    name = path.stem
    return name, [(name, i, r) for i, r in enumerate(data, start=1)]


def read_pdf(path: Path, lines_as_companies: bool = False):
    """Extract tables from a PDF. Returns (name, rows). Rows carry a header row first.

    Tables on later pages without a header reuse the previous header when the
    column count matches. If no table with a recognizable header is found and
    lines_as_companies is set, each text line becomes one company name.
    """
    try:
        import pdfplumber
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("pdfplumber is not installed. Run setup.ps1 again "
                           "(or: & $py -m pip install pdfplumber)") from e

    header: list | None = None
    out_rows: list = []
    text_lines: list[str] = []
    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            tables = page.extract_tables() or []
            if not tables:
                tables = page.extract_tables({"vertical_strategy": "text",
                                              "horizontal_strategy": "text"}) or []
                tables = [t for t in tables if t and len(t[0]) >= 2 and _header_score(t[0]) >= 2]
            for t in tables:
                t = [[clean(c).replace("\n", " ") if c is not None else "" for c in r] for r in t]
                t = [r for r in t if any(r)]
                if not t:
                    continue
                if _header_score(t[0]) >= 2:
                    header = t[0]
                    body = t[1:]
                elif header and len(t[0]) == len(header):
                    body = t
                else:
                    continue
                for r in body:
                    if _header_score(r) >= 2 and r == header:
                        continue  # repeated header
                    out_rows.append(r)
            txt = page.extract_text() or ""
            text_lines += [clean(x) for x in txt.splitlines() if clean(x)]

    name = path.stem
    if header and out_rows:
        rows = [(name, 0, header)] + [(name, i, r) for i, r in enumerate(out_rows, start=1)]
        return name, rows
    if lines_as_companies:
        rows = [(name, 0, ["Company"])]
        rows += [(name, i, [ln]) for i, ln in enumerate(text_lines, start=1)
                 if len(ln) >= 3 and not re.match(r"^(page|booth|\d+$)", ln.lower())]
        return name, rows
    raise PdfNoTableError(text_lines)


class PdfNoTableError(ValueError):
    def __init__(self, lines):
        super().__init__(
            "No table with recognizable column headers was found in the PDF. "
            "Options: (1) tick 'PDF is a plain list of company names' if it is an exhibitor "
            "list, or (2) open the *_pdftext.txt file written next to the PDF, paste it into "
            "Excel with headers, and run the xlsx instead.")
        self.lines = lines


def _header_score(cells) -> int:
    seen = set()
    for c in cells:
        k = hkey(c)
        f = ALIAS_LOOKUP.get(k)
        if not f and WIDE_CONTACT_RE.match(k):
            f = "wide"
        if f:
            seen.add(f)
    return len(seen)


# ---------------------------------------------------------------------------
# Header detection + mapping
# ---------------------------------------------------------------------------

def find_header(rows) -> int:
    best_i, best = 0, -1
    for i, (_, _, cells) in enumerate(rows[:20]):
        sc = _header_score(cells)
        if sc > best:
            best_i, best = i, sc
    if best < 1:
        raise ValueError("Could not find a header row with known column names "
                         "(e.g. Company Name, First Name, Email).")
    return best_i


def map_columns(header) -> tuple[dict, dict]:
    """Return (field -> col index, wide contact slots {n: {field: idx}})."""
    cols, wide = {}, {}
    keys = [hkey(h) for h in header]
    for idx, k in enumerate(keys):
        m = WIDE_CONTACT_RE.match(k)
        if m:
            wide.setdefault(int(m.group(1)), {})[WIDE_MAP[m.group(2)]] = idx
            continue
        f = ALIAS_LOOKUP.get(k)
        if f and f not in cols:
            cols[f] = idx
    # "Name" only means a person when there is also a company column
    if "full_name" in cols and "company" not in cols and keys[cols["full_name"]] == "name":
        cols["company"] = cols.pop("full_name")
    # A bare "Phone" is the company phone unless the sheet is contact-only
    if "phone_generic" in cols:
        idx = cols.pop("phone_generic")
        has_contact_cols = any(f in cols for f in ("first", "last", "email", "full_name")) or wide
        if has_contact_cols and "office_phone" not in cols and "company" not in cols:
            cols["office_phone"] = idx
        elif "company_phone" not in cols:
            cols["company_phone"] = idx
    return cols, wide


def _get(cells, idx):
    if idx is None or idx >= len(cells):
        return ""
    return clean(cells[idx])


def load_rows(path, sheet: str | None = None, default_entity: str = "",
              pdf_lines_as_companies: bool = False) -> tuple[str, list[InputRow], list[str]]:
    """Read any supported file and return (sheet_name, rows, warnings)."""
    path = Path(path)
    ext = path.suffix.lower()
    warnings: list[str] = []
    if ext in {".xlsx", ".xlsm"}:
        sheet_name, raw = read_xlsx(path, sheet)
    elif ext in {".csv", ".txt"}:
        sheet_name, raw = read_csv(path)
    elif ext == ".pdf":
        try:
            sheet_name, raw = read_pdf(path, pdf_lines_as_companies)
        except PdfNoTableError as err:
            txt = path.with_name(path.stem + "_pdftext.txt")
            txt.write_text("\n".join(err.lines), encoding="utf-8")
            raise
        _write_pdf_extract(path, raw)
        warnings.append(f"PDF tables extracted to {path.stem}_extracted.xlsx - "
                        "spot-check it against the PDF.")
    elif ext == ".xls":
        raise ValueError("Old .xls format: open it in Excel and Save As .xlsx first.")
    else:
        raise ValueError(f"Unsupported file type: {ext}")

    hi = find_header(raw)
    header = raw[hi][2]
    cols, wide = map_columns(header)
    mapped = sorted(set(cols) | {f"contact{n}" for n in wide})
    warnings.append(f"Columns recognized: {', '.join(mapped)}")
    if "company" not in cols and "company_id" not in cols:
        warnings.append("No company column found - only contact checks will run.")

    rows: list[InputRow] = []
    for _, rno, cells in raw[hi + 1:]:
        if not any(clean(c) for c in cells):
            continue
        base = _base_row(cells, cols, sheet_name, rno, default_entity)
        if base is None:
            continue
        if wide:
            made = False
            for n in sorted(wide):
                w = wide[n]
                r = _copy_company(base)
                r.contact_slot = n
                r.first = fix_case(_get(cells, w.get("first")), True)
                r.last = fix_case(_get(cells, w.get("last")), True)
                r.title = _get(cells, w.get("title"))
                r.email = email_norm(_get(cells, w.get("email")))
                r.office_phone = _get(cells, w.get("office_phone"))
                r.mobile = _get(cells, w.get("mobile"))
                r.contact_type = _get(cells, w.get("contact_type")) or base.contact_type
                if r.has_contact:
                    rows.append(r)
                    made = True
            if not made and base.company:
                rows.append(base)
        else:
            if base.company or base.has_contact or base.company_id:
                rows.append(base)
    return sheet_name, rows, warnings


def _copy_company(b: InputRow) -> InputRow:
    r = InputRow(row_no=b.row_no, sheet=b.sheet)
    for f in ("entity", "company", "address1", "address2", "city", "state", "zip", "country",
              "company_phone", "website", "industry", "source", "owner", "tags", "company_id",
              "international", "contact_type"):
        setattr(r, f, getattr(b, f))
    r.notes = list(b.notes)
    return r


def _base_row(cells, cols, sheet, rno, default_entity) -> InputRow | None:
    g = lambda f: _get(cells, cols.get(f))  # noqa: E731
    r = InputRow(row_no=rno, sheet=sheet)
    r.entity = normalize_entity(g("entity")) or default_entity
    r.company = fix_case(g("company"))
    a1, a2, city, st, zp = g("address1"), g("address2"), g("city"), g("state"), g("zip")
    full = g("address_full")
    if full and not (a1 and city):
        parts = split_address(full)
        a1, a2 = a1 or parts["street"], a2 or parts["street2"]
        city, st, zp = city or parts["city"], st or parts["state"], zp or parts["zip"]
    r.address1, r.address2 = a1, a2.strip()
    r.city = fix_case(city)
    code, intl = state_code(st)
    r.state = code
    r.zip = zip5(zp)
    r.country = g("country")
    r.international = intl or is_international_country(r.country)
    if r.zip and not r.zip.isdigit() and not r.international:
        r.international = bool(re.match(r"^[A-Za-z]\d[A-Za-z]", r.zip))
    r.company_phone = g("company_phone")
    r.website = g("website")
    r.industry, r.source, r.owner, r.tags = g("industry"), g("source"), g("owner"), g("tags")
    cid = g("company_id")
    if cid:
        if re.fullmatch(r"\d+", cid):
            r.company_id = cid
        else:
            r.notes.append(f"CompanyID column not a single ID: '{cid}'")
    r.first = fix_case(g("first"), True)
    r.last = fix_case(g("last"), True)
    full_name = g("full_name")
    if full_name and not (r.first or r.last):
        r.first, r.last = _split_person(full_name)
    r.title = g("title")
    r.email = email_norm(g("email"))
    r.office_phone = g("office_phone")
    r.mobile = g("mobile")
    r.contact_type = g("contact_type")
    if r.company and r.company.lower() in {"company", "companyname", "company name"}:
        return None  # repeated header row
    return r


def _split_person(name: str) -> tuple[str, str]:
    s = re.sub(r"\b(mr|mrs|ms|dr|miss)\.?\s+", "", clean(name), flags=re.I)
    s = re.sub(r",?\s+(jr|sr|ii|iii|iv|pe|phd|rcdd|cpp|psp)\.?$", "", s, flags=re.I)
    if "," in s:  # "Last, First"
        last, first = [p.strip() for p in s.split(",", 1)]
    else:
        parts = s.split()
        if len(parts) == 1:
            return "", fix_case(parts[0], True)
        first, last = parts[0], parts[-1]
    return fix_case(first, True), fix_case(last, True)


def _write_pdf_extract(pdf_path: Path, raw) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Extracted"
    for _, _, cells in raw:
        ws.append(list(cells))
    out = pdf_path.with_name(pdf_path.stem + "_extracted.xlsx")
    try:
        wb.save(out)
    except PermissionError:
        pass  # open in Excel - not fatal


def phone_key(value) -> str:
    return phone_digits(value)


__all__ = ["InputRow", "load_rows", "list_sheets", "phone_dash", "phone_key"]
