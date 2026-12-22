"""The aux: who plays into each room, like passing an aux cable around.

Every room has one aux. In the party's main room it's the host's by default: whatever the host's computer plays.
A guest asks for it; the host or a co-host lets them have it, and from then on the guest's phone plays into the room
(their own song file, streamed from their browser) until they pass it on. More guests who are let have it wait in a
queue and get it in turn. The host can always take it back.

Guests can also start side rooms: their own stream, with them on the aux, for anyone who switches to it. In a side
room the guest who made it lets others have the aux. Side rooms close when they're left empty.

One room plays one thing at a time, and everyone can see whose it is: two phones never play over each other.
"""

import logging
import time

from aiohttp import WSMsgType, web

from ...adapters.common.pcm import Stamper
from ...core.http import NotFound, read_json, same_origin
from ...core.party import can_host, member
from ...core.services import Service
from ...media.clock import server_now_ms
from ...media.types import pcm_format

log = logging.getLogger("wavelength")

GRACE_S = 10.0              # a playing phone that drops off keeps its turn this long
HAND_BACK_S = 1.5           # pause before the host's computer plays again, so its own speakers stop first
EMPTY_ROOM_S = 60.0         # a side room nobody's in closes after this
MAX_SIDE_ROOMS = 4
MAX_CHUNK = 96000 * 4       # one second of 16-bit stereo at 96 kHz
TURN_OVER = 4403            # close code for a phone whose turn ended


def _person(who, viewer=None):
    key, name, emoji = who
    return {"name": name, "emoji": emoji, "you": viewer is not None and key == viewer[0]}


class Aux:
    """One room's aux."""

    def __init__(self, owner=None):
        self.owner = owner          # side rooms: the guest who made it holds the aux unless they hand it on
        self.holder = owner         # (key, name, emoji), or None for the host's computer
        self.queue = []             # let have it, waiting their turn
        self.asks = []              # asked, waiting for a yes
        self.feed = None            # the holder's open stream, while their phone plays
        self.grace = None           # timer: the holder's phone dropped off
        self.empty_since = None

    def default(self):
        return self.owner

    @staticmethod
    def keys(people):
        return [p[0] for p in people]


class AuxService(Service):
    name = "aux"

    def __init__(self, manager, door=None, pairing=None, host_name="Host", loop=None, now=time.monotonic):
        self.manager = manager
        self.door, self.pairing, self.host_name = door, pairing, host_name
        self.loop = loop
        self.now = now
        self.rooms = {}             # channel id -> Aux
        self._sweeper = None
        self._start_sweeper()

    def aux(self, ch):
        a = self.rooms.get(ch.id)
        if a is None:
            a = self.rooms[ch.id] = Aux(ch.side_owner)
        return a

    def room(self, cid):
        return self.manager.get(str(cid or "")) if cid else self.manager.main()

    def can_approve(self, request, ch, who):
        if can_host(request, self.door):
            return True
        return ch.side and ch.side_owner[0] == who[0]

    # ---- the aux, step by step
    def ask(self, ch, who):
        a = self.aux(ch)
        if who[0] == "host" and not ch.side:
            raise ValueError("Your computer already plays here")
        if a.holder is not None and a.holder[0] == who[0]:
            raise ValueError("You have the aux")
        if who[0] in a.keys(a.queue):
            raise ValueError("You're already in line")
        if who[0] not in a.keys(a.asks):
            a.asks.append(who)
            log.info("[%s] %s asked for the aux", ch.name, who[1])

    def approve(self, ch, key):
        a = self.aux(ch)
        who = next((p for p in a.asks if p[0] == key), None)
        if who is None:
            raise NotFound("They're not asking any more")
        a.asks.remove(who)
        if a.holder == a.default():
            self._give(ch, who)
        else:
            a.queue.append(who)
            log.info("[%s] %s is in line for the aux (%d)", ch.name, who[1], len(a.queue))

    def decline(self, ch, key):
        a = self.aux(ch)
        a.asks = [p for p in a.asks if p[0] != key]

    def done(self, ch, who):
        """Pass the aux on (the holder), or stop waiting for it (anyone in line or asking)."""
        a = self.aux(ch)
        a.asks = [p for p in a.asks if p[0] != who[0]]
        a.queue = [p for p in a.queue if p[0] != who[0]]
        if a.holder is not None and a.holder[0] == who[0] and a.holder != a.default():
            self._next(ch)

    def take_back(self, ch):
        a = self.aux(ch)
        if a.holder != a.default():
            self._give(ch, a.default())

    def _next(self, ch):
        a = self.aux(ch)
        self._give(ch, a.queue.pop(0) if a.queue else a.default())

    def _give(self, ch, who):
        a = self.aux(ch)
        old = a.holder
        a.holder = who
        if a.grace is not None:
            a.grace.cancel()
            a.grace = None
        if a.feed is not None and (who is None or who[0] != a.feed[1][0]):
            ws = a.feed[0]
            a.feed = None
            self._spawn(ws.close(code=TURN_OVER, message=b"Your turn is over"))
        if not ch.side and who is None and ch.feed_label:
            self._later(HAND_BACK_S, lambda: self.aux(ch).holder is None and self.manager.hand_back(ch))
        log.info("[%s] Aux: %s -> %s", ch.name, old[1] if old else "host", who[1] if who else "host")

    # ---- the holder's phone plays into the room
    async def stream(self, request):
        if not same_origin(request):
            raise web.HTTPForbidden(text="Not from this page")
        try:
            who = member(request, self.door, self.pairing, self.host_name)
            ch = self.room(request.query.get("room"))
        except (PermissionError, NotFound) as e:
            raise web.HTTPForbidden(text=str(e))
        a = self.aux(ch)
        if a.holder is None or a.holder[0] != who[0]:
            raise web.HTTPForbidden(text="It's not your turn on the aux")
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=MAX_CHUNK + 64)
        await ws.prepare(request)
        if a.feed is not None:
            self._spawn(a.feed[0].close(code=TURN_OVER, message=b"Playing from another page"))
        a.feed = (ws, who)
        if a.grace is not None:
            a.grace.cancel()
            a.grace = None
        stamper, rate = None, None
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    data = msg.json() if msg.data.startswith("{") else {}
                    r = data.get("rate")
                    if data.get("type") == "format" and isinstance(r, int) and 8000 <= r <= 96000:
                        rate, stamper = r, Stamper(r)
                        if not ch.feed_label:
                            self.manager.hand_to_guest(ch, who[1])
                        ch.feed_label = who[1]
                        ch.hub._on_open(pcm_format(rate, 2))
                elif msg.type == WSMsgType.BINARY and stamper is not None:
                    pcm = msg.data
                    if not pcm or len(pcm) % 4 or len(pcm) > MAX_CHUNK or a.feed is None or a.feed[0] is not ws:
                        continue
                    ts = stamper.stamp(server_now_ms(), len(pcm) // 4)
                    ch.hub.deliver(ts, pcm)
        finally:
            if a.feed is not None and a.feed[0] is ws:
                a.feed = None
                if a.holder is not None and a.holder[0] == who[0] and a.holder != a.default():
                    a.grace = self.loop.call_later(GRACE_S, self._dropped, ch, who) if self.loop else None
        return ws

    def _dropped(self, ch, who):
        a = self.aux(ch)
        a.grace = None
        if a.feed is None and a.holder is not None and a.holder[0] == who[0]:
            log.info("[%s] %s's phone dropped off: next on the aux", ch.name, who[1])
            self._next(ch)

    # ---- side rooms
    def create_room(self, who, name):
        if sum(1 for c in self.manager.channels.values() if c.side) >= MAX_SIDE_ROOMS:
            raise ValueError(f"There are already {MAX_SIDE_ROOMS} side rooms. Join one, or ask someone to close theirs.")
        ch = self.manager.create_side(name, who)
        self.rooms[ch.id] = Aux(ch.side_owner)
        self.rooms[ch.id].empty_since = self.now()
        log.info("%s started a side room: %s", who[1], ch.name)
        return ch

    def close_room(self, ch):
        if not ch.side:
            raise ValueError("Only side rooms can be closed here")
        a = self.rooms.pop(ch.id, None)
        if a is not None and a.feed is not None:
            self._spawn(a.feed[0].close(code=TURN_OVER, message=b"The room closed"))
        self.manager.delete(ch.id)
        log.info("Side room closed: %s", ch.name)

    def _gone(self, who):
        """A guest the host removed (or who left the party) loses their place."""
        if who is None or not who[0].startswith("v:") or self.door is None:
            return False
        try:
            return self.door._get(who[0][2:]).status != "admitted"
        except (NotFound, KeyError, LookupError):
            return True

    def sweep(self):
        for ch in list(self.manager.channels.values()):
            a = self.aux(ch)
            a.asks = [p for p in a.asks if not self._gone(p)]
            a.queue = [p for p in a.queue if not self._gone(p)]
            if a.holder != a.default() and self._gone(a.holder):
                self._next(ch)
            if ch.side and self._gone(ch.side_owner):
                self.close_room(ch)
        for ch in [c for c in self.manager.channels.values() if c.side]:
            a = self.aux(ch)
            if ch.hub.listeners or a.feed is not None:
                a.empty_since = None
            elif a.empty_since is None:
                a.empty_since = self.now()
            elif self.now() - a.empty_since >= EMPTY_ROOM_S:
                self.close_room(ch)

    def _start_sweeper(self):
        if self._sweeper is None and self.loop is not None:
            def tick():
                self.sweep()
                self._sweeper = self.loop.call_later(15, tick)
            self._sweeper = self.loop.call_later(15, tick)

    # ---- what each person sees
    def view(self, request, who):
        rooms = []
        for ch in self.manager.channels.values():
            a = self.aux(ch)
            approver = self.can_approve(request, ch, who)
            holder = a.holder
            mine = None
            if holder is not None and holder[0] == who[0]:
                mine = "holding"
            elif who[0] in a.keys(a.queue):
                mine = "queued"
            elif who[0] in a.keys(a.asks):
                mine = "asked"
            rooms.append({
                "id": ch.id, "name": ch.name, "side": ch.side,
                "owner": _person(ch.side_owner, who) if ch.side else None,
                "holder": _person(holder, who) if holder else None,
                "playing": ch.feed_label is not None if not ch.side else a.feed is not None,
                "queue": [_person(p, who) for p in a.queue],
                "mine": mine, "place": a.keys(a.queue).index(who[0]) + 1 if mine == "queued" else None,
                "canApprove": approver,
                "asks": [{**_person(p, who), "key": p[0]} for p in a.asks] if approver else len(a.asks),
                "listeners": len(ch.hub.listeners),
            })
        return {"me": _person(who, who), "host": who[0] == "host", "canHost": can_host(request, self.door),
                "rooms": rooms, "main": self.manager.main().id, "onAir": self.manager.on_air}

    # ---- routes
    def routes(self):
        return [("GET", "/api/aux", self.api_view),
                ("POST", "/api/aux/ask", self.api_ask),
                ("POST", "/api/aux/approve", self.api_approve),
                ("POST", "/api/aux/decline", self.api_decline),
                ("POST", "/api/aux/done", self.api_done),
                ("POST", "/api/aux/take-back", self.api_take_back),
                ("GET", "/api/aux/stream", self.stream),
                ("POST", "/api/rooms", self.api_create_room),
                ("POST", "/api/rooms/{id}/close", self.api_close_room)]

    async def _act(self, request, fn, approver=False):
        async def go(who):
            data = await read_json(request)
            ch = self.room(data.get("room"))
            if approver and not self.can_approve(request, ch, who):
                who_decides = ch.side_owner[1] if ch.side else "the host"
                raise PermissionError(f"Only {who_decides} can do that.")
            fn(ch, who, data)
            return self.view(request, who)
        return await self._answer(request, go)

    async def _answer(self, request, go):
        """Run go(who) for a party member; refusals and bad input answer with their message."""
        if request.method == "POST" and not same_origin(request):
            return web.json_response({"error": "Not from this page"}, status=403)
        try:
            who = member(request, self.door, self.pairing, self.host_name)
            return web.json_response(await go(who))
        except PermissionError as e:
            return web.json_response({"error": str(e)}, status=403)
        except NotFound as e:
            return web.json_response({"error": str(e)}, status=404)
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)

    async def api_view(self, request):
        async def go(who):
            return self.view(request, who)
        return await self._answer(request, go)

    async def api_ask(self, request):
        return await self._act(request, lambda ch, who, d: self.ask(ch, who))

    async def api_approve(self, request):
        return await self._act(request, lambda ch, who, d: self.approve(ch, str(d.get("who") or "")), approver=True)

    async def api_decline(self, request):
        return await self._act(request, lambda ch, who, d: self.decline(ch, str(d.get("who") or "")), approver=True)

    async def api_done(self, request):
        return await self._act(request, lambda ch, who, d: self.done(ch, who))

    async def api_take_back(self, request):
        return await self._act(request, lambda ch, who, d: self.take_back(ch), approver=True)

    async def api_create_room(self, request):
        async def go(who):
            ch = self.create_room(who, (await read_json(request)).get("name"))
            return {**self.view(request, who), "created": ch.id}
        return await self._answer(request, go)

    async def api_close_room(self, request):
        async def go(who):
            ch = self.manager.get(request.match_info["id"])
            if not self.can_approve(request, ch, who):
                raise PermissionError("Only the guest who started it, or the host, can close it.")
            self.close_room(ch)
            return self.view(request, who)
        return await self._answer(request, go)

    async def state(self):
        rooms = []
        for ch in self.manager.channels.values():
            a = self.aux(ch)
            rooms.append({"id": ch.id, "name": ch.name, "side": ch.side,
                          "owner": _person(ch.side_owner) if ch.side else None,
                          "holder": _person(a.holder) if a.holder else None,
                          "playing": a.feed is not None,
                          "queue": [{**_person(p), "key": p[0]} for p in a.queue],
                          "asks": [{**_person(p), "key": p[0]} for p in a.asks],
                          "listeners": len(ch.hub.listeners)})
        return {"aux": {"rooms": rooms, "main": self.manager.main().id}}

    def shutdown(self):
        if self._sweeper is not None:
            self._sweeper.cancel()

    # ---- helpers
    def _spawn(self, coro):
        if self.loop is not None:
            self.loop.create_task(coro)
        else:
            coro.close()

    def _later(self, seconds, fn):
        if self.loop is not None:
            self.loop.call_later(seconds, fn)
        else:
            fn()
