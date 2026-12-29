"""API-key resolution: key -> tenant -> plan in one query, with every bad key refused."""
import uuid

import pytest
from sqlalchemy import event, update

from app.db.session import engine
from app.models import ApiKey, Tenant
from app.services.api_key_service import KEY_LABEL, PREFIX_LENGTH, hash_api_key
from app.services.gateway_auth_service import resolve_api_key
from tests.test_api_keys import make_tenant


@pytest.fixture
def tenant_and_key(client):
    _, tenant_id, key = make_tenant(client)
    return uuid.UUID(tenant_id), key


def test_a_valid_key_resolves_to_its_tenant_and_plan(db, tenant_and_key):
    tenant_id, key = tenant_and_key
    caller = resolve_api_key(db, key)
    assert caller.tenant_id == tenant_id
    assert caller.tenant_is_active is True
    assert (caller.plan_name, caller.requests_per_day) == ("free", 100)


def test_the_lookup_is_one_query_and_frees_the_connection(db, tenant_and_key):
    statements = []

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        resolve_api_key(db, tenant_and_key[1])
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert len(statements) == 1
    # No transaction left open: the request can now wait on the upstream
    # without holding a pooled database connection.
    assert not db.in_transaction()


def test_an_unknown_key_with_a_valid_shape_is_refused(db, tenant_and_key):
    assert resolve_api_key(db, KEY_LABEL + "x" * 43) is None


def test_a_key_sharing_the_prefix_but_not_the_rest_is_refused(db, tenant_and_key):
    # Same 16-char prefix finds the candidate row; the hash comparison must reject it.
    forged = tenant_and_key[1][:PREFIX_LENGTH] + "x" * 30
    assert resolve_api_key(db, forged) is None


@pytest.mark.parametrize(
    "presented",
    [
        "",
        "gw_live_",  # label only
        "gw_live_short",  # shorter than the stored prefix
        "gw_test_" + "a" * 43,  # wrong label
        "Bearer " + "a" * 43,
        KEY_LABEL + "a" * 200,  # absurdly long: refused before hashing
    ],
)
def test_malformed_keys_are_refused_without_a_database_query(db, tenant_and_key, presented):
    statements = []

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        assert resolve_api_key(db, presented) is None
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert statements == []


def test_a_revoked_key_is_refused(db, tenant_and_key):
    db.execute(update(ApiKey).values(is_active=False))
    db.commit()
    assert resolve_api_key(db, tenant_and_key[1]) is None


def test_a_deactivated_tenant_still_resolves_so_the_caller_can_answer_403(db, tenant_and_key):
    db.execute(update(Tenant).values(is_active=False))
    db.commit()
    caller = resolve_api_key(db, tenant_and_key[1])
    assert caller is not None and caller.tenant_is_active is False


def test_the_stored_hash_is_the_shared_hash_function(db, tenant_and_key):
    # Creation and lookup must use the same function, or no key would ever work.
    stored = db.scalar(ApiKey.__table__.select().with_only_columns(ApiKey.key_hash))
    assert stored == hash_api_key(tenant_and_key[1])
