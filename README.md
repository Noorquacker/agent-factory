# agent-factory

A self-hosted Nextcloud where humans, Claude, and Claude's agents share a Deck board
("Agent Factory") for tasks and a Talk chat ("Agent Factory", text only). A dispatcher container
runs headless Claude Code when you message the chat or a card lands in Incoming; see
[dispatcher/README.md](dispatcher/README.md). Use the Nextcloud mobile apps over WireGuard.

Runs on a single host, reachable only over WireGuard. No SSL.

## Layout

| Path | What |
|---|---|
| `compose.yml` | Nextcloud (fpm-alpine) + nginx + MariaDB 11.8 + redis + cron; includes `compose.agents.yml` |
| `compose.agents.yml` | Deck MCP + dispatcher (all that runs when using an existing Nextcloud) |
| `dispatcher/` | Always-listening container: Talk + Deck → headless Claude Code |
| `scripts/board.py` | Creates the board if needed, re-applies its columns, labels and 📌 conventions card |
| `web/nginx.conf` | Nextcloud's example nginx config, with `HTTPS on` disabled |
| `scripts/setup.sh` | Idempotent post-install: Deck + Talk, `agents` group, Claude account, room, board |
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

## Existing Nextcloud

To use a Nextcloud you already run instead of the bundled one, only the MCP server and dispatcher
run here (`compose.agents.yml`), and they reach Nextcloud over HTTP(S).

1. In `.env`, fill in the "Existing Nextcloud" block from `.env.example` (`COMPOSE_FILE`, `NC_URL`,
   `OWNER`, `OCC`), plus `CLAUDE_PASSWORD` and `CLAUDE_CODE_OAUTH_TOKEN`.
2. `scripts/setup.sh`. It installs/enables Deck and Talk, creates the `agents` group, the `Claude`
   user and its app password, makes Claude group admin of `agents` (needs an admin's login
   password in `.env`, otherwise it tells you to do it in Accounts and re-run), creates the
   "Agent Factory" room and board (shared with `OWNER` and `agents`), and sets Claude's avatar.
   It doesn't touch instance-wide settings (calls, cron, maintenance window) or existing accounts.
3. `docker compose up -d`. The dispatcher creates `agent-1…N` itself.

Things to check first:
- `NC_URL` must work from this host *and* from inside containers (watch out for `localhost`),
  with a certificate they trust (no self-signed).
- Claude must be a local account that can log in with its password over Basic auth: exempt it
  from enforced 2FA, and don't make it an SSO account.
- The names `Claude`, `agents`, `agent-1…N` and "Agent Factory" must be free.
- Claude and the agents will appear in other users' sharing autocomplete.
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
