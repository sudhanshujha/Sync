"""Fake adapters for tests: a sink that records everything and a source you drive by hand."""

import threading

from ...media import MediaSink, MediaSource


class RecordingSink(MediaSink):
    def __init__(self):
        self.formats, self.frames, self.closed = [], [], False
        self.got_frame = threading.Event()

    def open(self, fmt):
        self.formats.append(fmt)

    def write(self, frame):
        self.frames.append(frame)
        self.got_frame.set()

    def close(self):
        self.closed = True


class ManualSource(MediaSource):
    """Starts and stops instantly; push() sends whatever a test wants."""

    def __init__(self, fmt=None):
        self.fmt = fmt
        self.sink = None
        self.status = "Idle"
        self.starts = self.stops = 0
        self._running = False

    @property
    def running(self):
        return self._running

    def start(self, sink):
        self.sink = sink
        self._running = True
        self.starts += 1
        self.status = "Running"
        if self.fmt is not None:
            sink.open(self.fmt)

    def stop(self, wait=False, timeout=3.0):
        self._running = False
        self.stops += 1
        self.status = "Idle"

    def push(self, frame):
        if self._running:
            self.sink.write(frame)
