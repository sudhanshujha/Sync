"""Room sync: the chirp detector (tests/js/room_sync_test.js, in Node) and the PC's cue and apply routes."""

import asyncio
import json
import os
import re
import shutil
import subprocess

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from app.services.audio import room_sync
from app.services.audio.room_sync import RoomSync
from helpers import drain, make_app, make_listener


def texts(listener):
    return [json.loads(m) for m in drain(listener) if isinstance(m, str)]


HERE = os.path.dirname(__file__)
WEB = os.path.join(HERE, "..", "web", "room-sync.js")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js isn't installed")
def test_chirp_detector():
    result = subprocess.run(["node", os.path.join(HERE, "js", "room_sync_test.js")],
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr


def test_constants_match_the_page():
    src = open(WEB, encoding="utf-8").read()
    assert int(re.search(r"SLOT_MS = (\d+)", src).group(1)) == room_sync.SLOT_MS
    assert int(re.search(r"ROUNDS = (\d+)", src).group(1)) == room_sync.ROUNDS
    assert int(re.search(r"MAX_ADJUST_MS = (\d+)", src).group(1)) == room_sync.MAX_ADJUST_MS


class FakeManager:
    def __init__(self, listeners):
        self.listeners = listeners

    def all_listeners(self):
        return self.listeners


def test_start_gives_each_device_its_own_slots():
    a, b = make_listener("10.0.0.2"), make_listener("10.0.0.3")
    plan = RoomSync(FakeManager([a, b]), now=lambda: 1000.0).start()
    assert plan["serverNow"] == 1000.0 and plan["rounds"] == 3
    times = {d["id"]: d["at"] for d in plan["devices"]}
    first = 1000.0 + room_sync.LEAD_MS
    slot = room_sync.SLOT_MS
    assert times[a.id] == [first, first + 2 * slot, first + 4 * slot]
    assert times[b.id] == [first + slot, first + 3 * slot, first + 5 * slot]
    assert plan["endsAt"] == first + 6 * slot
    assert {"type": "chirp", "at": times[a.id]} in texts(a)
    assert {"type": "chirp", "at": times[b.id]} in texts(b)


def test_apply_sends_trims_and_skips_bad_values():
    a, b, c = make_listener("a"), make_listener("b"), make_listener("c")
    sync = RoomSync(FakeManager([a, b, c]))
    out = sync.apply({a.id: 120.4, b.id: 999, c.id: True, "gone": 50})
    assert out == {"applied": {a.id: 120}}
    assert {"type": "trim", "add": 120} in texts(a)
    assert not [m for m in texts(b) if m.get("type") == "trim"]
    with pytest.raises(ValueError):
        sync.apply([1, 2])


def test_routes_cue_listeners_over_their_sockets():
    async def go():
        app, manager = make_app(asyncio.get_running_loop())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            ws1 = await client.ws_connect("/ws?channel=tone-440")
            ws2 = await client.ws_connect("/ws?channel=tone-660")
            await asyncio.sleep(0.2)
            r = await client.post("/api/sync", json={})
            plan = await r.json()
            assert r.status == 200 and len(plan["devices"]) == 2

            async def chirp_cue(ws):
                while True:
                    msg = await ws.receive(timeout=3)
                    if msg.type == WSMsgType.TEXT and json.loads(msg.data)["type"] == "chirp":
                        return json.loads(msg.data)
            cues = [await chirp_cue(ws1), await chirp_cue(ws2)]
            assert sorted(c["at"][0] for c in cues) == sorted(d["at"][0] for d in plan["devices"])

            first = plan["devices"][0]["id"]
            r = await client.post("/api/sync/apply", json={"adjust": {first: 40}})
            assert (await r.json())["applied"] == {first: 40}
            r = await client.post("/api/sync", json={}, headers={"Origin": "http://evil.example"})
            assert r.status == 403
            await ws1.close()
            await ws2.close()
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())
