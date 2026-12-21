"""Party chat: people in the party post and react, the host moderates, and nobody outside can read or post."""

import asyncio
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import door as door_mod
from app.core.door import Door
from app.services.chat.service import BURST, KEEP, SEND_EVERY_S, ChatService, clean_text
from helpers import make_app

RIYA, ARJUN, HOST = ("v:1", "Riya", "🎸"), ("v:2", "Arjun", "🎤"), ("host", "Host", "🎛️")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_text():
    assert clean_text("  hi\tthere \x07 ") == "hi there"
    assert clean_text("a\n\n\n\nb") == "a\n\nb"
    assert clean_text("<b>ok</b>") == "<b>ok</b>"            # kept as text; the pages never render it as HTML
    with pytest.raises(ValueError):
        clean_text(" \n ")
    with pytest.raises(ValueError):
        clean_text("x" * 301)


def test_send_react_and_delete():
    clock = Clock()
    s = ChatService(now=clock)
    m = s.send(RIYA, "Who's got the snacks?")
    clock.t += 2
    s.send(ARJUN, "On my way")
    s.react(ARJUN, m.id, "😂")
    s.react(HOST, m.id, "😂")
    seen = s.listing("v:2")["messages"]
    assert [x["text"] for x in seen] == ["Who's got the snacks?", "On my way"]
    assert seen[0]["reactions"] == [{"emoji": "😂", "count": 2, "mine": True}]
    assert seen[1]["mine"] and not seen[0]["mine"]
    s.react(ARJUN, m.id, "😂", on=False)
    assert s.listing()["messages"][0]["reactions"][0]["count"] == 1
    with pytest.raises(ValueError):
        s.react(RIYA, m.id, "💩")
    with pytest.raises(PermissionError):
        s.remove(m.id, ARJUN)                               # not theirs
    s.remove(m.id, RIYA)
    assert len(s.listing()["messages"]) == 1
    s.clear()
    assert s.listing()["messages"] == []


def test_rate_limits_and_trim():
    clock = Clock()
    s = ChatService(now=clock)
    s.send(RIYA, "one")
    with pytest.raises(PermissionError, match="one message a second"):
        s.send(RIYA, "two")
    for i in range(BURST - 1):
        clock.t += SEND_EVERY_S
        s.send(RIYA, f"more {i}")
    clock.t += SEND_EVERY_S
    with pytest.raises(PermissionError, match="a lot"):
        s.send(RIYA, "too many")
    clock.t += 60
    s.send(RIYA, "after a break")
    for i in range(KEEP + 5):
        s.send(HOST, f"host {i}")                          # the host has no limits
    messages = s.listing()["messages"]
    assert len(messages) == KEEP and messages[-1]["text"] == f"host {KEEP + 4}"


def as_guest(request):
    return "X-Guest" not in request.headers


@pytest.fixture
def guests():
    with mock.patch.object(door_mod, "is_local", as_guest), \
         mock.patch("app.core.gateway.is_local", as_guest), \
         mock.patch("app.core.http.is_local", as_guest):
        yield


def test_only_the_party_chats(guests):
    async def go():
        door = Door("ask")
        chat = ChatService(door, None)
        app, _ = make_app(asyncio.get_running_loop(), door=door, extra=[chat])
        client = TestClient(TestServer(app))
        await client.start_server()
        g = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Guest": "1"})
        try:
            url = client.make_url
            await client.post("/api/chat", json={"text": "Welcome!"})
            r = await g.get(url("/api/chat"))
            assert r.status == 403                          # not let in yet: can't read
            r = await g.post(url("/api/chat"), json={"text": "hi"})
            assert r.status == 403
            await g.post(url("/api/knock"), json={"name": "Riya", "emoji": "🎸"})
            visitor = door.lobby()["waiting"][0]
            await client.post(f"/api/lobby/{visitor['id']}/admit", json={})
            body = await (await g.get(url("/api/chat"))).json()
            assert body["messages"][0]["text"] == "Welcome!" and body["messages"][0]["host"]
            assert body["me"] == {"name": "Riya", "emoji": "🎸"}
            r = await g.post(url("/api/chat"), json={"text": "Thanks for having me"})
            assert r.status == 200
            mine = (await r.json())["messages"][-1]
            assert mine["by"] == "Riya" and mine["mine"]
            r = await g.post(url("/api/chat"), json={"text": "again"})
            assert r.status == 429
            r = await g.post(url(f"/api/chat/{mine['id']}/react"), json={"emoji": "🔥"})
            assert (await r.json())["messages"][-1]["reactions"][0]["mine"]
            r = await g.post(url("/api/chat"), data="text=x")
            assert r.status == 415
            r = await g.post(url("/api/chat"), json={"text": "x"}, headers={"Origin": "http://evil.example"})
            assert r.status == 403
            r = await g.post(url("/api/chat/clear"), json={})
            assert r.status == 403                          # only the host clears
            first = body["messages"][0]["id"]
            r = await g.post(url(f"/api/chat/{first}/delete"), json={})
            assert r.status == 403                          # not hers
            state = await (await client.get("/api/state")).json()
            assert state["chat"]["count"] == 2 and state["chat"]["last"]["by"] == "Riya"
            r = await client.post("/api/chat/clear", json={})
            assert (await r.json())["messages"] == []
        finally:
            await g.close()
            await client.close()
    asyncio.run(go())
