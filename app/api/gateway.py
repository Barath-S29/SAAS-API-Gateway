"""The gateway endpoint: an authenticated, validated call through to OpenWeatherMap.

Rate limiting, caching and usage recording are added in later phases; this is
the bare request path they will be attached to.
"""
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from app.api.deps import GatewayCallerDep
from app.api.errors import ApiError
from app.services.upstream import UpstreamError, UpstreamTimeout, fetch_current_weather

router = APIRouter(tags=["gateway"])


def get_http_client(request: Request) -> httpx.AsyncClient:
    """The shared upstream client created at startup. A dependency so tests can
    swap in a fake upstream."""
    return request.app.state.http


def _normalize(coordinate: float) -> float:
    # 2 decimals is about 1 km. The SAME rounded value is used for the upstream
    # call and (later) the cache key, so a cached answer always matches the
    # parameters that produced it. "+ 0.0" turns -0.0 into 0.0.
    return round(coordinate, 2) + 0.0


@router.get("/weather")
async def get_weather(
    caller: GatewayCallerDep,  # first on purpose: a bad key is a 401 before any 422
    http: Annotated[httpx.AsyncClient, Depends(get_http_client)],
    lat: Annotated[float, Query(ge=-90, le=90, allow_inf_nan=False)],
    lon: Annotated[float, Query(ge=-180, le=180, allow_inf_nan=False)],
    units: Literal["standard", "metric", "imperial"] = "metric",
):
    try:
        body = await fetch_current_weather(http, _normalize(lat), _normalize(lon), units)
    except UpstreamTimeout:
        raise ApiError(504, "upstream_timeout", "Weather provider did not respond in time") from None
    except UpstreamError:
        raise ApiError(502, "upstream_error", "Weather provider error") from None
    return JSONResponse(body, headers={"X-Cache": "MISS"})  # no cache yet: always a miss
