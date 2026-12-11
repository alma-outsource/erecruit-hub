"""Regression tests for the bugs found during the code review (owner guard, positions, tokens,
job history, stopped contact-field runs)."""
import shutil
import threading
from datetime import datetime

import pytest
from conftest import ROOT

from erecruit_hub import jobs
from erecruit_hub.clients import auth
from erecruit_hub.jobs import JobManager
from erecruit_hub.services import contact_fields, owner_update, position_loader
from erecruit_hub.settings import target


def _csv(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def _run(runner, params):
    return JobManager().run_sync("t", "t", params, runner, echo=lambda s: None)


# -- owner update: the company follows its contact, with the same safety check ---------------------------

class FakeOwners:
    ids = {"a": 1, "b": 2, "c": 3}

    def resolve(self, v):
        return self.ids.get(str(v or "").strip().lower())

    def name(self, i):
        return {v: k.upper() for k, v in self.ids.items()}.get(i, str(i))


class FakeOwnerClient:
    """Erecruit stand-in: owners per (record type, id); PATCH sets the new primary owner."""
    dry_run, can_read, calls = False, True, 0

    def __init__(self, owners):
        self.owners, self.patched, self._lock = owners, [], threading.Lock()

    def primary_owners(self, rt, rid):
        return list(self.owners[(rt, rid)])

    def patch(self, path, body):
        _, _, rt, rid = path.split("/")
        with self._lock:
            self.patched.append((rt, int(rid)))
            self.owners[(rt, int(rid))] = [body["RecruiterID"]]

    def get(self, path, allow_404=False):
        raise AssertionError("Company ID comes from the sheet in this test")


def test_company_only_follows_a_contact_that_moved_and_passes_the_owner_check(tmp_path, monkeypatch):
    A, C = 1, 3
    client = FakeOwnerClient({
        ("Contact", 10): [A], ("Company", 100): [A],     # both owned by A: both move
        ("Contact", 11): [C], ("Company", 101): [A],     # contact owned by someone else: neither moves
        ("Contact", 12): [A], ("Company", 102): [C],     # company owned by someone else: only the contact moves
    })
    monkeypatch.setattr(owner_update.lookups, "owners", lambda: FakeOwners())
    monkeypatch.setattr(owner_update, "client_for", lambda params, ctx=None: client)
    src = _csv(tmp_path, "o.csv", "Contact ID,Company ID,New Owner,Current Owner,Also Move Company\n"
                                  "10,100,b,a,Yes\n11,101,b,a,Yes\n12,102,b,a,Yes\n")
    job = _run(owner_update.run, {"_input": src, "dry_run": False, "confirm_live": True, "record_type": "Contact"})
    assert job.status == "succeeded", job.error
    rows = {r["Record ID"]: r for r in job.rows}
    assert rows[10]["Result"] == "UPDATED" and rows[10]["Company Result"] == "UPDATED"
    assert rows[11]["Result"] == "SKIPPED" and rows[11]["Company Result"].startswith("NOT CHANGED")
    assert rows[12]["Result"] == "UPDATED" and rows[12]["Company Result"].startswith("SKIPPED")
    assert sorted(client.patched) == [("Company", 100), ("Contact", 10), ("Contact", 12)]


# -- positions: dates typed as text, no "string" placeholders ---------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("3/15/2027", datetime(2027, 3, 15)), ("2027-03-15", datetime(2027, 3, 15)),
    ("March 15, 2027", datetime(2027, 3, 15)), (datetime(2027, 3, 15), datetime(2027, 3, 15)),
    ("next week", None), ("", None), (None, None)])
def test_position_start_date_parsing(value, expected):
    assert position_loader.parse_date(value) == expected


def test_position_dry_run_sends_real_dates_and_no_placeholder_times(tmp_path):
    src = tmp_path / "positions.xlsx"
    shutil.copy(ROOT / "data" / "add_position_template.xlsx", src)
    job = _run(position_loader.run, {"_input": str(src), "dry_run": True})
    assert job.status == "succeeded", job.error
    preview = (job.dir / "dry_run_requests.txt").read_text(encoding="utf-8")
    assert '"StartTime": ""' in preview and '"EndTime": ""' in preview
    assert '"StartTime": "string"' not in preview and '"EndTime": "string"' not in preview


def test_unreadable_start_date_blocks_the_row():
    class Tables:
        types = folder_groups = sources = {"x": 1}
        owners = {}
    row = {"State": "NY", "Position Type": "x", "Folder Group": "x", "Position Source": "x",
           "Company ID": 5, "Position Contact ID": 6, "Estimated Start Date": "ASAP"}
    _, problems = position_loader.resolve(row, Tables())
    assert any(p.startswith("!Estimated Start Date 'ASAP'") for p in problems)


# -- tokens: client credentials always win ---------------------------------------------------------------

def test_client_credentials_beat_a_pasted_token(monkeypatch):
    store, t = auth.TokenStore(), target()
    store.set_manual(t, "pasted-token")                       # pasted before credentials were set up
    monkeypatch.setenv("ERECRUIT_CLIENT_ID", "id")
    monkeypatch.setenv("ERECRUIT_CLIENT_SECRET", "secret")

    class R:
        ok, status_code, text = True, 200, ""

        def json(self):
            return {"access_token": "fetched", "expires_in": 600}
    monkeypatch.setattr(auth.requests, "post", lambda *a, **k: R())
    assert store.get(t)[0] == "fetched"
    assert store.describe(t)["source"] == "client_credentials"
    with pytest.raises(ValueError, match="Not needed"):
        store.set_manual(t, "another")


# -- job history: every row, and interrupted jobs ---------------------------------------------------------

def test_history_keeps_every_row_but_the_api_stays_capped():
    n = jobs.MAX_TABLE_ROWS_IN_API + 500

    def runner(ctx, params):
        ctx.set_table(["i"], [{"i": i} for i in range(n)])
        return {}
    job = _run(runner, {})
    assert len(job.to_dict(include_rows=True)["rows"]) == jobs.MAX_TABLE_ROWS_IN_API
    reloaded = JobManager().get(job.id)                        # a fresh manager = a server restart
    assert len(reloaded.rows) == n


def test_job_running_at_shutdown_shows_as_interrupted():
    seen = {}

    def runner(ctx, params):
        # A restart while this job is mid-run: the new manager reads history from disk.
        seen["job"] = JobManager().get(ctx.job.id)
        return {}
    _run(runner, {})
    assert seen["job"].status == "failed" and "Interrupted" in seen["job"].error


# -- contact fields: a STOP lists the contacts that were never reached ------------------------------------

class FakeContactClient:
    dry_run, can_read = False, True

    def __init__(self):
        self.records = {i: {"ID": i, "First": f"F{i}", "Last": "L", "StatusID": 1, "TypeID": 1, "CompanyID": 9}
                        for i in (1, 2, 3)}

    def get(self, path, allow_404=False):
        return dict(self.records[int(path.rsplit("/", 1)[1])])

    def put(self, path, body):
        cid = int(path.rsplit("/", 1)[1])
        self.records[cid] = dict(body)
        if cid == 2:                       # the full-record PUT damages a guarded field on contact 2
            self.records[cid]["First"] = "changed"


def test_stopped_run_lists_contacts_not_reached(tmp_path, monkeypatch):
    client = FakeContactClient()
    monkeypatch.setattr(contact_fields, "client_for", lambda params, ctx=None, entity=None: client)
    src = _csv(tmp_path, "c.csv", "Contact ID\n1\n2\n3\n")
    job = _run(contact_fields.run, {"_input": src, "dry_run": False, "confirm_live": True, "type_id": 5})
    assert [r["Result"] for r in job.rows] == ["UPDATED", "STOPPED", "NOT RUN"]
    assert client.records[3]["TypeID"] == 1                    # contact 3 was never touched


def test_owner_choices_come_from_the_sheet(tmp_path, monkeypatch):
    A, C = 1, 3
    client = FakeOwnerClient({("Contact", 20): [C], ("Contact", 21): [C], ("Contact", 22): [A]})
    monkeypatch.setattr(owner_update.lookups, "owners", lambda: FakeOwners())
    monkeypatch.setattr(owner_update, "client_for", lambda params, ctx=None: client)
    # 20: "Any" skips the safety check; 21: blank Current Owner is never changed; 22: normal guarded move
    src = _csv(tmp_path, "o.csv", "Contact ID,New Owner,Current Owner\n20,b,Any\n21,b,\n22,b,a\n")
    job = _run(owner_update.run, {"_input": src, "dry_run": False, "confirm_live": True, "record_type": "Contact"})
    assert job.status == "succeeded", job.error
    rows = {r["Record ID"]: r["Result"] for r in job.rows}
    assert rows == {20: "UPDATED", 21: "NO CURRENT OWNER", 22: "UPDATED"}


def test_owner_update_needs_a_current_owner_column(tmp_path, monkeypatch):
    monkeypatch.setattr(owner_update.lookups, "owners", lambda: FakeOwners())
    src = _csv(tmp_path, "o.csv", "Contact ID,New Owner\n20,b\n")
    job = _run(owner_update.run, {"_input": src, "dry_run": True, "record_type": "Contact"})
    assert job.status == "failed" and "Current Owner" in job.error

