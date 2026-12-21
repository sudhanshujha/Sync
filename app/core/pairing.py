"""Pairing: the host's own devices (its phone, its other laptops) become "Home" devices, trusted with files and
photos. Party guests only ever get sound.

Pairing needs someone at the PC: its control page (local only) shows a 6-digit code and a QR code. The phone opens
the Photos & files page, enters the code (or scans the QR, which fills it in) and gets a long random device key as an
HttpOnly cookie. The PC keeps only a hash of each key, in devices.json, so a stolen file can't be replayed.

A code lasts CODE_SECONDS, allows MAX_TRIES wrong guesses in all, and is used once. The host can unpair any device,
which logs it out at once.

Limit: Wavelength serves plain HTTP on the Wi-Fi, so someone who can read other people's Wi-Fi traffic could copy
a key. HTTPS on the local network is a later release (see the PRD's technical limits).
"""

import hashlib
import json
import logging
import os
import re
import secrets
import time

from aiohttp import web

from .door import clean_name, device_label
from .http import NotFound, is_local, local_only, read_json, same_origin
from .services import Service
from .trust import GUEST, LOCAL, PAIRED

log = logging.getLogger("wavelength")

COOKIE = "wl_home"
KEY_DAYS = 365
CODE_DIGITS = 6
CODE_SECONDS = 120
MAX_TRIES = 5
TRY_EVERY_S = 1.0           # per IP
MAX_DEVICES = 50


def _hash(key) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class Device:
    def __init__(self, did, name, kind, key_hash, paired_at, last_seen=None):
        self.id, self.name, self.kind, self.key_hash = did, name, kind, key_hash
        self.paired_at = paired_at
        self.last_seen = last_seen or paired_at

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "kind": self.kind, "pairedAt": self.paired_at,
                "lastSeen": self.last_seen}

    def saved(self) -> dict:
        return {**self.public(), "keyHash": self.key_hash}

    @classmethod
    def load(cls, d):
        return cls(str(d["id"]), str(d["name"]), str(d.get("kind", "Device")), str(d["keyHash"]),
                   float(d.get("pairedAt", 0)), float(d.get("lastSeen", 0)) or None)


class Pairing(Service):
    name = "pairing"
    trust = LOCAL            # no streams; only its HTTP routes are used

    def __init__(self, path=None, now=time.time):
        """path: where to keep devices.json, or None to keep paired devices in memory only (tests, test mode)."""
        self.path = path
        self.now = now
        self._code = None            # {"code", "expires", "tries"}
        self._last_try = {}          # ip -> time
        self._devices = {}           # id -> Device
        self._by_hash = {}
        self._load()

    # ---- storage
    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                for d in json.load(f).get("devices", []):
                    dev = Device.load(d)
                    self._devices[dev.id] = dev
                    self._by_hash[dev.key_hash] = dev
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.error("Couldn't read the paired devices (%s); none are paired until it's fixed", e)

    def _save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"devices": [d.saved() for d in self._devices.values()]}, f, indent=2)
            os.replace(tmp, self.path)
        except OSError as e:
            log.error("Couldn't save the paired devices: %s", e)

    # ---- who is asking
    def device_for(self, request):
        key = request.cookies.get(COOKIE)
        dev = self._by_hash.get(_hash(key)) if key else None
        if dev is not None and self.now() - dev.last_seen > 60:
            dev.last_seen = self.now()          # coarse, so a busy page doesn't rewrite the file all the time
            self._save()
        return dev

    def trust_for(self, request) -> int:
        if is_local(request):
            return LOCAL
        return PAIRED if self.device_for(request) is not None else GUEST

    def require(self, request):
        """For routes that need a Home device: returns the Device, or None for the PC itself; otherwise 403."""
        if is_local(request):
            return None
        dev = self.device_for(request)
        if dev is None:
            raise web.HTTPForbidden(text="Pair this device first: on the host's control page, choose Pair a device.")
        return dev

    # ---- pairing
    def start_code(self) -> dict:
        code = "".join(str(secrets.randbelow(10)) for _ in range(CODE_DIGITS))
        self._code = {"code": code, "expires": self.now() + CODE_SECONDS, "tries": 0}
        return {"code": code, "expiresIn": CODE_SECONDS}

    def cancel_code(self):
        self._code = None

    def pair(self, code, name, user_agent, ip):
        """Returns (Device, key). Raises ValueError (bad input), PermissionError (wrong, used up or too fast)."""
        now = self.now()
        if now - self._last_try.get(ip, 0) < TRY_EVERY_S:
            raise PermissionError("Too fast. Wait a second and try again.")
        self._last_try[ip] = now
        current = self._code
        if current is None or now > current["expires"]:
            self._code = None
            raise PermissionError("That code has run out. Ask for a new one on the host's control page.")
        code = re.sub(r"\D", "", str(code or ""))
        if not secrets.compare_digest(code, current["code"]):
            current["tries"] += 1
            if current["tries"] >= MAX_TRIES:
                self._code = None
                log.warning("Pairing code cancelled after %d wrong tries (last from %s)", MAX_TRIES, ip)
                raise PermissionError("Too many wrong codes. Ask for a new one on the host's control page.")
            raise PermissionError("That code isn't right. Check the number on the host's screen.")
        if len(self._devices) >= MAX_DEVICES:
            raise PermissionError(f"Already {MAX_DEVICES} devices are paired. Unpair one first.")
        try:
            label = clean_name(name)
        except ValueError:
            raise ValueError("Give this device a name, like My iPhone")
        self._code = None                       # one device per code
        key = secrets.token_urlsafe(32)
        dev = Device(secrets.token_hex(4), label, device_label(user_agent), _hash(key), now)
        self._devices[dev.id] = dev
        self._by_hash[dev.key_hash] = dev
        self._save()
        log.info("Paired %s (%s, %s)", dev.name, dev.kind, ip)
        return dev, key

    def unpair(self, did):
        dev = self._devices.pop(did, None)
        if dev is None:
            raise NotFound("No such device")
        self._by_hash.pop(dev.key_hash, None)
        self._save()
        log.info("Unpaired %s", dev.name)

    def rename(self, did, name):
        dev = self._devices.get(did)
        if dev is None:
            raise NotFound("No such device")
        dev.name = clean_name(name)
        self._save()
        return dev

    def devices(self):
        return sorted(self._devices.values(), key=lambda d: d.paired_at)

    # ---- Service
    async def state(self):
        return {"devices": [d.public() for d in self.devices()]}

    def routes(self):
        return [("GET", "/api/me", self.api_me),
                ("POST", "/api/pair", self.api_pair),
                ("POST", "/api/pair/code", self.api_code),
                ("DELETE", "/api/pair/code", self.api_cancel),
                ("GET", "/api/devices", self.api_devices),
                ("PATCH", "/api/devices/{id}", self.api_rename),
                ("DELETE", "/api/devices/{id}", self.api_unpair),
                ("GET", "/api/qr.svg", self.api_qr)]

    async def api_me(self, request):
        dev = None if is_local(request) else self.device_for(request)
        return web.json_response({"paired": is_local(request) or dev is not None, "host": is_local(request),
                                  "device": dev.public() if dev else None},
                                 headers={"Cache-Control": "no-store"})

    async def api_pair(self, request):
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Send JSON with Content-Type: application/json.")
        try:
            data = await read_json(request)
            dev, key = self.pair(data.get("code"), data.get("name"), request.headers.get("User-Agent"),
                                 request.remote or "")
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except PermissionError as e:
            return web.json_response({"error": str(e)}, status=429 if "fast" in str(e) else 403)
        resp = web.json_response({"paired": True, "device": dev.public()})
        resp.set_cookie(COOKIE, key, max_age=KEY_DAYS * 86400, httponly=True, samesite="Strict", path="/")
        return resp

    @local_only
    async def api_code(self, request):
        return web.json_response(self.start_code())

    @local_only
    async def api_cancel(self, request):
        self.cancel_code()
        return web.json_response({"ok": True})

    @local_only
    async def api_devices(self, request):
        return web.json_response([d.public() for d in self.devices()])

    @local_only
    async def api_rename(self, request):
        data = await read_json(request)
        return web.json_response(self.rename(request.match_info["id"], data.get("name")).public())

    @local_only
    async def api_unpair(self, request):
        self.unpair(request.match_info["id"])
        return web.json_response([d.public() for d in self.devices()])

    @local_only
    async def api_qr(self, request):
        """A QR code (SVG) for one of this PC's own addresses, for the control page to show."""
        text = request.query.get("text", "")
        if not re.fullmatch(r"https?://[\w.\-:\[\]]+(/[\w\-./#=?&]*)?", text) or len(text) > 200:
            raise ValueError("Only this PC's web addresses can be turned into a QR code")
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, border=2)
        return web.Response(body=img.to_string(), content_type="image/svg+xml",
                            headers={"Cache-Control": "no-store"})
