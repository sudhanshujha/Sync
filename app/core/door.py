"""The door: who may join the party.

Guests on the Wi-Fi knock from the listener page with a name and an emoji. The host sees them in the lobby on the
control page and lets them in or declines. A guest who is let in gets a pass (an HttpOnly cookie) that the sockets
check. The PC itself is always in.

Presence check: each knock gets a short code. The guest's phone plays it as near-ultrasonic tones (web/knock-tone.js)
and the control page, running on the PC, listens with the microphone. When the PC hears a code, that guest is marked
"heard in the room". A link forwarded to someone at home can still knock, but it will never be heard.

Join code: a laptop can't scan a QR code, so the control page also shows a 6-digit code. A guest who types it at the
door comes straight in, no waiting: seeing the host's screen is proof enough of being in the room. The code changes
every JOIN_CODE_S (the one before stays good for a minute, for someone mid-typing), and a run of wrong guesses
replaces it at once, so it can't be guessed: 1 in a million per try, MAX_WRONG_EACH tries per address.

Modes: "open" lets anyone on the Wi-Fi listen (Wavelength 1.0's behaviour), "ask" needs the host to let each guest in,
"locked" refuses new knocks while guests already in stay in.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import time

from aiohttp import web

from .http import NotFound, is_local, local_only, read_json, same_origin
from .party import hosts_only
from .services import Service
from .trust import LOCAL

log = logging.getLogger("wavelength")

MODES = ("open", "ask", "locked")
COOKIE = "wl_pass"
PASS_HOURS = 12
SYMBOLS = 8                 # tones per code position; must match web/knock-tone.js
CODE_LENGTH = 4
MAX_WAITING = 30
KNOCK_EVERY_S = 2.0         # per IP
WAITING_FOR_S = 15 * 60     # a knock nobody answers is dropped after this
EMOJIS = ("🎧", "🎸", "🎤", "🎹", "🥁", "🎷", "🪩", "🌙", "🔥", "🌈", "⚡", "🍕")
CLOSE_REMOVED, CLOSE_DOOR_SHUT = 4403, 4401
JOIN_CODE_S = 5 * 60        # how long a join code shows before a new one
JOIN_GRACE_S = 60           # the code before stays good this long after it changes
MAX_WRONG_EACH = 5          # wrong codes one address may try per code
MAX_WRONG_ALL = 20          # wrong codes from everyone before the code is replaced
HEARING_FOR_S = 25          # the control page says it's listening for knocks at least this often


def clean_code(value) -> str:
    code = re.sub(r"[\s-]", "", str(value or ""))
    return code if re.fullmatch(r"\d{6}", code) else ""


def clean_name(value) -> str:
    name = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f<>]", "", str(value or ""))).strip()
    if not name:
        raise ValueError("Type your name so the host knows who's knocking")
    return name[:24]


PARTY_MAX = 32


def clean_party(value) -> str:
    """A party name, e.g. "Sudhanshu's party". Empty means not named yet."""
    name = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f<>]", "", str(value or ""))).strip()
    return name[:PARTY_MAX].strip()


def device_label(user_agent) -> str:
    ua = user_agent or ""
    for needle, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("CrOS", "Chromebook"),
                          ("Windows", "Windows PC"), ("Macintosh", "Mac"), ("Linux", "Linux")):
        if needle in ua:
            device = label
            break
    else:
        device = "Device"
    if device == "Mac" and "Mobile" in ua:          # iPadOS pretends to be a Mac
        device = "iPad"
    for needle, label in (("Edg/", "Edge"), ("SamsungBrowser", "Samsung Internet"), ("Firefox", "Firefox"),
                          ("Chrome", "Chrome"), ("Safari", "Safari")):
        if needle in ua:
            return f"{device} · {label}"
    return device


def _hash(token) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Visitor:
    def __init__(self, vid, name, emoji, device, ip, code, now):
        self.id = vid
        self.name, self.emoji, self.device, self.ip = name, emoji, device, ip
        self.code = code
        self.status = "waiting"         # waiting, admitted, declined, removed
        self.heard_at = None
        self.by_code = False
        self.cohost = False
        self.knocked_at = self.changed_at = now

    def public(self) -> dict:
        """For the host's lobby."""
        return {"id": self.id, "name": self.name, "emoji": self.emoji, "device": self.device, "ip": self.ip,
                "status": self.status, "heard": self.heard_at is not None, "knockedAt": self.knocked_at,
                "byCode": self.by_code, "cohost": self.cohost}

    def own(self) -> dict:
        """For the guest's own page."""
        return {"name": self.name, "emoji": self.emoji, "status": self.status, "heard": self.heard_at is not None,
                "code": list(self.code) if self.status == "waiting" else None,
                "cohost": self.cohost and self.status == "admitted"}


class Door(Service):
    name = "door"
    trust = LOCAL            # no streams; only its HTTP routes are used

    def __init__(self, mode="ask", now=time.time, home=None, path=None):
        """home: (request) -> True for the host's own paired devices, which are always in.
        path: where to keep the party's name (party.json), or None to keep it in memory only."""
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.mode = mode
        self.now = now
        self.home = home
        self._by_token = {}          # sha256(pass) -> Visitor
        self._by_id = {}
        self._last_knock = {}        # ip -> time
        self._sockets = {}           # ws -> Visitor or None
        self._join = None            # (code, made at)
        self._old_join = None        # (code, good until)
        self._wrong = {}             # ip -> wrong guesses at the current code
        self._wrong_all = 0
        self._hearing_until = 0     # the control page is listening for knock tones until then
        self.path = path
        self.party, self.set_up = self._load_party()

    # ---- the party's name, and whether this laptop's host has been through first-run setup
    def _load_party(self):
        if not self.path:
            return "", True          # test mode: no first-run setup unless asked for
        if not os.path.exists(self.path):
            return "", False
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            name = clean_party(data.get("name"))
            return name, bool(data.get("setUp", bool(name)))   # a party named before setup existed counts as set up
        except (OSError, ValueError, AttributeError) as e:
            log.warning("Couldn't read the party name (%s)", e)
            return "", False

    def _save_party(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"name": self.party, "setUp": self.set_up}, f)
            os.replace(tmp, self.path)
        except OSError as e:
            log.error("Couldn't save the party name: %s", e)

    def set_party(self, name):
        self.party = clean_party(name)
        self._save_party()
        return self.party

    def finish_setup(self, done=True):
        self.set_up = bool(done)
        self._save_party()

    # ---- admission, used by the gateway
    def visitor_for(self, request):
        token = request.cookies.get(COOKIE)
        return self._by_token.get(_hash(token)) if token else None

    def admits(self, request) -> bool:
        if is_local(request) or self.mode == "open" or (self.home is not None and self.home(request)):
            return True
        visitor = self.visitor_for(request)
        return visitor is not None and visitor.status == "admitted"

    def is_cohost(self, request) -> bool:
        visitor = self.visitor_for(request)
        return visitor is not None and visitor.status == "admitted" and visitor.cohost

    def set_cohost(self, vid, on=True):
        visitor = self._get(vid)
        if on and visitor.status != "admitted":
            raise ValueError(f"Let {visitor.name} in first")
        visitor.cohost = bool(on)
        log.info("%s %s co-host", visitor.name, "is now" if on else "is no longer")
        return visitor

    def track(self, request, ws):
        if not is_local(request):
            self._sockets[ws] = self.visitor_for(request)

    def untrack(self, ws):
        self._sockets.pop(ws, None)

    def _close(self, sockets, code, message):
        for ws in sockets:
            asyncio.ensure_future(ws.close(code=code, message=message.encode()))

    # ---- state changes
    def _expire(self):
        cutoff = self.now() - WAITING_FOR_S
        for v in list(self._by_id.values()):
            if v.status == "waiting" and v.knocked_at < cutoff:
                v.status, v.changed_at = "declined", self.now()

    def _new_code(self):
        taken = {v.code for v in self._by_id.values() if v.status == "waiting"}
        while True:
            code = [secrets.randbelow(SYMBOLS)]
            while len(code) < CODE_LENGTH:          # no symbol twice in a row: if the gap between two equal
                k = secrets.randbelow(SYMBOLS)      # tones is lost in echo, they'd merge into one
                if k != code[-1]:
                    code.append(k)
            code = tuple(code)
            if code not in taken:
                return code

    # ---- the join code
    def join_code(self):
        """(code, seconds until it changes). Makes a new one when it is due."""
        now = self.now()
        if self._join is None or now - self._join[1] >= JOIN_CODE_S:
            self.new_join_code(keep_old=self._join is not None)
        return self._join[0], max(0, int(JOIN_CODE_S - (now - self._join[1])))

    def new_join_code(self, keep_old=False):
        if keep_old and self._join is not None:
            self._old_join = (self._join[0], self.now() + JOIN_GRACE_S)
        else:
            self._old_join = None
        old = {self._join[0]} if self._join else set()
        while True:
            code = f"{secrets.randbelow(10 ** 6):06d}"
            if code not in old:
                break
        self._join = (code, self.now())
        self._wrong, self._wrong_all = {}, 0

    def check_join_code(self, code, ip) -> bool:
        """True if the code is right. Wrong ones count against the address and against everyone."""
        current, _ = self.join_code()
        if self._wrong.get(ip, 0) >= MAX_WRONG_EACH:
            raise PermissionError("Too many wrong codes. Knock instead, or wait for the host's code to change.")
        good = {current}
        if self._old_join and self.now() < self._old_join[1]:
            good.add(self._old_join[0])
        if any(secrets.compare_digest(code, g) for g in good):
            return True
        self._wrong[ip] = self._wrong.get(ip, 0) + 1
        self._wrong_all += 1
        if self._wrong_all >= MAX_WRONG_ALL:
            log.info("Too many wrong join codes: made a new one")
            self.new_join_code()
        return False

    def knock(self, token, name, emoji, user_agent, ip, join_code=None):
        """Returns (visitor, token). A guest who knocks again keeps their pass and gets a fresh code.
        With the right join code the guest is let in at once."""
        self._expire()
        if self.mode == "locked":
            raise PermissionError("The door is locked. Ask the host to open it.")
        code = None
        if join_code not in (None, ""):
            code = clean_code(join_code)
            if not code:
                raise ValueError("The join code is 6 numbers, like 482 913")
            if not self.check_join_code(code, ip):
                raise PermissionError("That code doesn't match. Check the host's screen: it changes every few minutes.")
        name = clean_name(name)
        emoji = emoji if emoji in EMOJIS else EMOJIS[0]
        visitor = self._by_token.get(_hash(token)) if token else None
        if visitor is not None and visitor.status == "admitted":
            return visitor, token
        last = self._last_knock.get(ip, 0)
        if self.now() - last < KNOCK_EVERY_S:
            raise PermissionError("Knocking too fast. Wait a moment.")
        self._last_knock[ip] = self.now()
        if visitor is None:
            if sum(v.status == "waiting" for v in self._by_id.values()) >= MAX_WAITING:
                raise PermissionError("The lobby is full. Try again in a minute.")
            token = secrets.token_urlsafe(24)
            visitor = Visitor(secrets.token_hex(4), name, emoji, device_label(user_agent), ip, self._new_code(),
                              self.now())
            self._by_token[_hash(token)] = visitor
            self._by_id[visitor.id] = visitor
        else:
            visitor.name, visitor.emoji = name, emoji
            visitor.code = self._new_code()
            visitor.status, visitor.heard_at = "waiting", None
            visitor.knocked_at = visitor.changed_at = self.now()
        if code is not None:
            visitor.status, visitor.changed_at = "admitted", self.now()
            visitor.by_code = True
            log.info("%s came in with the join code (%s, %s)", visitor.name, visitor.device, ip)
        else:
            log.info("Knock from %s (%s, %s)", visitor.name, visitor.device, ip)
        return visitor, token

    def heard(self, code):
        """The PC heard a code. Returns the visitor it belongs to, or None."""
        code = tuple(code)
        for v in self._by_id.values():
            if v.status == "waiting" and v.code == code:
                if v.heard_at is None:
                    v.heard_at = v.changed_at = self.now()
                    log.info("Heard %s in the room", v.name)
                return v
        return None

    def _get(self, vid):
        visitor = self._by_id.get(vid)
        if visitor is None:
            raise NotFound("No such guest")
        return visitor

    def admit(self, vid):
        visitor = self._get(vid)
        if visitor.status not in ("waiting", "declined"):
            raise ValueError(f"{visitor.name} isn't waiting")
        visitor.status, visitor.changed_at = "admitted", self.now()
        log.info("Let in %s", visitor.name)
        return visitor

    def decline(self, vid):
        visitor = self._get(vid)
        if visitor.status == "waiting":
            visitor.status, visitor.changed_at = "declined", self.now()
        return visitor

    def remove(self, vid):
        visitor = self._get(vid)
        visitor.status, visitor.changed_at, visitor.cohost = "removed", self.now(), False
        self._close([ws for ws, v in self._sockets.items() if v is visitor], CLOSE_REMOVED, "Removed by the host")
        log.info("Removed %s", visitor.name)
        return visitor

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError(f'"mode" must be one of {", ".join(MODES)}')
        self.mode = mode
        if mode != "open":       # people who came in while the door was open now have to knock
            self._close([ws for ws, v in self._sockets.items() if v is None or v.status != "admitted"],
                        CLOSE_DOOR_SHUT, "Knock to join")

    def set_hearing(self, on):
        self._hearing_until = self.now() + HEARING_FOR_S if on else 0

    def hearing(self) -> bool:
        """Is the host's laptop listening for knock tones right now? If not, asking a guest to hold the phone near
        it is a job that does nothing."""
        return self.now() < self._hearing_until

    def people(self, request) -> dict:
        """Who's here, for the guests: emoji, name and co-host only, never addresses or devices. Someone not let in
        yet gets only the count."""
        self._expire()
        me = self.visitor_for(request)
        listening = {}
        for v in self._sockets.values():
            if v is not None:
                listening[v.id] = listening.get(v.id, 0) + 1
        guests = sorted((v for v in self._by_id.values() if v.status == "admitted"), key=lambda v: v.knocked_at)
        unnamed = sum(1 for v in self._sockets.values() if v is None)
        if not self.admits(request):
            return {"count": len(guests) + unnamed}
        return {"count": len(guests) + unnamed, "unnamed": unnamed,
                "people": [{"name": v.name, "emoji": v.emoji, "cohost": v.cohost, "you": v is me,
                            "listening": listening.get(v.id, 0) > 0} for v in guests]}

    def lobby(self) -> dict:
        self._expire()
        visitors = sorted(self._by_id.values(), key=lambda v: v.knocked_at)
        listening = {}
        for v in self._sockets.values():
            if v is not None:
                listening[v.id] = listening.get(v.id, 0) + 1
        code, left = self.join_code()
        return {"mode": self.mode, "party": self.party, "setUp": self.set_up, "joinCode": code, "joinCodeLeft": left, "hearing": self.hearing(),
                "waiting": [v.public() for v in visitors if v.status == "waiting"],
                "guests": [{**v.public(), "connected": listening.get(v.id, 0)}
                           for v in visitors if v.status == "admitted"],
                "anonymous": sum(1 for v in self._sockets.values() if v is None)}

    # ---- Service
    async def state(self):
        return {"door": self.lobby()}

    def routes(self):
        return [("GET", "/api/door", self.api_door),
                ("POST", "/api/knock", self.api_knock),
                ("GET", "/api/lobby", self.api_lobby),
                ("POST", "/api/door", self.api_mode),
                ("POST", "/api/lobby/{id}/admit", self.api_admit),
                ("POST", "/api/lobby/{id}/decline", self.api_decline),
                ("POST", "/api/lobby/admit-heard", self.api_admit_heard),
                ("POST", "/api/join-code/new", self.api_new_join_code),
                ("POST", "/api/guests/{id}/remove", self.api_remove),
                ("POST", "/api/guests/{id}/cohost", self.api_cohost),
                ("POST", "/api/guests/{id}/uncohost", self.api_uncohost),
                ("POST", "/api/presence", self.api_presence),
                ("POST", "/api/presence/listening", self.api_hearing),
                ("GET", "/api/people", self.api_people),
                ("POST", "/api/party", self.api_party),
                ("POST", "/api/setup", self.api_setup)]

    # guest side
    async def api_door(self, request):
        visitor = self.visitor_for(request)
        return web.json_response({"mode": self.mode, "admitted": self.admits(request),
                                  "visitor": visitor.own() if visitor else None, "hearing": self.hearing(),
                                  "party": self.party,
                                  "here": self.people(request)["count"],
                                  "emojis": list(EMOJIS)}, headers={"Cache-Control": "no-store"})

    async def api_people(self, request):
        return web.json_response(self.people(request), headers={"Cache-Control": "no-store"})

    async def api_knock(self, request):
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Send JSON with Content-Type: application/json.")
        try:
            data = await read_json(request)
            visitor, token = self.knock(request.cookies.get(COOKIE), data.get("name"), data.get("emoji"),
                                        request.headers.get("User-Agent"), request.remote or "", data.get("code"))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except PermissionError as e:
            return web.json_response({"error": str(e)}, status=429 if "fast" in str(e) or "full" in str(e) else 403)
        resp = web.json_response({**visitor.own(), "hearing": self.hearing()})
        resp.set_cookie(COOKIE, token, max_age=PASS_HOURS * 3600, httponly=True, samesite="Strict", path="/")
        return resp

    # host side
    @hosts_only
    async def api_lobby(self, request):
        return web.json_response(self.lobby())

    @hosts_only
    async def api_mode(self, request):
        self.set_mode((await read_json(request)).get("mode"))
        return web.json_response(self.lobby())

    @hosts_only
    async def api_admit(self, request):
        self.admit(request.match_info["id"])
        return web.json_response(self.lobby())

    @hosts_only
    async def api_decline(self, request):
        self.decline(request.match_info["id"])
        return web.json_response(self.lobby())

    @local_only
    async def api_admit_heard(self, request):
        for v in list(self._by_id.values()):
            if v.status == "waiting" and v.heard_at is not None:
                self.admit(v.id)
        return web.json_response(self.lobby())

    @local_only
    async def api_new_join_code(self, request):
        self.new_join_code()
        return web.json_response(self.lobby())

    @hosts_only
    async def api_remove(self, request):
        target = self._get(request.match_info["id"])
        if target.cohost and not is_local(request):
            raise ValueError("Only the host can remove a co-host")
        self.remove(target.id)
        return web.json_response(self.lobby())

    @local_only
    async def api_cohost(self, request):
        self.set_cohost(request.match_info["id"], True)
        return web.json_response(self.lobby())

    @local_only
    async def api_uncohost(self, request):
        self.set_cohost(request.match_info["id"], False)
        return web.json_response(self.lobby())

    @local_only
    async def api_party(self, request):
        self.set_party((await read_json(request)).get("name"))
        return web.json_response(self.lobby())

    @local_only
    async def api_setup(self, request):
        self.finish_setup((await read_json(request)).get("done", True) is not False)
        return web.json_response(self.lobby())

    @local_only
    async def api_hearing(self, request):
        self.set_hearing(bool((await read_json(request)).get("on")))
        return web.json_response({"hearing": self.hearing()})

    @local_only
    async def api_presence(self, request):
        code = (await read_json(request)).get("code")
        if (not isinstance(code, list) or len(code) != CODE_LENGTH
                or not all(isinstance(c, int) and 0 <= c < SYMBOLS for c in code)):
            raise ValueError(f'"code" must be {CODE_LENGTH} numbers from 0 to {SYMBOLS - 1}')
        visitor = self.heard(code)
        return web.json_response({"heard": visitor.public() if visitor else None})
