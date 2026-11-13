"""Sessions: a browser signed in to an account, by a random token of which only the SHA-256 is kept."""
import hashlib

import pytest

from ffdrive.accounts import sessions
from ffdrive.accounts.users import add_user


@pytest.fixture
def conn(cat):
    return cat.connection


@pytest.fixture
def ada(conn):
    return add_user(conn, "Ada", "correct horse", "admin")


def kept(conn) -> list[str]:
    return [row[0] for row in conn.execute("SELECT token_hash FROM sessions ORDER BY token_hash")]


def test_a_session_finds_its_account_by_its_token_alone(conn, ada):
    token = sessions.start(conn, ada.id)
    assert sessions.find(conn, token) == ada
    assert sessions.find(conn, token[:-1]) is None and sessions.find(conn, "") is None


def test_the_token_is_random_and_only_its_sha256_is_kept_for_7_days(conn, ada):
    token = sessions.start(conn, ada.id)
    assert len(token) == 43 and token != sessions.start(conn, ada.id)  # secrets.token_urlsafe(32): 32 random bytes
    assert hashlib.sha256(token.encode()).hexdigest() in kept(conn) and all(token not in h for h in kept(conn))
    days = conn.execute("SELECT min(extract(epoch FROM expires_at - now())) / 86400 FROM sessions").fetchone()[0]
    assert 6.99 < days <= 7


def test_an_expired_session_counts_as_none(conn, ada):
    token = sessions.start(conn, ada.id)
    conn.execute("UPDATE sessions SET expires_at = now() - interval '1 second'")
    assert sessions.find(conn, token) is None


def test_starting_a_session_clears_those_that_have_expired(conn, ada):
    sessions.start(conn, ada.id)
    conn.execute("UPDATE sessions SET expires_at = now() - interval '1 second'")
    token = sessions.start(conn, ada.id)
    assert kept(conn) == [hashlib.sha256(token.encode()).hexdigest()]


def test_ending_a_session_ends_only_that_one(conn, ada):
    first, second = sessions.start(conn, ada.id), sessions.start(conn, ada.id)
    sessions.end(conn, first)
    assert sessions.find(conn, first) is None and sessions.find(conn, second) == ada
    sessions.end(conn, first)  # ending it again, or a token never given, changes nothing
    sessions.end(conn, "never given")
    assert sessions.find(conn, second) == ada


def test_ending_all_of_an_accounts_sessions_can_keep_one_and_leaves_other_accounts_signed_in(conn, ada):
    grace = add_user(conn, "Grace", "correct horse", "user")
    this, other, more = (sessions.start(conn, ada.id) for _ in range(3))
    hers = sessions.start(conn, grace.id)
    sessions.end_all(conn, ada.id, keep=this)
    assert [sessions.find(conn, token) for token in (this, other, more, hers)] == [ada, None, None, grace]
    sessions.end_all(conn, ada.id)
    assert sessions.find(conn, this) is None and sessions.find(conn, hers) == grace
