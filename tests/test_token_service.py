import secrets
import uuid

import jwt

from app.core.config import settings
from app.services.token_service import create_access_token

SECRET = settings.jwt_secret_key.get_secret_value()


def test_token_has_exactly_the_contract_claims():
    tenant_id = uuid.uuid4()
    token, expires_in = create_access_token(tenant_id)
    claims = jwt.decode(
        token, SECRET, algorithms=["HS256"], audience=settings.jwt_audience, issuer=settings.jwt_issuer
    )
    assert set(claims) == {"sub", "iss", "aud", "iat", "exp"}
    assert claims["sub"] == str(tenant_id)
    assert claims["exp"] - claims["iat"] == expires_in == 900


def test_token_is_signed_with_hs256():
    token, _ = create_access_token(uuid.uuid4())
    assert jwt.get_unverified_header(token)["alg"] == "HS256"


def test_token_signed_with_another_key_is_rejected():
    token, _ = create_access_token(uuid.uuid4())
    try:
        jwt.decode(token, secrets.token_urlsafe(48), algorithms=["HS256"],
                   audience=settings.jwt_audience, issuer=settings.jwt_issuer)
    except jwt.InvalidSignatureError:
        return
    raise AssertionError("token verified with the wrong key")
