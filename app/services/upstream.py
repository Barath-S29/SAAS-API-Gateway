"""The OpenWeatherMap client. The only place the upstream credential is used.

Everything is mapped to two exceptions so callers (and clients) never see
upstream detail. The request URL carries the credential as a query parameter,
so no exception raised here may include it, or carry one that does.
"""
import asyncio
import json
import logging
import math

import httpx

from app.core.config import settings

OPENWEATHER_CURRENT_URL = "https://api.openweathermap.org/data/2.5/weather"

# A current-weather answer is a few KB. Anything near this size is not one.
_MAX_BODY_BYTES = 1_000_000

# httpx and httpcore log request details (the URL, with the credential) at
# INFO/DEBUG. Keep both above INFO even if the app's logging is set up more verbosely.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


class UpstreamError(Exception):
    """OpenWeather failed or answered something we cannot accept (contract: 502).

    status is OpenWeather's HTTP status when there was one, for usage logging
    later; it is never copied into a client-facing message.
    """

    def __init__(self, status: int | None = None):
        super().__init__()
        self.status = status


class UpstreamTimeout(Exception):
    """OpenWeather did not answer in time (contract: 504)."""


def build_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """One shared client per process (connection reuse). `transport` lets tests
    substitute a fake upstream; production passes nothing."""
    return httpx.AsyncClient(
        transport=transport,
        # These are PER-OPERATION limits (connect, each read, ...). The overall
        # deadline is enforced separately in fetch_current_weather.
        timeout=httpx.Timeout(settings.upstream_total_timeout_seconds, connect=settings.upstream_connect_timeout_seconds),
        follow_redirects=False,  # a redirect would resend the credential somewhere else
    )


def _reject_non_finite(constant: str):
    # json accepts the tokens NaN/Infinity by default, but they cannot be sent back as valid JSON.
    raise ValueError(constant)


def _finite_float(text: str) -> float:
    # A literal like 1e999 never reaches the hook above: float() silently turns it
    # into infinity, which would only fail later, while building our response.
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


async def _get_body(client: httpx.AsyncClient, lat: float, lon: float, units: str) -> bytes:
    params = {"lat": lat, "lon": lon, "units": units, "appid": settings.openweather_api_key.get_secret_value()}
    async with client.stream("GET", OPENWEATHER_CURRENT_URL, params=params) as response:
        if response.status_code != 200:
            raise UpstreamError(response.status_code)
        # bytearray grows in place; `bytes +=` would copy the whole buffer per chunk.
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > _MAX_BODY_BYTES:
                raise UpstreamError(response.status_code)
        return bytes(body)


async def fetch_current_weather(client: httpx.AsyncClient, lat: float, lon: float, units: str) -> dict:
    """Return OpenWeather's current-weather JSON object, or raise.

    No retries in V1. Anything other than a 200 with a JSON object is an
    UpstreamError. That includes upstream 401 and 429: they mean OUR shared
    credential is wrong or exhausted, which is not the tenant's problem and not
    something to expose.
    """
    # The failure is only RECORDED inside the except blocks and raised after them.
    # Raising inside an except block would attach the original exception (whose
    # text contains the full URL, credential included) as __context__, where a
    # logger or error tracker could still find it.
    failure: Exception | None = None
    body = b""
    try:
        # Overall deadline: httpx's own timeouts restart on every read, so a
        # server dripping one byte every few seconds would never trip them.
        async with asyncio.timeout(settings.upstream_total_timeout_seconds):
            body = await _get_body(client, lat, lon, units)
    except UpstreamError as exc:  # ours: carries a status, nothing else
        failure = exc
    except (httpx.TimeoutException, TimeoutError):
        failure = UpstreamTimeout()
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError):
        failure = UpstreamError()  # connection refused, DNS failure, etc.
    if failure is not None:
        raise failure

    try:
        parsed = json.loads(body, parse_constant=_reject_non_finite, parse_float=_finite_float)
    except (ValueError, RecursionError):  # RecursionError: absurdly deep nesting; not a ValueError
        parsed = None
    if not isinstance(parsed, dict):
        failure = UpstreamError(200)
    if failure is not None:
        raise failure
    return parsed
