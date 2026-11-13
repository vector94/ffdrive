"""The accounts: a name, a password kept only as its hash, and a role. Names are trimmed, at most 64 characters, and
match exactly."""
import dataclasses
import hashlib

import pytest

from ffdrive.accounts import sessions
from ffdrive.accounts.users import (NameTaken, NotAccepted, UnknownUser, add_user, all_users, check, find_user,
                                    remove_user, set_password)

PASSWORD = "correct horse"


@pytest.fixture
def conn(cat):
    return cat.connection


def test_an_account_is_added_with_its_name_trimmed_and_its_role(conn):
    ada = add_user(conn, "  Ada Lovelace ", PASSWORD, "admin")
    assert (ada.name, ada.role) == ("Ada Lovelace", "admin") and ada.created_at is not None
    assert find_user(conn, "Ada Lovelace") == ada and find_user(conn, " Ada Lovelace ") == ada
    assert add_user(conn, "Grace", PASSWORD, "user").role == "user"


def test_the_password_is_kept_only_as_its_hash_and_an_account_carries_neither(conn):
    ada = add_user(conn, "Ada", PASSWORD, "admin")
    [stored] = conn.execute("SELECT password_hash FROM users").fetchone()
    assert stored.startswith("scrypt$16384$8$1$") and PASSWORD not in stored
    assert [field.name for field in dataclasses.fields(ada)] == ["id", "name", "role", "created_at"]


def test_a_name_must_be_given_and_have_at_most_64_characters(conn):
    with pytest.raises(NotAccepted, match="^give the user a name$"):
        add_user(conn, " \t ", PASSWORD, "user")
    with pytest.raises(NotAccepted, match="^a name has at most 64 characters$"):
        add_user(conn, "x" * 65, PASSWORD, "user")
    assert add_user(conn, f" {'x' * 64} ", PASSWORD, "user").name == "x" * 64  # counted once trimmed


def test_the_name_ffdrive_is_kept_for_ffdrive_itself(conn):  # clean-up records ffdrive's own proposals by it
    for name in ("ffdrive", " FFDrive ", "FFDRIVE"):
        with pytest.raises(NotAccepted, match="^the name ffdrive is kept for ffdrive itself$"):
            add_user(conn, name, PASSWORD, "admin")
    assert all_users(conn) == []
    assert add_user(conn, "ffdrive admin", PASSWORD, "admin").name == "ffdrive admin"  # only the name itself


@pytest.mark.parametrize("name", ["Ada\x00", "A\x00da", "Ada\tLovelace", "Ada\x7f", "A\x85da", ".", " .. ", "...",
                                  "Ada\ud800"])  # the last: a lone surrogate, not text, which the database cannot hold
def test_a_name_has_no_control_characters_and_is_not_only_dots(conn, name):
    with pytest.raises(NotAccepted, match="^a name cannot have control characters or be only dots$"):
        add_user(conn, name, PASSWORD, "user")
    assert all_users(conn) == []
    assert [add_user(conn, ok, PASSWORD, "user").name for ok in ("a.b", ".hidden", "Ada Lovelace")] == [
        "a.b", ".hidden", "Ada Lovelace"]


def test_a_password_must_be_plain_text(conn):
    with pytest.raises(NotAccepted, match="^a password must be plain text$"):
        add_user(conn, "Ada", "\ud800" * 8, "user")  # lone surrogates, which do not make text
    add_user(conn, "Ada", PASSWORD, "user")
    with pytest.raises(NotAccepted, match="^a password must be plain text$"):
        set_password(conn, "Ada", "\ud800" * 8)
    assert check(conn, "Ada", PASSWORD) is not None


def test_a_name_the_database_cannot_hold_is_simply_unknown(conn):
    ada = add_user(conn, "Ada", PASSWORD, "admin")
    assert check(conn, "Ada\x00", PASSWORD) is None and check(conn, "Ada\ud800", PASSWORD) is None
    assert check(conn, "Ada", "\ud800" * 8) is None  # a password that is not text is simply wrong
    assert find_user(conn, "Ada\x00") is None
    with pytest.raises(UnknownUser, match="^no user called Ada\x00$"):
        remove_user(conn, "Ada\x00")
    with pytest.raises(UnknownUser):
        set_password(conn, "Ada\x00", "battery staple")
    assert find_user(conn, "Ada") == ada


def test_a_password_needs_at_least_8_characters(conn):
    with pytest.raises(NotAccepted, match="^a password needs at least 8 characters$"):
        add_user(conn, "Ada", "1234567", "user")
    assert all_users(conn) == []
    assert add_user(conn, "Ada", "12345678", "user").name == "Ada"


def test_a_role_is_admin_or_user(conn):
    with pytest.raises(NotAccepted, match="^a role is admin or user$"):
        add_user(conn, "Ada", PASSWORD, "owner")


def test_a_name_is_taken_once_and_matched_exactly(conn):
    add_user(conn, "Ada", PASSWORD, "user")
    with pytest.raises(NameTaken, match="^a user called Ada already exists$"):
        add_user(conn, " Ada ", "another password", "admin")
    assert add_user(conn, "ada", PASSWORD, "user").name == "ada"  # another name: case counts
    assert find_user(conn, "ADA") is None


def test_the_accounts_are_listed_by_name(conn):
    for name, role in (("Linus", "user"), ("Ada", "admin"), ("Grace", "user")):
        add_user(conn, name, PASSWORD, role)
    assert [(user.name, user.role) for user in all_users(conn)] == [("Ada", "admin"), ("Grace", "user"),
                                                                     ("Linus", "user")]


def test_check_gives_the_account_only_for_its_own_password(conn):
    ada = add_user(conn, "Ada", PASSWORD, "admin")
    add_user(conn, "Grace", "battery staple", "user")
    assert check(conn, "Ada", PASSWORD) == ada
    assert check(conn, " Ada ", PASSWORD) == ada  # the name typed is trimmed
    assert check(conn, "Ada", "battery staple") is None
    assert check(conn, "ada", PASSWORD) is None
    assert check(conn, "Nobody", PASSWORD) is None
    assert check(conn, "", PASSWORD) is None


def test_an_unknown_name_takes_the_same_work_to_check_as_a_wrong_password(conn, monkeypatch):
    add_user(conn, "Ada", PASSWORD, "admin")
    worked = []
    real = hashlib.scrypt
    monkeypatch.setattr(hashlib, "scrypt", lambda *args, **kwargs: worked.append(kwargs["n"]) or real(*args, **kwargs))
    assert check(conn, "Ada", "wrong horse") is None and check(conn, "Nobody", "wrong horse") is None
    assert worked == [2**14, 2**14]  # so the time a check takes never tells which names exist


def test_removing_an_account_ends_its_sessions(conn):
    ada = add_user(conn, "Ada", PASSWORD, "user")
    grace = add_user(conn, "Grace", PASSWORD, "admin")
    token, other = sessions.start(conn, ada.id), sessions.start(conn, grace.id)
    assert remove_user(conn, " Ada ") == ada
    assert find_user(conn, "Ada") is None and sessions.find(conn, token) is None
    assert sessions.find(conn, other) == grace
    with pytest.raises(UnknownUser, match="^no user called Ada$"):
        remove_user(conn, "Ada")


def test_a_new_password_replaces_the_old_one(conn):
    ada = add_user(conn, "Ada", PASSWORD, "user")
    assert set_password(conn, " Ada ", "battery staple") == ada
    assert check(conn, "Ada", "battery staple") == ada and check(conn, "Ada", PASSWORD) is None
    with pytest.raises(NotAccepted, match="^a password needs at least 8 characters$"):
        set_password(conn, "Ada", "short")
    assert check(conn, "Ada", "battery staple") == ada
    with pytest.raises(UnknownUser, match="^no user called Grace$"):
        set_password(conn, "Grace", "battery staple")
