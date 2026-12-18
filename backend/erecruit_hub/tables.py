"""Read any xlsx/csv into rows, and write the styled result workbooks every tool produces.

Layer: a utility under services (and used by :mod:`.lookups` and ``/api/files/inspect``). It knows
nothing about Erecruit except the verdict colours. openpyxl is imported lazily inside functions so
CSV-only paths and app start-up stay fast.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

HEAD_FILL = "1F4E79"     # dark blue header row
# Row colour by the verdict's first word: green = new, red/pink = exists or failed, yellow = review.
VERDICT_FILLS = {
    "NEW": "C6EFCE", "New": "C6EFCE",
    "EXISTS": "F8CBAD", "Exists": "F8CBAD",
    "REVIEW": "FFF2CC", "Review": "FFF2CC",
    "FAILED": "F8CBAD", "ERROR": "F8CBAD", "False": "FCE4E4", "STOPPED": "F8CBAD",
}


def cell_str(v: Any) -> str:
    """Spreadsheet cell -> clean string (floats like 2125551212.0 lose the .0)."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v).strip()


def header_key(h: Any) -> str:
    """Normalized header for matching: "Company ID", "company_id" and "CompanyID" all become "companyid"."""
    return re.sub(r"[^a-z0-9]", "", cell_str(h).lower())


@dataclass
class Table:
    """A sheet read by :func:`read_table`. Cell values are kept raw; use :func:`cell_str` to clean them."""
    sheet: str
    headers: list[str]
    rows: list[dict[str, Any]]          # raw cell values keyed by header text
    row_numbers: list[int] = field(default_factory=list)   # spreadsheet row of each entry

    def column(self, *aliases: str) -> str | None:
        """First header whose normalized text matches one of the aliases."""
        keys = {header_key(a) for a in aliases}
        return next((h for h in self.headers if header_key(h) in keys), None)


def list_sheets(path: Path) -> list[str]:
    """Visible sheet names of an Excel file ([] for CSV), for the sheet picker in the UI."""
    if Path(path).suffix.lower() not in {".xlsx", ".xlsm"}:
        return []
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True)
    try:
        return [ws.title for ws in wb.worksheets if ws.sheet_state == "visible"]
    finally:
        wb.close()


def find_header_row(raw: list[list[Any]], look_ahead: int = 20) -> int | None:
    """Index of the header row: the first row with two or more filled cells.

    Rows above it with a single filled cell are banner titles or notes ("OUTSOURCE | DATA CENTER
    PROSPECTS") and are skipped. Only the first `look_ahead` non-empty rows are searched; a sheet with no
    such row (a one-column list) falls back to its first non-empty row. None for an empty sheet.
    """
    first = None
    seen = 0
    for i, r in enumerate(raw):
        filled = sum(1 for c in r if cell_str(c))
        if not filled:
            continue
        if first is None:
            first = i
        if filled >= 2:
            return i
        seen += 1
        if seen >= look_ahead:
            break
    return first


def read_table(path: Path, sheet: str | None = None) -> Table:
    """Header = first row with two or more filled cells (title rows above it are skipped, see
    :func:`find_header_row`). Fully blank rows are dropped."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext in {".csv", ".txt"}:
        # utf-8-sig strips the BOM Excel adds; errors="replace" keeps odd bytes from failing the whole file.
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            raw = [list(r) for r in csv.reader(f)]
        sheet_name = path.stem
    elif ext in {".xlsx", ".xlsm"}:
        import openpyxl
        # data_only: read the cached results of formulas, not the formula text.
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            if sheet:
                if sheet not in wb.sheetnames:
                    raise ValueError(f"Sheet {sheet!r} not found. Sheets: {wb.sheetnames}")
                ws = wb[sheet]
            else:  # first *visible* sheet, not whichever was active when saved
                ws = next((w for w in wb.worksheets if w.sheet_state == "visible"), wb.worksheets[0])
            sheet_name = ws.title
            raw = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
    elif ext == ".xls":
        raise ValueError("Old .xls format: open it in Excel and Save As .xlsx first.")
    else:
        raise ValueError(f"Unsupported file type: {ext or '(none)'}")

    start = find_header_row(raw)
    if start is None:
        return Table(sheet_name, [], [], [])
    headers = [cell_str(h) for h in raw[start]]
    # make duplicate / blank headers unique so no column is silently lost
    seen: dict[str, int] = {}
    for i, h in enumerate(headers):
        h = h or f"Column{i + 1}"
        if h in seen:
            seen[h] += 1
            h = f"{h}_{seen[h]}"
        else:
            seen[h] = 1
        headers[i] = h
    # Remember each row's spreadsheet row number so results can point the user back to the source row.
    rows, numbers = [], []
    for offset, r in enumerate(raw[start + 1:], start=start + 2):
        if not any(cell_str(c) for c in r):
            continue
        rows.append({headers[i]: (r[i] if i < len(r) else None) for i in range(len(headers))})
        numbers.append(offset)
    return Table(sheet_name, headers, rows, numbers)


def write_xlsx(path: Path, sheets: Iterable[tuple[str, list[str], list[dict]]],
               verdict_column: str | None = None) -> Path:
    """sheets = [(title, columns, rows)]. Blue header, frozen row, filters, verdict colouring."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    for title, cols, rows in sheets:
        ws = wb.create_sheet(title[:31])     # Excel's sheet-name limit
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor=HEAD_FILL)
        vidx = cols.index(verdict_column) if verdict_column in cols else None
        for r in rows:
            ws.append([_xl(r.get(c)) for c in cols])
            if vidx is not None:
                fill = VERDICT_FILLS.get(str(r.get(verdict_column) or "").split(" ")[0])
                if fill:
                    for c in ws[ws.max_row]:
                        c.fill = PatternFill("solid", fgColor=fill)
        for i, c in enumerate(cols, start=1):
            # Fit columns to content, sampling the first 500 rows to keep big files quick; clamp to 8-60.
            width = max([len(str(c))] + [len(str(r.get(c) or "")) for r in rows[:500]]) + 2
            ws.column_dimensions[get_column_letter(i)].width = min(max(width, 8), 60)
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = ws.dimensions
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def write_csv(path: Path, cols: list[str], rows: list[dict]) -> Path:
    """Plain CSV of ``rows`` in ``cols`` order; keys not in ``cols`` are dropped."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def _xl(v):
    """Make a value storable in a cell: lists become "a; b", dicts their text form."""
    if isinstance(v, (list, tuple)):
        return "; ".join(str(x) for x in v)
    if isinstance(v, dict):
        return str(v)
    return v
