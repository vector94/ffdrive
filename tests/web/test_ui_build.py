"""The React app is built into src/ffdrive/web/ui_build/ and committed, so the app runs without Node. These tests
keep that build honest: served at /, up to date with ui/, and loading nothing from the internet."""

import hashlib
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fakes import speaking
from signing_in import signed_in
from ffdrive.web.app import create_app

ROOT = Path(__file__).parents[2]
UI = ROOT / "ui"
BUILD = ROOT / "src" / "ffdrive" / "web" / "ui_build"
LOCAL = "http://127.0.0.1"
REBUILD = "the app's page is older than ui/: run npm --prefix ui run build"
# Addresses in the build that only name something and are never loaded: XML namespaces, the page React's own error
# messages point to, and the licence line at the top of Tailwind's CSS. Any other address fails the test.
NAMES_NOT_LOADS = ("http://www.w3.org/", "https://react.dev/errors/", "https://tailwindcss.com")


@pytest.fixture
def client(db, tmp_path):
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking())
    with TestClient(app, base_url=LOCAL) as c:
        yield signed_in(c)


def source_names() -> list[str]:
    """The files the build is made from: ui/'s settings, the API's schema, and every file under ui/src, by POSIX
    path in order. Hidden files are skipped."""
    names = ["ui/index.html", "ui/package.json", "ui/package-lock.json", "ui/vite.config.ts", "ui/tsconfig.json",
             "ui/openapi.json"]
    names += [path.relative_to(ROOT).as_posix() for path in (UI / "src").rglob("*")
              if path.is_file() and not any(part.startswith(".") for part in path.relative_to(UI).parts)]
    return sorted(names)


def source_hash() -> str:
    """The same hash ui/scripts/source-hash.mjs writes after each build: each source file's POSIX path, a NUL, its
    bytes (CRLF read as LF, so a Windows checkout agrees) and a NUL."""
    digest = hashlib.sha256()
    for name in source_names():
        digest.update(name.encode() + b"\0" + (ROOT / name).read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return digest.hexdigest()


def test_the_app_serves_the_built_page(client):
    reply = client.get("/")
    assert reply.status_code == 200 and '<div id="root">' in reply.text


def test_the_built_pages_files_are_served(client):
    page = client.get("/").text
    files = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page)
    assert files, "the built page names no script or style"
    for name in files:
        assert client.get(name).status_code == 200, name


def test_the_old_check_page_is_gone(client):  # the React app covers everything it did
    for url in ("/classic", "/static/app.js", "/static/style.css"):
        assert client.get(url).status_code == 404, url


def test_the_built_page_loads_nothing_from_the_internet():
    addresses = set()
    for path in BUILD.rglob("*"):
        if path.is_file():
            addresses |= set(re.findall(r"https?://[^\s\"'`)<>\\]*", path.read_text(errors="ignore")))
    assert sorted(a for a in addresses if not a.startswith(NAMES_NOT_LOADS)) == []


def test_the_build_is_up_to_date():
    stamp = BUILD / "source-hash.txt"
    assert stamp.exists(), REBUILD
    assert stamp.read_text().strip() == source_hash(), REBUILD


def test_no_text_is_ever_rendered_as_html():
    found = [path.relative_to(ROOT).as_posix() for path in (UI / "src").rglob("*")
             if path.is_file() and "dangerouslySetInnerHTML" in path.read_text(errors="ignore")]
    assert found == []


def test_a_missing_build_says_how_to_make_it(db, tmp_path, monkeypatch):
    from ffdrive.web import app as web
    monkeypatch.setattr(web, "UI_BUILD", tmp_path / "nothing")  # a build that failed half-way leaves nothing
    app = create_app(data_dir=tmp_path / "data", out_dir=tmp_path / "data" / "out", engines=speaking())
    with TestClient(app, base_url=LOCAL) as c:  # no one signed in: the page is public, so its notice reaches anyone
        reply = c.get("/")
    assert reply.status_code == 503 and "npm --prefix ui run build" in reply.text


def test_a_new_api_schema_makes_the_build_stale():  # the build makes the types from it, so they cannot drift
    assert "ui/openapi.json" in source_names()
    assert '"build": "npm run types && ' in (UI / "package.json").read_text()
