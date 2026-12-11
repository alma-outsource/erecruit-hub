"""R2 job-history mirror (storage.py), tested against an in-memory fake of the S3 client."""
import shutil
import time
from pathlib import Path

from conftest import FIXTURES
from fastapi.testclient import TestClient


class FakeS3:
    """Just the boto3 calls JobStore uses, storing objects in a dict."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.uploads = 0

    def upload_file(self, filename, bucket, key):
        self.objects[key] = Path(filename).read_bytes()
        self.uploads += 1

    def download_file(self, bucket, key, filename):
        Path(filename).write_bytes(self.objects[key])

    def get_paginator(self, name):
        store = self

        class P:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in sorted(store.objects) if k.startswith(Prefix)]}
        return P()


def test_not_configured_means_local_mode():
    from erecruit_hub import storage
    assert storage.job_store() is None


def test_sync_uploads_only_changed_files_and_skips_tmp(tmp_path):
    from erecruit_hub.storage import JobStore
    s3 = FakeS3()
    d = tmp_path / "20260101-000000-abc123"
    d.mkdir()
    (d / "job.json").write_text("{}")
    (d / "input_x.csv").write_text("a,b")
    (d / "job.json.tmp").write_text("partial")
    store = JobStore(s3, "b")
    store.sync_dir(d)
    assert set(s3.objects) == {f"jobs/{d.name}/job.json", f"jobs/{d.name}/input_x.csv"}
    store.sync_dir(d)
    assert s3.uploads == 2                      # nothing changed, nothing re-sent
    (d / "job.json").write_text('{"status": "succeeded"}')
    store.sync_dir(d)
    assert s3.uploads == 3


def test_restore_ignores_path_tricks(tmp_path):
    from erecruit_hub.storage import JobStore
    s3 = FakeS3()
    s3.objects = {"jobs/a/job.json": b"{}", "jobs/../evil": b"x", "jobs/a/b/c": b"x", "jobs/x/..": b"x"}
    n = JobStore(s3, "b").restore(tmp_path)
    assert n == 1 and (tmp_path / "a" / "job.json").exists()
    assert not (tmp_path.parent / "evil").exists()


def test_history_survives_a_fresh_disk(monkeypatch, tmp_path):
    """Run a job, wipe the work dir (container slept), start again: the job and its files come back."""
    from erecruit_hub import jobs, main, settings, storage
    s3 = FakeS3()
    monkeypatch.setattr(storage, "job_store", lambda: storage.JobStore(s3, "b"))
    monkeypatch.setattr(jobs, "job_store", lambda: storage.JobStore(s3, "b"))
    jobs._manager = None
    c = TestClient(main.app, base_url="http://127.0.0.1:8765")
    with open(FIXTURES / "companies.csv", "rb") as f:
        j = c.post("/api/tools/load-companies/jobs", files={"file": ("companies.csv", f, "text/csv")},
                   data={"params": '{"dry_run": true}'}).json()
    for _ in range(100):
        done = c.get(f"/api/jobs/{j['id']}").json()
        if done["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert done["status"] == "succeeded"
    assert c.get("/api/health").json()["active_jobs"] == 0

    shutil.rmtree(settings.settings().jobs_dir)
    settings.settings.cache_clear()
    jobs._manager = None
    again = c.get(f"/api/jobs/{j['id']}").json()
    assert again["status"] == "succeeded" and again["rows"] == done["rows"]
    for name in again["artifacts"]:
        assert c.get(f"/api/jobs/{j['id']}/files/{name}").status_code == 200
    # Rerun needs the saved input file, which also came back from R2.
    assert c.post(f"/api/jobs/{j['id']}/rerun", json={"dry_run": True}).status_code == 200
