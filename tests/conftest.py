"""Isolated, offline fixtures for the PulseRoute regression suite."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Iterator

import pytest


TEST_DATA_DIR = Path(
    tempfile.mkdtemp(prefix=".pytest-data-", dir=Path(__file__).resolve().parent)
)

# Set these before importing backend.config or backend.main. load_dotenv does not
# replace values already present in the environment.
os.environ.update(
    {
        "AGENT_MODE": "mock",
        "DEEPSEEK_API_KEY": "",
        "OPEN_GATEWAY_API_KEY": "",
        "ROUTING_MODE": "mock",
        "NCP_CLIENT_ID": "",
        "NCP_CLIENT_SECRET": "",
        "AUTOMATION_ENABLED": "false",
        "LANGSMITH_TRACING": "false",
        "DB_PATH": str(TEST_DATA_DIR / "pulseroute.db"),
    }
)


@pytest.fixture(scope="session")
def test_data_dir() -> Iterator[Path]:
    """One disposable data root shared by the session's isolated tests."""
    try:
        yield TEST_DATA_DIR
    finally:
        shutil.rmtree(TEST_DATA_DIR, ignore_errors=True)


@pytest.fixture
def client(test_data_dir: Path):
    """Run the app lifespan with all persisted state directed into test storage."""
    from fastapi.testclient import TestClient

    from backend import db
    from backend.config import settings
    from backend.main import app

    traces_dir = test_data_dir / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    settings.TRACES_DIR = traces_dir

    # Authenticated user data is also rooted beside the temporary database.
    token = db.set_current_user_id("pytest-user")
    try:
        user_data_dir = db.get_user_data_dir().resolve()
    finally:
        db.reset_current_user_id(token)
    assert user_data_dir.is_relative_to(test_data_dir.resolve())

    with TestClient(app) as test_client:
        test_client.post("/api/reset").raise_for_status()
        yield test_client
        test_client.post("/api/reset").raise_for_status()


@pytest.fixture
def reset_db(client):
    """Return a reset helper for independent flows within one test."""

    def reset() -> None:
        response = client.post("/api/reset")
        response.raise_for_status()

    return reset
