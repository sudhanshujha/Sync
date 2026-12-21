"""The door: guests knock, the host lets them in, and only guests who are in can open a socket."""

import asyncio
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import door as door_mod
from app.core.door import CLOSE_REMOVED, CODE_LENGTH, COOKIE, SYMBOLS, Door, clean_name, device_label
from helpers import make_app

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_names_and_devices():
    assert clean_name("  Riya \n <b>K</b> ") == "Riya bK/b"
    assert len(clean_name("x" * 100)) == 24
    with pytest.raises(ValueError):
        clean_name("   ")
    assert device_label(IPHONE) == "iPhone · Safari"
    assert device_label("Mozilla/5.0 (Linux; Android 14) Chrome/120 Mobile") == "Android · Chrome"
    assert device_label("Mozilla/5.0 (Windows NT 10.0) Chrome/120 Edg/120") == "Windows PC · Edge"
    assert device_label(None) == "Device"


def test_knock_admit_and_presence():
    clock = Clock()
    d = Door("ask", now=clock)
    v, token = d.knock(None, "Riya", "🎸", IPHONE, "192.168.1.20")
    assert v.status == "waiting" and token and v.emoji == "🎸"
    assert len(v.code) == CODE_LENGTH and all(0 <= c < SYMBOLS for c in v.code)
    assert all(a != b for a, b in zip(v.code, v.code[1:]))        # no symbol twice in a row
    assert d.heard([9, 9, 9, 9]) is None
    assert d.heard(list(v.code)) is v and v.heard_at == clock.t
    lobby = d.lobby()
    assert [w["name"] for w in lobby["waiting"]] == ["Riya"] and lobby["waiting"][0]["heard"]
    d.admit(v.id)
    assert d.lobby()["guests"][0]["name"] == "Riya" and not d.lobby()["waiting"]
    assert d.heard(list(v.code)) is None              # a code only counts while its guest waits


def test_knock_limits():
    clock = Clock()
    d = Door("ask", now=clock)
    d.knock(None, "A", "🎧", "", "10.0.0.1")
    with pytest.raises(PermissionError, match="too fast"):
        d.knock(None, "B", "🎧", "", "10.0.0.1")
    clock.t += 3
    v, token = d.knock(None, "B", "not-an-emoji", "", "10.0.0.1")
    assert v.emoji == "🎧"
    d.set_mode("locked")
    with pytest.raises(PermissionError, match="locked"):
        d.knock(None, "C", "🎧", "", "10.0.0.2")
    with pytest.raises(ValueError):
        d.set_mode("wide open")


def test_waiting_knocks_expire():
    clock = Clock()
    d = Door("ask", now=clock)
    v, _ = d.knock(None, "Late", "🎧", "", "10.0.0.1")
    clock.t += 16 * 60
    assert d.lobby()["waiting"] == [] and v.status == "declined"


def test_codes_are_unique_among_waiting_guests():
    clock = Clock()
    d = Door("ask", now=clock)
    codes = set()
    for i in range(25):
        clock.t += 3
        v, _ = d.knock(None, f"G{i}", "🎧", "", f"10.0.0.{i}")
        codes.add(v.code)
    assert len(codes) == 25


def test_knocking_again_keeps_the_pass():
    clock = Clock()
    d = Door("ask", now=clock)
    v, token = d.knock(None, "Riya", "🎧", "", "10.0.0.1")
    d.decline(v.id)
    clock.t += 3
    again, token2 = d.knock(token, "Riya K", "🎸", "", "10.0.0.1")
    assert again is v and token2 == token and v.status == "waiting" and v.name == "Riya K"


# ---- through the real gateway. Requests with the X-Guest header act as a phone on the Wi-Fi.
def as_guest(request):
    return "X-Guest" not in request.headers


async def start(mode="ask"):
    door = Door(mode)
    app, manager = make_app(asyncio.get_running_loop(), door=door)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, manager, door


def guest_session(client):
    return aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"X-Guest": "1"})


@pytest.fixture
def guests():
    with mock.patch.object(door_mod, "is_local", as_guest), \
         mock.patch("app.core.gateway.is_local", as_guest):
        yield


async def ws_status(session, url):
    try:
        ws = await session.ws_connect(url)
    except aiohttp.WSServerHandshakeError as e:
        return e.status
    await ws.close()
    return 101


def test_guest_must_knock_and_be_let_in(guests):
    async def go():
        client, manager, door = await start()
        g = guest_session(client)
        try:
            ws_url = client.make_url("/ws?channel=tone-440")
            assert await ws_status(g, ws_url) == 403                       # not in yet
            d = await (await g.get(client.make_url("/api/door"))).json()
            assert d["mode"] == "ask" and not d["admitted"] and d["visitor"] is None
            r = await g.post(client.make_url("/api/knock"), json={"name": "Riya", "emoji": "🎸"},
                             headers={"User-Agent": IPHONE})
            assert r.status == 200
            me = await r.json()
            assert me["status"] == "waiting" and len(me["code"]) == CODE_LENGTH
            assert COOKIE in {c.key for c in g.cookie_jar}
            assert await ws_status(g, ws_url) == 403                       # knocked, not let in

            lobby = await (await client.get("/api/lobby")).json()          # the host, on the PC
            [visitor] = lobby["waiting"]
            assert visitor["name"] == "Riya" and visitor["device"] == "iPhone · Safari" and not visitor["heard"]
            heard = await (await client.post("/api/presence", json={"code": me["code"]})).json()
            assert heard["heard"]["id"] == visitor["id"]
            r = await client.post(f"/api/lobby/{visitor['id']}/admit", json={})
            assert (await r.json())["guests"][0]["name"] == "Riya"

            d = await (await g.get(client.make_url("/api/door"))).json()
            assert d["admitted"] and d["visitor"]["status"] == "admitted" and d["visitor"]["code"] is None
            ws = await g.ws_connect(ws_url)                                # in: the socket opens
            msg = await ws.receive_json(timeout=2)
            assert msg["type"] in ("format", "channels", "sync", "role")
            lobby = await (await client.get("/api/lobby")).json()
            assert lobby["guests"][0]["connected"] == 1

            r = await client.post(f"/api/guests/{visitor['id']}/remove", json={})   # removed: socket closes
            assert r.status == 200
            while True:
                m = await ws.receive(timeout=2)
                if m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                    break
            assert ws.close_code == CLOSE_REMOVED
            assert await ws_status(g, ws_url) == 403
        finally:
            await g.close()
            await client.close()
            manager.stop_all()
    asyncio.run(go())


def test_open_door_and_locking(guests):
    async def go():
        client, manager, door = await start("open")
        g = guest_session(client)
        try:
            ws_url = client.make_url("/ws?channel=tone-440")
            ws = await g.ws_connect(ws_url)                                # open: anyone listens
            await ws.receive_json(timeout=2)
            assert (await (await client.get("/api/lobby")).json())["anonymous"] == 1
            await client.post("/api/door", json={"mode": "ask"})           # shut: they have to knock now
            while True:
                m = await ws.receive(timeout=2)
                if m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                    break
            assert ws.close_code == door_mod.CLOSE_DOOR_SHUT
            await client.post("/api/door", json={"mode": "locked"})
            r = await g.post(client.make_url("/api/knock"), json={"name": "Late"})
            assert r.status == 403 and "locked" in (await r.json())["error"]
        finally:
            await g.close()
            await client.close()
            manager.stop_all()
    asyncio.run(go())


def test_guests_cant_run_the_door(guests):
    async def go():
        client, manager, door = await start()
        g = guest_session(client)
        try:
            for method, path, body in (("GET", "/api/lobby", None), ("POST", "/api/door", {"mode": "open"}),
                                       ("POST", "/api/presence", {"code": [0, 1, 2, 3]})):
                with mock.patch("app.core.http.is_local", as_guest):
                    r = await g.request(method, client.make_url(path), json=body)
                assert r.status == 403, path
            r = await g.post(client.make_url("/api/knock"), json={"name": "X"},
                             headers={"Origin": "http://evil.example"})
            assert r.status == 403                                          # other sites can't knock for you
            r = await client.post("/api/presence", json={"code": [9, 9, 9, 9]})
            assert r.status == 400
        finally:
            await g.close()
            await client.close()
            manager.stop_all()
    asyncio.run(go())
