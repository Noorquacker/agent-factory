#!/usr/bin/env bash
# Runs the Nextcloud MCP server (stdio) as one agent account.
#   scripts/nextcloud-mcp.sh <name>   uses .agents/<name>.env from `scripts/agent.sh new <name>`
# Credentials go in by variable name only (-e VAR), so they never appear in `ps`.
set -euo pipefail
cd "$(dirname "$0")/.."
name=${1:?usage: $0 <agent-name>}
set -a; source .env; source ".agents/$name.env"; set +a

export NEXTCLOUD_HOST="http://${BIND_IP}:${HTTP_PORT}"
exec docker run -i --rm \
	-e NEXTCLOUD_HOST -e NEXTCLOUD_USERNAME -e NEXTCLOUD_PASSWORD \
	ghcr.io/cbcoutinho/nextcloud-mcp-server:0.195.5 --transport stdio --enable-app deck
