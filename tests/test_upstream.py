"""The OpenWeather client against a fake upstream. Nothing here touches the network."""
import logging
import traceback

import httpx
import pytest

from app.core.config import settings
from app.services import upstream

pytestmark = pytest.mark.anyio

SECRET = settings.openweather_api_key.get_secret_value()
SAMPLE = {"cod": 200, "name": "Testville", "main": {"temp": 12.3}}


def client_returning(handler):
    return upstream.build_client(httpx.MockTransport(handler))


async def call(handler):
    async with client_returning(handler) as client:
        return await upstream.fetch_current_weather(client, 12.34, -56.78, "metric")


async def test_success_returns_the_body_and_sends_the_expected_request():
    seen = {}

    def handler(request):
        seen["request"] = request
        return httpx.Response(200, json=SAMPLE)

    assert await call(handler) == SAMPLE
    request = seen["request"]
    assert request.method == "GET" and request.url.path == "/data/2.5/weather"
    assert request.url.host == "api.openweathermap.org"
    assert dict(request.url.params) == {"lat": "12.34", "lon": "-56.78", "units": "metric", "appid": SECRET}


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 502, 503])
async def test_any_non_200_is_an_upstream_error_carrying_only_the_status(status):
    with pytest.raises(upstream.UpstreamError) as caught:
        await call(lambda request: httpx.Response(status, json={"cod": status, "message": "upstream detail"}))
    assert caught.value.status == status
    assert "upstream detail" not in str(caught.value)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"<html>not json</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json="a string"),
        httpx.Response(200, content=b""),
    ],
)
async def test_an_unreadable_or_non_object_body_is_an_upstream_error(response):
    with pytest.raises(upstream.UpstreamError):
        await call(lambda request: response)


@pytest.mark.parametrize("error", [httpx.ConnectTimeout("t"), httpx.ReadTimeout("t"), httpx.PoolTimeout("t")])
async def test_timeouts_are_upstream_timeout(error):
    def handler(request):
        raise error

    with pytest.raises(upstream.UpstreamTimeout):
        await call(handler)


async def test_connection_failures_are_upstream_error_without_a_status():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(upstream.UpstreamError) as caught:
        await call(handler)
    assert caught.value.status is None


async def test_failures_never_leak_the_credential_even_in_a_traceback():
    def handler(request):
        # Real httpx errors quote the full URL, which contains the credential.
        raise httpx.ConnectError(f"failed for {request.url}")

    with pytest.raises(upstream.UpstreamError) as caught:
        await call(handler)
    printed = "".join(traceback.format_exception(caught.value))
    assert SECRET not in printed and SECRET not in repr(caught.value)


def test_the_client_uses_the_contract_timeouts_and_never_follows_redirects():
    client = upstream.build_client()
    assert client.timeout.connect == settings.upstream_connect_timeout_seconds == 2
    assert client.timeout.read == settings.upstream_total_timeout_seconds == 5
    assert client.follow_redirects is False


def test_the_http_library_cannot_log_request_urls_at_info():
    # httpx logs full URLs (credential included) at INFO.
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
