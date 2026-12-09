"""Read-only access to the Erecruit SQL database (pyodbc) and SSMS export reading."""
from __future__ import annotations

import csv
import os
from pathlib import Path

from .config import load_env
from .normalize import clean
from .sqlbuild import COLS, assert_read_only

PREFERRED_DRIVERS = ["ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server",
                     "ODBC Driver 13 for SQL Server", "SQL Server Native Client 11.0",
                     "SQL Server"]


def connection_string(mask_password: bool = False) -> str:
    import pyodbc
    load_env()
    server = os.environ.get("ERECRUIT_SQL_SERVER", "").strip()
    database = os.environ.get("ERECRUIT_SQL_DB", "").strip()
    if not server or not database:
        raise RuntimeError("Set ERECRUIT_SQL_SERVER and ERECRUIT_SQL_DB in the .env file "
                           "(copy .env.example to .env).")
    driver = os.environ.get("ERECRUIT_SQL_DRIVER", "").strip()
    installed = pyodbc.drivers()
    if not driver:
        driver = next((d for d in PREFERRED_DRIVERS if d in installed), "")
    if not driver:
        raise RuntimeError(f"No SQL Server ODBC driver found. Installed drivers: {installed}")
    parts = [f"DRIVER={{{driver}}}", f"SERVER={server}", f"DATABASE={database}"]
    if os.environ.get("ERECRUIT_SQL_TRUSTED", "1").strip() in {"1", "yes", "true"}:
        parts.append("Trusted_Connection=yes")
    else:
        user = os.environ.get("ERECRUIT_SQL_USER", "")
        pwd = os.environ.get("ERECRUIT_SQL_PASSWORD", "")
        parts += [f"UID={user}", f"PWD={'****' if mask_password else pwd}"]
    if driver.startswith("ODBC Driver"):
        parts.append("ApplicationIntent=ReadOnly")
        parts.append(f"Encrypt={os.environ.get('ERECRUIT_SQL_ENCRYPT', 'yes')}")
        if os.environ.get("ERECRUIT_SQL_TRUST_CERT", "yes").lower() in {"1", "yes", "true"}:
            parts.append("TrustServerCertificate=yes")
    return ";".join(parts) + ";"


def connect():
    import pyodbc
    timeout = int(os.environ.get("ERECRUIT_SQL_TIMEOUT", "15"))
    conn = pyodbc.connect(connection_string(), timeout=timeout, autocommit=True,
                          readonly=True)
    conn.timeout = int(os.environ.get("ERECRUIT_SQL_QUERY_TIMEOUT", "600"))
    return conn


def run_query(conn, sql: str) -> list[dict]:
    assert_read_only(sql)
    cur = conn.cursor()
    cur.execute(sql)
    # skip any non-result statements (SET NOCOUNT etc.)
    while cur.description is None and cur.nextset():
        pass
    if cur.description is None:
        return []
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, (clean(v) for v in r))) for r in cur.fetchall()]
    cur.close()
    return rows


def read_export(path: Path) -> list[dict]:
    """Read the SSMS result grid saved as xlsx or csv (with or without headers)."""
    path = Path(path)
    if path.suffix.lower() in {".xlsx", ".xlsm"}:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws = wb.worksheets[0]
        data = [[clean(v) for v in r] for r in ws.iter_rows(values_only=True)]
    else:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as f:
            data = [[clean(v) for v in r] for r in csv.reader(f)]
    data = [r for r in data if any(r)]
    if not data:
        return []
    if data[0] and data[0][0].lower() == "kind":
        header = data[0]
        data = data[1:]
    else:
        header = COLS
    if len(header) < len(COLS):
        raise ValueError(f"Export has {len(header)} columns, expected {len(COLS)}. "
                         "Use 'Copy with Headers' on the whole grid.")
    return [dict(zip(header, r)) for r in data]
