"""Benchmark the production random-feed selector on disposable PostgreSQL data.

Requires BENCHMARK_DATABASE_URL, a database name containing 'test' or 'bench',
and the explicit --confirm-disposable-db flag. It inserts and removes only its
own benchmark users, videocircles, and view_records.
"""
import argparse
import asyncio
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import delete, exists, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.handlers.feed import _random_feed_candidate
from app.models import User, VideoCircle, ViewRecord


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scales", nargs="+", type=int, default=[1_000, 10_000, 100_000])
    parser.add_argument("--seen-ratios", nargs="+", type=float, default=[0.50, 0.90, 0.99])
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--confirm-disposable-db", action="store_true")
    args = parser.parse_args()

    if not args.confirm_disposable_db:
        parser.error("Pass --confirm-disposable-db for an isolated test database.")
    if not args.scales or any(size < 2 for size in args.scales):
        parser.error("Every scale must be at least 2.")
    if args.samples < 1:
        parser.error("--samples must be positive.")
    if not args.seen_ratios or any(
        ratio < 0 or ratio >= 1 for ratio in args.seen_ratios
    ):
        parser.error("Seen ratios must be in the range [0, 1).")
    return args


def _plan_nodes(node):
    summary = [{
        "node": node.get("Node Type"),
        "index": node.get("Index Name"),
        "actual_ms": node.get("Actual Total Time"),
        "actual_rows": node.get("Actual Rows"),
        "loops": node.get("Actual Loops"),
    }]
    for child in node.get("Plans", []):
        summary.extend(_plan_nodes(child))
    return summary


async def benchmark(database_url: str, args) -> None:
    engine = create_async_engine(database_url, pool_size=5, max_overflow=5)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    viewer_id = None
    author_ids = []

    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
        if revision != "0007_feed_random_key":
            raise RuntimeError(
                "Run alembic upgrade head before the benchmark; "
                f"found revision {revision!r}"
            )

        async with sessions.begin() as session:
            base_telegram_id = time.time_ns()
            viewer = User(
                telegram_id=base_telegram_id,
                username="feed-benchmark-viewer",
                role="user",
                is_blocked=False,
            )
            authors = [
                User(
                    telegram_id=base_telegram_id + index + 1,
                    username=f"feed-benchmark-author-{index}",
                    role="user",
                    is_blocked=False,
                )
                for index, _ in enumerate(args.scales)
            ]
            session.add_all([viewer, *authors])
            await session.flush()
            viewer_id = viewer.id
            author_ids = [author.id for author in authors]

            for size, author_id in zip(args.scales, author_ids):
                await session.execute(
                    text(
                        "INSERT INTO videocircles ("
                        "author_id, file_id, title, description, category, status, "
                        "is_moderated, is_paid, price, views, likes, dislikes, earnings"
                        ") "
                        "SELECT :author_id, 'feed-bench-' || g::text, "
                        "'Random feed benchmark', 'Generated benchmark row', "
                        "'Разное', 'approved', true, false, 0, "
                        "(g % 100), (g % 20), 0, 0 "
                        "FROM generate_series(1, :row_count) AS g"
                    ),
                    {"author_id": author_id, "row_count": size},
                )

        reports = []
        async with sessions() as session:
            for size, author_id in zip(args.scales, author_ids):
                for ratio in args.seen_ratios:
                    seen_count = min(size - 1, math.floor(size * ratio))
                    await session.execute(
                        delete(ViewRecord).where(
                            ViewRecord.user_id == viewer_id,
                            ViewRecord.videocircle_id.in_(
                                select(VideoCircle.id).where(
                                    VideoCircle.author_id == author_id
                                )
                            ),
                        )
                    )
                    if seen_count:
                        await session.execute(
                            text(
                                "INSERT INTO view_records (user_id, videocircle_id, source) "
                                "SELECT :viewer_id, id, 'feed' FROM videocircles "
                                "WHERE author_id = :author_id ORDER BY id LIMIT :seen_count"
                            ),
                            {
                                "viewer_id": viewer_id,
                                "author_id": author_id,
                                "seen_count": seen_count,
                            },
                        )
                    await session.commit()
                    await session.execute(text("ANALYZE videocircles"))
                    await session.execute(text("ANALYZE view_records"))
                    await session.commit()

                    filters = [
                        VideoCircle.author_id == author_id,
                        VideoCircle.status == "approved",
                        VideoCircle.is_moderated.is_(True),
                        ~exists().where(
                            ViewRecord.user_id == viewer_id,
                            ViewRecord.videocircle_id == VideoCircle.id,
                        ),
                    ]

                    available = size - seen_count
                    sample_count = min(args.samples, available)
                    excluded_ids = []
                    latencies_ms = []

                    for _ in range(sample_count):
                        query_filters = list(filters)
                        if excluded_ids:
                            query_filters.append(VideoCircle.id.not_in(excluded_ids))
                        started = time.perf_counter()
                        circle = await _random_feed_candidate(session, query_filters)
                        latencies_ms.append((time.perf_counter() - started) * 1000)
                        if circle is None:
                            raise RuntimeError(
                                f"Feed exhausted early at size={size}, seen={ratio:.0%}"
                            )
                        excluded_ids.append(circle.id)

                    explain_filters = list(filters)
                    if excluded_ids:
                        explain_filters.append(VideoCircle.id.not_in(excluded_ids[:24]))
                    explain_query = (
                        select(VideoCircle.id)
                        .where(*explain_filters, VideoCircle.random_key >= 0.5)
                        .order_by(VideoCircle.random_key, VideoCircle.id)
                        .limit(1)
                    )
                    compiled = explain_query.compile(
                        dialect=postgresql.dialect(),
                        compile_kwargs={"literal_binds": True},
                    )
                    explain_result = await session.execute(text(
                        "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + str(compiled)
                    ))
                    plan_document = explain_result.scalar_one()
                    if isinstance(plan_document, str):
                        plan_document = json.loads(plan_document)
                    explain_summary = plan_document[0]
                    plan = explain_summary["Plan"]
                    ordered = sorted(latencies_ms)

                    def percentile(values, percentile_value):
                        position = max(0, math.ceil(percentile_value * len(values)) - 1)
                        return round(values[position], 3)

                    report = {
                        "rows": size,
                        "seen_percent": round(ratio * 100, 1),
                        "available": available,
                        "samples": sample_count,
                        "unique_selected": len(set(excluded_ids)),
                        "p50_ms": percentile(ordered, 0.50),
                        "p95_ms": percentile(ordered, 0.95),
                        "max_ms": round(max(ordered), 3),
                        "explain_execution_ms": explain_summary.get("Execution Time"),
                        "plan": _plan_nodes(plan.get("Plan", plan)),
                    }
                    reports.append(report)
                    print(json.dumps(report, ensure_ascii=False))

        print(json.dumps({
            "status": "completed",
            "database": make_url(database_url).database,
            "results": reports,
        }, ensure_ascii=False, indent=2))
    finally:
        if viewer_id is not None and author_ids:
            async with sessions.begin() as session:
                await session.execute(
                    delete(ViewRecord).where(ViewRecord.user_id == viewer_id)
                )
                await session.execute(
                    delete(VideoCircle).where(VideoCircle.author_id.in_(author_ids))
                )
                await session.execute(
                    delete(User).where(User.id.in_([viewer_id, *author_ids]))
                )
        await engine.dispose()


def main():
    args = parse_args()
    database_url = os.getenv("BENCHMARK_DATABASE_URL")
    if not database_url:
        raise SystemExit("Set BENCHMARK_DATABASE_URL to an isolated PostgreSQL database.")

    database_name = (make_url(database_url).database or "").lower()
    if not any(marker in database_name for marker in ("test", "bench")):
        raise SystemExit(
            "Refusing to benchmark a database whose name does not contain 'test' or 'bench'."
        )

    asyncio.run(benchmark(database_url, args))


if __name__ == "__main__":
    main()
