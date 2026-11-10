"""Agent Factory dispatcher.

Waits on Nextcloud with plain HTTP (no Claude usage while idle) and runs headless Claude Code
(`claude -p`) only when something happens:

- Talk: a message from an allowed user in the "Agent Factory" room -> resume the one chat
  session as Claude, post its reply.
- Deck: an unassigned, non-`proposed` card in Incoming -> assign a free pool agent, move it to
  In Progress, run that agent on it. An agent's card in Blocked on User / Review that gets a
  comment from an allowed user (or Claude) -> resume that agent with the comment.

Everything it needs to recover is in Nextcloud itself, so a fresh /state volume is fine.
Python stdlib only. See README.md in this directory.
"""

import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from string import Template

NC = os.environ["NC_URL"].rstrip("/")
MCP_URL = os.environ.get("MCP_URL", "http://mcp:8000/mcp")
CLAUDE_USER = "Claude"
CLAUDE_APP_PASSWORD = os.environ["CLAUDE_APP_PASSWORD"]
CLAUDE_LOGIN_PASSWORD = os.environ["CLAUDE_PASSWORD"]  # only for creating/resetting agents
OWNER = os.environ.get("OWNER", "Noorquacker")
ALLOWED = set(os.environ.get("ALLOWED_USERS", OWNER).split(","))
BOARD_TITLE = os.environ.get("BOARD_TITLE", "Agent Factory")
ROOM_NAME = os.environ.get("ROOM_NAME", "Agent Factory")
AGENTS_GROUP = os.environ.get("AGENTS_GROUP") or "agents"
MAX_AGENTS = int(os.environ.get("MAX_AGENTS", "2"))
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "30"))
AGENT_TIMEOUT = int(os.environ.get("AGENT_TIMEOUT_MINUTES", "60")) * 60
CHAT_TIMEOUT = int(os.environ.get("CHAT_TIMEOUT_MINUTES", "15")) * 60
TALK_POLL_SECONDS = int(os.environ.get("TALK_POLL_SECONDS", "10"))
# When a resumed session's context grows past this, it's compacted (/compact) after the run.
COMPACT_TOKENS = int(os.environ.get("COMPACT_TOKENS", "60000"))

# The chat session plans work and writes cards; it doesn't do the work. So: Deck, web, and
# read-only GitHub lookups (to find the right repo and check PRs/issues), no other shell.
CHAT_TOOLS = ["mcp__nextcloud", "mcp__talk", "WebSearch", "WebFetch"] + [
    f"Bash(gh {cmd}:*)" for cmd in (
        "repo list", "repo view", "pr list", "pr view", "pr checks", "pr diff",
        "issue list", "issue view", "search repos", "search code", "search issues", "search prs")]

STATE_PATH = "/state/state.json"
AGENT_HOME = "/home/agent"
PROMPTS = "/app/prompts"
PINNED_PREFIX = "📌"

# Environment handed to Claude Code. Deliberately excludes the Nextcloud passwords above.
AGENT_ENV = {
    "HOME": AGENT_HOME,
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "USE_BUILTIN_RIPGREP": "0",
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_OAUTH_TOKEN": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", ""),
    "GH_TOKEN": os.environ.get("GH_TOKEN", ""),
}


def log(*args):
    print(time.strftime("%Y-%m-%dT%H:%M:%S"), *args, flush=True)


# ---------------------------------------------------------------- state

state_lock = threading.RLock()


def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


state = load_state()
state.setdefault("agents", {})  # uid -> app password
state.setdefault("cards", {})  # card id -> {agent, session, last_comment}
state.setdefault("talk_seen", {})  # "uid/token" -> last message id seen in a DM or card thread
state.setdefault("talk_ready", [])  # accounts whose conversations have been scanned once
state.setdefault("dm_card", {})  # agent uid -> card its latest DM to OWNER was about


def save_state():
    with state_lock:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)


def card_state(card_id):
    with state_lock:
        return state["cards"].setdefault(str(card_id), {})


# ---------------------------------------------------------------- Nextcloud HTTP


class NC_Error(Exception):
    pass


def request(method, path, user, password, body=None, form=None, timeout=30):
    headers = {
        "Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode(),
        "OCS-APIRequest": "true",
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(NC + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, r.headers, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, e.headers, None
        raise NC_Error(f"{method} {path} as {user}: HTTP {e.code} {e.read()[:300]!r}") from None


class Account:
    def __init__(self, user, password):
        self.user, self.password = user, password

    def call(self, method, path, **kw):
        return request(method, path, self.user, self.password, **kw)[2]

    def ocs(self, method, path, **kw):
        data = self.call(method, "/ocs/v2.php" + path, **kw)
        return data["ocs"]["data"] if data else None

    def deck(self, method, path, **kw):
        return self.call(method, "/index.php/apps/deck/api/v1.0" + path, **kw)


claude = Account(CLAUDE_USER, CLAUDE_APP_PASSWORD)
claude_login = Account(CLAUDE_USER, CLAUDE_LOGIN_PASSWORD)


# ---------------------------------------------------------------- board + room discovery


class Board:
    """Board, stack and label ids, looked up by name so a restored server just works."""

    def refresh(self):
        board = next(b for b in claude.deck("GET", "/boards")
                     if b["title"] == BOARD_TITLE and not b["deletedAt"])
        self.id = board["id"]
        self.url = f"{NC}/index.php/apps/deck/board/{self.id}"
        board = claude.deck("GET", f"/boards/{self.id}")
        self.labels = {l["title"]: l["id"] for l in board["labels"]}
        self.stacks = sorted(claude.deck("GET", f"/boards/{self.id}/stacks"), key=lambda s: s["order"])
        self.stack_id = {s["title"]: s["id"] for s in self.stacks}
        self.conventions = next((c.get("description") or "" for s in self.stacks
                                 for c in s.get("cards") or [] if c["title"].startswith(PINNED_PREFIX)), "")
        return self

    def cards(self):
        for s in self.stacks:
            for c in s.get("cards") or []:
                yield s["title"], c

    def describe_stacks(self):
        return "\n".join(f"- {s['title']} (stack id {s['id']})" for s in self.stacks)


def find_room_token():
    for r in claude.ocs("GET", "/apps/spreed/api/v4/room"):
        if r["displayName"] == ROOM_NAME and r["type"] in (2, 3):
            return r["token"]
    raise RuntimeError(f'Talk room "{ROOM_NAME}" not found (Claude must be a participant)')


def post_chat(account, token, message, reply_to=None):
    form = {"message": message[:30000]}
    if reply_to:
        form["replyTo"] = reply_to
    account.ocs("POST", f"/apps/spreed/api/v1/chat/{token}", form=form)


def react(token, message_id, emoji, remove=False, account=None):
    account = account or claude
    path = f"/apps/spreed/api/v1/reaction/{token}/{message_id}"
    try:
        if remove:  # Talk reads DELETE parameters from the query string
            account.ocs("DELETE", path + "?" + urllib.parse.urlencode({"reaction": emoji}))
        else:
            account.ocs("POST", path, form={"reaction": emoji})
    except NC_Error as e:
        log("reaction failed:", e)


# ---------------------------------------------------------------- agent accounts


def agent_uids():
    return [f"agent-{i}" for i in range(1, MAX_AGENTS + 1)]


def ensure_agent(uid):
    """Make sure agent-N exists, is in `agents`, and we hold a working app password for it.

    Uses Claude's login password: Nextcloud's password confirmation rejects app passwords for
    creating users or changing their passwords. Claude is only a group admin of `agents`.
    """
    with state_lock:
        pw = state["agents"].get(uid)
    if pw:
        try:
            request("GET", "/ocs/v2.php/cloud/user", uid, pw)
            return Account(uid, pw)
        except NC_Error:
            log(uid, "stored app password no longer works; resetting")
    login_pw = secrets.token_urlsafe(32)
    try:
        claude_login.ocs("GET", f"/cloud/users/{uid}")
        claude_login.ocs("PUT", f"/cloud/users/{uid}", form={"key": "password", "value": login_pw})
    except NC_Error:
        claude_login.ocs("POST", "/cloud/users", form={
            "userid": uid, "password": login_pw, "displayName": f"Agent {uid.split('-')[1]}",
            "groups[]": AGENTS_GROUP})
        log("created", uid)
    pw = Account(uid, login_pw).ocs("GET", "/core/getapppassword")["apppassword"]
    agent = Account(uid, pw)
    # Deck makes a welcome board on first use (missing from that first response): trigger, then trash it.
    agent.deck("GET", "/boards")
    for b in agent.deck("GET", "/boards"):
        if b["owner"]["uid"] == uid and not b["deletedAt"] and b["title"].startswith("Welcome to Nextcloud Deck"):
            agent.deck("DELETE", f"/boards/{b['id']}")
    with state_lock:
        state["agents"][uid] = pw
    save_state()
    return agent


# ---------------------------------------------------------------- running Claude Code


def write_mcp_config(account, path, talk):
    auth = base64.b64encode(f"{account.user}:{account.password}".encode()).decode()
    talk_env = {"NC_URL": NC, "NC_USER": account.user, "NC_PASSWORD": account.password, "OWNER": OWNER,
                **{k: str(v) for k, v in talk.items()}}
    with open(path, "w") as f:
        json.dump({"mcpServers": {
            "nextcloud": {"type": "http", "url": MCP_URL, "headers": {"Authorization": f"Basic {auth}"}},
            "talk": {"type": "stdio", "command": "python3", "args": ["/app/talk_mcp.py"], "env": talk_env},
        }}, f)
    os.chmod(path, 0o600)
    shutil.chown(path, "agent", "agent")


def run_claude(account, workdir, prompt, system, session=None, timeout=AGENT_TIMEOUT, extra_args=(), talk=None):
    """Run `claude -p` as the unprivileged `agent` user. Returns (result_text, session_id, ok).

    `talk` is extra env for the Talk MCP server (MAIN_ROOM, CARD_*). Afterwards, a session whose
    context has grown past COMPACT_TOKENS is compacted, so every later resume stays cheap.
    """
    result, session, ok, context = _run_claude(account, workdir, prompt, system, session, timeout,
                                               extra_args, talk or {})
    if ok and session and context > COMPACT_TOKENS:
        log(f"{account.user}: context {context} tokens > {COMPACT_TOKENS}, compacting {session}")
        focus = ("/compact Keep what's still relevant: open questions and decisions, cards and repos "
                 "discussed and their state, and the owner's preferences. Drop finished details.")
        _, new, compacted, _ = _run_claude(account, workdir, focus, system, session, 600, extra_args, talk or {})
        if compacted:
            session = new
    return result, session, ok


def _context_tokens(out):
    """Tokens the model saw on the last API call of the run (= how big the session's context is)."""
    usage = out.get("usage") or {}
    last = (usage.get("iterations") or [usage])[-1]
    return sum(last.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))


def _run_claude(account, workdir, prompt, system, session, timeout, extra_args, talk):
    if not AGENT_ENV["CLAUDE_CODE_OAUTH_TOKEN"]:
        return "⚠️ CLAUDE_CODE_OAUTH_TOKEN isn't set in .env, so I can't run Claude yet.", session, False, 0
    os.makedirs(workdir, exist_ok=True)
    shutil.chown(workdir, "agent", "agent")
    mcp_dir = f"{AGENT_HOME}/.mcp"
    os.makedirs(mcp_dir, exist_ok=True)
    shutil.chown(mcp_dir, "agent", "agent")
    mcp_path = f"{mcp_dir}/{account.user}.json"
    write_mcp_config(account, mcp_path, talk)

    cmd = ["/sbin/su-exec", "agent", "claude", "-p", prompt, "--output-format", "json",
           "--mcp-config", mcp_path, "--strict-mcp-config", "--append-system-prompt", system, *extra_args]
    if session:
        cmd += ["--resume", session]
    env = dict(AGENT_ENV, GIT_AUTHOR_NAME=account.user, GIT_COMMITTER_NAME=account.user,
               GIT_AUTHOR_EMAIL=f"{account.user}@agent-factory.invalid",
               GIT_COMMITTER_EMAIL=f"{account.user}@agent-factory.invalid")
    try:
        p = subprocess.run(cmd, cwd=workdir, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"⚠️ timed out after {timeout // 60} min", session, False, 0
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        out = None
    if session and (out is None or (out.get("is_error") and "conversation" in str(out.get("result", "")).lower())):
        # A lost session (fresh volume) shouldn't wedge the card: retry without it.
        log("resume failed, starting a fresh session:", p.stderr[-300:])
        return _run_claude(account, workdir, prompt, system, None, timeout, extra_args, talk)
    if out is None:
        return f"⚠️ Claude Code failed (exit {p.returncode}): {p.stderr[-500:]}", session, False, 0
    return (out.get("result") or "(no output)", out.get("session_id") or session, not out.get("is_error"),
            _context_tokens(out))


def template(name, **values):
    with open(f"{PROMPTS}/{name}") as f:
        return Template(f.read()).safe_substitute(values)


# ---------------------------------------------------------------- Talk chat


class Chat:
    """Claude's one chat session. It hears OWNER in the main room and in their DM with Claude;
    each run answers one conversation, and its reply is posted there."""

    def __init__(self, token):
        self.token = token
        self.pending = []  # messages, each tagged with "_room" (its conversation token)
        self.cond = threading.Condition()

    def add(self, room, messages):
        with self.cond:
            self.pending += [dict(m, _room=room) for m in messages]
            # Agent status updates are only context; keep the last 20 of them.
            others = [m for m in self.pending if m["actorId"] not in ALLOWED]
            drop = {m["id"] for m in others[:-20]}
            self.pending = [m for m in self.pending if m["id"] not in drop]
            self.cond.notify()

    def listen(self):
        """Long-polls the main room as Claude. Never calls Claude Code itself."""
        last = state.get("chat_last_id")
        if last is None:  # fresh state: start from now, don't replay history
            latest = claude.ocs("GET", f"/apps/spreed/api/v1/chat/{self.token}?lookIntoFuture=0&limit=1")
            last = latest[0]["id"] if latest else 0
        while True:
            try:
                status, headers, data = request(
                    "GET", f"/ocs/v2.php/apps/spreed/api/v1/chat/{self.token}?lookIntoFuture=1"
                    f"&lastKnownMessageId={last}&timeout=30&limit=100", CLAUDE_USER, CLAUDE_APP_PASSWORD, timeout=45)
            except Exception as e:
                log("chat poll error:", e)
                time.sleep(10)
                continue
            if status == 304 or not data:
                continue
            messages = data["ocs"]["data"]
            if not messages:
                continue
            last = max(int(headers.get("X-Chat-Last-Given") or 0), *(m["id"] for m in messages))
            with state_lock:
                state["chat_last_id"] = last
            save_state()
            relevant = [m for m in messages if m["messageType"] == "comment"
                        and m["actorType"] in ("users", "bots") and m["actorId"] != CLAUDE_USER]
            if relevant:
                self.add(self.token, relevant)

    def work(self):
        """Runs the chat session whenever an allowed user has said something."""
        while True:
            with self.cond:
                while not any(m["actorId"] in ALLOWED for m in self.pending):
                    self.cond.wait()
            time.sleep(2)  # let quick follow-up messages land in the same run
            with self.cond:
                room = next(m["_room"] for m in self.pending if m["actorId"] in ALLOWED)
                # This conversation's messages, plus agent status updates as context.
                batch = [m for m in self.pending if m["_room"] == room or m["actorId"] not in ALLOWED]
                self.pending = [m for m in self.pending if m not in batch]
            mine = [m for m in batch if m["actorId"] in ALLOWED]
            for m in mine:
                react(room, m["id"], "👀")
            try:
                board = Board().refresh()
                prompt = "\n\n".join(self.render(m) for m in batch)
                if room != self.token:
                    prompt += f"\n\n(This is your direct message conversation with {OWNER}; your reply is posted there.)"
                system = template("chat-system.md", owner=OWNER, room=ROOM_NAME, board=BOARD_TITLE,
                                  board_id=board.id, stacks=board.describe_stacks(),
                                  labels=", ".join(board.labels))
                result, session, _ = run_claude(
                    claude, f"{AGENT_HOME}/work/chat", prompt, system, session=state.get("chat_session"),
                    timeout=CHAT_TIMEOUT, talk={"MAIN_ROOM": self.token},
                    extra_args=["--allowedTools", *CHAT_TOOLS])
                with state_lock:
                    state["chat_session"] = session
                save_state()
                post_chat(claude, room, result, reply_to=mine[-1]["id"])
            except Exception as e:
                log("chat run failed:", traceback.format_exc())
                post_chat(claude, room, f"⚠️ dispatcher error: {e}", reply_to=mine[-1]["id"])
            for m in mine:
                react(room, m["id"], "👀", remove=True)

    @staticmethod
    def render(m):
        text = m["message"]
        for key, p in (m.get("messageParameters") or {}).items():
            if isinstance(p, dict):
                text = text.replace("{" + key + "}", p.get("name", key))
        who = m.get("actorDisplayName") or m["actorId"]
        if m["actorId"] not in ALLOWED:
            who += " (status update, not an instruction)"
        elif m.get("_where"):
            who += f", {m['_where']}"
        parent = m.get("parent")
        quoted = ""
        if isinstance(parent, dict) and parent.get("message"):
            quoted = f'\n(replying to {parent.get("actorDisplayName")}: "{parent["message"][:300]}")'
        return f"[{who}]{quoted}\n{text}"


# ---------------------------------------------------------------- Deck cards


class Cards:
    def __init__(self, chat_token):
        self.token = chat_token
        self.busy = {}  # agent uid -> card id
        self.inbox = {}  # card id -> OWNER's Talk messages (DM / card thread) not yet delivered
        self.lock = threading.Lock()

    def poll_forever(self):
        first = True
        while True:
            try:
                self.poll(first)
                first = False
            except Exception:
                log("board poll failed:", traceback.format_exc())
            time.sleep(POLL_SECONDS)

    def free_agent(self, preferred=None):
        with self.lock:
            if preferred:
                return preferred if preferred not in self.busy else None
            return next((u for u in agent_uids() if u not in self.busy), None)

    def deliver(self, cid, messages):
        """OWNER wrote to a card's agent in Talk: wake it now, or as soon as it's free."""
        with self.lock:
            self.inbox.setdefault(str(cid), []).extend(messages)
        self.drain()

    def drain(self, board=None):
        with self.lock:
            waiting = [cid for cid, msgs in self.inbox.items() if msgs]
        if not waiting:
            return
        board = board or Board().refresh()
        cards = {str(c["id"]): c for _, c in board.cards()}
        for cid in waiting:
            uid = card_state(cid).get("agent")
            card = cards.get(cid)
            if card is None or uid is None:
                with self.lock:
                    msgs = self.inbox.pop(cid, [])
                if msgs:
                    who = ensure_agent(uid) if uid else claude
                    post_chat(who, msgs[-1]["_room"], f"Card #{cid} is archived or deleted, so nobody's "
                              "working on it any more. Ask Claude in the main room to reopen it.",
                              reply_to=msgs[-1]["id"])
                continue
            with self.lock:
                if uid in self.busy:
                    continue  # delivered when its current run ends
                msgs = self.inbox.pop(cid, [])
            if msgs and not self.start(board, card, uid, chat=msgs):
                with self.lock:  # lost a race with the board poll: deliver after that run
                    self.inbox[cid] = msgs + self.inbox.get(cid, [])

    def poll(self, first):
        board = Board().refresh()
        self.drain(board)
        pool = set(agent_uids())
        for stack, card in board.cards():
            cid = str(card["id"])
            assigned = [a["participant"]["uid"] for a in card.get("assignedUsers") or []]
            agent = next((u for u in assigned if u in pool), None)
            cs = card_state(cid)

            if stack == "Incoming" and not assigned and not card["archived"] \
                    and not card["title"].startswith(PINNED_PREFIX) \
                    and not any(l["title"] == "proposed" for l in card.get("labels") or []):
                if (uid := self.free_agent()):
                    self.start(board, card, uid, claim=True)

            elif agent and stack in ("Blocked on User", "Review"):
                new = self.new_comments(card["id"], cs, mark_only=first and "last_comment" not in cs)
                if new and (uid := self.free_agent(agent)):
                    note = "\n\n".join(f"{c['actorId']} commented:\n{c['message']}" for c in new)
                    self.start(board, card, uid, wake=note)

            elif agent and stack == "In Progress" and agent not in self.busy:
                # Interrupted (dispatcher restart, power loss): pick it back up.
                if (uid := self.free_agent(agent)):
                    self.start(board, card, uid, wake="Your previous run was interrupted (the dispatcher "
                               "restarted). Check the card and your workspace, then continue.")

    def new_comments(self, card_id, cs, mark_only=False):
        comments = claude.ocs("GET", f"/apps/deck/api/v1.0/cards/{card_id}/comments?limit=50") or []
        last = cs.get("last_comment", 0)
        new = sorted((c for c in comments if c["id"] > last), key=lambda c: c["id"])
        if comments:
            with state_lock:
                cs["last_comment"] = max(c["id"] for c in comments)
            save_state()
        if mark_only:
            return []
        return [c for c in new if c["actorId"] in ALLOWED | {CLAUDE_USER}]

    def start(self, board, card, uid, claim=False, wake=None, chat=None):
        """Starts the run unless the agent got busy meanwhile (the board poll and Talk both start runs)."""
        with self.lock:
            if uid in self.busy:
                return False
            self.busy[uid] = card["id"]
        threading.Thread(target=self.run, args=(board, card, uid, claim, wake, chat), daemon=True).start()
        return True

    def run(self, board, card, uid, claim, wake, chat=None):
        """One agent run on a card. `chat`: OWNER's Talk messages that woke it; the agent's answer
        goes back to that conversation and the card stays where it is."""
        cid = card["id"]
        reply_room = chat[-1]["_room"] if chat else None
        try:
            agent = ensure_agent(uid)
            with state_lock:
                card_state(cid)["agent"] = uid  # set now so its DMs / thread route here mid-run
            save_state()
            for m in chat or ():
                react(m["_room"], m["id"], "👀", account=agent)
            path = f"/boards/{board.id}/stacks/{card['stackId']}/cards/{cid}"
            before = next((s for s, c in board.cards() if c["id"] == cid), None)
            if chat:
                pass  # a conversation, not new work: leave the card where it is
            elif claim:
                agent.deck("PUT", path + "/assignUser", body={"userId": uid})
                agent.deck("PUT", path + "/reorder", body={"order": 0, "stackId": board.stack_id["In Progress"]})
                log(uid, "picked up card", cid, card["title"])
            elif card["stackId"] != board.stack_id["In Progress"]:
                agent.deck("PUT", path + "/reorder", body={"order": 0, "stackId": board.stack_id["In Progress"]})
                log(uid, "woken up on card", cid)
            cs = card_state(cid)
            # The agent reads existing comments itself; only later ones from the owner should wake it.
            self.new_comments(cid, cs, mark_only=True)
            card_url = f"{board.url}/card/{cid}"
            system = template("agent-system.md", agent=uid, owner=OWNER, board=BOARD_TITLE, board_id=board.id,
                              stacks=board.describe_stacks(), card_id=cid, card_title=card["title"],
                              card_url=card_url, conventions=board.conventions)
            prompt = wake or (f"Card #{cid}: {card['title']}\n\n{card.get('description') or '(no description)'}"
                              "\n\nStart by reading the card's comments.")
            if chat:
                prompt = (f"{OWNER} wrote to you in Talk:\n\n" + "\n\n".join(Chat.render(m) for m in chat)
                          + f"\n\nYour final response is posted there as your reply. If this changes the "
                          "work, act on it as usual (the card is wherever you left it).")
            result, session, ok = run_claude(agent, f"{AGENT_HOME}/work/card-{cid}", prompt, system,
                                             session=cs.get("session"),
                                             talk={"MAIN_ROOM": self.token, "CARD_ID": cid,
                                                   "CARD_TITLE": card["title"], "CARD_URL": card_url},
                                             extra_args=["--dangerously-skip-permissions"])
            with state_lock:
                cs["agent"], cs["session"] = uid, session
            save_state()
            # Every run must end in Review or Blocked on User; enforce it if the agent didn't.
            board.refresh()
            now = next((s for s, c in board.cards() if c["id"] == cid), None)
            if now == "In Progress":
                agent.ocs("POST", f"/apps/deck/api/v1.0/cards/{cid}/comments", form={
                    "message": f"⚠️ Run ended without moving the card. Last output:\n{result[:2000]}"})
                agent.deck("PUT", f"/boards/{board.id}/stacks/{board.stack_id['In Progress']}/cards/{cid}/reorder",
                           body={"order": 0, "stackId": board.stack_id["Blocked on User"]})
                now = "Blocked on User"
                if not chat:  # a chat reply is still worth posting; the stage line below says the rest
                    result = f"⚠️ #{cid} {card['title']}: stopped without finishing, moved to Blocked on User."
            elif not ok:
                result = f"⚠️ #{cid} {card['title']}: {result}"
            if reply_room:
                post_chat(agent, reply_room, result, reply_to=chat[-1]["id"])
                if now != before:  # keep the main room's status feed complete
                    post_chat(agent, self.token, f"#{cid} {card['title']} → {now or 'off the board'}")
            else:
                post_chat(agent, self.token, result)
        except Exception as e:
            log("agent run failed:", traceback.format_exc())
            try:
                post_chat(claude, reply_room or self.token, f"⚠️ {uid} on card #{cid}: dispatcher error: {e}")
            except Exception:
                pass
        finally:
            with self.lock:
                self.busy.pop(uid, None)
            for m in chat or ():
                react(m["_room"], m["id"], "👀", remove=True, account=Account(uid, state["agents"].get(uid, "")))
            # Messages that arrived during this run.
            threading.Thread(target=self._drain_quietly, daemon=True).start()

    def _drain_quietly(self):
        try:
            self.drain()
        except Exception:
            log("drain failed:", traceback.format_exc())


# ---------------------------------------------------------------- Talk: DMs and card threads

CARD_TAG = re.compile(r"^\*\*#(\d+)\b")  # how agents' DMs start (talk_mcp.py adds it)
THREAD_NAME = re.compile(r"^#(\d+)(?:\s|$)")  # card thread conversations: "#<card> <title>"


class Conversations:
    """Every TALK_POLL_SECONDS, looks through Claude's and each agent's conversations (except the
    main room, which Chat long-polls) for new messages from OWNER, and routes them:

    - OWNER's DM with Claude -> the chat session (reply posted in the DM).
    - OWNER's DM with agent-N -> the card that agent's message being replied to is about, or
      else the card of its latest DM (agents' DMs start with "**#<card> <title>**").
    - A group conversation "#<card> ..." that agent-N is in, where agent-N has that card -> it.

    Other conversations are ignored. Only OWNER's messages wake anyone.
    """

    def __init__(self, main_token, chat, cards):
        self.main, self.chat, self.cards = main_token, chat, cards

    def poll_forever(self):
        while True:
            for uid in [CLAUDE_USER, *agent_uids()]:
                try:
                    self.scan(claude if uid == CLAUDE_USER else Account(uid, state["agents"][uid]))
                except Exception:
                    log(f"talk scan as {uid} failed:", traceback.format_exc())
            time.sleep(TALK_POLL_SECONDS)

    def route(self, uid, room):
        if room["token"] == self.main:
            return None
        if room["type"] == 1 and room["name"] == OWNER:
            return ("chat",) if uid == CLAUDE_USER else ("dm",)
        if uid != CLAUDE_USER and room["type"] in (2, 3) and (m := THREAD_NAME.match(room["displayName"])):
            if card_state(m[1]).get("agent") == uid:
                return ("card", m[1])
        return None

    def scan(self, account):
        uid = account.user
        first_scan = uid not in state["talk_ready"]
        for room in account.ocs("GET", "/apps/spreed/api/v4/room"):
            route = self.route(uid, room)
            if not route:
                continue
            token, key = room["token"], f"{uid}/{room['token']}"
            last = room.get("lastMessage")
            last_id = last.get("id", 0) if isinstance(last, dict) else 0
            with state_lock:
                if key not in state["talk_seen"]:
                    # Fresh state: don't replay history. Otherwise it's a new conversation: read it all.
                    state["talk_seen"][key] = last_id if first_scan else 0
                seen = state["talk_seen"][key]
            if last_id <= seen:
                continue
            messages = []
            while True:
                batch = account.ocs("GET", f"/apps/spreed/api/v1/chat/{token}?lookIntoFuture=1&timeout=0"
                                    f"&limit=100&lastKnownMessageId={seen}") or []
                messages += batch
                if len(batch) < 100:
                    break
                seen = max(m["id"] for m in batch)
            if messages:
                with state_lock:
                    state["talk_seen"][key] = max(m["id"] for m in messages)
                save_state()
            self.dispatch(uid, account, route, token, room, messages)
        if first_scan:
            with state_lock:
                state["talk_ready"].append(uid)
            save_state()

    def dispatch(self, uid, account, route, token, room, messages):
        comments = [m for m in messages if m["messageType"] == "comment"]
        if route[0] == "dm":
            for m in comments:  # remember which card the agent's latest DM was about
                if m["actorId"] == uid and (tag := CARD_TAG.match(m["message"])):
                    with state_lock:
                        state["dm_card"][uid] = tag[1]
        mine = [dict(m, _room=token) for m in comments if m["actorType"] == "users" and m["actorId"] in ALLOWED]
        if not mine:
            return
        if route[0] == "chat":
            self.chat.add(token, mine)
        elif route[0] == "card":
            for m in mine:
                m["_where"] = f'in the "{room["displayName"]}" thread'
            log(uid, "message in card thread", route[1])
            self.cards.deliver(route[1], mine)
        else:  # agent DM: group by card
            by_card = {}
            for m in mine:
                parent = m.get("parent") if isinstance(m.get("parent"), dict) else {}
                tag = CARD_TAG.match(parent.get("message") or "") if parent.get("actorId") == uid else None
                cid = tag[1] if tag else state["dm_card"].get(uid)
                if cid is None or card_state(cid).get("agent") != uid:
                    post_chat(account, token, "I can't tell which card this is about. Reply to one of my "
                              "messages here (they start with the card number), or write in the card's thread.",
                              reply_to=m["id"])
                    continue
                m["_where"] = "in your DM"
                by_card.setdefault(cid, []).append(m)
            for cid, msgs in by_card.items():
                log(uid, "DM about card", cid)
                self.cards.deliver(cid, msgs)


# ---------------------------------------------------------------- main


def main():
    os.makedirs("/state", exist_ok=True)
    os.chmod("/state", 0o700)
    for d in (f"{AGENT_HOME}/work",):
        os.makedirs(d, exist_ok=True)
        shutil.chown(d, "agent", "agent")
    if AGENT_ENV["GH_TOKEN"]:
        subprocess.run(["/sbin/su-exec", "agent", "gh", "auth", "setup-git"], env=AGENT_ENV, check=False)

    while True:  # Nextcloud may still be starting after `docker compose up`
        try:
            token = find_room_token()
            Board().refresh()
            for uid in agent_uids():
                ensure_agent(uid)
            break
        except Exception as e:
            log("waiting for Nextcloud:", e)
            time.sleep(15)

    chat = Chat(token)
    cards = Cards(token)
    talk = Conversations(token, chat, cards)
    for target in (chat.listen, chat.work, cards.poll_forever, talk.poll_forever):
        threading.Thread(target=target, daemon=True).start()
    log(f"dispatcher up: room {token}, board '{BOARD_TITLE}', agents {agent_uids()}, allowed {sorted(ALLOWED)}")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
