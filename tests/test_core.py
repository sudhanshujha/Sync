import asyncio
import json
import struct

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from app.core import protocol
from app.core.gateway import SERVICES
from app.core.peer import Peer
from app.core.services import Service, ServiceRegistry
from app.core.trust import GUEST, LOCAL, PAIRED
from app.media.lanes import LATEST, RELIABLE, Lane
from helpers import FakeTransport, drain_lane, make_app


# ---- lanes

def test_latest_lane_drops_oldest_media_and_keeps_text():
    lane = Lane(LATEST, size=5)
    lane.push_text("hello")
    for i in range(10):
        lane.push_binary(bytes([i]))
    assert drain_lane(lane) == ["hello", b"\x06", b"\x07", b"\x08", b"\x09"]


def test_latest_lane_flush_and_callables():
    lane = Lane(LATEST)
    lane.push_binary(b"a")
    lane.push_text(lambda: "late")
    lane.push_binary(b"b")
    lane.flush_droppable()
    assert drain_lane(lane) == ["late"]


def test_reliable_lane_never_drops():
    lane = Lane(RELIABLE, size=3)
    for i in range(3):
        lane.push_binary(bytes([i]))
    with pytest.raises(OverflowError):
        lane.push_binary(b"x")
    lane.flush_droppable()                 # nothing in a reliable lane is droppable
    assert drain_lane(lane) == [b"\x00", b"\x01", b"\x02"]


def test_closed_lane_ignores_pushes():
    lane = Lane()
    lane.close()
    lane.push_text("x")
    assert len(lane) == 0


# ---- protocol

def test_envelope_round_trip_and_validation():
    msg = protocol.parse_text(protocol.text_frame(3, {"type": "prefs", "delay": 120}))
    assert msg == {"s": 3, "type": "prefs", "delay": 120}
    for bad in ['[]', '{"type":"x"}', '{"s":-1,"type":"x"}', '{"s":70000,"type":"x"}', '{"s":true,"type":"x"}',
                '{"s":1}', "nope", '{"s":1,"type":"x","pad":"' + "a" * 70000 + '"}']:
        with pytest.raises(ValueError):
            protocol.parse_text(bad)


def test_binary_header():
    frame = protocol.binary_frame(513, b"pcm")
    assert frame[:4] == bytes([1, 0, 1, 2]) and protocol.parse_binary(frame) == (513, 0, b"pcm")
    for bad in (b"\x01", bytes([9, 0, 1, 0]) + b"x"):
        with pytest.raises(ValueError):
            protocol.parse_binary(bad)


# ---- peers and services

class Echo(Service):
    name = "echo"
    trust = PAIRED
    lane_policy = RELIABLE

    def __init__(self):
        self.opened, self.closed = [], []

    def open(self, stream, params):
        if params.get("refuse"):
            raise ValueError("refused")
        self.opened.append(stream.id)

    def on_text(self, stream, msg):
        stream.send({"type": "echo", "got": msg})

    def on_binary(self, stream, payload):
        stream.send_binary(payload[::-1])

    def close(self, stream):
        self.closed.append(stream.id)


def control_messages(peer):
    return [json.loads(x) for x in drain_lane(peer.control)]


def test_trust_gates_services():
    echo = Echo()
    guest = Peer(FakeTransport(), "1.2.3.4", GUEST, ServiceRegistry([echo]))
    guest.on_text(json.dumps({"s": 0, "type": "open", "stream": 1, "svc": "echo"}))
    assert control_messages(guest) == [{"s": 0, "type": "error", "stream": 1, "error": "echo needs a paired device"}]
    assert echo.opened == []
    guest.hello({"name": "PC"})
    assert control_messages(guest)[0]["services"] == []          # guests aren't even told about it


def test_open_route_and_close_streams():
    echo = Echo()
    peer = Peer(FakeTransport(), "127.0.0.1", LOCAL, ServiceRegistry([echo]))
    peer.on_text(json.dumps({"s": 0, "type": "open", "stream": 7, "svc": "echo", "params": {}}))
    assert control_messages(peer) == [{"s": 0, "type": "opened", "stream": 7, "svc": "echo"}]
    peer.on_text(json.dumps({"s": 7, "type": "hi"}))
    peer.on_binary(protocol.binary_frame(7, b"abc"))
    out = drain_lane(peer.streams[7].lane)
    assert json.loads(out[0]) == {"s": 7, "type": "echo", "got": {"type": "hi"}}
    assert out[1] == protocol.binary_frame(7, b"cba")
    peer.on_text(json.dumps({"s": 0, "type": "open", "stream": 7, "svc": "echo"}))
    peer.on_text(json.dumps({"s": 0, "type": "open", "stream": 8, "svc": "echo", "params": {"refuse": True}}))
    peer.on_text(json.dumps({"s": 0, "type": "open", "stream": 9, "svc": "nope"}))
    errors = [m["error"] for m in control_messages(peer)]
    assert errors == ["stream 7 is already open", "refused", "no service called 'nope'"]
    assert 8 not in peer.streams
    peer.on_text(json.dumps({"s": 0, "type": "close", "stream": 7}))
    assert echo.closed == [7] and not peer.streams


def test_ping_gets_a_pong_on_the_same_stream():
    peer = Peer(FakeTransport(), "127.0.0.1", LOCAL, ServiceRegistry([Echo()]))
    peer.on_text(json.dumps({"s": 0, "type": "ping", "t0": 5}))
    pong = control_messages(peer)[0]
    assert pong["type"] == "pong" and pong["t0"] == 5 and pong["t2"] >= pong["t1"]


def test_malformed_messages_are_answered_not_fatal():
    peer = Peer(FakeTransport(), "127.0.0.1", LOCAL, ServiceRegistry([Echo()]))
    peer.on_text("not json")
    peer.on_text(json.dumps({"s": 0, "type": "dance"}))
    peer.on_binary(b"\x01")
    assert [m["type"] for m in control_messages(peer)] == ["error", "error"]


def test_closing_the_peer_closes_every_stream():
    echo = Echo()
    peer = Peer(FakeTransport(), "127.0.0.1", LOCAL, ServiceRegistry([echo]))
    for sid in (1, 2):
        peer.open_stream(sid, "echo", {})
    peer.close_all()
    assert sorted(echo.closed) == [1, 2]


# ---- the /mesh socket end to end

async def receive_until(ws, predicate, seconds=3):
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while loop.time() < end:
        msg = await ws.receive(timeout=seconds)
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
            if predicate(data):
                return data
        elif msg.type == WSMsgType.BINARY:
            if predicate(msg.data):
                return msg.data
        else:
            break
    raise AssertionError("didn't get the expected message")


def test_mesh_hello_and_audio_stream():
    async def go():
        app, manager = make_app(asyncio.get_running_loop())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            ws = await client.ws_connect("/mesh")
            hello = await receive_until(ws, lambda m: isinstance(m, dict) and m["type"] == "hello")
            assert hello["protocol"] == 1 and hello["node"]["name"] == "PC" and hello["trust"] == "local"
            assert {s["name"] for s in hello["services"]} == {"audio", "system"}
            await ws.send_str(json.dumps({"s": 0, "type": "open", "stream": 4, "svc": "audio",
                                          "params": {"channel": "tone-660"}}))
            opened = await receive_until(ws, lambda m: isinstance(m, dict) and m.get("type") in ("opened", "error"))
            assert opened == {"s": 0, "type": "opened", "stream": 4, "svc": "audio"}
            fmt = await receive_until(ws, lambda m: isinstance(m, dict) and m.get("type") == "format")
            assert fmt["s"] == 4 and fmt["rate"] == 48000 and fmt["channel"]["id"] == "tone-660"
            chunk = await receive_until(ws, lambda m: isinstance(m, bytes))
            stream, _, payload = protocol.parse_binary(chunk)
            assert stream == 4 and len(payload) == 8 + 3840
            assert struct.unpack("<d", payload[:8])[0] > 0
            assert len(manager.resolve("tone-660").hub.listeners) == 1
            await ws.send_str(json.dumps({"s": 0, "type": "close", "stream": 4}))
            await asyncio.sleep(0.1)
            assert len(manager.resolve("tone-660").hub.listeners) == 0
            await ws.close()
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())


def test_mesh_refuses_other_sites():
    async def go():
        app, manager = make_app(asyncio.get_running_loop())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get("/mesh", headers={"Origin": "http://evil.example", "Connection": "Upgrade",
                                                      "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
                                                      "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="})
            assert resp.status == 403
        finally:
            await client.close()
            manager.stop_all()
    asyncio.run(go())


def test_system_api_and_stream():
    async def go():
        app, manager = make_app(asyncio.get_running_loop())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            data = await (await client.get("/api/system")).json()
            assert data["system"]["memory"]["total"] > 0 and data["system"]["cpu"]["threads"] >= 1
            names = {(a["kind"], a["name"]): a for a in data["adapters"]}
            assert names[("audio", "tone")]["available"] and not names[("audio", "app")]["available"]
            ws = await client.ws_connect("/mesh")
            await ws.send_str(json.dumps({"s": 0, "type": "open", "stream": 2, "svc": "system"}))
            info = await receive_until(ws, lambda m: isinstance(m, dict) and m.get("type") == "info")
            assert info["s"] == 2 and info["data"]["name"]
            await ws.close()
        finally:
            await client.close()
            app[SERVICES].shutdown()         # stops the system-info thread too
    asyncio.run(go())
