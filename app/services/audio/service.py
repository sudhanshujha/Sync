"""AudioService: plugs channels into the core. Streams to it are listeners; its routes run /control."""

import asyncio
import json
import logging
import os

from aiohttp import web

from ...core.http import local_only, read_json
from ...core.services import Service
from ...core.trust import GUEST
from .hub import Listener
from .room_sync import RoomSync

log = logging.getLogger("wavelength")


class AudioService(Service):
    name = "audio"
    version = 1
    trust = GUEST           # anyone on the Wi-Fi may listen; managing channels is local-only
    lane_policy = "latest"

    def __init__(self, manager, speaker=None, list_sources=None, on_air_path=None):
        """manager: ChannelManager. speaker: an OutputControl for this PC's speakers, or None.
        list_sources: () -> the apps the control page may pick from.
        on_air_path: where to remember On air / Just me (onair.json). Without one (test mode) it starts On air;
        with one, it starts as Just me until the host taps On air the first time, so nothing goes out by surprise."""
        self.manager = manager
        self.speaker = speaker
        self.list_sources = list_sources or (lambda: [])
        self.room_sync = RoomSync(manager)
        self.on_air_path = on_air_path
        self.manager.set_on_air(self._load_on_air(), fade=False)

    def _load_on_air(self):
        if self.on_air_path is None:
            return True
        try:
            with open(self.on_air_path, encoding="utf-8") as f:
                return json.load(f).get("onAir") is True
        except (OSError, ValueError, AttributeError):
            return False

    def _save_on_air(self):
        if self.on_air_path is None:
            return
        try:
            os.makedirs(os.path.dirname(self.on_air_path) or ".", exist_ok=True)
            tmp = self.on_air_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"onAir": self.manager.on_air}, f)
            os.replace(tmp, self.on_air_path)
        except OSError as e:
            log.error("Couldn't save On air: %s", e)

    def describe(self):
        return {"channels": self.manager.public_list()}

    # ---- streams: one per listening device
    def open(self, stream, params):
        channel = self.manager.resolve(str(params.get("channel") or ""))
        listener = Listener(stream, stream.ip)
        stream.state.update(channel=channel, listener=listener)
        self.manager.join(channel, listener)
        log.info("Listener connected: %s -> %s (%d listening)", listener.ip, channel.name,
                 len(channel.hub.listeners))

    def on_text(self, stream, msg):
        if msg.get("type") == "prefs":
            self.manager.update_prefs(stream.state["channel"], stream.state["listener"],
                                      delay=msg.get("delay"), role=msg.get("role"),
                                      volume=msg.get("volume"), muted=msg.get("muted"))

    def close(self, stream):
        channel, listener = stream.state.get("channel"), stream.state.get("listener")
        if channel is None:
            return
        self.manager.leave(channel, listener)
        log.info("Listener disconnected: %s (%s, %d listening)", listener.ip, channel.name,
                 len(channel.hub.listeners))

    # ---- control page
    async def state(self):
        state = self.manager.state()
        state["silenced"] = None if self.speaker is None else await asyncio.to_thread(self.speaker.is_muted)
        state["silenceKeepsEverything"] = bool(getattr(self.speaker, "keeps_everything", False))
        return state

    def routes(self):
        return [("GET", "/api/channels", self.api_channels),
                ("GET", "/api/apps", self.api_apps),
                ("POST", "/api/channels", self.api_create),
                ("PATCH", "/api/channels/{id}", self.api_update),
                ("DELETE", "/api/channels/{id}", self.api_delete),
                ("POST", "/api/silence", self.api_silence),
                ("POST", "/api/on-air", self.api_on_air),
                ("POST", "/api/sync", self.api_sync),
                ("POST", "/api/sync/apply", self.api_sync_apply),
                ("POST", "/api/listeners/{id}/volume", self.api_volume)]

    async def api_channels(self, request):
        return web.json_response(self.manager.public_list())

    @local_only
    async def api_apps(self, request):
        try:
            sources = await asyncio.to_thread(self.list_sources)
        except Exception as e:
            log.warning("Couldn't list apps: %s", e)
            sources = []
        return web.json_response(sources)

    @local_only
    async def api_create(self, request):
        data = await read_json(request)
        return web.json_response(self.manager.create(data.get("name"), data.get("source")), status=201)

    @local_only
    async def api_update(self, request):
        data = await read_json(request)
        return web.json_response(self.manager.update(request.match_info["id"], name=data.get("name"),
                                                     source=data.get("source")))

    @local_only
    async def api_delete(self, request):
        self.manager.delete(request.match_info["id"])
        return web.json_response({"ok": True})

    @local_only
    async def api_silence(self, request):
        data = await read_json(request)
        on = data.get("on")
        if not isinstance(on, bool):
            raise ValueError('"on" must be true or false')
        if self.speaker is None:
            return web.json_response({"error": "Silencing the speakers isn't available here"}, status=409)
        await asyncio.to_thread(self.speaker.set, on)
        return web.json_response({"silenced": await asyncio.to_thread(self.speaker.is_muted)})

    @local_only
    async def api_on_air(self, request):
        data = await read_json(request)
        on = data.get("on")
        if not isinstance(on, bool):
            raise ValueError('"on" must be true or false')
        self.manager.set_on_air(on)
        self._save_on_air()
        return web.json_response({"onAir": self.manager.on_air})

    @local_only
    async def api_sync(self, request):
        return web.json_response(self.room_sync.start())

    @local_only
    async def api_sync_apply(self, request):
        data = await read_json(request)
        return web.json_response(self.room_sync.apply(data.get("adjust")))

    @local_only
    async def api_volume(self, request):
        data = await read_json(request)
        return web.json_response(self.manager.set_volume(request.match_info["id"], volume=data.get("volume"),
                                                         muted=data.get("muted")))

    def shutdown(self):
        self.manager.stop_all()
        if self.speaker is not None:
            self.speaker.restore()
