# Claude + Agent + Human Nextcloud Server

A self-hosted Nextcloud for managing tasks between humans, Claude, and agents
(inspired by a friend using a Trello MCP server for the same thing).

Host: this PC, reachable only over WireGuard (wg0, 192.168.11.103). No SSL.
Secrets live in `.env` (gitignored) — never in this file or git.

## Task 1 — Nextcloud setup

- [ ] compose.yml: nextcloud:stable-fpm-alpine, nginx:stable-alpine, mariadb:11.8
      (Nextcloud's recommended version), redis:alpine, plus a cron container
- [ ] Bind only to the WireGuard IP (eno1 has a public IP; Docker bypasses ufw)
- [ ] Admin account `Noorquacker` (noorquacker@nqind.com), password from `.env`,
      avatar from github.com/Noorquacker.png
- [ ] `Claude` account: NOT a full admin. Group admin of the `agents` group only,
      so it can create, disable, and delete agent accounts
- [ ] Agent accounts: normal users in `agents`, each with its own revocable app password
- [ ] Install Deck

## Task 2 — Nextcloud MCP

- [ ] Evaluate existing community Nextcloud MCP servers (Deck support?) before writing our own
- [ ] Minimal tool surface: list boards, read/create/move cards, comment, assign
- [ ] Authenticate as the calling agent's own account + app password, never as admin

## Later / maybe

- [ ] Backups of the db + nextcloud volumes (this PC gets unplugged, has had theft)
- [ ] Nextcloud Talk room for agent status updates (bots via webhooks)
