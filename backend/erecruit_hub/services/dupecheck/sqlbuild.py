"""Build ONE read-only candidate query (single result set) for a batch of inputs.

Every branch returns the same columns (all NVARCHAR) so the result can be read
straight from pyodbc, or saved from SSMS as one grid and re-imported.
Matching decisions are made in Python (matcher.py), not in SQL.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

COLS = [
    "Kind", "InKey", "CompanyID", "CompanyName", "Street1", "City", "PostalCode",
    "StateCode", "EntityGUID", "CoStatusID", "CoTypeID", "CoDateEntered", "CoMergedTo",
    "ContactID", "FirstName", "LastName", "Title", "Email", "PrimaryEmail",
    "AlternateEmail", "PrimaryPhone", "BusinessPhone", "CtStatusID", "CtDateEntered",
    "CtMergedTo", "OwnerUserID", "AboutTypeID", "ReferenceID", "CommTypeID", "CommValue",
]


@dataclass
class QuerySpec:
    co_name: list = field(default_factory=list)    # (InKey, LIKE pattern)
    co_addr: list = field(default_factory=list)    # (InKey, LIKE pattern, StateCode)
    co_id: list = field(default_factory=list)      # (InKey, CompanyID)
    ct_email: list = field(default_factory=list)   # (InKey, email lower)
    ct_phone: list = field(default_factory=list)   # (InKey, 10 digits)
    ct_name: list = field(default_factory=list)    # (InKey, last name)
    ct_domain: list = field(default_factory=list)  # (InKey, domain)

    def is_empty(self) -> bool:
        return not any((self.co_name, self.co_addr, self.co_id, self.ct_email,
                        self.ct_phone, self.ct_name, self.ct_domain))

    def extend(self, other: "QuerySpec") -> None:
        for f in self.__dataclass_fields__:
            getattr(self, f).extend(getattr(other, f))


def lit(v) -> str:
    return "N'" + str(v).replace("'", "''") + "'"


def nv(expr: str, n: int = 400) -> str:
    return f"CAST({expr} AS NVARCHAR({n}))"


def _null(n: int = 1) -> list[str]:
    return ["CAST(NULL AS NVARCHAR(400))"] * n


def company_cols(c="c", a="a", s="s") -> list[str]:
    return [
        nv(f"{c}.COMPANY_ID", 20), nv(f"{c}.NAME"), nv(f"{a}.Street1"), nv(f"{a}.City"),
        nv(f"{a}.PostalCode", 20), nv(f"{s}.StateCode", 10),
        nv(f"{c}.OwnerEntityID", 40), nv(f"{c}.StatusID", 20), nv(f"{c}.CompanyTypeID", 20),
        f"CONVERT(NVARCHAR(10), {c}.DATE_ENTERED, 23)", nv(f"{c}.IsMergedTo", 20),
    ]


def contact_cols(t="ct") -> list[str]:
    return [
        nv(f"{t}.CONTACT_ID", 20), nv(f"{t}.FIRST_NAME"), nv(f"{t}.LAST_NAME"), nv(f"{t}.TITLE"),
        nv(f"{t}.EMAIL"), nv(f"{t}.PrimaryEmail"), nv(f"{t}.AlternateEmail"),
        nv(f"{t}.PrimaryPhone", 60), nv(f"{t}.BUSINESS_PHONE", 60), nv(f"{t}.StatusID", 20),
        f"CONVERT(NVARCHAR(10), {t}.DATE_ENTERED, 23)", nv(f"{t}.IsMergedTo", 20),
        nv(f"{t}.OwnerUserID", 20),
    ]


def comm_cols(m="cm") -> list[str]:
    return [nv(f"{m}.AboutTypeID", 10), nv(f"{m}.ReferenceID", 20),
            nv(f"{m}.CommunicationTypeID", 10), nv(f"{m}.Value")]


NO_CONTACT = _null(13)
NO_COMM = _null(4)

COMPANY_JOIN = ("LEFT JOIN dbo.Addresses a ON a.AddressID = c.DefaultAddressID\n"
                "    LEFT JOIN dbo.States s ON s.StateID = a.StateID")
CONTACT_COMPANY_JOIN = ("LEFT JOIN dbo.COMPANY c ON c.COMPANY_ID = ct.COMPANY_ID\n"
                        "    " + COMPANY_JOIN)


def digits10(col: str) -> str:
    """SQL: last 10 digits of a phone column, extension removed."""
    x = f"REPLACE(REPLACE(LOWER(ISNULL({col}, N'')), N'ext', N'x'), N'#', N'x')"
    x = f"LEFT({x}, CHARINDEX(N'x', {x} + N'x') - 1)"
    for ch in [" ", "(", ")", "-", ".", "+", "/", ":"]:
        x = f"REPLACE({x}, N'{ch}', N'')"
    return f"RIGHT({x}, 10)"


def norm_email(col: str) -> str:
    return f"LOWER(LTRIM(RTRIM({col})))"


def email_domain_sql(col: str) -> str:
    return (f"LOWER(LTRIM(RTRIM(SUBSTRING({col}, CHARINDEX(N'@', {col}) + 1, 255))))")


def _select(kind: str, cols: list[str], body: str) -> str:
    return f"SELECT N'{kind}' AS Kind, i.InKey AS InKey,\n       " + ",\n       ".join(
        f"{expr} AS {name}" for expr, name in zip(cols, COLS[2:])) + f"\n  FROM {body}"


def _values_cte(name: str, colnames: list[str], rows: list[tuple]) -> str:
    vals = ",\n        ".join("(" + ", ".join(lit(v) for v in r) + ")" for r in rows)
    return (f"{name}({', '.join(colnames)}) AS (\n    SELECT * FROM (VALUES\n        {vals}\n"
            f"    ) v({', '.join(colnames)})\n)")


def build_query(spec: QuerySpec) -> str:
    ctes, parts = [], []
    co = company_cols()
    ct = contact_cols()
    cm = comm_cols()

    if spec.co_name:
        ctes.append(_values_cte("in_co_name", ["InKey", "Pat"], spec.co_name))
        parts.append(_select("CO_NAME", co + NO_CONTACT + NO_COMM,
                             "in_co_name i\n    JOIN dbo.COMPANY c ON c.NAME LIKE i.Pat\n    "
                             + COMPANY_JOIN))
    if spec.co_addr:
        ctes.append(_values_cte("in_co_addr", ["InKey", "Pat", "St"], spec.co_addr))
        parts.append(_select("CO_ADDR", co + NO_CONTACT + NO_COMM,
                             "in_co_addr i\n    JOIN dbo.Addresses a ON a.Street1 LIKE i.Pat\n"
                             "    JOIN dbo.States s ON s.StateID = a.StateID AND s.StateCode = i.St\n"
                             "    JOIN dbo.COMPANY c ON c.DefaultAddressID = a.AddressID"))
    if spec.co_id:
        ctes.append(_values_cte("in_co_id", ["InKey", "Cid"], spec.co_id))
        parts.append(_select("CO_ID", co + NO_CONTACT + NO_COMM,
                             "in_co_id i\n    JOIN dbo.COMPANY c ON "
                             "CAST(c.COMPANY_ID AS NVARCHAR(20)) = i.Cid\n    " + COMPANY_JOIN))
    if spec.ct_email:
        ctes.append(_values_cte("in_ct_email", ["InKey", "Em"], spec.ct_email))
        parts.append(_select(
            "CT_EMAIL", co + ct + NO_COMM,
            "in_ct_email i\n    JOIN dbo.CONTACT ct ON " + norm_email("ct.EMAIL") + " = i.Em OR "
            + norm_email("ct.PrimaryEmail") + " = i.Em OR " + norm_email("ct.AlternateEmail")
            + " = i.Em\n    " + CONTACT_COMPANY_JOIN))
        parts.append(_select(
            "CT_EMAIL_COMM", co + ct + cm,
            "in_ct_email i\n    JOIN dbo.Communications cm ON cm.CommunicationTypeID = 200 AND "
            + norm_email("cm.Value") + " = i.Em\n"
            "    LEFT JOIN dbo.CONTACT ct ON cm.AboutTypeID = 2 AND ct.CONTACT_ID = cm.ReferenceID\n    "
            + CONTACT_COMPANY_JOIN))
    if spec.ct_phone:
        ctes.append(_values_cte("in_ct_phone", ["InKey", "D10"], spec.ct_phone))
        parts.append(_select(
            "CT_PHONE_COMM", co + ct + cm,
            "in_ct_phone i\n    JOIN dbo.Communications cm ON cm.CommunicationTypeID IN (100, 103, 105)"
            " AND " + digits10("cm.Value") + " = i.D10\n"
            "    LEFT JOIN dbo.CONTACT ct ON cm.AboutTypeID = 2 AND ct.CONTACT_ID = cm.ReferenceID\n    "
            + CONTACT_COMPANY_JOIN))
        parts.append(_select(
            "CT_PHONE", co + ct + NO_COMM,
            "in_ct_phone i\n    JOIN dbo.CONTACT ct ON " + digits10("ct.PrimaryPhone")
            + " = i.D10 OR " + digits10("ct.BUSINESS_PHONE") + " = i.D10\n    "
            + CONTACT_COMPANY_JOIN))
    if spec.ct_name:
        ctes.append(_values_cte("in_ct_name", ["InKey", "Ln"], spec.ct_name))
        parts.append(_select(
            "CT_NAME", co + ct + NO_COMM,
            "in_ct_name i\n    JOIN dbo.CONTACT ct ON LTRIM(RTRIM(ct.LAST_NAME)) = i.Ln\n    "
            + CONTACT_COMPANY_JOIN))
    if spec.ct_domain:
        ctes.append(_values_cte("in_ct_dom", ["InKey", "Dom"], spec.ct_domain))
        parts.append(_select(
            "CT_DOMAIN", co + ct + NO_COMM,
            "in_ct_dom i\n    JOIN dbo.CONTACT ct ON ct.EMAIL LIKE N'%@%' AND "
            + email_domain_sql("ct.EMAIL") + " = i.Dom\n    " + CONTACT_COMPANY_JOIN))

    if not parts:
        return ""
    sql = ("SET NOCOUNT ON;\nWITH " + ",\n".join(ctes) + "\n"
           + "\nUNION ALL\n".join(parts) + "\nOPTION (RECOMPILE);\n")
    assert_read_only(sql)
    return sql


_FORBIDDEN = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|CREATE|EXEC|EXECUTE|"
                        r"TRUNCATE|INTO|GRANT|REVOKE|DENY|BACKUP|RESTORE|DBCC|SP_\w+|XP_\w+)\b",
                        re.I)


def assert_read_only(sql: str) -> None:
    """Refuse anything but SELECT/CTE. String literals are removed before checking."""
    code = re.sub(r"N?'(?:[^']|'')*'", "''", sql)
    code = re.sub(r"--[^\n]*", "", code)
    m = _FORBIDDEN.search(code)
    if m:
        raise RuntimeError(f"Refusing to run non read-only SQL (found '{m.group(0)}').")


SSMS_HEADER = """/* ======================================================================
   Erecruit Dupe Check - candidate query (READ ONLY - SELECT only)
   Input: {input}
   Generated: {when}

   How to use (fallback when Python can't connect to SQL):
     1. Open this file in SSMS, connected to the Erecruit read-only database.
     2. Run it (F5). One result grid comes back.
     3. Click the top-left corner of the grid -> right-click -> "Copy with Headers".
     4. Paste into a new Excel workbook at A1 and save it as:
          {export}
     5. In the Dupe Check window choose "Read SSMS export" (or CLI --from-export)
        with the same input file.
   ====================================================================== */
"""
