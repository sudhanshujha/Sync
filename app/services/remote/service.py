"""Phone remote: use a paired phone as the host's touchpad, keyboard and media remote.

Drag on the phone to move the pointer, tap to click, two fingers to scroll. Type, or talk with the phone
keyboard's own microphone, and it types on the laptop. Play/pause, volume and skip work in any app.

This drives the host computer itself, so it is the most trusted thing Wavelength does:
- only the host's own paired devices may use it, never party guests or co-hosts;
- it is off until the host turns it on on the control page, and it turns off again when Wavelength stops;
- the host can see which device is using it and turn it off at once, which drops that device;
- the operating system must allow it too (a Mac asks in Privacy & Security → Accessibility).
"""

import asyncio
import json
import logging
import os
import sys
import time

from aiohttp import WSMsgType, web

from app.core.http import local_only, read_json, same_origin
from app.core.services import Service
from app.core.trust import LOCAL, PAIRED

log = logging.getLogger(__name__)

MAX_TEXT = 500
MAX_MOVE = 400                 # pixels in one message
MAX_PER_S = 240                # messages a second, per phone
KEY_NAMES = {"enter", "tab", "space", "backspace", "esc", "delete", "home", "end", "pageup", "pagedown",
             "left", "right", "up", "down", "f", "k", "m", "j", "l", "c", "v", "z", "a", "w", "q", "t", "r", "n", "s", "x"}
MODS = {"shift", "ctrl", "alt", "cmd"}
MEDIA = {"playpause", "next", "prev", "volup", "voldown", "mute"}


def default_input():
    """The real input sender for this computer, or None where there isn't one."""
    try:
        if sys.platform == "darwin":
            from app.adapters.macos.input import MacInput
            return MacInput()
        if sys.platform == "win32":
            from app.adapters.windows.input import WindowsInput
            return WindowsInput()
    except (OSError, AttributeError) as e:
        log.info("Phone remote unavailable: %s", e)
    return None


class RecordingInput:
    """Test mode: does nothing to this computer, only remembers what the phone asked for."""
    name = "test mode"

    def __init__(self):
        self.events = []

    def allowed(self):
        return True

    def how_to_allow(self):
        return ""

    def _log(self, *e):
        self.events.append(list(e))
        del self.events[:-200]

    def move(self, dx, dy):
        self._log("move", round(dx, 1), round(dy, 1))

    def button(self, which, down):
        self._log("button", which, down)

    def click(self, which="left", count=1):
        self._log("click", which, count)

    def scroll(self, dx, dy):
        self._log("scroll", dx, dy)

    def text(self, s):
        self._log("text", s)

    def key(self, name, mods=()):
        self._log("key", name, list(mods))

    def media(self, name):
        self._log("media", name)


def _num(v, limit):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ValueError("expected a number")
    if v != v:
        raise ValueError("expected a number")
    return max(-limit, min(limit, v))


def apply(inp, msg):
    """Do one message from the phone. ValueError for anything malformed or not allowed."""
    t = msg.get("t")
    if t == "move":
        inp.move(_num(msg.get("dx"), MAX_MOVE), _num(msg.get("dy"), MAX_MOVE))
    elif t == "click":
        which = "right" if msg.get("b") == "right" else "left"
        inp.click(which, 2 if msg.get("n") == 2 else 1)        # n=2: the second tap of a double-click
    elif t in ("down", "up"):
        inp.button("left", t == "down")
    elif t == "scroll":                                         # like a mouse wheel: dy > 0 scrolls down
        inp.scroll(round(_num(msg.get("dx", 0), 2000)), round(_num(msg.get("dy", 0), 2000)))
    elif t == "text":
        s = str(msg.get("s") or "")
        if len(s) > MAX_TEXT:
            raise ValueError("too much text at once")
        s = "".join(ch for ch in s if ch == "\n" or ch >= " ")
        for i, part in enumerate(s.split("\n")):
            if i:
                inp.key("enter")
            if part:
                inp.text(part)
    elif t == "key":
        name, mods = msg.get("k"), msg.get("mods") or []
        if name not in KEY_NAMES or not isinstance(mods, list) or any(m not in MODS for m in mods):
            raise ValueError("unknown key")
        inp.key(name, tuple(dict.fromkeys(mods)))
    elif t == "media":
        if msg.get("k") not in MEDIA:
            raise ValueError("unknown media key")
        inp.media(msg["k"])
    else:
        raise ValueError("unknown message")


class RemoteService(Service):
    name = "remote"
    trust = LOCAL            # no streams on the main socket; it has its own

    def __init__(self, pairing, inp="auto"):
        self.pairing = pairing
        self.input = default_input() if inp == "auto" else inp
        self.enabled = False
        self._sockets = {}              # ws -> device name

    # ---- Service
    async def state(self):
        return {"remote": self.status()}

    def status(self):
        inp = self.input
        return {"enabled": self.enabled, "available": inp is not None,
                "allowed": bool(inp and inp.allowed()), "how": inp.how_to_allow() if inp else
                "The phone remote works when Wavelength runs on a Mac or Windows PC.",
                "using": sorted(set(self._sockets.values()))}

    def routes(self):
        routes = [("GET", "/remote", self.page),
                  ("GET", "/api/remote", self.api_status),
                  ("POST", "/api/remote", self.api_set),
                  ("GET", "/api/remote/ws", self.ws)]
        if isinstance(self.input, RecordingInput):
            routes.append(("GET", "/api/remote/test-log", self.api_test_log))
        return routes

    @local_only
    async def api_test_log(self, request):
        return web.json_response({"events": self.input.events})

    async def page(self, request):
        from app.core.gateway import web_dir
        return web.FileResponse(os.path.join(web_dir(), "remote.html"), headers={"Cache-Control": "no-store"})

    def _who(self, request):
        """The paired device's name (or this computer), or 403."""
        dev = self.pairing.require(request)
        return "This computer" if dev is None else dev.name

    async def api_status(self, request):
        self._who(request)
        return web.json_response(self.status(), headers={"Cache-Control": "no-store"})

    @local_only
    async def api_set(self, request):
        self.enabled = bool((await read_json(request)).get("enabled"))
        log.info("Phone remote %s", "on" if self.enabled else "off")
        if not self.enabled:
            for ws in list(self._sockets):
                await ws.close(code=4403, message=b"The host turned the phone remote off")
        return web.json_response(self.status())

    async def ws(self, request):
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        who = self._who(request)
        if not self.enabled:
            raise web.HTTPForbidden(text="The host hasn't turned on the phone remote.")
        if self.input is None or not self.input.allowed():
            raise web.HTTPConflict(text=self.status()["how"])
        ws = web.WebSocketResponse(heartbeat=10, max_msg_size=4096)
        await ws.prepare(request)
        self._sockets[ws] = who
        log.info("Phone remote: %s connected", who)
        window, count = time.monotonic(), 0
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                if not self.enabled or self.pairing.trust_for(request) < PAIRED:
                    break                                       # turned off, or the device was unpaired
                now = time.monotonic()
                if now - window >= 1:
                    window, count = now, 0
                count += 1
                if count > MAX_PER_S:
                    continue                                    # too fast: drop, don't disconnect
                try:
                    msg = json.loads(m.data)
                    if not isinstance(msg, dict):
                        raise ValueError("expected an object")
                    await asyncio.to_thread(apply, self.input, msg)
                except (ValueError, KeyError) as e:
                    await ws.send_json({"error": str(e)})
        finally:
            self._sockets.pop(ws, None)
            log.info("Phone remote: %s left", who)
        return ws
