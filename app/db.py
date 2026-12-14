import os
from collections.abc import AsyncIterator

from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database_config import get_database_url

load_dotenv()

DATABASE_URL = get_database_url()
if DATABASE_URL is None:
    raise RuntimeError(
        "Database configuration is missing. Set POSTGRES_DB, POSTGRES_USER, "
        "POSTGRES_PASSWORD or DATABASE_URL; insecure defaults are disabled."
    )

engine = create_async_engine(DATABASE_URL, echo=os.getenv("SQL_ECHO", "false").lower() == "true")
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session
