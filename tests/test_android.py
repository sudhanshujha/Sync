"""The Android host's Python side: its adapter, the registry on Android, and the app's entry point.
The Kotlin capture itself runs only on a phone (android/); see docs/TEST-STORIES.md."""

import sys
import threading
import time
from unittest import mock

from app.adapters.android import system_audio
from app.adapters.catalog import build_registry, current_platform
from app.core import gateway


def test_android_registry():
    reg = build_registry(test_mode=False, platform="android")
    ok, why = reg.available("source", "audio", "everything")
    assert not ok and "Android app" in why                  # outside the app there's no Kotlin bridge
    with mock.patch.object(system_audio, "probe", lambda: (True, "")):     # inside the app
        inside = build_registry(test_mode=False, platform="android")
        assert inside.available("source", "audio", "everything") == (True, "")
    assert reg.available("source", "audio", "app")[0] is False          # per-app capture: Windows only
    assert reg.available("output", "audio", "speakers")[0] is False     # can't silence the phone's speaker
    assert reg.available("source", "info", "system")[0] is False        # Android blocks /proc/stat
    with mock.patch.object(sys, "getandroidapilevel", lambda: 34, create=True):
        assert current_platform() == "android"


class FakeBridge:
    RATE = 48000

    def __init__(self):
        self.capturing = False
        self.reads = 0

    def isCapturing(self):
        return self.capturing

    def read(self, n):
        self.reads += 1
        time.sleep(0.005)
        return bytes(n)


def test_source_waits_for_sharing_then_streams():
    bridge = FakeBridge()
    got = []

    class Sink:
        def open(self, fmt):
            got.append(("open", fmt.params["rate"]))

        def write(self, frame):
            got.append(("write", len(frame.data)))

    with mock.patch.object(system_audio, "_bridge", lambda: bridge):
        src = system_audio.AndroidSystemAudioSource()
        src.start(Sink())
        time.sleep(0.4)
        assert src.status == system_audio.WAIT_HINT and not got      # not shared yet: nothing sent
        bridge.capturing = True
        time.sleep(0.3)
        src.stop(wait=True)
    assert got[0] == ("open", 48000)
    assert ("write", 48000 // 50 * 4) in got                          # 20 ms of 16-bit stereo


def test_pages_can_come_from_another_folder(tmp_path):
    with mock.patch.dict("os.environ", {"WAVELENGTH_WEB": str(tmp_path)}):
        assert gateway.web_dir() == str(tmp_path)


def test_entry_point_serves_and_stops(tmp_path):
    import socket

    import wavelength_android
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    result = {}
    web = gateway.web_dir()
    t = threading.Thread(target=lambda: result.update(code=wavelength_android.run(
        port, str(tmp_path / "data"), str(tmp_path / "share"), web, "Pixel 9a", test_tone=True)))
    with mock.patch.dict("os.environ", {}):
        t.start()
        import urllib.request
        for _ in range(50):
            try:
                body = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1).read().decode()
                break
            except OSError:
                time.sleep(0.1)
        assert '"pc": "Pixel 9a"' in body
        wavelength_android.stop()
        t.join(5)
    assert not t.is_alive() and result["code"] == 0
