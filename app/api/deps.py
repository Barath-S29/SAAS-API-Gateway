"""Authentication for account-management endpoints (access token, not API key)."""
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.api.errors import ApiError
from app.db.session import get_db
from app.models import Tenant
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
