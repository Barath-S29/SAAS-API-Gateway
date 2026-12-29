import pytest
from pydantic import ValidationError

from app.core.config import Settings

URL = "postgresql+psycopg://u:p@127.0.0.1:1/db"


def make(**overrides):
    # _env_file=None: ignore the developer's real .env so tests are isolated.
    return Settings(_env_file=None, database_url=URL, **overrides)


def test_secret_shorter_than_32_chars_is_rejected():
    with pytest.raises(ValidationError):
        make(jwt_secret_key="x" * 31)


def test_missing_secret_is_rejected(monkeypatch):
    monkeypatch.delenv("JWT_SECRET_KEY")
    with pytest.raises(ValidationError):
        make()


def test_valid_secret_is_accepted_and_hidden_in_repr():
    s = make(jwt_secret_key="s" * 40)
    assert s.jwt_secret_key.get_secret_value() == "s" * 40
    assert "s" * 40 not in repr(s)


def test_defaults_match_the_contract():
    s = make(jwt_secret_key="s" * 40)
    assert (s.jwt_issuer, s.jwt_audience) == ("saas-api-gateway", "gateway-account-api")
    assert s.jwt_access_ttl_seconds == 900
    assert s.max_active_keys_per_tenant == 5
    assert s.password_hash_concurrency == 2
    assert s.db_connect_timeout_seconds == 5


def test_rejected_secret_is_not_echoed_in_the_error():
    bad = "short-but-real-looking-secret"  # 28 chars, below the minimum
    with pytest.raises(ValidationError) as exc:
        make(jwt_secret_key=bad)
    assert bad not in str(exc.value)


def test_database_url_password_is_hidden_in_repr():
    s = make(jwt_secret_key="s" * 40)
    assert "u:p@" not in repr(s)


def test_openweather_key_is_required_and_the_example_placeholder_is_refused(monkeypatch):
    monkeypatch.delenv("OPENWEATHER_API_KEY")
    with pytest.raises(ValidationError):
        make(jwt_secret_key="s" * 40)
    with pytest.raises(ValidationError):
        make(jwt_secret_key="s" * 40, openweather_api_key="CHANGE_ME")


def test_openweather_key_is_hidden_in_repr():
    s = make(jwt_secret_key="s" * 40, openweather_api_key="ow-not-real-value")
    assert "ow-not-real-value" not in repr(s)


@pytest.mark.parametrize("value", ["CHANGE_ME", " CHANGE_ME", "change_me", "Change_Me ", "   ", "\t"])
def test_placeholder_and_blank_openweather_keys_are_refused(value):
    with pytest.raises(ValidationError):
        make(jwt_secret_key="s" * 40, openweather_api_key=value)


def test_openweather_key_is_stored_without_surrounding_whitespace():
    s = make(jwt_secret_key="s" * 40, openweather_api_key="  real-looking-key \n")
    assert s.openweather_api_key.get_secret_value() == "real-looking-key"
