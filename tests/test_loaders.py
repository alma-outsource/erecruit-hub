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
