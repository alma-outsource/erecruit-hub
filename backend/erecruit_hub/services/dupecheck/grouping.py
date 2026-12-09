"""Group input rows: the same company on several rows is checked once; each contact row is one contact."""
from __future__ import annotations

from dataclasses import dataclass, field

from .inputs import InputRow
from .normalize import compact


@dataclass
class CompanyIn:
    key: str
    entity: str
    name: str
    address1: str
    address2: str
    city: str
    state: str
    zip: str
    phone: str
    website: str
    industry: str
    source: str
    owner: str
    tags: str
    company_id: str
    international: bool
    rows: list = field(default_factory=list)
    notes: list = field(default_factory=list)


@dataclass
class ContactIn:
    key: str
    row: InputRow
    company_key: str | None


def group_inputs(rows: list[InputRow]) -> tuple[list[CompanyIn], list[ContactIn]]:
    companies: dict[tuple, CompanyIn] = {}
    contacts: list[ContactIn] = []
    for r in rows:
        ckey = None
        if r.company or r.company_id:
            k = (r.entity, compact(r.company), r.state, r.company_id)
            if k not in companies:
                companies[k] = CompanyIn(
                    key=f"C{len(companies) + 1}", entity=r.entity, name=r.company,
                    address1=r.address1, address2=r.address2, city=r.city, state=r.state,
                    zip=r.zip, phone=r.company_phone, website=r.website, industry=r.industry,
                    source=r.source, owner=r.owner, tags=r.tags, company_id=r.company_id,
                    international=r.international, notes=list(r.notes))
            c = companies[k]
            c.rows.append(r.row_no)
            # fill blanks from later rows of the same company
            for f_in, f_c in (("address1", "address1"), ("city", "city"), ("zip", "zip"),
                              ("company_phone", "phone"), ("website", "website")):
                if not getattr(c, f_c) and getattr(r, f_in):
                    setattr(c, f_c, getattr(r, f_in))
            ckey = c.key
        if r.has_contact:
            contacts.append(ContactIn(key=f"P{len(contacts) + 1}", row=r, company_key=ckey))
    return list(companies.values()), contacts
