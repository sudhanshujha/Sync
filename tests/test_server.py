import asyncio
import json
from unittest import mock

import numpy as np
import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from app.channels import TEST_CHANNELS, ChannelManager, ChannelStore
from app.server import api_state, create_app, is_local
from app.sources import make_source_factory, tone_presets


class FakeSpeaker:
    def __init__(self):
        self.muted = False

    def is_muted(self):
        return self.muted

    def set(self, on):
        self.muted = bool(on)


async def start(speaker=None):
    store = ChannelStore(None, TEST_CHANNELS, test_mode=True)
    manager = ChannelManager(asyncio.get_running_loop(), "PC", store, make_source_factory(True),
                             test_mode=True, app_capture=(False, "test"))
    client = TestClient(TestServer(create_app(manager, speaker, tone_presets, ["http://192.0.2.1:8765"])))
    await client.start_server()
    return client, manager


async def stop(client, manager):
    await client.close()
    manager.stop_all()


async def collect(ws, seconds):
    """Read a WebSocket for `seconds`: returns (format message, channel list, audio chunks)."""
    loop = asyncio.get_running_loop()
    fmt, channels, chunks = None, None, []
    end = loop.time() + seconds
    while loop.time() < end:
        msg = await ws.receive(timeout=3)
        if msg.type == WSMsgType.TEXT:
            data = json.loads(msg.data)
            if data["type"] == "format":
                fmt = data
            elif data["type"] == "channels":
                channels = data["channels"]
        elif msg.type == WSMsgType.BINARY:
            chunks.append(msg.data)
        else:
            break
    return fmt, channels, chunks


def dominant_hz(chunks, rate=48000):
    x = np.frombuffer(b"".join(chunks), "<i2").reshape(-1, 2)[:, 0].astype(float)
    spectrum = np.abs(np.fft.rfft(x))
    return (np.argmax(spectrum[1:]) + 1) * rate / len(x)


def test_each_channel_streams_its_own_tone():
    async def go():
        client, manager = await start()
        try:
            for cid, hz in [("tone-440", 440), ("tone-660", 660)]:
                ws = await client.ws_connect(f"/ws?channel={cid}")
                fmt, channels, chunks = await collect(ws, 1.0)
                await ws.close()
                assert fmt["channel"]["id"] == cid and fmt["rate"] == 48000 and fmt["name"] == "PC"
                assert [c["id"] for c in channels] == ["tone-440", "tone-660"]
                assert chunks and all(len(c) == 8 + 3840 for c in chunks)
                assert abs(dominant_hz([c[8:] for c in chunks]) - hz) < 5
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_unknown_channel_falls_back_to_first():
    async def go():
        client, manager = await start()
        try:
            ws = await client.ws_connect("/ws?channel=nope")
            fmt, _, _ = await collect(ws, 0.3)
            await ws.close()
            assert fmt["channel"]["id"] == "tone-440"
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_public_channel_list_and_pages():
    async def go():
        client, manager = await start()
        try:
            r = await client.get("/api/channels")
            assert await r.json() == [{"id": "tone-440", "name": "Tone 440 Hz"},
                                      {"id": "tone-660", "name": "Tone 660 Hz"}]
            for path in ["/", "/control"]:
                r = await client.get(path)
                assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
                assert "Wavelength" in await r.text()
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_create_pushes_list_and_delete_closes_with_4404():
    async def go():
        client, manager = await start()
        try:
            ws = await client.ws_connect("/ws?channel=tone-660")
            await collect(ws, 0.3)
            r = await client.post("/api/channels", json={"name": "Extra", "source": {"kind": "tone", "freq": 880}})
            assert r.status == 201 and (await r.json())["id"] == "extra"
            _, channels, _ = await collect(ws, 0.3)
            assert [c["id"] for c in channels] == ["tone-440", "tone-660", "extra"]
            r = await client.delete("/api/channels/tone-660")
            assert r.status == 200
            for _ in range(200):
                msg = await ws.receive(timeout=3)
                if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                    break
            assert ws.close_code == 4404
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_api_errors():
    async def go():
        client, manager = await start()
        try:
            r = await client.post("/api/channels", json={"name": "", "source": {"kind": "everything"}})
            assert r.status == 400 and "name" in (await r.json())["error"]
            r = await client.patch("/api/channels/nope", json={"name": "X"})
            assert r.status == 404
            r = await client.post("/api/channels", data='{"name": "X"}', headers={"Content-Type": "text/plain"})
            assert r.status == 415
            r = await client.post("/api/channels", json={"name": "X", "source": {"kind": "everything"}},
                                  headers={"Origin": "http://evil.example"})
            assert r.status == 403
            r = await client.post("/api/channels", data="[1]", headers={"Content-Type": "application/json"})
            assert r.status == 400
            await client.delete("/api/channels/tone-660")
            r = await client.delete("/api/channels/tone-440")
            assert r.status == 400
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_silence_switch():
    async def go():
        speaker = FakeSpeaker()
        client, manager = await start(speaker)
        try:
            state = await (await client.get("/api/state")).json()
            assert state["silenced"] is False and state["listenUrls"] == ["http://192.0.2.1:8765"]
            r = await client.post("/api/silence", json={"on": True})
            assert await r.json() == {"silenced": True} and speaker.muted
            r = await client.post("/api/silence", json={"on": "yes"})
            assert r.status == 400
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_silence_unavailable_without_speaker():
    async def go():
        client, manager = await start(None)
        try:
            assert (await (await client.get("/api/state")).json())["silenced"] is None
            r = await client.post("/api/silence", json={"on": True})
            assert r.status == 409
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_apps_lists_sources():
    async def go():
        client, manager = await start()
        try:
            apps = await (await client.get("/api/apps")).json()
            assert apps == tone_presets()
        finally:
            await stop(client, manager)
    asyncio.run(go())


def request_from(ip):
    transport = mock.Mock()
    transport.get_extra_info.side_effect = lambda name, default=None: (ip, 1234) if name == "peername" else default
    return make_mocked_request("GET", "/api/state", transport=transport)


def test_is_local():
    assert is_local(request_from("127.0.0.1"))
    assert is_local(request_from("::1"))
    assert is_local(request_from("::ffff:127.0.0.1"))
    assert not is_local(request_from("192.168.1.20"))


def test_remote_callers_are_forbidden():
    async def go():
        with pytest.raises(web.HTTPForbidden):
            await api_state(request_from("192.168.1.20"))
    asyncio.run(go())


def test_websocket_from_another_site_is_refused():
    async def go():
        client, manager = await start()
        try:
            with pytest.raises(Exception) as err:
                await client.ws_connect("/ws?channel=tone-440", headers={"Origin": "http://evil.example"})
            assert getattr(err.value, "status", None) == 403
            ws = await client.ws_connect("/ws?channel=tone-440",
                                         headers={"Origin": f"http://{client.host}:{client.port}"})
            fmt, _, _ = await collect(ws, 0.3)
            await ws.close()
            assert fmt["channel"]["id"] == "tone-440"
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_unknown_host_names_are_refused():
    """DNS rebinding: evil.example points itself at this PC, so Host and Origin both say evil.example."""
    async def go():
        client, manager = await start()
        try:
            rebound = {"Host": "evil.example:8765", "Origin": "http://evil.example:8765"}
            r = await client.get("/api/state", headers=rebound)
            assert r.status == 421
            r = await client.post("/api/channels", json={"name": "X", "source": {"kind": "tone", "freq": 880}},
                                  headers=rebound)
            assert r.status == 421
            with pytest.raises(Exception) as err:
                await client.ws_connect("/ws?channel=tone-440", headers=rebound)
            assert getattr(err.value, "status", None) == 421
            for host in ["localhost:8765", "192.0.2.1:8765", "[::1]:8765"]:
                r = await client.get("/api/channels", headers={"Host": host})
                assert r.status == 200, host
        finally:
            await stop(client, manager)
    asyncio.run(go())


def test_allowed_hosts():
    from app.server import allowed_hosts, host_name
    names = allowed_hosts(["http://192.168.1.23:8765"], ["My-PC", "my-pc.local"])
    assert {"localhost", "127.0.0.1", "::1", "192.168.1.23", "my-pc", "my-pc.local"} <= names
    assert host_name("[::1]:8765") == "::1" and host_name("EXAMPLE.com") == "example.com"
    assert host_name("") == "" and host_name("[bad") == ""


def test_local_name():
    from app.server import local_name
    assert local_name("BHOOMI-LAPTOP") == "bhoomi-laptop.local"
    assert local_name("my-pc.lan") == "my-pc.local"
    assert local_name("DESKTOP-4F7K2Q") == "desktop-4f7k2q.local"
    for bad in ("", "My PC", "pc_with_underscore", "-dash", "dash-", "café", "a" * 64):
        assert local_name(bad) == "", bad
