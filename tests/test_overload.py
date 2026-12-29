"""Overload protection: a flood must produce a fast 503, never an unbounded wait or a 500."""
import threading
import time

import anyio
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.core.config import settings
from app.db.session import SessionLocal
from app.models import ApiKey
from app.services import password_service
from tests.test_api_keys import KEYS, make_tenant

CREDENTIALS = {"email": "dev@example.com", "password": "correct horse battery"}


def assert_503(res):
    assert res.status_code == 503
    assert res.json() == {
        "error": {"code": "service_unavailable", "message": "Service temporarily unavailable, retry shortly"}
    }
    assert res.headers["retry-after"] == "1"


# ---- hash queue cap --------------------------------------------------------

@pytest.mark.anyio
async def test_hash_queue_refuses_when_full_then_recovers(monkeypatch):
    monkeypatch.setattr(settings, "password_hash_concurrency", 1)
    monkeypatch.setattr(settings, "password_hash_max_queue", 1)
    release = threading.Event()

    class BlockedHasher:
        def hash(self, password):
            release.wait(5)  # holds the slot until the test lets go
            return "h"

    monkeypatch.setattr(password_service, "_hasher", BlockedHasher())
    refused = 0
    async with anyio.create_task_group() as tg:
        tg.start_soon(password_service.hash_password, "a")  # takes the one slot
        tg.start_soon(password_service.hash_password, "b")  # waits: the one queue place
        await anyio.sleep(0.2)
        with pytest.raises(password_service.HashQueueFull):  # no place left
            await password_service.hash_password("c")
        refused += 1
        release.set()
    assert refused == 1
    assert password_service._pending == 0  # slots are returned, even on refusal
    assert await password_service.hash_password("d") == "h"  # and the service works again


def test_signup_and_login_answer_503_when_the_hash_queue_is_full(client, monkeypatch):
    async def full(*args, **kwargs):
        raise password_service.HashQueueFull

    monkeypatch.setattr("app.api.auth.hash_password", full)
    monkeypatch.setattr("app.api.auth.verify_password_or_dummy", full)
    assert_503(client.post("/api/v1/auth/signup", json=CREDENTIALS))
    assert_503(client.post("/api/v1/auth/login", json=CREDENTIALS))


# ---- database pool ---------------------------------------------------------

def test_pool_exhaustion_is_a_503_not_a_500(client, monkeypatch):
    headers, _, _ = make_tenant(client)

    def no_connection(*args, **kwargs):
        raise PoolTimeout("QueuePool limit reached")

    monkeypatch.setattr("app.api.keys.key_service.list_keys", no_connection)
    res = client.get(KEYS, headers=headers)
    assert_503(res)
    assert "QueuePool" not in res.text  # the cause is never revealed


def test_engine_uses_the_configured_pool_limits():
    from app.db.session import engine

    assert engine.pool.size() == settings.db_pool_size
    assert engine.pool._max_overflow == settings.db_max_overflow
    assert engine.pool._timeout == settings.db_pool_timeout_seconds


# ---- tenant-row lock timeout ----------------------------------------------

def test_key_creation_gives_up_when_the_tenant_lock_is_held(client, db, monkeypatch):
    monkeypatch.setattr(settings, "db_lock_timeout_seconds", 1)
    headers, tenant_id, _ = make_tenant(client)
    count = lambda: db.scalar(select(func.count()).select_from(ApiKey))  # noqa: E731
    keys_before = count()

    holder = SessionLocal()  # another request holding the tenant row lock
    try:
        holder.execute(text("SELECT id FROM tenants WHERE id = :id FOR UPDATE"), {"id": tenant_id})
        started = time.monotonic()
        res = client.post(KEYS, headers=headers)
        waited = time.monotonic() - started
    finally:
        holder.rollback()
        holder.close()

    assert_503(res)
    assert 0.9 < waited < 4  # it waited about lock_timeout, not forever
    db.rollback()
    assert count() == keys_before  # nothing half-created
    # The lock is free again and the connection was not left with a changed setting.
    assert client.post(KEYS, headers=headers).status_code == 201
