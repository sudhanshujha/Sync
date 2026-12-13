"""Audio sources. Each runs in its own thread and pushes 20 ms stereo int16 chunks into a Hub."""

import logging
import math
import threading
import time

import numpy as np

from .audioutil import Stamper, server_now_ms, to_stereo

RETRY_SECONDS = 3
TONE_RATE = 48000

log = logging.getLogger("wavelength")


class Source:
    """A worker thread feeding one Hub. start() and stop() never block unless stop(wait=True)."""

    name = "source"

    def __init__(self, hub):
        self.hub = hub
        self.status = "Idle"
        self._stop = threading.Event()
        self._thread = None
        self._stamper = None

    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self):
        if self.running:
            return
        self._stop = threading.Event()      # fresh event: an old thread that is still exiting stays stopped
        self.status = "Starting"
        self._thread = threading.Thread(target=self._main, args=(self._stop,), name=self.name, daemon=True)
        self._thread.start()

    def stop(self, wait=False, timeout=3.0):
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(timeout)
        self.status = "Idle"

    def publish_format(self, rate, channels=2):
        """Announce the stream format and restart timestamps for it."""
        self._stamper = Stamper(rate)
        self.hub.publish_format(rate, channels)

    def emit(self, stop, chunk):
        """Timestamp a chunk and publish it, unless this thread has been told to stop."""
        if stop.is_set():
            return
        now = server_now_ms()
        ts = self._stamper.stamp(now, len(chunk) // 4) if self._stamper else now
        self.hub.publish_audio(chunk, ts)

    def _main(self, stop):
        try:
            self.run(stop)
        except Exception as e:
            log.exception("%s failed", self.name)
            self.status = f"Error: {e}"

    def run(self, stop):
        raise NotImplementedError


class ToneGenerator(Source):
    """Test source: a quiet sine (220 Hz by default) with a short 880 Hz beep at the start of every second."""

    name = "test-tone"

    def __init__(self, hub, freq=220, rate=TONE_RATE):
        super().__init__(hub)
        self.freq = freq
        self.rate = rate

    def run(self, stop):
        rate = self.rate
        frames = rate // 50
        self.publish_format(rate, 2)
        self.status = f"Playing a {self.freq:g} Hz test tone"
        log.info("Test tone: %g Hz at %d Hz stereo, beep every second", self.freq, rate)
        n = 0
        start = time.monotonic()
        while not stop.is_set():
            idx = np.arange(n, n + frames)
            t = idx / rate
            wave = 0.15 * np.sin(2 * math.pi * self.freq * t)
            beep = (idx % rate) < rate * 0.08
            wave = np.where(beep, 0.35 * np.sin(2 * math.pi * 880 * t), wave)
            pcm = (wave * 32767).astype("<i2")
            self.emit(stop, np.repeat(pcm[:, None], 2, axis=1).tobytes())
            n += frames
            delay = start + n / rate - time.monotonic()
            if delay > 0:
                stop.wait(delay)


class LoopbackCapture(Source):
    """'Everything': the default Windows output via WASAPI loopback (no Stereo Mix needed)."""

    name = "loopback-capture"

    @staticmethod
    def find_device(pa, pyaudio):
        try:
            return pa.get_default_wasapi_loopback()
        except (OSError, LookupError) as e:
            log.debug("get_default_wasapi_loopback failed: %s", e)
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        for dev in pa.get_loopback_device_info_generator():
            if speakers["name"] in dev["name"]:
                return dev
        raise LookupError(f'no loopback device found for "{speakers["name"]}"')

    def run(self, stop):
        import pyaudiowpatch as pyaudio

        first = True
        while not stop.is_set():
            pa = stream = None
            try:
                pa = pyaudio.PyAudio()
                dev = self.find_device(pa, pyaudio)
                rate = int(dev["defaultSampleRate"])   # loopback can't resample: use the device's rate
                channels = max(1, int(dev["maxInputChannels"]))

                def callback(in_data, frame_count, time_info, status):
                    try:
                        self.emit(stop, to_stereo(in_data, channels))
                    except Exception:               # never let an error kill the stream
                        log.exception("Error handling captured audio")
                    return (None, pyaudio.paContinue)

                stream = pa.open(format=pyaudio.paInt16, channels=channels, rate=rate,
                                 input=True, input_device_index=dev["index"],
                                 frames_per_buffer=rate // 50, stream_callback=callback)
                self.publish_format(rate, 2)
                stream.start_stream()
                self.status = f"Capturing {dev['name']}"
                log.info('%s "%s" (%d Hz, %d ch)', "Capturing" if first else "Capture restarted on",
                         dev["name"], rate, channels)
                first = False
                # No callbacks while nothing plays: that's normal WASAPI loopback behaviour.
                while not stop.is_set() and stream.is_active():
                    stop.wait(0.5)
                if not stop.is_set():
                    log.warning("Capture stream stopped (output device changed or unplugged?). Restarting...")
            except Exception as e:
                self.status = f"Error: {e} (retrying)"
                log.error("Audio capture failed: %s. Retrying in %d s...", e, RETRY_SECONDS)
                stop.wait(RETRY_SECONDS)
            finally:
                if stream is not None:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
                if pa is not None:
                    try:
                        pa.terminate()
                    except Exception:
                        pass


def make_source_factory(test_mode):
    """Returns make(source_config, hub) -> Source. In test mode 'everything' is a test tone."""
    def make(source, hub):
        kind = source["kind"]
        if kind == "tone":
            return ToneGenerator(hub, freq=source["freq"])
        if kind == "everything":
            return ToneGenerator(hub) if test_mode else LoopbackCapture(hub)
        if kind == "app":
            from .appcapture import AppCapture     # Windows only
            return AppCapture(hub, source["exe"])
        raise ValueError(f"Unknown source kind: {kind!r}")
    return make


def tone_presets():
    """What the control page can add in --test-tone mode, in place of real apps."""
    return [{"label": f"Tone {hz} Hz", "source": {"kind": "tone", "freq": hz}, "active": True}
            for hz in (330, 550, 880)]
