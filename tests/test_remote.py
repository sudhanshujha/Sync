"""Phone remote: only the host's own paired phone can drive the laptop, and only while the host has it on."""

import asyncio
import json
from unittest import mock

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.core import pairing as pairing_mod
from app.core.door import Door
from app.core.pairing import Pairing
from app.services.remote.service import RecordingInput, RemoteService, apply
from helpers import make_app


def test_messages_are_checked():
    inp = RecordingInput()
    apply(inp, {"t": "move", "dx": 5, "dy": -3})
    apply(inp, {"t": "move", "dx": 99999, "dy": 0})                  # capped
    apply(inp, {"t": "click", "b": "right"})
    apply(inp, {"t": "click", "n": 2})
    apply(inp, {"t": "scroll", "dy": 40})
    apply(inp, {"t": "text", "s": "hi\nthere\x07"})                 # a new line presses Enter; control chars go
    apply(inp, {"t": "key", "k": "c", "mods": ["cmd"]})
    apply(inp, {"t": "media", "k": "playpause"})
    assert inp.events == [["move", 5, -3], ["move", 400, 0], ["click", "right", 1], ["click", "left", 2],
                          ["scroll", 0, 40], ["text", "hi"], ["key", "enter", []], ["text", "there"],
                          ["key", "c", ["cmd"]], ["media", "playpause"]]
    for bad in ({"t": "key", "k": "power"}, {"t": "key", "k": "c", "mods": ["fn"]}, {"t": "media", "k": "eject"},
                {"t": "move", "dx": "x", "dy": 1}, {"t": "move", "dx": float("nan"), "dy": 1},
                {"t": "text", "s": "a" * 501}, {"t": "shell"}):
        with pytest.raises(ValueError):
            apply(inp, bad)


def remote(request):
    return "X-Remote" not in request.headers


@pytest.fixture
def lan():
    with mock.patch.object(pairing_mod, "is_local", remote), \
         mock.patch("app.core.door.is_local", remote), \
         mock.patch("app.core.gateway.is_local", remote), \
         mock.patch("app.core.http.is_local", remote):
        yield


def test_only_the_hosts_paired_phone_while_on(lan):
    async def go():
        pairing = Pairing()
        door = Door("open", home=lambda r: pairing.device_for(r) is not None)
        inp = RecordingInput()
        svc = RemoteService(pairing, inp)
        app, manager = make_app(asyncio.get_running_loop(), door=door, extra=[pairing, svc])
        host = TestClient(TestServer(app))
        await host.start_server()
        url = host.make_url
        hdr = {"X-Remote": "1"}
        phone = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers=hdr)
        guest = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), headers=hdr)
        origin = {"Origin": str(url("/")).rstrip("/")}
        try:
            code = (await (await host.post("/api/pair/code", json={})).json())["code"]
            await phone.post(url("/api/pair"), json={"code": code, "name": "My iPhone"})

            assert (await guest.get(url("/api/remote"))).status == 403              # guests: not even the status
            assert (await phone.get(url("/api/remote"))).status == 200
            assert (await phone.post(url("/api/remote"), json={"enabled": True})).status == 403   # only the laptop
            with pytest.raises(aiohttp.WSServerHandshakeError) as off:              # off until the host turns it on
                await phone.ws_connect(url("/api/remote/ws"), headers=origin)
            assert off.value.status == 403

            assert (await (await host.post("/api/remote", json={"enabled": True})).json())["enabled"]
            with pytest.raises(aiohttp.WSServerHandshakeError) as g:
                await guest.ws_connect(url("/api/remote/ws"), headers=origin)
            assert g.value.status == 403
            with pytest.raises(aiohttp.WSServerHandshakeError):                     # another site can't use it
                await phone.ws_connect(url("/api/remote/ws"), headers={"Origin": "http://evil.example"})

            ws = await phone.ws_connect(url("/api/remote/ws"), headers=origin)
            await ws.send_str(json.dumps({"t": "move", "dx": 10, "dy": 4}))
            await ws.send_str(json.dumps({"t": "text", "s": "hello"}))
            await ws.send_str(json.dumps({"t": "key", "k": "power"}))
            err = await ws.receive_json(timeout=2)
            assert err["error"] == "unknown key"
            status = await (await host.get("/api/remote")).json()
            assert status["using"] == ["My iPhone"]
            assert inp.events == [["move", 10, 4], ["text", "hello"]]

            await host.post("/api/remote", json={"enabled": False})               # off: the phone is dropped
            msg = await ws.receive(timeout=2)
            assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED) and ws.close_code == 4403
            assert (await (await host.get("/api/remote")).json())["using"] == []
        finally:
            await phone.close()
            await guest.close()
            await host.close()
            manager.stop_all()

    asyncio.run(go())


def test_says_what_the_computer_needs():
    class Locked(RecordingInput):
        def allowed(self):
            return False

        def how_to_allow(self):
            return "Allow it in Accessibility."
    s = RemoteService(None, Locked()).status()
    assert s["available"] and not s["allowed"] and s["how"] == "Allow it in Accessibility."
    s = RemoteService(None, None).status()
    assert not s["available"] and "Mac or Windows" in s["how"]
