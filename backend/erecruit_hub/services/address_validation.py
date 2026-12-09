"""Validate addresses with Google Address Validation (+ USPS CASS) - replaces address_validator.py.

Valid = TRUE only when Google says the address is complete, matched to building/unit level,
nothing unconfirmed/unrecognized/corrected, and USPS DPV is not N/S/D. Small fixes
(spelling, ZIP+4) stay TRUE and show in Reason. Duplicate addresses are sent once.

For the business user: upload a sheet of addresses (e.g. candidate or worksite addresses exported from
Erecruit) to find the ones mail or people can't reach. Required columns: Address Line 1, City, State, Zip
(header spelling is flexible, see ALIASES); optional Address Line 2, Record Type/ID and owner columns are
carried through so you can find the record to fix.

Read-only for Erecruit: nothing is written there. It does call Google, which bills per request; that is
why identical addresses (ignoring case/punctuation) are looked up once per job and blank addresses are
never sent. USPS CASS can be switched off (no_cass).

Output: the result table and addresses_validated.xlsx with Valid, Reason, Suggested Address (Google's
corrected form), Google Granularity and USPS DPV per row. An API error is shown as Valid = FALSE with
Reason "API error - ...".
"""
from __future__ import annotations

import re
import threading
import time

import requests

from ..settings import env
from ..tables import read_table, write_xlsx
from .common import input_path, run_parallel, text

API_URL = "https://addressvalidation.googleapis.com/v1:validateAddress"
# Field -> accepted headers, compared after _norm() (lower case, letters/digits only). First match wins.
ALIASES = {
    "record_id": {"recordid", "record", "id"},
    "record_type": {"recordtype", "recordtypename", "type"},
    "candidate_owner": {"candidateowner", "candowner", "recruiter"},
    "position_owner": {"positionowner", "posowner", "accountmanager"},
    "line1": {"addressline1", "address1", "addr1", "line1", "street", "streetaddress", "address"},
    "line2": {"addressline2", "address2", "addr2", "line2", "suite", "unit", "apt"},
    "city": {"city", "town"},
    "state": {"state", "st", "province", "stateprovince"},
    "zip": {"zipcode", "zip", "postalcode", "postal", "zip5"},
}
REQUIRED = ["line1", "city", "state", "zip"]
OUTPUT = [("record_type", "Record Type"), ("record_id", "Record ID"), ("candidate_owner", "Candidate Owner"),
          ("position_owner", "Position Owner"), ("line1", "Address Line 1"), ("line2", "Address Line 2"),
          ("city", "City"), ("state", "State"), ("zip", "Zip Code"), ("valid", "Valid"), ("reason", "Reason"),
          ("suggested", "Suggested Address"), ("granularity", "Google Granularity"), ("dpv", "USPS DPV")]
# Google matched the actual building (or unit). ROUTE / LOCALITY etc. mean it only found the street or town.
GOOD_GRANULARITY = {"PREMISE", "SUB_PREMISE"}
# USPS Delivery Point Validation. Only Y is fully deliverable; S/D are unit problems, N is undeliverable.
DPV_TEXT = {"Y": "Y - deliverable", "S": "S - unit not confirmed", "D": "D - unit missing", "N": "N - not deliverable"}
COMPONENT_NAMES = {"street_number": "street number", "route": "street name", "subpremise": "unit/suite",
                   "locality": "city", "postal_town": "city", "administrative_area_level_1": "state",
                   "postal_code": "zip", "postal_code_suffix": "zip+4", "point_of_interest": "place name"}


def _norm(s) -> str:
    """Lower-case letters and digits only; used for header matching and the duplicate-address cache key."""
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _names(types) -> str:
    """Google component types as plain words for the Reason column ('route' -> 'street name')."""
    seen: list[str] = []
    for t in types or []:
        n = COMPONENT_NAMES.get(t, t.replace("_", " "))
        if n not in seen:
            seen.append(n)
    return ", ".join(seen)


def interpret(data: dict) -> dict:
    """Turn Google's response into Valid + a readable Reason.

    `problems` make the address invalid; `notes` are harmless fixes that keep it valid. A component Google
    *replaced* means the input was wrong (e.g. wrong zip for the street) -> invalid; a spelling fix or an
    *inferred* addition (zip+4, country) is fine.
    """
    res = data.get("result", {})
    verdict, addr, usps = res.get("verdict", {}), res.get("address", {}), res.get("uspsData", {}) or {}
    granularity, dpv = verdict.get("validationGranularity", ""), usps.get("dpvConfirmation", "")
    problems, notes = [], []
    if not verdict.get("addressComplete"):
        problems.append("incomplete address")
    if addr.get("missingComponentTypes"):
        problems.append(f"missing {_names(addr['missingComponentTypes'])}")
    if addr.get("unconfirmedComponentTypes"):
        problems.append(f"could not confirm {_names(addr['unconfirmedComponentTypes'])}")
    if addr.get("unresolvedTokens"):
        problems.append("unrecognized text: " + " ".join(addr["unresolvedTokens"]))
    if granularity and granularity not in GOOD_GRANULARITY:
        problems.append(f"only matched to {granularity.lower().replace('_', ' ')} level")
    if dpv in ("N", "S", "D"):
        problems.append(f"USPS: {DPV_TEXT[dpv].split(' - ')[1]}")
    replaced, spell, inferred = [], [], []
    for comp in addr.get("addressComponents", []):
        t = comp.get("componentType", "")
        if comp.get("replaced"):
            replaced.append(t)
        elif comp.get("spellCorrected"):
            spell.append(t)
        elif comp.get("inferred"):
            inferred.append(t)
    if replaced:
        problems.append(f"input {_names(replaced)} was wrong (corrected)")
    if spell:
        notes.append(f"spelling fixed: {_names(spell)}")
    inferred = [t for t in inferred if t not in ("country", "postal_code_suffix")]   # always added; not news
    if inferred:
        notes.append(f"added {_names(inferred)}")
    valid = not problems
    reason = ("OK" + (f" ({'; '.join(notes)})" if notes else "")) if valid else "; ".join(problems + notes)
    return {"valid": valid, "reason": reason[0].upper() + reason[1:], "suggested": addr.get("formattedAddress", ""),
            "granularity": granularity, "dpv": DPV_TEXT.get(dpv, dpv)}


class Validator:
    """Google Address Validation caller for one job: per-thread HTTP sessions, retries, and a result cache
    so each distinct address is paid for once."""

    def __init__(self, api_key: str, cass: bool = True):
        self.key, self.cass = api_key, cass
        self.local = threading.local()
        self.cache: dict[tuple, dict] = {}
        self.lock = threading.Lock()
        self.calls = 0

    def _session(self) -> requests.Session:
        if not hasattr(self.local, "s"):
            self.local.s = requests.Session()
        return self.local.s

    def _call(self, rec: dict) -> dict:
        """POST one address. Retries network errors, 429 and 5xx with backoff (1, 2, 4, 8, 16 s); any other
        HTTP error (bad key, quota/billing disabled, bad request) is raised at once with Google's message."""
        body = {"address": {"regionCode": "US", "addressLines": [x for x in (rec["line1"], rec.get("line2")) if x],
                            "locality": rec["city"], "administrativeArea": rec["state"], "postalCode": rec["zip"]},
                "enableUspsCass": self.cass}
        err = ""
        for attempt in range(5):
            try:
                # SECURITY: the key goes in a header, not the URL (?key=), so it can't appear in error
                # messages, logs or result files, which can include the request URL.
                r = self._session().post(API_URL, headers={"X-Goog-Api-Key": self.key}, json=body, timeout=30)
            except requests.RequestException as e:
                err = f"network error: {type(e).__name__}"
            else:
                with self.lock:
                    self.calls += 1
                if r.status_code == 200:
                    return r.json()
                if r.status_code not in (429, 500, 502, 503, 504):
                    try:
                        msg = r.json().get("error", {}).get("message", r.text)
                    except ValueError:
                        msg = r.text
                    raise RuntimeError(f"HTTP {r.status_code}: {msg[:200]}")
                err = f"HTTP {r.status_code}"
            time.sleep(2 ** attempt)
        raise RuntimeError(f"gave up after retries ({err})")

    def validate(self, rec: dict) -> dict:
        """Result fields for one record (valid, reason, suggested, granularity, dpv). Never raises."""
        if not rec["line1"]:    # nothing to validate: don't pay for a call
            return {"valid": False, "reason": "Address Line 1 is blank", "suggested": "", "granularity": "", "dpv": ""}
        # Dedup key: "123 Main St." and "123 MAIN ST" are the same lookup. Errors are cached too, so a bad
        # address repeated 50 times is not retried 50 times. Two identical addresses running at the same
        # moment on different threads can both miss the cache, so the dedup is best-effort.
        key = tuple(_norm(rec.get(k)) for k in ("line1", "line2", "city", "state", "zip"))
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        try:
            result = interpret(self._call(rec))
        except RuntimeError as e:
            result = {"valid": False, "reason": f"API error - {e}", "suggested": "", "granularity": "", "dpv": ""}
        with self.lock:
            self.cache[key] = result
        return result


def run(ctx, params: dict) -> dict:
    """Job entry point. params: sheet, no_cass. No dry run: the tool never writes to Erecruit."""
    key = env("GOOGLE_MAPS_API_KEY")
    if not key:
        raise ValueError("GOOGLE_MAPS_API_KEY is not set in .env.")
    table = read_table(input_path(params), params.get("sheet") or None)
    mapping: dict[str, str] = {}
    for h in table.headers:
        n = _norm(h)
        for f, aliases in ALIASES.items():
            if f not in mapping and n in aliases:
                mapping[f] = h
                break
    missing = [f for f in REQUIRED if f not in mapping]
    if missing:
        raise ValueError(f"Missing column(s): {missing}. Headers found: {table.headers}")
    records = []
    for r in table.rows:
        rec = {f: text(r.get(h)) for f, h in mapping.items()}
        for f in ALIASES:
            rec.setdefault(f, "")
        if rec["zip"].isdigit() and len(rec["zip"]) < 5:
            rec["zip"] = rec["zip"].zfill(5)        # Excel drops leading zeros (MA/NJ/CT zips)
        records.append(rec)

    v = Validator(key, cass=not params.get("no_cass"))
    ctx.stage(f"Validating {len(records)} address(es)", len(records))
    # Results are written straight into each record dict, so output keeps the input row order.
    run_parallel(ctx, list(enumerate(records)), lambda item: v.validate(item[1]),
                 lambda item, res: item[1].update(res), workers=5)
    cols = [h for _, h in OUTPUT]
    rows = [{h: rec.get(k, "") for k, h in OUTPUT} for rec in records]
    for r in rows:      # Verdict is for the on-screen table only; the xlsx uses its Valid column instead
        r["Verdict"] = "OK" if r["Valid"] is True else "FAILED"
    ctx.set_table(["Verdict"] + cols, rows)
    good = sum(1 for r in records if r.get("valid") is True)
    ctx.artifact(write_xlsx(ctx.path("addresses_validated.xlsx"), [("Validated Addresses", cols, rows)],
                            verdict_column="Valid"))
    return {"checked": len(records), "valid": good, "invalid": len(records) - good,
            "api_errors": sum(1 for r in records if str(r.get("reason", "")).startswith("API error")),
            "google_calls": v.calls}
