#!/bin/bash
set -Eeuo pipefail

export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export LC_ALL=C
umask 0027

PROJECT_DIR=/var/www/corporate_portal
PYTHON="$PROJECT_DIR/.venv/bin/python"
DEPLOY_USER=arkady
APP_USER=leovit-portal
STATE_DIR=/var/lib/leovit-portal-deployment
BACKUP_DIR=/var/backups/leovit-portal
MARKER="$STATE_DIR/in-progress"
SERVICE=leovit-portal.service

TIMERS=(
    leovit-portal-notifications.timer
    leovit-portal-cleanup.timer
    leovit-portal-backup.timer
)

BACKGROUND_SERVICES=(
    leovit-portal-notifications.service
    leovit-portal-cleanup.service
    leovit-portal-backup.service
)

log() {
    printf '%s\n' "$*"
    logger -t leovit-portal-deploy -- "$*" || true
}

die() {
    log "ERROR: $*"
    exit 1
}

as_owner() {
    runuser -u "$DEPLOY_USER" -- "$@"
}

git_repo() {
    as_owner git -C "$PROJECT_DIR" "$@"
}

manage() {
    runuser -u "$APP_USER" -- env \
        DJANGO_SETTINGS_MODULE=config.settings.production \
        "$PYTHON" "$PROJECT_DIR/manage.py" "$@"
}

health_check() {
    local code attempt

    for ((attempt=1; attempt<=10; attempt++)); do
        if code=$(curl -sS --noproxy '*' \
            --resolve cp.leovit.ru:443:127.0.0.1 \
            --max-time 10 -o /dev/null \
            -w '%{http_code}' \
            https://cp.leovit.ru/accounts/login/); then

            if [[ "$code" == 200 ]]; then
                return 0
            fi
        fi

        sleep 2
    done

    return 1
}

wait_idle() {
    local unit="$1" state
    local deadline=$((SECONDS + 660))

    while true; do
        state=$(systemctl show "$unit" -p ActiveState --value)

        case "$state" in
            inactive|failed) return 0 ;;
        esac

        (( SECONDS < deadline )) || die "Timeout waiting for $unit"
        sleep 1
    done
}

[[ $EUID -eq 0 ]] || die "Run as root."
[[ $# -eq 1 ]] || die "Expected one commit SHA."

TARGET="$1"

[[ "$TARGET" =~ ^[0-9a-f]{40}$ ]] || die "Invalid commit SHA."

[[ ! -L "$STATE_DIR" ]] || die "State directory is a symlink."

install -d -o root -g root -m 0700 "$STATE_DIR"

exec 9>"$STATE_DIR/deploy.lock"
flock -n 9 || die "Another deployment is running."

[[ ! -e "$MARKER" ]] || die "Previous deployment needs manual recovery."

QUIESCED=0
MUTATION_STARTED=0
BACKUP_LOCKED=0

cleanup() {
    local rc=$?

    trap - EXIT HUP INT TERM
    set +e

    if (( BACKUP_LOCKED )); then
        flock -u 8
        exec 8>&-
    fi

    if (( rc != 0 && QUIESCED )); then
        if (( MUTATION_STARTED )); then
            systemctl stop "${TIMERS[@]}" "$SERVICE"
            systemctl disable "$SERVICE" "${TIMERS[@]}"

            log "Deployment failed after changes started."
            log "Portal and timers stopped. Manual recovery required."
            log "Recovery marker: $MARKER"
        else
            systemctl start "$SERVICE" || log "ERROR: start portal manually."
            systemctl start "${TIMERS[@]}" || log "ERROR: start timers manually."

            log "Deployment aborted before code changes."
        fi
    fi

    exit "$rc"
}

trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

cd "$PROJECT_DIR"

[[ -x "$PYTHON" ]] || die "Missing Python environment."
[[ -x /usr/local/sbin/backup-leovit-portal ]] || die "Missing backup script."

[[ "$(git_repo branch --show-current)" == main ]] || die "Not on main."

[[ "$(git_repo remote get-url origin)" == \
    https://github.com/ihareru/cp_leovit.git ]] || die "Unexpected origin."

[[ -z "$(git_repo status --porcelain)" ]] || die "Working tree is not clean."

git_repo fetch --no-tags origin refs/heads/main:refs/remotes/origin/main

CURRENT=$(git_repo rev-parse --verify HEAD)
REMOTE=$(git_repo rev-parse --verify refs/remotes/origin/main)

[[ "$TARGET" == "$REMOTE" ]] || die "Requested commit is no longer origin/main."

git_repo merge-base --is-ancestor "$CURRENT" "$TARGET" \
    || die "Non-fast-forward deployment is not allowed."

for unit in "$SERVICE" "${TIMERS[@]}"; do
    systemctl is-active --quiet "$unit" || die "$unit is not active."
    systemctl is-enabled --quiet "$unit" || die "$unit is not enabled."
done

health_check || die "Current portal is not healthy."

if [[ "$CURRENT" == "$TARGET" ]]; then
    log "Requested commit already checked out. No update performed."
    exit 0
fi

git_repo diff --quiet "$CURRENT" "$TARGET" -- \
    deploy/systemd deploy/scripts/backup-leovit-portal.sh \
    || die "Infrastructure changes require manual deployment."

git_repo show "$TARGET:deploy/scripts/deploy-leovit-portal.sh" \
    | cmp -s - /usr/local/sbin/deploy-leovit-portal \
    || die "Installed deployment script requires manual review/update."

log "Deploying $CURRENT -> $TARGET"

QUIESCED=1

systemctl stop "${TIMERS[@]}"

for unit in "${BACKGROUND_SERVICES[@]}"; do
    wait_idle "$unit"
done

systemctl stop "$SERVICE"

log "Creating pre-deployment backup..."

/usr/local/sbin/backup-leovit-portal

exec 8>"$BACKUP_DIR/.backup.lock"
flock -w 60 8 || die "Could not acquire backup lock."
BACKUP_LOCKED=1

# From here on, failure requires explicit administrator recovery.

(
    umask 0077

    printf 'previous=%s\ntarget=%s\nstarted_utc=%s\n' \
        "$CURRENT" "$TARGET" "$(date -u +%FT%TZ)" > "$MARKER"
)

MUTATION_STARTED=1

systemctl disable "$SERVICE" "${TIMERS[@]}"

log "Updating application..."

git_repo merge --ff-only "$TARGET"

[[ "$(git_repo rev-parse --verify HEAD)" == "$TARGET" ]] \
    || die "Unexpected deployed commit."

log "Installing dependencies..."

as_owner "$PYTHON" -m pip install \
    --disable-pip-version-check \
    -r "$PROJECT_DIR/requirements/production.txt"

as_owner "$PYTHON" -m pip check

log "Checking Django configuration..."

manage check
manage makemigrations --check --dry-run

log "Applying database migrations..."

manage migrate --noinput
manage migrate --check

log "Collecting static files..."

as_owner env DJANGO_SETTINGS_MODULE=config.settings.production \
    "$PYTHON" "$PROJECT_DIR/manage.py" collectstatic --noinput

runuser -u www-data -- \
    test -r "$PROJECT_DIR/staticfiles/admin/css/base.css" \
    || die "Nginx cannot read static files."

log "Starting portal..."

systemctl start "$SERVICE"

systemctl is-active --quiet "$SERVICE" || die "Portal failed to start."

health_check || die "Portal HTTP check failed."

flock -u 8
exec 8>&-
BACKUP_LOCKED=0

systemctl enable "$SERVICE" "${TIMERS[@]}"
systemctl start "${TIMERS[@]}"

for unit in "$SERVICE" "${TIMERS[@]}"; do
    systemctl is-active --quiet "$unit" || die "$unit is not active."
    systemctl is-enabled --quiet "$unit" || die "$unit is not enabled."
done

rm -f -- "$MARKER"

QUIESCED=0

log "Deployment completed successfully: $TARGET"