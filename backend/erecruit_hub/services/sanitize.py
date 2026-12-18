"""Sanitize: turn any company/contact spreadsheet into the exact templates the loaders read.

Not a job tool: the Sanitize page calls these functions directly through /api/sanitize/*, because the
user works through it step by step (map columns -> preview -> download). Nothing here writes to Erecruit;
the only Erecruit call is the optional QuickSearch lookup of which companies already exist.

The flow:
  1. analyze(): find the header row, sample each column and suggest what each column means (a FIELD).
  2. the user confirms or changes that mapping on the page.
  3. clean_rows(): read every row through the mapping into a Record, cleaning as it goes (split full names and
     one-line addresses, state codes, 5-digit zips, phones, emails, owner names) and noting problems.
  4. branches() + offices(): optional but expected. QuickSearch each company once, then match each office
     (company + the contact's office city and state) to a branch record in the same city. One exact match
     is picked; several, or a Do Not Service one, wait for a person; none means a new branch.
  5. build(): route each record. A row with a CompanyID (from the sheet or its office's branch) goes to
     "Add contacts to companies"; new branches go to "Load new companies", one block per office with the
     company columns only on its first row. Each output has exactly its template's headers.

Why mapping is a separate, confirmed step: guessing is where the Dell Violette mistake came from (a
"Name" column read as the company). The page shows every guess next to sample values before anything is
built, and the output always goes through the tool's own dry run, never straight to a live load.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .. import lookups
from ..tables import cell_str, header_key, read_table, write_xlsx
from ..templates import TEMPLATES
from . import precheck as pc
from .dupecheck.normalize import clean, email_norm, fix_case, phone_dash, phone_digits, split_address, \
    state_code, zip5

# Tools the Sanitize page can prepare a file for. The page lists the others as "not yet".
SUPPORTED_TOOLS = ["load-companies", "load-contacts"]

# What a column can mean: key -> (label, group). The page shows these in the mapping dropdowns.
FIELDS: dict[str, tuple[str, str]] = {
    "company": ("Company name", "Company"),
    "company_id": ("Erecruit Company ID", "Company"),
    "company_phone": ("Company main phone", "Company"),
    "website": ("Company website", "Company"),
    "address_full": ("Full address (one cell, will be split)", "Company"),
    "address1": ("Address line 1", "Company"),
    "address2": ("Address line 2 / suite", "Company"),
    "city": ("City", "Company"),
    "state": ("State", "Company"),
    "zip": ("Zip code", "Company"),
    "city_state": ("City, State (used if there is no address)", "Company"),
    "owner": ("Owner", "Both"),
    "full_name": ("Contact full name (will be split)", "Contact"),
    "first": ("Contact first name", "Contact"),
    "last": ("Contact last name", "Contact"),
    "title": ("Contact title / role", "Contact"),
    "email": ("Contact email", "Contact"),
    "work_phone": ("Contact work / direct phone", "Contact"),
    "mobile": ("Contact mobile phone", "Contact"),
    "contact_type": ("Contact type", "Contact"),
    "tags": ("Contact tags", "Contact"),
}

# Exact header matches (after tables.header_key). Checked before the keyword rules below.
ALIASES: dict[str, str] = {}
for _field, _names in {
    "company": ["companyname", "company", "organization", "organizationname", "account", "accountname",
                "employer", "exhibitor", "businessname", "firm", "contractor", "target", "targetcompany",
                "prospect", "prospectcompany", "customer", "client"],
    "company_id": ["companyid", "erecruitcompanyid", "existingcompanyid"],
    "company_phone": ["phone", "companyphone", "mainphone", "hqphone", "companymainphone", "officeormainline",
                      "mainline", "officephone", "telephone", "phonenumber"],
    "website": ["website", "companywebsite", "url", "web", "domain", "websiteurl", "homepage"],
    "address_full": ["address", "officeaddress", "fulladdress", "companyaddress", "mailingaddress"],
    "address1": ["addressline1", "address1", "street", "streetaddress", "street1"],
    "address2": ["addressline2", "address2", "suite", "street2"],
    "city": ["city", "companycity"],
    "state": ["state", "st", "stateprovince", "companystate", "province", "statecode"],
    "zip": ["zip", "zipcode", "postalcode", "postal", "companyzip", "companyzipcode"],
    "city_state": ["location", "citystate", "metro", "region"],
    "owner": ["owner", "companyandcontactowner", "accountowner", "recruiter", "salesrep", "assignedto",
              "companyowner", "contactowner", "ownername"],
    "full_name": ["fullname", "contactname", "contact", "name", "attendee", "attendeename", "person"],
    "first": ["firstname", "first", "fname", "contactfirstname", "givenname"],
    "last": ["lastname", "last", "lname", "contactlastname", "surname", "familyname"],
    "title": ["title", "jobtitle", "contacttitle", "position", "role"],
    "email": ["email", "emailaddress", "workemail", "businessemail", "contactemail", "email1"],
    "work_phone": ["workphone", "directphone", "businessdirect", "directdial", "contactphone",
                   "contactworkphone", "businessphone", "direct"],
    "mobile": ["mobile", "mobilephone", "cell", "cellphone", "contactmobilephone", "mobilenumber"],
    "contact_type": ["contacttype", "type"],
    "tags": ["tags", "tag"],
}.items():
    for _n in _names:
        ALIASES[_n] = _field

# Keyword rules for headers no alias matches ("Mobile (ZoomInfo)", "Business email 2"...): first hit wins.
KEYWORDS: list[tuple[str, str]] = [
    ("email", "email"), ("mobile", "mobile"), ("cell", "mobile"), ("direct", "work_phone"),
    ("mainline", "company_phone"), ("website", "website"), ("companyid", "company_id"),
    ("address", "address_full"), ("zip", "zip"), ("postal", "zip"), ("owner", "owner"),
    ("firstname", "first"), ("lastname", "last"), ("title", "title"), ("role", "title"),
]


def suggest_mapping(headers: list[str]) -> dict[str, str]:
    """Header -> FIELD key ('' = ignore). Each field goes to one column only: the leftmost match."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    keys = {h: header_key(h) for h in headers}
    for h in headers:
        k = keys[h]
        f = ALIASES.get(k) or next((f for kw, f in KEYWORDS if kw in k), "")
        if f and f not in taken:
            out[h] = f
            taken.add(f)
        else:
            out[h] = ""
    # A bare "Name" is a person when another column holds the company, and the company otherwise.
    name_col = next((h for h in headers if keys[h] == "name" and out[h] == "full_name"), None)
    if name_col and "company" not in taken and not ({"first", "last"} & taken):
        out[name_col] = "company"
    taken = set(out.values())
    # A bare "Phone" is the contact's phone on a sheet of people with no other contact phone.
    phone_col = next((h for h in headers if keys[h] == "phone" and out[h] == "company_phone"), None)
    if phone_col and "work_phone" not in taken and ({"full_name", "first", "last"} & taken) \
            and "company" not in taken:
        out[phone_col] = "work_phone"
    return out


def analyze(path: Path, sheet: str | None = None) -> dict:
    """What the page needs for step 2: headers, sample values and the suggested mapping."""
    t = read_table(path, sheet)
    samples = {}
    for h in t.headers:
        vals = [cell_str(r.get(h)) for r in t.rows]
        filled = [v for v in vals if v]
        samples[h] = {"values": list(dict.fromkeys(filled))[:4], "filled": len(filled)}
    return {"sheet": t.sheet, "headers": t.headers, "row_count": len(t.rows),
            "header_row": (t.row_numbers[0] - 1) if t.row_numbers else 1,
            "samples": samples, "mapping": suggest_mapping(t.headers),
            "fields": [{"key": k, "label": lab, "group": g} for k, (lab, g) in FIELDS.items()]}


# ------------------------------------------------------------------ cleaning
@dataclass
class Record:
    """One source row after mapping and cleaning."""
    row: int
    company: str = ""
    company_id: str = ""
    company_phone: str = ""
    website: str = ""
    address1: str = ""
    address2: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""
    owner: str = ""
    first: str = ""
    last: str = ""
    title: str = ""
    email: str = ""
    work_phone: str = ""
    mobile: str = ""
    contact_type: str = ""
    tags: str = ""
    issues: dict[str, str] = field(default_factory=dict)   # field -> problem, shown on the cell

    @property
    def has_contact(self) -> bool:
        return bool(self.first or self.last)

    @property
    def company_key(self) -> str:
        return pc.norm_company(self.company)


GENERIC_EMAIL = {"info", "sales", "contact", "contactus", "office", "admin", "hello", "support", "marketing", "hr",
                 "jobs", "careers", "mail", "inquiries", "enquiries", "team", "accounting", "billing", "service",
                 "help", "webmaster", "noreply", "no-reply", "estimating", "bids", "dispatch", "general"}

# Contact type from the title, in this order (the first rule that matches wins). From the Sales Ops rules:
# leaders are Decision Makers, field leads Field Supervisors, recruiters Human Resources, the rest Influencers.
TYPE_RULES = [
    (re.compile(r"\b(vp|svp|evp|vice president|director|president|executive|leader|chief|ceo|coo|cfo|cto)\b", re.I),
     "Decision Maker"),
    (re.compile(r"\b(foreman|superintendent)\b", re.I), "Field Supervisor"),
    (re.compile(r"(recruit|talent)", re.I), "Human Resources"),
]


def contact_type_for(title: str) -> str:
    return next((t for rx, t in TYPE_RULES if rx.search(title)), "Influencer")


def split_name(full: str) -> tuple[str, str]:
    """'Tupac Antonio Quintanilla' -> ('Tupac', 'Antonio Quintanilla'): split on the first space, so a middle
    name stays with the last name rather than being lost. 'Doe, Jane' -> ('Jane', 'Doe'). Titles (Mr, Dr) and
    suffixes (Jr, PE, PhD) are dropped. A single word is returned as the last name."""
    s = re.sub(r"\b(mr|mrs|ms|dr|miss)\.?\s+", "", clean(full), flags=re.I)
    s = re.sub(r",?\s+(jr|sr|ii|iii|iv|pe|phd|rcdd|cpp|psp)\.?$", "", s, flags=re.I)
    if "," in s:
        last, first = (p.strip() for p in s.split(",", 1))
    else:
        first, _, last = s.partition(" ")
        if not last:
            first, last = "", first
    return fix_case(first, True), fix_case(last.strip(), True)


def _phone(rec: Record, f: str, raw: str) -> str:
    """Phones come out as 212-555-0100. Extensions are dropped ('214-357-5697 ext. 10449' -> 214-357-5697)."""
    if not raw:
        return ""
    if not phone_digits(raw):
        rec.issues[f] = f"'{raw}' is not a 10-digit phone number"
        return raw
    return phone_dash(raw)


def clean_rows(path: Path, sheet: str | None, mapping: dict[str, str], default_owner: str = "") -> list[Record]:
    """Read every row through the mapping. Rows with nothing mapped in them are skipped."""
    t = read_table(path, sheet)
    unknown = sorted(set(mapping.values()) - set(FIELDS) - {""})
    if unknown:
        raise ValueError(f"Unknown field(s) in the mapping: {unknown}")
    by_field: dict[str, str] = {}
    for h, f in mapping.items():
        if f and h in t.headers and f not in by_field:
            by_field[f] = h
    if not by_field:
        raise ValueError("No column is mapped to anything. Choose what at least one column holds.")
    owners = lookups.owners()
    out: list[Record] = []
    for row_no, r in zip(t.row_numbers, t.rows):
        g = {f: _clean_text(r.get(h)) for f, h in by_field.items()}
        if not any(g.values()):
            continue
        rec = Record(row_no)
        rec.company = g.get("company", "").replace("&amp;", "&")
        if g.get("company_id"):
            cid = re.sub(r"^#", "", g["company_id"].removesuffix(".0"))
            if cid.isdigit():
                rec.company_id = cid
            else:
                rec.issues["company_id"] = f"'{g['company_id']}' is not a Company ID"
        rec.website = g.get("website", "")
        rec.company_phone = _phone(rec, "company_phone", g.get("company_phone", ""))
        # Address: separate columns win; a one-line address fills what they leave blank. A one-line address
        # with no street ("Conyers, GA (street address not published)") is flagged, never guessed at.
        a1, a2, city, st, zp = (g.get(k, "") for k in ("address1", "address2", "city", "state", "zip"))
        if g.get("address_full"):
            full = g["address_full"]
            parts = split_address(re.sub(r"\s*\(.*?\)\s*", " ", full).strip())
            street = parts["street"] if parts["city"] else ""
            if not parts["city"]:
                only_town = re.match(r"^[^,(\d]+,\s*[A-Za-z]{2}\b", full)
                rec.issues["address1"] = (f"No street address in '{full}'" if only_town else
                                          f"Couldn't split '{full}' into street / city / state / zip")
            elif not re.search(r"\d", street) and not re.match(r"p\.?\s*o\.?\s*box", street, re.I):
                rec.issues["address1"] = f"No street address in '{full}'"
                street, parts["street2"] = "", ""
            a1, a2 = a1 or street, a2 or parts["street2"]
            city, st, zp = city or parts["city"], st or parts["state"], zp or parts["zip"]
            if not parts["city"]:                      # "Conyers, GA (...)": still worth its city and state
                m = re.match(r"^([^,(]+),\s*([A-Za-z]{2})\b", full)
                if m:
                    city, st = city or m.group(1).strip(), st or m.group(2)
        if g.get("city_state") and not (city and st):
            m = re.match(r"^(.*?),\s*([A-Za-z .]+)$", g["city_state"])
            if m and state_code(m.group(2))[0] and not state_code(m.group(2))[1]:
                city = city or m.group(1).split("/")[-1].strip()
                st = st or m.group(2)
        rec.address1, rec.address2, rec.city = a1, a2, fix_case(city)
        if st:
            code, intl = state_code(st)
            rec.state = code
            if intl or lookups.state_id(code) is None:
                rec.issues["state"] = f"'{st}' is not a US state"
        rec.zip = zip5(zp)
        if rec.zip and not re.fullmatch(r"\d{5}", rec.zip):
            rec.issues["zip"] = f"'{zp}' is not a US zip code"
        rec.owner = g.get("owner", "") or default_owner
        if rec.owner and owners.resolve(rec.owner) is None:
            rec.issues["owner"] = f"'{rec.owner}' is not in the owner table, so no owner will be set"
        # Contact: separate first/last columns win over a full-name column.
        rec.first, rec.last = fix_case(g.get("first", ""), True), fix_case(g.get("last", ""), True)
        if g.get("full_name") and not (rec.first or rec.last):
            rec.first, rec.last = split_name(g["full_name"])
            if not rec.first:
                rec.issues["first"] = f"Only one name in '{g['full_name']}'"
        rec.title = g.get("title", "")
        if g.get("email"):
            rec.email = email_norm(g["email"])
            if not rec.email:
                rec.issues["email"] = f"'{g['email']}' is not an email address"
            elif rec.email.split("@")[0] in GENERIC_EMAIL:
                rec.issues["email"] = f"Generic address '{rec.email}' left out"
                rec.email = ""
        # Work phone: the direct line, or else the office / main line.
        rec.work_phone = _phone(rec, "work_phone", g.get("work_phone", "") or g.get("company_phone", ""))
        rec.mobile = _phone(rec, "mobile", g.get("mobile", ""))
        rec.contact_type, rec.tags = g.get("contact_type", ""), g.get("tags", "")
        if rec.has_contact and not rec.contact_type:
            rec.contact_type = contact_type_for(rec.title)
        out.append(rec)
    return out


def _clean_text(v) -> str:
    return clean(cell_str(v))


# ------------------------------------------------------------------ branch lookup
def office_key(r: Record) -> str:
    """One office of one company: the unit a branch is matched (or created) for."""
    return f"{r.company_key}|{r.city.lower()}|{r.state}"


def branches(records: list[Record], environment: str, entity: str,
             search_names: dict[str, str] | None = None) -> dict[str, dict]:
    """QuickSearch every company on the list once and keep each Erecruit company record it finds. Read-only.

    Returns {company_key: {company, search, entity, hits: [{id, name, entity, city, state, status, owner}],
    error}}. `search_names` replaces the search term for a company (the "search again" box: DPR ->
    DPR Construction). Hits are every record whose name matches, in all entities; build() picks the branch.
    """
    from ..clients.quicksearch import quicksearch
    search_names = search_names or {}
    firsts: dict[str, Record] = {}
    for r in records:
        if r.company and not r.company_id:
            firsts.setdefault(r.company_key, r)
    qs = quicksearch(environment)

    def one(item: tuple[str, Record]) -> tuple[str, dict]:
        k, r = item
        term = (search_names.get(k) or r.company).strip()
        terms = pc.company_terms(term)
        hits, error = {}, ""
        for t in terms:
            try:
                found = qs.search(t, pc.ALL_ENTITIES)
            except Exception as e:  # noqa: BLE001
                error = f"search '{t}' failed: {str(e)[-80:]}"
                continue
            for h in found:
                if h.about == "Company" and max(pc.company_match(x, h.name) for x in terms):
                    city, st = h.city_state
                    hits[(h.entity, h.ref)] = {"id": h.ref, "name": h.name, "entity": h.entity, "city": city,
                                               "state": st, "status": h.status, "owner": h.owner}
        return k, {"company": r.company, "search": term, "entity": entity, "error": error,
                   "hits": sorted(hits.values(), key=lambda h: (h["entity"] != entity, h["state"], h["city"]))}

    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(pool.map(one, firsts.items()))


def same_city(a: str, b: str) -> bool:
    """City names compared loosely, for spelling only: 'St. Petersburg' = 'Saint Petersburg' = 'St.Petersburg',
    'Salt Lake City' = 'Salt Lake'. Different cities in one metro (Raleigh / Durham) never match."""
    def norm(c: str) -> str:
        c = re.sub(r"\bsaint\b", "st", (c or "").lower())
        c = re.sub(r"[^a-z0-9]", "", c)
        return c.removesuffix("city") or c
    return bool(norm(a)) and norm(a) == norm(b)


def _dns(h: dict) -> bool:
    return "do not service" in (h.get("status") or "").lower()


def offices(records: list[Record], found: dict[str, dict], decisions: dict[str, str]) -> list[dict]:
    """One entry per office (company + city + state) of a company that was looked up.

    decision: a Company ID (load the contacts onto that branch), "new" (create a new branch), or "" (a
    person has to choose: several branches in that city, or a Do Not Service one). The automatic choice
    is an exact city match in the entity being loaded; nearby cities are only offered, never picked.
    """
    out: dict[str, dict] = {}
    for r in records:
        if r.company_id or r.company_key not in found:
            continue
        k = office_key(r)
        if k in out:
            out[k]["rows"].append(r.row)
            continue
        data = found[r.company_key]
        mine = [h for h in data["hits"] if h["entity"] == data["entity"]]
        here = [h for h in mine if h["state"] == r.state and same_city(h["city"], r.city)]
        if len(here) == 1 and not _dns(here[0]):
            auto, why = here[0]["id"], f"Branch in {r.city}"
        elif here:
            auto, why = "", (f"{len(here)} records in {r.city}: choose one" if len(here) > 1
                             else f"The {r.city} branch is Do Not Service: confirm")
        elif mine:
            auto, why = "new", f"No branch in {r.city or 'this city'}; {len(mine)} other record(s)"
        else:
            auto, why = "new", "Not found in Erecruit" + (" (try another name)" if not data["hits"] else "")
        choices = [h for h in mine if h["state"] == r.state] or mine
        out[k] = {"key": k, "company": r.company, "company_key": r.company_key, "city": r.city, "state": r.state,
                  "rows": [r.row], "auto": auto, "reason": why, "decision": decisions.get(k, auto),
                  "candidates": sorted(choices, key=lambda h: (not same_city(h["city"], r.city), h["city"])),
                  "other_entities": [h for h in data["hits"] if h["entity"] != data["entity"]][:5]}
    return list(out.values())


# ------------------------------------------------------------------ building the outputs
@dataclass
class Output:
    tool: str
    columns: list[str]
    rows: list[dict] = field(default_factory=list)
    sources: list[list[int]] = field(default_factory=list)       # source rows behind each output row
    cell_issues: list[dict[str, str]] = field(default_factory=list)  # per output row: column -> problem

    def add(self, row: dict, sources: list[int], issues: dict[str, str]) -> None:
        self.rows.append({c: row.get(c, "") for c in self.columns})
        self.sources.append(sources)
        self.cell_issues.append(issues)


# Record field -> template column, per output. Used to put a record's problems on the right cell.
COMPANY_COLS = {"company": "CompanyName", "company_phone": "Phone", "website": "Website",
                "address1": "AddressLine1", "address2": "AddressLine2", "city": "City", "state": "State",
                "zip": "PostalCode", "owner": "Company and Contact Owner"}
CONTACT_COLS = {"first": "Contact First Name", "last": "Contact Last Name", "title": "Contact Title",
                "work_phone": "Contact Work Phone", "mobile": "Contact Mobile Phone", "email": "Contact Email",
                "contact_type": "Contact Type"}
SLOT_COLS = {"first": "First Name", "last": "Last Name", "title": "Title", "work_phone": "Phone",
             "mobile": "Mobile Phone", "email": "Email", "contact_type": "Type"}
REQUIRED_COMPANY = ("address1", "city", "state", "zip")


def _dedupe(records: list[Record], notes: list[dict]) -> list[Record]:
    """Drop repeated contacts within the list: same email, or same name at the same company."""
    seen: dict[tuple, int] = {}
    out = []
    for r in records:
        keys = [("email", r.email)] if r.email else []
        if r.has_contact:
            keys.append(("name", pc.norm_person(f"{r.first} {r.last}"), r.company_key or r.company_id))
        dup = next((seen[k] for k in keys if k in seen), None)
        if dup is not None:
            notes.append({"rows": [r.row], "message": f"{r.first} {r.last} is already on row {dup}; left out."})
            continue
        for k in keys:
            seen[k] = r.row
        out.append(r)
    return out


def build(records: list[Record], found: dict[str, dict] | None = None,
          decisions: dict[str, str] | None = None) -> tuple[dict[str, Output], list[dict], list[dict]]:
    """Route and lay out the records. Returns ({tool: Output}, notes, offices).

    found is the branch lookup (branches()); decisions the person's choice per office. A row goes to
    "Add contacts to companies" when it has a Company ID (from the sheet, or its office's branch) and to
    "Load new companies" when its office is a new branch (one company block per office). Rows whose office
    still needs a decision are held out of both files. notes are problems not tied to one cell.
    """
    found, decisions = found or {}, decisions or {}
    notes: list[dict] = []
    records = _dedupe(records, notes)
    office_list = offices(records, found, decisions)
    by_office = {o["key"]: o for o in office_list}
    new_groups: dict[tuple, list[Record]] = {}
    old_groups: dict[str, list[Record]] = {}
    names: dict[str, str] = {}
    held: list[int] = []
    for r in records:
        o = by_office.get(office_key(r)) if not r.company_id else None
        cid = r.company_id or (o["decision"] if o and o["decision"] not in ("", "new") else "")
        if cid:
            old_groups.setdefault(cid, []).append(r)
            hit = next((h for h in (o or {}).get("candidates", []) if h["id"] == cid), None)
            names.setdefault(cid, hit["name"] if hit else r.company)
        elif o and not o["decision"]:
            held.append(r.row)
        elif r.company:
            # One new company per office: two contacts at one office share a branch, two offices get two.
            new_groups.setdefault((r.company_key, r.city.lower(), r.state, r.address1.lower()), []).append(r)
        else:
            notes.append({"rows": [r.row], "message": "Left out: no company name or Company ID on this row."})
    if held:
        notes.append({"rows": held, "message": "Held: their office needs a branch decision (step 4)."})
    if not found and any(r.company and not r.company_id for r in records):
        notes.append({"rows": [], "message": "Branches not checked against Erecruit yet: every office is treated "
                                             "as a new company. Run the check in step 4 before loading."})

    outputs: dict[str, Output] = {}
    if new_groups:
        outputs["load-companies"] = _companies(new_groups, found)
    if old_groups:
        outputs["load-contacts"] = _contacts(old_groups, names, notes)
    return outputs, notes, office_list


def _first(recs: list[Record], f: str) -> str:
    return next((getattr(r, f) for r in recs if getattr(r, f)), "")


def _companies(groups: dict[tuple, list[Record]], found: dict[str, dict]) -> Output:
    out = Output("load-companies", [c.header for c in TEMPLATES["load-companies"]])
    for recs in groups.values():
        # Company columns: the first non-blank value in the group, so a blank on row 1 doesn't lose row 3's.
        co = {col: _first(recs, f) for f, col in COMPANY_COLS.items()}
        co_issues = {COMPANY_COLS[f]: m for r in recs for f, m in r.issues.items() if f in COMPANY_COLS}
        # A new branch of a company already in Erecruit takes the name Erecruit uses for it
        # ("Comfort Systems" -> "Comfort Systems USA") and is marked, so the loader's own precheck
        # doesn't hold it for having the same name as another branch.
        data = found.get(recs[0].company_key)
        mine = [h["name"] for h in (data or {}).get("hits", []) if h["entity"] == data["entity"]]
        if mine:
            usual = max(set(mine), key=mine.count)
            if usual != co["CompanyName"]:
                co_issues["CompanyName"] = f"Named as in Erecruit; the sheet says '{co['CompanyName']}'"
                co["CompanyName"] = usual
            co["New Branch"] = "Yes"
        for f in REQUIRED_COMPANY:
            if not co[COMPANY_COLS[f]]:
                co_issues.setdefault(COMPANY_COLS[f], "Required by the template, and blank")
        contacts = [r for r in recs if r.has_contact]
        if not contacts:
            out.add(co, [r.row for r in recs], co_issues)
            continue
        for i, r in enumerate(contacts):
            row = dict(co) if i == 0 else {}
            row.update({col: getattr(r, f) for f, col in CONTACT_COLS.items()})
            issues = dict(co_issues) if i == 0 else {}
            issues.update({CONTACT_COLS[f]: m for f, m in r.issues.items() if f in CONTACT_COLS})
            if i and r.owner and r.owner != co["Company and Contact Owner"]:
                row["Company and Contact Owner"] = r.owner      # a contact row's own owner is kept
            out.add(row, [r.row] if i else [x.row for x in recs if not x.has_contact] + [r.row], issues)
    return out


def _contacts(groups: dict[str, list[Record]], names: dict[str, str], notes: list[dict]) -> Output:
    out = Output("load-contacts", [c.header for c in TEMPLATES["load-contacts"]])
    for cid, recs in groups.items():
        people = [r for r in recs if r.has_contact]
        skipped = [r.row for r in recs if not r.has_contact]
        if skipped:
            notes.append({"rows": skipped, "message": f"{names.get(cid) or cid}: the branch is already in "
                                                      f"Erecruit (#{cid}) and these rows have no contact, so "
                                                      f"there is nothing to add."})
        # One template row holds 3 contacts sharing one owner and one set of tags.
        by_share: dict[tuple, list[Record]] = {}
        for r in people:
            by_share.setdefault((r.owner, r.tags), []).append(r)
        for (owner, tags), rs in by_share.items():
            for i in range(0, len(rs), 3):
                row = {"CompanyID": cid, "Company Name": names.get(cid, ""),
                       "Company and Contact Owner": owner, "Tags": tags}
                issues: dict[str, str] = {}
                for n, r in enumerate(rs[i:i + 3], start=1):
                    for f, suffix in SLOT_COLS.items():
                        row[f"Contact {n} {suffix}"] = getattr(r, f)
                    issues.update({f"Contact {n} {SLOT_COLS[f]}": m for f, m in r.issues.items() if f in SLOT_COLS})
                    if "owner" in r.issues:
                        issues["Company and Contact Owner"] = r.issues["owner"]
                out.add(row, [r.row for r in rs[i:i + 3]], issues)
    return out


def write_output(output: Output, notes: list[dict], path: Path) -> Path:
    """The cleaned template. "Template" comes first, so the tools read it; "Problems" is for people."""
    problems = [{"Output row": i + 2, "Source rows": ", ".join(map(str, output.sources[i])), "Column": col,
                 "Problem": msg} for i, iss in enumerate(output.cell_issues) for col, msg in iss.items()]
    problems += [{"Output row": "", "Source rows": ", ".join(map(str, n["rows"])), "Column": "",
                  "Problem": n["message"]} for n in notes]
    sheets = [("Template", output.columns, output.rows)]
    if problems:
        sheets.append(("Problems", ["Output row", "Source rows", "Column", "Problem"], problems))
    return write_xlsx(path, sheets)
