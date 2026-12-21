"""Song requests.

Any guest who is in the party types a song (or pastes a link) on the listener page. Everyone sees the list and can
vote a song up with one tap. The host sees the list on the control page, sorted by votes, and taps Play now when
they put a song on (Wavelength plays whatever the host's device plays, so the host still starts the song), or
Remove to drop it. A request that is the same as one already on the list counts as a vote for it.
"""

import re
import secrets
import time
from urllib.parse import quote_plus, urlsplit

from aiohttp import web

from app.core.http import NotFound, is_local, local_only, read_json, same_origin
from app.core.party import hosts_only
from app.core.services import Service
from app.core.trust import LOCAL

MAX_TEXT = 100
MAX_QUEUE = 50
MAX_OPEN_EACH = 3           # requests one guest may have waiting at once
ASK_EVERY_S = 10.0          # per guest
KEEP_PLAYED = 5


def clean_text(value) -> str:
    text = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f<>]", "", str(value or ""))).strip()
    if not text:
        raise ValueError("Type a song, or paste a link")
    if len(text) > MAX_TEXT:
        raise ValueError(f"Keep it under {MAX_TEXT} characters")
    return text


def _same(a, b) -> bool:
    return re.sub(r"[^\w]", "", a.casefold()) == re.sub(r"[^\w]", "", b.casefold())


def find_link(text) -> str:
    """Where the host can find the song: the link itself if it is one, else a YouTube search."""
    try:
        url = urlsplit(text)
    except ValueError:
        url = None
    if url is not None and url.scheme in ("http", "https") and url.netloc and " " not in text:
        return text
    return "https://www.youtube.com/results?search_query=" + quote_plus(text)


class Request:
    def __init__(self, rid, text, who, now):
        self.id, self.text = rid, text
        self.by_key, self.by_name, self.by_emoji = who
        self.voters = {who[0]}
        self.status = "waiting"         # waiting, playing, played
        self.asked_at = self.changed_at = now

    def public(self, viewer=None) -> dict:
        return {"id": self.id, "text": self.text, "by": self.by_name, "emoji": self.by_emoji,
                "votes": len(self.voters), "status": self.status, "askedAt": self.asked_at,
                "voted": viewer in self.voters, "mine": viewer == self.by_key, "link": find_link(self.text)}


class RequestsService(Service):
    name = "requests"
    trust = LOCAL            # no streams; only its HTTP routes are used

    def __init__(self, door=None, pairing=None, host_name="Host", now=time.time):
        self.door, self.pairing, self.host_name, self.now = door, pairing, host_name, now
        self._by_id = {}
        self._last_ask = {}             # who key -> time

    # ---- who is asking
    def who(self, request):
        """(key, name, emoji) for the person behind a request, or PermissionError if they aren't in the party."""
        if is_local(request):
            return ("host", self.host_name, "🎛️")
        visitor = self.door.visitor_for(request) if self.door is not None else None
        if visitor is not None and visitor.status == "admitted":
            return ("v:" + visitor.id, visitor.name, visitor.emoji)
        device = self.pairing.device_for(request) if self.pairing is not None else None
        if device is not None:
            return ("d:" + device.id, device.name, "📱")
        if self.door is None or self.door.admits(request):
            return ("ip:" + (request.remote or ""), "A guest", "🎧")
        raise PermissionError("Knock first: the host lets guests in.")

    # ---- state changes
    def ask(self, who, text):
        """Returns (request, added). The same song already on the list gets a vote instead."""
        text = clean_text(text)
        waiting = [r for r in self._by_id.values() if r.status != "played"]
        for r in waiting:
            if _same(r.text, text):
                r.voters.add(who[0])
                return r, False
        if who[0] != "host":
            if self.now() - self._last_ask.get(who[0], 0) < ASK_EVERY_S:
                raise PermissionError("One request every few seconds. Try again in a moment.")
            if sum(r.by_key == who[0] and r.status == "waiting" for r in waiting) >= MAX_OPEN_EACH:
                raise PermissionError(f"You already have {MAX_OPEN_EACH} songs waiting. Wait for one to play.")
            if len(waiting) >= MAX_QUEUE:
                raise PermissionError("The list is full. Vote for a song that's already on it.")
            self._last_ask[who[0]] = self.now()
        r = Request(secrets.token_hex(4), text, who, self.now())
        self._by_id[r.id] = r
        return r, True

    def _get(self, rid):
        r = self._by_id.get(rid)
        if r is None:
            raise NotFound("That song isn't on the list any more")
        return r

    def vote(self, who, rid, on=True):
        r = self._get(rid)
        if r.status != "waiting":
            raise ValueError("That song has already played")
        if on:
            r.voters.add(who[0])
        else:
            r.voters.discard(who[0])
        return r

    def play(self, rid):
        r = self._get(rid)
        for other in self._by_id.values():
            if other.status == "playing":
                other.status, other.changed_at = "played", self.now()
        r.status, r.changed_at = "playing", self.now()
        self._trim()
        return r

    def done(self, rid):
        r = self._get(rid)
        r.status, r.changed_at = "played", self.now()
        self._trim()
        return r

    def remove(self, rid, who=None):
        """The host removes any request; a guest only their own, while it waits."""
        r = self._get(rid)
        if who is not None and who[0] != "host" and (r.by_key != who[0] or r.status != "waiting"):
            raise PermissionError("You can only take back your own request")
        del self._by_id[rid]

    def _trim(self):
        played = sorted((r for r in self._by_id.values() if r.status == "played"), key=lambda r: r.changed_at)
        for r in played[:-KEEP_PLAYED]:
            del self._by_id[r.id]

    def listing(self, viewer=None) -> dict:
        rs = list(self._by_id.values())
        waiting = sorted((r for r in rs if r.status == "waiting"), key=lambda r: (-len(r.voters), r.asked_at))
        playing = next((r for r in rs if r.status == "playing"), None)
        played = sorted((r for r in rs if r.status == "played"), key=lambda r: -r.changed_at)
        return {"playing": playing.public(viewer) if playing else None,
                "waiting": [r.public(viewer) for r in waiting],
                "played": [r.public(viewer) for r in played]}

    # ---- Service
    async def state(self):
        return {"requests": self.listing("host")}

    def routes(self):
        return [("GET", "/api/requests", self.api_list),
                ("POST", "/api/requests", self.api_ask),
                ("POST", "/api/requests/{id}/vote", self.api_vote),
                ("POST", "/api/requests/{id}/withdraw", self.api_withdraw),
                ("POST", "/api/requests/{id}/play", self.api_play),
                ("POST", "/api/requests/{id}/done", self.api_done),
                ("POST", "/api/requests/{id}/remove", self.api_remove)]

    # everyone in the party
    async def _guest(self, request, action):
        if request.method != "GET":
            if not same_origin(request):
                raise web.HTTPForbidden(text="Cross-site request refused.")
            if request.content_type != "application/json":
                raise web.HTTPUnsupportedMediaType(text="Send JSON with Content-Type: application/json.")
        try:
            who = self.who(request)
            result = await action(who)
        except PermissionError as e:
            status = 429 if "every few seconds" in str(e) else 403
            return web.json_response({"error": str(e)}, status=status)
        except NotFound as e:
            return web.json_response({"error": str(e)}, status=404)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(result or self.listing(who[0]), headers={"Cache-Control": "no-store"})

    async def api_list(self, request):
        async def action(who):
            return self.listing(who[0])
        return await self._guest(request, action)

    async def api_ask(self, request):
        async def action(who):
            data = await read_json(request)
            r, added = self.ask(who, data.get("text"))
            return {**self.listing(who[0]), "added": added, "id": r.id}
        return await self._guest(request, action)

    async def api_vote(self, request):
        async def action(who):
            data = await read_json(request)
            self.vote(who, request.match_info["id"], data.get("on", True) is not False)
        return await self._guest(request, action)

    async def api_withdraw(self, request):
        async def action(who):
            self.remove(request.match_info["id"], who)
        return await self._guest(request, action)

    # host only
    @hosts_only
    async def api_play(self, request):
        self.play(request.match_info["id"])
        return web.json_response(self.listing("host"))

    @hosts_only
    async def api_done(self, request):
        self.done(request.match_info["id"])
        return web.json_response(self.listing("host"))

    @hosts_only
    async def api_remove(self, request):
        self.remove(request.match_info["id"])
        return web.json_response(self.listing("host"))
