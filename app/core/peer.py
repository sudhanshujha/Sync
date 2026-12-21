"""Peer: one connection (a browser or another node) and the streams open on it.

Two framings share this code:
  mesh:   /mesh, many streams, envelope protocol (core.protocol).
  legacy: /ws, the Wavelength 1.0 audio socket: exactly one audio stream, bare JSON and bare binary.
"""

import json
import logging

from ..media.clock import server_now_ms
from . import protocol
from .trust import NAMES

log = logging.getLogger("wavelength")

LEGACY_STREAM = 1


class Stream:
    """One open stream: a service talking to one peer. Services keep their own data in `state`."""

    def __init__(self, peer, sid, service, lane):
        self.peer = peer
        self.id = sid
        self.service = service
        self.lane = lane
        self.state = {}

    @property
    def ip(self):
        return self.peer.ip

    @property
    def trust(self):
        return self.peer.trust

    def send(self, msg):
        """msg: a dict, or a callable returning one at the moment it is sent."""
        encode = self.peer.encode_text
        if callable(msg):
            self.lane.push_text(lambda: encode(self.id, msg()))
        else:
            self.lane.push_text(encode(self.id, msg))

    def send_binary(self, payload: bytes, droppable=True):
        self.lane.push_binary(self.peer.encode_binary(self.id, payload), droppable)

    def flush_media(self):
        self.lane.flush_droppable()

    async def close(self, code=1000, message=b""):
        """Close this stream. On the legacy socket that means closing the connection."""
        if self.peer.legacy:
            await self.peer.transport.close(code=code, message=message)
        else:
            self.peer.close_stream(self.id, notify=True, reason=message.decode("utf-8", "replace"))


class Peer:
    def __init__(self, transport, ip, trust, services, legacy=False):
        self.transport = transport
        self.ip = ip
        self.trust = trust
        self.services = services
        self.legacy = legacy
        self.device = ""            # what kind of device, e.g. "iPhone · Safari", for the host's lists
        self.name = None            # a paired device's own name
        self.streams: dict[int, Stream] = {}
        self.control = None if legacy else transport.open_lane("reliable")

    # ---- framing
    def encode_text(self, sid, msg):
        return json.dumps(msg) if self.legacy else protocol.text_frame(sid, msg)

    def encode_binary(self, sid, payload):
        return payload if self.legacy else protocol.binary_frame(sid, payload)

    def send_control(self, msg):
        if self.control is not None:
            self.control.push_text(protocol.text_frame(protocol.CONTROL, msg))

    def hello(self, node):
        self.send_control({"type": "hello", "protocol": protocol.VERSION, "node": node,
                           "trust": NAMES[self.trust], "services": self.services.describe(self.trust)})

    # ---- streams
    def open_stream(self, sid, name, params):
        """Open a stream to a service. Returns the Stream, or raises ValueError with a reason for the peer."""
        if not protocol.is_stream_id(sid) or sid == protocol.CONTROL:
            raise ValueError("bad stream number")
        if sid in self.streams:
            raise ValueError(f"stream {sid} is already open")
        service = self.services.get(name) if isinstance(name, str) else None
        if service is None:
            raise ValueError(f"no service called {name!r}")
        if self.trust < service.trust:
            raise ValueError(f"{name} needs a paired device")
        if not isinstance(params, dict):
            raise ValueError('"params" must be an object')
        stream = Stream(self, sid, service, self.transport.open_lane(service.lane_policy))
        self.streams[sid] = stream
        try:
            service.open(stream, params)
        except Exception:
            del self.streams[sid]
            self.transport.close_lane(stream.lane)
            raise
        return stream

    def close_stream(self, sid, notify=False, reason=""):
        stream = self.streams.pop(sid, None)
        if stream is None:
            return
        try:
            stream.service.close(stream)
        finally:
            self.transport.close_lane(stream.lane)
            if notify:
                self.send_control({"type": "close", "stream": sid, **({"reason": reason} if reason else {})})

    def close_all(self):
        for sid in list(self.streams):
            self.close_stream(sid)

    # ---- incoming
    def on_text(self, text):
        """Route one text frame. Malformed or unknown messages are ignored (legacy) or answered (mesh)."""
        t1 = server_now_ms()
        if self.legacy:
            try:
                msg = json.loads(text)
            except ValueError:
                return
            if not isinstance(msg, dict):
                return
            sid = LEGACY_STREAM
        else:
            try:
                msg = protocol.parse_text(text)
            except ValueError as e:
                self.send_control({"type": "error", "error": str(e)})
                return
            sid = msg.pop("s")

        if msg.get("type") == "ping":          # clock sync works the same on every stream
            self._pong(sid, msg.get("t0"), t1)
            return
        if sid == protocol.CONTROL and not self.legacy:
            self._on_control(msg)
            return
        stream = self.streams.get(sid)
        if stream is not None:
            stream.service.on_text(stream, msg)

    def on_binary(self, data):
        if self.legacy:
            return
        try:
            sid, _flags, payload = protocol.parse_binary(data)
        except ValueError:
            return
        stream = self.streams.get(sid)
        if stream is not None:
            stream.service.on_binary(stream, payload)

    def _pong(self, sid, t0, t1):
        if not isinstance(t0, (int, float)) or isinstance(t0, bool):
            return
        target = self.streams.get(sid)
        reply = lambda: {"type": "pong", "t0": t0, "t1": t1, "t2": server_now_ms()}  # noqa: E731
        if target is not None:
            target.send(reply)
        elif sid == protocol.CONTROL and self.control is not None:
            self.control.push_text(lambda: protocol.text_frame(protocol.CONTROL, reply()))

    def _on_control(self, msg):
        kind = msg.get("type")
        if kind == "open":
            sid = msg.get("stream")
            try:
                stream = self.open_stream(sid, msg.get("svc"), msg.get("params", {}))
            except ValueError as e:
                self.send_control({"type": "error", "stream": sid, "error": str(e)})
                return
            self.send_control({"type": "opened", "stream": sid, "svc": stream.service.name})
        elif kind == "close":
            self.close_stream(msg.get("stream"))
        else:
            self.send_control({"type": "error", "error": f"unknown control message {kind!r}"})
