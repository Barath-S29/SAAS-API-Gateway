"""Request and response bodies for signup and login (see docs/api_contract_identity.md)."""
import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, EmailStr, Field, SecretStr


def _normalize_email(value: object) -> object:
    # Emails are stored lowercase (a CHECK constraint enforces it), so
    # "Dev@Example.com " must match "dev@example.com" at signup and login.
    return value.strip().lower() if isinstance(value, str) else value


class SignupRequest(BaseModel):
    email: Annotated[EmailStr, BeforeValidator(_normalize_email)]
    # SecretStr prints as '**********' if a model is ever logged.
    # Length is the only password rule. 128 bounds the work an attacker can force on argon2.
    password: Annotated[SecretStr, Field(min_length=12, max_length=128)]


class LoginRequest(BaseModel):
    # Shape only, no password policy: tightening the signup rules later must
    # never lock existing tenants out.
    email: Annotated[str, BeforeValidator(_normalize_email), Field(max_length=254)]
    password: Annotated[SecretStr, Field(max_length=128)]


class TenantOut(BaseModel):
    id: uuid.UUID
    email: str
    plan: str
    created_at: datetime


class ApiKeyCreated(BaseModel):
    """The only response that ever contains a plaintext key."""

    id: uuid.UUID
    key: str
    key_prefix: str
    created_at: datetime


class SignupResponse(BaseModel):
    tenant: TenantOut
    api_key: ApiKeyCreated


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
