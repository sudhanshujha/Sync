"""Pure PCM helpers (no OS APIs) shared by the audio source adapters.

Plain Python (the array module), no numpy: numpy's native code doesn't load on every Android version, and these
run on 20 ms blocks, which is fast enough without it.
"""

import sys
from array import array

SILENCE_PEAK = 4    # |sample| <= 4 (about -78 dBFS) counts as silence


def to_stereo(data: bytes, channels: int) -> bytes:
    """Downmix interleaved int16 PCM to stereo: keep the first two channels, or duplicate mono."""
    if channels == 2:
        return data
    pcm = samples(data)
    frames = len(pcm) // channels
    out = array("h", bytes(frames * 4))
    out[0::2] = pcm[0:frames * channels:channels]
    out[1::2] = pcm[(1 if channels > 1 else 0):frames * channels:channels]
    return to_bytes(out)


def is_silent(chunk: bytes, threshold: int = SILENCE_PEAK) -> bool:
    """True if every sample is within +/-threshold (per-app capture sends near-zero noise when quiet)."""
    if not chunk:
        return True
    pcm = samples(chunk)
    return max(pcm) <= threshold and min(pcm) >= -threshold


def samples(data: bytes) -> array:
    """Little-endian int16 bytes as an array of ints (a trailing odd byte is dropped)."""
    pcm = array("h", data[:len(data) // 2 * 2])
    if sys.byteorder == "big":
        pcm.byteswap()
    return pcm


def to_bytes(pcm: array) -> bytes:
    if sys.byteorder == "big":
        pcm = array("h", pcm)
        pcm.byteswap()
    return pcm.tobytes()


class Rechunker:
    """Re-cuts a byte stream into fixed-size chunks, e.g. 960 stereo int16 frames = 20 ms at 48 kHz."""

    def __init__(self, frames: int, channels: int = 2):
        self.size = frames * channels * 2
        self._buf = bytearray()

    def feed(self, data: bytes) -> list:
        self._buf += data
        out = []
        while len(self._buf) >= self.size:
            out.append(bytes(self._buf[:self.size]))
            del self._buf[:self.size]
        return out


class Stamper:
    """Smooth, gap-aware timestamps for a continuous stream: ts = anchor + frames_so_far / rate.
    Each chunk gently pulls the anchor toward its measured start (gain), and a chunk more than
    max_error_ms from its expected time (sound resuming after silence, a stall) re-anchors."""

    def __init__(self, rate, gain=0.01, max_error_ms=100.0):
        self.rate = rate
        self.gain = gain
        self.max_error_ms = max_error_ms
        self.reset()

    def reset(self):
        self._anchor = None
        self._frames = 0

    def stamp(self, now_ms, frames):
        """now_ms: when the chunk's last sample arrived. Returns the server time of its first sample."""
        start = now_ms - frames * 1000.0 / self.rate
        if self._anchor is None:
            self._anchor, self._frames = start, 0
        else:
            err = start - (self._anchor + self._frames * 1000.0 / self.rate)
            if abs(err) > self.max_error_ms:
                self._anchor, self._frames = start, 0
            else:
                self._anchor += err * self.gain
        ts = self._anchor + self._frames * 1000.0 / self.rate
        self._frames += frames
        return ts
