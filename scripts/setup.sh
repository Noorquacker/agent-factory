#!/usr/bin/env bash
# Idempotent post-install setup. Run after `docker compose up -d` (bundled) or before it (existing
# Nextcloud). Against an existing Nextcloud (NC_URL set in .env) it only adds what the agents need:
# Deck + Talk, the `agents` group, the Claude account, the room and the board. It leaves
# instance-wide settings and existing accounts alone.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

as_admin() { curl -fsS -u "${NEXTCLOUD_ADMIN_USER}:${NEXTCLOUD_ADMIN_PASSWORD}" -H 'OCS-APIRequest: true' "$@"; }
as_claude() { curl -fsS -u "Claude:${CLAUDE_APP_PASSWORD}" -H 'OCS-APIRequest: true' "$@"; }
upload_avatar() { # <user> <password> <png>
	curl -fsS -u "$1:$2" -H 'OCS-APIRequest: true' -F "files[]=@$3;type=image/png" "$NC_URL/index.php/avatar/" >/dev/null
}
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

echo "== Nextcloud at $NC_URL ($([[ -n $EXTERNAL ]] && echo existing instance || echo bundled))"
occ status | grep -E 'installed|versionstring'

if [[ -z $EXTERNAL ]]; then
	echo "== Background jobs via the cron container"
	occ background:cron
	# The window is in UTC and always 4h long. 09 UTC = 3–7am CST / 4–8am CDT, so 4–6am Central is covered year-round.
	occ config:system:set maintenance_window_start --type=integer --value=9
	occ maintenance:repair --include-expensive >/dev/null
fi

echo "== Apps"
occ app:install deck || occ app:enable deck
occ app:install spreed || occ app:enable spreed
if [[ -z $EXTERNAL ]]; then
	# Talk is text-only here: 3 = nobody can start calls (no TURN / signaling server needed).
	occ config:app:set spreed start_calls --value=3 --type=integer

	echo "== Admin: ${NEXTCLOUD_ADMIN_USER}"
	occ user:setting "$NEXTCLOUD_ADMIN_USER" settings email "$NEXTCLOUD_ADMIN_EMAIL"
	curl -fsSL "https://github.com/${NEXTCLOUD_ADMIN_USER}.png?size=512" -o "$tmp/admin.png"
	upload_avatar "$NEXTCLOUD_ADMIN_USER" "$NEXTCLOUD_ADMIN_PASSWORD" "$tmp/admin.png"
fi
occ user:info "$OWNER" >/dev/null || { echo "OWNER=$OWNER is not a user on this Nextcloud" >&2; exit 1; }

echo "== agents group"
occ group:info agents >/dev/null 2>&1 || occ group:add agents

echo "== Claude account (not an admin)"
if ! occ user:info Claude >/dev/null 2>&1; then
	(export OC_PASS="$CLAUDE_PASSWORD"; occ user:add --password-from-env --display-name Claude Claude)
fi
if [[ -z "${CLAUDE_APP_PASSWORD:-}" ]]; then
	CLAUDE_APP_PASSWORD=$( (export OC_PASS="$CLAUDE_PASSWORD"; occ user:auth-tokens:add --password-from-env --name mcp Claude) \
		| tail -n1 | tr -d '\r')
	printf '\n# Claude app password (used by the MCP server / scripts)\nCLAUDE_APP_PASSWORD=%s\n' "$CLAUDE_APP_PASSWORD" >> .env
	echo "Stored CLAUDE_APP_PASSWORD in .env"
fi
upload_avatar Claude "$CLAUDE_APP_PASSWORD" scripts/claude-avatar.png

echo "== Claude as group admin of agents"
# Claude can list the group's members only once it's a group admin of it.
if as_claude "$NC_URL/ocs/v2.php/cloud/groups/agents/users" >/dev/null 2>&1; then
	echo "already"
elif [[ -n "${NEXTCLOUD_ADMIN_USER:-}" && -n "${NEXTCLOUD_ADMIN_PASSWORD:-}" ]]; then
	# Needs an admin's login password: Nextcloud's password confirmation rejects app passwords here.
	as_admin -X POST "$NC_URL/ocs/v2.php/cloud/users/Claude/subadmins" -d groupid=agents >/dev/null
	echo "done"
else
	echo "MANUAL STEP: as an admin, open Accounts, edit Claude, and add 'agents' under Group admin for." >&2
	echo "(Or set NEXTCLOUD_ADMIN_USER / NEXTCLOUD_ADMIN_PASSWORD in .env and re-run.) Then re-run this script." >&2
	exit 1
fi

echo "== Talk room for the dispatcher"
rooms=$(as_claude "$NC_URL/ocs/v2.php/apps/spreed/api/v4/room?format=json")
if ! grep -q '"displayName":"Agent Factory"' <<<"$rooms"; then
	occ talk:room:create "Agent Factory" --description "Chat with Claude and the agents. Only ${OWNER}'s messages are acted on." \
		--user "$OWNER" --user Claude --group agents --owner "$OWNER" --moderator Claude
fi

echo "== Deck board"
python3 scripts/board.py

echo "== Done. Next: put CLAUDE_CODE_OAUTH_TOKEN in .env, then docker compose up -d"
