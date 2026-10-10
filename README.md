# agent-factory

A self-hosted Nextcloud where humans, Claude, and Claude's agents share a Deck board
("Agent Factory") for tasks. Agents read and update cards through an MCP server.

Runs on a single host, reachable only over WireGuard. No SSL.

## Layout

| Path | What |
|---|---|
| `compose.yml` | Nextcloud (fpm-alpine) + nginx + MariaDB 11.8 + redis + cron |
| `web/nginx.conf` | Nextcloud's example nginx config, with `HTTPS on` disabled |
| `scripts/setup.sh` | Idempotent post-install: Deck, avatars, `agents` group, Claude account |
| `scripts/agent.sh` | Create/disable/delete/list agent accounts, as Claude |
| `scripts/nextcloud-mcp.sh` | Runs the MCP server (Deck tools only) as Claude or an agent |
| `.mcp.json` | Registers that MCP server for Claude Code in this directory |

## Setup

```sh
cp .env.example .env    # fill in passwords; BIND_IP must be the WireGuard address
docker compose up -d
scripts/setup.sh
```

## Accounts

- **Noorquacker**: admin.
- **Claude**: not an admin. Group admin of `agents` only, so it can manage agent accounts
  and nothing else.
- **agent-\<name\>**: normal users in `agents`, each with its own revocable app password.

```sh
scripts/agent.sh new <name>        # creates agent-<name>, saves creds to .agents/<name>.env
scripts/agent.sh disable|delete <name>
scripts/agent.sh list
```

## MCP

Uses [cbcoutinho/nextcloud-mcp-server](https://github.com/cbcoutinho/nextcloud-mcp-server)
(image pinned to 0.195.5) with `--enable-app deck`, which exposes 38 Deck tools.

```sh
scripts/nextcloud-mcp.sh claude    # as the Claude account (what .mcp.json uses)
scripts/nextcloud-mcp.sh <name>    # as agent-<name>
```

Subagents inside one Claude Code session share its MCP connection, and so its identity.
To give a separate long-running session its own identity, start it with an `--mcp-config`
that runs `nextcloud-mcp.sh <name>`.

## Secrets

`.env` and `.agents/` are gitignored. Agents only ever hold app passwords.
`agent.sh` uses Claude's login password because Nextcloud's password confirmation for
creating users rejects app passwords.
