#!/usr/bin/env bash
# Manage agent accounts as Claude (group admin of "agents"), never as the real admin.
#   scripts/agent.sh new <name>      create agent-<name>, save its app password to .agents/<name>.env
#   scripts/agent.sh disable <name>
#   scripts/agent.sh delete <name>
#   scripts/agent.sh list
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a

BASE="http://${BIND_IP}:${HTTP_PORT}"
# Uses Claude's login password: Nextcloud's password confirmation for creating
# users rejects app passwords. Day-to-day work (MCP) uses CLAUDE_APP_PASSWORD.
as_claude() { curl -fsS -u "Claude:${CLAUDE_PASSWORD}" -H 'OCS-APIRequest: true' "$@"; }

cmd=${1:-}; name=${2:-}
uid="agent-${name}"
case "$cmd" in
	new)
		[[ -n "$name" ]] || { echo "usage: $0 new <name>" >&2; exit 1; }
		# The login password is random and thrown away: agents only ever use their app password.
		login_pw=$(openssl rand -base64 33)
		as_claude -X POST "$BASE/ocs/v2.php/cloud/users" \
			--data-urlencode "userid=$uid" --data-urlencode "password=$login_pw" \
			--data-urlencode "displayName=Agent: $name" --data-urlencode "groups[]=agents" >/dev/null
		app_pw=$(curl -fsS -u "$uid:$login_pw" -H 'OCS-APIRequest: true' \
			"$BASE/ocs/v2.php/core/getapppassword?format=json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["ocs"]["data"]["apppassword"])')
		# Deck creates a "Welcome to Nextcloud Deck!" board on first access, but leaves it out of that
		# first response. List once to trigger it, again to find it, then delete it (trash purges after 5h).
		curl -fsS -u "$uid:$app_pw" -H 'OCS-APIRequest: true' "$BASE/index.php/apps/deck/api/v1.0/boards" >/dev/null
		curl -fsS -u "$uid:$app_pw" -H 'OCS-APIRequest: true' "$BASE/index.php/apps/deck/api/v1.0/boards" \
			| python3 -c 'import json,sys; [print(b["id"]) for b in json.load(sys.stdin) if b["owner"]["uid"]==sys.argv[1] and not b["deletedAt"] and b["title"].startswith("Welcome to Nextcloud Deck")]' "$uid" \
			| while read -r board; do
				curl -fsS -u "$uid:$app_pw" -H 'OCS-APIRequest: true' -X DELETE "$BASE/index.php/apps/deck/api/v1.0/boards/$board" >/dev/null
			done
		# Saved for scripts/nextcloud-mcp.sh; .agents/ is gitignored.
		mkdir -p .agents
		(umask 077; printf 'NEXTCLOUD_USERNAME=%s\nNEXTCLOUD_PASSWORD=%s\n' "$uid" "$app_pw" > ".agents/$name.env")
		echo "created $uid (credentials in .agents/$name.env)"
		;;
	disable) as_claude -X PUT "$BASE/ocs/v2.php/cloud/users/$uid/disable" >/dev/null && echo "disabled $uid" ;;
	delete)  as_claude -X DELETE "$BASE/ocs/v2.php/cloud/users/$uid" >/dev/null && rm -f ".agents/$name.env" && echo "deleted $uid" ;;
	list)    as_claude "$BASE/ocs/v2.php/cloud/groups/agents/users?format=json" \
			| python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)["ocs"]["data"]["users"]))' ;;
	*) sed -n '2,6p' "$0" >&2; exit 1 ;;
esac
