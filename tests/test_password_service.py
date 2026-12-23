import threading
import time

import anyio
import pytest

from app.services import password_service

pytestmark = pytest.mark.anyio


async def test_hash_is_argon2id_with_chosen_parameters():
    h = await password_service.hash_password("correct horse battery")
    assert h.startswith("$argon2id$")
    assert "m=65536,t=3,p=4" in h


async def test_correct_password_verifies_and_wrong_one_does_not():
    h = await password_service.hash_password("correct horse battery")
    assert await password_service.verify_password(h, "correct horse battery") is True
    assert await password_service.verify_password(h, "wrong password here") is False


async def test_corrupt_stored_hash_returns_false_instead_of_raising():
    assert await password_service.verify_password("not-a-hash", "whatever") is False


async def test_same_password_hashes_differently_each_time():
    a = await password_service.hash_password("same password")
    b = await password_service.hash_password("same password")
    assert a != b  # random salt


async def test_hash_concurrency_never_exceeds_the_cap(monkeypatch):
    running = 0
    peak = 0
    lock = threading.Lock()

    class SlowHasher:
        def hash(self, password):
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.05)
            with lock:
                running -= 1
            return "h"

    monkeypatch.setattr(password_service, "_hasher", SlowHasher())
    async with anyio.create_task_group() as tg:
        for _ in range(8):
            tg.start_soon(password_service.hash_password, "pw")

    cap = password_service.settings.password_hash_concurrency
    assert 1 < peak <= cap


async def test_known_account_correct_and_wrong_password():
    h = await password_service.hash_password("correct horse battery")
    assert await password_service.verify_password_or_dummy(h, "correct horse battery") is True
    assert await password_service.verify_password_or_dummy(h, "wrong password here") is False


async def test_unknown_account_is_always_false_even_if_password_matches_the_dummy(monkeypatch):
    # Pretend the throwaway hash was made from a password the attacker happens to guess.
    # An unknown email must still fail: the dummy check exists only to burn time.
    monkeypatch.setattr(
        password_service, "_dummy_hash", await password_service.hash_password("guessed-it")
    )
    assert await password_service.verify_password_or_dummy(None, "guessed-it") is False


async def test_unknown_and_known_accounts_both_do_exactly_one_full_verification(monkeypatch):
    calls = []
    real_verify = password_service.verify_password

    async def spy(stored_hash, password):
        calls.append(stored_hash)
        return await real_verify(stored_hash, password)

    h = await password_service.hash_password("correct horse battery")
    monkeypatch.setattr(password_service, "verify_password", spy)

    await password_service.verify_password_or_dummy(None, "anything")
    await password_service.verify_password_or_dummy(h, "anything")

    # Same amount of work on both paths is what keeps login timing uniform.
    assert calls == [password_service._dummy_hash, h]


async def test_corrupt_stored_hash_still_costs_a_full_verification(monkeypatch):
    # Otherwise an account with a damaged hash would answer instantly and
    # reveal that the email exists.
    seen = []
    real = password_service._hasher

    class Spy:
        def verify(self, stored_hash, password):
            seen.append(stored_hash)
            return real.verify(stored_hash, password)

    monkeypatch.setattr(password_service, "_hasher", Spy())
    assert await password_service.verify_password_or_dummy("", "whatever") is False
    assert seen == ["", password_service._dummy_hash]
