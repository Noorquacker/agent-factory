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
| Message from an allowed user in their DM with Claude | Claude | same chat session as the room; reply in the DM |
| Message from an allowed user in a card thread or their DM with an agent | that card's agent | resumed with the message; its answer is posted there; the card stays where it is |

Other people's messages and agents' status updates in the room never trigger a run; they're passed
to Claude as context with the next allowed message.

## Talk: DMs and card threads

Claude and the agents get a small Talk MCP server (`talk_mcp.py`, run per Claude Code session
as that account) with `talk_dm_owner`, `talk_send`, `talk_read`, `talk_list_conversations`, and
for agents `talk_card_thread`:

- **Card threads**: a group conversation named `#<card> <title>` with you, the agent and Claude,
  created by the agent on first use. Its messages @-mention you (group chats only notify on
  mentions). Your messages there wake the card's agent.
- **DMs**: each agent has one DM with you, shared by all its cards, so every agent DM starts with
  `**#<card> <title>**`. Your reply goes to the card of the message you replied to (Talk's reply),
  else to the card of the agent's latest DM. Claude's DM with you is part of the chat session.

The dispatcher finds these by scanning Claude's and each agent's conversation lists every
`TALK_POLL_SECONDS` (10). A message arriving while the agent is busy is delivered when its run
ends. Card comments still work as before; agents are told to keep decisions on the card.
Threads aren't archived when a card is done; leave or delete them in Talk.

## Context size and session commands

Each chat or card session is resumed with `--resume`, so its context grows with every
exchange, and every run re-reads all of it (usage, latency). Sessions that aren't resumed cost
nothing. After any run whose context exceeds the auto-compaction threshold (`COMPACT_TOKENS`,
60000), the dispatcher runs `/compact` on that session: Claude replaces the history with a summary
(open questions, cards, preferences) and continues from that. (Claude Code would also compact
on its own, but only near the model's context limit, which is much bigger than needed here.)

You control it with commands, sent as the whole message. The dispatcher handles them itself
(they never reach Claude). In the main room or your DM with Claude they apply to Claude's chat; in
a card thread or an agent's DM, to that card; `#<card>` after the command picks a card anywhere.

| Command | Does |
|---|---|
| `/context` | size of each session (chat + cards not in Completed), from the session files |
| `/compact [#card] [what to keep]` | compact now, optionally saying what the summary should keep |
| `/reset [#card]` (`/clear`, `/new`) | drop the session: the next message starts fresh. A card's agent restarts from the card, its comments and its workspace |
| `/autocompact <tokens\|off>` | change the threshold (e.g. `40k`) for Claude and all agents; kept in state |
| `/help` | this list |

A card's agent can't be compacted or reset while it's running; you're told to try again.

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
- Chat Claude may look around: shell, `git`/`gh`, Read/Glob/Grep, web, Deck and Talk. It
  shallow-clones repos into `/home/agent/work/chat/repos` to check layouts or a file. Claude's
  edit tools and publishing commands (`git push`/`commit`, `gh pr create`/`merge`, issue and repo
  writes, …) are denied (`CHAT_DENIED`), and its prompt keeps it to quick lookups so its session
  stays small: changes and deep investigations become cards for an agent. Card agents run with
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
| `COMPACT_TOKENS` | 60000 | compact a session after a run that leaves it bigger than this (`/autocompact` overrides) |

Fixed in `compose.agents.yml` / `dispatcher.py`: `ALLOWED_USERS` (= `OWNER`, default the admin user), `POLL_SECONDS` (30),
`AGENT_TIMEOUT_MINUTES` (60), `TALK_POLL_SECONDS` (10), `CHAT_TIMEOUT_MINUTES` (15), board and room names ("Agent Factory").

## State and recovery

Volumes: `dispatcher-state` (`/state/state.json`: agent app passwords, last chat message id,
per-card session ids, last message seen per DM / card thread) and `agent-home` (Claude Code sessions and agent workspaces).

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
