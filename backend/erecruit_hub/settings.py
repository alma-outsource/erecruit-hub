"""Configuration: one .env for the whole hub, plus the environment/entity -> host map.

Every former app read its own .env (four of them, with overlapping keys). The hub
reads a single ``erecruit-hub/.env``; real environment variables still win so a
token set in the terminal keeps working.

This is the bottom layer (settings -> clients -> services -> tools -> main/CLI): it imports
nothing from the rest of the hub. Clients ask it *where* to send a call (:func:`target`) and
*how fast* (:func:`settings`); the API asks it *what is configured* (:func:`credential_status`).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

# Paths are derived from this file's location, so the hub works from any current directory.
ROOT_DIR = Path(__file__).resolve().parents[2]          # erecruit-hub/
DATA_DIR = ROOT_DIR / "data"
LOOKUP_DIR = DATA_DIR / "lookups"
FRONTEND_DIST = ROOT_DIR / "frontend" / "dist"

# The two toggles in the UI top bar. "test" is the erecruitupgrade server.
ENVIRONMENTS = ("production", "test")
ENTITIES = ("outsource", "crewforce")


def load_env_file(path: Path | None = None) -> None:
    """KEY=VALUE lines into os.environ; variables already set are left alone."""
    path = path or ROOT_DIR / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        # setdefault: a variable already set in the shell wins over the file. It also means
        # editing .env while the server runs has no effect on keys already loaded (restart needed).
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def env(name: str, default: str = "") -> str:
    """Read an environment variable, trimmed. Always read live (not cached) so pasted values apply."""
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Target:
    """Where a WebAPI call goes. The entity follows the API client, not the payload."""
    environment: str
    entity: str
    host: str

    @property
    def webapi(self) -> str:
        """Base URL for WebAPI calls; paths such as ``/Company/1`` are appended to it."""
        return f"{self.host}/WebAPI"

    @property
    def suffix(self) -> str:
        """Crewforce variables end in ``_CF`` (e.g. ERECRUIT_CLIENT_ID_CF); Outsource has no suffix."""
        return "_CF" if self.entity == "crewforce" else ""

    @property
    def prefix(self) -> str:
        """Test has its own credentials: production client IDs are never sent to the test server."""
        return "ERECRUIT_TEST_" if self.environment == "test" else "ERECRUIT_"

    @property
    def token_var(self) -> str:
        return f"{self.prefix}TOKEN{self.suffix}"

    @property
    def client_id_var(self) -> str:
        return f"{self.prefix}CLIENT_ID{self.suffix}"

    @property
    def client_secret_var(self) -> str:
        return f"{self.prefix}CLIENT_SECRET{self.suffix}"

    @property
    def client_id(self) -> str:
        return env(self.client_id_var)

    @property
    def client_secret(self) -> str:
        return env(self.client_secret_var)

    @property
    def key(self) -> str:
        """``"environment:entity"`` - the cache key for tokens and the key used in /api/status."""
        return f"{self.environment}:{self.entity}"


# (environment, entity) -> (.env variable that overrides the host, default host).
# Test Crewforce has no known default, so it stays unusable until ERECRUIT_TEST_HOST_CF is set.
_HOSTS = {
    ("production", "outsource"): ("ERECRUIT_HOST", "https://erecruit.outsource.net"),
    ("production", "crewforce"): ("ERECRUIT_HOST_CF", "https://erecruit.crewforce.com"),
    ("test", "outsource"): ("ERECRUIT_TEST_HOST", "https://erecruitupgrade.outsource.net"),
    ("test", "crewforce"): ("ERECRUIT_TEST_HOST_CF", ""),
}


def target(environment: str = "production", entity: str = "outsource") -> Target:
    """Resolve the UI/CLI toggles to a :class:`Target`. Raises ValueError if unknown or unconfigured."""
    environment, entity = environment.lower(), entity.lower()
    if (environment, entity) not in _HOSTS:
        raise ValueError(f"Unknown environment/entity: {environment}/{entity}")
    var, default = _HOSTS[(environment, entity)]
    host = env(var, default).rstrip("/")
    if not host:
        raise ValueError(f"No host configured for {entity} in {environment} (set {var} in .env).")
    return Target(environment, entity, host)


def quicksearch_host(environment: str = "production") -> str:
    """v1 RESTServices lives on the Outsource host and serves every entity by GUID."""
    return target(environment, "outsource").host


@dataclass(frozen=True)
class Settings:
    """Tuning knobs read once from .env (HUB_* variables). Change them and restart the app."""
    work_dir: Path
    job_workers: int          # jobs that may run at the same time
    row_workers: int          # rows processed in parallel inside one job
    webapi_rate: float        # WebAPI calls per second (API limit is 1000/min)
    quicksearch_rate: float
    request_timeout: int

    @property
    def jobs_dir(self) -> Path:
        """One sub-folder per job (input copy, log, results, job.json) - this is the job history."""
        return self.work_dir / "jobs"


@lru_cache
def settings() -> Settings:
    """Process-wide settings, built on first use (which also loads .env and creates the jobs folder)."""
    load_env_file()
    work = Path(env("HUB_WORK_DIR") or ROOT_DIR / "var")
    s = Settings(
        work_dir=work,
        job_workers=int(env("HUB_JOB_WORKERS", "2")),
        row_workers=int(env("HUB_ROW_WORKERS", "4")),
        # 12/s = 720/min: safely under Erecruit's ~1000 requests/min limit, shared by all threads.
        webapi_rate=float(env("HUB_WEBAPI_RATE", "12")),
        quicksearch_rate=float(env("HUB_QS_RATE", "12")),
        request_timeout=int(env("HUB_REQUEST_TIMEOUT", "30")),
    )
    s.jobs_dir.mkdir(parents=True, exist_ok=True)
    return s


def credential_status() -> dict:
    """What is configured (booleans only - never the values).

    Served by /api/status for the Settings page. Secrets must never leave the process through the API,
    so only "set / not set" is reported; hosts are not secret and are included.
    """
    load_env_file()
    out = {}
    for environment in ENVIRONMENTS:
        for entity in ENTITIES:
            try:
                t = target(environment, entity)
            except ValueError:
                out[f"{environment}:{entity}"] = {"host": "", "client_credentials": False, "env_token": False}
                continue
            out[t.key] = {"host": t.host,
                          "client_credentials": bool(t.client_id and t.client_secret),
                          "env_token": bool(env(t.token_var))}
    out["quicksearch"] = bool(env("ERECRUIT_USER") and env("ERECRUIT_PASS"))
    out["sql"] = bool(env("ERECRUIT_SQL_SERVER") and env("ERECRUIT_SQL_DB"))
    out["google"] = bool(env("GOOGLE_MAPS_API_KEY"))
    return out
