"""Signing in, for the tests that use the app: every route but a few needs a signed-in account (web/accounts.py)."""

from fastapi.testclient import TestClient

from ffdrive.accounts.users import Role, add_user, find_user
from ffdrive.core.db import connect, database_url

PASSWORD = "a test password"  # only ever in the throwaway test database


def signed_in(client: TestClient, name: str = "admin", role: Role = "admin") -> TestClient:
    """`client`, signed in to the account `name`, made for the test unless it is there already: an admin unless asked
    otherwise. The account is made in the test database, which the db fixture names and the app uses, never in the
    real one. The client keeps the session cookie, so every request it makes afterwards is that account's. Returns the
    client, so that it can wrap a new one: `with signed_in(TestClient(app, base_url=LOCAL)) as client:`."""
    url = database_url()
    assert url.rpartition("/")[2].startswith("ffdrive_test_"), "sign in with the db fixture: never in the real database"
    with connect(url) as conn:
        if find_user(conn, name) is None:
            add_user(conn, name, PASSWORD, role)
    reply = client.post("/api/login", json={"name": name, "password": PASSWORD})
    assert reply.status_code == 200, reply.text
    return client
