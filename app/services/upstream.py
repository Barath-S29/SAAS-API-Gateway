"""The OpenWeatherMap client. The only place the upstream credential is used.

Everything is mapped to two exceptions so callers (and clients) never see
upstream detail. The request URL carries the credential as a query parameter,
so no exception raised here may include it.
"""
import logging

import httpx

from app.core.config import settings

OPENWEATHER_CURRENT_URL = "https://api.openweathermap.org/data/2.5/weather"

# httpx logs every request URL at INFO, and our URL contains the credential.
# Keep that logger above INFO even if the app's logging is configured more verbosely.
logging.getLogger("httpx").setLevel(logging.WARNING)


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
        timeout=httpx.Timeout(settings.upstream_total_timeout_seconds, connect=settings.upstream_connect_timeout_seconds),
        follow_redirects=False,  # a redirect would resend the credential somewhere else
    )


async def fetch_current_weather(client: httpx.AsyncClient, lat: float, lon: float, units: str) -> dict:
    """Return OpenWeather's current-weather JSON object, or raise.

    No retries in V1. Anything other than a 200 with a JSON object is an
    UpstreamError. That includes upstream 401 and 429: they mean OUR shared
    credential is wrong or exhausted, which is not the tenant's problem and not
    something to expose.
    """
    try:
        response = await client.get(
            OPENWEATHER_CURRENT_URL,
            params={"lat": lat, "lon": lon, "units": units, "appid": settings.openweather_api_key.get_secret_value()},
        )
    except httpx.TimeoutException:
        raise UpstreamTimeout from None  # `from None`: the original error text holds the URL
    except httpx.HTTPError:
        raise UpstreamError from None  # connection refused, DNS failure, etc.

    if response.status_code != 200:
        raise UpstreamError(response.status_code)
    try:
        body = response.json()
    except ValueError:
        raise UpstreamError(response.status_code) from None
    if not isinstance(body, dict):
        raise UpstreamError(response.status_code)
    return body
