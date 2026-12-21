import sqlalchemy as sa
from databases import Database

from api.db_urls import sync_database_url


def test_postgresql_sync_engine_uses_psycopg2_without_switching_async_database():
    url = "postgresql://vlog:example@localhost/vlog"
    engine = sa.create_engine(sync_database_url(url))
    try:
        assert engine.dialect.driver == "psycopg2"
        assert Database(url)._backend.__class__.__module__ == "databases.backends.postgres"
    finally:
        engine.dispose()


def test_sync_database_url_preserves_explicit_driver_and_other_dialects():
    for url in ("postgresql+psycopg2://localhost/vlog", "sqlite:///:memory:"):
        assert sync_database_url(url) == url
    assert sync_database_url("postgresql://u:p%25@localhost/db?sslmode=require") == (
        "postgresql+psycopg2://u:p%25@localhost/db?sslmode=require"
    )
