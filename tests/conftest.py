import os
import secrets
from pathlib import Path

import pytest
from dotenv import dotenv_values
from sqlalchemy.engine import make_url

# Settings are built when app.core.config is first imported, so the test
# environment must exist before any test module imports the app.
# These are throwaway values generated per run; nothing here is a real secret.
os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(48)
# A fake upstream credential: tests must never be able to authenticate to the
# real OpenWeatherMap, even by accident (they use a mock transport anyway).
os.environ["OPENWEATHER_API_KEY"] = "test-openweather-key-not-real"

TEST_DB_NAME = "gateway_test"
REPO_ROOT = Path(__file__).resolve().parents[1]


def _test_database_url() -> str:
    """Point tests at the separate gateway_test database, never the real one.

    The credentials come from the same place the app reads them (environment,
    then the developer's .env); only the database NAME is replaced. Forcing the
    name here is what keeps the table-wiping fixture below away from real data.
    """
    base = (
        os.environ.get("TEST_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or dotenv_values(REPO_ROOT / ".env").get("DATABASE_URL")
    )
    if not base:
        # No database configured: unit tests still run, database tests skip.
        return f"postgresql+psycopg://test:test@127.0.0.1:1/{TEST_DB_NAME}"
    return make_url(base).set(database=TEST_DB_NAME).render_as_string(hide_password=False)


os.environ["DATABASE_URL"] = _test_database_url()
# Pin every other setting so a developer's real .env cannot change test behaviour.
os.environ.update(
    {
        "JWT_ISSUER": "saas-api-gateway",
        "JWT_AUDIENCE": "gateway-account-api",
        "JWT_ACCESS_TTL_SECONDS": "900",
        "MAX_ACTIVE_KEYS_PER_TENANT": "5",
        "PASSWORD_HASH_CONCURRENCY": "2",
        "DB_CONNECT_TIMEOUT_SECONDS": "5",
        "UPSTREAM_CONNECT_TIMEOUT_SECONDS": "2",
        "UPSTREAM_TOTAL_TIMEOUT_SECONDS": "5",
    }
)


def _require_test_database(engine) -> None:
    # An explicit raise, not `assert`: asserts vanish under `python -O`, and this
    # is the last guard before a fixture wipes tables.
    if engine.url.database != TEST_DB_NAME:
        raise RuntimeError(f"refusing to run tests against database {engine.url.database!r}")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def db_schema():
    """Migrate gateway_test to head once per run; skip database tests if it is unreachable."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from app.db.session import engine

    # Last line of defence before any destructive fixture runs.
    _require_test_database(engine)

    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError:
        pytest.skip("test database unreachable (is `docker compose up -d` running and gateway_test created?)")

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    command.upgrade(cfg, "head")


@pytest.fixture
def db(db_schema):
    """A session on the test database, with every tenant-owned table emptied first.

    Plans are reference data seeded by a migration, so they are kept.
    """
    from sqlalchemy import text

    from app.db.session import SessionLocal, engine

    _require_test_database(engine)
    with SessionLocal() as session:
        # CASCADE reaches api_keys, usage_logs and invoices (they reference tenants).
        session.execute(text("TRUNCATE tenants CASCADE"))
        session.commit()
        yield session


@pytest.fixture
def client(db):
    from fastapi.testclient import TestClient

    from app.main import app

    # raise_server_exceptions=False: behave like a real server, so a crash
    # shows up as the 500 response clients would see.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
