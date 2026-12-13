"""Fan-out: hands audio from one channel's capture thread to every listener of that channel."""

import asyncio
import itertools
import json
import logging
import struct

QUEUE_CHUNKS = 25               # per-listener backlog: ~500 ms of 20 ms chunks
HEADER = struct.Struct("<d")    # server time (ms) of a chunk's first sample, sent before its PCM

log = logging.getLogger("wavelength")
_join_order = itertools.count()


class Listener:
    """One connected browser. Its queue never grows past QUEUE_CHUNKS.
    Queue items: bytes (audio, may be dropped), str (a text message) or ("pong", t0, t1)."""

    def __init__(self, ws, ip):
        self.ws = ws
        self.ip = ip
        self.queue = asyncio.Queue(maxsize=QUEUE_CHUNKS)
        self.joined = next(_join_order)
        self.delay_pref = None      # ms this device wants; None until it says
        self.role_pref = "auto"     # auto | both | left | right
        self.role = None            # effective role last sent to it

    def _make_room(self):
        # Slow client: drop its oldest *audio* chunk so it never builds up delay.
        # Control items (text, pongs) are never dropped unless the queue holds nothing else.
        q = self.queue
        items = [q.get_nowait() for _ in range(q.qsize())]
        for i, item in enumerate(items):
            if isinstance(item, bytes):
                del items[i]
                break
        else:
            del items[0]
        for item in items:
            q.put_nowait(item)

    def push_audio(self, chunk: bytes):
        if self.queue.full():
            self._make_room()
        self.queue.put_nowait(chunk)

    def _push_control(self, item):
        if self.queue.full():
            self._make_room()
        self.queue.put_nowait(item)

    def push_text(self, text: str):
        self._push_control(text)

    def push_pong(self, t0, t1):
        """Queue a clock-sync reply; the sender adds t2 at the moment it actually sends it."""
        self._push_control(("pong", t0, t1))

    def push_format(self, text: str):
        # Audio queued in the old format is useless now: drop it (keep control items), then queue the format.
        q = self.queue
        kept = [item for item in [q.get_nowait() for _ in range(q.qsize())] if not isinstance(item, bytes)]
        for item in kept:
            q.put_nowait(item)
        self.push_text(text)


class Hub:
    """Receives audio for one channel from its source thread and hands it to that channel's listeners."""

    def __init__(self, loop, pc_name, channel_id, channel_name):
        self.loop = loop
        self.pc_name = pc_name
        self.channel_id = channel_id
        self.channel_name = channel_name
        self.listeners = set()
        self.format = None          # (rate, channels) of the current stream
        self.format_text = None

    # ---- called from the source thread
    def publish_format(self, rate, channels=2):
        self._call(self._on_format, int(rate), int(channels))

    def publish_audio(self, chunk: bytes, ts: float):
        self._call(self._on_audio, HEADER.pack(ts) + chunk)

    def _call(self, fn, *args):
        try:
            self.loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:        # loop already closed during shutdown
            pass

    # ---- run on the asyncio loop
    def _format_json(self):
        rate, channels = self.format
        return json.dumps({"type": "format", "rate": rate, "channels": channels, "name": self.pc_name,
                           "channel": {"id": self.channel_id, "name": self.channel_name}})

    def _on_format(self, rate, channels):
        if self.format == (rate, channels):
            return
        self.format = (rate, channels)
        self.format_text = self._format_json()
        log.info("[%s] Stream format: %d Hz, %d channels", self.channel_name, rate, channels)
        for listener in self.listeners:
            listener.push_format(self.format_text)

    def _on_audio(self, payload):
        for listener in self.listeners:
            listener.push_audio(payload)

    def add(self, listener):
        self.listeners.add(listener)
        if self.format_text:
            listener.push_format(self.format_text)

    def remove(self, listener):
        self.listeners.discard(listener)

    def send_text(self, text):
        for listener in self.listeners:
            listener.push_text(text)

    def rename(self, name):
        self.channel_name = name
        if self.format:
            self.format_text = self._format_json()

    def reset_format(self):
        self.format = None
        self.format_text = None

    def close_all(self, code, message=b""):
        for listener in list(self.listeners):
            self.loop.create_task(listener.ws.close(code=code, message=message))
