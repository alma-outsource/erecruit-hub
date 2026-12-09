"""Security regression tests: request guard (cross-site / DNS rebinding) and secrets kept out of errors."""
import pytest
import requests
from fastapi.testclient import TestClient

from erecruit_hub import main
from erecruit_hub.clients import quicksearch as qs_mod


@pytest.fixture
def local():
    return TestClient(main.app, base_url="http://127.0.0.1:8765")


def test_local_page_and_scripts_are_allowed(local):
    assert local.get("/api/health").status_code == 200
    # same-origin page (Origin = the app itself), dev server on :5173, and no Origin at all (CLI/curl)
    for origin in ("http://127.0.0.1:8765", "http://localhost:5173", None):
        headers = {"origin": origin} if origin else {}
        r = local.post("/api/jobs/nope/cancel", headers=headers)
        assert r.status_code == 404, origin           # reached the route (unknown job), not blocked


def test_cross_site_post_is_refused(local):
    r = local.post("/api/tools/load-companies/jobs", headers={"origin": "https://evil.example"},
                   data={"params": '{"dry_run": false, "confirm_live": true}'},
                   files={"file": ("x.csv", b"CompanyName\nX\n")})
    assert r.status_code == 403 and "Cross-site" in r.json()["detail"]


def test_dns_rebinding_host_is_refused():
    rebound = TestClient(main.app, base_url="http://evil.example:8765")
    r = rebound.get("/api/jobs")
    assert r.status_code == 403 and r.json()["detail"] == "Host not allowed"


def test_extra_allowed_host_via_env(monkeypatch):
    monkeypatch.setenv("HUB_ALLOWED_HOSTS", "hub.internal")
    assert TestClient(main.app, base_url="http://hub.internal").get("/api/health").status_code == 200


def test_quicksearch_login_error_never_contains_the_password(monkeypatch):
    monkeypatch.setenv("ERECRUIT_USER", "me")
    monkeypatch.setenv("ERECRUIT_PASS", "S3cret!pw")

    def boom(self, url, params=None, **kw):
        # requests puts the full URL, query string included, into its error messages
        raise requests.ConnectionError(f"Max retries exceeded with url: {url}?Password={params['Password']}")
    monkeypatch.setattr(requests.Session, "post", boom)
    with pytest.raises(qs_mod.QuickSearchError) as e:
        qs_mod.QuickSearch("production")._login("outsource")
    assert "S3cret" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__     # original error not chained


def test_google_key_is_sent_in_a_header_never_in_the_url(monkeypatch):
    from erecruit_hub.services import address_validation as av
    seen = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"result": {}}

    class Session:
        def post(self, url, params=None, headers=None, **kw):
            seen.update(url=url, params=params, headers=headers)
            return Resp()
    v = av.Validator("K3Y-secret")
    monkeypatch.setattr(v, "_session", lambda: Session())
    v._call({"line1": "1 Main St", "city": "X", "state": "NY", "zip": "10001"})
    assert "K3Y" not in seen["url"] and not seen["params"]
    assert seen["headers"]["X-Goog-Api-Key"] == "K3Y-secret"
