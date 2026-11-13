"""Passwords, kept only as a salted scrypt hash, in the form scrypt$16384$8$1$<salt hex>$<hash hex>. A password is
never logged, printed or returned, and neither is its hash."""

from __future__ import annotations

import hashlib
import hmac
import secrets

N, R, P = 2**14, 8, 1  # scrypt's cost, block size and parallelism
HASH_BYTES = 32
SALT_BYTES = 16
MIN_LENGTH = 8  # characters
_MAX_MEMORY = 64 * 1024 * 1024  # scrypt with N and R above needs 16 MiB; room for a stored form made with more


def hash_password(password: str) -> str:
    """The stored form of a password, with a salt of its own."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, N, R, P, HASH_BYTES)
    return f"scrypt${N}${R}${P}${salt.hex()}${digest.hex()}"


def matches(password: str, stored: str) -> bool:
    """Whether `password` is the one `stored` was made from, compared in constant time. A stored form that cannot be
    read matches no password."""
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = bytes.fromhex(digest)
        found = _scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p), len(expected))
    except ValueError:  # not six parts, not hex or numbers, or settings scrypt refuses
        return False
    return hmac.compare_digest(found, expected)


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, length: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=length, maxmem=_MAX_MEMORY)
