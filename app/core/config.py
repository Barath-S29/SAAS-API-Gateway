from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Anchor .env to the repository root instead of the current working directory,
# so pytest, scripts and Alembic find it no matter where they are launched from.
REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """
    Centralized app configuration.

    Values are read from environment variables (or a .env file in local dev).
    Never hardcode secrets or connection strings here — this class only
    defines *where* config comes from, not what the values are.
    """

    # hide_input_in_errors: a rejected value (e.g. a too-short real secret) must
    # never be echoed in the validation error, which ends up in logs.
    model_config = SettingsConfigDict(
        env_file=REPO_ROOT / ".env", extra="ignore", hide_input_in_errors=True
    )

    # Postgres connection string, e.g.:
    # postgresql+psycopg://user:password@localhost:5432/gateway
    # SecretStr: the URL contains the DB password, so keep it out of repr()/logs.
    database_url: SecretStr

    # Fail fast instead of hanging forever when Postgres is unreachable.
    db_connect_timeout_seconds: int = Field(default=5, gt=0)

    # HS256 signing key for access tokens. No default on purpose: startup must
    # fail if it is missing. Minimum 32 characters rejects placeholder values.
    # SecretStr keeps it out of repr()/logs; call .get_secret_value() to use it.
    jwt_secret_key: SecretStr = Field(min_length=32)
    jwt_issuer: str = "saas-api-gateway"
    jwt_audience: str = "gateway-account-api"
    jwt_access_ttl_seconds: int = Field(default=900, gt=0)

    max_active_keys_per_tenant: int = Field(default=5, gt=0)

    # The ONE shared OpenWeatherMap credential. No default: startup must fail if
    # it is missing. SecretStr keeps it out of repr()/logs; it is only ever sent
    # to OpenWeatherMap and never appears in a response, error or log line.
    openweather_api_key: SecretStr = Field(min_length=1)

    @field_validator("openweather_api_key")
    @classmethod
    def _not_the_placeholder(cls, value: SecretStr) -> SecretStr:
        # Copying .env.example without editing it, or leaving the value blank,
        # would otherwise start fine and then fail every request; better to
        # refuse to start. Surrounding whitespace and case are ignored, and the
        # stripped value is what gets used, so stray spaces never reach OpenWeather.
        cleaned = value.get_secret_value().strip()
        if not cleaned or cleaned.casefold() == "change_me":
            raise ValueError("set a real OPENWEATHER_API_KEY")
        return SecretStr(cleaned)
    # Per the gateway contract: 2 s to connect, 5 s for the whole call.
    upstream_connect_timeout_seconds: float = Field(default=2, gt=0)
    upstream_total_timeout_seconds: float = Field(default=5, gt=0)

    # How many argon2 hashes may run at once. Each needs ~64 MiB, so this
    # bounds memory use under a burst of signups/logins.
    password_hash_concurrency: int = Field(default=2, gt=0)
    # How many more requests may WAIT for a hash slot. Beyond this, signup and
    # login answer 503 at once instead of queuing without limit.
    password_hash_max_queue: int = Field(default=20, gt=0)

    # Connection pool. Waiting for a free connection is capped, so an overloaded
    # database produces a quick 503 rather than requests stuck for 30 s.
    db_pool_size: int = Field(default=10, gt=0)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout_seconds: int = Field(default=5, gt=0)
    # Longest a key-creation request waits for the tenant-row lock.
    db_lock_timeout_seconds: int = Field(default=3, gt=0)


settings = Settings()
