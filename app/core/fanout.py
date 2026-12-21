"""Fanout: a MediaSink that hands one source's frames to many subscribers.

Sources call open() and write() from their own thread; Fanout moves the call onto the event loop,
where the subscribers live. Subscribers are MediaSinks too.
"""

from ..media import MediaSink


class Fanout(MediaSink):
    def __init__(self, loop):
        self.loop = loop
        self.subscribers = set()
        self.format = None          # the current MediaFormat, sent to late joiners

    # ---- called from the source thread
    def open(self, fmt):
        self._call(self._on_open, fmt)

    def write(self, frame):
        self._call(self._on_write, frame)

    def _call(self, fn, *args):
        try:
            self.loop.call_soon_threadsafe(fn, *args)
        except RuntimeError:        # loop already closed during shutdown
            pass

    # ---- run on the event loop
    def _on_open(self, fmt):
        if fmt == self.format:
            return
        self.format = fmt
        for sub in self.subscribers:
            sub.open(fmt)

    def _on_write(self, frame):
        for sub in self.subscribers:
            sub.write(frame)

    def add(self, sub):
        self.subscribers.add(sub)
        if self.format is not None:
            sub.open(self.format)

    def remove(self, sub):
        self.subscribers.discard(sub)

    def reset_format(self):
        self.format = None
