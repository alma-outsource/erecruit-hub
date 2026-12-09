"""One Erecruit WebAPI client for every tool.

Replaces five hand-rolled copies. Adds: connection pooling per thread, a shared
rate limiter, retry with backoff on 429/5xx/network errors, transparent token
refresh on 401, and a dry-run mode that records writes instead of sending them.

Layer: services create one ``WebApiClient`` per job (with the job's target and dry-run flag);
this module only depends on :mod:`..settings` and :mod:`.auth`.
"""
from __future__ import annotations

import itertools
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import requests

from ..settings import Target, settings
from .auth import TOKENS, NoCredentials, TokenStore

# Methods that change Erecruit. In a dry run these are recorded, never sent.
WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
# Throttled (429) or gateway/temporary errors: worth retrying. Other 4xx/5xx fail immediately.
RETRY_STATUS = {429, 502, 503, 504}


class RateLimiter:
    """Evenly spaced slots shared by all threads (simple and fair).

    Erecruit allows roughly 1000 requests/min per host. Row workers run in parallel, so without a shared
    limiter they could burst past that and get throttled. Each caller reserves the next free time slot
    under the lock, then sleeps outside it so other threads can reserve theirs meanwhile.
    """

    def __init__(self, per_second: float):
        self.interval = 1.0 / per_second if per_second > 0 else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        """Block until this caller's slot comes up. A rate of 0 or less disables limiting."""
        if not self.interval:
            return
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next)
            self._next = slot + self.interval
        delay = slot - time.monotonic()
        if delay > 0:
            time.sleep(delay)


# One limiter per host for the whole process, so concurrent jobs share the budget. The limit is per
# process: the CLI and the web server running at the same time each get their own budget.
_limiters: dict[str, RateLimiter] = {}
_limiters_lock = threading.Lock()


def limiter_for(key: str, per_second: float) -> RateLimiter:
    """Shared limiter for ``key``. The rate given on the first call wins; later rates are ignored."""
    with _limiters_lock:
        if key not in _limiters:
            _limiters[key] = RateLimiter(per_second)
        return _limiters[key]


class ApiError(RuntimeError):
    """A WebAPI call failed (non-2xx, bad JSON, or network errors after all retries; status 0 = network)."""

    def __init__(self, status: int, method: str, path: str, body: str, payload: Any = None):
        self.status, self.method, self.path, self.body = status, method, path, body
        detail = f" | request={json.dumps(payload)[:300]}" if payload is not None else ""
        super().__init__(f"HTTP {status} on {method} {path}: {body[:300]}{detail}")


@dataclass
class RecordedCall:
    """A write captured in dry-run mode: shown to the user as "the request that would be sent"."""
    method: str
    path: str
    payload: Any


@dataclass
class WebApiClient:
    """Erecruit WebAPI client for one target (environment + entity). Safe to share across a job's threads.

    ``dry_run=True`` sends GETs (when a token exists) but records writes in ``recorded`` instead of sending
    them. ``on_call(method, path)`` is invoked after each real HTTP response, e.g. to count calls.
    """
    target: Target
    dry_run: bool = False
    tokens: TokenStore = TOKENS
    on_call: Callable[[str, str], None] | None = None
    recorded: list[RecordedCall] = field(default_factory=list)

    def __post_init__(self):
        cfg = settings()
        self.timeout = cfg.request_timeout
        self.limiter = limiter_for("webapi:" + self.target.host, cfg.webapi_rate)
        # requests.Session is not guaranteed thread safe, so each worker thread gets its own pooled session.
        self._local = threading.local()
        # Fake IDs for dry-run creates: loaders need an ID to build the follow-up calls (address, phone,
        # contacts under a new company...). 900001+ makes them easy to spot in the preview.
        self._fake_ids = itertools.count(900001)
        self._rec_lock = threading.Lock()
        self.calls = 0

    # ------------------------------------------------------------------ plumbing
    @property
    def can_read(self) -> bool:
        """Dry runs still do GETs (read-only) when a token is available."""
        return self.tokens.available(self.target)

    def _session(self) -> requests.Session:
        s = getattr(self._local, "s", None)
        if s is None:
            s = requests.Session()
            s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
            self._local.s = s
        return s

    def request(self, method: str, path: str, payload: Any = None, *, allow_404: bool = False) -> Any:
        """Send one call and return the parsed JSON (``{}`` for an empty body).

        ``allow_404=True`` returns None for 404 instead of raising (used for "does it exist?" lookups).
        Raises ApiError on failure and NoCredentials when no valid token can be obtained.
        """
        method = method.upper()
        if self.dry_run and method in WRITE_METHODS:
            with self._rec_lock:
                self.recorded.append(RecordedCall(method, path, payload))
                fake = next(self._fake_ids)
            # Looks like a create response (both ID styles the loaders read) so the rest of the flow
            # can run unchanged; "_dry_run" marks it as fake.
            return {"ID": fake, "AddressID": fake, "_dry_run": True}

        url = self.target.webapi + path
        # Remember the token generation so a 401 refresh can tell whether another thread already renewed it.
        token, gen = self.tokens.get(self.target)
        last_exc: Exception | None = None
        for attempt in range(5):
            self.limiter.wait()
            try:
                r = self._session().request(method, url, json=payload, timeout=self.timeout,
                                            headers={"Authorization": f"Bearer {token}"})
            except requests.RequestException as e:
                # Network trouble: back off exponentially (1, 2, 4, 8 s, capped at 10) and try again.
                last_exc = e
                time.sleep(min(2 ** attempt, 10))
                continue
            self.calls += 1
            if self.on_call:
                self.on_call(method, path)
            if r.status_code == 401:
                # Tokens expire (~10 min for pasted ones). Refresh once or twice and retry the same call,
                # so a long load does not die halfway; if that fails, stop with a clear message.
                if attempt < 2 and self.tokens.refresh(self.target, gen):
                    token, gen = self.tokens.get(self.target)
                    continue
                raise NoCredentials(f"401 Unauthorized on {method} {path}: token expired or invalid. "
                                    "Paste a fresh token on the Settings page (or configure client "
                                    "credentials so tokens refresh automatically).")
            if r.status_code in RETRY_STATUS and attempt < 4:
                time.sleep(min(2 ** attempt, 10))
                continue
            if r.status_code == 404 and allow_404:
                return None
            if not r.ok:
                raise ApiError(r.status_code, method, path, r.text, payload)
            if not r.content:
                return {}
            try:
                return r.json()
            except ValueError as e:
                raise ApiError(r.status_code, method, path, f"non-JSON response: {r.text[:200]}") from e
        raise ApiError(0, method, path, f"network error after retries: {last_exc}")

    # Thin wrappers. Only GET is ever sent in a dry run; the others are recorded by request().
    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, payload: Any) -> Any:
        return self.request("POST", path, payload)

    def put(self, path: str, payload: Any) -> Any:
        return self.request("PUT", path, payload)

    def patch(self, path: str, payload: Any) -> Any:
        return self.request("PATCH", path, payload)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def new_id(resp: Any, key: str = "ID") -> int:
        """ID from a create response. Raises instead of returning 0 so a failed create never cascades."""
        v = (resp or {}).get(key) if isinstance(resp, dict) else None
        if not v:
            raise RuntimeError(f"Create response has no {key}: {str(resp)[:200]}")
        return int(v)

    def company_name(self, company_id: int) -> str:
        """Company name for display, or "" if it can't be read (no token, not found, error). Never raises."""
        if not self.can_read:
            return ""
        try:
            d = self.get(f"/Company/{company_id}", allow_404=True) or {}
            return str(d.get("Name") or "").replace("&amp;", "&")
        except (ApiError, NoCredentials):
            return ""

    def primary_owners(self, record_type: str, record_id: int) -> list[int]:
        """Sorted RecruiterIDs of the primary owners of a Contact/Company. Raises ApiError(404) if missing."""
        data = self.get(f"/Owner/{record_type}/{record_id}", allow_404=True)
        if data is None:
            raise ApiError(404, "GET", f"/Owner/{record_type}/{record_id}", f"{record_type} not found")
        return sorted({int(o["RecruiterID"]) for o in data or []
                       if o.get("IsPrimary") and o.get("RecruiterID") is not None})

    def tags(self, about: str) -> dict[str, int]:
        """{lower-case tag name: TagId} from GET /Tags/{about}."""
        data = self.get(f"/Tags/{about}") or []
        # The response shape is not documented: accept a bare list or a list wrapped in a dict, and
        # several spellings of the id/name keys.
        if isinstance(data, dict):
            data = next((data[k] for k in ("Items", "items", "Data", "data", "Results", "results")
                         if isinstance(data.get(k), list)), [])
        out = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            tid = next((item[k] for k in ("TagId", "TagID", "ID", "Id", "id") if item.get(k) is not None), None)
            name = next((item[k] for k in ("Name", "TagName", "Tag", "Description", "Value") if item.get(k)), None)
            if tid is not None and name:
                out[str(name).strip().lower()] = int(tid)
        return out


__all__ = ["WebApiClient", "ApiError", "NoCredentials", "RateLimiter", "limiter_for"]
