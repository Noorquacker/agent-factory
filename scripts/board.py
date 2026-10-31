#!/usr/bin/env python3
# Idempotently sets up the "Agent Factory" Deck board as Claude. If Claude can't see one, creates it
# and shares it with OWNER (can manage) and the agents group (can edit). Then applies the columns,
# labels and the pinned conventions card. Standard library only.
# Run via scripts/setup.sh, or: set -a; . ./.env; set +a; scripts/board.py
# Env: CLAUDE_APP_PASSWORD; NC_URL (default http://BIND_IP:HTTP_PORT); OWNER (default NEXTCLOUD_ADMIN_USER).
import json, os, base64, urllib.request
NC = (os.environ.get("NC_URL") or f"http://{os.environ['BIND_IP']}:{os.environ.get('HTTP_PORT', '80')}").rstrip("/")
OWNER = os.environ.get("OWNER") or os.environ["NEXTCLOUD_ADMIN_USER"]
BOARD_TITLE = "Agent Factory"
GROUP = os.environ.get("AGENTS_GROUP") or "agents"
COLUMNS = ["Incoming", "In Progress", "Blocked on User", "Review", "Completed"]
DECK = f"{NC}/index.php/apps/deck/api/v1.0"
AUTH = "Basic " + base64.b64encode(f"Claude:{os.environ['CLAUDE_APP_PASSWORD']}".encode()).decode()
def call(method, url, body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": AUTH, "OCS-APIRequest": "true", "Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        t = r.read(); return json.loads(t) if t else None

# Board: found by title, like the dispatcher does
boards = [b for b in call("GET", f"{DECK}/boards") if b["title"] == BOARD_TITLE and not b["deletedAt"] and not b["archived"]]
if boards:
    board_id = boards[0]["id"]
else:
    board_id = call("POST", f"{DECK}/boards", {"title": BOARD_TITLE, "color": "D97757"})["id"]
    for kind, who, manage in ((0, OWNER, True), (1, GROUP, False)):  # 0 = user, 1 = group
        call("POST", f"{DECK}/boards/{board_id}/acl", {"type": kind, "participant": who,
             "permissionEdit": True, "permissionShare": manage, "permissionManage": manage})
    # Deck gave Claude a demo board on its first visit (just now): trash it (purged after 5h).
    for b in call("GET", f"{DECK}/boards"):
        if b["owner"]["uid"] == "Claude" and not b["deletedAt"] and b["title"].startswith("Welcome to Nextcloud Deck"):
            call("DELETE", f"{DECK}/boards/{b['id']}")
    print(f"created board '{BOARD_TITLE}' ({board_id}), shared with {OWNER} and the {GROUP} group")
BASE = f"{DECK}/boards/{board_id}"
def api(method, path="", body=None):
    return call(method, BASE + path, body)

# Columns
stacks = {s["title"]: s for s in api("GET", "/stacks")}
if "Working On by Agent" in stacks:
    s = stacks.pop("Working On by Agent"); stacks["In Progress"] = s
for order, title in enumerate(COLUMNS):
    if title in stacks:
        api("PUT", f"/stacks/{stacks[title]['id']}", {"title": title, "order": order})
    else:
        stacks[title] = api("POST", "/stacks", {"title": title, "order": order})

# Labels
board = api("GET")
for l in board["labels"]:
    if l["title"] in ("Finished", "To review", "Action needed", "Later"):
        api("DELETE", f"/labels/{l['id']}")
have = {l["title"] for l in api("GET")["labels"]}
for title, color in [("proposed", "F1DB50"), ("urgent", "E9322D"), ("bug", "FF7A66"), ("feature", "317CCC"),
                     ("research", "9C5BC9"), ("chore", "8A8A8A")]:
    if title not in have: api("POST", "/labels", {"title": title, "color": color})

# Conventions card
DESC = """**Read this before touching any card. Do not move, edit, or delete this card.**

## Columns
- **Incoming**: new tasks. A card with nobody assigned and no `proposed` label is picked up
  automatically by an agent within a minute.
- **In Progress**: someone is actively working on it. The assignee is who.
- **Blocked on User**: needs a human decision, info, or access. Comment saying exactly what's needed.
- **Review**: work is done and waiting for a human to check it.
- **Completed**: only humans move cards here, after review.

## How cards get worked on
- The dispatcher hands each unassigned Incoming card to a free agent (`urgent` first, then top to
  bottom), assigns that agent, and moves the card to **In Progress**. Agents don't claim cards themselves.
- Cards Claude creates from the Talk chat get the `proposed` label and wait until {owner}
  approves (Claude removes the label, or remove it yourself).
- Commenting on a **Blocked on User** or **Review** card wakes its agent back up with your comment.
- Code tasks: clone the relevant GitHub repo, work on branch `agent/card-<id>`, open a PR.
  Never push to `main`.

## Questions are encouraged
Asking costs far less than building the wrong thing. Agents comment a plan (and any questions)
before implementing, and move the card to **Blocked on User** while they wait for an answer.

## While working
- Comment when you start, when you get blocked, and when you finish. Keep comments short.
- Blocked → move to **Blocked on User**, comment the exact question, stay assigned.
- Done → move to **Review**, comment a summary with links (PR, commit, file paths) and how to verify.
- Found follow-up work? Create a new card in **Incoming**. Don't grow the current one.

## Labels
`proposed` (waiting for approval, not picked up) · `urgent` (do first) · `bug` · `feature` · `research` · `chore`

## Don't
- Move cards to **Completed**, delete cards, or edit cards you're not assigned to (comments are fine).
- Rename columns or labels.
"""
DESC = DESC.replace("{owner}", OWNER)
TITLE = "📌 How to use this board"
incoming = api("GET", "/stacks")
incoming = next(s for s in incoming if s["title"] == "Incoming")
card = next((c for c in incoming.get("cards") or [] if c["title"] == TITLE), None)
if card is None:
    card = api("POST", f"/stacks/{incoming['id']}/cards", {"title": TITLE, "type": "plain", "order": -1, "description": DESC})
else:
    api("PUT", f"/stacks/{incoming['id']}/cards/{card['id']}", {"title": TITLE, "type": "plain", "order": -1, "description": DESC, "owner": card["owner"]["uid"] if isinstance(card["owner"], dict) else card["owner"]})
api("PUT", f"/stacks/{incoming['id']}/cards/{card['id']}/reorder", {"order": -1, "stackId": incoming["id"]})

# Report
b = api("GET")
print("labels:", [l["title"] for l in b["labels"]])
for s in sorted(api("GET", "/stacks"), key=lambda s: s["order"]):
    print(f"{s['order']}. {s['title']}: {[ (c['title'], c['order']) for c in s.get('cards') or []]}")
