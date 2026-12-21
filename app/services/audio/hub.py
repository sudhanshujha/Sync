"""One channel's fan-out (ChannelHub) and the audio side of one listening stream (Listener)."""

import itertools
import logging
import struct

from ...core.fanout import Fanout

HEADER = struct.Struct("<d")    # server time (ms) of a chunk's first sample, sent before its PCM

log = logging.getLogger("wavelength")
_join_order = itertools.count()


class Listener:
    """One device listening to a channel, over a core Stream whose lane drops old audio when it's slow."""

    def __init__(self, stream, ip):
        self.stream = stream
        self.ip = ip
        peer = getattr(stream, "peer", None)
        self.device = getattr(peer, "device", "") or ""     # e.g. "iPhone · Safari"
        self.name = getattr(peer, "name", None)             # a paired device's name
        self.joined = next(_join_order)
        self.id = f"l{self.joined}"   # names this device in a room sync
        self.delay_pref = None      # ms this device wants; None until it says
        self.role_pref = "auto"     # auto | both | left | right
        self.role = None            # effective role last sent to it
        self.volume = 1.0           # its volume (0 to 1.5) and mute, as it last reported or the host set them
        self.muted = False

    def push_audio(self, payload: bytes):
        self.stream.send_binary(payload, droppable=True)

    def push_text(self, msg: dict):
        self.stream.send(msg)

    def push_format(self, msg: dict):
        """Audio queued in the old format is useless now: drop it (keep control messages), then send the format."""
        self.stream.flush_media()
        self.stream.send(msg)


class ChannelHub(Fanout):
    """Receives one channel's audio from its source adapter and hands it to the channel's listeners."""

    def __init__(self, loop, pc_name, channel_id, channel_name):
        super().__init__(loop)
        self.pc_name = pc_name
        self.channel_id = channel_id
        self.channel_name = channel_name

    @property
    def listeners(self):
        return self.subscribers

    def format_message(self):
        params = self.format.params
        return {"type": "format", "rate": params["rate"], "channels": params["channels"], "name": self.pc_name,
                "channel": {"id": self.channel_id, "name": self.channel_name}}

    def _on_open(self, fmt):
        if fmt == self.format:
            return
        self.format = fmt
        log.info("[%s] Stream format: %d Hz, %d channels", self.channel_name, fmt.params["rate"],
                 fmt.params["channels"])
        msg = self.format_message()
        for listener in self.listeners:
            listener.push_format(msg)

    def _on_write(self, frame):
        payload = HEADER.pack(frame.ts) + frame.data     # packed once, shared by every listener
        for listener in self.listeners:
            listener.push_audio(payload)

    def add(self, listener):
        self.subscribers.add(listener)
        if self.format is not None:
            listener.push_format(self.format_message())

    def send_text(self, msg: dict):
        for listener in self.listeners:
            listener.push_text(msg)

    def rename(self, name):
        self.channel_name = name

    def close_all(self, code, message=b""):
        for listener in list(self.listeners):
            self.loop.create_task(listener.stream.close(code=code, message=message))
