"""What flows through every pipeline: a MediaFormat once, then Frames."""

from dataclasses import dataclass, field

# Kinds of media. A source and a sink can be connected when their kinds match.
AUDIO, VIDEO, TEXT, FILE, INPUT, INFO = "audio", "video", "text", "file", "input", "info"
KINDS = frozenset({AUDIO, VIDEO, TEXT, FILE, INPUT, INFO})


@dataclass(frozen=True)
class MediaFormat:
    """kind: one of KINDS. codec: how the data is encoded ("pcm_s16le", "json", ...).
    params: settings for that codec, e.g. {"rate": 48000, "channels": 2} for PCM audio."""

    kind: str
    codec: str
    params: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.kind not in KINDS:
            raise ValueError(f"unknown media kind {self.kind!r}")

    def __hash__(self):
        return hash((self.kind, self.codec, tuple(sorted(self.params.items()))))


def pcm_format(rate: int, channels: int = 2) -> MediaFormat:
    """Interleaved signed 16-bit little-endian PCM, the format every audio source produces today."""
    return MediaFormat(AUDIO, "pcm_s16le", {"rate": int(rate), "channels": int(channels)})


@dataclass(frozen=True)
class Frame:
    """One piece of media. ts: server-clock ms of its first sample for timed media, else None.
    data: bytes for binary media, a dict for structured media such as info. meta: small extras."""

    kind: str
    data: object
    ts: float | None = None
    meta: dict = field(default_factory=dict)
