"""SystemService: this device's inventory, from the SystemInfoSource adapter.

Phase 1 shows it only on the control page (local) and to LOCAL peers; it opens to paired devices in
phase 2, which is when the combined inventory across devices appears. It needs no change to the core:
a new kind of media (info) is one source adapter plus this file.
"""

import asyncio
import logging

from aiohttp import web

from ...core.fanout import Fanout
from ...core.http import local_only
from ...core.services import Service
from ...core.trust import PAIRED
from ...media import MediaSink

log = logging.getLogger("wavelength")


class _Latest(MediaSink):
    """Keeps the newest reading and wakes anyone waiting for the first one."""

    def __init__(self):
        self.frame = None
        self.ready = asyncio.Event()

    def open(self, fmt):
        pass

    def write(self, frame):
        self.frame = frame
        self.ready.set()


class _StreamSink(MediaSink):
    def __init__(self, stream):
        self.stream = stream

    def open(self, fmt):
        self.stream.send({"type": "format", "kind": fmt.kind, "codec": fmt.codec, **fmt.params})

    def write(self, frame):
        self.stream.send({"type": "info", "data": frame.data, "at": frame.meta.get("at")})


class SystemService(Service):
    name = "system"
    version = 1
    trust = PAIRED
    lane_policy = "reliable"

    def __init__(self, loop, registry):
        """registry: the AdapterRegistry, used for the info source and to list what works here."""
        self.registry = registry
        self.fanout = Fanout(loop)
        self.latest = _Latest()
        self.fanout.add(self.latest)
        self.source = None

    def _ensure_running(self):
        if self.source is None:
            ok, why = self.registry.available("source", "info", "system")
            if not ok:
                raise ValueError(why)
            self.source = self.registry.create("source", "info", "system")
        if not self.source.running:
            self.source.start(self.fanout)

    def describe(self):
        return {"kinds": ["info"]}

    def open(self, stream, params):
        self._ensure_running()
        sink = _StreamSink(stream)
        stream.state["sink"] = sink
        self.fanout.add(sink)
        if self.latest.frame is not None:
            sink.write(self.latest.frame)

    def close(self, stream):
        self.fanout.remove(stream.state.get("sink"))

    def routes(self):
        return [("GET", "/api/system", self.api_system)]

    @local_only
    async def api_system(self, request):
        try:
            self._ensure_running()
            await asyncio.wait_for(self.latest.ready.wait(), timeout=5)
            info = self.latest.frame.data
        except (ValueError, asyncio.TimeoutError) as e:
            info = None
            log.warning("System info isn't available: %s", e or "timed out")
        adapters = await asyncio.to_thread(self.registry.describe)
        return web.json_response({"system": info, "adapters": adapters})

    def shutdown(self):
        if self.source is not None:
            self.source.stop(wait=True)
