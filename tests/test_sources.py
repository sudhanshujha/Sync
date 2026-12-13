import threading
import time

import numpy as np
import pytest

from app.sources import LoopbackCapture, Source, ToneGenerator, make_source_factory, tone_presets


class FakeHub:
    def __init__(self):
        self.formats = []
        self.chunks = []
        self.stamps = []
        self.lock = threading.Lock()

    def publish_format(self, rate, channels=2):
        self.formats.append((rate, channels))

    def publish_audio(self, chunk, ts=None):
        with self.lock:
            self.chunks.append(chunk)
            self.stamps.append(ts)


def dominant_hz(chunks, rate=48000):
    x = np.frombuffer(b"".join(chunks), "<i2").reshape(-1, 2)[:, 0].astype(float)
    spectrum = np.abs(np.fft.rfft(x))
    return (np.argmax(spectrum[1:]) + 1) * rate / len(x)


def test_tone_generator_streams_20ms_chunks_in_real_time():
    hub = FakeHub()
    tone = ToneGenerator(hub, freq=440)
    tone.start()
    time.sleep(1.0)
    tone.stop(wait=True)
    assert hub.formats == [(48000, 2)]
    assert 45 <= len(hub.chunks) <= 56
    assert all(len(c) == 3840 for c in hub.chunks)
    assert abs(dominant_hz(hub.chunks) - 440) < 3


def test_stop_prevents_more_chunks_and_restart_works():
    hub = FakeHub()
    tone = ToneGenerator(hub)
    tone.start()
    time.sleep(0.2)
    tone.stop(wait=True)
    assert not tone.running and tone.status == "Idle"
    count = len(hub.chunks)
    time.sleep(0.2)
    assert len(hub.chunks) == count
    tone.start()
    time.sleep(0.2)
    tone.stop(wait=True)
    assert len(hub.chunks) > count


def test_start_twice_keeps_one_thread():
    tone = ToneGenerator(FakeHub())
    tone.start()
    first = tone._thread
    tone.start()
    assert tone._thread is first
    tone.stop(wait=True)


def test_failing_source_reports_its_error():
    class Broken(Source):
        def run(self, stop):
            raise RuntimeError("no device")

    source = Broken(FakeHub())
    source.start()
    source._thread.join(2)
    assert not source.running
    assert source.status == "Error: no device"


def test_factory_builds_the_right_sources():
    make = make_source_factory(test_mode=True)
    assert isinstance(make({"kind": "everything"}, FakeHub()), ToneGenerator)
    tone = make({"kind": "tone", "freq": 660}, FakeHub())
    assert isinstance(tone, ToneGenerator) and tone.freq == 660
    assert isinstance(make_source_factory(False)({"kind": "everything"}, FakeHub()), LoopbackCapture)
    with pytest.raises(ValueError):
        make({"kind": "nope"}, FakeHub())


def test_tone_presets():
    presets = tone_presets()
    assert [p["label"] for p in presets] == ["Tone 330 Hz", "Tone 550 Hz", "Tone 880 Hz"]
    assert all(p["source"]["kind"] == "tone" and p["active"] for p in presets)


def test_tone_chunks_are_stamped_20ms_apart():
    hub = FakeHub()
    tone = ToneGenerator(hub)
    tone.start()
    time.sleep(0.6)
    tone.stop(wait=True)
    steps = np.diff(hub.stamps)
    assert len(steps) > 20 and np.all(np.abs(steps - 20) < 1)
