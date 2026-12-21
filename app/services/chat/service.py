"""The party chat.

Everyone in the party can post short messages and react to them from the listening page; the host reads and
posts from the control page and can remove any message or clear the chat. Messages live only in the host's
memory: nothing is written to disk or sent off the Wi-Fi, and the chat is gone when Wavelength stops.
"""

import re
import secrets
import time

from aiohttp import web

from app.core.http import NotFound, local_only, read_json, same_origin
from app.core.party import can_host, hosts_only, member
from app.core.services import Service
from app.core.trust import LOCAL

MAX_TEXT = 300
KEEP = 200                  # messages kept; older ones drop off
SEND_EVERY_S = 1.0          # per guest
BURST = 6                   # messages a guest may send in BURST_WINDOW_S
BURST_WINDOW_S = 15.0
REACTIONS = ("❤️", "😂", "🔥", "👍")


def clean_text(value) -> str:
    text = re.sub(r"[ \t]+", " ", re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(value or "")))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise ValueError("Type a message first")
    if len(text) > MAX_TEXT:
        raise ValueError(f"Keep it under {MAX_TEXT} characters")
    return text


class Message:
    def __init__(self, seq, text, who, now):
        self.seq, self.id, self.text, self.at = seq, secrets.token_hex(4), text, now
        self.by_key, self.by_name, self.by_emoji = who
        self.reactions = {e: set() for e in REACTIONS}

    def public(self, viewer=None) -> dict:
        return {"id": self.id, "seq": self.seq, "text": self.text, "by": self.by_name, "emoji": self.by_emoji,
                "at": self.at, "mine": viewer == self.by_key, "host": self.by_key == "host",
                "reactions": [{"emoji": e, "count": len(who), "mine": viewer in who}
                              for e, who in self.reactions.items() if who]}


class ChatService(Service):
    name = "chat"
    trust = LOCAL            # no streams; only its HTTP routes are used

    def __init__(self, door=None, pairing=None, host_name="Host", now=time.time):
        self.door, self.pairing, self.host_name, self.now = door, pairing, host_name, now
        self._messages = []
        self._seq = 0
        self._sent = {}                 # who key -> recent send times

    def who(self, request):
        return member(request, self.door, self.pairing, self.host_name)

    # ---- state changes
    def send(self, who, text):
        text = clean_text(text)
        if who[0] != "host":
            now = self.now()
            recent = [t for t in self._sent.get(who[0], []) if now - t < BURST_WINDOW_S]
            if recent and now - recent[-1] < SEND_EVERY_S:
                raise PermissionError("Slow down a little: one message a second.")
            if len(recent) >= BURST:
                raise PermissionError("Slow down a little: you've sent a lot just now.")
            self._sent[who[0]] = recent + [now]
        self._seq += 1
        m = Message(self._seq, text, who, self.now())
        self._messages.append(m)
        del self._messages[:-KEEP]
        return m

    def _get(self, mid):
        for m in self._messages:
            if m.id == mid:
                return m
        raise NotFound("That message is gone")

    def react(self, who, mid, emoji, on=True):
        if emoji not in REACTIONS:
            raise ValueError("Pick one of " + " ".join(REACTIONS))
        m = self._get(mid)
        (m.reactions[emoji].add if on else m.reactions[emoji].discard)(who[0])
        return m

    def remove(self, mid, who=None):
        """The host removes any message; a guest only their own."""
        m = self._get(mid)
        if who is not None and who[0] != "host" and m.by_key != who[0]:
            raise PermissionError("You can only delete your own messages")
        self._messages.remove(m)

    def clear(self):
        self._messages.clear()

    def listing(self, viewer=None, me=None) -> dict:
        out = {"messages": [m.public(viewer) for m in self._messages], "seq": self._seq, "reactions": list(REACTIONS)}
        if me is not None:
            out["me"] = {"name": me[1], "emoji": me[2]}
        return out

    # ---- Service
    async def state(self):
        last = self._messages[-1] if self._messages else None
        return {"chat": {"count": len(self._messages), "seq": self._seq,
                         "last": last.public("host") if last else None}}

    def routes(self):
        return [("GET", "/api/chat", self.api_list),
                ("POST", "/api/chat", self.api_send),
                ("POST", "/api/chat/{id}/react", self.api_react),
                ("POST", "/api/chat/{id}/delete", self.api_delete),
                ("POST", "/api/chat/clear", self.api_clear)]

    async def _guest(self, request, action):
        if request.method != "GET":
            if not same_origin(request):
                raise web.HTTPForbidden(text="Cross-site request refused.")
            if request.content_type != "application/json":
                raise web.HTTPUnsupportedMediaType(text="Send JSON with Content-Type: application/json.")
        try:
            who = self.who(request)
            await action(who)
        except PermissionError as e:
            status = 429 if str(e).startswith("Slow down") else 403
            return web.json_response({"error": str(e)}, status=status)
        except NotFound as e:
            return web.json_response({"error": str(e)}, status=404)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        return web.json_response(self.listing(who[0], who), headers={"Cache-Control": "no-store"})

    async def api_list(self, request):
        async def action(who):
            pass
        return await self._guest(request, action)

    async def api_send(self, request):
        async def action(who):
            self.send(who, (await read_json(request)).get("text"))
        return await self._guest(request, action)

    async def api_react(self, request):
        async def action(who):
            data = await read_json(request)
            self.react(who, request.match_info["id"], data.get("emoji"), data.get("on", True) is not False)
        return await self._guest(request, action)

    async def api_delete(self, request):
        async def action(who):
            self.remove(request.match_info["id"], None if can_host(request, self.door) else who)
        return await self._guest(request, action)

    @hosts_only
    async def api_clear(self, request):
        self.clear()
        return web.json_response(self.listing("host"))
