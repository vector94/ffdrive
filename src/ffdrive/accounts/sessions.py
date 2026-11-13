"""Sessions: a browser signed in to an account. The browser keeps a random token in a cookie; only the token's SHA-256
is kept, so what is stored cannot be used to sign in. A session lasts 7 days from signing in; an expired one counts as
none."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

import psycopg

from ffdrive.accounts.users import User

LASTS = timedelta(days=7)


def start(conn: psycopg.Connection, user_id: int) -> str:
    """Sign the account in: a new session, whose token is returned for the browser's cookie. Sessions that have
    expired, any account's, are cleared on the way."""
    token = secrets.token_urlsafe(32)
    with conn.transaction():
        conn.execute("DELETE FROM sessions WHERE expires_at <= now()")
        conn.execute("INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (%s, %s, now() + %s)",
                     (_hash(token), user_id, LASTS))
    return token


def find(conn: psycopg.Connection, token: str) -> User | None:
    """The account a token is signed in to; None when its session has ended or expired, or it was never given."""
    row = conn.execute("SELECT u.id, u.name, u.role, u.created_at FROM sessions s JOIN users u ON u.id = s.user_id "
                       "WHERE s.token_hash = %s AND s.expires_at > now()", (_hash(token),)).fetchone()
    return User(*row) if row else None


def end(conn: psycopg.Connection, token: str) -> None:
    """End the session a token is signed in to, if it has one."""
    conn.execute("DELETE FROM sessions WHERE token_hash = %s", (_hash(token),))


def end_all(conn: psycopg.Connection, user_id: int, keep: str | None = None) -> None:
    """End every session of an account but the one whose token is `keep`, if given."""
    conn.execute("DELETE FROM sessions WHERE user_id = %s AND token_hash IS DISTINCT FROM %s",
                 (user_id, None if keep is None else _hash(keep)))


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
