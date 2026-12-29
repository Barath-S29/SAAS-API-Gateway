"""
API key generation.

A key is shown to the tenant exactly once. Only its SHA-256 hash and a short
lookup prefix are stored, so a database leak does not leak usable keys.
"""
import hashlib
import secrets
from dataclasses import dataclass

KEY_LABEL = "gw_live_"
# The 8-char label plus the first 8 chars of the secret. Must match the
# api_keys.key_prefix column width (VARCHAR(16)).
PREFIX_LENGTH = 16


@dataclass(frozen=True)
class NewApiKey:
    plaintext: str  # returned to the tenant once, never stored or logged
    prefix: str
    key_hash: str


def hash_api_key(key: str) -> str:
    """The one place keys are hashed, so creation and lookup can never disagree.

    The key is high-entropy, so a fast hash is correct here; slow hashing
    (argon2) is only for human-chosen passwords.
    """
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def generate_api_key() -> NewApiKey:
    # 32 random bytes from the OS CSPRNG.
    key = KEY_LABEL + secrets.token_urlsafe(32)
    return NewApiKey(plaintext=key, prefix=key[:PREFIX_LENGTH], key_hash=hash_api_key(key))
