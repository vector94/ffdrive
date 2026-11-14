"""Accounts in the app: signing in and out, who is signed in, the admin's Users page, and the guard every route goes
through: every /api route needs a signed-in account, and a route is admin-only unless listed as public or open to
users."""
import re
from datetime import datetime
from fnmatch import fnmatch

import psycopg
import pytest
from fastapi import APIRouter
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from fakes import speaking
from signing_in import PASSWORD, signed_in
from ffdrive.accounts import sessions
from ffdrive.accounts.users import add_user, all_users, check
from ffdrive.web.accounts import OPEN_TO_USERS, PUBLIC, access, is_public_page
from ffdrive.web.app import create_app

LOCAL = "http://127.0.0.1"
COOKIE = "ffdrive_session"
WEEK = 7 * 24 * 60 * 60  # seconds
SIGN_IN_FIRST = {"detail": "sign in first"}
ONLY_AN_ADMIN = {"detail": "only an admin can do this"}

# The plan's lists (design/plans/2026-11-13-accounts-and-roles.md), to be changed only on purpose. GET /api/places was
# opened to users afterwards (the controller's ruling, 2026-11-13), so a user's Search can offer the place filter.
PLAN_PUBLIC = {("GET", "/api/health"), ("POST", "/api/login"), ("POST", "/api/logout"), ("GET", "/api/me")}  # and the
# page, public by its function rather than its path, so that no other route declared as "/" is ever public by mistake
PLAN_OPEN_TO_USERS = {("GET", "/api/items"), ("GET", "/api/items/{item_id}"), ("GET", "/api/items/{item_id}/audio"),
                      ("GET", "/api/items/{item_id}/reconstruct.mp4"), ("GET", "/api/items/{item_id}/slides"),
                      ("GET", "/api/items/{item_id}/related"), ("GET", "/api/items/{item_id}/diff/{other_id}"),
                      ("POST", "/api/search"), ("POST", "/api/ask"), ("GET", "/api/questions/{trace_id}"),
                      ("GET", "/api/slides/{slide_id}/image"), ("GET", "/api/thumbnails/{name}"),
                      ("GET", "/api/places"), ("GET", "/api/relations/files"), ("GET", "/api/relations/graph"),
                      ("GET", "/api/files/{file_id}/preview"), ("GET", "/api/files/{file_id}/pages/{page}"),
                      ("GET", "/api/files/{file_id}/extractable"), ("GET", "/api/files/{file_id}/download")}
PLAN_ADMIN_ONLY = ["POST /api/add", "POST /api/upload", "GET /api/jobs", "DELETE /api/items/{item_id}",
                   "GET /api/items/{item_id}/log", "POST /api/scan", "* /api/places*", "* /api/tree*",
                   "GET /api/duplicates", "GET /api/savings", "* /api/cleanup/*", "* /api/users*", "* /api/settings*",
                   "GET /api/subclips", "GET /api/near-duplicates", "PUT /api/important",  # the Storage page's
                   "GET /api/fs/*",  # the admin's folder picker
                   "POST /api/relations/run",
                   "* /api/export*", "POST /api/demo-persona"]  # taking everything out; the persona demo tool


@pytest.fixture
def app(db, tmp_path):
    return create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking())


@pytest.fixture
def client(app):
    """A browser no one has signed in on yet."""
    with TestClient(app, base_url=LOCAL) as c:
        yield c


def another_browser(app) -> TestClient:
    """A second browser on the same app, with cookies of its own. It is used without `with`: the app has started
    already, with the first, and starting it again would start its workers twice."""
    return TestClient(app, base_url=LOCAL)


def api_routes(app) -> list[tuple[str, str]]:
    """Each method and path the app answers under /api, the path as declared, such as /api/items/{item_id}."""
    return sorted((method, route.path) for route in iter_route_contexts(app.routes)
                  if isinstance(route.original_route, APIRoute) and route.path.startswith("/api/")
                  for method in route.methods)


def filled(path: str) -> str:
    """The path with 1 for each of its parameters."""
    return re.sub(r"\{[^}]*\}", "1", path)


def classification_problems(app) -> list[str]:
    """What would let a route slip past the guard's lists: a route served under another path than the one it declares,
    as when a router is given its prefix only when it is included (the guard reads the declared path), and anything
    under /api that is not an APIRoute, such as a mount, which no dependency guards."""
    problems = []
    for route in iter_route_contexts(app.routes):
        if not isinstance(route.original_route, APIRoute):
            if (route.path or "").startswith("/api"):
                problems.append(f"{route.path} is not a route, so the guard never sees it")
        elif route.path != route.original_route.path:
            problems.append(f"{route.path} is declared as {route.original_route.path}")
    return sorted(problems)


# --- signing in and out --------------------------------------------------------------------------------------------

def test_signing_in_sets_the_session_cookie_and_me_says_who_is_signed_in(client, cat):
    add_user(cat.connection, "Ada", PASSWORD, "admin")
    reply = client.post("/api/login", json={"name": " Ada ", "password": PASSWORD})
    assert (reply.status_code, reply.json()) == (200, {"name": "Ada", "role": "admin"})
    token = client.cookies[COOKIE]
    assert len(token) == 43  # secrets.token_urlsafe(32)
    assert reply.headers["set-cookie"] == f"{COOKIE}={token}; HttpOnly; Max-Age={WEEK}; Path=/; SameSite=lax"
    me = client.get("/api/me")
    assert (me.status_code, me.json()) == (200, {"name": "Ada", "role": "admin"})


def test_a_wrong_password_and_a_name_no_one_has_get_the_same_answer_and_no_cookie(client, cat):
    add_user(cat.connection, "Ada", PASSWORD, "admin")
    for name, password in (("Ada", "wrong password"), ("Nobody", PASSWORD), ("ada", PASSWORD)):
        reply = client.post("/api/login", json={"name": name, "password": password})
        assert (reply.status_code, reply.json()) == (401, {"detail": "wrong name or password"})
        assert "set-cookie" not in reply.headers
    assert client.get("/api/me").status_code == 401


def test_me_says_to_sign_in_first_when_no_one_is_signed_in(client):
    reply = client.get("/api/me")
    assert (reply.status_code, reply.json()) == (401, SIGN_IN_FIRST)


def test_signing_out_ends_the_session_and_clears_the_cookie(app, client, cat):
    signed_in(client, "Ada")
    token = client.cookies[COOKIE]
    reply = client.post("/api/logout")
    assert (reply.status_code, reply.content) == (204, b"")
    assert reply.headers["set-cookie"].startswith(f'{COOKIE}=""; ') and "Max-Age=0" in reply.headers["set-cookie"]
    assert COOKIE not in client.cookies and client.get("/api/me").status_code == 401
    assert sessions.find(cat.connection, token) is None
    kept = another_browser(app)  # the token, even if kept somewhere, signs no one in again
    assert kept.get("/api/me", headers={"Cookie": f"{COOKIE}={token}"}).status_code == 401


@pytest.mark.parametrize("when", ["before", "midway"])
def test_signing_out_while_the_database_is_down_still_clears_the_cookie(client, monkeypatch, when):
    signed_in(client, "Ada")

    def lost(*args, **kwargs):
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    if when == "before":
        monkeypatch.setattr(psycopg, "connect", lost)  # the database stopped after signing in
    else:
        monkeypatch.setattr(sessions, "end", lost)  # the connection is lost while the session is ended
    reply = client.post("/api/logout")
    assert (reply.status_code, reply.content) == (204, b"")
    assert reply.headers["set-cookie"].startswith(f'{COOKIE}=""; ') and "Max-Age=0" in reply.headers["set-cookie"]
    assert COOKIE not in client.cookies


def test_signing_out_answers_204_even_when_no_one_is_signed_in(client):
    assert client.post("/api/logout").status_code == 204
    assert client.post("/api/logout", headers={"Cookie": f"{COOKIE}=never-given"}).status_code == 204


def test_an_expired_session_answers_like_none(client, cat):
    signed_in(client, "Ada")
    cat.connection.execute("UPDATE sessions SET expires_at = now() - interval '1 second'")
    for reply in (client.get("/api/me"), client.get("/api/items")):
        assert (reply.status_code, reply.json()) == (401, SIGN_IN_FIRST)


def test_signing_in_again_leaves_the_browsers_earlier_session(client, cat):
    signed_in(client, "Ada")
    earlier = client.cookies[COOKIE]
    signed_in(client, "Grace", role="user")
    assert client.get("/api/me").json() == {"name": "Grace", "role": "user"}
    assert sessions.find(cat.connection, earlier) is None


def test_a_request_the_app_cannot_read_is_refused_without_echoing_the_password(client):
    unread = client.post("/api/login", json={"password": "hunter2 hunter2"})  # no name
    assert unread.status_code == 422 and "hunter2" not in unread.text
    assert [error["msg"] for error in unread.json()["detail"]] == ["Field required"]  # still says what is wrong
    signed_in(client, "Ada")
    for method, path, body in (
            ("POST", "/api/users", {"password": "hunter2 hunter2", "role": "user"}),  # no name
            ("POST", "/api/users", {"name": "Grace", "password": "hunter2 hunter2", "role": "owner"}),
            ("PUT", "/api/users/Ada/password", {"pasword": "hunter2 hunter2"})):  # the field misspelt
        reply = client.request(method, path, json=body)
        assert reply.status_code == 422 and "hunter2" not in reply.text, (method, path, body)


# --- the Users page ------------------------------------------------------------------------------------------------

def test_the_admin_adds_users_and_lists_them_by_name_never_with_a_password(client, cat):
    signed_in(client, "Ada")
    made = client.post("/api/users", json={"name": " Grace ", "password": "battery staple", "role": "user"})
    assert made.status_code == 201
    listed = client.get("/api/users")
    assert [(user["name"], user["role"]) for user in listed.json()] == [("Ada", "admin"), ("Grace", "user")]
    assert listed.json()[1] == made.json() and set(made.json()) == {"name", "role", "created_at"}
    assert datetime.fromisoformat(made.json()["created_at"]).tzinfo is not None
    assert check(cat.connection, "Grace", "battery staple") is not None
    for text in (made.text, listed.text):
        assert "battery staple" not in text and PASSWORD not in text and "scrypt" not in text
    admin = client.post("/api/users", json={"name": "Linus", "password": "battery staple", "role": "admin"})
    assert (admin.status_code, admin.json()["role"]) == (201, "admin")


@pytest.mark.parametrize("body, status, detail", [
    ({"name": "Ada", "password": "battery staple", "role": "user"}, 409, "a user called Ada already exists"),
    ({"name": " \t ", "password": "battery staple", "role": "user"}, 422, "give the user a name"),
    ({"name": "Grace", "password": "1234567", "role": "user"}, 422, "a password needs at least 8 characters"),
    ({"name": "x" * 65, "password": "battery staple", "role": "user"}, 422, "a name has at most 64 characters"),
    ({"name": " FFDrive ", "password": "battery staple", "role": "admin"}, 422,
     "the name ffdrive is kept for ffdrive itself"),
])
def test_a_new_user_is_refused_with_why(client, cat, body, status, detail):
    signed_in(client, "Ada")
    reply = client.post("/api/users", json=body)
    assert (reply.status_code, reply.json()) == (status, {"detail": detail})
    assert [user.name for user in all_users(cat.connection)] == ["Ada"]


SURROGATES = "\\ud800" * 8  # in JSON: eight lone surrogates, which do not make text


def test_odd_input_is_refused_plainly_and_never_breaks_the_app(client, cat):
    add_user(cat.connection, "Ada", PASSWORD, "admin")
    nul = client.post("/api/login", json={"name": "Ada\u0000", "password": PASSWORD})
    not_text = client.post("/api/login", content=f'{{"name":"Ada","password":"{SURROGATES}"}}',
                           headers={"Content-Type": "application/json"})
    for reply in (nul, not_text):
        assert (reply.status_code, reply.json()) == (401, {"detail": "wrong name or password"})
    signed_in(client, "Ada")
    for name in ("Bo\u0000", ".", ".."):
        reply = client.post("/api/users", json={"name": name, "password": "battery staple", "role": "user"})
        assert (reply.status_code, reply.json()) == (
            422, {"detail": "a name cannot have control characters or be only dots"}), name
    for method, path in (("POST", "/api/users"), ("PUT", "/api/users/Ada/password")):
        reply = client.request(method, path, content=f'{{"name":"Bo","password":"{SURROGATES}","role":"user"}}',
                               headers={"Content-Type": "application/json"})
        assert (reply.status_code, reply.json()) == (422, {"detail": "a password must be plain text"}), path
    for method, path in (("DELETE", "/api/users/Ada%00"), ("PUT", "/api/users/Ada%00/password")):
        reply = client.request(method, path, json={"password": "battery staple"})
        assert (reply.status_code, reply.json()) == (404, {"detail": "no user called Ada\u0000"}), path
    assert [user.name for user in all_users(cat.connection)] == ["Ada"]


def test_a_role_is_admin_or_user(client):
    signed_in(client, "Ada")
    assert client.post("/api/users", json={"name": "Grace", "password": "battery staple", "role": "owner"}
                       ).status_code == 422


def test_removing_a_user_ends_their_sessions(app, client, cat):
    signed_in(client, "Ada")
    grace = signed_in(another_browser(app), "Grace", role="user")
    assert grace.get("/api/me").status_code == 200
    reply = client.delete("/api/users/Grace")
    assert (reply.status_code, reply.content) == (204, b"")
    assert grace.get("/api/me").status_code == 401
    assert [user.name for user in all_users(cat.connection)] == ["Ada"]


def test_no_one_removes_a_user_that_does_not_exist_nor_themself(client):
    signed_in(client, "Ada")
    missing = client.delete("/api/users/Grace")
    assert (missing.status_code, missing.json()) == (404, {"detail": "no user called Grace"})
    yourself = client.delete("/api/users/Ada")
    assert (yourself.status_code, yourself.json()) == (409, {"detail": "you cannot remove yourself"})
    assert client.get("/api/me").status_code == 200  # so there is always an admin


def test_a_new_password_ends_that_users_sessions(app, client, cat):
    signed_in(client, "Ada")
    grace = signed_in(another_browser(app), "Grace", role="user")
    reply = client.put("/api/users/Grace/password", json={"password": "battery staple"})
    assert (reply.status_code, reply.content) == (204, b"")
    assert grace.get("/api/me").status_code == 401
    assert check(cat.connection, "Grace", "battery staple") is not None
    assert check(cat.connection, "Grace", PASSWORD) is None


def test_an_admin_who_sets_their_own_password_stays_signed_in_here_but_nowhere_else(app, client):
    signed_in(client, "Ada")
    elsewhere = signed_in(another_browser(app), "Ada")
    assert client.put("/api/users/Ada/password", json={"password": "battery staple"}).status_code == 204
    assert client.get("/api/me").status_code == 200 and elsewhere.get("/api/me").status_code == 401


def test_a_new_password_is_refused_for_a_user_that_does_not_exist_or_when_too_short(client, cat):
    signed_in(client, "Ada")
    missing = client.put("/api/users/Grace/password", json={"password": "battery staple"})
    assert (missing.status_code, missing.json()) == (404, {"detail": "no user called Grace"})
    short = client.put("/api/users/Ada/password", json={"password": "1234567"})
    assert (short.status_code, short.json()) == (422, {"detail": "a password needs at least 8 characters"})
    assert check(cat.connection, "Ada", PASSWORD) is not None


def test_a_name_may_hold_a_slash(client, cat):
    signed_in(client, "Ada")
    add_user(cat.connection, "ops/night", PASSWORD, "user")
    assert client.put("/api/users/ops%2Fnight/password", json={"password": "battery staple"}).status_code == 204
    assert check(cat.connection, "ops/night", "battery staple") is not None
    assert client.delete("/api/users/ops%2Fnight").status_code == 204
    assert [user.name for user in all_users(cat.connection)] == ["Ada"]


# --- the guard -----------------------------------------------------------------------------------------------------

def test_every_api_route_is_public_open_to_users_or_admin_only_and_every_listed_route_is_real(app):
    assert (PUBLIC, OPEN_TO_USERS) == (PLAN_PUBLIC, PLAN_OPEN_TO_USERS)
    routes = api_routes(app)
    assert OPEN_TO_USERS <= set(routes)  # a name on the list that matches no route would leave users locked out
    assert PUBLIC <= set(routes)
    assert classification_problems(app) == []  # every route is served where it is declared, and none escapes the guard
    assert [route.path for route in iter_route_contexts(app.routes) if is_public_page(route.endpoint)] == ["/"]
    for method, path in routes:  # anything else is admin-only, as the plan names it
        if access(method, path) == "admin":
            assert any(fnmatch(f"{method} {path}", pattern) for pattern in PLAN_ADMIN_ONLY), (
                f"{method} {path} is admin-only because no list names it: say so in the plan, and here")
    assert {access(method, path) for method, path in routes} == {"public", "user", "admin"}


def test_no_one_signed_in_gets_401_on_every_api_route_but_the_public_ones(app, client):
    for method, path in api_routes(app):
        reply = client.request(method, filled(path))
        if access(method, path) != "public":
            assert (reply.status_code, reply.json()) == (401, SIGN_IN_FIRST), f"{method} {path}"
    public = {(method, path): client.request(method, path).status_code for method, path in PUBLIC}
    assert public == {("GET", "/api/health"): 200, ("POST", "/api/login"): 422, ("POST", "/api/logout"): 204,
                      ("GET", "/api/me"): 401}  # me answers 401 for itself


def test_the_check_refuses_a_router_given_its_prefix_when_included_and_anything_mounted_under_api(app, tmp_path):
    later = APIRouter()

    @later.get("/")
    def settings_root():
        return {"engine": "secret"}

    app.include_router(later, prefix="/api/settings")  # the reviewer's probe
    app.mount("/api/files", StaticFiles(directory=tmp_path), name="files")
    assert classification_problems(app) == ["/api/files is not a route, so the guard never sees it",
                                            "/api/settings/ is declared as /"]
    anyone = TestClient(app, base_url=LOCAL)
    assert anyone.get("/api/settings/").status_code == 401  # declared as "/", but it is not the page: not public


def test_the_page_its_files_and_the_schema_need_no_account(client):
    page = client.get("/")
    assert page.status_code == 200
    for name in re.findall(r'(?:src|href)="(/assets/[^"]+)"', page.text):
        assert client.get(name).status_code == 200, name
    assert client.get("/openapi.json").status_code == 200


def test_a_user_gets_403_on_every_admin_route_and_through_on_the_routes_open_to_users(app, client):
    signed_in(client, "Grace", role="user")
    for method, path in api_routes(app):
        if access(method, path) == "public":
            continue
        reply = client.request(method, filled(path))
        if access(method, path) == "admin":
            assert (reply.status_code, reply.json()) == (403, ONLY_AN_ADMIN), f"{method} {path}"
        else:
            assert reply.status_code not in (401, 403), f"{method} {path}"
    assert client.get("/api/items").json() == [] and client.get("/api/me").json() == {"name": "Grace", "role": "user"}


def test_a_user_reads_the_places_but_never_scans_nor_forgets_one(client, tmp_path):
    signed_in(client, "Grace", role="user")
    places = client.get("/api/places")
    assert (places.status_code, places.json()) == (200, [])
    for reply in (client.delete("/api/places/Team site"),
                  client.post("/api/scan", json={"path": str(tmp_path), "name": "Team site"})):
        assert (reply.status_code, reply.json()) == (403, ONLY_AN_ADMIN)


def test_an_admin_gets_through_on_every_route(app, client):
    signed_in(client, "Ada")
    for method, path in api_routes(app):
        if (method, path) != ("POST", "/api/logout"):
            assert client.request(method, filled(path)).status_code not in (401, 403), f"{method} {path}"
    assert client.get("/api/me").json() == {"name": "Ada", "role": "admin"}
