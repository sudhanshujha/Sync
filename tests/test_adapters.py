import threading
import time
from unittest import mock

import numpy as np
import pytest

from app.adapters.base import PcmSource, ThreadedSource
from app.adapters.catalog import audio_source_factory, build_registry, make_source_factory
from app.adapters.common.fake import ManualSource, RecordingSink
from app.adapters.common.system_info import SystemInfoSource, snapshot
from app.adapters.common.tone import ToneSource, tone_presets
from app.media import AdapterRegistry, MediaSink, MediaSource, Unavailable
from app.media.types import AUDIO, INFO, Frame, MediaFormat, pcm_format


class FakeHub(MediaSink):
    def __init__(self):
        self.formats = []
        self.chunks = []
        self.stamps = []
        self.lock = threading.Lock()

    def open(self, fmt):
        self.formats.append(fmt)

    def write(self, frame):
        with self.lock:
            self.chunks.append(frame.data)
            self.stamps.append(frame.ts)


def dominant_hz(chunks, rate=48000):
    x = np.frombuffer(b"".join(chunks), "<i2").reshape(-1, 2)[:, 0].astype(float)
    spectrum = np.abs(np.fft.rfft(x))
    return (np.argmax(spectrum[1:]) + 1) * rate / len(x)


# ---- the tone source

def test_tone_streams_20ms_chunks_in_real_time():
    hub = FakeHub()
    tone = ToneSource(freq=440)
    tone.start(hub)
    time.sleep(1.0)
    tone.stop(wait=True)
    assert hub.formats == [pcm_format(48000, 2)]
    assert 45 <= len(hub.chunks) <= 56
    assert all(len(c) == 3840 for c in hub.chunks)
    assert abs(dominant_hz(hub.chunks) - 440) < 3


def test_stop_prevents_more_chunks_and_restart_works():
    hub = FakeHub()
    tone = ToneSource()
    tone.start(hub)
    time.sleep(0.2)
    tone.stop(wait=True)
    assert not tone.running and tone.status == "Idle"
    count = len(hub.chunks)
    time.sleep(0.2)
    assert len(hub.chunks) == count
    tone.start(hub)
    time.sleep(0.2)
    tone.stop(wait=True)
    assert len(hub.chunks) > count


def test_start_twice_keeps_one_thread():
    tone = ToneSource()
    tone.start(FakeHub())
    first = tone._thread
    tone.start(FakeHub())
    assert tone._thread is first
    tone.stop(wait=True)


def test_failing_source_reports_its_error():
    class Broken(ThreadedSource):
        def run(self, stop):
            raise RuntimeError("no device")

    source = Broken()
    source.start(FakeHub())
    source._thread.join(2)
    assert not source.running
    assert source.status == "Error: no device"


def test_tone_chunks_are_stamped_20ms_apart():
    hub = FakeHub()
    tone = ToneSource()
    tone.start(hub)
    time.sleep(0.6)
    tone.stop(wait=True)
    steps = np.diff(hub.stamps)
    assert len(steps) > 20 and np.all(np.abs(steps - 20) < 1)


def test_tone_presets():
    presets = tone_presets()
    assert [p["label"] for p in presets] == ["Tone 330 Hz", "Tone 550 Hz", "Tone 880 Hz"]
    assert all(p["source"]["kind"] == "tone" and p["active"] for p in presets)


# ---- every source adapter keeps the MediaSource contract

def _sources():
    return [ToneSource(), SystemInfoSource(interval=0.05), ManualSource(pcm_format(48000))]


@pytest.mark.parametrize("source", _sources(), ids=lambda s: type(s).__name__)
def test_source_contract(source):
    assert isinstance(source, MediaSource)
    assert source.status == "Idle" and not source.running
    sink = RecordingSink()
    started = time.monotonic()
    source.start(sink)
    assert time.monotonic() - started < 0.2, "start() must not block"
    assert source.running
    if isinstance(source, ManualSource):
        source.push(Frame(AUDIO, b"x"))
    assert sink.got_frame.wait(2), "a started source must produce frames"
    assert sink.formats, "open() comes before the first frame"
    assert all(f.kind == sink.formats[0].kind for f in sink.frames)
    source.stop(wait=True)
    source.stop(wait=True)                      # safe twice
    assert not source.running and source.status == "Idle"


# ---- system info

def test_snapshot_describes_this_machine():
    info = snapshot()
    assert info["name"] and info["os"]
    assert info["cpu"]["threads"] >= info["cpu"]["cores"] >= 1
    assert info["memory"]["total"] >= info["memory"]["available"] > 0
    assert info["disks"] and all(d["total"] >= d["free"] >= 0 for d in info["disks"])
    assert info["uptime"] > 0


def test_system_info_source_sends_info_frames():
    sink = RecordingSink()
    src = SystemInfoSource(interval=0.05, read=lambda: {"hello": 1})
    src.start(sink)
    time.sleep(0.2)
    src.stop(wait=True)
    assert sink.formats[0] == MediaFormat(INFO, "json", {"schema": "system/1"})
    assert len(sink.frames) >= 2 and sink.frames[0].data == {"hello": 1} and sink.frames[0].kind == INFO


# ---- the adapter registry and the catalog

def test_registry_platforms_probes_and_reasons():
    reg = AdapterRegistry(platform="linux")
    reg.register("source", "audio", "win-only", ToneSource, label="Windows thing", platforms={"win32"})
    calls = []
    reg.register("source", "audio", "probed", ToneSource, probe=lambda: calls.append(1) or (False, "too old"))
    reg.register_unavailable("output", "audio", "speakers", "not here")
    reg.register("source", "audio", "fine", ToneSource)
    assert reg.available("source", "audio", "win-only") == (False, "Windows thing isn't available on this operating system")
    assert reg.available("source", "audio", "probed") == (False, "too old")
    assert reg.available("source", "audio", "probed") == (False, "too old") and calls == [1]   # probed once
    assert reg.available("output", "audio", "speakers") == (False, "not here")
    assert reg.available("source", "video", "nope")[0] is False
    assert isinstance(reg.create("source", "audio", "fine"), ToneSource)
    with pytest.raises(Unavailable, match="too old"):
        reg.create("source", "audio", "probed")
    assert set(reg.names("source", "audio")) == {"win-only", "probed", "fine"}
    with pytest.raises(ValueError):
        reg.register("nope", "audio", "x", ToneSource)


def test_catalog_on_windows_and_elsewhere():
    win = build_registry(test_mode=False, platform="win32")
    assert win.available("source", "audio", "everything") == (True, "")
    mac = build_registry(test_mode=False, platform="darwin")
    with mock.patch("app.adapters.macos.system_audio.probe", lambda: (True, "")):
        assert mac.available("source", "audio", "everything") == (True, "")     # Core Audio process tap
    ok, why = mac.available("source", "audio", "app")
    assert not ok and "operating system" in why                                  # per-app: Windows only
    assert mac.available("source", "info", "system") == (True, "")
    linux = build_registry(test_mode=False, platform="linux")
    for name in ("everything", "app"):
        ok, why = linux.available("source", "audio", name)
        assert not ok and "operating system" in why
    test = build_registry(test_mode=True, platform="darwin")
    assert test.available("source", "audio", "app") == (False, "not available in test-tone mode")
    assert test.available("output", "audio", "speakers")[0] is False


def test_source_factory_builds_the_right_adapters():
    make = make_source_factory(test_mode=True)
    assert isinstance(make({"kind": "everything"}), ToneSource)
    tone = make({"kind": "tone", "freq": 660})
    assert isinstance(tone, ToneSource) and tone.freq == 660
    with pytest.raises(Unavailable):
        make({"kind": "nope"})
    with pytest.raises(Unavailable):
        make({"kind": "app", "exe": "spotify.exe"})
    win = audio_source_factory(build_registry(test_mode=False, platform="win32"))
    src = win({"kind": "everything"})       # built lazily: importing it needs no Windows libraries
    assert isinstance(src, PcmSource) and type(src).__name__ == "WasapiLoopbackSource"
