"""The aux: guests ask to play, the host lets them, they take turns, the host can take it back, and guests start
side rooms of their own. A guest's phone streams its song into the room like any other source."""

import asyncio
import json
import struct
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import door as door_mod
from app.core.door import Door
from app.core.http import NotFound
from app.services.audio import aux as aux_mod
from app.services.audio.aux import MAX_SIDE_ROOMS, AuxService
from app.services.audio.channels import TEST_CHANNELS, ChannelManager, ChannelStore
from helpers import drain, make_app, make_listener

RIYA, ARJUN, MEERA = ("v:1", "Riya", "🎸"), ("v:2", "Arjun", "🎤"), ("v:3", "Meera", "🎧")


class FakeSource:
    def __init__(self, source):
        self.source, self.running, self.status, self.starts, self.stops = source, False, "Fake running", 0, 0

    def start(self, sink):
        self.running = True
        self.starts += 1

    def stop(self, wait=False, timeout=3.0):
        self.running = False
        self.stops += 1


@pytest.fixture
def setup():
    loop = asyncio.new_event_loop()
    m = ChannelManager(loop, "PC", ChannelStore(None, TEST_CHANNELS, test_mode=True), FakeSource, test_mode=True)
    yield m, AuxService(m)
    loop.close()


def mine(view, cid=None):
    return next(r for r in view["rooms"] if r["id"] == (cid or view["main"]))


def test_ask_let_in_take_turns_and_take_back(setup):
    m, aux = setup
    main = m.main()
    assert aux.aux(main).holder is None                         # the host's computer plays by default
    aux.ask(main, RIYA)
    aux.ask(main, ARJUN)
    aux.ask(main, RIYA)                                         # asking twice is still one ask
    assert [p[1] for p in aux.aux(main).asks] == ["Riya", "Arjun"]
    aux.approve(main, "v:1")
    assert aux.aux(main).holder == RIYA                         # free: Riya has it now
    aux.approve(main, "v:2")
    assert aux.aux(main).holder == RIYA and aux.aux(main).queue == [ARJUN]   # busy: Arjun waits his turn
    with pytest.raises(ValueError):
        aux.ask(main, RIYA)                                     # she has it
    with pytest.raises(ValueError):
        aux.ask(main, ARJUN)                                    # he's in line
    with pytest.raises(NotFound):
        aux.approve(main, "v:9")
    aux.ask(main, MEERA)
    aux.decline(main, "v:3")
    assert aux.aux(main).asks == []

    aux.done(main, RIYA)                                        # Riya passes it on: next in line
    assert aux.aux(main).holder == ARJUN and aux.aux(main).queue == []
    aux.take_back(main)                                         # the host can always take it back
    assert aux.aux(main).holder is None
    aux.done(main, ARJUN)                                       # nothing to pass: no change
    assert aux.aux(main).holder is None


def test_what_everyone_sees(setup):
    m, aux = setup
    main = m.main()
    aux.ask(main, RIYA)
    aux.approve(main, "v:1")
    aux.ask(main, ARJUN)
    aux.approve(main, "v:2")
    host = mock.Mock(**{"query": {}})
    with mock.patch.object(aux_mod, "can_host", lambda request, door: request is host):
        seen_by_arjun = mine(aux.view(object(), ARJUN))
        assert seen_by_arjun["holder"] == {"name": "Riya", "emoji": "🎸", "you": False}
        assert seen_by_arjun["mine"] == "queued" and seen_by_arjun["place"] == 1
        assert seen_by_arjun["canApprove"] is False and seen_by_arjun["asks"] == 0     # a count, not who
        aux.ask(main, MEERA)
        seen_by_host = mine(aux.view(host, ("host", "Host", "🎛️")))
        assert seen_by_host["canApprove"] and seen_by_host["asks"][0]["key"] == "v:3"
        assert mine(aux.view(object(), RIYA))["mine"] == "holding"


def test_guests_start_side_rooms(setup):
    m, aux = setup
    room = aux.create_room(RIYA, "Riya & Arjun")
    assert room.side and m.public_list()[-1] == {"id": room.id, "name": "Riya & Arjun", "side": True, "owner": "Riya"}
    assert aux.aux(room).holder == RIYA                         # whoever starts it holds its aux
    assert m.main() is not room
    aux.ask(room, ARJUN)
    with mock.patch.object(aux_mod, "can_host", lambda request, door: False):
        assert aux.can_approve(object(), room, RIYA) and not aux.can_approve(object(), room, MEERA)
        assert not aux.can_approve(object(), m.main(), RIYA)    # but not the main room
    aux.approve(room, "v:2")
    assert aux.aux(room).holder == ARJUN
    aux.done(room, ARJUN)
    assert aux.aux(room).holder == RIYA                         # back to her
    assert all(c["id"] != room.id for c in m.store.load())      # side rooms are never saved
    for i in range(MAX_SIDE_ROOMS - 1):
        aux.create_room(ARJUN, f"Room {i}")
    with pytest.raises(ValueError, match="already"):
        aux.create_room(MEERA, "One too many")
    aux.close_room(room)
    assert room.id not in m.channels
    with pytest.raises(ValueError):
        aux.close_room(m.main())


def test_empty_side_rooms_close(setup):
    m, aux = setup
    t = [0.0]
    aux.now = lambda: t[0]
    room = aux.create_room(RIYA, "Dance floor")
    listener = make_listener("1")
    m.join(room, listener)
    t[0] = 500
    aux.sweep()
    assert room.id in m.channels                                # someone's in it
    m.leave(room, listener)
    aux.sweep()
    t[0] += aux_mod.EMPTY_ROOM_S + 1
    aux.sweep()
    assert room.id not in m.channels


def test_a_guest_the_host_removes_loses_their_turn():
    loop = asyncio.new_event_loop()
    try:
        door = Door("ask")
        m = ChannelManager(loop, "PC", ChannelStore(None, TEST_CHANNELS, test_mode=True), FakeSource, test_mode=True)
        aux = AuxService(m, door)
        v = door.knock(None, "Riya", "🎸", "test", "10.0.0.2")[0]
        door.admit(v.id)
        riya = ("v:" + v.id, "Riya", "🎸")
        aux.ask(m.main(), riya)
        aux.approve(m.main(), riya[0])
        room = aux.create_room(riya, "Riya's")
        door.remove(v.id)
        aux.sweep()
        assert aux.aux(m.main()).holder is None and room.id not in m.channels
    finally:
        loop.close()


def test_side_rooms_have_no_computer_source(setup):
    m, aux = setup
    room = aux.create_room(RIYA, "Quiet corner")
    m.join(room, make_listener("1"))
    assert room.worker is None                                  # only phones play into side rooms


def test_the_host_computer_stops_while_a_guest_plays(setup):
    m, aux = setup
    main = m.main()
    listener = make_listener("1")
    m.join(main, listener)
    worker = main.worker
    assert worker.running
    m.hand_to_guest(main, "Riya")
    assert not worker.running and m.status(main) == "Playing from Riya’s phone"
    m.join(main, make_listener("2"))
    assert not worker.running                                   # a new listener doesn't wake it
    m.hand_back(main)
    assert worker.running and m.status(main) == "Fake running"


# ---- over HTTP, with a real guest page's calls

def as_guest(request):
    return "X-Guest" not in request.headers


@pytest.fixture
def guests():
    with mock.patch.object(door_mod, "is_local", as_guest), \
         mock.patch("app.core.gateway.is_local", as_guest), \
         mock.patch("app.core.http.is_local", as_guest):
        yield


def test_a_guest_asks_is_let_and_plays_into_the_room(guests, monkeypatch):
    monkeypatch.setattr(aux_mod, "HAND_BACK_S", 0.0)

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
            assert (await g.post(url("/api/aux/ask"), json={})).status == 403      # not let in yet
            await g.post(url("/api/knock"), json={"name": "Riya", "emoji": "🎸"})
            vid = door.lobby()["waiting"][0]["id"]
            await client.post(f"/api/lobby/{vid}/admit", json={})
            view = await (await g.post(url("/api/aux/ask"), json={})).json()
            assert mine(view)["mine"] == "asked"
            assert (await g.post(url("/api/aux/approve"), json={"who": "v:" + vid})).status == 403
            r = await g.get(url("/api/aux/stream"))
            assert r.status == 403                                                  # not her turn yet
            state = await (await client.get("/api/state")).json()
            assert state["aux"]["rooms"][0]["asks"][0]["name"] == "Riya"
            await client.post("/api/aux/approve", json={"who": "v:" + vid})
            assert mine(await (await g.get(url("/api/aux"))).json())["mine"] == "holding"

            main = manager.main()
            listener = make_listener("9")
            manager.join(main, listener)
            drain(listener)
            async with g.ws_connect(url("/api/aux/stream")) as ws:
                await ws.send_json({"type": "format", "rate": 44100})
                await ws.send_bytes(struct.pack("<4h", 100, -100, 200, -200))
                await ws.send_bytes(b"\x00\x01\x02")                                # not whole frames: ignored
                got, after = [], []
                for _ in range(100):
                    for x in drain(listener):
                        x = json.loads(x) if isinstance(x, str) else x
                        if isinstance(x, dict) and x.get("type") == "format":
                            got.append(x)
                            after = []
                        elif isinstance(x, bytes):
                            after.append(x)
                    if got and got[-1]["rate"] == 44100 and after:
                        break
                    await asyncio.sleep(0.02)
                assert got[-1]["rate"] == 44100                                     # the phone's format, then its audio
                assert after[0].endswith(struct.pack("<4h", 100, -100, 200, -200))
                assert manager.status(main) == "Playing from Riya’s phone"
                await g.post(url("/api/aux/done"), json={})                         # she passes the aux on
                msg = await ws.receive()
                assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)
            await asyncio.sleep(0.05)
            assert manager.status(main) != "Playing from Riya’s phone"              # the host's computer again

            view = await (await g.post(url("/api/rooms"), json={"name": "Riya's corner"})).json()
            room = view["created"]
            assert mine(view, room)["holder"]["you"] and mine(view, room)["canApprove"]
            assert (await client.post(f"/api/rooms/{room}/close", json={})).status == 200
            assert (await g.post(url("/api/rooms"), json={"name": ""})).status == 400
        finally:
            await g.close()
            await client.close()
    asyncio.run(go())
