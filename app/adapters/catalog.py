"""Which adapters this build knows, registered for the machine it runs on.

This is the only place that decides "on Windows, 'everything' means WASAPI loopback". To support a
new OS or a new kind of media, register more adapters here; services don't change.
"""

import sys

from ..media import AdapterRegistry
from .common.system_info import SystemInfoSource
from .common.system_info import probe as probe_system_info
from .common.tone import ToneSource

WIN = {"win32"}


def _wasapi(**_):
    from .windows.wasapi import WasapiLoopbackSource
    return WasapiLoopbackSource()


def _app_loopback(exe):
    from .windows.app_loopback import AppLoopbackSource
    return AppLoopbackSource(exe)


def _probe_app_loopback():
    from .windows.app_loopback import probe_app_capture
    return probe_app_capture()


def _speakers():
    from .windows.speaker import SpeakerControl
    return SpeakerControl()


MAC = {"darwin"}
ANDROID = {"android"}


def current_platform() -> str:
    """sys.platform, except "android" inside the Android app (Python before 3.13 says "linux" there)."""
    return "android" if hasattr(sys, "getandroidapilevel") else sys.platform


def _android_audio(**_):
    from .android.system_audio import AndroidSystemAudioSource
    return AndroidSystemAudioSource()


def _probe_android_audio():
    from .android.system_audio import probe
    return probe()


def _mac_audio(**_):
    from .macos.system_audio import MacSystemAudioSource
    return MacSystemAudioSource()


def _mac_speakers():
    from .macos.system_audio import MacSpeakerControl
    return MacSpeakerControl()


def _probe_mac_audio():
    from .macos.system_audio import probe
    return probe()


def build_registry(test_mode=False, platform=None) -> AdapterRegistry:
    platform = platform or current_platform()
    reg = AdapterRegistry(platform)

    # ---- audio sources, named by the channel source kinds they serve
    reg.register("source", "audio", "tone", ToneSource, label="Test tone")
    if test_mode:
        reg.register("source", "audio", "everything", lambda **_: ToneSource(),
                     label="Everything (a test tone in test-tone mode)")
        reg.register_unavailable("source", "audio", "app", "not available in test-tone mode", label="Per-app sound")
        reg.register_unavailable("output", "audio", "speakers", "not available in test-tone mode",
                                 label="This PC's speakers")
    else:
        if platform in ANDROID:
            reg.register("source", "audio", "everything", _android_audio, label="Everything this phone plays",
                         platforms=ANDROID, probe=_probe_android_audio)
        elif platform in MAC:
            reg.register("source", "audio", "everything", _mac_audio, label="Everything this Mac plays",
                         platforms=MAC, probe=_probe_mac_audio)
            reg.register("output", "audio", "speakers", _mac_speakers, label="This Mac's speakers",
                         platforms=MAC, probe=_probe_mac_audio)
        else:
            reg.register("source", "audio", "everything", _wasapi, label="Everything this PC plays", platforms=WIN)
        reg.register("source", "audio", "app", _app_loopback, label="Per-app sound", platforms=WIN,
                     probe=_probe_app_loopback if platform in WIN else None)
        if platform not in MAC and platform not in ANDROID:
            reg.register("output", "audio", "speakers", _speakers, label="This PC's speakers", platforms=WIN)

    # ---- info (Android doesn't let apps read the CPU's stats)
    if platform in ANDROID:
        reg.register_unavailable("source", "info", "system", "Android doesn't let apps read this phone's hardware stats",
                                 label="This device's hardware")
    else:
        reg.register("source", "info", "system", SystemInfoSource, label="This device's hardware",
                     probe=probe_system_info)
    return reg


def audio_source_factory(registry):
    """make(channel_source_config) -> MediaSource, for the audio service's ChannelManager."""
    def make(source):
        params = {k: v for k, v in source.items() if k != "kind"}
        return registry.create("source", "audio", source["kind"], **params)
    return make


def make_source_factory(test_mode):
    """Shortcut for tests and --test-tone: a source factory over a fresh registry."""
    return audio_source_factory(build_registry(test_mode))
