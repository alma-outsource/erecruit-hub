"""WebAPI bearer tokens.

Old way: copy a token into each terminal, it dies after ~10 minutes, a 401 midway
stops the load. New way, in order of preference:

1. ERECRUIT_CLIENT_ID / ERECRUIT_CLIENT_SECRET (``_CF`` for Crewforce) in .env:
   tokens are fetched with client_credentials and refreshed before they expire.
2. A token pasted in the web UI (kept in memory only, never written to disk).
3. ERECRUIT_TOKEN / ERECRUIT_TOKEN_CF from the environment (legacy).

This is the strict lookup order: with client credentials set up, a pasted or env token is never used
(and the UI refuses to store one).

Used only by :mod:`.webapi`; the API exposes token *status* (source, expiry) but never the token itself.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import dataclass

import requests

from ..settings import Target, env

# Fetch a new token this many seconds before expiry, so a request that starts just before the
# deadline (or a slightly fast server clock) does not get a 401 mid-load.
REFRESH_MARGIN = 60  # seconds before expiry to fetch a new token


class NoCredentials(RuntimeError):
    """No usable token (none configured, token request refused, or a 401 that refresh could not fix)."""
    pass


def jwt_expiry(token: str) -> float | None:
    """exp claim of a JWT (no signature check - only used to warn before expiry)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return float(json.loads(base64.urlsafe_b64decode(payload))["exp"])
    except Exception:  # noqa: BLE001 - opaque tokens are fine
        return None


@dataclass
class _Token:
    # generation increases on every new token, so a thread that got a 401 can tell whether
    # someone else already replaced the token it used (see TokenStore.refresh).
    value: str
    expires: float | None
    source: str
    generation: int


class TokenStore:
    """Process-wide token cache, one entry per environment+entity. Thread safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, _Token] = {}
        self._gen = 0

    # -- manual tokens from the UI -------------------------------------------------
    def set_manual(self, target: Target, token: str) -> dict:
        """Store a token pasted in the UI (memory only, lost on restart). Returns its describe() status."""
        token = token.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        if not token:
            raise ValueError("Empty token")
        if target.client_id and target.client_secret:
            # It would never be used (client credentials win), so say so instead of storing it silently.
            raise ValueError(f"Not needed: {target.entity} / {target.environment} gets fresh tokens automatically "
                             f"from {target.client_id_var} / {target.client_secret_var} in .env.")
        with self._lock:
            self._gen += 1
            self._tokens[target.key] = _Token(token, jwt_expiry(token), "pasted", self._gen)
        return self.describe(target)

    def clear(self, target: Target) -> None:
        """Forget the cached token; the next get() falls back to client credentials or the env token."""
        with self._lock:
            self._tokens.pop(target.key, None)

    def describe(self, target: Target) -> dict:
        """Where the token comes from and when it expires - safe to return from the API (no token value)."""
        with self._lock:
            t = self._tokens.get(target.key)
        has_cc = bool(target.client_id and target.client_secret)
        # Report the token that get() would actually use (same order of preference).
        if t and (t.source == "client_credentials" or not has_cc):
            return {"source": t.source, "expires_at": t.expires,
                    "expires_in": None if t.expires is None else int(t.expires - time.time())}
        if has_cc:
            return {"source": "client_credentials", "expires_at": None, "expires_in": None}
        if env(target.token_var):
            tok = env(target.token_var)
            exp = jwt_expiry(tok)
            return {"source": "env", "expires_at": exp,
                    "expires_in": None if exp is None else int(exp - time.time())}
        return {"source": None, "expires_at": None, "expires_in": None}

    def available(self, target: Target) -> bool:
        """True if some token source exists (it may still be expired or rejected by the server)."""
        return self.describe(target)["source"] is not None

    # -- used by the client --------------------------------------------------------
    def get(self, target: Target) -> tuple[str, int]:
        """(token, generation) for a request. Fetches a client_credentials token if none is fresh.

        Raises NoCredentials if there is no token source at all.
        """
        with self._lock:
            t = self._tokens.get(target.key)
        # 1. Client credentials, when set up, always win: reuse the fetched token until shortly before it
        #    expires, then fetch a new one. Pasted/env tokens are never used for this target.
        if target.client_id and target.client_secret:
            if t and t.source == "client_credentials" and (
                    t.expires is None or t.expires - REFRESH_MARGIN > time.time()):
                return t.value, t.generation
            return self._fetch(target)
        # 2./3. A pasted or env token is returned even if its JWT says expired: the hub can't renew it, so
        #    let the server decide (a 401 then gives the user a clear "paste a fresh token" message).
        if t:
            return t.value, t.generation
        tok = env(target.token_var)
        if tok:
            # Cache the env token so it gets a generation number like any other token.
            with self._lock:
                self._gen += 1
                self._tokens[target.key] = _Token(tok, jwt_expiry(tok), "env", self._gen)
                return tok, self._gen
        raise NoCredentials(
            f"No WebAPI token for {target.entity} ({target.environment}). Paste one on the Settings "
            f"page, or set {target.client_id_var}/{target.client_secret_var} in .env.")

    def refresh(self, target: Target, seen_generation: int) -> bool:
        """Called after a 401. Returns True if a new token is available to retry with.

        Many row-worker threads can hit the same 401 at once. Comparing generations lets only the
        first one fetch; the others see the newer token and simply retry with it.
        """
        if not (target.client_id and target.client_secret):
            with self._lock:
                t = self._tokens.get(target.key)
                if t and t.generation != seen_generation:
                    return True       # someone pasted a new token meanwhile
            return False
        with self._lock:
            t = self._tokens.get(target.key)
            if t and t.generation != seen_generation:
                return True           # another thread already refreshed
        self._fetch(target)
        return True

    def _fetch(self, target: Target) -> tuple[str, int]:
        """OAuth client_credentials grant against {host}/t/token; caches and returns the new token."""
        # The HTTP call runs outside the lock so other targets are not blocked while it is in flight.
        r = requests.post(f"{target.host}/t/token", timeout=30, data={
            "grant_type": "client_credentials", "client_id": target.client_id,
            "client_secret": target.client_secret, "scope": target.host + "/"})
        if not r.ok:
            raise NoCredentials(f"Token request failed for {target.entity}: HTTP {r.status_code} {r.text[:200]}")
        j = r.json()
        # Trust the server's lifetime but never assume more than an hour (default 10 min if missing).
        life = min(int(j.get("expires_in", 600)), 3600)
        with self._lock:
            self._gen += 1
            tok = _Token(j["access_token"], time.time() + life, "client_credentials", self._gen)
            self._tokens[target.key] = tok
            return tok.value, tok.generation


# The single process-wide store: every client, job and API request shares these tokens.
TOKENS = TokenStore()
