"""Every tool has a downloadable template, and each template's headers are understood by its own tool."""
import io

import pytest
from fastapi.testclient import TestClient

from erecruit_hub.services import address_validation, company_loader, contact_loader
from erecruit_hub.services.dupecheck import inputs as dupe_inputs
from erecruit_hub.tables import header_key, read_table
from erecruit_hub.templates import TEMPLATES
from erecruit_hub.tools import TOOLS

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _client():
    from erecruit_hub import jobs, main
    jobs._manager = None
    return TestClient(main.app, base_url="http://127.0.0.1:8765")


def test_every_tool_has_a_template():
    assert set(TEMPLATES) == set(TOOLS)


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_template_download_is_header_only_and_suggests_its_tool(tool, tmp_path):
    c = _client()
    r = c.get(f"/api/tools/{tool}/template")
    assert r.status_code == 200 and r.headers["content-type"].startswith(XLSX)
    assert f"{tool}_template.xlsx" in r.headers["content-disposition"]
    path = tmp_path / f"{tool}.xlsx"
    path.write_bytes(r.content)
    t = read_table(path)                       # first visible sheet, as the tools read it
    assert t.sheet == "Template" and t.rows == []   # no sample rows that could get loaded
    assert t.headers == [col.header for col in TEMPLATES[tool]]
    with open(path, "rb") as f:
        info = c.post("/api/files/inspect", files={"file": (path.name, f, XLSX)}).json()
    assert info["suggested_tool"] == tool
    assert "Instructions" in info["sheets"]


def test_unknown_tool_template_is_404():
    assert _client().get("/api/tools/nope/template").status_code == 404


def test_loader_templates_use_headers_the_loaders_recognise():
    for col in TEMPLATES["load-companies"]:
        assert header_key(col.header) in company_loader.ALIASES, col.header
    for col in TEMPLATES["validate-addresses"]:
        k = header_key(col.header)
        assert any(k in a for a in address_validation.ALIASES.values()), col.header
    for col in TEMPLATES["dupe-check"]:
        assert dupe_inputs.hkey(col.header) in dupe_inputs.ALIAS_LOOKUP, col.header
    # contacts: every "Contact N ..." header must be picked up as a slot field
    headers = [c.header for c in TEMPLATES["load-contacts"]]
    slot_headers = [h for h in headers if h.startswith("Contact ")]
    assert all(contact_loader.WIDE.match(header_key(h)) for h in slot_headers)


def test_template_writes_to_a_stream():
    from erecruit_hub.templates import write_template
    buf = io.BytesIO()
    write_template("update-owners", buf)
    assert buf.getvalue()[:2] == b"PK"
