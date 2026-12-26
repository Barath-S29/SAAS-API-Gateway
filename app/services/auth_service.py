"""
Database side of signup and login.

Functions here are synchronous (SQLAlchemy sync engine); route handlers call
them through a worker thread so the event loop is never blocked.
"""
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ApiKey, Plan, Tenant
from app.services.api_key_service import NewApiKey

DEFAULT_PLAN_NAME = "free"
# Name of the unique constraint on tenants.email (see the naming convention in app/db/base.py).
EMAIL_UNIQUE_CONSTRAINT = "uq_tenants_email"


class EmailAlreadyRegistered(Exception):
    pass


@dataclass(frozen=True)
class SignupResult:
    tenant: Tenant
    plan_name: str
    api_key: ApiKey


@dataclass(frozen=True)
class LoginRecord:
    """Plain values, not an ORM object: the session is closed before the slow
    password check, and a detached ORM object would reload itself lazily."""

    tenant_id: uuid.UUID
    password_hash: str
    is_active: bool


def create_tenant_with_first_key(
    db: Session, email: str, password_hash: str, key: NewApiKey
) -> SignupResult:
    """Insert the tenant (Free plan) and its first key in ONE transaction.

    Duplicate emails are caught from the database's unique constraint rather
    than a prior SELECT: a check-then-insert would let two simultaneous
    signups both pass the check.
    """
    plan = db.execute(select(Plan).where(Plan.name == DEFAULT_PLAN_NAME)).scalar_one()
    tenant = Tenant(email=email, password_hash=password_hash, plan_id=plan.id)
    try:
        db.add(tenant)
        db.flush()  # assigns tenant.id; raises here if the email already exists
        api_key = ApiKey(tenant_id=tenant.id, key_prefix=key.prefix, key_hash=key.key_hash)
        db.add(api_key)
        db.commit()
    except IntegrityError as exc:
        db.rollback()  # undoes the tenant too, so no tenant ever exists without a key
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint == EMAIL_UNIQUE_CONSTRAINT:
            raise EmailAlreadyRegistered from None
        raise  # any other integrity failure is a bug, not a duplicate email
    return SignupResult(tenant=tenant, plan_name=plan.name, api_key=api_key)


def find_login_record(db: Session, email: str) -> LoginRecord | None:
    tenant = db.execute(select(Tenant).where(Tenant.email == email)).scalar_one_or_none()
    record = (
        LoginRecord(tenant.id, tenant.password_hash, tenant.is_active) if tenant else None
    )
    # Give the pooled connection back now: the caller is about to wait on a
    # ~40 ms hash that may also queue behind others, and holding a connection
    # through that wait could exhaust the pool under load.
    db.close()
    return record
