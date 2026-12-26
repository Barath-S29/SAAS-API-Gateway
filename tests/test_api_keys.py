"""Token verification and key management against the real test database."""
import base64
import json
import secrets
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import jwt
import pytest
from sqlalchemy import func, select, text

from app.core.config import settings
from app.models import ApiKey

PASSWORD = "correct horse battery"
KEYS = "/api/v1/keys"
SECRET = settings.jwt_secret_key.get_secret_value()


def make_tenant(client, email="dev@example.com"):
    """Sign up and log in. Returns (auth headers, tenant id, first plaintext key)."""
    signup = client.post("/api/v1/auth/signup", json={"email": email, "password": PASSWORD}).json()
    token = client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}, signup["tenant"]["id"], signup["api_key"]["key"]


def forge(sub=None, secret=SECRET, algorithm="HS256", **overrides):
    """Build a token by hand so each verification rule can be broken on its own."""
    now = int(time.time())
    claims = {
        "sub": sub or str(uuid.uuid4()), "iss": settings.jwt_issuer, "aud": settings.jwt_audience,
        "iat": now, "exp": now + 600,
    }
    claims.update(overrides)
    claims = {k: v for k, v in claims.items() if v is not None}  # None removes a claim
    return jwt.encode(claims, secret, algorithm=algorithm)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


# ---- access token verification ---------------------------------------------

def test_missing_or_non_bearer_credentials_are_rejected(client):
    for headers in ({}, {"Authorization": "Basic dXNlcjpwYXNz"}, {"Authorization": "Bearer"}):
        res = client.get(KEYS, headers=headers)
        assert res.status_code == 401
        assert res.json()["error"]["code"] == "invalid_token"
        assert res.headers["www-authenticate"] == "Bearer"


def test_an_expired_token_is_token_expired(client):
    headers, tenant_id, _ = make_tenant(client)
    res = client.get(KEYS, headers=bearer(forge(sub=tenant_id, exp=int(time.time()) - 10)))
    assert res.status_code == 401 and res.json()["error"]["code"] == "token_expired"
    assert res.headers["www-authenticate"] == "Bearer"


def test_every_other_token_defect_is_invalid_token(client):
    headers, tenant_id, _ = make_tenant(client)
    unsigned = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64({'sub': tenant_id, 'iss': settings.jwt_issuer, 'aud': settings.jwt_audience, 'iat': 1, 'exp': 9999999999})}."
    defective = {
        "garbage": "not-a-jwt",
        "wrong signing key": forge(sub=tenant_id, secret=secrets.token_urlsafe(48)),
        "wrong issuer": forge(sub=tenant_id, iss="someone-else"),
        "wrong audience": forge(sub=tenant_id, aud="another-api"),
        "missing exp": forge(sub=tenant_id, exp=None),
        "missing iat": forge(sub=tenant_id, iat=None),
        "sub is not a uuid": forge(sub="not-a-uuid"),
        "alg none": unsigned,
        "other algorithm, right key": forge(sub=tenant_id, algorithm="HS512"),
        "tenant does not exist": forge(),
    }
    for name, token in defective.items():
        res = client.get(KEYS, headers=bearer(token))
        assert (res.status_code, res.json()["error"]["code"]) == (401, "invalid_token"), name


def test_an_api_key_is_not_a_valid_access_token(client):
    _, _, api_key = make_tenant(client)
    res = client.get(KEYS, headers=bearer(api_key))
    assert res.status_code == 401 and res.json()["error"]["code"] == "invalid_token"


def test_a_deactivated_tenant_is_refused_on_every_endpoint_even_with_a_valid_token(client, db):
    headers, tenant_id, _ = make_tenant(client)
    key_id = client.get(KEYS, headers=headers).json()["keys"][0]["id"]
    db.execute(text("UPDATE tenants SET is_active = false"))
    db.commit()
    for res in (client.get(KEYS, headers=headers), client.post(KEYS, headers=headers),
                client.delete(f"{KEYS}/{key_id}", headers=headers)):
        assert res.status_code == 403 and res.json()["error"]["code"] == "account_disabled"
    assert db.scalar(select(func.count()).select_from(ApiKey)) == 1  # nothing was created


def test_list_response_is_not_cacheable(client):
    headers, _, _ = make_tenant(client)
    assert client.get(KEYS, headers=headers).headers["cache-control"] == "no-store"


# ---- create ----------------------------------------------------------------

def test_create_key_returns_the_plaintext_once_and_stores_only_its_hash(client, db):
    headers, _, _ = make_tenant(client)
    res = client.post(KEYS, headers=headers)
    assert res.status_code == 201 and res.headers["cache-control"] == "no-store"
    created = res.json()
    assert created["key"].startswith("gw_live_") and created["key_prefix"] == created["key"][:16]
    listing = client.get(KEYS, headers=headers).json()["keys"]
    assert len(listing) == 2 and created["key"] not in json.dumps(listing)
    dump = " ".join(str(v) for row in db.execute(text("SELECT * FROM api_keys")) for v in row)
    assert created["key"] not in dump


def test_the_sixth_active_key_is_refused_and_a_revoked_key_frees_a_slot(client):
    headers, _, _ = make_tenant(client)  # signup already made key #1
    for _ in range(4):
        assert client.post(KEYS, headers=headers).status_code == 201
    refused = client.post(KEYS, headers=headers)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "key_limit_reached"
    first = client.get(KEYS, headers=headers).json()["keys"][-1]["id"]
    assert client.delete(f"{KEYS}/{first}", headers=headers).status_code == 204
    assert client.post(KEYS, headers=headers).status_code == 201


def test_simultaneous_creates_can_never_exceed_the_cap(client, db):
    headers, _, _ = make_tenant(client)  # 1 active key, so 4 slots remain
    with ThreadPoolExecutor(max_workers=12) as pool:
        statuses = list(pool.map(lambda _: client.post(KEYS, headers=headers).status_code, range(12)))
    assert statuses.count(201) == 4 and statuses.count(409) == 8
    active = db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.is_active.is_(True)))
    assert active == settings.max_active_keys_per_tenant


# ---- list ------------------------------------------------------------------

def test_list_is_newest_first_includes_revoked_and_exposes_no_secrets(client):
    headers, _, _ = make_tenant(client)
    second = client.post(KEYS, headers=headers).json()
    client.delete(f"{KEYS}/{second['id']}", headers=headers)
    keys = client.get(KEYS, headers=headers).json()["keys"]
    assert [k["id"] for k in keys][0] == second["id"]  # newest first
    assert keys[0]["is_active"] is False and keys[0]["revoked_at"] is not None
    assert keys[1]["is_active"] is True and keys[1]["revoked_at"] is None
    assert set(keys[0]) == {"id", "key_prefix", "is_active", "created_at", "revoked_at"}


def test_a_tenant_only_ever_sees_its_own_keys(client):
    headers_a, _, _ = make_tenant(client, "a@example.com")
    headers_b, _, _ = make_tenant(client, "b@example.com")
    client.post(KEYS, headers=headers_b)
    assert len(client.get(KEYS, headers=headers_a).json()["keys"]) == 1
    assert len(client.get(KEYS, headers=headers_b).json()["keys"]) == 2
    ids_a = {k["id"] for k in client.get(KEYS, headers=headers_a).json()["keys"]}
    ids_b = {k["id"] for k in client.get(KEYS, headers=headers_b).json()["keys"]}
    assert not ids_a & ids_b


# ---- revoke ----------------------------------------------------------------

def test_revoke_is_idempotent_and_keeps_the_first_revoked_at(client):
    headers, _, _ = make_tenant(client)
    key_id = client.get(KEYS, headers=headers).json()["keys"][0]["id"]
    assert client.delete(f"{KEYS}/{key_id}", headers=headers).status_code == 204
    first = client.get(KEYS, headers=headers).json()["keys"][0]["revoked_at"]
    assert client.delete(f"{KEYS}/{key_id}", headers=headers).status_code == 204
    assert client.get(KEYS, headers=headers).json()["keys"][0]["revoked_at"] == first


def test_another_tenants_key_and_a_nonexistent_key_both_return_the_same_404(client):
    headers_a, _, _ = make_tenant(client, "a@example.com")
    headers_b, _, _ = make_tenant(client, "b@example.com")
    b_key = client.get(KEYS, headers=headers_b).json()["keys"][0]["id"]
    foreign = client.delete(f"{KEYS}/{b_key}", headers=headers_a)
    unknown = client.delete(f"{KEYS}/{uuid.uuid4()}", headers=headers_a)
    assert foreign.status_code == unknown.status_code == 404
    assert foreign.json() == unknown.json() == {"error": {"code": "key_not_found", "message": "API key not found"}}
    assert client.get(KEYS, headers=headers_b).json()["keys"][0]["is_active"] is True  # untouched


def test_a_key_id_that_is_not_a_uuid_is_422(client):
    headers, _, _ = make_tenant(client)
    res = client.delete(f"{KEYS}/not-a-uuid", headers=headers)
    assert res.status_code == 422
    assert res.json()["error"]["details"] == [{"field": "key_id", "issue": "must be a valid UUID"}]
    assert "not-a-uuid" not in res.text
