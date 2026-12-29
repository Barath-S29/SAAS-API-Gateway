"""API-key management. Every query is scoped by tenant_id: a tenant can only ever touch its own keys."""
import uuid

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models import ApiKey, Tenant
from app.services.api_key_service import NewApiKey


class KeyLimitReached(Exception):
    pass


class AccountDisabled(Exception):
    pass


class LockTimeout(Exception):
    """The tenant-row lock was not granted in time (many simultaneous creations)."""


_LOCK_NOT_AVAILABLE = "55P03"  # Postgres SQLSTATE raised when lock_timeout expires


def create_key(
    db: Session, tenant_id: uuid.UUID, key: NewApiKey, max_active: int, lock_timeout_seconds: int
) -> ApiKey:
    """Insert a key unless the tenant already has max_active active ones.

    The tenant row is locked BEFORE counting. Without the lock, ten simultaneous
    requests would all count 4, all pass the check, and all insert. With it, the
    second request waits until the first commits, then counts 5 and is refused.

    The wait is bounded: a tenant hammering this endpoint queues its own requests
    on one row lock, and each queued request holds a pooled DB connection. After
    lock_timeout the request gives up, so it cannot starve other tenants.
    """
    # set_config(..., true) is SET LOCAL with a bound parameter: it lasts only for
    # this transaction, so the pooled connection is not left with a changed setting.
    db.execute(text("SELECT set_config('lock_timeout', :ms, true)"), {"ms": str(lock_timeout_seconds * 1000)})
    try:
        is_active = db.execute(
            select(Tenant.is_active).where(Tenant.id == tenant_id).with_for_update()
        ).scalar_one()
    except OperationalError as exc:
        db.rollback()
        if getattr(exc.orig, "sqlstate", None) == _LOCK_NOT_AVAILABLE:
            raise LockTimeout from None
        raise
    if not is_active:  # deactivated after the token was checked
        db.rollback()
        raise AccountDisabled
    active_keys = db.scalar(
        select(func.count()).select_from(ApiKey).where(ApiKey.tenant_id == tenant_id, ApiKey.is_active.is_(True))
    )
    if active_keys >= max_active:
        db.rollback()  # releases the tenant lock
        raise KeyLimitReached
    api_key = ApiKey(tenant_id=tenant_id, key_prefix=key.prefix, key_hash=key.key_hash)
    db.add(api_key)
    db.commit()
    return api_key


def list_keys(db: Session, tenant_id: uuid.UUID) -> list[ApiKey]:
    """All of the tenant's keys, revoked ones included, newest first."""
    return list(
        db.execute(select(ApiKey).where(ApiKey.tenant_id == tenant_id).order_by(ApiKey.created_at.desc())).scalars()
    )


def revoke_key(db: Session, tenant_id: uuid.UUID, key_id: uuid.UUID) -> bool:
    """Revoke a key. False means no such key for this tenant.

    Revoking an already revoked key succeeds and leaves revoked_at alone. The
    single UPDATE ... WHERE is_active is atomic, so two simultaneous revokes
    cannot both write a timestamp.
    """
    result = db.execute(
        update(ApiKey)
        .where(ApiKey.id == key_id, ApiKey.tenant_id == tenant_id, ApiKey.is_active.is_(True))
        .values(is_active=False, revoked_at=func.now())
    )
    if result.rowcount == 0:
        # Either already revoked (fine) or not this tenant's key (404, never 403,
        # so another tenant's key ids are not confirmed to exist).
        exists = db.scalar(select(ApiKey.id).where(ApiKey.id == key_id, ApiKey.tenant_id == tenant_id))
        db.rollback()
        return exists is not None
    db.commit()
    return True
