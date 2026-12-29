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


async def test_a_slow_drip_upstream_hits_the_overall_deadline(monkeypatch):
    import asyncio
    import time

    monkeypatch.setattr(settings, "upstream_total_timeout_seconds", 0.3)

    async def drip(request):
        await asyncio.sleep(5)  # every single step is "fast", the total is not
        return httpx.Response(200, json=SAMPLE)

    started = time.monotonic()
    with pytest.raises(upstream.UpstreamTimeout):
        await call(drip)
    assert time.monotonic() - started < 2


async def test_an_oversized_body_is_refused():
    big = b'{"x": "' + b"a" * (upstream._MAX_BODY_BYTES + 10) + b'"}'
    with pytest.raises(upstream.UpstreamError):
        await call(lambda request: httpx.Response(200, content=big))


async def test_non_finite_numbers_in_the_body_are_refused():
    with pytest.raises(upstream.UpstreamError):
        await call(lambda request: httpx.Response(200, content=b'{"main": {"temp": NaN}}'))


@pytest.mark.parametrize("error", [httpx.StreamError("s"), httpx.InvalidURL("u")])
async def test_less_common_http_library_errors_are_still_upstream_errors(error):
    def handler(request):
        raise error

    with pytest.raises(upstream.UpstreamError):
        await call(handler)


@pytest.mark.parametrize("error", [httpx.ConnectError("x"), httpx.ReadTimeout("x")])
async def test_no_exception_chain_is_attached(error):
    # The original httpx error text contains the full URL, credential included.
    def handler(request):
        raise error

    with pytest.raises((upstream.UpstreamError, upstream.UpstreamTimeout)) as caught:
        await call(handler)
    assert caught.value.__context__ is None and caught.value.__cause__ is None


async def test_nothing_is_logged_with_the_credential_even_at_debug(caplog):
    caplog.set_level(logging.DEBUG)
    await call(lambda request: httpx.Response(200, json=SAMPLE))
    assert SECRET not in caplog.text


def test_the_client_uses_the_contract_timeouts_and_never_follows_redirects():
    client = upstream.build_client()
    assert client.timeout.connect == settings.upstream_connect_timeout_seconds == 2
    assert client.timeout.read == settings.upstream_total_timeout_seconds == 5
    assert client.follow_redirects is False


@pytest.mark.parametrize("name", ["httpx", "httpcore"])
def test_the_http_libraries_cannot_log_request_details_at_info(name):
    # They log full URLs (credential included) at INFO and below.
    assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


# ---- hostile or malformed upstream bodies (Graphify review of PR #15) --------

@pytest.mark.parametrize(
    "content",
    [
        b"[" * 900_000,  # deep nesting: json raises RecursionError, which is not a ValueError
        b'{"v": 1e999}',  # overflows to infinity without ever hitting the NaN/Infinity tokens
        b'{"a": {"b": [1, -1e999]}}',  # the same, nested
        b'{"v": 1' + b"0" * 5000 + b"}",  # integer too long to convert
    ],
)
async def test_hostile_bodies_are_upstream_errors_not_crashes(content):
    with pytest.raises(upstream.UpstreamError):
        await call(lambda request: httpx.Response(200, content=content))


async def test_ordinary_numbers_still_pass():
    body = b'{"temp": 12.5, "big": 1e300, "tiny": 1e-300, "n": 7, "neg": -0.0}'
    assert (await call(lambda request: httpx.Response(200, content=body)))["n"] == 7


async def test_a_body_in_many_tiny_chunks_is_read_in_linear_time():
    import time

    async def chunks():
        for _ in range(150_000):
            yield b"x"

    # Real upstreams do not do this, but a hostile one can. The cost must stay small.
    started = time.monotonic()
    with pytest.raises(upstream.UpstreamError):  # not JSON, so refused after reading
        await call(lambda request: httpx.Response(200, content=chunks()))
    assert time.monotonic() - started < 1.0
