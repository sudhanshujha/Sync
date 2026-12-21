"""Windows audio sessions (pycaw): which apps are playing sound. Windows only."""

import logging
import os

import comtypes
import psutil
from pycaw.pycaw import AudioUtilities

from ..common.apps import label_for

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
