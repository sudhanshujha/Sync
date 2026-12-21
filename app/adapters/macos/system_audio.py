"""MacSystemAudioSource: everything this Mac plays, through a Core Audio process tap. macOS 14.2+.

That includes sound an iPhone sends to the Mac with AirPlay, so an iPhone can reach every Wavelength listener:
iPhone -> AirPlay -> Mac -> Wavelength -> other laptops, phones, TVs and projectors.

The capture itself is a small Swift program (wl-tap.swift, next to this file). It's compiled on first use with the
Swift compiler from Xcode or the Command Line Tools, and cached in ~/Library/Caches/Wavelength.
"""

import hashlib
import logging
import os
import platform
import shutil
import subprocess
import threading
import time
import weakref

import numpy as np

from ...media import OutputControl
from ..base import RETRY_SECONDS, PcmSource

log = logging.getLogger("wavelength")

HERE = os.path.dirname(os.path.abspath(__file__))
SWIFT_SOURCE = os.path.join(HERE, "wl-tap.swift")
SILENT_HINT_S = 12      # all-zero this long from the start: probably no permission


def macos_version():
    try:
        return tuple(int(x) for x in platform.mac_ver()[0].split(".")[:2])
    except ValueError:
        return (0, 0)


def helper_path():
    """The compiled helper, built from the current source if it isn't cached yet."""
    with open(SWIFT_SOURCE, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:12]
    cache = os.path.join(os.path.expanduser("~/Library/Caches/Wavelength"))
    path = os.path.join(cache, f"wl-tap-{digest}")
    if os.path.exists(path):
        return path
    swiftc = shutil.which("swiftc")
    if swiftc is None:
        raise RuntimeError("the Swift compiler isn't installed. Run: xcode-select --install")
    os.makedirs(cache, exist_ok=True)
    log.info("Building the Mac audio capture helper (once)...")
    result = subprocess.run([swiftc, "-O", "-o", path + ".tmp", SWIFT_SOURCE], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError("couldn't build the capture helper: " + (result.stderr.strip().splitlines() or ["?"])[-1])
    os.replace(path + ".tmp", path)
    return path


def probe():
    if macos_version() < (14, 2):
        return False, "needs macOS 14.2 or newer"
    for cache in (os.path.expanduser("~/Library/Caches/Wavelength"),):
        if os.path.isdir(cache) and any(n.startswith("wl-tap-") for n in os.listdir(cache)):
            return True, ""
    if shutil.which("swiftc") is None:
        return False, "the Swift compiler isn't installed (run: xcode-select --install)"
    return True, ""


def float_to_int16_stereo(data: bytes, channels: int) -> bytes:
    pcm = np.frombuffer(data, dtype="<f4").reshape(-1, channels)
    pcm = np.repeat(pcm, 2, axis=1) if channels == 1 else pcm[:, :2]
    return (np.clip(pcm, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


_sources = weakref.WeakSet()       # live sources, so MacSpeakerControl can restart them muted or unmuted


class MacSystemAudioSource(PcmSource):
    """'Everything': all sound this Mac plays, AirPlay from an iPhone included."""

    name = "mac-system-audio"
    mute = False            # class-wide: True silences the Mac's own speakers while capturing (MacSpeakerControl)

    def __init__(self):
        super().__init__()
        self._proc = None
        self._restarting = False
        _sources.add(self)

    def restart(self):
        """Start the helper again, e.g. with a new mute setting. Leaves a gap of about a tenth of a second."""
        proc = self._proc
        if proc is not None:
            self._restarting = True
            proc.terminate()

    def command(self):
        return [helper_path()] + (["--mute"] if self.mute else [])

    def run(self, stop):
        first = True
        while not stop.is_set():
            proc = None
            try:
                proc = subprocess.Popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self._proc = proc
                watcher = threading.Thread(target=lambda: (stop.wait(), proc.terminate()), daemon=True)
                watcher.start()
                header = proc.stdout.readline().decode("ascii", "replace").split()
                if len(header) != 2:
                    raise RuntimeError(proc.stderr.read().decode("utf-8", "replace").strip() or "the helper stopped")
                rate, channels = int(header[0]), int(header[1])
                self.publish_format(rate, 2)
                self.status = "Capturing this Mac's sound"
                log.info("%s this Mac's sound (%d Hz, %d ch)", "Capturing" if first else "Capture restarted on",
                         rate, channels)
                first = False
                block = rate // 50 * channels * 4           # 20 ms
                heard_anything, started = False, None
                while not stop.is_set():
                    data = proc.stdout.read(block)
                    if not data or len(data) < block:
                        break
                    if not heard_anything:
                        if np.frombuffer(data, dtype="<f4").any():
                            heard_anything = True
                            self.status = "Capturing this Mac's sound"
                        else:
                            started = started or time.monotonic()
                            if time.monotonic() - started > SILENT_HINT_S:
                                self.status = ("Hearing only silence. If something is playing, allow System Audio "
                                               "Recording in System Settings > Privacy & Security.")
                    self.emit(stop, float_to_int16_stereo(data, channels))
                if self._restarting:
                    self._restarting = False
                    continue
                if not stop.is_set():
                    raise RuntimeError(proc.stderr.read().decode("utf-8", "replace").strip() or "the helper stopped")
            except Exception as e:
                if stop.is_set():
                    break
                if self._restarting:
                    self._restarting = False
                    continue
                self.status = f"Error: {e} (retrying)"
                log.error("Mac audio capture failed: %s. Retrying in %d s...", e, RETRY_SECONDS)
                stop.wait(RETRY_SECONDS)
            finally:
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(2)
                    except Exception:
                        pass


class MacSpeakerControl(OutputControl):
    """Silences this Mac's speakers while Wavelength captures, without silencing the capture: the process tap
    mutes the sound on its way to the speakers after it has heard it. Turns off when Wavelength quits."""

    keeps_everything = True

    def is_muted(self):
        return MacSystemAudioSource.mute

    def set(self, on: bool):
        if MacSystemAudioSource.mute == bool(on):
            return
        MacSystemAudioSource.mute = bool(on)
        for source in list(_sources):
            if source.running:
                source.restart()
        log.info("Mac speakers %s", "silenced while capturing" if on else "playing again")

    def restore(self):
        MacSystemAudioSource.mute = False      # the tap's mute ends with the helper anyway
