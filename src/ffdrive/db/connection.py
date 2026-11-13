"""The connection to PostgreSQL and the numbered migrations that build the catalogue's tables."""

import os
from importlib import resources

import psycopg
from psycopg.conninfo import conninfo_to_dict

DEFAULT_DATABASE_URL = "postgresql://ffdrive:ffdrive@127.0.0.1:5433/ffdrive"

# What the driver raises, under names the rest of ffdrive can catch without importing the driver.
ConnectionLost = psycopg.OperationalError  # the database stopped answering after the connection was open
DriverError = psycopg.Error  # anything the driver raises


class DatabaseUnavailable(Exception):
    """The database server cannot be reached. The message never contains the password."""


def database_url() -> str:
    """The database address: FFDRIVE_DATABASE_URL if set, else the local Docker one."""
    return os.environ.get("FFDRIVE_DATABASE_URL") or DEFAULT_DATABASE_URL


def connect(url: str | None = None) -> psycopg.Connection:
    """Open an autocommit connection. Use conn.transaction() for anything that must happen together."""
    url = url or database_url()
    try:
        return psycopg.connect(url, autocommit=True)
    except (psycopg.ProgrammingError, ValueError) as error:  # never echo the address: it holds the password
        raise DatabaseUnavailable(
            "the database address is not valid; check FFDRIVE_DATABASE_URL or --db") from None
    except psycopg.OperationalError as error:
        raise DatabaseUnavailable(unreachable_message(url)) from error


def unreachable_message(url: str | None = None) -> str:
    """The plain message for a database that cannot be reached, or stopped answering: where it is and how to start it.

    It never holds the password, nor the driver's own words, which can hold other details of the connection.
    """
    try:
        parts = conninfo_to_dict(url or database_url())
        where = f"{parts.get('host', 'localhost')}:{parts.get('port', 5432)}"
    except psycopg.ProgrammingError:
        where = "the given address"
    return f"cannot reach the database at {where}; start it with `docker compose up -d postgres`"


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply the migrations not yet recorded, in name order, each in its own transaction. Returns their names."""
    files = sorted(
        (f for f in resources.files("ffdrive.db").joinpath("migrations").iterdir() if f.name.endswith(".sql")),
        key=lambda f: f.name,
    )
    applied: list[str] = []
    conn.execute("SELECT pg_advisory_lock(hashtext('ffdrive-migrate'))")
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        for file in files:
            if file.name in done:
                continue
            with conn.transaction():
                conn.execute(file.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (file.name,))
            applied.append(file.name)
    finally:
        conn.execute("SELECT pg_advisory_unlock(hashtext('ffdrive-migrate'))")
    return applied
