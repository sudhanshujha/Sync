"""ToneSource: a generated test tone. Lets the whole pipeline run on any OS (--test-tone)."""

import logging
import math
import time
from array import array

from ..base import PcmSource
from .pcm import to_bytes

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
        w_tone, w_beep, beep_len = 2 * math.pi * self.freq / rate, 2 * math.pi * 880 / rate, rate * 0.08
        sin = math.sin
        while not stop.is_set():
            mono = [int(32767 * (0.35 * sin(w_beep * i) if i % rate < beep_len else 0.15 * sin(w_tone * i)))
                    for i in range(n, n + frames)]
            pcm = array("h", bytes(frames * 4))
            pcm[0::2] = pcm[1::2] = array("h", mono)
            self.emit(stop, to_bytes(pcm))
            n += frames
            delay = start + n / rate - time.monotonic()
            if delay > 0:
                stop.wait(delay)


def tone_presets():
    """What the control page can add in --test-tone mode, in place of real apps."""
    return [{"label": f"Tone {hz} Hz", "source": {"kind": "tone", "freq": hz}, "active": True}
            for hz in (330, 550, 880)]
