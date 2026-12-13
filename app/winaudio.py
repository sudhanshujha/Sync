"""Windows audio session helpers: list apps that play sound, mute/unmute the speakers. Windows only."""

import logging
import os

import comtypes
import psutil
from pycaw.pycaw import AudioUtilities

from .audioutil import label_for

log = logging.getLogger("wavelength")

_SESSION_ACTIVE = 1     # AudioSessionStateActive


def coinit() -> bool:
    """Join the multithreaded COM apartment on this thread. Returns True if this call initialised COM.
    Pool threads (asyncio.to_thread) just stay initialised; never uninitialise while COM objects live."""
    try:
        comtypes.CoInitializeEx(0)      # COINIT_MULTITHREADED
        return True
    except OSError:
        return False                    # already initialised on this thread


def list_app_sources() -> list:
    """Apps with an audio session on the default output, playing ones first."""
    coinit()
    found = {}
    own = os.getpid()
    for session in AudioUtilities.GetAllSessions():
        proc = session.Process
        if proc is None or proc.pid == own:
            continue
        try:
            exe = proc.name().lower()
        except psutil.Error:
            continue
        entry = found.setdefault(exe, {"label": label_for(exe), "source": {"kind": "app", "exe": exe},
                                       "active": False})
        entry["active"] = entry["active"] or session.State == _SESSION_ACTIVE
    return sorted(found.values(), key=lambda a: (not a["active"], a["label"].lower()))


class SpeakerMute:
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
