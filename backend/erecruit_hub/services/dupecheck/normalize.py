"""Cleaning and normalization helpers used by the input reader and row grouping."""
from __future__ import annotations

import html
import re

from .config import CANADA_PROVINCES, STATE_CODE_BY_NAME, US_STATES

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


def compact(name: str) -> str:
    return "".join(core_tokens(name))
