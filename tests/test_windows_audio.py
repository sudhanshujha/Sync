import os
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="Windows only"),
    pytest.mark.skipif(not os.environ.get("WAVELENGTH_AUDIO_TESTS"),
                       reason="plays a tone and briefly mutes the speakers; set WAVELENGTH_AUDIO_TESTS=1"),
]

TONE = r"""
import numpy as np, pyaudiowpatch as pa
p = pa.PyAudio(); s = p.open(format=pa.paInt16, channels=2, rate=48000, output=True)
t = np.arange(48000 * 8) / 48000
x = (0.05 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
s.write(np.repeat(x[:, None], 2, 1).tobytes())
s.close(); p.terminate()
"""


class FakeHub:
    def __init__(self):
        self.formats, self.chunks, self.lock = [], [], threading.Lock()

    def open(self, fmt):
        self.formats.append((fmt.params["rate"], fmt.params["channels"]))

    def write(self, frame):
        with self.lock:
            self.chunks.append(frame.data)


def play_tone():
    return subprocess.Popen([sys.executable, "-c", TONE])


def kill_tree(proc):
    import psutil
    try:
        for child in psutil.Process(proc.pid).children(recursive=True):
            child.kill()
    except psutil.Error:
        pass
    proc.kill()


def dominant_hz(chunks, rate=48000):
    x = np.frombuffer(b"".join(chunks), "<i2").reshape(-1, 2)[:, 0].astype(float)
    spectrum = np.abs(np.fft.rfft(x))
    return (np.argmax(spectrum[1:]) + 1) * rate / len(x)


def test_probe_reports_support():
    from app.adapters.windows.app_loopback import probe_app_capture
    ok, reason = probe_app_capture()
    assert ok, reason


def test_app_capture_streams_the_app_and_survives_muting():
    from app.adapters.windows.app_loopback import AppLoopbackSource
    from app.adapters.windows.speaker import SpeakerControl
    proc = play_tone()
    hub = FakeHub()
    capture = AppLoopbackSource("python.exe", find_pid=lambda exe: proc.pid)
    speaker = SpeakerControl()
    try:
        time.sleep(1.0)
        capture.start(hub)
        time.sleep(1.5)
        before = len(hub.chunks)
        speaker.set(True)
        time.sleep(1.5)
        muted = hub.chunks[before:]
    finally:
        speaker.restore()
        capture.stop(wait=True)
        kill_tree(proc)
    assert hub.formats == [(48000, 2)]
    assert before > 30 and all(len(c) == 3840 for c in hub.chunks)
    assert len(muted) > 30
    assert abs(dominant_hz(muted) - 440) < 5


def test_app_capture_waits_for_missing_app():
    from app.adapters.windows.app_loopback import AppLoopbackSource
    capture = AppLoopbackSource("definitely-not-running.exe")
    capture.start(FakeHub())
    deadline = time.monotonic() + 5         # the first process scan can take ~1.5 s (psutil's cold cache)
    while capture.status != "Waiting for Definitely-not-running to start" and time.monotonic() < deadline:
        time.sleep(0.1)
    assert capture.status == "Waiting for Definitely-not-running to start"
    capture.stop(wait=True)


def test_speaker_mute_restores_the_original_state():
    from app.adapters.windows.speaker import SpeakerControl
    speaker = SpeakerControl()
    original = speaker.is_muted()
    speaker.set(not original)
    assert speaker.is_muted() == (not original)
    speaker.restore()
    assert speaker.is_muted() == original


def test_list_app_sources_sees_a_playing_app():
    from app.adapters.windows.audio_sessions import list_app_sources
    proc = play_tone()
    try:
        time.sleep(1.5)
        sources = list_app_sources()
    finally:
        kill_tree(proc)
    python = [s for s in sources if s["source"] == {"kind": "app", "exe": "python.exe"}]
    assert python and python[0]["label"] == "Python"
