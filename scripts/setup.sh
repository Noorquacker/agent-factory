#!/usr/bin/env bash
# Idempotent setup. Safe to re-run.
#   Bundled Nextcloud: run after `docker compose up -d`; does the admin steps with occ, then the rest.
#   Remote Nextcloud (NC_URL in .env): needs no admin access. It checks that an admin has done the
#   one-time steps in the web UI (and lists what's missing), then sets everything else up as Claude:
#   Claude's app password and avatar, the "Agent Factory" Talk room and the Deck board.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

ocs_as() { local who=$1; shift; curl -fsS -u "$who" -H 'OCS-APIRequest: true' "$@"; }
as_claude_login() { ocs_as "Claude:${CLAUDE_PASSWORD}" "$@"; }
upload_avatar() { # <user:password> <png>
	ocs_as "$1" -F "files[]=@$2;type=image/png" "$NC_URL/index.php/avatar/" >/dev/null
}
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT

echo "== Nextcloud at $NC_URL ($([[ -n $EXTERNAL ]] && echo remote || echo bundled))"
curl -fsS "$NC_URL/status.php" | python3 -c 'import json,sys; s=json.load(sys.stdin); print("  version", s["versionstring"])' \
	|| { echo "Can't reach $NC_URL/status.php" >&2; exit 1; }

if [[ -z $EXTERNAL ]]; then
	echo "== Admin steps (bundled only, via occ)"
	occ background:cron
	# The window is in UTC and always 4h long. 09 UTC = 3–7am CST / 4–8am CDT, so 4–6am Central is covered year-round.
	occ config:system:set maintenance_window_start --type=integer --value=9
	occ maintenance:repair --include-expensive >/dev/null
	occ app:install deck || occ app:enable deck
	occ app:install spreed || occ app:enable spreed
	# Talk is text-only here: 3 = nobody can start calls (no TURN / signaling server needed).
	occ config:app:set spreed start_calls --value=3 --type=integer
	occ user:setting "$NEXTCLOUD_ADMIN_USER" settings email "$NEXTCLOUD_ADMIN_EMAIL"
	curl -fsSL "https://github.com/${NEXTCLOUD_ADMIN_USER}.png?size=512" -o "$tmp/admin.png"
	upload_avatar "$NEXTCLOUD_ADMIN_USER:$NEXTCLOUD_ADMIN_PASSWORD" "$tmp/admin.png"
	occ group:info "$AGENTS_GROUP" >/dev/null 2>&1 || occ group:add "$AGENTS_GROUP"
	if ! occ user:info Claude >/dev/null 2>&1; then
		(export OC_PASS="$CLAUDE_PASSWORD"; occ user:add --password-from-env --display-name Claude Claude)
	fi
	ocs_as "$NEXTCLOUD_ADMIN_USER:$NEXTCLOUD_ADMIN_PASSWORD" -X POST \
		"$NC_URL/ocs/v2.php/cloud/users/Claude/subadmins" -d groupid="$AGENTS_GROUP" >/dev/null
fi

echo "== Checking the one-time admin steps"
mark() { if "$@"; then echo "✓"; else echo "✗"; fi; }
login=$(mark as_claude_login "$NC_URL/ocs/v2.php/cloud/user" -o /dev/null 2>/dev/null)
if [[ $login == ✓ ]]; then
	caps=$(as_claude_login "$NC_URL/ocs/v2.php/cloud/capabilities?format=json")
	has_cap() { python3 -c 'import json,sys; sys.exit(sys.argv[1] not in json.load(sys.stdin)["ocs"]["data"]["capabilities"])' "$1" <<<"$caps"; }
	deck=$(mark has_cap deck); talk=$(mark has_cap spreed)
	# Claude can list the group's members only if the group exists and Claude is its group admin.
	subadmin=$(mark as_claude_login "$NC_URL/ocs/v2.php/cloud/groups/$AGENTS_GROUP/users" -o /dev/null 2>/dev/null)
	# Claude is group admin of a group with the same name in a different case (group ids are case-sensitive)?
	near=$(as_claude_login "$NC_URL/ocs/v2.php/cloud/user?format=json" | python3 -c '
import json,sys; g=sys.argv[1]
print(next((s for s in json.load(sys.stdin)["ocs"]["data"]["subadmin"] if s != g and s.lower() == g.lower()), ""))' "$AGENTS_GROUP")
else
	deck="?"; talk="?"; subadmin="?"
fi
cat <<EOF
  $deck Deck app installed and enabled (if limited to groups: include Claude and agents)
  $talk Talk app installed and enabled (same)
  $login Account "Claude" exists and logs in with CLAUDE_PASSWORD from .env
      (a local account, not SSO; if 2FA is enforced, exclude Claude from it)
  $subadmin Group "$AGENTS_GROUP" exists and Claude is its group admin (Claude needs nothing else: not an admin)
EOF
if [[ $subadmin == ✗ && -n "${near:-}" ]]; then
	echo "      Claude is group admin of \"$near\" instead: add AGENTS_GROUP=$near to .env and re-run."
fi
if [[ "$login$deck$talk$subadmin" != "✓✓✓✓" ]]; then
	cat >&2 <<EOF

Ask a Nextcloud admin to do the ✗ (and ?) items once in the web UI, then re-run scripts/setup.sh:
  1. Apps: install and enable Deck and Talk.
  2. Accounts → "+ New group": $AGENTS_GROUP
  3. Accounts → "+ New account": username Claude, display name Claude, the password from
     CLAUDE_PASSWORD, and "Group admin for": $AGENTS_GROUP. (Or edit an existing Claude account.)
EOF
	exit 1
fi

echo "== Claude's app password"
if [[ -z "${CLAUDE_APP_PASSWORD:-}" ]]; then
	CLAUDE_APP_PASSWORD=$(as_claude_login "$NC_URL/ocs/v2.php/core/getapppassword?format=json" \
		| python3 -c 'import json,sys; print(json.load(sys.stdin)["ocs"]["data"]["apppassword"])')
	printf '\n# Claude app password (used by the MCP server / scripts)\nCLAUDE_APP_PASSWORD=%s\n' "$CLAUDE_APP_PASSWORD" >> .env
	echo "stored in .env"
else
	echo "already in .env"
fi
export CLAUDE_APP_PASSWORD
upload_avatar "Claude:$CLAUDE_APP_PASSWORD" scripts/claude-avatar.png

echo "== Talk room"
python3 scripts/room.py

echo "== Deck board"
python3 scripts/board.py

echo "== Done. Next: put CLAUDE_CODE_OAUTH_TOKEN in .env, then docker compose up -d"
