"""Party P0s: the host sets each device's volume, devices are named in the host's lists, and the share page."""

import asyncio
import json

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from helpers import make_app

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Mobile Safari/604.1"


async def started():
    app, manager = make_app(asyncio.get_running_loop())
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, manager


async def next_of(ws, kind):
    while True:
        msg = await ws.receive(timeout=3)
        if msg.type == WSMsgType.TEXT and json.loads(msg.data).get("type") == kind:
            return json.loads(msg.data)


async def listeners(client):
    state = await (await client.get("/api/state")).json()
    return [l for ch in state["channels"] for l in ch["listeners"]]


def test_host_sets_a_devices_volume_and_mute():
    async def go():
        client, manager = await started()
        try:
            ws = await client.ws_connect("/ws?channel=tone-440", headers={"User-Agent": IPHONE})
            await asyncio.sleep(0.2)
            [dev] = await listeners(client)
            assert dev["volume"] == 1.0 and dev["muted"] is False and dev["device"] == "iPhone · Safari"

            r = await client.post(f"/api/listeners/{dev['id']}/volume", json={"volume": 0.4})
            assert r.status == 200 and (await r.json()) == {"id": dev["id"], "volume": 0.4, "muted": False}
            assert await next_of(ws, "volume") == {"type": "volume", "volume": 0.4}

            r = await client.post(f"/api/listeners/{dev['id']}/volume", json={"muted": True})
            assert (await r.json())["muted"] is True
            assert await next_of(ws, "volume") == {"type": "volume", "muted": True}
            [dev] = await listeners(client)
            assert dev["volume"] == 0.4 and dev["muted"] is True

            # The guest moves its own slider and unmutes: the host's list follows.
            await ws.send_json({"type": "prefs", "volume": 0.8, "muted": False})
            await asyncio.sleep(0.2)
            [dev] = await listeners(client)
            assert dev["volume"] == 0.8 and dev["muted"] is False

            for body, status in (({"volume": 2}, 400), ({"volume": True}, 400), ({"muted": "yes"}, 400), ({}, 400)):
                r = await client.post(f"/api/listeners/{dev['id']}/volume", json=body)
                assert r.status == status, body
            assert (await client.post("/api/listeners/l999999/volume", json={"volume": 1})).status == 404
            r = await client.post(f"/api/listeners/{dev['id']}/volume", json={"volume": 1},
                                  headers={"Origin": "http://evil.example"})
            assert r.status == 403
            await ws.close()
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())


def test_guest_prefs_ignore_bad_volumes():
    async def go():
        client, manager = await started()
        try:
            ws = await client.ws_connect("/ws?channel=tone-440")
            await asyncio.sleep(0.1)
            await ws.send_json({"type": "prefs", "volume": 9, "muted": "no"})
            await ws.send_json({"type": "prefs", "volume": -1})
            await asyncio.sleep(0.2)
            [dev] = await listeners(client)
            assert dev["volume"] == 1.0 and dev["muted"] is False
            await ws.close()
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())


def test_host_your_own_page():
    async def go():
        client, manager = await started()
        try:
            r = await client.get("/host")
            text = await r.text()
            assert r.status == 200 and "Host your own party" in text
            page = await (await client.get("/")).text()
            assert 'href="/host"' in page and "Made with <strong>Wavelength</strong>" in page
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())


@pytest.mark.parametrize("ua,label", [(IPHONE, "iPhone · Safari"), ("", "Device")])
def test_listeners_carry_a_device_label(ua, label):
    async def go():
        client, manager = await started()
        try:
            ws = await client.ws_connect("/ws?channel=tone-440", headers={"User-Agent": ua})
            await asyncio.sleep(0.1)
            [dev] = await listeners(client)
            assert dev["device"] == label
            await ws.close()
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())
