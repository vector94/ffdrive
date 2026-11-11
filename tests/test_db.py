import pytest

from slimstore.db import DatabaseUnavailable, connect, database_url, migrate


def test_migrating_twice_applies_each_file_once(test_database):
    with connect(test_database) as conn:
        assert migrate(conn) == []                                   # the fixture already applied 001
        tables = {r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert {"places", "contents", "files", "slides", "spans", "sentences", "steps", "schema_migrations"} <= tables


def test_a_missing_database_gives_a_clear_message_without_the_password():
    with pytest.raises(DatabaseUnavailable) as e:
        connect("postgresql://slimstore:s3cret@127.0.0.1:1/slimstore")
    assert "docker compose up -d postgres" in str(e.value) and "s3cret" not in str(e.value)


def test_database_url_follows_the_environment(monkeypatch):
    monkeypatch.setenv("SLIMSTORE_DATABASE_URL", "postgresql://a@b:1/c")
    assert database_url() == "postgresql://a@b:1/c"


@pytest.mark.parametrize("address", ["foo", "postgresql://slimstore:s3cr%zzet@127.0.0.1:5433/slimstore"])
def test_a_malformed_address_is_refused_without_echoing_it(address):
    with pytest.raises(DatabaseUnavailable) as refused:
        connect(address)
    assert "not valid" in str(refused.value) and "s3cr" not in str(refused.value) and "zzet" not in str(refused.value)
