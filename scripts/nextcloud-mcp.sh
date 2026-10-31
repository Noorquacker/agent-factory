#!/usr/bin/env bash
# Runs the Nextcloud MCP server (stdio, Deck tools only) as one account.
#   scripts/nextcloud-mcp.sh claude   the Claude account (CLAUDE_APP_PASSWORD from .env)
#   scripts/nextcloud-mcp.sh <name>   agent-<name>, from .agents/<name>.env (scripts/agent.sh new <name>)
# Credentials go in by variable name only (-e VAR), so they never appear in `ps`.
set -euo pipefail
cd "$(dirname "$0")/.."
name=${1:?usage: $0 claude|<agent-name>}
set -a; source .env
if [[ "$name" == claude ]]; then
	NEXTCLOUD_USERNAME=Claude NEXTCLOUD_PASSWORD=$CLAUDE_APP_PASSWORD
else
	source ".agents/$name.env"
fi
set +a

export NEXTCLOUD_HOST="${NC_URL:-http://${BIND_IP}:${HTTP_PORT}}"
exec docker run -i --rm \
	-e NEXTCLOUD_HOST -e NEXTCLOUD_USERNAME -e NEXTCLOUD_PASSWORD \
	ghcr.io/cbcoutinho/nextcloud-mcp-server:0.195.5 --transport stdio --enable-app deck
