"""AndroidSystemAudioSource: what this phone plays, through Android's playback capture (Android 10+).

The capture itself is Kotlin (android/.../CaptureBridge.kt): the app asks the person to allow "sharing" once,
then records the phone's media sound. Python runs inside the same app (Chaquopy) and pulls 20 ms blocks of
16-bit stereo PCM from it. Apps can opt out of being captured; most music and video apps allow it.
"""

import logging
import time

from ..base import PcmSource

log = logging.getLogger("wavelength")

BRIDGE_CLASS = "app.wavelength.android.CaptureBridge"
WAIT_HINT = "Waiting for you to allow sharing this phone's sound in the Wavelength app"


def _bridge():
    from java import jclass      # only exists inside the Android app
    return jclass(BRIDGE_CLASS)


def probe():
    try:
        _bridge()
    except Exception as e:      # not inside the app
        return False, f"only works inside the Wavelength Android app ({e})"
    return True, ""


class AndroidSystemAudioSource(PcmSource):
    """'Everything': all media sound this phone plays (music, video, games)."""

    name = "android-system-audio"

    def run(self, stop):
        bridge = _bridge()
        rate, channels = int(bridge.RATE), 2
        block = rate // 50 * channels * 2           # 20 ms of 16-bit stereo
        published = False
        while not stop.is_set():
            if not bridge.isCapturing():
                self.status = WAIT_HINT
                published = False
                time.sleep(0.3)
                continue
            if not published:
                self.publish_format(rate, channels)
                self.status = "Capturing this phone's sound"
                log.info("Capturing this phone's sound (%d Hz, stereo)", rate)
                published = True
            data = bridge.read(block)               # blocks until a block is ready; empty when capture stopped
            if data is None or len(data) == 0:
                continue
            self.emit(stop, bytes(data))
