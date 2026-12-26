"""
Access tokens (JWT) for account management endpoints.

Claims are exactly sub, iss, aud, iat, exp: no email, no secrets, so a
leaked token reveals nothing beyond the tenant id.
"""
import uuid
from datetime import datetime, timedelta, timezone

import jwt

from app.core.config import settings

# Pinned in code, never read from the token header: trusting the header's
# "alg" is how "alg: none" and algorithm-confusion attacks work.
ALGORITHM = "HS256"


def create_access_token(tenant_id: uuid.UUID) -> tuple[str, int]:
    """Return (signed token, lifetime in seconds)."""
    ttl = settings.jwt_access_ttl_seconds
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(tenant_id),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
    }
    token = jwt.encode(claims, settings.jwt_secret_key.get_secret_value(), algorithm=ALGORITHM)
    return token, ttl


class TokenExpired(Exception):
    pass


class InvalidToken(Exception):
    pass


def decode_access_token(token: str) -> uuid.UUID:
    """Return the tenant id from a valid token.

    PyJWT verifies the signature and algorithm first, so nothing in an
    unsigned or tampered token is trusted, then the claims. Whether the tenant
    still exists and is active is a database question, answered by the caller.
    """
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[ALGORITHM],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["sub", "iss", "aud", "iat", "exp"]},
        )
        return uuid.UUID(claims["sub"])
    except jwt.ExpiredSignatureError:
        raise TokenExpired from None
    except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):  # the last three: sub is not a UUID string
        raise InvalidToken from None
