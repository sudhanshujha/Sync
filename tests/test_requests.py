"""Song requests: guests ask and vote, the host plays them in order, and only people in the party can ask."""

import asyncio
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import door as door_mod
from app.core.door import Door
from app.services.requests import service as req_mod
from app.services.requests.service import (ASK_EVERY_S, KEEP_PLAYED, MAX_OPEN_EACH, RequestsService, clean_text,
                                           find_link)
from helpers import make_app

RIYA, ARJUN, HOST = ("v:1", "Riya", "🎸"), ("v:2", "Arjun", "🎤"), ("host", "PC", "🎛️")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_text_and_links():
    assert clean_text("  Tum Hi Ho \n <b>") == "Tum Hi Ho b"
    with pytest.raises(ValueError):
        clean_text("  ")
    with pytest.raises(ValueError):
        clean_text("x" * 101)
    assert find_link("https://youtu.be/abc") == "https://youtu.be/abc"
    assert find_link("Tum Hi Ho Arijit") == "https://www.youtube.com/results?search_query=Tum+Hi+Ho+Arijit"
    assert find_link("javascript:alert(1)").startswith("https://www.youtube.com/results")


def test_ask_vote_and_order():
    clock = Clock()
    s = RequestsService(now=clock)
    a, added = s.ask(RIYA, "Kesariya")
    assert added
    clock.t += 1
    b, _ = s.ask(ARJUN, "Levitating")
    clock.t += 1
    same, added = s.ask(ARJUN, "kesariya!")          # the same song counts as a vote
    assert same is a and not added
    listing = s.listing("v:2")
    assert [r["text"] for r in listing["waiting"]] == ["Kesariya", "Levitating"]
    assert listing["waiting"][0]["votes"] == 2 and listing["waiting"][0]["voted"]
    assert listing["waiting"][1]["mine"] and not listing["waiting"][0]["mine"]
    s.vote(RIYA, b.id)
    s.vote(HOST, b.id)
    assert [r["text"] for r in s.listing()["waiting"]] == ["Levitating", "Kesariya"]
    s.vote(HOST, b.id, on=False)
    s.vote(RIYA, b.id, on=False)
    assert [r["text"] for r in s.listing()["waiting"]] == ["Kesariya", "Levitating"]   # ties: first asked first


def test_play_done_and_trim():
    clock = Clock()
    s = RequestsService(now=clock)
    ids = []
    for i in range(KEEP_PLAYED + 3):
        clock.t += 1
        ids.append(s.ask(HOST, f"Song {i}")[0].id)
    s.play(ids[0])
    assert s.listing()["playing"]["text"] == "Song 0"
    clock.t += 1
    s.play(ids[1])                                       # the one before moves to played
    listing = s.listing()
    assert listing["playing"]["text"] == "Song 1" and listing["played"][0]["text"] == "Song 0"
    with pytest.raises(ValueError):
        s.vote(RIYA, ids[0])
    for rid in ids[2:]:
        clock.t += 1
        s.play(rid)
    s.done(ids[-1])
    assert s.listing()["playing"] is None
    assert len(s.listing()["played"]) == KEEP_PLAYED


def test_limits_and_withdraw():
    clock = Clock()
    s = RequestsService(now=clock)
    r, _ = s.ask(RIYA, "One")
    with pytest.raises(PermissionError, match="every few seconds"):
        s.ask(RIYA, "Two")
    for i in range(MAX_OPEN_EACH - 1):
        clock.t += ASK_EVERY_S
        s.ask(RIYA, f"More {i}")
    clock.t += ASK_EVERY_S
    with pytest.raises(PermissionError, match="already have"):
        s.ask(RIYA, "Too many")
    with pytest.raises(PermissionError):
        s.remove(r.id, ARJUN)                            # not theirs
    s.remove(r.id, RIYA)
    clock.t += ASK_EVERY_S
    s.ask(RIYA, "Room again")                            # taking one back frees a slot
    for i in range(5):
        s.ask(HOST, f"Host {i}")                          # the host has no limits


# ---- through the real gateway. Requests with the X-Guest header act as a phone on the Wi-Fi.
def as_guest(request):
    return "X-Guest" not in request.headers


@pytest.fixture
def guests():
    with mock.patch.object(door_mod, "is_local", as_guest), \
         mock.patch.object(req_mod, "is_local", as_guest), \
         mock.patch("app.core.gateway.is_local", as_guest), \
         mock.patch("app.core.http.is_local", as_guest):
        yield


def test_guests_ask_and_host_plays(guests):
    async def go():
        door = Door("ask")
        requests = RequestsService(door, None, "PC")
        app, _ = make_app(asyncio.get_running_loop(), door=door, extra=[requests])
        client = TestClient(TestServer(app))
        await client.start_server()
        g = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Guest": "1"})
        try:
            url = client.make_url
            r = await g.post(url("/api/requests"), json={"text": "Kesariya"})
            assert r.status == 403                          # knock first
            r = await g.post(url("/api/knock"), json={"name": "Riya", "emoji": "🎸"})
            visitor = door.lobby()["waiting"][0]
            await client.post(f"/api/lobby/{visitor['id']}/admit", json={})
            r = await g.post(url("/api/requests"), json={"text": "Kesariya"})
            assert r.status == 200
            body = await r.json()
            assert body["added"] and body["waiting"][0]["by"] == "Riya" and body["waiting"][0]["mine"]
            rid = body["id"]
            r = await g.post(url("/api/requests"), data="text=x")
            assert r.status == 415
            r = await g.post(url(f"/api/requests/{rid}/play"), json={})
            assert r.status == 403                          # only the host plays
            r = await client.post(f"/api/requests/{rid}/play", json={})
            assert (await r.json())["playing"]["text"] == "Kesariya"
            state = await (await client.get("/api/state")).json()
            assert state["requests"]["playing"]["by"] == "Riya"
            seen = await (await g.get(url("/api/requests"))).json()
            assert seen["playing"]["text"] == "Kesariya" and not seen["waiting"]
            r = await g.post(url("/api/requests"), json={"text": "x"}, headers={"Origin": "http://evil.example"})
            assert r.status == 403
        finally:
            await g.close()
            await client.close()
    asyncio.run(go())


def test_open_door_guests_can_ask(guests):
    async def go():
        door = Door("open")
        app, _ = make_app(asyncio.get_running_loop(), door=door, extra=[RequestsService(door, None, "PC")])
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            r = await client.post("/api/requests", json={"text": "Levitating"}, headers={"X-Guest": "1"})
            assert r.status == 200 and (await r.json())["waiting"][0]["by"] == "A guest"
        finally:
            await client.close()
    asyncio.run(go())
