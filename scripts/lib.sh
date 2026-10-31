# Sourced by the scripts in this directory. Loads .env and works out where Nextcloud is and who
# owns the room and board.
#   Bundled Nextcloud (compose.yml): NC_URL unset → http://BIND_IP:HTTP_PORT; occ via `docker compose exec`.
#   Remote Nextcloud: NC_URL and OWNER set in .env. Everything goes over HTTP(S) as Claude.
cd "$(dirname "${BASH_SOURCE[0]}")/.."
set -a; source .env; set +a

if [[ -n "${NC_URL:-}" ]]; then
	EXTERNAL=1
	: "${OWNER:?NC_URL is set (remote Nextcloud), so .env also needs OWNER: your Nextcloud user}"
else
	EXTERNAL=
	NC_URL="http://${BIND_IP}:${HTTP_PORT}"
fi
NC_URL=${NC_URL%/}
OWNER=${OWNER:-$NEXTCLOUD_ADMIN_USER}
AGENTS_GROUP=${AGENTS_GROUP:-agents}  # group ids are case-sensitive
export NC_URL OWNER AGENTS_GROUP

# Bundled mode only: occ in the app container. --password-from-env commands read OC_PASS.
occ() { docker compose exec -T -u www-data -e OC_PASS app php occ "$@"; }
