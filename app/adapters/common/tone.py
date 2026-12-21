"""ToneSource: a generated test tone. Lets the whole pipeline run on any OS (--test-tone)."""

import logging
import math
import time

import numpy as np

from ..base import PcmSource

TONE_RATE = 48000

log = logging.getLogger("wavelength")


class ToneSource(PcmSource):
    """A quiet sine (220 Hz by default) with a short 880 Hz beep at the start of every second."""

    name = "test-tone"

    def __init__(self, freq=220, rate=TONE_RATE):
        super().__init__()
        self.freq = freq
        self.rate = rate

    def run(self, stop):
        rate = self.rate
        frames = rate // 50
        self.publish_format(rate, 2)
        self.status = f"Playing a {self.freq:g} Hz test tone"
        log.info("Test tone: %g Hz at %d Hz stereo, beep every second", self.freq, rate)
        n = 0
        start = time.monotonic()
        while not stop.is_set():
            idx = np.arange(n, n + frames)
            t = idx / rate
            wave = 0.15 * np.sin(2 * math.pi * self.freq * t)
            beep = (idx % rate) < rate * 0.08
            wave = np.where(beep, 0.35 * np.sin(2 * math.pi * 880 * t), wave)
            pcm = (wave * 32767).astype("<i2")
            self.emit(stop, np.repeat(pcm[:, None], 2, axis=1).tobytes())
            n += frames
            delay = start + n / rate - time.monotonic()
            if delay > 0:
                stop.wait(delay)


def tone_presets():
    """What the control page can add in --test-tone mode, in place of real apps."""
    return [{"label": f"Tone {hz} Hz", "source": {"kind": "tone", "freq": hz}, "active": True}
            for hz in (330, 550, 880)]
