from __future__ import annotations

import psycopg_pool
from django.db.backends.postgresql.base import DatabaseWrapper as PostgresDatabaseWrapper
from django.db.utils import ConnectionHandler

from config.settings import _build_database_config


def test_postgres_database_config_enables_psycopg_pool_health_checks_and_supavisor_cursors(
    monkeypatch,
):
    monkeypatch.delenv("DB_POOL_MAX_SIZE", raising=False)
    monkeypatch.delenv("DB_POOL_MAX_IDLE", raising=False)
    monkeypatch.delenv("DB_POOL_MAX_LIFETIME", raising=False)

    cfg = _build_database_config(
        "postgresql://user:pass@aws-0-us-east-1.pooler.supabase.com:6543/postgres",
        debug=False,
    )

    assert cfg["ENGINE"] == "django.db.backends.postgresql"
    assert cfg["CONN_MAX_AGE"] == 0
    assert cfg["CONN_HEALTH_CHECKS"] is True
    assert cfg["DISABLE_SERVER_SIDE_CURSORS"] is True
    assert cfg["OPTIONS"]["sslmode"] == "require"
    assert cfg["OPTIONS"]["pool"] == {
        "min_size": 0,
        "max_size": 6,
        "max_idle": 60,
        "max_lifetime": 300,
        "timeout": 10,
    }

    # Ensure Django 5.2's real ConnectionHandler + PostgreSQL backend constructs a
    # ConnectionPool from this config (does not open sockets because Django passes open=False).
    configured = ConnectionHandler({"default": cfg}).settings["default"]
    wrapper = PostgresDatabaseWrapper(configured, alias="test_pool_check")
    try:
        pool = wrapper.pool
        assert isinstance(pool, psycopg_pool.ConnectionPool)
        assert pool.min_size == 0
        assert pool.max_size == 6
        assert pool.max_idle == 60
        assert pool.max_lifetime == 300
    finally:
        PostgresDatabaseWrapper._connection_pools.pop("test_pool_check", None)


def test_postgres_database_config_honors_pool_env_overrides_and_clamps_minimums(monkeypatch):
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "4")
    monkeypatch.setenv("DB_POOL_MAX_IDLE", "45")
    monkeypatch.setenv("DB_POOL_MAX_LIFETIME", "180")

    cfg = _build_database_config(
        "postgresql://user:pass@aws-0-us-east-1.pooler.supabase.com:6543/postgres",
        debug=True,
    )
    assert cfg["OPTIONS"]["pool"]["max_size"] == 4
    assert cfg["OPTIONS"]["pool"]["max_idle"] == 45
    assert cfg["OPTIONS"]["pool"]["max_lifetime"] == 180
    assert "sslmode" not in cfg["OPTIONS"]


def test_sqlite_fallback_config_has_no_postgres_pool_option():
    cfg = _build_database_config("", debug=True)
    assert cfg["ENGINE"] == "django.db.backends.sqlite3"
    assert "OPTIONS" not in cfg or "pool" not in cfg["OPTIONS"]
