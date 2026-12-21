"""SpeakerControl: the OutputControl adapter for this PC's default speakers (pycaw). Windows only."""

import logging

from pycaw.pycaw import AudioUtilities

from ...media import OutputControl
from .audio_sessions import coinit

log = logging.getLogger("wavelength")


class SpeakerControl(OutputControl):
    """Mutes the default speakers on request and puts the original mute state back on restore()."""

    def __init__(self):
        self._original = None

    @staticmethod
    def _endpoint():
        coinit()
        return AudioUtilities.GetSpeakers().EndpointVolume

    def is_muted(self):
        try:
            return bool(self._endpoint().GetMute())
        except Exception as e:
            log.debug("Couldn't read the speaker mute state: %s", e)
            return None

    def set(self, on: bool):
        endpoint = self._endpoint()
        if self._original is None:
            self._original = bool(endpoint.GetMute())
        endpoint.SetMute(1 if on else 0, None)
        log.info("Laptop speakers %s", "silenced" if on else "unmuted")

    def restore(self):
        if self._original is None:
            return
        try:
            self._endpoint().SetMute(1 if self._original else 0, None)
            log.info("Speaker mute put back as it was")
        except Exception as e:
            log.warning("Couldn't restore the speaker mute state: %s", e)
        self._original = None
