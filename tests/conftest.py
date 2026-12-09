import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Every test gets its own work dir and no real credentials."""
    monkeypatch.setenv("HUB_WORK_DIR", str(tmp_path / "var"))
    for k in list(os.environ):
        if k.startswith(("ERECRUIT_", "GOOGLE_MAPS")):
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("erecruit_hub.settings.load_env_file", lambda path=None: None)
    from erecruit_hub import settings
    settings.settings.cache_clear()
    yield
    settings.settings.cache_clear()
