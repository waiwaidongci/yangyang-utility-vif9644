"""Fixtures for the station-aggregate workflow.

The tests run against a disposable PostgreSQL database supplied through
``TEST_DATABASE_URL`` (falling back to ``DATABASE_URL``). Redis is replaced by
an in-memory stub: the data rules under test are enforced by PostgreSQL locks
and constraints, not by the quota counters.
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATABASE_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL, reason="Set TEST_DATABASE_URL to run database tests.",
)

os.environ.setdefault("DATABASE_URL", DATABASE_URL or "")
os.environ.setdefault("REDIS_URL", os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:1/0"))
os.environ.setdefault("JWT_SECRET", "t" * 48)
os.environ.setdefault("SEED_DEMO", "false")
os.environ.setdefault("DEMO_PASSWORD", "Local-utility-2026!")


class FakeRedis:
    """Redis only rate-limits and wakes workers; the tests exercise data rules."""

    def eval(self, *args, **kwargs):
        return 1

    def ping(self):
        return True

    def close(self):
        return None

    def pipeline(self):
        return self

    def lpush(self, *args):
        return self

    def ltrim(self, *args):
        return self

    def blpop(self, *args, **kwargs):
        return None

    def execute(self):
        return []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


requires_db = pytest.mark.skipif(
    not DATABASE_URL, reason="Set TEST_DATABASE_URL to run database tests.",
)


@pytest.fixture(scope="session")
def client():
    if not DATABASE_URL:
        pytest.skip("Set TEST_DATABASE_URL to run database tests.")
    from src import cache

    cache.client = FakeRedis()
    from fastapi.testclient import TestClient
    from src.database import migrate, pool
    from src.app import app

    pool.open(wait=True)
    migrate()
    with TestClient(app) as test_client:
        yield test_client
    pool.close()


@pytest.fixture()
def db(client):
    from src.database import pool
    from src.models import users
    from src.security import password_digest

    with pool.connection() as conn:
        conn.execute(
            "TRUNCATE loss_fetches, loss_combinations, loss_models, aggregate_diagnostics, "
            "station_submissions, aggregate_batches, audit_events, reviews, runs, datasets, "
            "users RESTART IDENTITY CASCADE"
        )
        for role in ("analyst", "reviewer", "reader"):
            users.insert(conn, role, role, password_digest("Local-utility-2026!"))
    return conn


def token(client, username):
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": "Local-utility-2026!"},
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


@pytest.fixture()
def auth(client, db):
    return {
        role: {"Authorization": f"Bearer {token(client, role)}"}
        for role in ("analyst", "reviewer", "reader")
    }
