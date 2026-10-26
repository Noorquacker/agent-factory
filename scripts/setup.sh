#!/usr/bin/env bash
# One-time (idempotent) post-install setup. Run from the repo root after `docker compose up -d`.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a

BASE="http://${BIND_IP}:${HTTP_PORT}"
occ() { docker compose exec -T -u www-data app php occ "$@"; }
ocs() { curl -fsS -u "${NEXTCLOUD_ADMIN_USER}:${NEXTCLOUD_ADMIN_PASSWORD}" -H 'OCS-APIRequest: true' "$@"; }
set_avatar() {
	docker compose cp "$2" app:/tmp/avatar.png
	docker compose cp scripts/set-avatar.php app:/tmp/set-avatar.php
	docker compose exec -T app chown www-data /tmp/avatar.png
	docker compose exec -T -u www-data app php /tmp/set-avatar.php "$1" /tmp/avatar.png
	docker compose exec -T app rm -f /tmp/avatar.png /tmp/set-avatar.php
}
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

echo "== Background jobs via the cron container"
occ background:cron
# The window is in UTC and always 4h long. 09 UTC = 3–7am CST / 4–8am CDT, so 4–6am Central is covered year-round.
occ config:system:set maintenance_window_start --type=integer --value=9
occ maintenance:repair --include-expensive >/dev/null

echo "== Apps"
occ app:install deck || occ app:enable deck
occ app:install spreed || occ app:enable spreed
# Talk is text-only here: 3 = nobody can start calls (no TURN / signaling server needed).
occ config:app:set spreed start_calls --value=3 --type=integer

echo "== Admin: ${NEXTCLOUD_ADMIN_USER}"
occ user:setting "$NEXTCLOUD_ADMIN_USER" settings email "$NEXTCLOUD_ADMIN_EMAIL"
curl -fsSL "https://github.com/${NEXTCLOUD_ADMIN_USER}.png?size=512" -o "$tmp/admin.png"
set_avatar "$NEXTCLOUD_ADMIN_USER" "$tmp/admin.png"

echo "== agents group"
occ group:info agents >/dev/null 2>&1 || occ group:add agents

echo "== Claude (group admin of agents, not a full admin)"
if ! occ user:info Claude >/dev/null 2>&1; then
	docker compose exec -T -u www-data -e OC_PASS="$CLAUDE_PASSWORD" app \
		php occ user:add --password-from-env --display-name Claude Claude
fi
ocs -X POST "$BASE/ocs/v2.php/cloud/users/Claude/subadmins" -d groupid=agents >/dev/null
docker compose cp scripts/claude-avatar.php app:/tmp/claude-avatar.php
docker compose exec -T app sh -c 'php /tmp/claude-avatar.php /tmp/claude.png && rm /tmp/claude-avatar.php'
docker compose cp app:/tmp/claude.png "$tmp/claude.png"
docker compose exec -T app rm -f /tmp/claude.png
set_avatar Claude "$tmp/claude.png"

if ! grep -q '^CLAUDE_APP_PASSWORD=' .env; then
	pw=$(docker compose exec -T -u www-data -e OC_PASS="$CLAUDE_PASSWORD" app \
		php occ user:auth-tokens:add --password-from-env --name mcp Claude | tail -n1 | tr -d '\r')
	printf '\n# Claude app password (used by the MCP server / scripts)\nCLAUDE_APP_PASSWORD=%s\n' "$pw" >> .env
	echo "Stored CLAUDE_APP_PASSWORD in .env"
fi

echo "== Talk room for the dispatcher"
if ! ocs "$BASE/ocs/v2.php/apps/spreed/api/v4/room?format=json" -u "Claude:$(grep '^CLAUDE_APP_PASSWORD=' .env | cut -d= -f2-)" \
		| grep -q '"displayName":"Agent Factory"'; then
	occ talk:room:create "Agent Factory" --description "Chat with Claude and the agents. Only ${NEXTCLOUD_ADMIN_USER}'s messages are acted on." \
		--user "$NEXTCLOUD_ADMIN_USER" --user Claude --group agents --owner "$NEXTCLOUD_ADMIN_USER" --moderator Claude
fi

echo "== Done. Subadmin check:"
ocs "$BASE/ocs/v2.php/cloud/users/Claude/subadmins?format=json"; echo
