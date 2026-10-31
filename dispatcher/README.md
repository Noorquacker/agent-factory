# Dispatcher

A small container that keeps Claude and the agents "always listening" to Nextcloud without
spending Claude usage while idle. It waits with plain HTTP and only runs headless Claude Code
(`claude -p`) when something happens.

Idle footprint: about 15 MiB RAM, near-zero CPU. The image is ~500 MB, mostly the Claude Code
binary and `gh`.

## What triggers what

| Event | Who acts | What happens |
|---|---|---|
| Message from an allowed user in the Talk room "Agent Factory" | Claude | 👀 reaction while working, then a reply (one long-running chat session, resumed every time) |
| Unassigned card in Incoming without the `proposed` label (and not the 📌 card) | a free pool agent | assigned + moved to In Progress, then the agent works it |
| New comment from an allowed user (or Claude) on an agent's card in Blocked on User / Review | that card's agent | card back to In Progress, agent resumes its session with the comment |
| Agent card stuck in In Progress after a restart | that card's agent | resumed with "your previous run was interrupted" |

Other people's messages and agents' status updates in the room never trigger a run; they're passed
to Claude as context with the next allowed message.

**Talk → card flow:** ask Claude in the chat for work. It asks clarifying questions, then creates a
card with the `proposed` label and asks you to confirm. Cards with `proposed` are never picked up.
When you confirm, Claude removes the label (or remove it yourself) and an agent starts within
`POLL_SECONDS`.

**Agent runs** must end with the card in **Review** or **Blocked on User**. If an agent stops while
the card is still In Progress, the dispatcher comments and moves it to Blocked on User. Each run's
final output is posted to the Talk room as that agent (that's the status update you see on your
phone). Agents are told to ask questions on the card before implementing anything unclear.

## Accounts and permissions

- **Claude** (`CLAUDE_APP_PASSWORD`): polls the room and board, runs the chat session. Its login
  password (`CLAUDE_PASSWORD`) is only used to create agents or reset their passwords, because
  Nextcloud's password confirmation rejects app passwords for that.
- **agent-1 … agent-N** (`MAX_AGENTS`, default 2): created automatically in the `agents` group.
  Each card sticks to the agent that first took it. An agent works one card at a time.
- Claude Code runs as the unprivileged `agent` user via `su-exec`, with a scrubbed environment
  (no Nextcloud passwords). The dispatcher runs as root so agents can't read its environment.
  Agents can read each other's MCP configs (same uid); they're the same trust level.
- Chat Claude may use only the Deck MCP tools, WebSearch, WebFetch and read-only `gh`
  (repo/pr/issue list, view, search) to find repos; anything that writes is a card for an agent. Card agents run with
  `--dangerously-skip-permissions`: the container is their sandbox (no Docker socket, no host
  mounts; just its volumes and the network).

## Code work

Agents clone the relevant repo with `gh` into `/home/agent/work/card-<id>`, work on
branch `agent/card-<id>` and open a PR. This needs `GH_TOKEN` in `.env`: a fine-grained token
from your GitHub account, with Contents (read/write) and Pull requests (read/write) on the repos agents
may touch. Without it, agents can still do non-code work. Protect `main` with a branch rule if you
want that enforced, not just requested in the prompt.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `CLAUDE_CODE_OAUTH_TOKEN` | (required) | from `claude setup-token`; uses your Claude subscription |
| `GH_TOKEN` | empty | GitHub token for agents (see above) |
| `MAX_AGENTS` | 2 | concurrent card agents (pool size) |

Fixed in `compose.agents.yml` / `dispatcher.py`: `ALLOWED_USERS` (= `OWNER`, default the admin user), `POLL_SECONDS` (30),
`AGENT_TIMEOUT_MINUTES` (60), `CHAT_TIMEOUT_MINUTES` (15), board and room names ("Agent Factory").

## State and recovery

Volumes: `dispatcher-state` (`/state/state.json`: agent app passwords, last chat message id,
per-card session ids) and `agent-home` (Claude Code sessions and agent workspaces).

Neither is backed up, on purpose: everything important lives in Nextcloud. With empty volumes
the dispatcher resets the agents' passwords, starts reading chat from "now" (no replays) and
treats existing comments as already seen. You lose only conversation memory (sessions) and
uncommitted work in agent workspaces. Restore = `.env` + `docker compose up -d`.

## Operating it

```sh
docker compose logs -f dispatcher          # what it's doing
docker compose restart dispatcher          # after editing .env
docker compose up -d --build dispatcher    # after editing dispatcher.py or prompts/
docker compose exec dispatcher su-exec agent claude --version
```

Prompts live in `prompts/` (`$name` placeholders, Python `string.Template`).
