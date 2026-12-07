# PostgreSQL validation for the random feed

The random-feed implementation is validated against PostgreSQL, not only
against mocked SQLAlchemy sessions. Two isolated GitHub Actions workflows are
included:

- **PostgreSQL integration and migration validation** runs for relevant pull
  requests and branch pushes. It migrates a disposable PostgreSQL 15 database
  to revision 0006, inserts 100,000 legacy rows, measures migration 0007,
  verifies the backfilled random keys and indexes, exercises real concurrent
  transactions, performs a downgrade/re-upgrade cycle, and runs the full test
  suite.
- **Random feed load benchmark** runs for feed-related pull requests and
  branch pushes, and can also be started manually. It benchmarks the production
  random selector at 1,000, 10,000, and 100,000 rows with 50%, 90%, and 99% of
  each dataset already viewed. It records p50, p95, maximum latency, the number
  of unique picks, and an EXPLAIN ANALYZE plan.

## Verified CI results

The PostgreSQL 15 integration run completed successfully:

- 5 real PostgreSQL integration tests passed.
- The complete project test suite passed: 123 tests.
- Migration 0007 backfilled and indexed 100,000 legacy rows in 2.24–2.63
  seconds on GitHub-hosted runners.
- Downgrade from 0007 to 0006 and upgrade back to 0007 both succeeded.
- The concurrent unique-view test confirmed one ViewRecord and one database
  view increment for two simultaneous attempts.
- The concurrent moderation test confirmed that only one of two conflicting
  admin actions wins and is logged.

Two independent random-feed benchmark runs completed. Both runs selected the
full requested number of unique circles in every scenario. The p50 and p95
query latency ranges across the two runs were:

| Dataset size | Already viewed | p50 range | p95 range |
|---:|---:|---:|---:|
| 1,000 | 50% | 1.21 ms | 2.04–2.13 ms |
| 1,000 | 90% | 1.40–1.96 ms | 7.46–17.15 ms |
| 1,000 | 99% | 2.17–5.85 ms | 6.91–34.62 ms |
| 10,000 | 50% | 0.87–1.09 ms | 9.49–10.26 ms |
| 10,000 | 90% | 0.87–1.26 ms | 8.54–10.47 ms |
| 10,000 | 99% | 2.44–3.23 ms | 20.84–23.14 ms |
| 100,000 | 50% | 0.75–0.88 ms | 1.22–1.28 ms |
| 100,000 | 90% | 0.76–0.88 ms | 1.22–1.26 ms |
| 100,000 | 99% | 1.12–1.27 ms | 6.16–11.42 ms |

The EXPLAIN ANALYZE plans used `ix_videocircles_random_pick` for the
seek-and-wrap scan and `uq_view_user_circle` for the seen check. At 99%
viewed, the query examines more index entries before finding an unseen circle,
as expected. There are occasional latency outliers, especially in the smallest
dataset, so the p95 ranges are more useful than the maxima.

These are isolated, sequential query measurements on GitHub-hosted runners,
not a production capacity guarantee. They do not model simultaneous bot
traffic, Telegram API latency, a production database's hardware, or long-term
table/index bloat. Use production-like hardware and concurrent traffic before
setting an SLO.

## Run the migration integration checks locally

Use a disposable PostgreSQL database. Never point these commands at production
or a database containing user data.

Example with Docker:

    docker run --rm --name circle-nova-test-db -e POSTGRES_DB=circle_nova_test -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -p 54329:5432 postgres:15

In another terminal:

    export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:54329/circle_nova_test"
    export TEST_DATABASE_URL="$DATABASE_URL"
    export MIGRATION_TEST_DATABASE_URL="$DATABASE_URL"
    export ADMIN_IDS="900000001"
    export EXPECTED_MIGRATION_SEED_ROWS="100000"

Then run:

    alembic upgrade 0006_admin_action_log
    python scripts/seed_feed_migration_test.py --rows 100000 --confirm-disposable-db
    time alembic upgrade head
    pytest -q tests/integration
    alembic downgrade 0006_admin_action_log
    alembic upgrade head
    pytest -q

## Run the random-feed benchmark locally

Use a separate disposable database whose name contains `test` or `bench`:

    export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:54329/circle_nova_bench"
    export BENCHMARK_DATABASE_URL="$DATABASE_URL"
    alembic upgrade head
    python scripts/benchmark_random_feed.py --scales 1000 10000 100000 --seen-ratios 0.50 0.90 0.99 --samples 100 --confirm-disposable-db

The scripts require the explicit confirmation flag and reject database names
that do not contain `test` or `bench`. The benchmark removes the rows it
creates when it finishes. If the process is forcibly terminated, discard the
disposable database rather than trying to clean up production data manually.
