#!/usr/bin/env python3
# Idempotently sets up the "Agent Factory" Talk room as Claude (no admin needed): creates it if
# Claude isn't in one, and makes sure OWNER (moderator) and the agents group (AGENTS_GROUP) are in it.
# Standard library only. Run via scripts/setup.sh.
# Env: CLAUDE_APP_PASSWORD; NC_URL (default http://BIND_IP:HTTP_PORT); OWNER (default NEXTCLOUD_ADMIN_USER).
import base64, json, os, urllib.error, urllib.parse, urllib.request
NC = (os.environ.get("NC_URL") or f"http://{os.environ['BIND_IP']}:{os.environ.get('HTTP_PORT', '80')}").rstrip("/")
OWNER = os.environ.get("OWNER") or os.environ["NEXTCLOUD_ADMIN_USER"]
ROOM = "Agent Factory"
GROUP = os.environ.get("AGENTS_GROUP") or "agents"
API = f"{NC}/ocs/v2.php/apps/spreed/api/v4"
AUTH = "Basic " + base64.b64encode(f"Claude:{os.environ['CLAUDE_APP_PASSWORD']}".encode()).decode()
GROUP_ROOM, MODERATOR, OWNER_TYPE = 2, 2, 1

def ocs(method, path, **form):
    req = urllib.request.Request(API + path, method=method,
        data=urllib.parse.urlencode(form).encode() if form else None,
        headers={"Authorization": AUTH, "OCS-APIRequest": "true", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return json.load(r)["ocs"]["data"]
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {path}: HTTP {e.code} {e.read()[:300]!r}")

room = next((r for r in ocs("GET", "/room") if r["displayName"] == ROOM), None)
if room is None:
    room = ocs("POST", "/room", roomType=GROUP_ROOM, roomName=ROOM)
    ocs("PUT", f"/room/{room['token']}/description",
        description=f"Chat with Claude and the agents. Only {OWNER}'s messages are acted on.")
    print(f"created room '{ROOM}' ({room['token']})")
token = room["token"]

have = ocs("GET", f"/room/{token}/participants")
members = {(p["actorType"], p["actorId"]) for p in have}
for source, who in (("users", OWNER), ("groups", GROUP)):
    if (source, who) not in members:
        ocs("POST", f"/room/{token}/participants", newParticipant=who, source=source)
        print(f"added {source[:-1]} {who}")
for p in ocs("GET", f"/room/{token}/participants"):
    if p["actorType"] == "users" and p["actorId"] == OWNER and p["participantType"] not in (OWNER_TYPE, MODERATOR):
        ocs("POST", f"/room/{token}/moderators", attendeeId=p["attendeeId"])
        print(f"made {OWNER} a moderator")
print(f"room '{ROOM}' ({token}) ok")
