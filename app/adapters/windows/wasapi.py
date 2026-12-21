"""WasapiLoopbackSource: everything this PC plays, through WASAPI loopback (pyaudiowpatch). Windows only.

No "Stereo Mix" or drivers needed.
"""

import logging

from ..base import RETRY_SECONDS, PcmSource
from ..common.pcm import to_stereo

log = logging.getLogger("wavelength")


class WasapiLoopbackSource(PcmSource):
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

