"""GET /api/v1/weather end to end, with a fake OpenWeather behind it."""
import httpx
import pytest
from sqlalchemy import update
from starlette.testclient import TestClient

from app.api.gateway import get_http_client
from app.core.config import settings
from app.db.session import engine
from app.main import app
from app.models import ApiKey, Tenant
from app.services import upstream
from tests.test_api_keys import make_tenant

URL = "/api/v1/weather"
SECRET = settings.openweather_api_key.get_secret_value()
SAMPLE = {"cod": 200, "name": "Testville", "main": {"temp": 12.3}}


class FakeUpstream:
    """Stands in for OpenWeather: records what it was sent, answers as told."""

    def __init__(self):
        self.requests = []
        self.checked_out_during_call = []
        self.respond = lambda request: httpx.Response(200, json=SAMPLE)

    def handler(self, request):
        self.requests.append(request)
        self.checked_out_during_call.append(engine.pool.checkedout())
        return self.respond(request)


@pytest.fixture
def fake(client):
    fake = FakeUpstream()
    http = upstream.build_client(httpx.MockTransport(fake.handler))
    app.dependency_overrides[get_http_client] = lambda: http
    yield fake
    app.dependency_overrides.pop(get_http_client, None)


@pytest.fixture
def key(client):
    _, _, plaintext = make_tenant(client)
    return {"X-API-Key": plaintext}


def get(client, headers, **params):
    return client.get(URL, headers=headers, params=params)


# ---- the happy path --------------------------------------------------------

def test_success_passes_the_upstream_body_through(client, fake, key):
    res = get(client, key, lat=51.5, lon=-0.12)
    assert res.status_code == 200
    assert res.json() == SAMPLE
    assert res.headers["x-cache"] == "MISS"


def test_upstream_gets_rounded_coordinates_default_units_and_only_known_params(client, fake, key):
    get(client, key, lat=10.456, lon=-0.004, foo="bar")
    sent = dict(fake.requests[0].url.params)
    # -0.004 rounds to -0.0, which must become plain 0.0 (one cache key per place).
    assert sent == {"lat": "10.46", "lon": "0.0", "units": "metric", "appid": SECRET}


def test_units_can_be_chosen(client, fake, key):
    get(client, key, lat=1, lon=2, units="imperial")
    assert fake.requests[0].url.params["units"] == "imperial"


def test_the_database_connection_is_released_before_the_upstream_call(client, fake, key):
    get(client, key, lat=1, lon=2)
    # While OpenWeather is being awaited, no pooled DB connection is held.
    assert fake.checked_out_during_call == [0]


def test_the_credential_never_appears_in_a_response(client, fake, key):
    fake.respond = lambda request: httpx.Response(401, json={"message": f"bad key {SECRET}"})
    res = get(client, key, lat=1, lon=2)
    assert SECRET not in res.text and SECRET not in str(res.headers)


# ---- authentication --------------------------------------------------------

def assert_invalid_key(res, fake):
    assert res.status_code == 401
    assert res.json() == {"error": {"code": "invalid_api_key", "message": "Invalid or missing API key"}}
    assert fake.requests == []  # refused before anything reached the upstream


def test_missing_key_is_401(client, fake):
    assert_invalid_key(get(client, {}, lat=1, lon=2), fake)


def test_wrong_and_malformed_keys_are_the_same_401(client, fake, key):
    for presented in ("gw_live_" + "x" * 43, "garbage", "gw_live_", key["X-API-Key"][:-1] + "!"):
        assert_invalid_key(get(client, {"X-API-Key": presented}, lat=1, lon=2), fake)


def test_an_access_token_or_bearer_key_is_not_accepted(client, fake, key):
    token_headers, _, _ = make_tenant(client, email="other@example.com")
    assert_invalid_key(get(client, token_headers, lat=1, lon=2), fake)  # JWT in Authorization
    assert_invalid_key(get(client, {"X-API-Key": token_headers["Authorization"][7:]}, lat=1, lon=2), fake)
    assert_invalid_key(get(client, {"Authorization": f"Bearer {key['X-API-Key']}"}, lat=1, lon=2), fake)


def test_a_revoked_key_is_401(client, fake, key, db):
    db.execute(update(ApiKey).values(is_active=False))
    db.commit()
    assert_invalid_key(get(client, key, lat=1, lon=2), fake)


def test_a_deactivated_tenant_is_403(client, fake, key, db):
    db.execute(update(Tenant).values(is_active=False))
    db.commit()
    res = get(client, key, lat=1, lon=2)
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "account_disabled"
    assert fake.requests == []


def test_a_bad_key_wins_over_bad_parameters(client, fake):
    assert_invalid_key(get(client, {"X-API-Key": "nope"}, lat="abc"), fake)


# ---- validation ------------------------------------------------------------

@pytest.mark.parametrize(
    ("params", "field", "issue"),
    [
        ({"lon": 1}, "lat", "field required"),
        ({"lat": 1}, "lon", "field required"),
        ({"lat": "abc-SENT", "lon": 1}, "lat", "must be a number"),
        ({"lat": 91, "lon": 1}, "lat", "out of range"),
        ({"lat": -90.5, "lon": 1}, "lat", "out of range"),
        ({"lat": 1, "lon": 181}, "lon", "out of range"),
        ({"lat": "nan", "lon": 1}, "lat", "must be a finite number"),
        ({"lat": "inf", "lon": 1}, "lat", "must be a finite number"),
        ({"lat": 1, "lon": 1, "units": "kelvin-SENT"}, "units", "not an allowed value"),
    ],
)
def test_bad_parameters_are_422_with_fixed_messages(client, fake, key, params, field, issue):
    res = get(client, key, **params)
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "validation_error"
    assert {"field": field, "issue": issue} in res.json()["error"]["details"]
    assert "SENT" not in res.text  # submitted values are never echoed
    assert fake.requests == []


def test_boundary_coordinates_are_accepted(client, fake, key):
    for lat, lon in ((90, 180), (-90, -180), (0, 0)):
        assert get(client, key, lat=lat, lon=lon).status_code == 200


# ---- upstream failures -----------------------------------------------------

@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 503])
def test_upstream_failures_are_a_generic_502(client, fake, key, status):
    fake.respond = lambda request: httpx.Response(status, json={"cod": status, "message": "provider detail"})
    res = get(client, key, lat=1, lon=2)
    assert res.status_code == 502
    assert res.json() == {"error": {"code": "upstream_error", "message": "Weather provider error"}}
    assert "provider detail" not in res.text


@pytest.mark.parametrize("content", [b'{"v": 1e999}', b"[" * 900_000])
def test_hostile_upstream_numbers_and_nesting_are_502_not_500(client, fake, key, content):
    # Through the real endpoint: the failure used to surface while serializing the reply.
    fake.respond = lambda request: httpx.Response(200, content=content)
    res = get(client, key, lat=1, lon=2)
    assert res.status_code == 502
    assert res.json()["error"]["code"] == "upstream_error"


def test_an_unreadable_upstream_body_is_502(client, fake, key):
    fake.respond = lambda request: httpx.Response(200, content=b"<html>oops</html>")
    assert get(client, key, lat=1, lon=2).status_code == 502


def test_an_upstream_timeout_is_504(client, fake, key):
    def slow(request):
        raise httpx.ReadTimeout("slow")

    fake.respond = slow
    res = get(client, key, lat=1, lon=2)
    assert res.status_code == 504
    assert res.json()["error"]["code"] == "upstream_timeout"


def test_an_unreachable_upstream_is_502(client, fake, key):
    def refuse(request):
        raise httpx.ConnectError("refused")

    fake.respond = refuse
    assert get(client, key, lat=1, lon=2).status_code == 502


# ---- startup ---------------------------------------------------------------

def test_the_app_creates_and_closes_the_shared_upstream_client_with_its_lifespan():
    with TestClient(app):
        http = app.state.http
        assert not http.is_closed
        assert http.follow_redirects is False
    assert http.is_closed
