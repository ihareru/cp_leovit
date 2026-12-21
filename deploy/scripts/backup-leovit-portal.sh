#!/usr/bin/env bash
set -Eeuo pipefail

export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export LC_ALL=C
umask 0077

PROJECT_DIR=/var/www/corporate_portal
BACKUP_DIR=/var/backups/leovit-portal
DEPLOY_USER=arkady
DB_NAME=leovit_portal
DB_OWNER=leovit_portal_user
PG_BIN=/usr/lib/postgresql/18/bin
RETENTION_MINUTES=10080
RESERVE_BYTES=$((2 * 1024 * 1024 * 1024))

die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

[[ $EUID -eq 0 ]] || die "Run as root."
[[ ! -L "$BACKUP_DIR" ]] || die "Backup directory is a symlink."
install -d -o root -g root -m 0700 "$BACKUP_DIR"

exec 9>"$BACKUP_DIR/.backup.lock"
flock -n 9 || die "Another backup is running."

WORK_DIR=""
cleanup() {
    local rc=$?
    if [[ -n "$WORK_DIR" ]]; then
        rm -rf -- "$WORK_DIR"
    fi
    if (( rc != 0 )); then
        printf 'Backup failed (exit=%s).\n' "$rc" >&2
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

[[ -f "$PROJECT_DIR/.env" ]] || die "Missing .env."
[[ -d "$PROJECT_DIR/private_uploads" ]] || die "Missing private_uploads."

config_files=(
    etc/nginx/sites-available/cp.leovit.ru
    etc/nginx/sites-enabled/cp.leovit.ru
    etc/systemd/system/leovit-portal.service
    etc/systemd/system/leovit-portal-notifications.service
    etc/systemd/system/leovit-portal-notifications.timer
    etc/systemd/system/leovit-portal-cleanup.service
    etc/systemd/system/leovit-portal-cleanup.timer
    etc/systemd/system/leovit-portal-backup.service
    etc/systemd/system/leovit-portal-backup.timer
    usr/local/sbin/backup-leovit-portal
    usr/local/sbin/deploy-leovit-portal
    usr/local/sbin/leovit-portal-deploy-ssh
    etc/sudoers.d/leovit-portal-deploy
    var/lib/leovit-portal-deploy/.ssh/authorized_keys
)

for path in "${config_files[@]}"; do
    [[ -e "/$path" ]] || die "Missing /$path"
done

for path in \
    etc/letsencrypt/renewal/cp.leovit.ru.conf \
    etc/letsencrypt/renewal-hooks/deploy/20-reload-nginx-leovit-portal
do
    if [[ -f "/$path" ]]; then
        config_files+=("$path")
    fi
done

GIT_COMMIT=$(runuser -u "$DEPLOY_USER" -- \
    git -C "$PROJECT_DIR" rev-parse --verify HEAD)

db_bytes=$(runuser -u postgres -- \
    "$PG_BIN/psql" -XAt -w -v ON_ERROR_STOP=1 \
    -h /var/run/postgresql -p 5432 -U postgres -d "$DB_NAME" \
    -c 'SELECT pg_database_size(current_database());')

uploads_bytes=$(du -sb -- "$PROJECT_DIR/private_uploads" | cut -f1)
available_bytes=$(df -B1 --output=avail "$BACKUP_DIR" | tail -n 1 | tr -d ' ')

[[ "$db_bytes" =~ ^[0-9]+$ ]] || die "Invalid database size."
[[ "$uploads_bytes" =~ ^[0-9]+$ ]] || die "Invalid uploads size."
[[ "$available_bytes" =~ ^[0-9]+$ ]] || die "Invalid free space."

required_bytes=$((RESERVE_BYTES + 2 * (db_bytes + uploads_bytes)))
(( available_bytes >= required_bytes )) || die "Insufficient disk space."

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
FINAL_DIR="$BACKUP_DIR/backup-$STAMP"
[[ ! -e "$FINAL_DIR" ]] || die "Backup destination already exists."
WORK_DIR=$(mktemp -d "$BACKUP_DIR/.work-$STAMP-XXXXXX")

printf 'Starting backup: %s\n' "$STAMP"

runuser -u postgres -- "$PG_BIN/pg_dump" \
    -h /var/run/postgresql -p 5432 -U postgres -w \
    --format=custom --dbname="$DB_NAME" \
    > "$WORK_DIR/database.dump"

"$PG_BIN/pg_restore" --list "$WORK_DIR/database.dump" > /dev/null

tar --acls --xattrs -czf "$WORK_DIR/portal-files.tar.gz" \
    -C "$PROJECT_DIR" .env private_uploads

tar --acls --xattrs -czf "$WORK_DIR/configuration.tar.gz" \
    -C / "${config_files[@]}"

tar -tzf "$WORK_DIR/portal-files.tar.gz" > /dev/null
tar -tzf "$WORK_DIR/configuration.tar.gz" > /dev/null

CURRENT_COMMIT=$(runuser -u "$DEPLOY_USER" -- \
    git -C "$PROJECT_DIR" rev-parse --verify HEAD)
[[ "$CURRENT_COMMIT" == "$GIT_COMMIT" ]] || die "Git revision changed during backup."

{
    printf 'created_utc=%s\n' "$(date -u +%FT%TZ)"
    printf 'hostname=%s\n' "$(hostname)"
    printf 'database=%s\n' "$DB_NAME"
    printf 'database_owner=%s\n' "$DB_OWNER"
    printf 'git_commit=%s\n' "$GIT_COMMIT"
    "$PG_BIN/pg_dump" --version
} > "$WORK_DIR/metadata.txt"

(
    cd "$WORK_DIR"
    sha256sum database.dump portal-files.tar.gz \
        configuration.tar.gz metadata.txt > SHA256SUMS
    sha256sum -c SHA256SUMS
)

mv -T -- "$WORK_DIR" "$FINAL_DIR"
WORK_DIR=""

find "$BACKUP_DIR" -regextype posix-extended \
    -mindepth 1 -maxdepth 1 -type d \
    -regex '.*/backup-[0-9]{8}T[0-9]{6}Z' \
    -mmin "+$RETENTION_MINUTES" \
    -exec rm -rf -- {} +

printf 'Backup completed: %s\n' "$FINAL_DIR"
du -sh -- "$FINAL_DIR"