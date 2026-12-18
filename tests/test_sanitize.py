import io
import json

import openpyxl
from conftest import FIXTURES
from fastapi.testclient import TestClient

from erecruit_hub.jobs import JobManager
from erecruit_hub.services import company_loader, contact_loader, sanitize

WRONG = FIXTURES / "wrong_template.csv"     # Target, Name, Role, Location, Office or main line, Business email


def _client():
    from erecruit_hub import jobs, main
    jobs._manager = None
    return TestClient(main.app, base_url="http://127.0.0.1:8765")


def test_mapping_reads_target_as_company_and_name_as_person():
    m = sanitize.analyze(WRONG)["mapping"]
    assert m["Target"] == "company" and m["Name"] == "full_name" and m["Role"] == "title"
    assert m["Office or main line"] == "company_phone" and m["Business email"] == "email"
    assert m["Location"] == "city_state" and m["Notes"] == ""


def test_bare_name_is_the_company_when_nothing_else_is():
    m = sanitize.suggest_mapping(["Name", "Phone", "Address"])
    assert m == {"Name": "company", "Phone": "company_phone", "Address": "address_full"}


def test_each_field_goes_to_one_column():
    m = sanitize.suggest_mapping(["Email", "Business email"])
    assert m == {"Email": "email", "Business email": ""}


def test_cleaning_splits_names_and_fills_city_state():
    recs = sanitize.clean_rows(WRONG, None, sanitize.analyze(WRONG)["mapping"])
    r = recs[0]
    assert (r.row, r.company, r.first, r.last) == (4, "Acme Electric", "Pat", "Doe")
    assert (r.city, r.state, r.company_phone, r.email) == ("Boston", "MA", "212-555-0100", "pat@acme.com")


def test_build_groups_contacts_under_one_company_row():
    recs = sanitize.clean_rows(WRONG, None, sanitize.analyze(WRONG)["mapping"])
    outs, _, _ = sanitize.build(recs)
    o = outs["load-companies"]
    assert [r["CompanyName"] for r in o.rows] == ["Acme Electric", "", "Beta Fire"]
    assert [r["Contact First Name"] for r in o.rows] == ["Pat", "Sam", "Lee"]
    # no street address in this sheet: flagged on the company row only
    assert o.cell_issues[0]["AddressLine1"].startswith("Required") and o.cell_issues[1] == {}


def _hit(id_, name, city, state, entity="outsource", status="Active"):
    return {"id": id_, "name": name, "entity": entity, "city": city, "state": state, "status": status, "owner": ""}


def _found(key, company, *hits):
    return {key: {"company": company, "search": company, "entity": "outsource", "error": "", "hits": list(hits)}}


def test_contacts_go_to_the_branch_in_their_city():
    recs = sanitize.clean_rows(WRONG, None, sanitize.analyze(WRONG)["mapping"])
    found = _found(recs[0].company_key, "Acme Electric",
                   _hit("555", "Acme Electric Inc", "Boston", "MA"), _hit("556", "Acme Electric Inc", "Worcester", "MA"))
    outs, _, offices = sanitize.build(recs, found)
    assert [r["CompanyName"] for r in outs["load-companies"].rows] == ["Beta Fire"]
    row = outs["load-contacts"].rows[0]
    assert row["CompanyID"] == "555" and row["Contact 1 First Name"] == "Pat" and row["Contact 2 First Name"] == "Sam"
    assert offices[0]["decision"] == "555" and [c["id"] for c in offices[0]["candidates"]] == ["555", "556"]


def test_no_branch_in_the_city_makes_a_new_branch_named_as_in_erecruit():
    recs = sanitize.clean_rows(WRONG, None, sanitize.analyze(WRONG)["mapping"])
    found = _found(recs[0].company_key, "Acme Electric", _hit("556", "Acme Electric Inc", "Worcester", "MA"))
    outs, _, offices = sanitize.build(recs, found)
    first = outs["load-companies"].rows[0]
    assert offices[0]["decision"] == "new" and "load-contacts" not in outs
    assert first["CompanyName"] == "Acme Electric Inc" and first["New Branch"] == "Yes" and first["City"] == "Boston"
    assert "sheet says 'Acme Electric'" in outs["load-companies"].cell_issues[0]["CompanyName"]


def test_two_records_in_one_city_or_do_not_service_wait_for_a_person():
    recs = sanitize.clean_rows(WRONG, None, sanitize.analyze(WRONG)["mapping"])
    two = _found(recs[0].company_key, "Acme Electric",
                 _hit("555", "Acme Electric", "Boston", "MA"), _hit("557", "Acme Electric", "Boston", "MA"))
    outs, notes, offices = sanitize.build(recs, two)
    assert offices[0]["decision"] == "" and "load-contacts" not in outs
    assert any(n["message"].startswith("Held") and n["rows"] == [4, 5] for n in notes)
    outs, _, _ = sanitize.build(recs, two, {offices[0]["key"]: "557"})      # the person picks one
    assert outs["load-contacts"].rows[0]["CompanyID"] == "557"
    dns = _found(recs[0].company_key, "Acme Electric", _hit("555", "Acme Electric", "Boston", "MA", status="Do Not Service"))
    assert sanitize.build(recs, dns)[2][0]["decision"] == ""


def test_bad_values_are_flagged_on_their_cell(tmp_path):
    src = tmp_path / "bad.csv"
    src.write_text("Company,First Name,Last Name,Email,Mobile,State\nAcme,Ann,Lee,not-an-email,123,Narnia\n")
    recs = sanitize.clean_rows(src, None, sanitize.analyze(src)["mapping"])
    o = sanitize.build(recs)[0]["load-companies"]
    iss = o.cell_issues[0]
    assert {"Contact Email", "Contact Mobile Phone", "State"} <= set(iss)


def _round_trip(tmp_path, output, tool_run):
    out = sanitize.write_output(output, [], tmp_path / "clean.xlsx")
    return JobManager().run_sync("t", "t", {"_input": str(out), "dry_run": True, "precheck": False}, tool_run,
                                 echo=lambda s: None)


def test_cleaned_files_pass_the_loaders_own_checks(tmp_path):
    recs = sanitize.clean_rows(WRONG, None, sanitize.analyze(WRONG)["mapping"])
    outs, _, _ = sanitize.build(recs, _found(recs[2].company_key, "Beta Fire", _hit("777", "Beta Fire", "Austin", "TX")))
    job = _round_trip(tmp_path, outs["load-companies"], company_loader.run)
    assert job.status == "succeeded", job.error
    assert not [line for line in job.logs if "refused" in line.msg or "drop them" in line.msg]
    assert job.summary.get("contacts_created") == 2
    job = _round_trip(tmp_path, outs["load-contacts"], contact_loader.run)
    assert job.status == "succeeded", job.error
    assert not [line for line in job.logs if "refused" in line.msg or "drop them" in line.msg]


def test_api_analyze_preview_and_build():
    c = _client()
    data = WRONG.read_bytes()
    a = c.post("/api/sanitize/analyze", files={"file": ("p.csv", data, "text/csv")}).json()
    assert a["header_row"] == 3 and a["mapping"]["Target"] == "company"
    form = {"mapping": json.dumps(a["mapping"]), "default_owner": "Casey Merriman"}
    p = c.post("/api/sanitize/preview", files={"file": ("p.csv", data, "text/csv")}, data=form).json()
    assert [o["tool"] for o in p["outputs"]] == ["load-companies"] and p["records"] == 3 and p["offices"] == []
    assert p["outputs"][0]["rows"][0]["Company and Contact Owner"] == "Casey Merriman"
    r = c.post("/api/sanitize/build", files={"file": ("p.csv", data, "text/csv")},
               data={**form, "tool": "load-companies"})
    assert r.status_code == 200 and "p_load-companies_clean.xlsx" in r.headers["content-disposition"]
    wb = openpyxl.load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Template", "Problems"]
    r = c.post("/api/sanitize/build", files={"file": ("p.csv", data, "text/csv")},
               data={**form, "tool": "load-contacts"})
    assert r.status_code == 400


def test_cleaning_rules_from_sales_ops(tmp_path):
    src = tmp_path / "ops.csv"
    src.write_text(
        "Company Name,Contact Name,Role,Office address,Business direct,Office or main line,Business email\n"
        "IES,Tupac Antonio Quintanilla,VP Operations,\"Conyers, GA (street address not published by IES)\","
        "214-357-5697 ext. 10449,,info@ies.com\n"
        "IES,Ann Lee,Electrical Foreman,\"1 Main St, Conyers, GA 30012\",,770-555-0100,ann@ies.com\n"
        "IES,Bob Ray,Talent Acquisition,\"1 Main St, Conyers, GA 30012\",,,bob@ies.com\n"
        "IES,Ann Lee,Electrical Foreman,\"1 Main St, Conyers, GA 30012\",,,ANN@ies.com\n"
        "IES,Cy Doe,Estimator,\"1 Main St, Conyers, GA 30012\",,,cy@ies.com\n")
    recs = sanitize.clean_rows(src, None, sanitize.analyze(src)["mapping"])
    a, b, c, _, d = recs
    assert (a.first, a.last) == ("Tupac", "Antonio Quintanilla")          # split on the first space
    assert a.work_phone == "214-357-5697"                                   # extension dropped
    assert a.email == "" and "Generic" in a.issues["email"]                 # info@ left out
    assert a.address1 == "" and "No street" in a.issues["address1"] and (a.city, a.state) == ("Conyers", "GA")
    assert b.work_phone == "770-555-0100"                                   # falls back to the office line
    assert [r.contact_type for r in (a, b, c, d)] == ["Decision Maker", "Field Supervisor", "Human Resources", "Influencer"]
    outs, notes, _ = sanitize.build(recs)
    assert any("already on row" in n["message"] for n in notes)             # repeated Ann Lee left out
    # two offices -> two new companies; contacts at one office share it
    assert [r["City"] for r in outs["load-companies"].rows if r["CompanyName"]] == ["Conyers", "Conyers"]
    assert sum(1 for r in outs["load-companies"].rows if r["Contact First Name"]) == 4


def test_precheck_same_name_other_city_is_review_not_exists():
    from erecruit_hub.services import precheck
    from test_loaders import FakeQS, _hit as qs_hit
    qs = FakeQS([qs_hit("Adams Electric", "Durham, NC")])
    r = precheck.check_company(precheck.CompanyIn(1, "Adams Electric", "", "Raleigh", "NC"), qs, ["outsource"], "outsource")
    assert r.verdict == "REVIEW" and "other city (Durham)" in r.reason


def test_city_spellings_match_but_nearby_cities_do_not():
    assert sanitize.same_city("St. Petersburg", "Saint Petersburg") and sanitize.same_city("St.Petersburg", "St Petersburg")
    assert sanitize.same_city("Salt Lake City", "Salt Lake")
    assert not sanitize.same_city("Raleigh", "Durham") and not sanitize.same_city("", "")
