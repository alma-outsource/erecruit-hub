"""Dupe-check settings: re-exports the shared reference data."""
from __future__ import annotations

from ...reference import *  # noqa: F401,F403
from ...reference import (ABOUT_TYPE, CANADA_PROVINCES, COMPANY_SOURCES, COMPANY_STATUS,  # noqa: F401
                          COMPANY_TYPE, CONTACT_TYPES, FREE_EMAIL_DOMAINS, INDUSTRIES,
                          NATIONAL_CHAINS, NICKNAMES, OWNER_BY_ID, OWNER_PLACEHOLDER, OWNERS,
                          SQL_CHUNK_SIZE, STATE_CODE_BY_NAME, TAGS, US_STATES, entity_name,
                          normalize_entity, state_full_name)


def load_env(path=None) -> None:
    """The hub has one .env (erecruit-hub/.env); kept for the ported db module."""
    from ...settings import load_env_file
    load_env_file(path)
