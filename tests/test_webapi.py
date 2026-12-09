import pytest

from erecruit_hub.clients import auth
from erecruit_hub.clients.webapi import ApiError, WebApiClient
from erecruit_hub.settings import target


class Resp:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body
        self.ok = 200 <= status < 300
        self.text = "" if body is None else str(body)
        self.content = self.text.encode()

    def json(self):
        return self._body


def test_dry_run_records_writes_without_http(monkeypatch):
    c = WebApiClient(target(), dry_run=True)
    monkeypatch.setattr(c, "_session", lambda: pytest.fail("no HTTP in dry run"))
    r = c.post("/Company", {"Name": "X"})
    assert r["_dry_run"] and c.recorded[0].path == "/Company"


def test_401_refreshes_client_credentials_token_and_retries(monkeypatch):
    monkeypatch.setenv("ERECRUIT_CLIENT_ID", "id")
    monkeypatch.setenv("ERECRUIT_CLIENT_SECRET", "secret")
    store = auth.TokenStore()
    fetched = []

    def fake_post(url, data, timeout):
        fetched.append(url)
        return Resp(200, {"access_token": f"tok{len(fetched)}", "expires_in": 600})
    monkeypatch.setattr(auth.requests, "post", fake_post)

    c = WebApiClient(target(), dry_run=False, tokens=store)
    replies = [Resp(401), Resp(200, {"ID": 7})]
    seen = []

    class S:
        headers = {}

        def request(self, method, url, json, timeout, headers):
            seen.append(headers["Authorization"])
            return replies.pop(0)
    monkeypatch.setattr(c, "_session", lambda: S())
    assert c.post("/Contact", {})["ID"] == 7
    assert seen == ["Bearer tok1", "Bearer tok2"] and len(fetched) == 2


def test_retries_on_503_then_raises_on_400(monkeypatch):
    monkeypatch.setattr("erecruit_hub.clients.webapi.time.sleep", lambda s: None)
    store = auth.TokenStore()
    store.set_manual(target(), "Bearer abc")
    c = WebApiClient(target(), dry_run=False, tokens=store)
    replies = [Resp(503), Resp(400, {"Message": "bad"})]

    class S:
        def request(self, *a, **k):
            return replies.pop(0)
    monkeypatch.setattr(c, "_session", lambda: S())
    with pytest.raises(ApiError) as e:
        c.post("/Contact", {"First": "A"})
    assert e.value.status == 400


def test_missing_token_gives_actionable_error():
    with pytest.raises(auth.NoCredentials, match="Settings page"):
        WebApiClient(target(), dry_run=False, tokens=auth.TokenStore()).get("/Company/1")


def test_test_environment_never_uses_production_credentials(monkeypatch):
    monkeypatch.setenv("ERECRUIT_CLIENT_ID", "prod-id")
    monkeypatch.setenv("ERECRUIT_CLIENT_SECRET", "prod-secret")
    monkeypatch.setenv("ERECRUIT_TOKEN", "prod-token")
    t = target("test", "outsource")
    assert t.client_id == "" and t.token_var == "ERECRUIT_TEST_TOKEN"
    assert not auth.TokenStore().available(t)
    monkeypatch.setenv("ERECRUIT_TEST_CLIENT_ID", "test-id")
    assert t.client_id == "test-id"
