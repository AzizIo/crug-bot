import pytest
from alembic.config import Config
from sqlalchemy.engine import URL
from sqlalchemy.engine import make_url

from app.database_config import get_database_url


def test_postgres_environment_is_the_single_database_url_source(monkeypatch):
    monkeypatch.setenv("POSTGRES_DB", "nova")
    monkeypatch.setenv("POSTGRES_USER", "nova_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "a:@/p%ss word")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://stale:stale@old/db")

    url = get_database_url()

    assert isinstance(url, URL)
    assert url.drivername == "postgresql+asyncpg"
    assert url.username == "nova_user"
    assert url.password == "a:@/p%ss word"
    assert url.host == "db"
    assert url.database == "nova"
    assert "%40" in url.render_as_string(hide_password=False)


def test_database_url_remains_supported_without_postgres_environment(monkeypatch):
    monkeypatch.delenv("POSTGRES_DB", raising=False)
    monkeypatch.delenv("POSTGRES_USER", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://legacy/db")

    assert get_database_url() == "postgresql+asyncpg://legacy/db"


def test_invalid_postgres_port_is_reported(monkeypatch):
    monkeypatch.setenv("POSTGRES_DB", "nova")
    monkeypatch.setenv("POSTGRES_USER", "nova_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "password")
    monkeypatch.setenv("POSTGRES_PORT", "not-a-port")

    with pytest.raises(ValueError, match="POSTGRES_PORT must be an integer"):
        get_database_url()


def test_alembic_config_preserves_password_with_url_special_characters(monkeypatch):
    monkeypatch.setenv("POSTGRES_DB", "nova")
    monkeypatch.setenv("POSTGRES_USER", "nova_user")
    monkeypatch.setenv("POSTGRES_PASSWORD", "a:@/p%ss word")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    url = get_database_url()
    assert isinstance(url, URL)
    config = Config()
    config.set_main_option(
        "sqlalchemy.url",
        url.render_as_string(hide_password=False).replace("%", "%%"),
    )

    parsed = make_url(config.get_main_option("sqlalchemy.url"))
    assert parsed.password == "a:@/p%ss word"


def test_missing_database_configuration_has_no_default_credentials(monkeypatch):
    monkeypatch.delenv("POSTGRES_DB", raising=False)
    monkeypatch.delenv("POSTGRES_USER", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert get_database_url() is None
