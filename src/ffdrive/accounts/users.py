"""The accounts. Each has a name, a password kept only as its hash, and a role: an admin manages the files and the
accounts, a user searches, asks and reads. Names are trimmed, at most 64 characters, and match exactly."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

import psycopg

from ffdrive.accounts import passwords

Role = Literal["admin", "user"]
NAME_LENGTH = 64  # characters, once trimmed
KEPT_NAME = "ffdrive"  # clean-up records ffdrive's own proposals by this name, so no account may have it

# A stored form no password is known to match. A name no account has is checked against it, so that checking it takes
# the same work as a wrong password, and the time a sign-in takes never tells which names exist.
_NOBODY = (f"scrypt${passwords.N}${passwords.R}${passwords.P}${'00' * passwords.SALT_BYTES}"
           f"${'00' * passwords.HASH_BYTES}")
_COLUMNS = "id, name, role, created_at"


@dataclass(frozen=True)
class User:
    """An account as the app passes it around: never with its password, nor its hash."""
    id: int
    name: str
    role: Role
    created_at: datetime


class AccountRefused(Exception):
    """A change to the accounts that cannot be made. The message says why, in plain words."""


class NameTaken(AccountRefused):
    """Another account has the name already."""

    def __init__(self, name: str):
        super().__init__(f"a user called {name} already exists")


class UnknownUser(AccountRefused):
    """No account has the name."""

    def __init__(self, name: str):
        super().__init__(f"no user called {name}")


class NotAccepted(AccountRefused):
    """A name, password or role that an account cannot have."""


def clean_name(name: str) -> str:
    """The name as it is kept: trimmed. Refused when nothing is left, or more than 64 characters are, or when it is
    ffdrive's own name, in any case."""
    name = name.strip()
    if not name:
        raise NotAccepted("give the user a name")
    if len(name) > NAME_LENGTH:
        raise NotAccepted(f"a name has at most {NAME_LENGTH} characters")
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in name) or set(name) == {"."}:
        # a control character (NUL among them) or a lone surrogate, which is not text; and "." or "..", which no
        # address can name, so such an account could not be removed or given a new password on the Users page
        raise NotAccepted("a name cannot have control characters or be only dots")
    if name.casefold() == KEPT_NAME:
        raise NotAccepted(f"the name {KEPT_NAME} is kept for ffdrive itself")
    return name


def check_new_password(password: str) -> None:
    """Refuse a password that is not text, such as one of lone surrogates, or that is too short to keep."""
    if not _text(password):
        raise NotAccepted("a password must be plain text")
    if len(password) < passwords.MIN_LENGTH:
        raise NotAccepted(f"a password needs at least {passwords.MIN_LENGTH} characters")


def add_user(conn: psycopg.Connection, name: str, password: str, role: Role) -> User:
    """Make an account. Refused for a name that is empty, too long or taken, a password that is too short, or a role
    that is neither admin nor user."""
    name = clean_name(name)
    check_new_password(password)
    if role not in get_args(Role):
        raise NotAccepted("a role is admin or user")
    try:
        row = conn.execute(f"INSERT INTO users (name, password_hash, role) VALUES (%s, %s, %s) RETURNING {_COLUMNS}",
                           (name, passwords.hash_password(password), role)).fetchone()
    except psycopg.errors.UniqueViolation:
        raise NameTaken(name) from None
    return User(*row)


def find_user(conn: psycopg.Connection, name: str) -> User | None:
    """The account called `name`, trimmed; None when there is none."""
    if not _storable(name):
        return None
    row = conn.execute(f"SELECT {_COLUMNS} FROM users WHERE name = %s", (name.strip(),)).fetchone()
    return User(*row) if row else None


def all_users(conn: psycopg.Connection) -> list[User]:
    """Every account, by name."""
    return [User(*row) for row in conn.execute(f"SELECT {_COLUMNS} FROM users ORDER BY name")]


def remove_user(conn: psycopg.Connection, name: str) -> User:
    """Remove the account called `name`; its sessions end with it. Returns the account removed."""
    if not _storable(name):
        raise UnknownUser(name.strip())
    row = conn.execute(f"DELETE FROM users WHERE name = %s RETURNING {_COLUMNS}", (name.strip(),)).fetchone()
    if row is None:
        raise UnknownUser(name.strip())
    return User(*row)


def set_password(conn: psycopg.Connection, name: str, password: str) -> User:
    """Give the account called `name` a new password. Its sessions stay; the caller ends those that should end."""
    check_new_password(password)
    if not _storable(name):
        raise UnknownUser(name.strip())
    row = conn.execute(f"UPDATE users SET password_hash = %s WHERE name = %s RETURNING {_COLUMNS}",
                       (passwords.hash_password(password), name.strip())).fetchone()
    if row is None:
        raise UnknownUser(name.strip())
    return User(*row)


def check(conn: psycopg.Connection, name: str, password: str) -> User | None:
    """The account called `name`, trimmed, when `password` is its password. None otherwise: the same answer, after the
    same work, for a wrong password as for a name no account has."""
    row = None
    if _storable(name):  # a name the database cannot hold is no account's
        row = conn.execute(f"SELECT {_COLUMNS}, password_hash FROM users WHERE name = %s", (name.strip(),)).fetchone()
    if row is None:
        passwords.matches(password, _NOBODY)
        return None
    *account, stored = row
    return User(*account) if passwords.matches(password, stored) else None


def _text(value: str) -> bool:
    """Whether the value is text that can be written down, as UTF-8: not one with a lone surrogate."""
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def _storable(name: str) -> bool:
    """Whether the database can hold the name at all: never with a NUL, nor with a lone surrogate. No account has such
    a name, so a lookup by it finds none."""
    return "\x00" not in name and _text(name)
