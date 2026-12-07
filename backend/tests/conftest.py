import os

# TeamPulse addresses for the tests (a developer's real .env must never leak into them)
os.environ["TEAMPULSE_MANAGER_EMAIL"] = "manager@example.com"
os.environ["TEAMPULSE_DOSECIRCLE_EMAIL"] = "monika@example.com"
os.environ["TEAMPULSE_USEITUP_EMAIL"] = "abinaya@example.com"

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("AZURE_TENANT_ID", "tenant-123")
    monkeypatch.setenv("AZURE_CLIENT_ID", "client-123")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "secret-123")
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    monkeypatch.setenv("FRONTEND_URL", "http://localhost:5173")
    monkeypatch.setenv("CLAUDE_STATE_FILE", str(tmp_path / "claude_control.json"))  # remembered admin choices never leak between tests
    monkeypatch.setenv("SHARED_CLAUDE_TOKENS", "")  # a developer's own .env must not change what the tests see
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# ---- GIT SHIELD: migrate ONE template database per test run, then copy it for each test (fast) ----------------------
@pytest.fixture(scope="session")
def gs_template(tmp_path_factory):
    from app.gitshield.db import GitShieldDB

    path = tmp_path_factory.mktemp("gs-template") / "template.db"
    db = GitShieldDB(f"sqlite:///{path.as_posix()}")
    db.init()
    db.dispose()
    return path


@pytest.fixture
def gs(gs_template, tmp_path):
    import shutil

    from app.gitshield.db import GitShieldDB

    target = tmp_path / "gs.db"
    shutil.copy(gs_template, target)
    db = GitShieldDB(f"sqlite:///{target.as_posix()}")
    yield db
    db.dispose()
