"""Shared bases for source adapters that do their work on a thread."""

import logging
import threading

from ..media import MediaFormat, MediaSink, MediaSource
from ..media.clock import server_now_ms
from ..media.types import AUDIO, Frame, pcm_format
from .common.pcm import Stamper

RETRY_SECONDS = 3

log = logging.getLogger("wavelength")


class ThreadedSource(MediaSource):
    """Runs run(stop) on a daemon thread. start() and stop() never block unless stop(wait=True)."""

    name = "source"

    def __init__(self):
        self.status = "Idle"
        self.sink: MediaSink | None = None
        self._stop = threading.Event()
        self._thread = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self, sink):
        self.sink = sink
        if self.running:
            return
        self._stop = threading.Event()      # fresh event: an old thread that is still exiting stays stopped
        self.status = "Starting"
        self._thread = threading.Thread(target=self._main, args=(self._stop,), name=self.name, daemon=True)
        self._thread.start()

    def stop(self, wait=False, timeout=3.0):
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(timeout)
        self.status = "Idle"

    def open_format(self, fmt: MediaFormat):
        self.sink.open(fmt)

    def write(self, stop, frame: Frame):
        """Hand a frame to the sink, unless this thread has been told to stop."""
        if not stop.is_set():
            self.sink.write(frame)

    def _main(self, stop):
        try:
            self.run(stop)
        except Exception as e:
            log.exception("%s failed", self.name)
            self.status = f"Error: {e}"

    def run(self, stop):
        raise NotImplementedError


class PcmSource(ThreadedSource):
    """A threaded source of 16-bit stereo PCM. Gives each chunk a smooth server-clock timestamp."""

    def __init__(self):
        super().__init__()
        self._stamper = None

    def publish_format(self, rate, channels=2):
        """Announce the stream format and restart timestamps for it."""
        self._stamper = Stamper(rate)
        self.open_format(pcm_format(rate, channels))

    def emit(self, stop, chunk: bytes):
        """Timestamp a PCM chunk and hand it on."""
        if stop.is_set():
            return
        now = server_now_ms()
        ts = self._stamper.stamp(now, len(chunk) // 4) if self._stamper else now
        self.write(stop, Frame(AUDIO, chunk, ts))
