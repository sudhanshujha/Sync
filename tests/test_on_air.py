"""On air: the host decides whether the laptop's own sound goes out. It fades in and out, sends nothing at all
while it's Just me, never stops a guest's phone, is the host's alone to change, and is remembered."""

import asyncio
import json
import struct
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import door as door_mod
from app.core.door import Door
from app.media.types import AUDIO, Frame, pcm_format
from app.services.audio import hub as hub_mod
from app.services.audio.aux import AuxService
from app.services.audio.channels import TEST_CHANNELS, ChannelManager, ChannelStore
from app.services.audio.hub import Gate
from app.services.audio.service import AudioService
from helpers import drain, make_app, make_listener

RATE = 48000


def chunk(value=10000, frames=960):
    return struct.pack(f"<{frames * 2}h", *([value] * frames * 2))


def audio_out(listener):
    return [x for x in drain(listener) if isinstance(x, bytes)]


def samples(payload):
    pcm = payload[8:]
    return struct.unpack(f"<{len(pcm) // 2}h", pcm)


def test_the_gate_fades_and_then_sends_nothing():
    g = Gate(on=True)
    assert g.apply(chunk(), RATE, 2) == chunk()
    g.set(False)
    faded, n = [], 0
    while (out := g.apply(chunk(), RATE, 2)) is not None:
        faded.append(out)
        n += 1
    assert n == int(hub_mod.FADE_S * RATE / 960) or abs(n - hub_mod.FADE_S * RATE / 960) <= 1   # about half a second
    first = struct.unpack("<1920h", faded[0])
    last = struct.unpack("<1920h", faded[-1])
    assert first[0] > first[-1] > last[0] > last[-1] >= 0                       # smoothly down, not a cut
    assert g.apply(chunk(), RATE, 2) is None                                    # settled: nothing at all
    g.set(True)
    up = g.apply(chunk(), RATE, 2)
    assert 0 < struct.unpack("<1920h", up)[-1] < 10000                          # fading back in


def make_manager():
    loop = asyncio.new_event_loop()
    m = ChannelManager(loop, "PC", ChannelStore(None, TEST_CHANNELS, test_mode=True), lambda s: mock.Mock(running=False),
                       test_mode=True)
    return loop, m


def test_just_me_sends_no_audio_but_a_guest_still_plays():
    loop, m = make_manager()
    try:
        ch = m.main()
        listener = make_listener("1")
        ch.hub.add(listener)
        ch.hub._on_open(pcm_format(RATE, 2))
        m.set_on_air(False, fade=False)
        drain(listener)
        for _ in range(5):
            ch.hub._on_write(Frame(AUDIO, chunk(), 0.0))
        assert audio_out(listener) == []                                         # the laptop's sound stays here
        ch.hub.deliver(0.0, chunk(500))                                          # a guest's phone has the aux
        got = audio_out(listener)
        assert len(got) == 1 and samples(got[0])[0] == 500
        m.set_on_air(True)
        ch.hub._on_write(Frame(AUDIO, chunk(), 0.0))
        assert samples(audio_out(listener)[0])[-1] < 10000                       # back on air, fading in
        room = m.create_side("Corner", ("v:1", "Riya", "🎸"))
        assert room.hub.gate.target == 1.0                                       # new rooms follow the switch
    finally:
        loop.close()


def test_remembered_across_restarts(tmp_path):
    path = str(tmp_path / "onair.json")
    loop, m = make_manager()
    try:
        assert AudioService(m).manager.on_air is True                            # test mode: on air
        svc = AudioService(m, on_air_path=path)
        assert m.on_air is False                                                 # first run for real: just me
        assert all(c.hub.gate.gain == 0 for c in m.channels.values())            # no fade in from nothing
        m.set_on_air(True)
        svc._save_on_air()
        _, m2 = make_manager()
        AudioService(m2, on_air_path=path)
        assert m2.on_air is True and json.loads(open(path).read()) == {"onAir": True}
        (tmp_path / "onair.json").write_text("not json")
        AudioService(m2, on_air_path=path)
        assert m2.on_air is False                                                # a broken file: the safe choice
    finally:
        loop.close()


def as_guest(request):
    return "X-Guest" not in request.headers


@pytest.fixture
def guests():
    with mock.patch.object(door_mod, "is_local", as_guest), \
         mock.patch("app.core.gateway.is_local", as_guest), \
         mock.patch("app.core.http.is_local", as_guest):
        yield


def test_only_the_host_switches_it_and_guests_see_it(guests):
    async def go():
        loop = asyncio.get_running_loop()
        door = Door("ask")
        aux = AuxService(None, door, loop=loop)
        app, manager = make_app(loop, door=door, extra=[aux])
        aux.manager = manager
        client = TestClient(TestServer(app))
        await client.start_server()
        g = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Guest": "1"})
        url = client.make_url
        try:
            await g.post(url("/api/knock"), json={"name": "Riya", "emoji": "🎸"})
            await client.post(f"/api/lobby/{door.lobby()['waiting'][0]['id']}/admit", json={})
            assert (await (await client.get("/api/state")).json())["onAir"] is True
            assert (await (await g.get(url("/api/aux"))).json())["onAir"] is True
            assert (await g.post(url("/api/on-air"), json={"on": False})).status == 403    # a guest can't
            r = await client.post("/api/on-air", json={"on": False})
            assert await r.json() == {"onAir": False}
            assert (await (await g.get(url("/api/aux"))).json())["onAir"] is False         # "Paused by the host"
            assert (await client.post("/api/on-air", json={"on": "yes"})).status == 400
        finally:
            await g.close()
            await client.close()
    asyncio.run(go())
