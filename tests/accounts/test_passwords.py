"""A password is kept only as a salted scrypt hash, and checked against it in constant time."""
import hashlib
import hmac

import pytest

from ffdrive.accounts import passwords


def test_a_password_is_kept_as_its_scrypt_hash_with_the_settings_and_a_salt_of_its_own():
    stored = passwords.hash_password("correct horse")
    scheme, n, r, p, salt, digest = stored.split("$")
    assert (scheme, n, r, p) == ("scrypt", "16384", "8", "1")
    assert len(bytes.fromhex(salt)) == 16
    assert bytes.fromhex(digest) == hashlib.scrypt(b"correct horse", salt=bytes.fromhex(salt), n=2**14, r=8, p=1,
                                                   dklen=32)
    assert "correct horse" not in stored


def test_the_same_password_twice_gets_two_salts():
    assert passwords.hash_password("correct horse") != passwords.hash_password("correct horse")


def test_only_the_password_it_was_made_from_matches():
    stored = passwords.hash_password("correct horse")
    assert passwords.matches("correct horse", stored)
    assert not passwords.matches("correct horse ", stored)
    assert not passwords.matches("Correct horse", stored)
    assert not passwords.matches("", stored)


def test_the_hashes_are_compared_in_constant_time(monkeypatch):
    compared = []
    real = hmac.compare_digest
    monkeypatch.setattr(hmac, "compare_digest", lambda a, b: compared.append((a, b)) or real(a, b))
    stored = passwords.hash_password("correct horse")
    assert passwords.matches("correct horse", stored) and not passwords.matches("wrong horse", stored)
    assert len(compared) == 2


@pytest.mark.parametrize("stored", ["", "correct horse", "md5$0011", "scrypt$16384$8$1$zz$00",
                                    "scrypt$3$8$1$00$00", "scrypt$16384$8$1$00", "scrypt$16384$8$1$00$"])
def test_a_stored_form_that_cannot_be_read_matches_nothing(stored):
    assert not passwords.matches("correct horse", stored)
