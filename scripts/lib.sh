# Sourced by the scripts in this directory. Loads .env and works out where Nextcloud is,
# who owns the room and board, and how to run occ.
#   Bundled Nextcloud (compose.yml): NC_URL unset → http://BIND_IP:HTTP_PORT, occ via `docker compose exec`.
#   Existing Nextcloud: NC_URL and OCC set in .env (see .env.example).
cd "$(dirname "${BASH_SOURCE[0]}")/.."
set -a; source .env; set +a

if [[ -n "${NC_URL:-}" ]]; then
	EXTERNAL=1
	: "${OCC:?NC_URL is set (existing Nextcloud), so .env also needs OCC: how to run occ there}"
	: "${OWNER:?NC_URL is set (existing Nextcloud), so .env also needs OWNER: your Nextcloud user}"
else
	EXTERNAL=
	NC_URL="http://${BIND_IP}:${HTTP_PORT}"
fi
NC_URL=${NC_URL%/}
OWNER=${OWNER:-$NEXTCLOUD_ADMIN_USER}
export NC_URL OWNER

# occ as the web server user. Commands that take --password-from-env read OC_PASS, so OCC
# must pass that variable through (e.g. `docker exec -e OC_PASS ...`, `sudo --preserve-env=OC_PASS ...`).
occ() {
	if [[ -n $EXTERNAL ]]; then
		bash -c "$OCC \"\$@\"" occ "$@"
	else
		docker compose exec -T -u www-data -e OC_PASS app php occ "$@"
	fi
}
