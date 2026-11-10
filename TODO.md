# Claude + Agent + Human Nextcloud Server

A self-hosted Nextcloud for managing tasks between humans, Claude, and agents
(inspired by a friend using a Trello MCP server for the same thing).

Host: this PC, reachable only over WireGuard (wg0, 192.168.11.103). No SSL.
Secrets live in `.env` (gitignored) — never in this file or git.

## Task 1 — Nextcloud setup ✅ (2026-10-09, Nextcloud 34.0.4)

- [x] compose.yml: nextcloud:stable-fpm-alpine, nginx:stable-alpine, mariadb:11.8
      (Nextcloud's recommended version), redis:alpine, plus a cron container
- [x] Bind only to the WireGuard IP (eno1 has a public IP; Docker bypasses ufw)
- [x] Admin account `Noorquacker` (noorquacker@nqind.com), password from `.env`,
      avatar from github.com/Noorquacker.png
- [x] `Claude` account: NOT a full admin. Group admin of the `agents` group only
- [x] Agent accounts: normal users in `agents`, each with its own app password
      (`scripts/agent.sh new|disable|delete|list <name>` → user `agent-<name>`)
- [x] Install Deck (1.18.5)

Rebuild from scratch: create `.env` (see keys below), `docker compose up -d`, `scripts/setup.sh`.
`.env` keys: BIND_IP, HTTP_PORT, NEXTCLOUD_ADMIN_{USER,PASSWORD,EMAIL}, CLAUDE_PASSWORD,
MYSQL_{DATABASE,USER,PASSWORD}, MARIADB_ROOT_PASSWORD, CLAUDE_APP_PASSWORD (setup.sh adds it).

Gotcha: creating users needs Nextcloud "password confirmation", which app passwords can't
satisfy, so `agent.sh` uses Claude's login password. Everything else should use
`CLAUDE_APP_PASSWORD` or the agent's own app password.

## Task 2 — Nextcloud MCP ✅ trial passed (2026-10-09)

- [x] Evaluate existing servers → cbcoutinho/nextcloud-mcp-server (AGPL), image pinned to
      0.195.5 (2026-09-27). `--enable-app deck` limits it to 38 Deck tools (90+ otherwise).
      Note: the image entrypoint already includes `run`; don't pass it again.
- [x] Trial with `agent-mcptest` via `.mcp.json` → `scripts/nextcloud-mcp.sh mcptest`:
      list boards, create card, comment, move between stacks, delete all OK. ~12s startup.
- [x] Authenticates as the agent's own account + app password, never as admin
- [x] Board is "Agent Factory" (id 3): Incoming / In Progress / Blocked on User / Review / Completed.
      Labels: urgent, bug, feature, research, chore. Claude has "Can manage" on it.
- [x] Main Claude Code session uses the Claude account (`.mcp.json` → `nextcloud-mcp.sh claude`).
      Subagents inside one session share its MCP connection → same identity.
      Separate long-running sessions get their own via `claude --mcp-config` per agent.
- [x] agent.sh trashes the auto-created "Welcome to Nextcloud Deck!" board (Deck purges trash after 5h)
- [x] Conventions card "📌 How to use this board" at top of Incoming (`scripts/board.py`).
      Deck has no real pinning; order -1 keeps it on top, and the card asks agents not to move it.
- [x] Pushed to github.com/Noorquacker/agent-factory (private); history scanned clean of .env/.agents secrets

## Task 3 — Talk + always-listening dispatcher (started 2026-10-10)

Requirements (from Noorquacker):
- Talk for text only, calls disabled. Group chat "Agent Factory" with Noorquacker + Claude (+ agents).
- No new systemd services: a small alpine container in compose.yml. Disaster restore must be
  just `.env` + `docker compose up -d` (dispatcher must rebuild its state from Nextcloud).
- Only Noorquacker can instruct agents (others may get read-only later). Uses the same Claude login.
- Don't call Claude unless something happens.
- Cards in Incoming: an agent picks them up automatically and assigns itself.
- Talk: Claude replies; it may create a card, but must ask for confirmation before work starts
  (card gets a `proposed` label, which blocks pickup until removed).
- Agents work in whichever repo fits the task: clone from GitHub → branch → PR.

Plan:
- [x] Install Talk (spreed 24.0.5), calls off (spreed start_calls=3), room "Agent Factory"
      (token rarchp39): Noorquacker owner, Claude moderator, agents group member
- [x] MCP server as compose service `mcp` (http://mcp:8000/mcp, not published),
      MCP_DEPLOYMENT_MODE=multi_user_basic: each request's Basic auth picks the account.
      LOG_LEVEL=WARNING is required: at INFO it logs 50 chars of every Authorization header.
- [x] `dispatcher/`: alpine + python (stdlib only) + Claude Code + git + gh — built, running.
      Tested without a Claude token: chat reply + 👀, card pickup → In Progress → Blocked,
      comment wake-up, restart (no replays), wiped volumes (agents re-credentialed).
      - long-polls the Talk room as Claude; reacts 👀, runs `claude -p --resume` (one chat session)
      - polls the board every ~30s; claims unassigned non-`proposed` Incoming cards for a pool
        agent (agent-1..N), moves to In Progress, runs a headless agent per card
      - resumes a card's agent when Noorquacker comments on its Blocked/Review card
      - the agent's final output is posted to the Talk room as that agent
      - agent processes run as a separate uid from the dispatcher (can't read its env)
- [ ] User: `claude setup-token` → CLAUDE_CODE_OAUTH_TOKEN in .env; GitHub token → GH_TOKEN
- [x] Documented: dispatcher/README.md, README.md
- [x] Questions encouraged in both prompts + board conventions (Noorquacker wants to be hands-on)
- [x] CLAUDE_CODE_OAUTH_TOKEN works in the container; chat may run read-only `gh`
- [ ] GH_TOKEN: fine-grained GitHub token still to do (2026-10-10).
      Once set: put it in .env, `docker compose restart dispatcher`, then test
      card → PR end to end.

## Later / maybe

- [x] Backups: `scripts/backup.sh` (restic; DB dump + config/data/custom_apps/themes + .env + .agents)
      + `systemd/agent-factory-backup.{service,timer}` (02:30 Central, Persistent). Restore tested.
      Currently a LOCAL repo (~/.local/share/agent-factory-restic) — doesn't survive theft.
- [ ] Install the timer (needs sudo; see README "Backups")
- [ ] Put RESTIC_PASSWORD in a password manager
- [ ] OneDrive backups via rclone:
      `ssh -L 53682:localhost:53682 noorquacker@192.168.11.103`, `rclone config` → remote `onedrive`,
      set RESTIC_REPOSITORY=rclone:onedrive:Backups/agent-factory in .env,
      run scripts/backup.sh once (auto-inits), then `restic check`.
      Optionally carry history over: `restic copy --from-repo ~/.local/share/agent-factory-restic`.
- [x] Talk for agents (2026-11-10): DMs + per-card group threads (`dispatcher/talk_mcp.py`),
      replies routed back to the card's agent; sessions /compact past COMPACT_TOKENS.
