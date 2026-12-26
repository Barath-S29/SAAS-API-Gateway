"""Signup and login. Thin handlers: validation and rules live in schemas and services."""
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.errors import ApiError
from app.db.session import get_db
from app.schemas.auth import LoginRequest, LoginResponse, SignupRequest, SignupResponse
from app.services.api_key_service import generate_api_key
from app.services.auth_service import (
    EmailAlreadyRegistered,
    create_tenant_with_first_key,
    find_login_record,
)
from app.services.password_service import hash_password, verify_password_or_dummy
from app.services.token_service import create_access_token

router = APIRouter(prefix="/auth", tags=["auth"])

DbSession = Annotated[Session, Depends(get_db)]


def _invalid_credentials() -> ApiError:
    # Same body and status for every login failure, so a response never reveals
    # whether the email exists, the password was wrong, or the account is disabled.
    # A fresh exception per request: re-raising one shared instance would keep
    # growing its traceback.
    return ApiError(401, "invalid_credentials", "Invalid email or password", {"WWW-Authenticate": "Bearer"})


@router.post("/signup", status_code=201, response_model=SignupResponse)
async def signup(body: SignupRequest, response: Response, db: DbSession):
    # The response carries a plaintext API key: no cache may keep a copy.
    response.headers["Cache-Control"] = "no-store"
    # Hash and generate the key before the transaction so it stays short.
    password_hash = await hash_password(body.password.get_secret_value())
    key = generate_api_key()
    try:
        result = await run_in_threadpool(
            create_tenant_with_first_key, db, body.email, password_hash, key
        )
    except EmailAlreadyRegistered:
        raise ApiError(409, "email_already_registered", "Email is already registered") from None
    return {
        "tenant": {
            "id": result.tenant.id,
            "email": result.tenant.email,
            "plan": result.plan_name,
            "created_at": result.tenant.created_at,
        },
        "api_key": {
            "id": result.api_key.id,
            "key": key.plaintext,
            "key_prefix": key.prefix,
            "created_at": result.api_key.created_at,
        },
    }


@router.post("/login", response_model=LoginResponse)
async def login(body: LoginRequest, response: Response, db: DbSession):
    response.headers["Cache-Control"] = "no-store"
    record = await run_in_threadpool(find_login_record, db, body.email)
    # Unknown emails still pay for one full password check (dummy hash), so
    # response time does not reveal which emails are registered.
    password_ok = await verify_password_or_dummy(
        record.password_hash if record else None, body.password.get_secret_value()
    )
    if record is None or not password_ok or not record.is_active:
        raise _invalid_credentials()
    token, expires_in = create_access_token(record.tenant_id)
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_in}
