#!/usr/bin/env bash
# Backs up Nextcloud (DB dump + nextcloud volume) plus .env and .agents/ to restic.
# Runs as the docker-group user, no root: the volume is copied out with `docker cp`.
# Needs RESTIC_REPOSITORY and RESTIC_PASSWORD in .env. See README "Backups" for restore.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
if [[ -n "${NC_URL:-}" ]]; then
	echo "backup.sh only backs up the bundled Nextcloud. With an existing Nextcloud, its own backups cover" >&2
	echo "everything except .env and .agents/: keep a copy of those." >&2
	exit 1
fi
export RESTIC_REPOSITORY RESTIC_PASSWORD

stage="${XDG_STATE_HOME:-$HOME/.local/state}/agent-factory-backup"
occ() { docker compose exec -T -u www-data app php occ "$@"; }
log() { echo "[$(date -Is)] $*"; }

rm -rf "$stage"; mkdir -p "$stage"; chmod 700 "$stage"
helper=""
cleanup() {
	[[ -n "$helper" ]] && docker rm -f "$helper" >/dev/null 2>&1 || true
	occ maintenance:mode --off >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Maintenance mode keeps the DB and files consistent with each other while we copy them.
log "maintenance mode on"
occ maintenance:mode --on >/dev/null

log "dumping database"
docker compose exec -T db sh -c 'exec mariadb-dump --single-transaction --default-character-set=utf8mb4 -u"$MARIADB_USER" -p"$MARIADB_PASSWORD" "$MARIADB_DATABASE"' > "$stage/nextcloud.sql"

# Only what Nextcloud's backup docs list; the code itself comes from the image.
log "copying config, data, custom_apps, themes"
helper=$(docker create -v nextcloud_nextcloud:/data:ro alpine:3 true)
mkdir "$stage/nextcloud"
for dir in config data custom_apps themes; do
	docker cp -q "$helper:/data/$dir" "$stage/nextcloud/$dir"
done
docker rm -f "$helper" >/dev/null; helper=""

occ maintenance:mode --off >/dev/null
log "maintenance mode off"

cp .env "$stage/env"
[[ -d .agents ]] && cp -r .agents "$stage/agents"

log "restic backup → $RESTIC_REPOSITORY"
restic snapshots --latest 1 >/dev/null 2>&1 || restic init
# Paths are recorded relative to the stage dir, so snapshots stay comparable run to run.
# Thumbnails are regenerated on demand, so skip them.
(cd "$stage" && restic backup --tag agent-factory --host agent-factory --exclude 'nextcloud/data/appdata_*/preview' .)
restic forget --tag agent-factory --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune
rm -rf "$stage"
log "done"
