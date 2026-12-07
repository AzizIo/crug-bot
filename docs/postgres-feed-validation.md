# PostgreSQL validation for the random feed

The random-feed implementation must be validated against PostgreSQL, not only
against mocked SQLAlchemy sessions. The repository now has two isolated GitHub
Actions workflows:

- **PostgreSQL integration and migration validation** runs on relevant pull
  requests and pushes to main. It migrates a disposable PostgreSQL 15 database
  to revision 0006, inserts 100,000 legacy rows, measures the 0007 migration,
  verifies the backfilled random keys and indexes, exercises real concurrent
  transactions, performs a downgrade/re-upgrade cycle, and runs the full test
  suite.
- **Random feed load benchmark** is started manually from the Actions tab. It
  benchmarks the production random selector at 1,000, 10,000, and 100,000 rows
  with 50%, 90%, and 99% of each dataset already viewed. It records p50, p95,
  maximum latency, the number of unique picks, and an EXPLAIN ANALYZE plan.

## Run the migration integration checks locally

Use a disposable PostgreSQL database. Do not point these commands at a
production database or a database containing user data.

Example with Docker:

    docker run --rm --name circle-nova-test-db       -e POSTGRES_DB=circle_nova_test       -e POSTGRES_USER=postgres       -e POSTGRES_PASSWORD=postgres       -p 54329:5432 postgres:15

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

Use a separate disposable database whose name contains test or bench:

    export DATABASE_URL="postgresql+asyncpg://postgres:postgres@localhost:54329/circle_nova_bench"
    export BENCHMARK_DATABASE_URL="$DATABASE_URL"
    alembic upgrade head
    python scripts/benchmark_random_feed.py       --scales 1000 10000 100000       --seen-ratios 0.50 0.90 0.99       --samples 100       --confirm-disposable-db

The scripts require the explicit confirmation flag and reject database names
that do not contain test or bench. The benchmark removes the rows it creates
when it finishes. If the process is forcibly terminated, discard the
disposable database rather than trying to clean up production data manually.

## Interpreting results

The migration job reports the wall-clock duration for adding and backfilling
random_key and creating the feed indexes on 100,000 existing rows. This is a
repeatable CI measurement, not a universal production estimate.

The load benchmark reports query latency and the actual PostgreSQL plan for
the seek-and-wrap query. Compare results across dataset sizes and viewed
percentages. In particular, inspect whether the random-pick index is used
and whether the NOT EXISTS check against view_records becomes the dominant
cost near 99% viewed.

No hard latency threshold is enforced yet because GitHub-hosted runner
performance varies. Use these measurements to establish a baseline before
setting an SLO or deploying a large migration.
