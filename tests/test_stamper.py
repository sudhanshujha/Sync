import random
import time

import pytest

from app.adapters.common.pcm import Stamper
from app.media.clock import server_now_ms


def test_server_clock_is_monotonic_ms():
    a = server_now_ms()
    time.sleep(0.05)
    assert 40 < server_now_ms() - a < 500


def test_steady_stream_is_spaced_exactly():
    s = Stamper(48000)
    stamps = [s.stamp(1000 + 20 * (i + 1), 960) for i in range(50)]
    assert stamps == pytest.approx([1000 + 20 * i for i in range(50)])


def test_bursty_arrivals_give_smooth_stamps():
    rng = random.Random(1)
    s = Stamper(48000)
    stamps = [s.stamp(1000 + 20 * (i + 1) + rng.uniform(-15, 15), 960) for i in range(500)]
    steps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert max(abs(x - 20) for x in steps) < 0.5


def test_gap_after_silence_reanchors():
    s = Stamper(48000)
    for i in range(10):
        s.stamp(1000 + 20 * (i + 1), 960)
    assert s.stamp(2000, 960) == pytest.approx(1980)


def test_constant_offset_is_pulled_in_slowly():
    s = Stamper(48000)
    s.stamp(1020, 960)                                                   # anchors at 1000
    late = [s.stamp(1020 + 20 * i + 10, 960) for i in range(1, 501)]    # every chunk now 10 ms late
    assert late[0] - 1020 == pytest.approx(0.1, abs=1e-6)              # 1% of the error per chunk
    assert 9.9 < late[-1] - (1000 + 20 * 500) < 10.0


def test_reset_starts_over():
    s = Stamper(48000)
    s.stamp(1020, 960)
    s.reset()
    assert s.stamp(5020, 960) == pytest.approx(5000)
