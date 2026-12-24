import os
import secrets

import pytest

# Settings are built when app.core.config is first imported, so the test
# environment must exist before any test module imports the app.
# These are throwaway values generated per run; nothing here is a real secret.
os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(48)
# Unit tests never connect: the engine is lazy. Integration tests will use the real compose database.
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://test:test@127.0.0.1:1/test")
# Pin every other setting so a developer's real .env cannot change test behaviour.
os.environ.update(
    {
        "JWT_ISSUER": "saas-api-gateway",
        "JWT_AUDIENCE": "gateway-account-api",
        "JWT_ACCESS_TTL_SECONDS": "900",
        "MAX_ACTIVE_KEYS_PER_TENANT": "5",
        "PASSWORD_HASH_CONCURRENCY": "2",
        "DB_CONNECT_TIMEOUT_SECONDS": "5",
    }
)


@pytest.fixture
def anyio_backend():
    return "asyncio"
