"""Signup and login against the real test database (see docs/api_contract_identity.md)."""
import hashlib
from concurrent.futures import ThreadPoolExecutor

import jwt
from sqlalchemy import func, select, text

from app.core.config import settings
from app.models import ApiKey, Tenant
from app.services import password_service

PASSWORD = "correct horse battery"
SIGNUP = "/api/v1/auth/signup"
LOGIN = "/api/v1/auth/login"


def signup(client, email="dev@example.com", password=PASSWORD):
    return client.post(SIGNUP, json={"email": email, "password": password})


def counts(db):
    return db.scalar(select(func.count()).select_from(Tenant)), db.scalar(select(func.count()).select_from(ApiKey))


# ---- signup ----------------------------------------------------------------

def test_signup_creates_tenant_and_first_key(client, db):
    res = signup(client, "  Dev@Example.COM ")
    assert res.status_code == 201
    assert res.headers["cache-control"] == "no-store"
    body = res.json()
    assert body["tenant"]["email"] == "dev@example.com"  # trimmed and lowercased
    assert body["tenant"]["plan"] == "free"
    key = body["api_key"]["key"]
    assert key.startswith("gw_live_") and body["api_key"]["key_prefix"] == key[:16]
    assert body["tenant"]["created_at"].endswith("Z")
    assert counts(db) == (1, 1)


def test_plaintext_key_and_password_are_never_stored(client, db):
    body = signup(client).json()
    key = body["api_key"]["key"]
    stored_key = db.execute(select(ApiKey)).scalar_one()
    assert stored_key.key_hash == hashlib.sha256(key.encode()).hexdigest()
    # Search every column of every tenant-owned table for the plaintext values.
    dump = " ".join(
        str(v) for table in ("tenants", "api_keys") for row in db.execute(text(f"SELECT * FROM {table}")) for v in row
    )
    assert key not in dump and PASSWORD not in dump
    assert db.execute(select(Tenant.password_hash)).scalar_one().startswith("$argon2id$")


def test_duplicate_email_returns_409_and_adds_nothing(client, db):
    assert signup(client).status_code == 201
    res = signup(client, "DEV@example.com")  # same address, different case
    assert res.status_code == 409
    assert res.json() == {"error": {"code": "email_already_registered", "message": "Email is already registered"}}
    assert counts(db) == (1, 1)  # the failed attempt rolled back its tenant and key


def test_simultaneous_signups_for_one_email_create_exactly_one_tenant(client, db):
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda _: signup(client).status_code, range(8)))
    assert sorted(statuses) == [201] + [409] * 7
    assert counts(db) == (1, 1)


def test_validation_errors_have_the_contract_shape_and_never_echo_input(client, db):
    secret_email, secret_password = "not-an-email-SENT", "tiny-SENT"
    res = signup(client, secret_email, secret_password)
    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "validation_error"
    assert {d["field"] for d in error["details"]} == {"email", "password"}
    assert "SENT" not in res.text
    assert counts(db) == (0, 0)


def test_password_length_limits(client):
    assert signup(client, password="x" * 11).status_code == 422
    assert signup(client, "a@example.com", "x" * 12).status_code == 201
    assert signup(client, "b@example.com", "x" * 128).status_code == 201
    assert signup(client, "c@example.com", "x" * 129).status_code == 422


def test_email_longer_than_254_characters_is_rejected(client):
    assert signup(client, "a" * 250 + "@example.com").status_code == 422


def test_missing_fields_and_broken_json_are_422_without_echo(client):
    assert client.post(SIGNUP, json={}).status_code == 422
    res = client.post(SIGNUP, content='{"email": "SENT', headers={"content-type": "application/json"})
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "validation_error"
    assert "SENT" not in res.text


# ---- login -----------------------------------------------------------------

def test_login_returns_a_valid_access_token(client, db):
    tenant_id = signup(client).json()["tenant"]["id"]
    res = client.post(LOGIN, json={"email": " DEV@example.com", "password": PASSWORD})
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    body = res.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 900
    claims = jwt.decode(
        body["access_token"], settings.jwt_secret_key.get_secret_value(), algorithms=["HS256"],
        audience=settings.jwt_audience, issuer=settings.jwt_issuer,
    )
    assert claims["sub"] == tenant_id


def test_every_login_failure_looks_identical(client, db):
    signup(client)
    signup(client, "off@example.com")
    db.execute(text("UPDATE tenants SET is_active = false WHERE email = 'off@example.com'"))
    db.commit()
    attempts = [
        {"email": "dev@example.com", "password": "wrong password!!"},   # wrong password
        {"email": "nobody@example.com", "password": PASSWORD},          # unknown email
        {"email": "off@example.com", "password": PASSWORD},             # correct password, deactivated
    ]
    responses = [client.post(LOGIN, json=a) for a in attempts]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1
    assert responses[0].json() == {"error": {"code": "invalid_credentials", "message": "Invalid email or password"}}
    assert all(r.headers["www-authenticate"] == "Bearer" for r in responses)


def test_unknown_email_still_pays_for_one_password_check(client, monkeypatch):
    calls = []
    real = password_service.verify_password

    async def counting(stored_hash, password):
        calls.append(1)
        return await real(stored_hash, password)

    monkeypatch.setattr(password_service, "verify_password", counting)
    client.post(LOGIN, json={"email": "nobody@example.com", "password": PASSWORD})
    assert len(calls) == 1


def test_login_validates_shape_only(client):
    assert client.post(LOGIN, json={"email": "dev@example.com"}).status_code == 422
    assert client.post(LOGIN, json={"email": "dev@example.com", "password": "x" * 129}).status_code == 422
    # A short or odd password is a valid shape: it fails as 401, not 422.
    assert client.post(LOGIN, json={"email": "dev@example.com", "password": "x"}).status_code == 401


# ---- error shape -----------------------------------------------------------

def test_unknown_route_and_wrong_method_use_the_error_shape(client):
    missing = client.get("/api/v1/nope")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"
    wrong = client.get(SIGNUP)
    assert wrong.status_code == 405 and wrong.json()["error"]["code"] == "method_not_allowed"


def test_database_errors_do_not_print_bound_values():
    # SQLAlchemy would otherwise append "[parameters: (...)]" (password hash, key hash) to errors.
    from app.db.session import engine

    assert engine.hide_parameters is True
