"""Erecruit v1 RESTServices QuickSearch (read-only).

Facts (verified 2026-11-18):
  POST /RestServices/Authenticate?UserName=&Password=&EntityID=   (query string, sets a cookie)
  GET  /RestServices/QuickSearch/{EntityGUID}?SearchExp=term
  Phone terms must be digits only (also try 1 + 10 digits). WebAPI bearer tokens get 401 here.
  AboutTypeID: 1 Company, 2 Contact, 4 Position, 6 Candidate (server ignores the filter).

Improvements over the per-script copies: logins and results are shared across jobs
(one login per entity per process instead of per run), with a 10-minute result cache.

Layer: a client, like :mod:`.webapi`. Used by the precheck/duplicate-check services and by
``/api/search``. It never writes; it uses a user login (ERECRUIT_USER/PASS), not WebAPI tokens.
"""
from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import requests

from ..reference import ENTITY_GUIDS
from ..settings import env, quicksearch_host, settings
from .webapi import limiter_for

TIMEOUT = 45          # seconds; QuickSearch over all record types can be slow
CACHE_TTL = 600       # results reused for 10 min, so a re-run or a live run after a dry run is fast
SESSION_TTL = 1200    # re-login after 20 min, before the server-side session is likely to expire


@dataclass
class Hit:
    """One QuickSearch result row. ``via`` is the search term that found it (shown as "matched on")."""
    entity: str
    about: str
    ref: str
    name: str
    line: str
    status: str
    owner: str
    phone: str
    email: str
    via: str = ""

    @property
    def city_state(self) -> tuple[str, str]:
        """(city, ST) parsed from a LineDescription ending in ", City, ST"; ("", "") if it doesn't."""
        parts = [p.strip() for p in self.line.split(",")]
        if len(parts) >= 2 and re.fullmatch(r"[A-Za-z]{2}", parts[-1] or ""):
            return parts[-2], parts[-1].upper()
        return "", ""

    @property
    def contact_company(self) -> str:
        """Company name from a contact's LineDescription ("... (Company - Title)"); "" if absent."""
        m = re.search(r"\((.*)\)", self.line)
        return m.group(1).split(" - ")[0].strip() if m else ""

    def as_dict(self) -> dict:
        """JSON/table row used by /api/search and the duplicate-check reports."""
        city, state = self.city_state
        return {"entity": self.entity, "type": self.about, "id": self.ref, "name": self.name,
                "detail": self.line, "status": self.status, "owner": self.owner, "phone": self.phone,
                "email": self.email, "city": city, "state": state, "matched_on": self.via}


class QuickSearchError(RuntimeError):
    """Login or search failed. Callers must treat this as "unknown" (REVIEW), never as "no duplicate"."""
    pass


# Numeric character references (&#1; / &#x1;) and raw control bytes that make the XML parser fail.
_BAD_REF = re.compile(rb"&#(x[0-9a-fA-F]+|[0-9]+);")
_BAD_RAW = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml_safe(raw: bytes) -> bytes:
    """Erecruit records sometimes contain control characters (&#x1;) that are illegal in XML."""
    def ok(m):
        v = m.group(1)
        n = int(v[1:], 16) if v[:1] in (b"x", b"X") else int(v)
        return m.group(0) if n in (9, 10, 13) or n >= 32 else b""
    return _BAD_RAW.sub(b"", _BAD_REF.sub(ok, raw))


def clean_term(term: str) -> str:
    """QuickSearch rejects words shorter than 2 characters ("&", "J. F.")."""
    term = (term or "").strip()
    # Emails and phone digits are searched as-is; only names are split into words.
    if "@" in term or term.isdigit():
        return term
    words = re.sub(r"[&+/,()]", " ", term).split()
    return " ".join(w for w in words if len(w.strip(".-'")) >= 2)


class QuickSearch:
    """Shared, thread-safe client. Use :func:`quicksearch` to get the process-wide instance."""

    def __init__(self, environment: str = "production"):
        self.host = quicksearch_host(environment)
        self.limiter = limiter_for("qs:" + self.host, settings().quicksearch_rate)
        self._lock = threading.Lock()
        self._sessions: dict[str, tuple[requests.Session, float]] = {}
        self._cache: dict[tuple[str, str], tuple[float, list[Hit]]] = {}
        self.calls = 0

    @staticmethod
    def configured() -> bool:
        """True if a QuickSearch login is set in .env."""
        return bool(env("ERECRUIT_USER") and env("ERECRUIT_PASS"))

    def _login(self, entity: str) -> requests.Session:
        """New cookie session for one entity. The API takes credentials in the query string (its design)."""
        user, pw = env("ERECRUIT_USER"), env("ERECRUIT_PASS")
        if not (user and pw):
            raise QuickSearchError("QuickSearch login not configured: set ERECRUIT_USER / ERECRUIT_PASS in .env")
        s = requests.Session()
        s.headers.update({"Accept": "application/xml", "User-Agent": "erecruit-hub/1"})
        try:
            r = s.post(f"{self.host}/RestServices/Authenticate", timeout=TIMEOUT,
                       params={"UserName": user, "Password": pw, "EntityID": ENTITY_GUIDS[entity]})
        except requests.RequestException as e:
            # SECURITY: a requests error message contains the full URL, and this URL carries the password.
            # Re-raise with only the error type, and `from None` so the original (with the URL) isn't
            # chained into tracebacks, job logs or job.json.
            raise QuickSearchError(f"QuickSearch login to {self.host} failed: {type(e).__name__} "
                                   f"(network error; check the connection)") from None
        # A failed login can still be HTTP 200, so check the XML status rather than r.ok.
        if "<Status>1</Status>" not in (r.text or ""):
            raise QuickSearchError(f"QuickSearch login failed for {entity}: HTTP {r.status_code} {(r.text or '')[:200]}")
        return s

    def _session(self, entity: str, force: bool = False) -> requests.Session:
        """Cached login for the entity; ``force=True`` logs in again (used after an auth error)."""
        with self._lock:
            hit = self._sessions.get(entity)
            if hit and not force and time.time() - hit[1] < SESSION_TTL:
                return hit[0]
        # Login runs outside the lock (it's slow). Two threads may both log in; the later one simply wins.
        s = self._login(entity)
        with self._lock:
            self._sessions[entity] = (s, time.time())
        return s

    def search(self, term: str, entities: list[str]) -> list[Hit]:
        """Hits for ``term`` in each entity, from the 10-minute cache when possible.

        Raises QuickSearchError if a search fails; failures are not cached.
        """
        term = clean_term(term)
        if not term:
            return []
        out: list[Hit] = []
        for ent in entities:
            key = (ent, term.lower())
            with self._lock:
                c = self._cache.get(key)
            if c and time.time() - c[0] < CACHE_TTL:
                hits = c[1]
            else:
                hits = self._one(ent, term)
                with self._lock:
                    self._cache[key] = (time.time(), hits)
            out.extend(hits)
        return out

    def _one(self, ent: str, term: str) -> list[Hit]:
        """One uncached search with up to 3 attempts; every retry logs in again first."""
        for attempt in range(3):
            try:
                self.limiter.wait()
                r = self._session(ent, force=attempt > 0).get(
                    f"{self.host}/RestServices/QuickSearch/{ENTITY_GUIDS[ent]}",
                    params={"SearchExp": term}, timeout=TIMEOUT)
                with self._lock:
                    self.calls += 1
                root = ET.fromstring(_xml_safe(r.content))
                if root.tag == "ErrorResponse":
                    msg = (root.findtext(".//Message") or "").strip()
                    if "auth" in msg.lower() and attempt == 0:
                        continue          # session expired -> log in again
                    # Any other server message is a real failure and must surface (the row becomes REVIEW).
                    # A "missing ..." message is treated as "nothing found".
                    if msg and "missing" not in msg.lower():
                        raise QuickSearchError(f"QuickSearch {ent} '{term}': {msg}")
                    return []
                hits = []
                for q in root.iter("QuickSearchResult"):
                    t = lambda k: (q.findtext(k) or "").strip()  # noqa: E731
                    hits.append(Hit(ent, t("AboutTypeName"), t("ReferenceID"), t("FullName"),
                                    t("LineDescription"), t("RecordStatus"), t("OwnerName"),
                                    t("PrimaryPhone"), t("PrimaryEmail"), term))
                return hits
            except QuickSearchError:
                raise
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    raise QuickSearchError(f"QuickSearch {ent} '{term}' failed: {e}") from e
                time.sleep(2)
        return []


# One client per environment for the whole process, so logins and the result cache are shared by all jobs.
_instances: dict[str, QuickSearch] = {}
_inst_lock = threading.Lock()


def quicksearch(environment: str = "production") -> QuickSearch:
    """The shared QuickSearch client for ``environment`` (created on first use)."""
    with _inst_lock:
        if environment not in _instances:
            _instances[environment] = QuickSearch(environment)
        return _instances[environment]
