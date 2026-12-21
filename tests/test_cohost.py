"""Co-host: the host hands a trusted guest the jobs that keep a party moving (letting people in, the movie,
song requests, chat moderation) without handing over the laptop. Only the host makes or unmakes co-hosts."""

import asyncio
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import door as door_mod
from app.core.door import Door
from app.services.chat.service import ChatService
from app.services.files.service import FilesService
from app.services.requests.service import RequestsService
from app.services.watch.service import WatchService
from helpers import make_app


def as_guest(request):
    return "X-Guest" not in request.headers


@pytest.fixture
def guests():
    with mock.patch.object(door_mod, "is_local", as_guest), \
         mock.patch("app.core.gateway.is_local", as_guest), \
         mock.patch("app.core.http.is_local", as_guest), \
         mock.patch.object(door_mod, "KNOCK_EVERY_S", 0):       # both guests knock from this one address
        yield


def test_set_cohost():
    door = Door("ask")
    v, _ = door.knock(None, "Riya", "🎸", "iPhone", "10.0.0.2")
    with pytest.raises(ValueError, match="Let Riya in first"):
        door.set_cohost(v.id)
    door.admit(v.id)
    door.set_cohost(v.id)
    assert door.lobby()["guests"][0]["cohost"] and v.own()["cohost"]
    door.remove(v.id)
    assert not v.cohost                                     # removing someone ends their co-hosting


def test_a_cohost_helps_run_the_party(guests, tmp_path):
    (tmp_path / "Film.mp4").write_bytes(b"\x00" * 1024)

    async def go():
        door = Door("ask")
        watch = WatchService(door, None, FilesService(None, str(tmp_path)))
        chat, requests = ChatService(door, None), RequestsService(door, None)
        app, _ = make_app(asyncio.get_running_loop(), door=door, extra=[watch, chat, requests])
        client = TestClient(TestServer(app))
        await client.start_server()
        jar = lambda: aiohttp.CookieJar(unsafe=True)              # noqa: E731
        riya = aiohttp.ClientSession(cookie_jar=jar(), headers={"X-Guest": "1"})
        arjun = aiohttp.ClientSession(cookie_jar=jar(), headers={"X-Guest": "1"})
        try:
            url = client.make_url
            await riya.post(url("/api/knock"), json={"name": "Riya", "emoji": "🎸"})
            rid = door.lobby()["waiting"][0]["id"]
            await client.post(f"/api/lobby/{rid}/admit", json={})
            assert (await riya.get(url("/api/lobby"))).status == 403          # a plain guest can't see the door
            assert (await riya.post(url("/api/watch/start"), json={"path": "Film.mp4"})).status == 403
            assert (await riya.post(url(f"/api/guests/{rid}/cohost"), json={})).status == 403  # can't promote herself

            r = await client.post(f"/api/guests/{rid}/cohost", json={})
            assert r.status == 200 and (await r.json())["guests"][0]["cohost"]
            assert (await (await riya.get(url("/api/door"))).json())["visitor"]["cohost"]

            await arjun.post(url("/api/knock"), json={"name": "Arjun", "emoji": "🎤"})
            lobby = await (await riya.get(url("/api/lobby"))).json()
            aid = lobby["waiting"][0]["id"]
            r = await riya.post(url(f"/api/lobby/{aid}/admit"), json={})
            assert r.status == 200 and door.lobby()["guests"][1]["name"] == "Arjun"   # Riya let Arjun in

            r = await riya.post(url("/api/watch/start"), json={"path": "Film.mp4"})
            assert r.status == 200 and (await r.json())["control"]
            assert (await riya.post(url("/api/watch/play"), json={})).status == 200
            seen = await (await arjun.get(url("/api/watch"))).json()
            assert seen["playing"] and not seen["control"]                       # Arjun just watches
            assert (await arjun.post(url("/api/watch/pause"), json={})).status == 403

            await arjun.post(url("/api/chat"), json={"text": "spam spam"})
            mid = (await (await arjun.get(url("/api/chat"))).json())["messages"][-1]["id"]
            assert (await riya.post(url(f"/api/chat/{mid}/delete"), json={})).status == 200   # she moderates
            assert (await riya.post(url("/api/chat/clear"), json={})).status == 200

            assert (await riya.post(url(f"/api/guests/{aid}/cohost"), json={})).status == 403  # only the host promotes
            await client.post(f"/api/guests/{aid}/cohost", json={})
            r = await riya.post(url(f"/api/guests/{aid}/remove"), json={})
            assert r.status == 400                                               # a co-host can't remove a co-host

            await client.post(f"/api/guests/{rid}/uncohost", json={})
            assert (await riya.get(url("/api/lobby"))).status == 403
            assert (await riya.post(url("/api/watch/stop"), json={})).status == 403
        finally:
            await riya.close()
            await arjun.close()
            await client.close()
    asyncio.run(go())
