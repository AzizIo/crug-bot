"""Seed legacy rows before migration 0007 on a disposable PostgreSQL database.

This script intentionally refuses to run without an explicit confirmation flag
and a database name containing 'test' or 'bench'.
"""
import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=100_000)
    parser.add_argument(
        "--confirm-disposable-db",
        action="store_true",
        help="Confirm that the target PostgreSQL database is disposable.",
    )
    args = parser.parse_args()
    if not args.confirm_disposable_db:
        parser.error("Pass --confirm-disposable-db for an isolated test database.")
    if args.rows < 1:
        parser.error("--rows must be positive.")
    return args


async def seed(database_url: str, rows: int) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            if revision != "0006_admin_action_log":
                raise RuntimeError(
                    "The database must be migrated to 0006_admin_action_log "
                    f"before seeding; found {revision!r}"
                )
            has_random_key = await connection.scalar(text(
                "SELECT EXISTS ("
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = 'videocircles' AND column_name = 'random_key'"
                ")"
            ))
            if has_random_key:
                raise RuntimeError("random_key already exists; refusing to seed a legacy schema.")

        async with engine.begin() as connection:
            author_id = await connection.scalar(
                text(
                    "INSERT INTO users ("
                    "telegram_id, username, full_name, is_premium, premium_until, "
                    "balance, xp, level, daily_streak, last_daily_at, referrer_id, role, is_blocked"
                    ") VALUES ("
                    ":telegram_id, 'migration-benchmark', 'Migration benchmark author', "
                    "false, NULL, 0, 0, 1, 0, NULL, NULL, 'user', false"
                    ") RETURNING id"
                ),
                {"telegram_id": time.time_ns()},
            )

        async with engine.begin() as connection:
            result = await connection.execute(
                text(
                    "INSERT INTO videocircles ("
                    "author_id, file_id, title, description, category, status, "
                    "is_moderated, is_paid, price, views, likes, dislikes, earnings"
                    ") "
                    "SELECT :author_id, 'migration-seed-' || g::text, "
                    "'Migration seed', 'Legacy row for migration timing', "
                    "'Разное', 'pending', false, false, 0, 0, 0, 0, 0 "
                    "FROM generate_series(1, :rows) AS g"
                ),
                {"author_id": author_id, "rows": rows},
            )
            await connection.execute(text("ANALYZE videocircles"))
            print(f"Seeded {result.rowcount or rows} legacy videocircles.")
    finally:
        await engine.dispose()


def main():
    args = parse_args()
    database_url = os.getenv("MIGRATION_TEST_DATABASE_URL")
    if not database_url:
        raise SystemExit("Set MIGRATION_TEST_DATABASE_URL to an isolated PostgreSQL database.")

    database_name = (make_url(database_url).database or "").lower()
    if not any(marker in database_name for marker in ("test", "bench")):
        raise SystemExit(
            "Refusing to seed a database whose name does not contain 'test' or 'bench'."
        )

    asyncio.run(seed(database_url, args.rows))


if __name__ == "__main__":
    main()
