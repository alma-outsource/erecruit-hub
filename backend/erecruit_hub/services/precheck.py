"""Live duplicate precheck through QuickSearch (read-only).

Ported from erecruit_qs_precheck.py; the matching rules are unchanged:

  EXISTS  contact: same email on a contact; phone + same name; same name at the same company
          company: same name (suffixes ignored) in the same state and entity; same phone + similar name
  REVIEW  contact: same name at a different company
          company: same name in another state / entity; similar name in the same state; same phone, other name
  NEW     nothing found

Change: a failed search now makes the row REVIEW (it used to be silently NEW for contacts).

Why: NEW means "safe to create". If QuickSearch errored or timed out we simply don't know whether the
record exists, and calling it NEW would let a loader create a duplicate. REVIEW holds the row for a person.

Not a tool on its own: the company/contact loaders call run_precheck() before writing (EXISTS rows and,
by default, REVIEW rows are skipped), and dupe_check.py uses it to produce a report only. Each candidate
hit is scored STRONG (-> EXISTS) or MEDIUM (-> REVIEW); the best-scoring hit decides the verdict and the
others are counted in "Other matches". Searches run across all entities so a company already in Crewforce
or Skyhawk is noticed even when loading into Outsource.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from ..clients.quicksearch import Hit, QuickSearch
from ..reference import STATE_CODE_BY_NAME

STRONG, MEDIUM = 3, 2          # match scores: STRONG -> EXISTS, MEDIUM -> REVIEW (see _pick)
ALL_ENTITIES = ["outsource", "crewforce", "skyhawk"]

# Legal suffixes and filler words ignored when comparing names ("Acme Electric, Inc." == "Acme Electric").
_SUFFIX = re.compile(r"\b(inc|incorporated|llc|l\.l\.c|llp|ltd|limited|co|corp|corporation|company|"
                     r"plc|pc|pllc|lp|group|holdings|the|companies)\b\.?", re.I)
# Trade words. A search term made only of these ("Electric Services") would return thousands of hits, so
# company_terms() never searches on such a term by itself.
_GENERIC = {"electric", "electrical", "construction", "contractors", "contractor", "contracting", "mechanical",
            "plumbing", "services", "service", "air", "conditioning", "heating", "cooling", "general", "fire",
            "protection", "security", "solar", "systems", "solutions", "builders", "building", "industries",
            "and", "of", "hvac", "power", "energy", "technologies", "technology", "engineering", "co", "inc", "llc"}


# ------------------------------------------------------------------ normalizing
def norm_company(s: str) -> str:
    """Company name for comparison: lower case, '&' -> 'and', legal suffixes and punctuation removed."""
    s = (s or "").lower().replace("&amp;", "&").replace("&", " and ")
    s = _SUFFIX.sub(" ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_person(s: str) -> str:
    """Person name for comparison: lower-case letters and single spaces only."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", " ", (s or "").lower())).strip()


def digits10(s) -> str:
    """US phone as exactly 10 digits for searching (extension and leading country code 1 dropped), else ''.

    Erecruit may store a number with or without the leading 1, so callers search both forms.
    """
    s = re.split(r"x|ext", str(s or "").lower())[0]
    d = re.sub(r"\D", "", s)
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d if len(d) == 10 else ""


def norm_email(s) -> str:
    """Lower-cased email if it looks like one, else '' (so junk cells are not searched)."""
    s = str(s or "").strip().lower()
    return s if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", s) else ""


def state_code(s) -> str:
    """'OR' or 'Oregon' -> 'OR'; anything unrecognised -> ''."""
    s = str(s or "").strip()
    if len(s) == 2 and s.isalpha():
        return s.upper()
    return STATE_CODE_BY_NAME.get(s.lower(), "")


def company_match(a: str, b: str) -> int:
    """STRONG if the normalized names are equal (ignoring spaces), MEDIUM if one starts with the other
    (both at least 5 chars, so 'Acme' doesn't match everything), else 0."""
    na, nb = norm_company(a), norm_company(b)
    if not na or not nb:
        return 0
    if na == nb or na.replace(" ", "") == nb.replace(" ", ""):
        return STRONG
    if len(na) >= 5 and len(nb) >= 5 and (na.startswith(nb) or nb.startswith(na)):
        return MEDIUM
    return 0


def company_terms(name: str) -> list[str]:
    """Full name, core name (suffixes/parentheses/'XYZ - ' prefixes removed) and the first two core words."""
    base = re.sub(r"\(.*?\)", " ", name or "")
    if " - " in base:
        base = base.split(" - ", 1)[1]
    base = base.replace("&amp;", " ").replace("&", " ")
    core = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9' ]", " ", _SUFFIX.sub(" ", base))).strip()
    words = [w for w in core.split() if len(w) >= 2]
    for n in (2, 1):  # "Dynalectric Oregon": drop a trailing state name
        if len(words) > n and " ".join(words[-n:]).lower() in STATE_CODE_BY_NAME:
            words = words[:-n]
            break
    terms = [name, " ".join(words)]
    if len(words) > 2:
        terms.append(" ".join(words[:2]))
    out: list[str] = []
    for t in terms:
        if t != name and all(w.lower() in _GENERIC for w in t.split()):
            continue   # trade words only: thousands of hits
        if t and t.lower() not in [o.lower() for o in out]:
            out.append(t)
    return out


# ------------------------------------------------------------------ results
@dataclass
class Result:
    """Verdict for one input row, plus the best matching Erecruit record (if any) that caused it."""
    key: object
    label: str
    verdict: str = "NEW"
    reason: str = ""
    entity: str = ""
    rtype: str = ""
    ref: str = ""
    name: str = ""
    line: str = ""
    notes: list[str] = field(default_factory=list)
    others: int = 0

    def short(self) -> str:
        """One-line summary for a loader's result table / log."""
        if self.verdict == "NEW":
            return "NEW" + (f" ({'; '.join(self.notes)})" if self.notes else "")
        return f"{self.verdict}: {self.reason} -> {self.entity} {self.rtype} #{self.ref} {self.name}"

    def as_row(self) -> dict:
        """Row for the precheck report workbook (columns = REPORT_COLUMNS)."""
        return {"Key": str(self.key), "Name": self.label, "Verdict": self.verdict,
                "Reason": self.reason if self.verdict != "NEW" else "", "Entity": self.entity,
                "Record Type": self.rtype, "Erecruit ID": self.ref, "Erecruit Name": self.name,
                "Erecruit Line": self.line, "Other matches": self.others, "Notes": "; ".join(self.notes)}


REPORT_COLUMNS = ["Key", "Name", "Verdict", "Reason", "Entity", "Record Type", "Erecruit ID",
                  "Erecruit Name", "Erecruit Line", "Other matches", "Notes"]


def _pick(key, label, found: list[tuple[int, str, Hit]], notes: list[str]) -> Result:
    """Turn the scored hits into one verdict: the highest score wins (STRONG=EXISTS, MEDIUM=REVIEW).

    The same Erecruit record is often found by several searches (name, core name, phone); keep only its
    best score so "Other matches" counts distinct records, not search hits.
    """
    best: dict[tuple, tuple[int, str, Hit]] = {}
    for sc, rs, h in found:
        k = (h.entity, h.ref, h.about)
        if k not in best or sc > best[k][0]:
            best[k] = (sc, rs, h)
    ranked = sorted(best.values(), key=lambda x: -x[0])
    res = Result(key, label, notes=notes)
    if ranked:
        sc, rs, h = ranked[0]
        res.verdict = "EXISTS" if sc >= STRONG else "REVIEW" if sc >= MEDIUM else "NEW"
        res.reason, res.entity, res.rtype, res.ref, res.name, res.line = rs, h.entity, h.about, h.ref, h.name, h.line
        res.others = len(ranked) - 1
    return res


# ------------------------------------------------------------------ contacts
@dataclass
class ContactIn:
    """A contact to check. emails/phones should already be cleaned (norm_email / digits10)."""
    key: object
    first: str
    last: str
    emails: list[str]
    phones: list[str]
    company: str = ""

    @property
    def full(self) -> str:
        return f"{self.first} {self.last}".strip()


def _same_person(c: ContactIn, name: str) -> bool:
    """Exact full-name match, or same last name + same first initial ('Bob Smith' vs 'Robert Smith')."""
    hn, fn, ln = norm_person(name), norm_person(c.first), norm_person(c.last)
    if not hn or not ln:
        return False
    if hn == norm_person(c.full):
        return True
    toks = hn.split()
    return bool(fn) and toks[-1] == ln.split()[-1] and toks[0][:1] == fn[:1]


def check_contact(c: ContactIn, qs: QuickSearch, entities: list[str]) -> Result:
    """Contact verdict. Any search error makes the whole row REVIEW: "couldn't check" is not "no duplicate"."""
    try:
        return _check_contact(c, qs, entities)
    except Exception as e:  # noqa: BLE001
        return Result(c.key, c.full, "REVIEW", f"search failed: {str(e)[-120:]}")


def _check_contact(c: ContactIn, qs: QuickSearch, entities: list[str]) -> Result:
    # Checks run from most to least certain, stopping early once a STRONG match is found:
    #   1. email on a contact (EXISTS); 2. phone + same name (EXISTS); 3. name search, judged by company.
    # Matches on candidates (not contacts) or on other people are only noted, never a verdict.
    found: list[tuple[int, str, Hit]] = []
    notes: list[str] = []
    for e in c.emails:
        for h in qs.search(e, entities):
            if h.about == "Contact":
                found.append((STRONG, f"same email {e}", h))
            elif h.about == "Candidate":
                notes.append(f"email is on candidate {h.entity} #{h.ref} {h.name}")
    if any(f[0] >= STRONG for f in found):
        return _pick(c.key, c.full, found, notes)
    for p in c.phones:
        for term in (p, "1" + p):       # stored with and without the country code
            for h in qs.search(term, entities):
                if h.about == "Contact":
                    if _same_person(c, h.name):
                        found.append((STRONG, f"phone {p} + same name", h))
                    else:
                        notes.append(f"phone also on contact {h.entity} #{h.ref} {h.name}")
                elif h.about == "Candidate" and _same_person(c, h.name):
                    notes.append(f"phone is on candidate {h.entity} #{h.ref} {h.name}")
    if any(f[0] >= STRONG for f in found):
        return _pick(c.key, c.full, found, notes)
    if c.full:
        for h in qs.search(c.full, entities):
            if h.about != "Contact" or not _same_person(c, h.name):
                continue
            # Same name alone is common (two John Smiths), so it is only EXISTS when the company matches
            # too; at a different or similar company it may be the same person who moved -> REVIEW.
            hc = h.contact_company
            cm = company_match(c.company, hc) if c.company else 0
            if cm == STRONG:
                found.append((STRONG, "same name at same company", h))
            elif cm == MEDIUM:
                found.append((MEDIUM, f"same name at similar company '{hc}'", h))
            else:
                found.append((MEDIUM, f"same name at '{hc or '?'}'", h))
    return _pick(c.key, c.full, found, notes)


# ------------------------------------------------------------------ companies
@dataclass
class CompanyIn:
    """A company to check. phone should be digits10() output; state a 2-letter code."""
    key: object
    name: str
    phone: str = ""
    city: str = ""
    state: str = ""      # 2-letter


def check_company(c: CompanyIn, qs: QuickSearch, entities: list[str], site: str) -> Result:
    """Company verdict. `site` is the entity being loaded into: only a match there can be EXISTS.

    Unlike contacts, each search is tried separately so one failed term doesn't lose the others' hits;
    but if any search failed and nothing else was found, the row is REVIEW rather than NEW.
    """
    found: list[tuple[int, str, Hit]] = []
    hits: list[Hit] = []
    terms = company_terms(c.name)
    failed: list[str] = []
    for term in terms:
        try:
            hits.extend(qs.search(term, entities))
        except Exception as e:  # noqa: BLE001
            failed.append(f"search '{term}' failed: {str(e)[-80:]}")
    for h in hits:
        if h.about != "Company":
            continue
        cm = max(company_match(t, h.name) for t in terms)
        if not cm:
            continue
        # Same name in the same city (or state, when a city is missing) and entity is the same company.
        # Same name in another city of the state is usually another branch, and elsewhere may be a
        # different firm, so a person decides (REVIEW).
        hcity, st = h.city_state
        same_state = bool(c.state) and st == c.state
        other_city = bool(c.city and hcity) and hcity.lower() != c.city.lower()
        if cm == STRONG and same_state and h.entity == site and other_city:
            found.append((MEDIUM, f"same name in {st}, other city ({hcity})", h))
        elif cm == STRONG and same_state and h.entity == site:
            found.append((STRONG, f"same name in {st}", h))
        elif cm == STRONG and same_state:
            found.append((MEDIUM, f"same name in {st}, but in {h.entity.title()}", h))
        elif cm == STRONG:
            found.append((MEDIUM, f"same name, other state ({st or '?'})", h))
        elif same_state:
            found.append((MEDIUM, f"similar name in {st}", h))
    if c.phone:
        for term in (c.phone, "1" + c.phone):
            try:
                phone_hits = qs.search(term, entities)
            except Exception as e:  # noqa: BLE001
                failed.append(f"phone search failed: {str(e)[-80:]}")
                continue
            for h in phone_hits:
                if h.about != "Company":
                    continue
                hcity, _ = h.city_state
                other_city = bool(c.city and hcity) and hcity.lower() != c.city.lower()
                if max(company_match(t, h.name) for t in terms) and h.entity == site and not other_city:
                    found.append((STRONG, f"same phone {c.phone} + similar name", h))
                elif max(company_match(t, h.name) for t in terms) and h.entity == site:
                    found.append((MEDIUM, f"same phone {c.phone} + similar name, other city ({hcity})", h))
                else:
                    found.append((MEDIUM, f"same phone {c.phone} as '{h.name}'", h))
    res = _pick(c.key, c.name, found, failed)       # failures are kept in Notes either way
    if failed and res.verdict == "NEW":     # never NEW when part of the check couldn't run
        res.verdict, res.reason = "REVIEW", failed[0]
    return res


def counts(results) -> dict:
    """Tally of verdicts, for the log line and job summary."""
    out = {"EXISTS": 0, "REVIEW": 0, "NEW": 0}
    for r in results:
        out[r.verdict] = out.get(r.verdict, 0) + 1
    return out


def run_precheck(ctx, items: list, kind: str, entities: list[str], site: str = "outsource") -> dict:
    """Run company or contact checks in parallel inside a job. Returns {key: Result}.

    Read-only, so it runs against QuickSearch even in a dry run. Uses 6 workers regardless of
    HUB_ROW_WORKERS; the QuickSearch client rate-limits and caches results for 10 minutes, so re-running
    a file shortly after is cheap.
    """
    from ..clients.quicksearch import quicksearch
    from .common import run_parallel

    qs = quicksearch(ctx.job.params.get("environment", "production"))
    ctx.stage(f"Duplicate precheck (QuickSearch) - {len(items)} {kind}(s) across {', '.join(entities)}", len(items))
    calls0 = qs.calls
    out: dict = {}
    check: Callable = (lambda c: check_company(c, qs, entities, site)) if kind == "company" else \
        (lambda c: check_contact(c, qs, entities))

    def done(item, res: Result):
        out[res.key] = res
        if res.verdict != "NEW":
            ctx.log(f"  {res.verdict:<6} {res.label[:40]:<40} {res.reason} -> {res.entity} {res.rtype} #{res.ref}")

    run_parallel(ctx, items, check, done, workers=6)
    c = counts(out.values())
    ctx.log(f"Precheck: EXISTS {c['EXISTS']}  REVIEW {c['REVIEW']}  NEW {c['NEW']}  ({qs.calls - calls0} searches)")
    return out
