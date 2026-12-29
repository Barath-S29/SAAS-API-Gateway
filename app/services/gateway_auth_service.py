"""Resolve an API key presented to the gateway into the caller it belongs to."""
import hmac
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ApiKey, Plan, Tenant
from app.services.api_key_service import KEY_LABEL, PREFIX_LENGTH, hash_api_key

# Longer than any key we issue (8 + 43 chars). Anything bigger is rejected before
# it is hashed or sent to the database.
_MAX_KEY_LENGTH = 128


@dataclass(frozen=True)
class GatewayCaller:
    """Everything the hot path needs, as plain values (no ORM objects), so the
    database connection can be released before any slow upstream work."""

    api_key_id: uuid.UUID
    tenant_id: uuid.UUID
    tenant_is_active: bool
    plan_id: int
    plan_name: str
    requests_per_day: int


def resolve_api_key(db: Session, presented: str) -> GatewayCaller | None:
    """Return the caller, or None for a malformed, unknown or revoked key.

    One query joins key -> tenant -> plan, filtered by the indexed prefix and by
    the key's own is_active flag. The tenant's is_active comes back with it for
    free; the caller decides what a deactivated tenant means (403, not 401).
    """
    if not presented.startswith(KEY_LABEL) or not PREFIX_LENGTH <= len(presented) <= _MAX_KEY_LENGTH:
        return None
    rows = db.execute(
        select(ApiKey.id, ApiKey.key_hash, Tenant.id, Tenant.is_active, Plan.id, Plan.name, Plan.requests_per_day)
        .join(Tenant, Tenant.id == ApiKey.tenant_id)
        .join(Plan, Plan.id == Tenant.plan_id)
        .where(ApiKey.key_prefix == presented[:PREFIX_LENGTH], ApiKey.is_active.is_(True))
    ).all()
    # Free the pooled connection now: the request may spend seconds waiting on
    # the upstream, and a transaction left open would hold the connection all that time.
    db.close()

    presented_hash = hash_api_key(presented)
    for key_id, key_hash, tenant_id, tenant_is_active, plan_id, plan_name, per_day in rows:
        # Constant-time comparison: the prefix narrows candidates, the hash decides.
        if hmac.compare_digest(key_hash, presented_hash):
            return GatewayCaller(key_id, tenant_id, tenant_is_active, plan_id, plan_name, per_day)
    return None
