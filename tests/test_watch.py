"""Watch together: the host plays one video from the home drive, and every screen in the party works out the same
spot from the host's clock. Guests outside the party can't see what's on or fetch the video."""

import asyncio
import os
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import door as door_mod
from app.core.door import Door
from app.core.http import NotFound
from app.services.files.service import FilesService
from app.services.watch.service import SEEN_S, WatchService, clean_position
from helpers import make_app


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def drive(tmp_path):
    (tmp_path / "Movies").mkdir()
    (tmp_path / "Movies" / "Night Out.mp4").write_bytes(b"\x00" * 4096)
    (tmp_path / "notes.txt").write_text("not a video")
    return FilesService(None, str(tmp_path))


def test_positions():
    assert clean_position("12.34567") == 12.346
    assert clean_position(-4) == 0 and clean_position(float("nan")) == 0
    assert clean_position(500, duration=90) == 90
    with pytest.raises(ValueError):
        clean_position("soon")


def test_play_pause_seek_follow_the_host_clock(drive):
    clock = Clock()
    w = WatchService(files=drive, now=clock)
    with pytest.raises(NotFound):
        w.play()                                            # nothing picked yet
    with pytest.raises(ValueError):
        w.start("notes.txt")
    with pytest.raises(NotFound):
        w.start("../secret.mp4")
    w.start("Movies/Night Out.mp4")
    seq = w.seq
    assert w.public()["title"] == "Night Out" and not w.playing and w.where() == 0
    w.play()
    clock.t += 12.5
    assert w.where() == 12.5                                # every screen computes this from `at` + `position`
    w.pause()
    clock.t += 30
    assert w.where() == 12.5 and w.seq > seq
    w.seek(60)
    w.set_duration(75)
    w.play()
    clock.t += 100
    assert w.where() == 75                                  # stops at the end
    w.pause()
    w.play()
    assert w.where() == 0                                   # Play at the end starts again
    w.set_duration("junk")
    w.stop()
    assert w.public()["on"] is False and w.path is None


def test_who_is_watching(drive):
    clock = Clock()
    w = WatchService(files=drive, now=clock)
    w.start("Movies/Night Out.mp4")
    w.public(("v:1", "Riya", "🎸"))
    clock.t += 2
    w.public(("v:2", "Arjun", "🎤"))
    assert [x["name"] for x in w.watching()] == ["Riya", "Arjun"]
    clock.t += SEEN_S - 1
    assert [x["name"] for x in w.watching()] == ["Arjun"]    # Riya closed the player


def as_guest(request):
    return "X-Guest" not in request.headers


@pytest.fixture
def guests():
    with mock.patch.object(door_mod, "is_local", as_guest), \
         mock.patch("app.core.gateway.is_local", as_guest), \
         mock.patch("app.core.http.is_local", as_guest):
        yield


def test_only_the_party_watches_and_only_the_host_controls(guests, drive):
    async def go():
        door = Door("ask")
        watch = WatchService(door, None, drive)
        app, _ = make_app(asyncio.get_running_loop(), door=door, extra=[watch])
        client = TestClient(TestServer(app))
        await client.start_server()
        g = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Guest": "1"})
        try:
            url = client.make_url
            videos = (await (await client.get("/api/watch/videos")).json())["videos"]
            assert [v["name"] for v in videos] == ["Night Out.mp4"]
            r = await client.post("/api/watch/start", json={"path": "Movies/Night Out.mp4"})
            assert (await r.json())["on"]
            assert (await g.get(url("/api/watch"))).status == 403          # not let in: can't see what's on
            assert (await g.get(url("/watch/video"))).status == 403        # or fetch it
            assert (await g.get(url("/api/watch/videos"))).status == 403   # or list the drive
            assert (await g.get(url("/watch"))).status == 200              # the page itself says "knock first"
            await g.post(url("/api/knock"), json={"name": "Riya", "emoji": "🎸"})
            visitor = door.lobby()["waiting"][0]
            await client.post(f"/api/lobby/{visitor['id']}/admit", json={})
            body = await (await g.get(url("/api/watch"))).json()
            assert body["title"] == "Night Out" and not body["host"] and body["watching"][0]["name"] == "Riya"
            r = await g.get(url(body["src"]), headers={"Range": "bytes=0-99"})
            assert r.status == 206 and len(await r.read()) == 100         # seeking works
            assert (await g.post(url("/api/watch/play"), json={})).status == 403      # only the host plays
            assert (await g.post(url("/api/watch/stop"), json={})).status == 403
            r = await g.post(url("/api/watch/duration"), json={"seconds": 5400.5})
            assert (await r.json())["duration"] == 5400.5
            r = await g.post(url("/api/watch/duration"), json={"seconds": 3})
            assert (await r.json())["duration"] == 5400.5              # the first report sticks
            r = await g.post(url("/api/watch/duration"), json={"seconds": 1},
                             headers={"Origin": "http://evil.example"})
            assert r.status == 403
            peek = await (await g.get(url("/api/watch?peek=1"))).json()
            assert peek["on"]
            state = await (await client.get("/api/state")).json()
            assert state["watch"]["on"] and state["watch"]["title"] == "Night Out"
            await client.post("/api/watch/stop", json={})
            assert (await g.get(url("/watch/video"))).status == 404
        finally:
            await g.close()
            await client.close()
    asyncio.run(go())
