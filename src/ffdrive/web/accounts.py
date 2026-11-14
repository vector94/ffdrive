"""Accounts in the app: signing in and out, who is signed in, the admin's Users page, and the guard.

The guard is the one global dependency every route goes through (web/app.py). Every /api route needs a signed-in
account, and a route is admin-only unless it is listed below as public or open to users, so a route added later is
protected from the start. The page itself is public by its function (public_page), never by its path. The schema at
/openapi.json and the page's own files under /assets are served outside the routes, so they are public without being
listed."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ffdrive.accounts import sessions, users
from ffdrive.accounts.users import Role, User
from ffdrive.core import db

COOKIE = "ffdrive_session"
SIGN_IN_FIRST = "sign in first"
ONLY_AN_ADMIN = "only an admin can do this"

# Each route is named by its method and its path as declared. Public: anyone, signed in or not.
PUBLIC = frozenset({
    ("GET", "/api/health"),
    ("POST", "/api/login"),
    ("POST", "/api/logout"),
    ("GET", "/api/me"),  # it answers 401 itself when no one is signed in
})
# Open to users, and to admins: searching, asking and reading.
OPEN_TO_USERS = frozenset({
    ("GET", "/api/items"),
    ("GET", "/api/items/{item_id}"),
    ("GET", "/api/items/{item_id}/audio"),
    ("GET", "/api/items/{item_id}/reconstruct.mp4"),
    ("GET", "/api/items/{item_id}/slides"),
    ("GET", "/api/items/{item_id}/related"),
    ("GET", "/api/items/{item_id}/diff/{other_id}"),
    ("POST", "/api/search"),
    ("POST", "/api/ask"),
    ("GET", "/api/questions/{trace_id}"),
    ("GET", "/api/slides/{slide_id}/image"),
    ("GET", "/api/thumbnails/{name}"),
    ("GET", "/api/places"),  # the places, for Search's place filter; scanning and forgetting one stay an admin's
    ("GET", "/api/relations/files"),
    ("GET", "/api/relations/graph"),
    ("GET", "/api/files/{file_id}/preview"),  # the map's file, before it is downloaded, and the download itself
    ("GET", "/api/files/{file_id}/pages/{page}"),
    ("GET", "/api/files/{file_id}/extractable"),
    ("GET", "/api/files/{file_id}/download"),
})


def public_page(endpoint: Callable) -> Callable:
    """Mark the function that serves the app's page as public: the page holds no data, and shows the sign-in to anyone
    not signed in. The guard knows the page by this mark on its function, never by its path, so a route that happens
    to be declared as "/", such as a router's root given its prefix only when it is included, is not public."""
    endpoint.ffdrive_public_page = True
    return endpoint


def is_public_page(endpoint: Callable | None) -> bool:
    """Whether a route's function is marked as the page's, with public_page."""
    return getattr(endpoint, "ffdrive_public_page", False) is True


def access(method: str, path: str) -> Literal["public", "user", "admin"]:
    """Who may use the route that answers `method` at `path`, the path as declared, such as /api/items/{item_id}:
    anyone, any signed-in account, or only an admin. A route on neither list is admin-only."""
    if (method, path) in PUBLIC:
        return "public"
    return "user" if (method, path) in OPEN_TO_USERS else "admin"


@dataclass(frozen=True)
class SignedIn:
    """The account a request comes from, and the token of its session."""
    user: User
    token: str


def signed_in(request: Request) -> SignedIn | None:
    """Who sent the request, by its session cookie: None when it has none, or its session has ended or expired. Looked
    up once per request."""
    if not hasattr(request.state, "signed_in"):
        token = request.cookies.get(COOKIE)
        user = None
        if token:
            with db.connect(request.app.state.database_url) as conn:
                user = sessions.find(conn, token)
        request.state.signed_in = SignedIn(user, token) if user is not None else None
    return request.state.signed_in


def guard(request: Request) -> None:
    """The check every route goes through, before anything else it depends on. A public route passes untouched and
    never reaches the database, so health answers even when the database is down. Any other route answers 401 when
    no one is signed in, and an admin's route 403 to a user."""
    route = request.scope.get("route")  # the route that answers: its path as declared, whatever was asked for
    if is_public_page(getattr(route, "endpoint", None)):
        return
    needed = access(request.method, getattr(route, "path", ""))
    if needed == "public":
        return
    account = signed_in(request)
    if account is None:
        raise HTTPException(401, SIGN_IN_FIRST)
    if needed == "admin" and account.user.role != "admin":
        raise HTTPException(403, ONLY_AN_ADMIN)


def account_name(request: Request) -> str:
    """The name of the account signed in, as a dependency for the records a route keeps of who did what. Only for
    routes the guard lets through when someone is signed in."""
    return _account(request).user.name


def unreadable_request(request: Request, error: RequestValidationError) -> JSONResponse:
    """FastAPI's own answer to a request it cannot read, without the values that were sent: a body can hold a
    password, and a password is never returned."""
    errors = [{key: value for key, value in found.items() if key != "input"} for found in error.errors()]
    return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)


class LoginBody(BaseModel):
    name: str
    password: str


class MeReply(BaseModel):
    """Who is signed in, and so what they may do: an admin manages the files and the accounts; a user searches, asks
    and reads."""
    name: str
    role: Role


class UserReply(BaseModel):
    """An account as the Users page lists it: never with its password, nor its hash."""
    name: str
    role: Role
    created_at: datetime


class NewUserBody(BaseModel):
    name: str  # trimmed; at most 64 characters
    password: str  # at least 8 characters
    role: Role


class PasswordBody(BaseModel):
    password: str  # at least 8 characters


def accounts_router() -> APIRouter:
    """Signing in and out, who is signed in, and the accounts on the Users page, which only an admin may use: the
    guard sees to that, as to every other route."""
    router = APIRouter(prefix="/api")

    @router.post("/login", response_model=MeReply)
    def login(body: LoginBody, request: Request, response: Response,
              conn: psycopg.Connection = Depends(_connection)):
        """Sign in with a name and a password: the reply sets the session cookie. A wrong password and a name no
        account has get the same answer. A browser signed in already leaves its earlier session."""
        user = users.check(conn, body.name, body.password)
        if user is None:
            raise HTTPException(401, "wrong name or password")
        earlier = request.cookies.get(COOKIE)
        if earlier:
            sessions.end(conn, earlier)
        response.set_cookie(COOKIE, sessions.start(conn, user.id), max_age=int(sessions.LASTS.total_seconds()),
                            path="/", httponly=True, samesite="lax")
        return MeReply(name=user.name, role=user.role)

    @router.post("/logout", status_code=204)
    def logout(request: Request, response: Response) -> None:
        """Sign out: the session ends and the cookie is cleared. 204 even when no one was signed in."""
        token = request.cookies.get(COOKIE)
        if token:
            try:
                with db.connect(request.app.state.database_url) as conn:
                    sessions.end(conn, token)
            except (db.DatabaseUnavailable, psycopg.OperationalError):
                pass  # the database is down: the cookie still goes, and its session runs out within its 7 days
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax")

    @router.get("/me", response_model=MeReply)
    def me(request: Request):
        """Who is signed in; 401 when no one is."""
        account = signed_in(request)
        if account is None:
            raise HTTPException(401, SIGN_IN_FIRST)
        return MeReply(name=account.user.name, role=account.user.role)

    @router.get("/users", response_model=list[UserReply])
    def user_list(conn: psycopg.Connection = Depends(_connection)):
        """Every account, by name."""
        return [_user_reply(user) for user in users.all_users(conn)]

    @router.post("/users", response_model=UserReply, status_code=201)
    def new_user(body: NewUserBody, conn: psycopg.Connection = Depends(_connection)):
        try:
            return _user_reply(users.add_user(conn, body.name, body.password, body.role))
        except users.AccountRefused as refused:
            raise HTTPException(_status(refused), str(refused)) from None

    @router.delete("/users/{name:path}", status_code=204)  # :path: a name may hold "/"
    def remove_user(name: str, request: Request, conn: psycopg.Connection = Depends(_connection)) -> None:
        """Remove an account; its sessions end with it. No admin removes themself, so there is always an admin."""
        if name.strip() == _account(request).user.name:
            raise HTTPException(409, "you cannot remove yourself")
        try:
            users.remove_user(conn, name)
        except users.AccountRefused as refused:
            raise HTTPException(_status(refused), str(refused)) from None

    @router.put("/users/{name:path}/password", status_code=204)
    def new_password(name: str, body: PasswordBody, request: Request,
                     conn: psycopg.Connection = Depends(_connection)) -> None:
        """Give an account a new password; its other sessions end. An admin who changes their own stays signed in
        on this browser only."""
        account = _account(request)
        try:
            with conn.transaction():
                user = users.set_password(conn, name, body.password)
                sessions.end_all(conn, user.id, keep=account.token if user.id == account.user.id else None)
        except users.AccountRefused as refused:
            raise HTTPException(_status(refused), str(refused)) from None

    return router


def _connection(request: Request) -> Iterator[psycopg.Connection]:
    """A connection to the app's database for one request, closed when it ends."""
    with db.connect(request.app.state.database_url) as conn:
        yield conn


def _account(request: Request) -> SignedIn:
    """The account signed in, on a route the guard lets through only when someone is."""
    account = signed_in(request)
    if account is None:
        raise HTTPException(401, SIGN_IN_FIRST)
    return account


def _status(refused: users.AccountRefused) -> int:
    """The answer's status for a refused change: 409 for a name taken, 404 for none such, 422 for one not accepted."""
    if isinstance(refused, users.NameTaken):
        return 409
    return 404 if isinstance(refused, users.UnknownUser) else 422


def _user_reply(user: User) -> UserReply:
    return UserReply(name=user.name, role=user.role, created_at=user.created_at)
