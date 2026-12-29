"""
Password hashing (argon2id), safe to call from async route handlers.

Two problems are solved here:
1. An argon2 hash is ~40 ms of pure CPU work. Run on the event loop it would
   freeze every other request, so it runs in a worker thread.
2. Each hash allocates ~64 MiB. A semaphore caps how many run at once, so a
   burst of logins queues up instead of exhausting memory.
"""
import asyncio
import secrets
from contextlib import asynccontextmanager

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from starlette.concurrency import run_in_threadpool

from app.core.config import settings

# Explicit parameters (the library defaults, written out so a library upgrade
# can never change them silently): 3 passes, 64 MiB, 4 lanes.
_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)

# A Semaphore belongs to the event loop it first waits on. The server runs one
# loop for its whole life, so one gate is enough; the loop check only matters
# for tests, where every test client brings its own loop.
_gate_state: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _gate() -> asyncio.Semaphore:
    global _gate_state
    loop = asyncio.get_running_loop()
    if _gate_state is None or _gate_state[0] is not loop:
        _gate_state = (loop, asyncio.Semaphore(settings.password_hash_concurrency))
    return _gate_state[1]


class HashQueueFull(Exception):
    """Too many requests are already waiting for a hash slot."""


# Requests running or waiting for a slot. Plain int is safe: the event loop is
# single-threaded and there is no await between the check and the increment.
_pending = 0


@asynccontextmanager
async def _hash_slot():
    """Hold a hash slot, or refuse immediately when the waiting line is too long.

    Refusing early is the point: a flood of logins must not build an unbounded
    queue that makes every legitimate login wait behind it.
    """
    global _pending
    if _pending >= settings.password_hash_concurrency + settings.password_hash_max_queue:
        raise HashQueueFull
    _pending += 1
    try:
        async with _gate():
            yield
    finally:
        _pending -= 1


# A real hash of a random throwaway password, made once when the app starts
# with the SAME parameters as real hashes. Used so that logging in with an
# unknown email costs as much time as logging in with a known one.
_dummy_hash = _hasher.hash(secrets.token_urlsafe(16))


async def hash_password(password: str) -> str:
    """Return the encoded argon2id hash (salt and parameters are included)."""
    async with _hash_slot():
        return await run_in_threadpool(_hasher.hash, password)


async def verify_password(stored_hash: str, password: str) -> bool:
    """True only if the password matches. A wrong password and a corrupt
    stored hash both return False; neither raises to the caller."""
    async with _hash_slot():
        return await run_in_threadpool(_verify_sync, stored_hash, password)


def _verify_sync(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except InvalidHashError:
        # A corrupt or empty stored hash would otherwise fail instantly, and
        # that speed difference would reveal the account exists. Spend the
        # same time a normal check costs, then fail closed.
        try:
            _hasher.verify(_dummy_hash, password)
        except VerificationError:
            pass
        return False
    except VerificationError:  # includes VerifyMismatchError (wrong password)
        return False


async def verify_password_or_dummy(stored_hash: str | None, password: str) -> bool:
    """Verify a login attempt without revealing whether the account exists.

    stored_hash is None when the email is unknown.
    """
    # One shared code path: both cases do exactly one full argon2 check, so
    # response time cannot tell a known email from an unknown one.
    hash_to_check = stored_hash if stored_hash is not None else _dummy_hash
    matched = await verify_password(hash_to_check, password)
    # The dummy check only burns time; its result must never count as a login.
    return matched and stored_hash is not None
