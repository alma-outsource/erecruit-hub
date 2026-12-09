"""Spreadsheet lookup tables (owners, states, position tables), loaded once and cached.

The old scripts re-read these workbooks on every run and each folder had its own
copy. Now there is one copy in data/lookups/, re-read only when the file changes.

Layer: beside :mod:`.reference` (static IDs); services call these functions for tables that people
edit in Excel. Lookups by name are case- and whitespace-insensitive (see ``_norm``).
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path

from .settings import LOOKUP_DIR
from .tables import read_table

# filename -> (file modified time, built value). Shared by all jobs; the lock guards the dict only.
_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _cached(filename: str, build):
    """``build(rows)`` for a lookup workbook, rebuilt only when the file's modified time changes.

    Editing the xlsx takes effect on the next call, without restarting the app.
    """
    path = LOOKUP_DIR / filename
    if not path.exists():
        raise FileNotFoundError(f"Lookup table missing: {path}")
    mtime = path.stat().st_mtime
    with _lock:
        hit = _cache.get(filename)
        if hit and hit[0] == mtime:
            return hit[1]
    # Built outside the lock: two threads may build at once on a cache miss, which is harmless.
    value = build(read_table(path).rows)
    with _lock:
        _cache[filename] = (mtime, value)
    return value


@dataclass
class Owners:
    """Owner (recruiter) table: normalized name -> Recruiter ID, and ID -> display name."""
    by_name: dict[str, int]
    by_id: dict[int, str]

    def resolve(self, value) -> int | None:
        """Owner name (as in the table) or a numeric Recruiter ID."""
        s = str(value or "").strip()
        if not s:
            return None
        # Excel often stores IDs as floats, so "1027.0" is accepted as ID 1027.
        if s.removesuffix(".0").isdigit():
            return int(s.removesuffix(".0"))
        return self.by_name.get(_norm(s))

    def name(self, rid) -> str:
        """Display name for a Recruiter ID; "Recruiter N" if it is not in the table."""
        try:
            return self.by_id.get(int(rid), f"Recruiter {rid}")
        except (TypeError, ValueError):
            return str(rid or "")


def owners() -> Owners:
    """Owners from "Table of Owner IDs.xlsx" (either column spelling is accepted)."""
    def build(rows):
        by_name, by_id = {}, {}
        for r in rows:
            name = r.get("Owner Name") or r.get("Name")
            rid = r.get("Recruiter ID") or r.get("RecruiterID")
            try:
                rid = int(str(rid).removesuffix(".0"))
            except (TypeError, ValueError):
                continue
            if name:
                by_name[_norm(name)] = rid
                # The first row for an ID gives its display name; later rows only add names for it.
                by_id.setdefault(rid, re.sub(r"\s+", " ", str(name)).strip())
        return Owners(by_name, by_id)
    return _cached("Table of Owner IDs.xlsx", build)


def states() -> dict[str, int]:
    """StateID keyed by both code ('NY') and lower-case name ('new york')."""
    def build(rows):
        out = {}
        for r in rows:
            try:
                sid = int(str(r.get("StateID")).removesuffix(".0"))
            except (TypeError, ValueError):
                continue
            if r.get("StateCode"):
                out[str(r["StateCode"]).strip().upper()] = sid
            if r.get("Name"):
                out[_norm(r["Name"])] = sid
        return out
    return _cached("Table of State IDs.xlsx", build)


def state_id(value) -> int | None:
    """Erecruit StateID for a state code or full name, or None if unknown."""
    s = str(value or "").strip()
    table = states()
    return table.get(s.upper()) or table.get(_norm(s))


@dataclass
class PositionTables:
    """The four tables the position loader needs; all keyed by normalized name."""
    owners: dict[str, dict]
    types: dict[str, int]
    folder_groups: dict[str, int]
    sources: dict[str, int]


def position_tables() -> PositionTables:
    """Load (or reuse) the position owner/department, type, folder-group and source tables."""
    def owners_(rows):
        out = {}
        for r in rows:
            name = _norm(r.get("FullName"))
            if not name or r.get("HR_REP_ID") in (None, ""):
                continue
            # The table is a SQL export: a missing department appears as the text "NULL".
            dept = r.get("DefaultDepartmentID")
            dept = None if dept in (None, "") or str(dept).upper() == "NULL" else int(str(dept).removesuffix(".0"))
            out[name] = {"hr_rep_id": int(str(r["HR_REP_ID"]).removesuffix(".0")), "department_id": dept}
        return out

    def types_(rows):
        return {_norm(r.get("Position Type Name")): int(str(r["POSITIONTYPEID"]).removesuffix(".0"))
                for r in rows if r.get("POSITIONTYPEID") not in (None, "")}

    def groups_(rows):
        out = {}
        for r in rows:
            # Folder groups are identified by "department | category | folder group" together;
            # the first ID listed for a combination wins.
            parts = [str(r.get(k) or "").strip() for k in ("DEPT Name", "CAT_NAME", "FOLDER_GROUP")]
            if all(parts) and r.get("FOLDER_GROUP_ID") not in (None, ""):
                out.setdefault(_norm(" | ".join(parts)), int(str(r["FOLDER_GROUP_ID"]).removesuffix(".0")))
        return out

    def sources_(rows):
        return {_norm(r.get("Name")): int(str(r["SourceID"]).removesuffix(".0"))
                for r in rows if r.get("SourceID") not in (None, "")}

    return PositionTables(
        owners=_cached("Table of Position Owner and Primary Department ID.xlsx", owners_),
        types=_cached("Table of Position Type.xlsx", types_),
        folder_groups=_cached("Table of Folder Groups.xlsx", groups_),
        sources=_cached("Table of Position Source.xlsx", sources_),
    )


def lookup_files() -> list[Path]:
    """All lookup workbooks in data/lookups/."""
    return sorted(LOOKUP_DIR.glob("*.xlsx"))
