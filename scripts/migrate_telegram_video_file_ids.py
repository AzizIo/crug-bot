#!/usr/bin/env python3
"""Safely migrate Telegram video-note file_ids between two different bots.

The script never changes videocircles.file_id during transfer. It first downloads
each unique old file, uploads it through the new bot, and journals the new file_id.
Only an explicit --apply performs one atomic PostgreSQL update.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
from io import BytesIO
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import BufferedInputFile
from dotenv import load_dotenv
from sqlalchemy import text

from app.db import engine

load_dotenv()

DEFAULT_STATE = Path("/tmp/krugio_file_id_migration.json")


def load_state(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Migration journal must contain a JSON object")
    result: dict[str, str] = {}
    for old_id, new_id in raw.items():
        if isinstance(old_id, str) and isinstance(new_id, str) and old_id and new_id:
            result[old_id] = new_id
    return result


def save_state(path: Path, mapping: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(mapping, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


async def retry_api(operation, *, attempts: int = 5):
    for attempt in range(attempts):
        try:
            return await operation()
        except TelegramRetryAfter as exc:
            if attempt + 1 >= attempts:
                raise
            await asyncio.sleep(float(exc.retry_after) + 1)
        except (TelegramNetworkError, TelegramServerError, OSError):
            if attempt + 1 >= attempts:
                raise
            await asyncio.sleep(min(2 ** attempt, 20))
    raise RuntimeError("Telegram request retries exhausted")


async def get_distinct_file_ids() -> list[str]:
    async with engine.connect() as connection:
        result = await connection.execute(
            text("SELECT DISTINCT file_id FROM videocircles ORDER BY file_id")
        )
        return [row[0] for row in result.fetchall()]


async def transfer_one(
    old_bot: Bot,
    new_bot: Bot,
    old_file_id: str,
    chat_id: int,
    *,
    verify_reuse: bool,
) -> str:
    source = await retry_api(lambda: old_bot.get_file(old_file_id))
    if not source.file_path:
        raise RuntimeError("Old bot did not return a file path")

    payload = BytesIO()
    await retry_api(
        lambda: old_bot.download_file(source.file_path, destination=payload)
    )
    data = payload.getvalue()
    if not data:
        raise RuntimeError("Downloaded video note is empty")

    uploaded = await retry_api(
        lambda: new_bot.send_video_note(
            chat_id=chat_id,
            video_note=BufferedInputFile(data, filename="krugio-migration.mp4"),
            disable_notification=True,
        )
    )
    if uploaded.video_note is None or not uploaded.video_note.file_id:
        raise RuntimeError("New bot did not return a video-note file_id")

    new_file_id = uploaded.video_note.file_id
    sent_messages = [uploaded.message_id]

    try:
        if verify_reuse:
            second = await retry_api(
                lambda: new_bot.send_video_note(
                    chat_id=chat_id,
                    video_note=new_file_id,
                    disable_notification=True,
                )
            )
            if (
                second.video_note is None
                or second.video_note.file_unique_id != uploaded.video_note.file_unique_id
            ):
                raise RuntimeError("New bot could not reuse the migrated file_id")
            sent_messages.append(second.message_id)
    finally:
        # These are temporary technical messages, not content published to the feed.
        for message_id in sent_messages:
            try:
                await new_bot.delete_message(chat_id=chat_id, message_id=message_id)
            except TelegramAPIError as exc:
                # Preserve the successful file_id but make cleanup failures visible.
                print(
                    f"WARNING: could not delete temporary technical message "
                    f"{message_id}: {type(exc).__name__}. "
                    "Telegram credentials and response details were suppressed."
                )

    return new_file_id


async def run_transfer(args: argparse.Namespace) -> int:
    old_token = os.getenv("OLD_BOT_TOKEN")
    new_token = os.getenv("BOT_TOKEN")
    admin_ids_raw = os.getenv("ADMIN_IDS", "")
    admin_ids = sorted({
        int(value.strip())
        for value in admin_ids_raw.split(",")
        if value.strip().isascii() and value.strip().isdecimal()
        and 0 < int(value.strip()) <= 9_223_372_036_854_775_807
    })
    if not old_token or not new_token:
        raise RuntimeError("OLD_BOT_TOKEN and BOT_TOKEN must be set in the server .env")
    if not admin_ids:
        raise RuntimeError("ADMIN_IDS must contain the administrator's Telegram user ID")

    migration_chat_raw = os.getenv("ADMIN_MIGRATION_CHAT_ID", "").strip()
    if migration_chat_raw:
        if not migration_chat_raw.isascii() or not migration_chat_raw.isdecimal():
            raise RuntimeError("ADMIN_MIGRATION_CHAT_ID must be a positive Telegram user ID")
        chat_id = int(migration_chat_raw)
        if chat_id <= 0 or chat_id not in admin_ids:
            raise RuntimeError("ADMIN_MIGRATION_CHAT_ID must match one of the IDs in ADMIN_IDS")
    elif len(admin_ids) == 1:
        chat_id = admin_ids[0]
    else:
        raise RuntimeError(
            "Set ADMIN_MIGRATION_CHAT_ID to the Telegram admin who has opened the new bot"
        )

    mapping = load_state(args.state)
    old_bot = Bot(old_token)
    new_bot = Bot(new_token)
    try:
        old_me, new_me = await asyncio.gather(old_bot.get_me(), new_bot.get_me())
        if old_me.id == new_me.id:
            raise RuntimeError("Both tokens belong to the same bot; migration is unnecessary")
        print(f"Source bot: @{old_me.username or 'unknown'}")
        print(f"Destination bot: @{new_me.username or 'unknown'}")
        print("Credentials were not displayed.")
        all_ids = await get_distinct_file_ids()
        pending = [file_id for file_id in all_ids if file_id not in mapping]
        selected = pending[:args.limit] if args.limit else pending
        print(f"Database: {len(all_ids)} unique video-note file_ids")
        print(f"Already transferred: {len(mapping)}")
        print(f"To transfer in this run: {len(selected)}")

        failures = 0
        for index, old_file_id in enumerate(selected, start=1):
            try:
                new_file_id = await transfer_one(
                    old_bot,
                    new_bot,
                    old_file_id,
                    chat_id,
                    verify_reuse=args.verify_reuse and not mapping,
                )
                mapping[old_file_id] = new_file_id
                save_state(args.state, mapping)
                print(f"Transferred {index}/{len(selected)}")
            except Exception as exc:
                failures += 1
                print(
                    f"Failed item {index}/{len(selected)}: {type(exc).__name__}. "
                    "Sensitive request/response details were suppressed."
                )
            await asyncio.sleep(0.15)

        remaining = len([file_id for file_id in all_ids if file_id not in mapping])
        print(f"Journal saved: {len(mapping)} mapped; {remaining} remaining; {failures} failures.")
        if remaining:
            print("Database was NOT modified. Re-run the transfer command to resume.")
            # A bounded smoke test is successful when its selected item(s) transfer.
            return 0 if args.limit and failures == 0 else 2
        print("All current unique IDs are mapped. Database was NOT modified.")
        print("Run again with --apply only after reviewing this result.")
        return 0
    finally:
        await old_bot.session.close()
        await new_bot.session.close()


async def run_apply(args: argparse.Namespace) -> int:
    mapping = load_state(args.state)
    if not mapping:
        raise RuntimeError("Migration journal is empty; nothing can be applied")

    async with engine.begin() as connection:
        await connection.execute(text("LOCK TABLE videocircles IN SHARE ROW EXCLUSIVE MODE"))
        before_rows = await connection.scalar(text("SELECT COUNT(*) FROM videocircles"))
        counts_result = await connection.execute(
            text("SELECT file_id, COUNT(*) FROM videocircles GROUP BY file_id ORDER BY file_id")
        )
        current_counts = {row[0]: row[1] for row in counts_result.fetchall()}
        current_ids = set(current_counts)
        missing = current_ids - mapping.keys()
        if missing:
            raise RuntimeError(
                f"Apply aborted: {len(missing)} current file_ids have not been transferred. "
                "Run transfer again; no database changes were committed."
            )

        # Apply the complete mapping in one UPDATE statement. Sequential UPDATEs
        # could cascade if a destination file_id happens to equal another old ID.
        ordered_ids = sorted(current_ids)
        case_parts = []
        params: dict[str, str] = {}
        in_parts = []
        for index, old_file_id in enumerate(ordered_ids):
            old_key = f"old_{index}"
            new_key = f"new_{index}"
            case_parts.append(f"WHEN :{old_key} THEN :{new_key}")
            in_parts.append(f":{old_key}")
            params[old_key] = old_file_id
            params[new_key] = mapping[old_file_id]

        statement = (
            "UPDATE videocircles SET file_id = CASE file_id "
            + " ".join(case_parts)
            + " ELSE file_id END WHERE file_id IN ("
            + ", ".join(in_parts)
            + ")"
        )
        result = await connection.execute(text(statement), params)
        updated = result.rowcount or 0

        after_rows = await connection.scalar(text("SELECT COUNT(*) FROM videocircles"))
        if before_rows != after_rows or updated != before_rows:
            raise RuntimeError(
                "Post-update verification failed; transaction will be rolled back."
            )

    print(f"Applied successfully: {updated} existing circle rows updated.")
    print("Row count unchanged. Authors, purchases, balances, views and other tables were untouched.")
    return 0


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE)
    parser.add_argument("--limit", type=int, default=0, help="Transfer at most N not-yet-migrated IDs")
    parser.add_argument("--verify-reuse", action="store_true", help="Test reusing the first new file_id")
    parser.add_argument("--apply", action="store_true", help="Atomically update existing DB rows after full transfer")
    args = parser.parse_args()
    if args.limit < 0:
        parser.error("--limit cannot be negative")
    if args.apply:
        return await run_apply(args)
    return await run_transfer(args)


async def entrypoint() -> int:
    try:
        return await main()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(entrypoint()))
