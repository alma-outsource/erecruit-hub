import json
import time

from conftest import FIXTURES
from fastapi.testclient import TestClient


def _client():
    from erecruit_hub import jobs, main
    jobs._manager = None
    return TestClient(main.app, base_url="http://127.0.0.1:8765")


def _wait(c, job_id):
    for _ in range(100):
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_meta_lists_every_tool_and_lookups():
    m = _client().get("/api/meta").json()
    assert {t["name"] for t in m["tools"]} >= {"dupe-check", "load-companies", "load-contacts", "update-owners"}
    assert any(o == "Casey Merriman" for o in m["lookups"]["owners"])


def test_meta_shows_the_signed_in_user_only_on_the_hosted_app(monkeypatch):
    monkeypatch.delenv("HUB_TRUST_USER_HEADER", raising=False)
    assert _client().get("/api/meta", headers={"X-Hub-User": "pat@example.com"}).json()["user"] is None
    monkeypatch.setenv("HUB_TRUST_USER_HEADER", "1")
    u = _client().get("/api/meta", headers={"X-Hub-User": "Pat@Example.com", "X-Hub-User-Name": "Pat"}).json()["user"]
    assert u == {"name": "Pat", "email": "pat@example.com"}


def test_inspect_suggests_tool():
    c = _client()
    with open(FIXTURES / "companies.csv", "rb") as f:
        r = c.post("/api/files/inspect", files={"file": ("companies.csv", f, "text/csv")}).json()
    assert r["row_count"] == 3 and r["suggested_tool"] == "load-companies"


def test_job_lifecycle_dry_run_then_download():
    c = _client()
    with open(FIXTURES / "companies.csv", "rb") as f:
        j = c.post("/api/tools/load-companies/jobs",
                   files={"file": ("companies.csv", f, "text/csv")},
                   data={"params": json.dumps({"dry_run": True, "precheck": False})}).json()
    done = _wait(c, j["id"])
    assert done["status"] == "succeeded", done["error"]
    assert done["row_count"] == 3 and "dry_run_requests.txt" in done["artifacts"]
    assert c.get(f"/api/jobs/{j['id']}/files/dry_run_requests.txt").status_code == 200
    assert c.get(f"/api/jobs/{j['id']}/files/..%2F..%2Fsecret").status_code == 404


def test_live_without_confirmation_is_rejected():
    c = _client()
    with open(FIXTURES / "companies.csv", "rb") as f:
        r = c.post("/api/tools/load-companies/jobs", files={"file": ("companies.csv", f, "text/csv")},
                   data={"params": json.dumps({"dry_run": False})})
    assert r.status_code == 400


def test_rerun_copies_input_and_overrides_mode():
    c = _client()
    with open(FIXTURES / "companies.csv", "rb") as f:
        j = c.post("/api/tools/load-companies/jobs", files={"file": ("companies.csv", f, "text/csv")},
                   data={"params": json.dumps({"dry_run": True, "precheck": False})}).json()
    _wait(c, j["id"])
    assert c.post(f"/api/jobs/{j['id']}/rerun", json={"dry_run": False}).status_code == 400
    r = c.post(f"/api/jobs/{j['id']}/rerun", json={"dry_run": True}).json()
    assert _wait(c, r["id"])["status"] == "succeeded"


def _start(c, headers=None):
    with open(FIXTURES / "companies.csv", "rb") as f:
        return c.post("/api/tools/load-companies/jobs", files={"file": ("companies.csv", f, "text/csv")},
                      data={"params": json.dumps({"dry_run": True, "precheck": False})}, headers=headers or {}).json()


def test_hosted_app_records_the_signed_in_user_on_jobs_and_reruns(monkeypatch):
    monkeypatch.setenv("HUB_TRUST_USER_HEADER", "1")
    c = _client()
    j = _wait(c, _start(c, {"X-Hub-User": "Pat@Example.com", "X-Hub-User-Name": "Pat%20Jos%C3%A9"})["id"])
    assert (j["run_by"], j["run_by_email"]) == ("Pat José", "pat@example.com")
    r = c.post(f"/api/jobs/{j['id']}/rerun", json={"dry_run": True}, headers={"X-Hub-User": "sam@example.com"}).json()
    assert r["run_by"] == "sam@example.com"
    # history survives a restart with the name
    from erecruit_hub import jobs
    jobs._manager = None
    assert c.get(f"/api/jobs/{j['id']}").json()["run_by"] == "Pat José"
    assert [x["id"] for x in c.get("/api/jobs?run_by=Pat José").json()] == [j["id"]]


def test_local_app_ignores_the_user_header(monkeypatch):
    monkeypatch.delenv("HUB_TRUST_USER_HEADER", raising=False)
    monkeypatch.setattr("getpass.getuser", lambda: "alma")
    c = _client()
    j = _wait(c, _start(c, {"X-Hub-User": "someone-else@example.com"})["id"])
    assert j["run_by"] == "alma"


def test_job_log_download_lists_every_job(monkeypatch):
    monkeypatch.setenv("HUB_TRUST_USER_HEADER", "1")
    c = _client()
    j = _wait(c, _start(c, {"X-Hub-User": "pat@example.com"})["id"])
    r = c.get("/api/jobs/log.xlsx")
    assert r.status_code == 200
    import io
    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(r.content)).active
    head = [c.value for c in ws[1]]
    row = dict(zip(head, [c.value for c in ws[2]]))
    assert row["Run by"] == "pat@example.com" and row["Email"] == "pat@example.com" and row["Job ID"] == j["id"] and row["Mode"] == "Dry run"


def test_image_trusts_the_worker_headers():
    from conftest import ROOT
    assert "HUB_TRUST_USER_HEADER=1" in (ROOT / "Dockerfile").read_text(encoding="utf-8")
