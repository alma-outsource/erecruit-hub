import shutil

from conftest import FIXTURES

from erecruit_hub.jobs import JobManager
from erecruit_hub.services import company_loader, precheck
from erecruit_hub.tables import read_table


def _run(tool_run, fixture, tmp_path, **params):
    src = tmp_path / fixture
    shutil.copy(FIXTURES / fixture, src)
    job = JobManager().run_sync("t", "t", {"_input": str(src), "dry_run": True, **params}, tool_run,
                                echo=lambda s: None)
    return job


def test_blocks_group_continuation_rows():
    t = read_table(FIXTURES / "companies.csv")
    rows = [(n, company_loader.normalize(r)) for n, r in zip(t.row_numbers, t.rows)]
    blocks, orphans = company_loader.build_blocks(rows)
    assert [b.company["CompanyName"] for b in blocks] == ["Acme Electric LLC", "Beta Fire"]
    assert [c["First"] for _, c in blocks[0].contacts] == ["Ann", "Bob"]
    assert blocks[0].company["PostalCode"] == "02134"       # leading zero restored
    assert orphans == []


def test_contact_before_company_is_reported_not_attached():
    t = read_table(FIXTURES / "orphan.csv")
    rows = [(n, company_loader.normalize(r)) for n, r in zip(t.row_numbers, t.rows)]
    blocks, orphans = company_loader.build_blocks(rows)
    assert len(blocks) == 1 and orphans[0]["Company"] == "NO_COMPANY"


def test_company_dry_run_sends_expected_requests(tmp_path):
    job = _run(company_loader.run, "companies.csv", tmp_path, precheck=False)
    assert job.status == "succeeded", job.error
    rows = {r["Row"]: r for r in job.rows}
    assert rows[2]["Company"] == "OK" and rows[2]["Address"] == "OK" and rows[2]["Tag"] == "OK"
    assert rows[3]["Company"] == "REUSED" and rows[3]["CompanyID"] == rows[2]["CompanyID"]
    assert rows[4]["CompanyName"] == "Beta Fire" and "Address" not in rows[4]
    preview = (job.dir / "dry_run_requests.txt").read_text()
    assert '"Value": "2125550100"' in preview                 # phone sent as digits
    assert '"RecruiterID": 103' in preview                     # Casey Merriman from the owner table
    assert '"StateID": ' in preview and '"PostalCode": "02134"' in preview
    assert "Added By API" in preview                           # contact audit note unchanged
    assert {"companies_created", "contacts_created"} <= set(job.summary)


def test_live_run_requires_confirmation(tmp_path):
    job = _run(company_loader.run, "companies.csv", tmp_path, precheck=False, dry_run=False)
    assert job.status == "failed" and "not confirmed" in job.error


class FakeQS:
    def __init__(self, hits):
        self.hits, self.calls = hits, 0

    def search(self, term, entities):
        return [h for h in self.hits if h.via == term or term.lower() in h.name.lower()]


def _hit(name, line, about="Company", entity="outsource", ref="1", via=""):
    from erecruit_hub.clients.quicksearch import Hit
    return Hit(entity, about, ref, name, line, "", "", "", "", via)


def test_precheck_company_same_name_same_state_is_exists():
    qs = FakeQS([_hit("Acme Electric, Inc.", "Boston, MA")])
    r = precheck.check_company(precheck.CompanyIn(1, "Acme Electric LLC", "", "Boston", "MA"), qs,
                               ["outsource"], "outsource")
    assert r.verdict == "EXISTS"


def test_precheck_company_other_entity_is_review():
    qs = FakeQS([_hit("Acme Electric", "Boston, MA", entity="crewforce")])
    r = precheck.check_company(precheck.CompanyIn(1, "Acme Electric", "", "Boston", "MA"), qs,
                               ["outsource", "crewforce"], "outsource")
    assert r.verdict == "REVIEW" and "Crewforce" in r.reason


def test_precheck_contact_failed_search_is_review_not_new():
    class Boom:
        def search(self, term, entities):
            raise RuntimeError("down")
    r = precheck.check_contact(precheck.ContactIn(1, "Ann", "Lee", ["ann@acme.com"], []), Boom(), ["outsource"])
    assert r.verdict == "REVIEW"


def test_live_run_without_token_fails_before_any_write(tmp_path, monkeypatch):
    monkeypatch.setenv("ERECRUIT_HOST", "https://example.invalid")
    import erecruit_hub.clients.webapi as w
    monkeypatch.setattr(w.requests, "Session", lambda: (_ for _ in ()).throw(AssertionError("no HTTP")))
    job = _run(company_loader.run, "companies.csv", tmp_path, precheck=False, dry_run=False, confirm_live=True)
    assert job.status == "failed" and "No WebAPI token" in job.error and job.rows == []


# ---- sheet-shape checks (wrong template / title rows / repeated companies) ----------------------------

def _warnings(job):
    return [line.msg for line in job.logs if line.level == "warn"]


def test_title_rows_above_header_are_skipped():
    t = read_table(FIXTURES / "wrong_template.csv")
    assert t.headers[:2] == ["Target", "Name"]
    assert t.row_numbers[0] == 4                     # still points at the real spreadsheet row


def test_people_sheet_in_company_loader_warns_in_dry_run(tmp_path):
    job = _run(company_loader.run, "wrong_template.csv", tmp_path, precheck=False)
    assert job.status == "succeeded", job.error
    warns = " ".join(_warnings(job))
    assert "Role" in warns and "Business email" in warns and "Office or main line" in warns
    assert "Notes" not in warns.split("would drop them:")[1].split(".")[0]    # harmless column not flagged
    assert "read as the company name" in warns
    assert "live run of this sheet will be refused" in warns


def test_people_sheet_in_company_loader_refuses_live_run(tmp_path):
    job = _run(company_loader.run, "wrong_template.csv", tmp_path, precheck=False,
               dry_run=False, confirm_live=True)
    assert job.status == "failed"
    assert "doesn't match this tool's template" in job.error and "nothing was changed" in job.error


def test_repeated_company_name_is_a_problem(tmp_path):
    src = tmp_path / "dupes.csv"
    src.write_text("CompanyName,Contact First Name,Contact Last Name\n"
                   "Acme Electric,Ann,Lee\nacme electric,Bob,Ray\nBeta Fire,,\n")
    job = JobManager().run_sync("t", "t", {"_input": str(src), "dry_run": False, "confirm_live": True,
                                           "precheck": False}, company_loader.run, echo=lambda s: None)
    assert job.status == "failed" and "Acme Electric (rows 2, 3)" in job.error


def test_template_sheet_has_no_shape_warnings(tmp_path):
    job = _run(company_loader.run, "companies.csv", tmp_path, precheck=False)
    assert job.status == "succeeded", job.error
    assert not [w for w in _warnings(job) if "template" in w or "refused" in w or "drop" in w]


def test_contact_loader_reports_ignored_columns():
    from erecruit_hub.services import contact_loader
    used, ignored = contact_loader.column_check(
        ["Company ID", "Contact 1 First Name", "Contact 1 Email", "Business email", "Notes"])
    assert used == {"Company ID": "CompanyID", "Contact 1 First Name": "Contact 1 First",
                    "Contact 1 Email": "Contact 1 Email"}
    assert ignored == ["Business email", "Notes"]
