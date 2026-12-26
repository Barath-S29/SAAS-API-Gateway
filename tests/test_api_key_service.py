import hashlib

from app.services.api_key_service import generate_api_key


def test_key_has_label_prefix_and_sha256_hash():
    key = generate_api_key()
    assert key.plaintext.startswith("gw_live_")
    assert key.prefix == key.plaintext[:16]
    assert key.key_hash == hashlib.sha256(key.plaintext.encode()).hexdigest()


def test_stored_values_do_not_contain_the_secret_part():
    key = generate_api_key()
    secret = key.plaintext[len("gw_live_"):]
    assert secret not in key.key_hash
    assert secret not in key.prefix  # prefix holds only the first 8 secret chars


def test_keys_are_unique_and_long_enough():
    keys = {generate_api_key().plaintext for _ in range(200)}
    assert len(keys) == 200
    assert all(len(k) >= len("gw_live_") + 43 for k in keys)  # 32 random bytes, base64url
