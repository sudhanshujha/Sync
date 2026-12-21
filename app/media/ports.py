"""The target interfaces of the Adapter pattern.

Every OS API, library or wire format (the adaptee) is wrapped once in an adapter that implements one
of these. Services and the core only ever see these interfaces, so a new kind of media, a new OS or a
new transport means a new adapter and nothing else.
"""

from abc import ABC, abstractmethod

from .types import Frame, MediaFormat


class MediaSink(ABC):
    """Consumes frames. open() comes first and again whenever the format changes.
    Sources may call these from their own thread; a sink that needs the event loop hands over itself."""

    @abstractmethod
    def open(self, fmt: MediaFormat) -> None: ...

    @abstractmethod
    def write(self, frame: Frame) -> None: ...

    def close(self) -> None:
        """The source has stopped for good. Optional."""

    def available(self) -> tuple[bool, str]:
        return True, ""


class MediaSource(ABC):
    """Produces frames into a sink.

    Contract (checked by tests/test_adapter_contract.py for every source):
      - start(sink) returns at once; the work happens elsewhere (a thread, a callback).
      - stop() is safe to call at any time and more than once; stop(wait=True) waits for the work to end.
      - status is plain words for the UI: "Idle", "Capturing Speakers", "Error: ...".
      - running is True between start() and stop().
    """

    status: str = "Idle"

    @property
    @abstractmethod
    def running(self) -> bool: ...

    @abstractmethod
    def start(self, sink: MediaSink) -> None: ...

    @abstractmethod
    def stop(self, wait: bool = False, timeout: float = 3.0) -> None: ...

    def available(self) -> tuple[bool, str]:
        return True, ""


class Transform(MediaSink):
    """A sink that turns frames into other frames for a downstream sink (resample, encode, chunk)."""

    def __init__(self, downstream: MediaSink):
        self.downstream = downstream


class Transport(ABC):
    """Moves messages to one peer over some wire: WebSocket now, a WebRTC data channel later.

    Each stream to that peer gets its own Lane (app.media.lanes), whose policy decides what happens when
    the peer is slow. The transport's send loop takes turns between lanes, so a busy audio stream
    can't starve a file transfer or a key press.
    """

    @abstractmethod
    def open_lane(self, policy: str = "latest", size: int | None = None): ...

    @abstractmethod
    def close_lane(self, lane) -> None: ...

    @abstractmethod
    async def run(self) -> None:
        """The send loop. Returns when the connection is gone."""

    @abstractmethod
    async def close(self, code: int = 1000, message: bytes = b"") -> None: ...


class OutputControl(ABC):
    """This device's own speakers or screen: mute them while other devices play."""

    # False when muting stops capture of everything too (Windows loopback hears the muted speakers);
    # True when capture goes on (a macOS process tap mutes after hearing).
    keeps_everything = False

    @abstractmethod
    def is_muted(self) -> bool | None: ...

    @abstractmethod
    def set(self, on: bool) -> None: ...

    def restore(self) -> None:
        """Put things back as they were before set() was first called."""
