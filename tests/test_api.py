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
