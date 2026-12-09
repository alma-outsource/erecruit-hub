"""Cleaning and normalization helpers shared by inputs, SQL builder and matcher."""
from __future__ import annotations

import html
import re
from difflib import SequenceMatcher

from .config import CANADA_PROVINCES, NICKNAMES, STATE_CODE_BY_NAME, US_STATES

# ---------------------------------------------------------------------------
# Generic text
# ---------------------------------------------------------------------------

def clean(value) -> str:
    """Strip, collapse whitespace, decode &amp; and friends. None -> ''."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    s = html.unescape(str(value)).replace(" ", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return "" if s.lower() in {"none", "nan", "n/a", "na", "-", "null"} else s


_SMALL_WORDS = {"and", "of", "the", "for", "at", "in", "on", "de", "la"}
_KEEP_UPPER = {"llc", "inc", "lp", "llp", "pc", "pllc", "usa", "us", "hvac", "av", "it",
               "ii", "iii", "iv", "nyc", "nj", "ny", "ca", "tx", "fl", "ma", "ct", "dc"}


def fix_case(s: str, is_person: bool = False) -> str:
    """Re-case ALL CAPS or all-lowercase text; leave mixed case alone."""
    s = clean(s)
    if not s or not any(c.isalpha() for c in s):
        return s
    letters = [c for c in s if c.isalpha()]
    if not (all(c.isupper() for c in letters) or all(c.islower() for c in letters)):
        return s
    if not is_person and len(s) <= 4 and " " not in s:
        return s.upper()  # short acronyms like "TTM", "ADT"
    out = []
    for i, word in enumerate(s.split(" ")):
        lw = word.lower()
        if not is_person and lw.strip(".,") in _KEEP_UPPER:
            out.append(word.upper() if lw.strip(".,") not in {"inc", "llc"} else
                       {"inc": "Inc", "llc": "LLC"}[lw.strip(".,")] + word[len(lw.strip(".,")):])
        elif i > 0 and lw in _SMALL_WORDS and not is_person:
            out.append(lw)
        else:
            # Handle O'Brien, McDonald, hyphenated names
            w = "-".join(p[:1].upper() + p[1:].lower() for p in lw.split("-"))
            w = "'".join(p[:1].upper() + p[1:] for p in w.split("'"))
            if is_person and re.match(r"^Mc[a-z]", w):
                w = "Mc" + w[2:3].upper() + w[3:]
            out.append(w)
    return " ".join(out)


# ---------------------------------------------------------------------------
# Phones / emails / zips / states
# ---------------------------------------------------------------------------

def phone_digits(value) -> str:
    """Last 10 digits of a phone, ignoring extensions. '' if fewer than 10 digits."""
    s = clean(value).lower()
    if not s:
        return ""
    s = re.split(r"(?:ext\.?|x|#)\s*\d+\s*$", s)[0]
    d = re.sub(r"\D", "", s)
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return d[-10:] if len(d) >= 10 else ""


def phone_dash(value) -> str:
    d = phone_digits(value)
    return f"{d[:3]}-{d[3:6]}-{d[6:]}" if d else clean(value)


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def email_norm(value) -> str:
    s = clean(value).lower().replace("mailto:", "")
    m = EMAIL_RE.search(s)
    return m.group(0).lower().strip(".") if m else ""


def email_domain(email: str) -> str:
    return email.split("@", 1)[1] if "@" in email else ""


def zip5(value) -> str:
    s = clean(value)
    if not s:
        return ""
    m = re.match(r"^(\d{1,5})(?:-\d{4})?$", s)
    if m:
        return m.group(1).zfill(5)
    return s  # foreign postal code - keep as is


def state_code(value) -> tuple[str, bool]:
    """Return (2-letter US code or '', is_international)."""
    s = clean(value)
    if not s:
        return "", False
    up = s.upper().strip(".")
    if up in US_STATES:
        return up, False
    low = s.lower().strip(".")
    if low in STATE_CODE_BY_NAME:
        return STATE_CODE_BY_NAME[low], False
    if up in CANADA_PROVINCES or low in CANADA_PROVINCES:
        return up, True
    return up, True


def state_full(code: str) -> str:
    return US_STATES.get(code.upper(), code) if code else ""


def is_international_country(value) -> bool:
    s = clean(value).lower()
    return bool(s) and s not in {"us", "usa", "u.s.", "u.s.a.", "united states",
                                 "united states of america", "america"}


ADDRESS_RE = re.compile(
    r"^(?P<street>.+?),\s*(?P<city>[^,]+?),?\s+(?P<state>[A-Za-z]{2}|[A-Za-z ]{4,20})\.?"
    r"(?:\s+(?P<zip>\d{3,5}(?:-\d{4})?))?\s*(?:,?\s*(?:USA|US|United States))?$"
)


def split_address(value) -> dict:
    """'494 8th Ave Fl 12, New York, NY 10018' -> street/city/state/zip."""
    s = clean(value)
    out = {"street": "", "street2": "", "city": "", "state": "", "zip": ""}
    if not s:
        return out
    m = ADDRESS_RE.match(s)
    if not m:
        out["street"] = s
        return out
    street = m.group("street").strip()
    parts = [p.strip() for p in street.split(",")]
    out["street"] = parts[0]
    out["street2"] = ", ".join(parts[1:])
    out["city"] = m.group("city").strip()
    out["state"] = m.group("state").strip()
    out["zip"] = m.group("zip") or ""
    return out


# ---------------------------------------------------------------------------
# Company names
# ---------------------------------------------------------------------------
LEGAL_SUFFIXES = {
    "inc", "incorporated", "llc", "l.l.c", "corp", "corporation", "co", "company",
    "group", "services", "service", "ltd", "limited", "lp", "llp", "pc", "pllc",
    "plc", "the", "of", "and", "dba",
}
GENERIC_WORDS = {
    "electric", "electrical", "electricians", "security", "systems", "system", "solutions",
    "technologies", "technology", "tech", "communications", "communication", "comm", "comms",
    "contracting", "contractors", "contractor", "construction", "builders", "building",
    "fire", "protection", "alarm", "integration", "integrators", "integrated", "national",
    "american", "america", "usa", "us", "network", "networks", "networking", "data",
    "cabling", "cable", "wiring", "low", "voltage", "power", "energy", "mechanical",
    "plumbing", "heating", "hvac", "air", "engineering", "industries", "industrial",
    "enterprises", "international", "global", "associates", "partners", "holdings",
    "new", "york", "nyc", "ny", "nj", "west", "east", "north", "south", "inc", "audio",
    "video", "visual", "av", "it", "general", "management", "consulting", "home",
    "smart", "safety", "life", "control", "controls", "design", "installation",
    "installations", "install", "llc", "corp", "co", "and", "of", "the",
}


def name_tokens(name: str) -> list[str]:
    s = clean(name).lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = s.replace("&", " and ").replace("+", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s.replace("'", ""))
    return [t for t in s.split() if t]


def core_tokens(name: str) -> list[str]:
    """Tokens with legal suffixes / 'the' / 'and' removed."""
    toks = [t for t in name_tokens(name) if t not in LEGAL_SUFFIXES]
    return toks or name_tokens(name)


def distinctive_tokens(name: str) -> list[str]:
    toks = core_tokens(name)
    dist = [t for t in toks if t not in GENERIC_WORDS and (len(t) >= 3 or t.isdigit())]
    return dist


def paren_abbrev(name: str) -> list[str]:
    out = []
    for inner in re.findall(r"\((.*?)\)", clean(name)):
        toks = [t for t in core_tokens(inner)]
        if toks:
            out.append(toks[0])
    return out


def compact(name: str) -> str:
    return "".join(core_tokens(name))


def company_like_patterns(name: str) -> list[str]:
    """1-3 SQL LIKE patterns built from distinctive name fragments."""
    pats: list[str] = []
    dist = distinctive_tokens(name)
    core = core_tokens(name)
    if dist:
        pats.append("%" + "%".join(dist[:2]) + "%")
        if len(dist) >= 2 and len(dist[0]) >= 5:
            pats.append("%" + dist[0] + "%")
    elif core:
        pats.append("%" + "%".join(core[:3]) + "%")
    # joined variant, e.g. "Live Wire" -> "%livewire%" is already covered by %live%wire%;
    # but "LiveWire" input -> tokens ['livewire'] needs the spaced form unknown -> keep compact
    for ab in paren_abbrev(name):
        if len(ab) >= 2:
            pats.append("%" + ab + "%")
    # de-dup preserving order; drop over-broad patterns (< 3 letters)
    seen, out = set(), []
    for p in pats:
        if len(p.replace("%", "")) < 3 or p in seen:
            continue
        seen.add(p)
        out.append(p)
    return out[:3]


def name_similarity(a: str, b: str) -> float:
    """0..1 similarity of two company names after suffix stripping."""
    ca, cb = compact(a), compact(b)
    if not ca or not cb:
        return 0.0
    if ca == cb:
        return 1.0
    ratio = SequenceMatcher(None, ca, cb).ratio()
    ta, tb = set(core_tokens(a)), set(core_tokens(b))
    da, db = set(distinctive_tokens(a)), set(distinctive_tokens(b))
    if da and da <= tb or db and db <= ta:
        ratio = max(ratio, 0.86)
    if (ca in cb or cb in ca) and min(len(ca), len(cb)) >= 5:
        ratio = max(ratio, 0.88)
    jac = len(ta & tb) / len(ta | tb) if ta | tb else 0
    return round(max(ratio, jac), 3)


# ---------------------------------------------------------------------------
# Street addresses
# ---------------------------------------------------------------------------
DIRECTIONALS = {"west": "w", "east": "e", "north": "n", "south": "s", "w": "w",
                "e": "e", "n": "n", "s": "s"}


def street_key(street: str) -> tuple[str, str]:
    """('56-01', 'nurge') from '56-01 Nurge Ave'; directional keeps next word."""
    s = clean(street).lower().replace(".", "")
    m = re.match(r"^(\d+[a-z]?(?:-\d+[a-z]?)?)\s+(.*)$", s)
    if not m:
        return "", ""
    num, rest = m.group(1), m.group(2).split()
    if not rest:
        return num, ""
    first = rest[0]
    if first in DIRECTIONALS and len(rest) > 1:
        return num, DIRECTIONALS[first] + " " + rest[1]
    return num, first


def street_like_pattern(street: str) -> str:
    num, word = street_key(street)
    if not num or not word:
        return ""
    num_pat = num.replace("-", "%")
    if " " in word:
        d, w = word.split(" ", 1)
        return f"{num_pat} {d}%{w}%"
    return f"{num_pat} {word}%"


def same_street(a: str, b: str) -> bool:
    na, wa = street_key(a)
    nb, wb = street_key(b)
    if not na or na.replace("-", "") != nb.replace("-", ""):
        return False
    wa_last, wb_last = wa.split(" ")[-1], wb.split(" ")[-1]
    return wa_last[:4] == wb_last[:4]


# ---------------------------------------------------------------------------
# Person names
# ---------------------------------------------------------------------------

def first_name_variants(first: str) -> set[str]:
    f = clean(first).lower().strip(".")
    if not f:
        return set()
    out = {f}
    for full, nicks in NICKNAMES.items():
        group = {full, *nicks}
        if f in group:
            out |= group
    return out


def first_names_compatible(a: str, b: str) -> bool:
    a, b = clean(a).lower().strip("."), clean(b).lower().strip(".")
    if not a or not b:
        return True
    if a == b or a.startswith(b) or b.startswith(a):
        return True
    if first_name_variants(a) & first_name_variants(b):
        return True
    return False


def first_initial_match(a: str, b: str) -> bool:
    a, b = clean(a).lower(), clean(b).lower()
    return bool(a and b and a[0] == b[0])
