"""Shared test helpers: real core Streams on a fake transport, so tests see exactly what a peer would get."""

from app.core.peer import LEGACY_STREAM, Peer, Stream
from app.core.services import ServiceRegistry
from app.core.trust import GUEST
from app.media.lanes import Lane
from app.services.audio.hub import Listener


class FakeTransport:
    def __init__(self):
        self.closed = []

    def open_lane(self, policy="latest", size=None):
        return Lane(policy, size)

    def close_lane(self, lane):
        lane.close()

    async def run(self):
        pass

    async def close(self, code=1000, message=b""):
        self.closed.append((code, message))


def make_stream(ip="x", legacy=True, sid=LEGACY_STREAM, policy="latest"):
    peer = Peer(FakeTransport(), ip, GUEST, ServiceRegistry(), legacy=legacy)
    return Stream(peer, sid, None, peer.transport.open_lane(policy))


def make_listener(ip="x"):
    return Listener(make_stream(ip), ip)


def drain_lane(lane):
    """Everything queued on a lane, as it would go out: text (callables evaluated) and bytes."""
    out = []
    while len(lane):
        item = lane.pop()
        out.append(item() if callable(item) else item)
    return out


def drain(listener):
    return drain_lane(listener.stream.lane)


def closes(listener):
    return listener.stream.peer.transport.closed


def make_app(loop, speaker=None, listen_urls=(), extra_hosts=(), registry=None, door=None, extra=()):
    """The real gateway with the audio and system services in test-tone mode. Returns (app, manager)."""
    from app.adapters.catalog import audio_source_factory, build_registry
    from app.adapters.common.tone import tone_presets
    from app.core.gateway import create_app
    from app.services.audio.channels import TEST_CHANNELS, ChannelManager, ChannelStore
    from app.services.audio.service import AudioService
    from app.services.system.service import SystemService

    registry = registry or build_registry(test_mode=True)
    store = ChannelStore(None, TEST_CHANNELS, test_mode=True)
    manager = ChannelManager(loop, "PC", store, audio_source_factory(registry), test_mode=True,
                             app_capture=(False, "test"))
    services = ServiceRegistry([AudioService(manager, speaker, tone_presets), SystemService(loop, registry)])
    if door is not None:
        services.add(door)
    for service in extra:
        services.add(service)
    return create_app(services, {"name": "PC"}, listen_urls, extra_hosts), manager
