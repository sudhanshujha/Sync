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


def build_registry(test_mode=False, platform=sys.platform) -> AdapterRegistry:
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
        reg.register("source", "audio", "everything", _wasapi, label="Everything this PC plays", platforms=WIN)
        reg.register("source", "audio", "app", _app_loopback, label="Per-app sound", platforms=WIN,
                     probe=_probe_app_loopback if platform in WIN else None)
        reg.register("output", "audio", "speakers", _speakers, label="This PC's speakers", platforms=WIN)

    # ---- info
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
