#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DB_SERVICE="${DB_SERVICE:-db}"
BOT_SERVICE="${BOT_SERVICE:-bot}"
BACKUP_DIR="${BACKUP_DIR:-$ROOT_DIR/backups/postgres}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_FILE="$BACKUP_DIR/crug-bot-${STAMP}.dump"

fail() {
  printf 'ERROR: %s\n' "$1" >&2
  exit 1
}

command -v docker >/dev/null 2>&1 || fail "Docker CLI is not installed."
docker compose version >/dev/null 2>&1 || fail "Docker Compose v2 is required."
[[ -f .env ]] || fail ".env was not found. Run this from the deployed project directory."
grep -Fq 'postgres_data:/var/lib/postgresql/data' docker-compose.yml || fail "The named-volume compose change is missing. Update the repository first, but do not run compose up before this script."
docker compose config --quiet || fail "docker-compose.yml or .env is invalid."

DB_CONTAINER="$(docker compose ps -q "$DB_SERVICE")"
[[ -n "$DB_CONTAINER" ]] || fail "The existing PostgreSQL container is not running under this Compose project."
DB_RUNNING="$(docker inspect --format '{{.State.Running}}' "$DB_CONTAINER")"
[[ "$DB_RUNNING" == "true" ]] || fail "The existing PostgreSQL container is stopped. Do not recreate it; inspect it first."
OLD_MOUNT="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Type}} {{.Name}}{{end}}{{end}}' "$DB_CONTAINER")"
[[ -n "$OLD_MOUNT" ]] || fail "Could not identify the existing PostgreSQL data mount."
OLD_VOLUME_NAME="$(awk '{print $2}' <<< "$OLD_MOUNT")"
BOT_CONTAINER="$(docker compose ps -q "$BOT_SERVICE" || true)"

umask 077
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
[[ ! -e "$BACKUP_FILE" ]] || fail "Backup file already exists: $BACKUP_FILE"

printf 'Existing DB container: %s\n' "$DB_CONTAINER"
printf 'Existing data mount: %s\n' "$OLD_MOUNT"
printf 'Backup destination: %s\n' "$BACKUP_FILE"
printf '\nStopping the bot to prevent writes while the backup is taken...\n'
if [[ -n "$BOT_CONTAINER" ]]; then
  docker stop "$BOT_CONTAINER" >/dev/null
fi

printf 'Creating a custom-format PostgreSQL backup...\n'
if ! docker compose exec -T "$DB_SERVICE" sh -ec '
  test -n "$POSTGRES_USER"
  test -n "$POSTGRES_DB"
  test -n "$POSTGRES_PASSWORD"
  PGPASSWORD="$POSTGRES_PASSWORD" pg_dump --format=custom --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"
' > "$BACKUP_FILE"; then
  rm -f "$BACKUP_FILE"
  if [[ -n "$BOT_CONTAINER" ]]; then docker start "$BOT_CONTAINER" >/dev/null || true; fi
  fail "pg_dump failed. The old database container was not recreated; the bot restart was attempted."
fi
[[ -s "$BACKUP_FILE" ]] || {
  rm -f "$BACKUP_FILE"
  if [[ -n "$BOT_CONTAINER" ]]; then docker start "$BOT_CONTAINER" >/dev/null || true; fi
  fail "The backup file is empty. The old database container was not recreated."
}

printf 'Verifying the backup archive...\n'
if ! docker compose exec -T "$DB_SERVICE" sh -ec 'pg_restore --list - >/dev/null' < "$BACKUP_FILE"; then
  if [[ -n "$BOT_CONTAINER" ]]; then docker start "$BOT_CONTAINER" >/dev/null || true; fi
  fail "Backup verification failed. The old database container was not recreated."
fi
sha256sum "$BACKUP_FILE" > "$BACKUP_FILE.sha256"

printf 'Backup verified. Recreating PostgreSQL with the named volume...\n'
docker stop "$DB_CONTAINER" >/dev/null
docker compose up -d --no-deps "$DB_SERVICE"

NEW_DB_CONTAINER=""
DB_HEALTH=""
for _ in $(seq 1 60); do
  NEW_DB_CONTAINER="$(docker compose ps -q "$DB_SERVICE")"
  if [[ -n "$NEW_DB_CONTAINER" ]]; then
    DB_HEALTH="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$NEW_DB_CONTAINER" 2>/dev/null || true)"
    [[ "$DB_HEALTH" == "healthy" ]] && break
  fi
  sleep 2
done
[[ -n "$NEW_DB_CONTAINER" && "$DB_HEALTH" == "healthy" ]] || fail "New PostgreSQL container did not become healthy. The bot remains stopped and the old volume is preserved."

NEW_MOUNT="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Type}} {{.Name}}{{end}}{{end}}' "$NEW_DB_CONTAINER")"
NEW_VOLUME_NAME="$(awk '{print $2}' <<< "$NEW_MOUNT")"
[[ -n "$NEW_VOLUME_NAME" ]] || fail "The new PostgreSQL data volume could not be identified. The bot remains stopped."
[[ "$NEW_VOLUME_NAME" != "$OLD_VOLUME_NAME" ]] || fail "The new container is still using the old volume. Restore cancelled; inspect Compose volume configuration."
printf 'Old volume retained: %s\n' "$OLD_VOLUME_NAME"
printf 'New named volume: %s\n' "$NEW_VOLUME_NAME"

printf 'Restoring the backup into the new volume...\n'
docker compose exec -T "$DB_SERVICE" sh -ec '
  PGPASSWORD="$POSTGRES_PASSWORD" pg_restore --exit-on-error --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB" -
' < "$BACKUP_FILE"
docker compose exec -T "$DB_SERVICE" sh -ec '
  PGPASSWORD="$POSTGRES_PASSWORD" psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT current_database(), pg_size_pretty(pg_database_size(current_database()));"
'

printf 'Starting the bot against the restored database...\n'
docker compose up -d --build "$BOT_SERVICE"
printf '\nMigration completed. Backup: %s\n' "$BACKUP_FILE"
printf 'Old anonymous volume was not deleted; keep it until application checks pass.\n'
