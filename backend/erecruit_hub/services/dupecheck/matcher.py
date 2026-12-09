"""Group inputs, build the SQL spec, and turn candidate rows into verdicts.

Verdicts: New | Exists | Review   (read-only - nothing is written to Erecruit)
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from .config import (COMPANY_STATUS, COMPANY_TYPE, FREE_EMAIL_DOMAINS, NATIONAL_CHAINS,
                     OWNER_BY_ID, ABOUT_TYPE, entity_name)
from .inputs import InputRow
from .normalize import (clean, company_like_patterns, compact, email_domain, email_norm,
                        first_initial_match, first_names_compatible, name_similarity,
                        phone_digits, same_street, street_like_pattern)
from .sqlbuild import QuerySpec

STRONG = 0.85
MEDIUM = 0.70


# ---------------------------------------------------------------------------
# Input grouping
# ---------------------------------------------------------------------------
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


def build_spec(companies: list[CompanyIn], contacts: list[ContactIn]) -> QuerySpec:
    spec = QuerySpec()
    for c in companies:
        if c.name:
            for p in company_like_patterns(c.name):
                spec.co_name.append((c.key, p))
        if c.address1 and c.state:
            p = street_like_pattern(c.address1)
            if p:
                spec.co_addr.append((c.key, p, c.state))
        if c.company_id:
            spec.co_id.append((c.key, c.company_id))
    domains = set()
    for p in contacts:
        r = p.row
        if r.email:
            spec.ct_email.append((p.key, r.email))
            d = email_domain(r.email)
            if d and d not in FREE_EMAIL_DOMAINS:
                domains.add(d)
        for ph in {phone_digits(r.mobile), phone_digits(r.office_phone)} - {""}:
            spec.ct_phone.append((p.key, ph))
        if r.last:
            spec.ct_name.append((p.key, r.last))
    for d in sorted(domains):
        spec.ct_domain.append(("D:" + d, d))
        if d.endswith(".com"):  # catch ".co" typos on existing records
            spec.ct_domain.append(("D:" + d, d[:-1]))
    return spec


def split_spec(spec: QuerySpec, size: int) -> list[QuerySpec]:
    n = max((len(getattr(spec, f)) for f in spec.__dataclass_fields__), default=0)
    out = []
    for i in range(0, n, size):
        s = QuerySpec()
        for f in spec.__dataclass_fields__:
            getattr(s, f).extend(getattr(spec, f)[i:i + size])
        if not s.is_empty():
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# Candidate helpers
# ---------------------------------------------------------------------------

def _co_label(r: dict) -> str:
    parts = [r.get("CompanyID", ""), r.get("CompanyName", "")]
    loc = ", ".join(x for x in (r.get("City", ""), r.get("StateCode", "")) if x)
    ent = entity_name(r.get("EntityGUID"))
    s = f"{parts[0]} {parts[1]}"
    if loc:
        s += f" ({loc})"
    if ent:
        s += f" [{ent}]"
    if r.get("CoMergedTo"):
        s += f" MERGED->{r['CoMergedTo']}"
    return s


def _status(r: dict) -> str:
    try:
        return COMPANY_STATUS.get(int(r.get("CoStatusID") or -1), r.get("CoStatusID", ""))
    except ValueError:
        return r.get("CoStatusID", "")


def _ctype(r: dict) -> str:
    try:
        return COMPANY_TYPE.get(int(r.get("CoTypeID") or -1), r.get("CoTypeID", ""))
    except ValueError:
        return r.get("CoTypeID", "")


def _merged(v) -> bool:
    v = clean(v)
    return bool(v) and v not in {"0", "False", "false"}


def is_chain(name: str) -> bool:
    n = " " + " ".join(re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()) + " "
    return any(f" {c} " in n for c in NATIONAL_CHAINS)


# ---------------------------------------------------------------------------
# Company verdicts
# ---------------------------------------------------------------------------
@dataclass
class CompanyResult:
    inp: CompanyIn
    verdict: str = "New"
    matched_id: str = ""
    matched_name: str = ""
    matched_entity: str = ""
    reason: str = ""
    candidates: list = field(default_factory=list)   # dicts for Company Candidates tab
    other_states: list = field(default_factory=list)


def evaluate_companies(companies: list[CompanyIn], rows: list[dict],
                       entity_mode: str) -> dict[str, CompanyResult]:
    by_key: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        if r["Kind"] not in {"CO_NAME", "CO_ADDR", "CO_ID"} or not r.get("CompanyID"):
            continue
        d = by_key[r["InKey"]].setdefault(r["CompanyID"], dict(r, how=set()))
        d["how"].add({"CO_NAME": "name", "CO_ADDR": "address", "CO_ID": "id"}[r["Kind"]])

    results = {}
    for c in companies:
        res = CompanyResult(inp=c)
        results[c.key] = res
        want_entity = c.entity if entity_mode == "row" else ""
        cands = []
        for cid, r in by_key.get(c.key, {}).items():
            sim = name_similarity(c.name, r.get("CompanyName", "")) if c.name else 0.0
            ent = entity_name(r.get("EntityGUID"))
            st = r.get("StateCode", "").upper()
            cand = {
                "InKey": c.key, "CompanyID": cid, "CompanyName": r.get("CompanyName", ""),
                "Entity": ent, "Status": _status(r), "Type": _ctype(r),
                "Street1": r.get("Street1", ""), "City": r.get("City", ""), "State": st,
                "Zip": r.get("PostalCode", ""), "DateEntered": r.get("CoDateEntered", ""),
                "MergedTo": r.get("CoMergedTo", ""), "MatchedBy": "+".join(sorted(r["how"])),
                "NameScore": sim, "merged": _merged(r.get("CoMergedTo")),
                "same_state": bool(c.state) and st == c.state,
                "same_city": bool(c.city) and r.get("City", "").strip().lower() == c.city.lower(),
                "same_street": bool(c.address1) and same_street(c.address1, r.get("Street1", "")),
                "same_entity": (not want_entity) or ent == want_entity,
                "label": _co_label(r),
            }
            # keep the candidate list readable: weak name hits from other states are noise
            if "address" in r["how"] or "id" in r["how"] or sim >= MEDIUM or (
                    cand["same_state"] and sim >= 0.5):
                cands.append(cand)
        cands.sort(key=lambda x: (not x["same_state"], -x["NameScore"], x["merged"]))
        res.candidates = cands
        _decide_company(res, want_entity)
    return results


def _set(res: CompanyResult, verdict: str, reason: str, cand: dict | None = None):
    res.verdict, res.reason = verdict, reason
    if cand:
        res.matched_id, res.matched_name, res.matched_entity = (
            cand["CompanyID"], cand["CompanyName"], cand["Entity"])


def _decide_company(res: CompanyResult, want_entity: str) -> None:
    c = res.inp
    live = [x for x in res.candidates if not x["merged"]]
    res.other_states = [x["label"] for x in live if c.state and not x["same_state"]
                        and x["NameScore"] >= STRONG]

    # 1. Explicit CompanyID in the input
    if c.company_id:
        hit = next((x for x in res.candidates if x["CompanyID"] == c.company_id), None)
        if not hit:
            return _set(res, "Review", f"CompanyID {c.company_id} not found in Erecruit")
        if hit["merged"]:
            return _set(res, "Review", f"CompanyID {c.company_id} is merged into "
                                       f"{hit['MergedTo']}", hit)
        if not hit["same_entity"]:
            return _set(res, "Review", f"CompanyID {c.company_id} belongs to {hit['Entity']}, "
                                       f"not {want_entity}", hit)
        note = "" if not c.name or hit["NameScore"] >= MEDIUM else \
            f" (name in Erecruit is '{hit['CompanyName']}')"
        return _set(res, "Exists", f"CompanyID given and found{note}", hit)

    if c.international:
        return _set(res, "Review", "international address")
    if not c.name:
        return _set(res, "Review", "no company name")

    in_state = [x for x in live if x["same_state"] or not c.state or not x["State"]]
    strong = [x for x in in_state if x["NameScore"] >= STRONG]
    strong_ent = [x for x in strong if x["same_entity"]]
    street_ent = [x for x in in_state if x["same_street"] and x["same_entity"]
                  and x["NameScore"] >= 0.6]
    tenants = [x for x in in_state if x["same_street"] and x["NameScore"] < 0.6]
    medium = [x for x in in_state if MEDIUM <= x["NameScore"] < STRONG]

    if is_chain(c.name):
        branch = [x for x in strong_ent if x["same_street"]]
        if len({x["CompanyID"] for x in branch}) == 1:
            return _set(res, "Exists", "national chain - this branch matched by name and "
                                       "street", branch[0])
    if is_chain(c.name) and (strong or medium or tenants):
        ids = ", ".join(x["CompanyID"] for x in (strong or medium or tenants)[:6])
        return _set(res, "Review", f"national chain - pick the right branch ({ids})",
                    (strong_ent or strong or [None])[0])

    exact_ent = [x for x in strong_ent if (x["same_city"] or x["same_street"]
                                            or not c.city or not x["City"])]
    exact_ent += [x for x in street_ent if x not in exact_ent]
    if exact_ent:
        ids = sorted({x["CompanyID"] for x in exact_ent}, key=int)
        best = sorted(exact_ent, key=lambda x: (-x["same_street"], -x["NameScore"]))[0]
        if len(ids) == 1:
            why = "same name" + (" and street" if best["same_street"] else "") + \
                  (f" in {c.state}" if c.state else "")
            if not c.state:
                return _set(res, "Review", "name match but input has no state - " + why, best)
            if not c.address1:
                return _set(res, "Exists", why + " (input has no street address)", best)
            return _set(res, "Exists", why, best)
        top_same = [x for x in exact_ent if x["NameScore"] == 1.0 and x["same_street"]]
        if len(top_same) == 1:
            others = ", ".join(i for i in ids if i != top_same[0]["CompanyID"])
            return _set(res, "Exists", f"exact name + street; also similar: {others}",
                        top_same[0])
        return _set(res, "Review", f"several matching records: {', '.join(ids)}", best)

    if strong_ent:
        x = strong_ent[0]
        return _set(res, "Review", f"same name in {c.state}, different city "
                                   f"({x['City']}) - branch or move?", x)
    if strong:
        x = strong[0]
        return _set(res, "Review", f"same name in {c.state} but entity {x['Entity']}", x)
    if tenants:
        x = tenants[0]
        return _set(res, "Review", f"different company at the same address: {x['label']}", x)
    if medium:
        x = medium[0]
        return _set(res, "Review", f"similar name in {c.state or 'Erecruit'}: {x['label']}", x)
    if not c.address1:
        return _set(res, "Review", "no street address" +
                    (f"; same name elsewhere: {'; '.join(res.other_states[:3])}"
                     if res.other_states else ""))
    why = "no match in " + (c.state or "Erecruit")
    if res.other_states:
        why += f"; same name in other states: {'; '.join(res.other_states[:3])}"
    return _set(res, "New", why)


# ---------------------------------------------------------------------------
# Contact verdicts
# ---------------------------------------------------------------------------
@dataclass
class ContactResult:
    inp: ContactIn
    verdict: str = "New"
    contact_id: str = ""
    company_id: str = ""
    company_name: str = ""
    entity: str = ""
    reason: str = ""
    differences: str = ""
    other_records: str = ""
    domain_info: str = ""
    load_company_id: str = ""
    candidates: list = field(default_factory=list)


def _ct_emails(r: dict) -> set:
    return {email_norm(r.get(k)) for k in ("Email", "PrimaryEmail", "AlternateEmail")} - {""}


def evaluate_contacts(contacts: list[ContactIn], rows: list[dict],
                      company_results: dict[str, CompanyResult], entity_mode: str,
                      cleanup: list) -> dict[str, ContactResult]:
    by_key: dict[str, dict[str, dict]] = defaultdict(dict)
    others: dict[str, dict] = defaultdict(dict)
    domain_rows: dict[str, list] = defaultdict(list)
    for r in rows:
        k = r["Kind"]
        if not k.startswith("CT_"):
            continue
        if k == "CT_DOMAIN":
            domain_rows[r["InKey"][2:]].append(r)
            continue
        if not r.get("ContactID"):
            if r.get("ReferenceID"):
                about = ABOUT_TYPE.get(int(r["AboutTypeID"] or 0), f"AboutType {r['AboutTypeID']}")
                others[r["InKey"]][r["ReferenceID"]] = (
                    f"{r.get('CommValue', '')} on {about} record {r['ReferenceID']} "
                    f"(AboutType {r['AboutTypeID']})")
            continue
        d = by_key[r["InKey"]].setdefault(r["ContactID"], dict(r, how=set()))
        if k.startswith("CT_EMAIL"):
            d["how"].add("email")
        elif k.startswith("CT_PHONE"):
            ctype = r.get("CommTypeID", "")
            d["how"].add("mobile" if ctype == "103" else "phone")
        elif k == "CT_NAME":
            d["how"].add("lastname")

    results = {}
    seen_dupes = set()
    for p in contacts:
        r_in = p.row
        res = ContactResult(inp=p)
        results[p.key] = res
        cres = company_results.get(p.company_key) if p.company_key else None
        want_entity = r_in.entity if entity_mode == "row" else ""
        same_ids = {x for x in (r_in.company_id, cres.matched_id if cres and
                                cres.verdict == "Exists" else "") if x}
        related_ids = set(same_ids)
        if cres:
            related_ids |= {x["CompanyID"] for x in cres.candidates
                            if x["NameScore"] >= STRONG and not x["merged"]}
            # same name + same street = the same office even when the company verdict
            # is Review (national chains, several records)
            same_ids |= {x["CompanyID"] for x in cres.candidates
                         if x["NameScore"] >= STRONG and x["same_street"] and not x["merged"]
                         and x["same_entity"]}
        dom = email_domain(r_in.email) if r_in.email else ""
        if dom and dom not in FREE_EMAIL_DOMAINS:
            drows = domain_rows.get(dom, [])
            dom_cos = defaultdict(int)
            for d in drows:
                dom_cos[_co_label(d)] += 1
                related_ids.add(d.get("CompanyID", ""))
            if dom_cos:
                res.domain_info = f"@{dom}: " + "; ".join(
                    f"{lbl} x{n}" for lbl, n in sorted(dom_cos.items(), key=lambda kv: -kv[1])[:5])
            # .co typo check
            for d in drows:
                for e in _ct_emails(d):
                    if dom.endswith(".com") and e.endswith("@" + dom[:-1]):
                        item = ("Email typo (.co)", d["ContactID"],
                                f"{d.get('FirstName','')} {d.get('LastName','')}",
                                f"has '{e}' (missing m?) at {_co_label(d)}")
                        if item not in cleanup:
                            cleanup.append(item)

        in_dig = {phone_digits(r_in.mobile), phone_digits(r_in.office_phone)} - {""}
        cands = []
        for cid, d in by_key.get(p.key, {}).items():
            fn, ln = d.get("FirstName", ""), d.get("LastName", "")
            last_ok = bool(r_in.last) and ln.strip().lower() == r_in.last.lower()
            first_ok = first_names_compatible(r_in.first, fn)
            name_ok = last_ok and first_ok
            initial_ok = last_ok and first_initial_match(r_in.first, fn)
            if "lastname" in d["how"] and not (name_ok or initial_ok) and len(d["how"]) == 1:
                continue  # unrelated person with the same last name
            co_id = d.get("CompanyID", "")
            ent = entity_name(d.get("EntityGUID"))
            co_name = d.get("CompanyName", "")
            same_co = co_id in same_ids
            same_name_co = bool(r_in.company) and name_similarity(r_in.company, co_name) >= STRONG
            cand = {
                "InKey": p.key, "ContactID": cid, "FirstName": fn, "LastName": ln,
                "Title": d.get("Title", ""), "Email": ", ".join(sorted(_ct_emails(d))),
                "Phone": d.get("PrimaryPhone", "") or d.get("BusinessPhone", ""),
                "CompanyID": co_id, "CompanyName": co_name, "Entity": ent,
                "City": d.get("City", ""), "State": d.get("StateCode", ""),
                "Owner": _owner(d.get("OwnerUserID")), "DateEntered": d.get("CtDateEntered", ""),
                "MergedTo": d.get("CtMergedTo", ""),
                "MatchedBy": "+".join(sorted(d["how"] | ({"name"} if name_ok else
                                                          {"initial"} if initial_ok else set()))),
                "name_ok": name_ok, "initial_ok": initial_ok, "last_ok": last_ok,
                "same_co": same_co, "related_co": co_id in related_ids or same_name_co,
                "same_entity": (not want_entity) or ent == want_entity,
                "merged": _merged(d.get("CtMergedTo")), "how": d["how"], "raw": d,
            }
            if "lastname" in d["how"] and len(d["how"]) == 1 and not (
                    same_co or cand["related_co"] or name_ok):
                # same last name + initial at an unrelated company - keep only as info
                cand["weak"] = True
            cands.append(cand)
            # wrong person's email/phone on a record
            if ("email" in d["how"]) and not last_ok and r_in.last:
                cleanup.append(("Email on another person", cid, f"{fn} {ln}",
                                f"has {r_in.first} {r_in.last}'s email {r_in.email} "
                                f"({_co_label(d)})"))
        rank = lambda x: (x["merged"], not x["same_entity"], "email" not in x["how"],  # noqa
                          "mobile" not in x["how"], not x["same_co"], not x["name_ok"])
        cands.sort(key=rank)
        res.candidates = cands
        res.other_records = "; ".join(others.get(p.key, {}).values())

        live = [x for x in cands if not x["merged"] and not x.get("weak")]
        exists = [x for x in live if (
            ("email" in x["how"] and (x["last_ok"] or not r_in.last)) or
            ("mobile" in x["how"] and (x["last_ok"] or x["initial_ok"] or not r_in.last)) or
            ("phone" in x["how"] and x["last_ok"]) or
            ((x["name_ok"] or x["initial_ok"]) and x["same_co"]))]
        exists_ent = [x for x in exists if x["same_entity"]]

        # duplicate person on several records
        person_ids = {x["ContactID"]: x for x in live if x["name_ok"] or
                      (x in exists and x["last_ok"])}
        if len(person_ids) > 1:
            key = tuple(sorted(person_ids))
            if key not in seen_dupes:
                seen_dupes.add(key)
                cleanup.append(("Same person on several records", ", ".join(key),
                                f"{r_in.first} {r_in.last}",
                                "; ".join(f"{x['ContactID']} at {x['CompanyID']} "
                                          f"{x['CompanyName']} [{x['Entity']}]"
                                          for x in person_ids.values())))

        if exists_ent:
            best = exists_ent[0]
            extra = [x["ContactID"] for x in exists_ent[1:]]
            why = f"matched by {best['MatchedBy']}"
            if extra:
                why += f"; also on {', '.join(extra)} (duplicate - see Cleanup)"
            self_set(res, "Exists", why, best)
            res.differences = _differences(r_in, best)
        elif exists:
            best = exists[0]
            self_set(res, "Review", f"exists on {best['Entity']} only "
                                    f"({best['ContactID']} at {best['CompanyName']})", best)
        else:
            related = [x for x in live if (x["name_ok"] or x["initial_ok"]) and x["related_co"]]
            email_other = [x for x in live if "email" in x["how"] and not x["last_ok"]]
            mobile_other = [x for x in live if x["how"] & {"mobile", "phone"} and not x["last_ok"]]
            if related:
                best = related[0]
                self_set(res, "Review", f"name match at related company {best['CompanyID']} "
                                        f"{best['CompanyName']} [{best['Entity']}]", best)
            elif email_other:
                best = email_other[0]
                self_set(res, "Review", f"email is on {best['FirstName']} {best['LastName']} "
                                        f"({best['ContactID']})", best)
            elif mobile_other:
                best = mobile_other[0]
                self_set(res, "Review", f"phone is on {best['FirstName']} {best['LastName']} "
                                        f"({best['ContactID']}) - shared line?", best)
            elif res.other_records:
                self_set(res, "Review", "email/phone found on a non-contact record: "
                         + res.other_records, None)
            elif cres and cres.verdict == "Review" and not r_in.company_id:
                res.verdict, res.reason = "New", f"new contact; company needs review ({cres.reason})"
            else:
                res.verdict = "New"
                res.reason = "no match by email, phone or name"
                nm = [x for x in cands if x.get("weak")]
                if nm:
                    res.reason += f"; {len(nm)} same-last-name contact(s) at other companies"

        if res.verdict == "New":
            if r_in.company_id:
                res.load_company_id = r_in.company_id
            elif cres and cres.verdict == "Exists":
                res.load_company_id = cres.matched_id
    return results


def self_set(res: ContactResult, verdict: str, reason: str, cand: dict | None) -> None:
    res.verdict, res.reason = verdict, reason
    if cand:
        res.contact_id = cand["ContactID"]
        res.company_id = cand["CompanyID"]
        res.company_name = cand["CompanyName"]
        res.entity = cand["Entity"]


def _owner(v) -> str:
    v = clean(v)
    if not v:
        return ""
    try:
        return OWNER_BY_ID.get(int(float(v)), f"UserID {v}")
    except ValueError:
        return v


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", clean(t).lower())


def _differences(r_in: InputRow, cand: dict) -> str:
    diffs = []
    if r_in.title and _norm_title(r_in.title) != _norm_title(cand["Title"]):
        diffs.append(f"Title: Erecruit '{cand['Title']}' vs input '{r_in.title}'")
    emails = set(cand["Email"].split(", ")) - {""}
    if r_in.email and r_in.email not in emails:
        diffs.append(f"Email: Erecruit '{cand['Email'] or '(none)'}' vs input '{r_in.email}'")
    if r_in.first and cand["FirstName"] and r_in.first.lower() != cand["FirstName"].lower():
        diffs.append(f"First name: Erecruit '{cand['FirstName']}' vs input '{r_in.first}'")
    if r_in.owner and cand["Owner"] and r_in.owner.lower() != cand["Owner"].lower():
        diffs.append(f"Owner: Erecruit '{cand['Owner']}' vs input '{r_in.owner}'")
    return "; ".join(diffs)


def company_cleanup(company_results: dict[str, CompanyResult], cleanup: list) -> None:
    seen = set()
    for res in company_results.values():
        for x in res.candidates:
            if "&amp;" in x["CompanyName"] and x["CompanyID"] not in seen:
                seen.add(x["CompanyID"])
                cleanup.append(("Company name has &amp;", x["CompanyID"], x["CompanyName"],
                                "fix the name in Erecruit (PUT /Company Name)"))
