"""Nextcloud Talk tools for Claude and the agents: a tiny stdio MCP server (Python stdlib only).

The dispatcher starts one per Claude Code run (via --mcp-config), as the run's own Nextcloud
account. It deliberately offers only what the conventions need, so the dispatcher can route
replies back:

- talk_dm_owner: one-to-one with OWNER. Agents' DMs start with "**#<card> <title>**", which is
  how the dispatcher knows which card a reply is about.
- talk_card_thread (agents only): a group conversation named "#<card> <title>" with OWNER and
  Claude. OWNER's messages there wake the card's agent.
- talk_send / talk_read / talk_list_conversations: any conversation this account is in.

Env: NC_URL, NC_USER, NC_PASSWORD, OWNER, MAIN_ROOM (token), and for agents CARD_ID, CARD_TITLE,
CARD_URL.
"""

import base64
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

NC = os.environ["NC_URL"].rstrip("/")
USER = os.environ["NC_USER"]
AUTH = "Basic " + base64.b64encode(f"{USER}:{os.environ['NC_PASSWORD']}".encode()).decode()
OWNER = os.environ["OWNER"]
MAIN_ROOM = os.environ.get("MAIN_ROOM", "")
CARD_ID = os.environ.get("CARD_ID", "")
CARD_TITLE = os.environ.get("CARD_TITLE", "")
CARD_URL = os.environ.get("CARD_URL", "")
SPREED = "/ocs/v2.php/apps/spreed/api"
ONE_TO_ONE, GROUP = 1, 2


def ocs(method, path, form=None, query=None):
    url = NC + SPREED + path + ("?" + urllib.parse.urlencode(query) if query else "")
    req = urllib.request.Request(url, method=method,
                                 data=urllib.parse.urlencode(form).encode() if form else None,
                                 headers={"Authorization": AUTH, "OCS-APIRequest": "true",
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw)["ocs"]["data"] if raw else None
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return []
        raise RuntimeError(f"Talk API {method} {path}: HTTP {e.code} {e.read()[:300]!r}") from None


def mention(user):
    return f'@"{user}"'


def card_header():
    return f"**#{CARD_ID} {CARD_TITLE}**" if CARD_ID else ""


def resolve(conversation):
    return MAIN_ROOM if conversation in ("main", "") else conversation


def post(token, message, reply_to=None):
    form = {"message": message[:32000]}
    if reply_to:
        form["replyTo"] = reply_to
    m = ocs("POST", f"/v1/chat/{token}", form)
    return f"sent (conversation {token}, message id {m['id']})"


def render(m):
    text = m.get("message") or ""
    for key, p in (m.get("messageParameters") or {}).items():
        if isinstance(p, dict):
            text = text.replace("{" + key + "}", "@" + p.get("name", key) if p.get("type") == "user" else p.get("name", key))
    parent = m.get("parent")
    quote = f' (replying to #{parent["id"]})' if isinstance(parent, dict) and parent.get("id") else ""
    return f'#{m["id"]} {m.get("actorDisplayName") or m["actorId"]}{quote}: {text}'


# ---------------------------------------------------------------- tools


def talk_list_conversations():
    rooms = ocs("GET", "/v4/room")
    lines = []
    for r in rooms:
        kind = {1: "DM", 2: "group", 3: "public"}.get(r["type"], str(r["type"]))
        last = r.get("lastMessage") if isinstance(r.get("lastMessage"), dict) else {}
        main = " (main room)" if r["token"] == MAIN_ROOM else ""
        lines.append(f'{r["token"]}  [{kind}] {r["displayName"]}{main}  unread={r.get("unreadMessages", 0)}'
                     + (f'  last: {last.get("actorDisplayName", "")}: {(last.get("message") or "")[:80]!r}' if last else ""))
    return "\n".join(lines) or "(no conversations)"


def talk_read(conversation, limit=20):
    token = resolve(conversation)
    msgs = ocs("GET", f"/v1/chat/{token}", query={"lookIntoFuture": 0, "limit": min(int(limit), 100),
                                                  "setReadMarker": 0}) or []
    msgs = [m for m in msgs if m.get("messageType") == "comment"]
    return "\n\n".join(render(m) for m in reversed(msgs)) or "(no messages)"


def talk_send(conversation, message, reply_to=None):
    return post(resolve(conversation), message, reply_to)


def owner_dm():
    return ocs("POST", "/v4/room", {"roomType": ONE_TO_ONE, "invite": OWNER})["token"]


def talk_dm_owner(message):
    header = card_header()
    return post(owner_dm(), f"{header}\n\n{message}" if header else message)


def talk_card_thread(message, notify_owner=True):
    if not CARD_ID:
        raise RuntimeError("only card agents have a card thread")
    prefix = f"#{CARD_ID}"
    room = next((r for r in ocs("GET", "/v4/room") if r["type"] in (GROUP, 3)
                 and (r["displayName"] == prefix or r["displayName"].startswith(prefix + " "))), None)
    created = room is None
    if created:
        room = ocs("POST", "/v4/room", {"roomType": GROUP, "roomName": f"{prefix} {CARD_TITLE}"[:200]})
        token = room["token"]
        ocs("PUT", f"/v4/room/{token}/description",
            {"description": f"Thread for Deck card #{CARD_ID}: {CARD_URL}\n{OWNER}'s messages here go to {USER}."})
        for who in (OWNER, "Claude"):
            if who != USER:
                ocs("POST", f"/v4/room/{token}/participants", {"newParticipant": who, "source": "users"})
        for p in ocs("GET", f"/v4/room/{token}/participants"):
            if p["actorType"] == "users" and p["actorId"] == OWNER:
                ocs("POST", f"/v4/room/{token}/moderators", {"attendeeId": p["attendeeId"]})
    token = room["token"]
    # Group conversations only notify on mentions by default.
    text = f"{mention(OWNER)} {message}" if notify_owner else message
    return ("created the thread; " if created else "") + post(token, text)


TOOLS = {
    "talk_list_conversations": (talk_list_conversations,
        "List the Talk conversations you're in (token, type, name, unread count, last message).", {}),
    "talk_read": (talk_read, "Read recent messages of a conversation (oldest first).", {
        "conversation": {"type": "string", "description": 'conversation token, or "main" for the main room'},
        "limit": {"type": "integer", "description": "how many recent messages (max 100)", "default": 20}}),
    "talk_send": (talk_send, "Post a message in a conversation you're in.", {
        "conversation": {"type": "string", "description": 'conversation token, or "main" for the main room'},
        "message": {"type": "string", "description": "Markdown text. Mention someone with @\"userid\"."},
        "reply_to": {"type": "integer", "description": "optional message id to reply to"}}),
    "talk_dm_owner": (talk_dm_owner, f"Send {OWNER} a direct message (creates the DM if needed)."
                      + (" It's prefixed with your card's number and title automatically." if CARD_ID else ""), {
        "message": {"type": "string", "description": "Markdown text"}}),
}
if CARD_ID:
    TOOLS["talk_card_thread"] = (talk_card_thread,
        f'Post in the group conversation for your card ("#{CARD_ID} ..."), creating it with {OWNER} and '
        f"Claude on first use. {OWNER}'s replies there wake you up.", {
            "message": {"type": "string", "description": "Markdown text"},
            "notify_owner": {"type": "boolean", "default": True,
                             "description": f"mention {OWNER} so their phone notifies them (group chats only notify on mentions)"}})

REQUIRED = {"talk_read": ["conversation"], "talk_send": ["conversation", "message"],
            "talk_dm_owner": ["message"], "talk_card_thread": ["message"]}


# ---------------------------------------------------------------- MCP over stdio (JSON-RPC, one message per line)


def handle(msg):
    method, params = msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "talk", "version": "1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": name, "description": desc,
                           "inputSchema": {"type": "object", "properties": props,
                                           "required": REQUIRED.get(name, [])}}
                          for name, (_, desc, props) in TOOLS.items()]}
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
        try:
            text = TOOLS[name][0](**(params.get("arguments") or {}))
            return {"content": [{"type": "text", "text": text}]}
        except Exception as e:
            return {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}
    raise LookupError(method)


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        if "id" not in msg:  # notification
            continue
        try:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg)}
        except LookupError:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "method not found"}}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
