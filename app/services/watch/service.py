"""Watch together: one video playing in step on every screen in the party.

It can come from three places:
- the home drive: every screen streams the file from the host;
- YouTube: every screen plays it in YouTube's own embedded player, which this page steers;
- somewhere else, like Netflix or Prime Video, which no web page may control: each person plays it in their own
  app, on their own account, and Wavelength gives everyone the same countdown and clock to start, pause and
  check against.


The host picks a video and plays, pauses and seeks it from the control page. Everyone in the party (and the
laptop or a projector's browser) opens /watch, which plays the same video at the same moment. The host's clock
is the reference: the state is "at host time `at` the video was at `position` and was playing (or paused)", so
each screen works out where it should be right now and nudges its own player there. Nothing is copied to the
phones; they stream the file from the host, and only that one file, and only while it's on.
"""

import asyncio
import mimetypes
import os
import re
import time
from urllib.parse import parse_qs, urlsplit

from aiohttp import web

from app.core.http import NotFound, local_only, read_json, same_origin
from app.core.party import can_host, hosts_only, member
from app.core.services import Service
from app.core.trust import LOCAL
from app.services.files.service import kind_of

SEEN_S = 6.0                # a screen that polled this recently counts as watching
MAX_COUNTDOWN_S = 10
APPS = ("Netflix", "Prime Video", "Disney+ Hotstar", "JioCinema", "Apple TV+", "Another app")
_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def youtube_id(link):
    """The 11-character video id in a YouTube link (watch, youtu.be, shorts, embed, live, music), or ValueError."""
    link = str(link or "").strip()
    if _YT_ID.match(link):
        return link
    try:
        url = urlsplit(link if "//" in link else "https://" + link)
    except ValueError:
        url = None
    host = (url.hostname or "").lower() if url else ""
    if host.startswith("www.") or host.startswith("m."):
        host = host.split(".", 1)[1]
    vid = None
    if host == "youtu.be":
        vid = url.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "music.youtube.com", "youtube-nocookie.com"):
        parts = [p for p in url.path.split("/") if p]
        if parts[:1] == ["watch"]:
            vid = (parse_qs(url.query).get("v") or [""])[0]
        elif len(parts) >= 2 and parts[0] in ("shorts", "embed", "live", "v"):
            vid = parts[1]
    if not vid or not _YT_ID.match(vid):
        raise ValueError("That isn't a YouTube video link. Copy it from the Share button on YouTube.")
    return vid


def start_at(link):
    """Where a YouTube link says to start (?t=90, ?t=1m30s), in seconds."""
    try:
        t = (parse_qs(urlsplit(str(link)).query).get("t") or ["0"])[0]
    except ValueError:
        return 0.0
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", t)
    if not m:
        return 0.0
    h, mi, sec = (int(x or 0) for x in m.groups())
    return float(h * 3600 + mi * 60 + sec)


def clean_title(value, fallback):
    title = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", "", str(value or ""))).strip()[:100]
    return title or fallback


def clean_position(value, duration=None):
    try:
        pos = float(value)
    except (TypeError, ValueError):
        raise ValueError("position is a number of seconds")
    if pos != pos or pos < 0:                      # NaN or negative
        pos = 0.0
    if duration:
        pos = min(pos, duration)
    return round(pos, 3)


class WatchService(Service):
    name = "watch"
    trust = LOCAL            # no streams; only its HTTP routes are used

    def __init__(self, door=None, pairing=None, files=None, host_name="Host", now=time.time):
        self.door, self.pairing, self.files, self.host_name, self.now = door, pairing, files, host_name, now
        self.kind = None                # "file", "youtube" or "elsewhere"; None when nothing is on
        self.title = None
        self.path = None                # path inside the home drive
        self.real = None
        self.youtube = None             # YouTube video id
        self.app = None                 # for "elsewhere": Netflix, Prime Video...
        self.begun = False
        self.playing = False
        self.position = 0.0             # seconds into the video at host time `at`
        self.at = 0.0
        self.duration = None
        self.seq = 0                    # bumps on every change, so screens notice a jump at once
        self.video_id = 0               # changes with each new video, so players don't reuse a cached one
        self._seen = {}                 # who key -> (name, emoji, last poll)

    # ---- state changes (host)
    def start(self, rel):
        if self.files is None:
            raise NotFound("The home drive is off")
        real = self.files.resolve(rel)                      # NotFound if it isn't in the drive
        if kind_of(real) != "video":
            raise ValueError("Pick a video")
        self._begin("file", os.path.splitext(os.path.basename(str(rel)))[0])
        self.path, self.real = str(rel), real

    def start_youtube(self, link):
        vid = youtube_id(link)
        self._begin("youtube", None)
        self.youtube, self.position = vid, start_at(link)

    def start_elsewhere(self, title, app):
        if app not in APPS:
            raise ValueError("Pick where it's playing: " + ", ".join(APPS))
        self._begin("elsewhere", clean_title(title, "Something on " + app))
        self.app = app

    def _begin(self, kind, title):
        self.kind, self.title = kind, title
        self.path = self.real = self.youtube = self.app = None
        self.duration, self.playing, self.position, self.at = None, False, 0.0, self.now()
        self.begun = False              # has anyone pressed play yet
        self._seen.clear()
        self._bump()
        self.video_id = self.seq

    @property
    def on(self):
        return self.kind is not None

    def where(self, now=None):
        """Seconds into the video right now."""
        now = now or self.now()
        if not self.playing or now < self.at:              # paused, or still counting down
            return self.position
        pos = self.position + (now - self.at)
        return min(pos, self.duration) if self.duration else pos

    def play(self, position=None, countdown=0):
        """countdown: start this many seconds from now, so everyone can press play on the same GO."""
        self._need()
        self.position = clean_position(self.where() if position is None else position, self.duration)
        if position is None and self.duration and self.position >= self.duration - 0.5:
            self.position = 0.0                          # at the end: Play starts it again
        try:
            countdown = min(MAX_COUNTDOWN_S, max(0.0, float(countdown or 0)))
        except (TypeError, ValueError):
            countdown = 0.0
        self.at, self.playing, self.begun = self.now() + countdown, True, True
        self._bump()

    def pause(self, position=None):
        self._need()
        self.position = clean_position(self.where() if position is None else position, self.duration)
        self.at, self.playing = self.now(), False
        self._bump()

    def seek(self, position):
        self._need()
        self.position, self.at = clean_position(position, self.duration), self.now()
        self._bump()

    def set_duration(self, seconds):
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            return
        if self.on and self.kind != "elsewhere" and seconds == seconds and 0 < seconds < 100 * 3600:
            self.duration = round(seconds, 3)

    def stop(self):
        self.kind = self.title = self.path = self.real = self.youtube = self.app = None
        self.playing, self.position, self.duration = False, 0.0, None
        self._seen.clear()
        self._bump()

    def _need(self):
        if not self.on:
            raise NotFound("Nothing is on: pick a video first")

    def _bump(self):
        self.seq += 1

    # ---- what screens see
    def _answer(self):
        return {**self.public(), "control": True}

    def watching(self):
        now = self.now()
        return [{"name": n, "emoji": e} for key, (n, e, t) in self._seen.items() if now - t < SEEN_S]

    def public(self, viewer=None):
        """viewer: who is asking; they count as a screen watching. None for a peek."""
        now = self.now()
        if viewer is not None and self.on:
            self._seen[viewer[0]] = (viewer[1], viewer[2], now)
        out = {"on": self.on, "seq": self.seq, "now": now,
               "host": viewer is None or viewer[0] == "host"}
        if self.on:
            out.update({"kind": self.kind, "title": self.title or "A YouTube video", "playing": self.playing,
                        "position": self.position, "at": self.at, "duration": self.duration,
                        "begun": self.begun, "watching": self.watching()})
            if self.kind == "file":
                out.update({"path": self.path, "src": f"/watch/video?v={self.video_id}"})
            elif self.kind == "youtube":
                out["youtube"] = self.youtube
            else:
                out["app"] = self.app
        return out

    # ---- Service
    async def state(self):
        return {"watch": {"on": self.on, "kind": self.kind, "title": self.public().get("title"),
                          "playing": self.playing, "watching": len(self.watching()) if self.on else 0}}

    def routes(self):
        return [("GET", "/watch", self.page),
                ("GET", "/watch/video", self.video),
                ("GET", "/api/watch", self.api_get),
                ("GET", "/api/watch/videos", self.api_videos),
                ("POST", "/api/watch/start", self.api_start),
                ("POST", "/api/watch/play", self.api_play),
                ("POST", "/api/watch/pause", self.api_pause),
                ("POST", "/api/watch/seek", self.api_seek),
                ("POST", "/api/watch/stop", self.api_stop),
                ("POST", "/api/watch/duration", self.api_duration)]

    async def page(self, request):
        from app.core.gateway import web_dir
        return web.FileResponse(os.path.join(web_dir(), "watch.html"), headers={"Cache-Control": "no-store"})

    def _who(self, request):
        try:
            return member(request, self.door, self.pairing, self.host_name)
        except PermissionError as e:
            raise web.HTTPForbidden(text=str(e))

    async def api_get(self, request):
        who = self._who(request)
        out = self.public(None if request.query.get("peek") else who)   # peek: the control or party page
        out["host"] = who[0] == "host"
        out["control"] = can_host(request, self.door)
        return web.json_response(out, headers={"Cache-Control": "no-store"})

    async def video(self, request):
        self._who(request)
        if self.kind != "file" or not self.real or not os.path.isfile(self.real):
            raise web.HTTPNotFound(text="Nothing is on")
        ctype = mimetypes.guess_type(self.real)[0] or "application/octet-stream"
        if self.real.lower().endswith(".mov"):
            ctype = "video/quicktime"
        return web.FileResponse(self.real, headers={"Content-Type": ctype, "Cache-Control": "private, max-age=600",
                                                    "X-Content-Type-Options": "nosniff"})   # answers Range: seeks

    @hosts_only
    async def api_videos(self, request):
        if self.files is None:
            return web.json_response({"videos": [], "folder": None})
        items = await asyncio.to_thread(self.files.listing)
        return web.json_response({"folder": self.files.folder,
                                  "videos": [i for i in items if i["kind"] == "video"]},
                                 headers={"Cache-Control": "no-store"})

    async def _body(self, request):
        return await read_json(request) if request.can_read_body else {}

    @hosts_only
    async def api_start(self, request):
        body = await self._body(request)
        if body.get("youtube"):
            self.start_youtube(body["youtube"])
        elif body.get("app"):
            self.start_elsewhere(body.get("title"), body["app"])
        else:
            self.start(body.get("path"))
        return web.json_response(self._answer())

    @hosts_only
    async def api_play(self, request):
        body = await self._body(request)
        self.play(body.get("position"), body.get("countdown"))
        return web.json_response(self._answer())

    @hosts_only
    async def api_pause(self, request):
        self.pause((await self._body(request)).get("position"))
        return web.json_response(self._answer())

    @hosts_only
    async def api_seek(self, request):
        self.seek((await self._body(request)).get("position"))
        return web.json_response(self._answer())

    @hosts_only
    async def api_stop(self, request):
        self.stop()
        return web.json_response(self._answer())

    async def api_duration(self, request):
        """Any screen in the party reports the length once its player knows it (the host has no video parser)."""
        self._who(request)
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="Send JSON with Content-Type: application/json.")
        if not same_origin(request):
            raise web.HTTPForbidden(text="Cross-site request refused.")
        try:
            body = await read_json(request)
        except ValueError:
            body = {}
        if self.duration is None:
            self.set_duration(body.get("seconds"))
        if self.kind == "youtube" and not self.title and body.get("title"):
            self.title = clean_title(body["title"], None)       # YouTube's own title, from the first player
        return web.json_response({"duration": self.duration, "title": self.title})
