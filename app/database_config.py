import os

from sqlalchemy.engine import URL


def get_database_url() -> URL | str | None:
    database = os.getenv("POSTGRES_DB")
    username = os.getenv("POSTGRES_USER")
    password = os.getenv("POSTGRES_PASSWORD")
    if database and username and password:
        port = os.getenv("POSTGRES_PORT", "5432")
        try:
            port_number = int(port)
        except ValueError as exc:
            raise ValueError("POSTGRES_PORT must be an integer") from exc
        return URL.create(
            drivername="postgresql+asyncpg",
            username=username,
            password=password,
            host=os.getenv("POSTGRES_HOST", "db"),
            port=port_number,
            database=database,
        )
    return os.getenv("DATABASE_URL")
