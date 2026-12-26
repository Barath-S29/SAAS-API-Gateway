"""Request and response bodies for API-key management (see docs/api_contract_identity.md)."""
import uuid
from datetime import datetime

from pydantic import BaseModel


class ApiKeyCreated(BaseModel):
    """The only response that ever contains a plaintext key."""

    id: uuid.UUID
    key: str
    key_prefix: str
    created_at: datetime


class ApiKeyListItem(BaseModel):
    # Deliberately no key and no hash: a listed key can only be identified, never used.
    id: uuid.UUID
    key_prefix: str
    is_active: bool
    created_at: datetime
    revoked_at: datetime | None


class ApiKeyList(BaseModel):
    keys: list[ApiKeyListItem]
