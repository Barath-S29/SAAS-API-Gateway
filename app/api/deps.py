"""Authentication dependencies: access token for account management, API key for the gateway."""
from typing import Annotated

from fastapi import Depends
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.api.errors import ApiError
from app.db.session import get_db
from app.models import Tenant
from app.services.gateway_auth_service import GatewayCaller, resolve_api_key
from app.services.token_service import InvalidToken, TokenExpired, decode_access_token

# auto_error=False: FastAPI's built-in failure is a 403 with its own body; the
# contract wants a 401 in the standard error shape, so the checks are done here.
_bearer = HTTPBearer(auto_error=False)

_WWW_AUTHENTICATE = {"WWW-Authenticate": "Bearer"}


def _invalid_token() -> ApiError:
    return ApiError(401, "invalid_token", "Invalid or missing access token", _WWW_AUTHENTICATE)


def get_current_tenant(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> Tenant:
    """Verify the token, then re-check the tenant in the database on EVERY request.

    A JWT cannot be revoked before it expires, so the database check is what
    makes deactivating a tenant take effect immediately.
    """
    if credentials is None:
        raise _invalid_token()
    try:
        tenant_id = decode_access_token(credentials.credentials)
    except TokenExpired:
        raise ApiError(401, "token_expired", "Access token has expired", _WWW_AUTHENTICATE) from None
    except InvalidToken:
        raise _invalid_token() from None
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise _invalid_token()
    if not tenant.is_active:
        raise ApiError(403, "account_disabled", "Account is disabled")
    return tenant


CurrentTenant = Annotated[Tenant, Depends(get_current_tenant)]


# ---- gateway authentication (API key, never an access token) ----------------

# auto_error=False for the same reason as above: the contract's own 401 body.
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def get_gateway_caller(
    presented: Annotated[str | None, Depends(_api_key_header)],
    db: Annotated[Session, Depends(get_db)],
) -> GatewayCaller:
    """Authenticate a gateway call. Missing, malformed, unknown and revoked keys
    all give the same 401, so a caller learns nothing about which keys exist."""
    caller = resolve_api_key(db, presented) if presented else None
    if caller is None:
        raise ApiError(401, "invalid_api_key", "Invalid or missing API key")
    if not caller.tenant_is_active:
        raise ApiError(403, "account_disabled", "Account is disabled")
    return caller


GatewayCallerDep = Annotated[GatewayCaller, Depends(get_gateway_caller)]
