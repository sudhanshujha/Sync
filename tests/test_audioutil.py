import numpy as np
import pytest

from app.adapters.common.apps import label_for, pick_root_pid
from app.adapters.common.pcm import Rechunker, is_silent, to_stereo


def pcm(*values):
    return np.array(values, dtype="<i2").tobytes()


def test_to_stereo_duplicates_mono():
    assert to_stereo(pcm(1, 2), 1) == pcm(1, 1, 2, 2)


def test_to_stereo_keeps_first_two_of_six_channels():
    assert to_stereo(pcm(*range(12)), 6) == pcm(0, 1, 6, 7)


def test_to_stereo_passes_stereo_through_untouched():
    data = pcm(5, 6)
    assert to_stereo(data, 2) is data


def test_is_silent_threshold():
    assert is_silent(pcm(0, -1, 4, -4))
    assert not is_silent(pcm(0, 5))
    assert not is_silent(pcm(-32768))     # must not overflow
    assert is_silent(b"")


def test_rechunker_cuts_exact_chunks_and_keeps_the_rest():
    r = Rechunker(frames=4, channels=2)                      # 16-byte chunks
    assert r.feed(bytes(10)) == []
    out = r.feed(bytes(range(30)))                           # 40 bytes buffered
    assert [len(c) for c in out] == [16, 16]
    assert out[0] == bytes(10) + bytes(range(6))
    assert out[1] == bytes(range(6, 22))
    assert r.feed(bytes(8)) == [bytes(range(22, 30)) + bytes(8)]


def test_pick_root_pid_prefers_parent_of_same_exe():
    procs = [(10, 1, "explorer.exe"), (200, 10, "Chrome.exe"), (210, 200, "chrome.exe"),
             (220, 200, "chrome.exe"), (300, 10, "spotify.exe")]
    assert pick_root_pid(procs, "chrome.exe") == 200
    assert pick_root_pid(procs, "SPOTIFY.EXE") == 300
    assert pick_root_pid(procs, "vlc.exe") is None


def test_pick_root_pid_two_roots_takes_lowest_pid():
    assert pick_root_pid([(50, 1, "a.exe"), (40, 2, "a.exe")], "a.exe") == 40


def test_pick_root_pid_ignores_unnamed_processes():
    assert pick_root_pid([(5, 1, None)], "a.exe") is None


@pytest.mark.parametrize("exe, label", [
    ("spotify.exe", "Spotify"), ("msedge.exe", "Microsoft Edge"),
    ("chrome.exe", "Google Chrome"), ("foobar2000.exe", "Foobar2000"), ("weird", "Weird"),
])
def test_label_for(exe, label):
    assert label_for(exe) == label
