"""The Mac system-audio adapter, tested with a fake helper so it runs on any OS."""

import sys
import textwrap
import time
from unittest import mock

import numpy as np

from app.adapters.catalog import build_registry
from app.adapters.macos import system_audio
from app.adapters.macos.system_audio import MacSystemAudioSource, float_to_int16_stereo
from app.media import MediaSink


class Collect(MediaSink):
    def __init__(self):
        self.formats, self.frames = [], []

    def open(self, fmt):
        self.formats.append(fmt)

    def write(self, frame):
        self.frames.append(frame)


def test_float_to_int16():
    stereo = np.array([[0.5, -0.5], [1.5, -2.0]], dtype="<f4").tobytes()
    out = np.frombuffer(float_to_int16_stereo(stereo, 2), dtype="<i2").reshape(-1, 2)
    assert out.tolist() == [[16383, -16383], [32767, -32767]]          # clipped, not wrapped
    mono = np.array([0.25, -0.25], dtype="<f4").tobytes()
    assert np.frombuffer(float_to_int16_stereo(mono, 1), dtype="<i2").tolist() == [8191, 8191, -8191, -8191]


def test_registry_picks_the_mac_adapter_on_macos():
    reg = build_registry(platform="darwin")
    with mock.patch.object(system_audio, "probe", lambda: (True, "")):
        assert reg.available("source", "audio", "everything") == (True, "")
        assert isinstance(reg.create("source", "audio", "everything"), MacSystemAudioSource)
    assert not reg.available("source", "audio", "app")[0]                 # per-app is still Windows-only


def fake_helper(tmp_path, body):
    script = tmp_path / "fake_tap.py"
    script.write_text(textwrap.dedent(body))
    return [sys.executable, str(script)]


def run_source(cmd, seconds=1.0):
    src = MacSystemAudioSource()
    src.command = lambda: cmd
    sink = Collect()
    src.start(sink)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and len(sink.frames) < 10:
        time.sleep(0.02)
    status = src.status
    src.stop(wait=True)
    return src, sink, status


def test_reads_the_helper_stream(tmp_path):
    cmd = fake_helper(tmp_path, """
        import struct, sys, time
        sys.stdout.buffer.write(b"48000 2\\n")
        block = struct.pack("<1920f", *([0.5, -0.5] * 960))      # 20 ms of stereo
        for _ in range(50):
            sys.stdout.buffer.write(block); sys.stdout.buffer.flush(); time.sleep(0.005)
        time.sleep(5)
    """)
    src, sink, status = run_source(cmd)
    assert sink.formats and sink.formats[0].params["rate"] == 48000
    assert len(sink.frames) >= 10
    pcm = np.frombuffer(sink.frames[0].data, dtype="<i2")
    assert len(pcm) == 1920 and pcm[0] == 16383 and pcm[1] == -16383
    assert status == "Capturing this Mac's sound"
    assert not src.running


def test_helper_errors_show_in_plain_words(tmp_path):
    cmd = fake_helper(tmp_path, """
        import sys
        sys.stderr.write("Couldn't create the system audio tap. macOS 14.2 or newer is needed.\\n")
        sys.exit(1)
    """)
    src, sink, status = run_source(cmd, seconds=0.5)
    assert "macOS 14.2" in status and status.startswith("Error:")
    assert not sink.frames


def test_silencing_the_mac_restarts_capture_muted(tmp_path):
    from app.adapters.macos.system_audio import MacSpeakerControl
    log = tmp_path / "args.txt"
    cmd = fake_helper(tmp_path, f"""
        import struct, sys, time
        open({str(log)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
        sys.stdout.buffer.write(b"48000 2\\n"); sys.stdout.buffer.flush()
        block = struct.pack("<1920f", *([0.1, 0.1] * 960))
        while True:
            sys.stdout.buffer.write(block); sys.stdout.buffer.flush(); time.sleep(0.02)
    """)
    src = MacSystemAudioSource()
    src.command = lambda: cmd + (["--mute"] if MacSystemAudioSource.mute else [])
    sink = Collect()
    speakers = MacSpeakerControl()
    assert speakers.keeps_everything and speakers.is_muted() is False
    try:
        src.start(sink)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and not sink.frames:
            time.sleep(0.02)
        speakers.set(True)
        assert speakers.is_muted() is True
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and "--mute" not in log.read_text():
            time.sleep(0.02)
        assert log.read_text().splitlines()[-1] == "--mute"     # restarted at once, not after the retry wait
        assert src.status == "Capturing this Mac's sound"
    finally:
        speakers.restore()
        src.stop(wait=True)
    assert MacSystemAudioSource.mute is False
