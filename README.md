# agent-factory

A self-hosted Nextcloud where humans, Claude, and Claude's agents share a Deck board
("Agent Factory") for tasks and a Talk chat ("Agent Factory", text only). A dispatcher container
runs headless Claude Code when you message the chat or a card lands in Incoming. Agents can also
DM you or open a group chat per card, and your replies there reach them; see
[dispatcher/README.md](dispatcher/README.md). Use the Nextcloud mobile apps over WireGuard.

Runs on a single host, reachable only over WireGuard. No SSL.

## Layout

| Path | What |
|---|---|
| `compose.yml` | Nextcloud (fpm-alpine) + nginx + MariaDB 11.8 + redis + cron; includes `compose.agents.yml` |
| `compose.agents.yml` | Deck MCP + dispatcher (all that runs when using a remote Nextcloud) |
| `dispatcher/` | Always-listening container: Talk + Deck → headless Claude Code |
| `scripts/board.py` | Creates the board if needed, re-applies its columns, labels and 📌 conventions card |
| `web/nginx.conf` | Nextcloud's example nginx config, with `HTTPS on` disabled |
| `scripts/setup.sh` | Idempotent setup: checks/does the admin steps, then Claude's app password, room, board |
| `scripts/room.py` | Creates the Talk room as Claude and keeps `OWNER` and `agents` in it |
| `scripts/lib.sh` | Shared by the scripts: loads `.env`, finds Nextcloud (`NC_URL`) and `occ` |
| `scripts/agent.sh` | Create/disable/delete/list agent accounts, as Claude |
| `scripts/nextcloud-mcp.sh` | Runs the MCP server (Deck tools only) as Claude or an agent |
| `.mcp.json` | Registers that MCP server for Claude Code in this directory |

## Setup

```sh
cp .env.example .env    # fill in passwords; BIND_IP must be the WireGuard address
docker compose up -d
scripts/setup.sh        # first time only; a restored Nextcloud already has all of this
```

## Remote Nextcloud

To use a Nextcloud you already have (no admin login or occ access needed), only the MCP server
and dispatcher run on this machine (`compose.agents.yml`), talking to Nextcloud over HTTP(S) as
Claude and the agents.

1. In `.env`: the "Remote Nextcloud" block from `.env.example` (`COMPOSE_FILE`, `NC_URL`, `OWNER`),
   plus `CLAUDE_PASSWORD` (pick one) and `CLAUDE_CODE_OAUTH_TOKEN`.
2. An admin does this once in the web UI:
   - Apps: install and enable **Deck** and **Talk**.
   - Accounts → **+ New group**: `agents`
   - Accounts → **+ New account**: username `Claude`, password = `CLAUDE_PASSWORD`,
     **Group admin for**: `agents`. Not an admin, no other groups.
3. `scripts/setup.sh`. It checks step 2 and lists anything missing. Then, as Claude, it gets
   Claude's app password, sets its avatar, and creates the "Agent Factory" room and board
   (both shared with `OWNER` and `agents`).
4. `docker compose up -d`. The dispatcher creates `agent-1…N` itself (that's what the group
   admin right is for).

Things to check first:
- `NC_URL` must work from this host *and* from inside containers (watch out for `localhost`),
  with a certificate they trust (no self-signed).
- Claude logs in with its password over Basic auth: it must be a local account (not SSO), and
  excluded from enforced 2FA.
- The names `Claude`, `agents`, `agent-1…N` and "Agent Factory" must be free.
- If Talk restricts who can create conversations, or sharing is limited to users' own groups,
  Claude may not be able to create the room or share the board with you.
- Calls aren't disabled in the room (that's an instance-wide setting); the agents never call.
- `scripts/backup.sh` refuses to run in this mode: your instance's backups cover Nextcloud;
  keep a copy of `.env` and `.agents/`.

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

## Backups

`scripts/backup.sh` runs nightly at 02:30 Central (systemd timer, catches up after downtime).
It turns on maintenance mode for a few seconds, dumps MariaDB, copies Nextcloud's `config`,
`data`, `custom_apps` and `themes` out of the volume, adds `.env` and `.agents/`, then makes
an encrypted restic snapshot and prunes to 7 daily / 4 weekly / 6 monthly.

`RESTIC_REPOSITORY` and `RESTIC_PASSWORD` live in `.env`. **Keep a copy of `RESTIC_PASSWORD`
off this machine**: the backups can't be decrypted without it.

Install the timer (once):

```sh
sudo cp systemd/agent-factory-backup.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now agent-factory-backup.timer
```

Check on it: `systemctl list-timers agent-factory-backup.timer`,
`journalctl -u agent-factory-backup`, `restic snapshots` (with `.env` loaded).

### Restore

```sh
set -a; . ./.env; set +a          # or export RESTIC_REPOSITORY / RESTIC_PASSWORD by hand
restic restore latest --target /tmp/restore
# /tmp/restore has: nextcloud.sql  nextcloud/{config,data,custom_apps,themes}  env  agents/
```

On a fresh host: copy `env` to `.env` and `agents/` to `.agents/`, `docker compose up -d`, then
`occ maintenance:mode --on`. Copy `nextcloud/*` back into the `nextcloud_nextcloud` volume
(owned by uid 82, www-data), load `nextcloud.sql` into the `db` container with `mariadb`,
then `occ maintenance:mode --off` and `occ maintenance:data-fingerprint`.
