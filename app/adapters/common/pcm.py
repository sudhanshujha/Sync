"""Pure PCM helpers (no OS APIs) shared by the audio source adapters."""

import numpy as np

SILENCE_PEAK = 4    # |sample| <= 4 (about -78 dBFS) counts as silence


def to_stereo(data: bytes, channels: int) -> bytes:
    """Downmix interleaved int16 PCM to stereo: keep the first two channels, or duplicate mono."""
    if channels == 2:
        return data
    pcm = np.frombuffer(data, dtype="<i2").reshape(-1, channels)
    pcm = np.repeat(pcm, 2, axis=1) if channels == 1 else pcm[:, :2]
    return np.ascontiguousarray(pcm).tobytes()


def is_silent(chunk: bytes, threshold: int = SILENCE_PEAK) -> bool:
    """True if every sample is within +/-threshold (per-app capture sends near-zero noise when quiet)."""
    if not chunk:
        return True
    pcm = np.frombuffer(chunk, dtype="<i2").astype(np.int32)
    return int(np.abs(pcm).max()) <= threshold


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
