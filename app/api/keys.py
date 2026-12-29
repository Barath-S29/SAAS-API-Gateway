"""API-key management for the authenticated tenant.

Handlers are plain `def`: nothing here is slow CPU work (no password hashing),
and FastAPI runs sync handlers in a worker thread, so the blocking database
calls never stall the event loop.
"""
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.api.deps import CurrentTenant
from app.api.errors import ApiError
from app.core.config import settings
from app.db.session import get_db
from app.schemas.keys import ApiKeyCreated, ApiKeyList
from app.services import key_service
from app.services.api_key_service import generate_api_key

router = APIRouter(prefix="/keys", tags=["keys"])

DbSession = Annotated[Session, Depends(get_db)]


@router.post("", status_code=201, response_model=ApiKeyCreated)
def create_key(tenant: CurrentTenant, response: Response, db: DbSession):
    # The response carries a plaintext API key: no cache may keep a copy.
    response.headers["Cache-Control"] = "no-store"
    key = generate_api_key()  # generated and hashed before the transaction, which stays short
    try:
        api_key = key_service.create_key(
            db, tenant.id, key, settings.max_active_keys_per_tenant, settings.db_lock_timeout_seconds
        )
    except key_service.KeyLimitReached:
        raise ApiError(409, "key_limit_reached", "Active API key limit reached") from None
    except key_service.AccountDisabled:
        raise ApiError(403, "account_disabled", "Account is disabled") from None
    return {
        "id": api_key.id,
        "key": key.plaintext,
        "key_prefix": key.prefix,
        "created_at": api_key.created_at,
    }


@router.get("", response_model=ApiKeyList)
def list_keys(tenant: CurrentTenant, response: Response, db: DbSession):
    # Not secret, but per-tenant data: keep shared caches from storing it.
    response.headers["Cache-Control"] = "no-store"
    return {"keys": key_service.list_keys(db, tenant.id)}


@router.delete("/{key_id}", status_code=204, response_class=Response)
def revoke_key(key_id: uuid.UUID, tenant: CurrentTenant, db: DbSession):
    if not key_service.revoke_key(db, tenant.id, key_id):
        raise ApiError(404, "key_not_found", "API key not found")
