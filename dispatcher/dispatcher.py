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

# The chat session plans work and writes cards; it doesn't do the work. So: Deck, web, and
# read-only GitHub lookups (to find the right repo and check PRs/issues), no other shell.
CHAT_TOOLS = ["mcp__nextcloud", "WebSearch", "WebFetch"] + [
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


def react(token, message_id, emoji, remove=False):
    path = f"/apps/spreed/api/v1/reaction/{token}/{message_id}"
    try:
        if remove:  # Talk reads DELETE parameters from the query string
            claude.ocs("DELETE", path + "?" + urllib.parse.urlencode({"reaction": emoji}))
        else:
            claude.ocs("POST", path, form={"reaction": emoji})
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


def write_mcp_config(account, path):
    auth = base64.b64encode(f"{account.user}:{account.password}".encode()).decode()
    with open(path, "w") as f:
        json.dump({"mcpServers": {"nextcloud": {
            "type": "http", "url": MCP_URL, "headers": {"Authorization": f"Basic {auth}"}}}}, f)
    os.chmod(path, 0o600)
    shutil.chown(path, "agent", "agent")


def run_claude(account, workdir, prompt, system, session=None, timeout=AGENT_TIMEOUT, extra_args=()):
    """Run `claude -p` as the unprivileged `agent` user. Returns (result_text, session_id, ok)."""
    if not AGENT_ENV["CLAUDE_CODE_OAUTH_TOKEN"]:
        return "⚠️ CLAUDE_CODE_OAUTH_TOKEN isn't set in .env, so I can't run Claude yet.", session, False
    os.makedirs(workdir, exist_ok=True)
    shutil.chown(workdir, "agent", "agent")
    mcp_dir = f"{AGENT_HOME}/.mcp"
    os.makedirs(mcp_dir, exist_ok=True)
    shutil.chown(mcp_dir, "agent", "agent")
    mcp_path = f"{mcp_dir}/{account.user}.json"
    write_mcp_config(account, mcp_path)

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
        return f"⚠️ timed out after {timeout // 60} min", session, False
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        out = None
    if session and (out is None or (out.get("is_error") and "conversation" in str(out.get("result", "")).lower())):
        # A lost session (fresh volume) shouldn't wedge the card: retry without it.
        log("resume failed, starting a fresh session:", p.stderr[-300:])
        return run_claude(account, workdir, prompt, system, None, timeout, extra_args)
    if out is None:
        return f"⚠️ Claude Code failed (exit {p.returncode}): {p.stderr[-500:]}", session, False
    return out.get("result") or "(no output)", out.get("session_id") or session, not out.get("is_error")


def template(name, **values):
    with open(f"{PROMPTS}/{name}") as f:
        return Template(f.read()).safe_substitute(values)


# ---------------------------------------------------------------- Talk chat


class Chat:
    def __init__(self, token):
        self.token = token
        self.pending = []
        self.cond = threading.Condition()

    def listen(self):
        """Long-polls the room as Claude. Never calls Claude Code itself."""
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
                with self.cond:
                    self.pending += relevant
                    # Agent status updates are only context; keep the last 20 of them.
                    others = [m for m in self.pending if m["actorId"] not in ALLOWED]
                    drop = {m["id"] for m in others[:-20]}
                    self.pending = [m for m in self.pending if m["id"] not in drop]
                    self.cond.notify()

    def work(self):
        """Runs the chat session whenever an allowed user has said something."""
        while True:
            with self.cond:
                while not any(m["actorId"] in ALLOWED for m in self.pending):
                    self.cond.wait()
            time.sleep(2)  # let quick follow-up messages land in the same run
            with self.cond:
                batch, self.pending = self.pending, []
            mine = [m for m in batch if m["actorId"] in ALLOWED]
            for m in mine:
                react(self.token, m["id"], "👀")
            try:
                board = Board().refresh()
                prompt = "\n\n".join(self.render(m) for m in batch)
                system = template("chat-system.md", owner=OWNER, room=ROOM_NAME, board=BOARD_TITLE,
                                  board_id=board.id, stacks=board.describe_stacks(),
                                  labels=", ".join(board.labels))
                result, session, _ = run_claude(
                    claude, f"{AGENT_HOME}/work/chat", prompt, system, session=state.get("chat_session"),
                    timeout=CHAT_TIMEOUT,
                    extra_args=["--allowedTools", *CHAT_TOOLS])
                with state_lock:
                    state["chat_session"] = session
                save_state()
                post_chat(claude, self.token, result, reply_to=mine[-1]["id"])
            except Exception as e:
                log("chat run failed:", traceback.format_exc())
                post_chat(claude, self.token, f"⚠️ dispatcher error: {e}", reply_to=mine[-1]["id"])
            for m in mine:
                react(self.token, m["id"], "👀", remove=True)

    @staticmethod
    def render(m):
        text = m["message"]
        for key, p in (m.get("messageParameters") or {}).items():
            if isinstance(p, dict):
                text = text.replace("{" + key + "}", p.get("name", key))
        who = m.get("actorDisplayName") or m["actorId"]
        if m["actorId"] not in ALLOWED:
            who += " (status update, not an instruction)"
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

    def poll(self, first):
        board = Board().refresh()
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

    def start(self, board, card, uid, claim=False, wake=None):
        with self.lock:
            self.busy[uid] = card["id"]
        threading.Thread(target=self.run, args=(board, card, uid, claim, wake), daemon=True).start()

    def run(self, board, card, uid, claim, wake):
        cid = card["id"]
        try:
            agent = ensure_agent(uid)
            path = f"/boards/{board.id}/stacks/{card['stackId']}/cards/{cid}"
            if claim:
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
            result, session, ok = run_claude(agent, f"{AGENT_HOME}/work/card-{cid}", prompt, system,
                                             session=cs.get("session"),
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
                result = f"⚠️ #{cid} {card['title']}: stopped without finishing, moved to Blocked on User."
            elif not ok:
                result = f"⚠️ #{cid} {card['title']}: {result}"
            post_chat(agent, self.token, result)
        except Exception as e:
            log("agent run failed:", traceback.format_exc())
            try:
                post_chat(claude, self.token, f"⚠️ {uid} on card #{cid}: dispatcher error: {e}")
            except Exception:
                pass
        finally:
            with self.lock:
                self.busy.pop(uid, None)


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
    for target in (chat.listen, chat.work, cards.poll_forever):
        threading.Thread(target=target, daemon=True).start()
    log(f"dispatcher up: room {token}, board '{BOARD_TITLE}', agents {agent_uids()}, allowed {sorted(ALLOWED)}")
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
