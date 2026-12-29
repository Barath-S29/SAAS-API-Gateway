from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api import auth, gateway, keys
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.api.errors import (
    ApiError,
    api_error_handler,
    http_error_handler,
    overloaded_handler,
    unhandled_error_handler,
    validation_error_handler,
)
from app.services.key_service import LockTimeout
from app.services.password_service import HashQueueFull
from app.services.upstream import build_client

@asynccontextmanager
async def lifespan(app: FastAPI):
    # One upstream client for the whole process, so connections are reused.
    app.state.http = build_client()
    yield
    await app.state.http.aclose()


app = FastAPI(title="SaaS API Gateway", lifespan=lifespan)

# Replace FastAPI's default error bodies so every failure has the contract's shape.
app.add_exception_handler(ApiError, api_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)
app.add_exception_handler(StarletteHTTPException, http_error_handler)
app.add_exception_handler(Exception, unhandled_error_handler)
# Overload is a 503 with Retry-After, never a 500. PoolTimeout is SQLAlchemy's
# "no free DB connection within pool_timeout" error.
for overload in (HashQueueFull, PoolTimeout, LockTimeout):
    app.add_exception_handler(overload, overloaded_handler)

app.include_router(auth.router, prefix="/api/v1")
app.include_router(keys.router, prefix="/api/v1")
app.include_router(gateway.router, prefix="/api/v1")
